"""Fast accepts from the Dump: the fast job lane, the lock that keeps it apart from the main worker, accepted items
hidden at once (and back on a failure or a restart), the follow-up chain once per burst of accepts, merged
waiting jobs."""

import json
import shutil
import threading
import time
from pathlib import Path

import pytest
from app import jobs, settings_store
from app.db import session_scope
from app.locks import DUMP_LOCK
from app.models import Comic, Job, Library, OrganizeItem, User
from app.services import organizer
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


def _drain() -> None:
    for q in (jobs._queue, jobs._fast_queue):
        while not q.empty():
            q.get_nowait()


@pytest.fixture(autouse=True)
def _clean_queues():
    """Other tests leave job ids in the in-memory queues (no worker runs in tests): never run them here. Their waiting
    rows of the kinds that merge are over too: a job of these tests would join one of them."""
    _drain()
    with session_scope() as db:
        db.execute(update(Job).where(Job.status == "queued", Job.type.in_(("write_comicinfo", "dump_apply")))
                   .values(status="done"))
    jobs._follow_up_due = None
    jobs._follow_up_accepted = set()
    yield
    _drain()
    jobs._follow_up_due = None
    jobs._follow_up_accepted = set()


def _dump_item(libs: Path, name: str) -> tuple[int, int, Path]:  # noqa: F811
    """A Dump file with a proposal into Comics: (item id, comic id, file)."""
    path = make_cbz(libs / "Dump" / "Fast" / f"{name}.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        organizer.ensure_full_hash(comic)
        item = organizer.propose(db, comic)
        organizer.update_item(db, item, {"publisher": "Fast Lane", "series": name})
        db.flush()
        assert item.dest_path, item.message
        return item.id, comic.id, path


def _status(item_id: int) -> str:
    with session_scope() as db:
        return db.get(OrganizeItem, item_id).status


def _wait(cond, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _finish(*job_ids: int) -> None:
    """Leaves no queued test job behind for the next test files."""
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.id.in_(job_ids))):
            if job.status in ("queued", "running"):
                job.status = "done"


@pytest.fixture
def lanes():
    """Both workers running for real (the conftest keeps jobs.start from starting them)."""
    jobs._stop.clear()
    threads = [threading.Thread(target=t, daemon=True) for t in (jobs._worker, jobs._fast_worker)]
    for t in threads:
        t.start()
    yield
    jobs._stop.set()
    for t in threads:
        t.join(timeout=5)
    jobs._stop.clear()


def _blocking_handler(started: threading.Event, release: threading.Event):
    def run(ctx, params):
        started.set()
        release.wait(20)
        return "slow work done"
    return run


# --- lanes and the Dump lock ----------------------------------------------------------------------------------

def test_an_accept_does_not_wait_behind_a_long_job(libs, lanes, monkeypatch):  # noqa: F811
    """An accept (a fraction of a second of work) used to wait behind a long ComicInfo.xml rewrite."""
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)  # no follow-up jobs over the shared test library
    started, release = threading.Event(), threading.Event()
    monkeypatch.setitem(jobs.HANDLERS, "write_comicinfo", _blocking_handler(started, release))
    busy = jobs.enqueue("write_comicinfo", {"comic_ids": [999_999], "convert": True})
    try:
        assert started.wait(5)
        item_id, comic_id, path = _dump_item(libs, "Lane Test 001")
        apply_id = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
        assert _wait(lambda: _status(item_id) == "applied"), "the accept waited for the main worker"
        assert not release.is_set()  # the long job is still running
        with session_scope() as db:
            comic = db.get(Comic, comic_id)
            assert not comic.library.is_dump and Path(comic.path).exists() and not path.exists()
            assert db.get(Job, apply_id).status in ("running", "done")
    finally:
        release.set()
    assert _wait(lambda: _job_status(busy) == "done" and _job_status(apply_id) == "done")


def _job_status(job_id: int) -> str:
    with session_scope() as db:
        return db.get(Job, job_id).status


def test_an_accept_waits_for_a_scan_and_never_moves_a_file_under_it(libs, lanes, monkeypatch):  # noqa: F811
    """A scan (DUMP_EXCLUSIVE) would find a moved file before the database knows where it went: an accept waits."""
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)
    started, release = threading.Event(), threading.Event()
    # the full scan (0.32: scan_paths takes the lock per file instead, tests/test_v0_32_dump_lock.py)
    monkeypatch.setitem(jobs.HANDLERS, "scan", _blocking_handler(started, release))
    item_id, _comic_id, path = _dump_item(libs, "Lane Test 002")
    scan = jobs.enqueue("scan", {"library_id": -1})
    try:
        assert started.wait(5)
        apply_id = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
        assert _wait(lambda: (jobs.live_state(apply_id) or {}).get("message") == jobs.WAITING_FOR_DUMP)
        time.sleep(0.3)
        assert path.exists() and _status(item_id) == "queued"  # still waiting, nothing moved
    finally:
        release.set()
    assert _wait(lambda: _status(item_id) == "applied")
    assert not path.exists()
    _finish(scan)


def test_main_lane_jobs_wait_for_a_running_accept(libs):  # noqa: F811
    """The other direction: per-comic Dump work (dump_guard) waits while an accept holds the lock."""
    _item_id, comic_id, _path = _dump_item(libs, "Lane Test 003")
    entered = threading.Event()

    def analyse():
        with session_scope() as db:
            comic = db.get(Comic, comic_id)
            with jobs.dump_guard(db, comic):
                entered.set()

    with DUMP_LOCK:
        worker = threading.Thread(target=analyse)
        worker.start()
        assert not entered.wait(0.3)
    assert entered.wait(5)
    worker.join()


def test_proposals_leave_alone_a_file_an_accept_moved_meanwhile(libs, monkeypatch):  # noqa: F811
    """dump_analyze reads its list of Dump comics first; an accept on the fast lane may move one of them before the
    job reaches it. Before the lanes the job turned the accepted item back into a proposal."""
    item_id, comic_id, _path = _dump_item(libs, "Lane Test 004")
    real = organizer.dump_analysis_order

    def list_then_accept(db, comic_ids=None):
        ids = real(db, comic_ids)
        assert comic_id in ids
        with session_scope() as other:  # the fast lane, between the list and this comic
            organizer.apply_item(other, other.get(OrganizeItem, item_id))
        return ids

    monkeypatch.setattr(organizer, "dump_analysis_order", list_then_accept)
    jobs.HANDLERS["dump_analyze"](jobs.JobContext(0), {"comic_ids": [comic_id]})
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        comic = db.get(Comic, comic_id)
        assert item.status == "applied" and not comic.library.is_dump
        assert Path(comic.path).exists() and item.dest_path == comic.path


def test_a_replace_holds_the_lock_while_it_renames(libs, monkeypatch):  # noqa: F811
    """A conversion or a replace takes a new name in a library folder; an accept must not take the same one at
    the same moment."""
    from app.services import replace

    free_elsewhere = []

    def probe(*_a):
        other = threading.Thread(target=lambda: free_elsewhere.append(DUMP_LOCK.acquire(blocking=False)))
        other.start()
        other.join()
        return "ok"

    monkeypatch.setattr(replace, "_replace_file", probe)
    assert replace.replace_file(None, None, Path("x.cbz")) == "ok" and free_elsewhere == [False]


# --- accepted items leave the list at once, failures come back ------------------------------------------------

def _admin_client(app) -> TestClient:
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "fast-admin")) is None:
            db.add(User(username="fast-admin", password_hash=hash_password("fast-admin-pass-1"), is_admin=True))
    client = TestClient(app)
    client.__enter__()
    res = client.post("/api/auth/login", json={"username": "fast-admin", "password": "fast-admin-pass-1"}, headers=H)
    assert res.status_code == 200
    return client


def test_accepted_items_disappear_at_once_and_a_failure_brings_them_back(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    good_id, good_comic, good_path = _dump_item(libs, "Optimistic 001")
    # the second one is already in the library (identical bytes): its accept fails with DuplicateFileError
    twin_id, twin_comic, twin_path = _dump_item(libs, "Optimistic 002")
    in_library = libs / "Comics" / "Optimistic Twin" / "Optimistic 002.cbz"
    in_library.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(twin_path, in_library)
    with session_scope() as db:
        library_copy = import_file(db, in_library)
        organizer.ensure_full_hash(library_copy)
        library_copy_id = library_copy.id
    client = _admin_client(app)
    try:
        listed = lambda: {i["id"] for i in client.get("/api/dump").json()["items"]}
        before = client.get("/api/dump/count").json()["count"]
        assert {good_id, twin_id} <= listed()
        res = client.post("/api/dump/apply", json={"item_ids": [good_id, twin_id]}, headers=H)
        assert res.status_code == 200 and res.json()["queued"] == 2
        job_id = res.json()["job_id"]
        # gone from the list and the count in the same request, before any worker ran
        assert not {good_id, twin_id} & listed()
        assert client.get("/api/dump/count").json()["count"] == before - 2
        assert good_path.exists()
        # a second click queues nothing; editing, trashing or replacing an accepted file is refused
        assert client.post("/api/dump/apply", json={"item_ids": [good_id]}, headers=H).json() == {"queued": 0}
        assert client.patch(f"/api/dump/items/{good_id}", json={"title": "x"}, headers=H).status_code == 409
        assert client.post(f"/api/dump/items/{good_comic}/trash", headers=H).status_code == 409
        assert client.post(f"/api/dump/items/{twin_comic}/replace", json={"target_id": library_copy_id},
                           headers=H).status_code == 409
        jobs._run(job_id)
        items = {i["id"]: i for i in client.get("/api/dump").json()["items"]}
        assert good_id not in items and not good_path.exists()
        back = items[twin_id]  # the failure is back in the list with the reason the card shows
        assert back["status"] == "error" and "already in the library" in back["message"]
        assert back["library_match"]["match"] == "identical"
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["status"] == "done" and job["failed_items"] == 1
    finally:
        client.__exit__(None, None, None)


def test_a_job_that_stops_early_never_leaves_items_hidden(libs, monkeypatch):  # noqa: F811
    item_id, _comic_id, path = _dump_item(libs, "Optimistic 003")
    job_id = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
    assert _status(item_id) == "queued"

    def broken(*_a, **_kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(organizer, "apply_item", broken)
    monkeypatch.setattr(jobs, "_fresh", broken)  # fails outside the per-item handling
    jobs._run(job_id)
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert item.status == "error" and item.message == jobs.RELEASED_STOPPED
        assert db.get(Job, job_id).status == "failed"
    assert path.exists()


def test_restart_runs_queued_accepts_and_brings_back_interrupted_ones(libs, monkeypatch):  # noqa: F811
    """A queued accept never started: nothing happened to its file, it runs after the restart. An accept that was
    running may have moved some files: like every file-changing job it waits for a checked retry, and its items
    come back to the Dump list with a note (an item whose file already moved stays out: it left the Dump)."""
    interrupted_id, _c1, interrupted_path = _dump_item(libs, "Restart 001")
    waiting_id, _waiting_comic, waiting_path = _dump_item(libs, "Restart 002")
    first = jobs.enqueue("dump_apply", {"item_ids": [interrupted_id]}, dedupe=False)
    with session_scope() as db:
        db.get(Job, first).status = "running"  # the fast lane had taken it when the app stopped
    second = jobs.enqueue("dump_apply", {"item_ids": [waiting_id]}, dedupe=False)
    assert second != first and _status(waiting_id) == "queued"
    followed = []
    monkeypatch.setattr(jobs, "_follow_up", lambda db, changed=True, accepted=None: followed.append(changed))
    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 0)  # AUTO_RESUME of other tests' rows: not here
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    with session_scope() as db:
        settings_store.set_setting(db, jobs.FOLLOW_UP_PENDING, True)  # accepts whose follow-up was still waiting
    _drain()

    jobs._recover()

    with session_scope() as db:
        assert db.get(Job, first).status == "interrupted"
        back = db.get(OrganizeItem, interrupted_id)
        assert back.status == "error" and back.message == jobs.RELEASED_RESTART
        assert db.get(OrganizeItem, waiting_id).status == "queued"
        assert not settings_store.get_setting(db, jobs.FOLLOW_UP_PENDING)
    assert followed == [True]
    lanes = {jobs._fast_queue.get_nowait() for _ in range(jobs._fast_queue.qsize())}
    assert second in lanes and first not in lanes
    assert interrupted_path.exists()
    jobs._run(second)
    assert _status(waiting_id) == "applied" and not waiting_path.exists()


def test_the_scheduler_safety_net_only_frees_items_without_a_job(libs):  # noqa: F811
    with_job, _c, _p = _dump_item(libs, "Safety 001")
    orphan, _c2, _p2 = _dump_item(libs, "Safety 002")
    job_id = jobs.enqueue("dump_apply", {"item_ids": [with_job]}, dedupe=False)
    with session_scope() as db:
        db.get(OrganizeItem, orphan).status = "queued"  # e.g. its job row was lost with a restored backup
    assert jobs.release_items(jobs.RELEASED_STOPPED) == 1
    assert _status(with_job) == "queued" and _status(orphan) == "error"
    _finish(job_id)
    assert jobs.release_items(jobs.RELEASED_STOPPED) == 1 and _status(with_job) == "error"


# --- coalescing -----------------------------------------------------------------------------------------------

class _Ctx:
    job_id = 0

    def __init__(self):
        self.failed = []

    def update(self, **_kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


def test_a_burst_of_accepts_queues_the_follow_up_chain_once(libs, monkeypatch):  # noqa: F811
    """Every accept used to queue dump_analyze, duplicates, tag suggestions and page previews again."""
    followed, accepted = [], []
    monkeypatch.setattr(jobs, "_follow_up", lambda db, changed=True, accepted=None: (
        followed.append(changed), seen.append(accepted)))
    seen = accepted
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 0.3)
    comics = []
    for n in range(3):
        item_id, comic_id, _path = _dump_item(libs, f"Burst 00{n + 1}")
        comics.append(comic_id)
        with session_scope() as db:
            jobs._mark_queued(db, [item_id])  # what enqueue does: the handler moves accepted ("queued") items only
        jobs.HANDLERS["dump_apply"](_Ctx(), {"item_ids": [item_id]})
        assert _status(item_id) == "applied"
        assert not jobs.run_pending_follow_up()  # the quiet period starts again with every accept
    assert followed == []
    with session_scope() as db:
        assert settings_store.get_setting(db, jobs.FOLLOW_UP_PENDING)
    time.sleep(0.35)
    assert jobs.run_pending_follow_up() and followed == [True]
    assert accepted == [sorted(comics)]  # 0.46: only the files they may change are proposed again
    assert not jobs.run_pending_follow_up() and followed == [True]
    with session_scope() as db:
        assert not settings_store.get_setting(db, jobs.FOLLOW_UP_PENDING)


def test_waiting_comicinfo_writes_merge_into_one_job():
    first = jobs.enqueue("write_comicinfo", {"comic_ids": [900_001], "convert": True}, dedupe=False)
    assert jobs.enqueue("write_comicinfo", {"comic_ids": [900_003, 900_002], "convert": True}, dedupe=False) == first
    other = jobs.enqueue("write_comicinfo", {"comic_ids": [900_004]}, dedupe=False)  # no conversion asked
    every = jobs.enqueue("write_comicinfo", {})  # every comic: never merged with a list
    retry = jobs.enqueue("write_comicinfo", {"comic_ids": [900_005], "convert": True}, dedupe=False, retry_of=first)
    assert len({first, other, every, retry}) == 4
    with session_scope() as db:
        assert json.loads(db.get(Job, first).params_json) == {"comic_ids": [900_001, 900_002, 900_003],
                                                               "convert": True}
        db.get(Job, first).status = "running"  # the worker took it: its params are read
    later = jobs.enqueue("write_comicinfo", {"comic_ids": [900_006], "convert": True}, dedupe=False)
    assert later not in (first, retry)
    _finish(first, other, every, retry, later)


def test_waiting_accepts_merge_and_hide_their_items(libs):  # noqa: F811
    a, _c, _p = _dump_item(libs, "Merge 001")
    b, _c2, _p2 = _dump_item(libs, "Merge 002")
    first = jobs.enqueue("dump_apply", {"item_ids": [a], "write_comicinfo_items": [a], "allow_duplicates": []},
                         dedupe=False)
    second = jobs.enqueue("dump_apply", {"item_ids": [b], "write_comicinfo_items": [], "allow_duplicates": [b]},
                          dedupe=False)
    assert second == first and _status(a) == _status(b) == "queued"
    with session_scope() as db:
        assert json.loads(db.get(Job, first).params_json) == {
            "item_ids": sorted([a, b]), "write_comicinfo_items": [a], "allow_duplicates": [b]}
        assert db.scalar(select(Library).where(Library.is_dump.is_(True))) is not None
    _finish(first)
    jobs.release_items(jobs.RELEASED_STOPPED, [a, b])


# --- review of 0.06: accepted items stay as accepted, lanes survive, ended jobs do not run --------

def test_an_edit_of_a_sibling_leaves_an_accepted_item_alone(libs):  # noqa: F811
    """Accepted items are hidden while their job waits (behind a scan, for instance). An edit of another volume of
    the series used to carry over to them, and dump_analyze re-proposed them: the file then went to a library or
    folder the user never saw. What the user accepted is what moves."""
    a, comic_a, _p = _dump_item(libs, "Sibling 001")
    b, _comic_b, _p2 = _dump_item(libs, "Sibling 002")
    with session_scope() as db:
        for item_id in (a, b):
            organizer.update_item(db, db.get(OrganizeItem, item_id), {"series": "Sibling Series"}, propagate=False)
    job = jobs.enqueue("dump_apply", {"item_ids": [a]}, dedupe=False)  # no worker in this test: stays queued
    assert _status(a) == "queued"
    with session_scope() as db:
        before = db.get(OrganizeItem, a)
        publisher, dest = before.publisher, before.dest_path
        organizer.update_item(db, db.get(OrganizeItem, b), {"publisher": "Elsewhere", "library_id": None})
        db.flush()
        accepted = db.get(OrganizeItem, a)
        assert (accepted.publisher, accepted.dest_path, accepted.status) == (publisher, dest, "queued")
        organizer.propose(db, db.get(Comic, comic_a))  # dump_analyze / a comic edit re-proposing it
        db.flush()
        accepted = db.get(OrganizeItem, a)
        assert (accepted.publisher, accepted.dest_path, accepted.status) == (publisher, dest, "queued")
        # the other way round still works: the sibling that is not accepted follows an edit
        assert db.get(OrganizeItem, b).publisher == "Elsewhere"
    _finish(job)
    jobs.release_items(jobs.RELEASED_STOPPED, [a])


def test_a_lane_survives_a_failure_outside_the_handler(lanes, monkeypatch):
    """_run itself may fail (the claim or the final status write met a database locked for longer than
    busy_timeout). A dead fast lane would hide every later accept until a restart: the lane keeps running and
    tries the job again after a pause."""
    monkeypatch.setattr(jobs, "CRASH_PAUSE", 0.01)
    calls: list[int] = []
    done = threading.Event()

    def flaky_run(job_id: int, fast: bool = False) -> None:
        calls.append(job_id)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        done.set()

    monkeypatch.setattr(jobs, "_run", flaky_run)
    jobs._fast_queue.put(424_242)
    assert done.wait(5), "the fast lane died with the first failure"
    assert calls == [424_242, 424_242]


def test_a_job_ended_while_it_waited_for_the_dump_does_not_run(libs, lanes, monkeypatch):  # noqa: F811
    """A restore holds the lock, marks every queued/running job failed and puts the accepted items back in the
    list. The accept that was already claimed and waiting must not run afterwards: it would move files by the
    backup's proposals, which the user never accepted."""
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)
    item_id, _comic_id, path = _dump_item(libs, "Ended 001")
    with DUMP_LOCK:  # the restore
        apply_id = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
        assert _wait(lambda: (jobs.live_state(apply_id) or {}).get("message") == jobs.WAITING_FOR_DUMP)
        with session_scope() as db:
            db.get(Job, apply_id).status = "failed"
        jobs.release_items(jobs.RELEASED_STOPPED)
        assert _status(item_id) == "error"
    time.sleep(0.5)
    assert path.exists() and _status(item_id) == "error" and _job_status(apply_id) == "failed"
    assert jobs.live_state(apply_id) is None
    with session_scope() as db:
        assert db.get(Comic, _comic_id).library.is_dump


def test_an_item_put_back_in_the_list_while_its_job_waited_is_not_moved(libs, lanes, monkeypatch):  # noqa: F811
    """The same guard per item: an item that is no longer "queued" when the job gets its turn is skipped."""
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)
    keep_id, keep_comic, keep_path = _dump_item(libs, "Ended 002")
    move_id, _move_comic, move_path = _dump_item(libs, "Ended 003")
    with DUMP_LOCK:
        apply_id = jobs.enqueue("dump_apply", {"item_ids": [keep_id, move_id]}, dedupe=False)
        assert _wait(lambda: (jobs.live_state(apply_id) or {}).get("message") == jobs.WAITING_FOR_DUMP)
        with session_scope() as db:
            db.get(OrganizeItem, keep_id).status = "proposed"
    assert _wait(lambda: _job_status(apply_id) == "done")
    assert keep_path.exists() and _status(keep_id) == "proposed"
    assert not move_path.exists() and _status(move_id) == "applied"
    with session_scope() as db:
        assert db.get(Comic, keep_comic).library.is_dump
        assert db.get(Job, apply_id).message == "Moved 1"


def test_trashing_a_dump_file_is_decided_under_the_lock(libs, monkeypatch):  # noqa: F811
    """Trash requests (Dump page, comic page, duplicates) used to check the status and then move without the
    lock: an accept on the fast lane could move the very file in between, leaving a trash item with no file and
    a comic row pointing at the trash while the file sits in the library. Now they decide under DUMP_LOCK with
    the row re-read; while a long job holds the Dump the request is stored and applied once it is free (0.25:
    202, was 409 "try again in a moment")."""
    from app import locks
    from app.main import app

    item_id, comic_id, path = _dump_item(libs, "Trash Lock 001")
    free_id, free_comic, free_path = _dump_item(libs, "Trash Lock 002")
    job = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)  # accepted, no worker: stays queued
    client = _admin_client(app)
    try:
        # accepted: refused on both routes, the file stays where it is
        assert client.post(f"/api/comics/{comic_id}/trash", headers=H).status_code == 409
        assert client.post(f"/api/dump/items/{comic_id}/trash", headers=H).status_code == 409
        assert path.exists() and _status(item_id) == "queued"
        # not accepted, but a scan holds the Dump: the request does not wait for minutes, it is queued
        monkeypatch.setattr(locks, "OWNER_INLINE_WAIT", 0.1)
        with DUMP_LOCK:
            res = client.patch(f"/api/dump/items/{free_id}", json={"title": "x"}, headers=H)
            assert res.status_code == 202 and res.json()["pending"] and res.json()["title"] == "x"
            res = client.post(f"/api/comics/{free_comic}/trash", headers=H)
            assert res.status_code == 202 and res.json()["queued"]
            assert free_path.exists()  # nothing moved under the job holding the Dump
            assert free_comic not in {i["comic"]["id"] for i in client.get("/api/dump").json()["items"]}
        # the Dump free again: the queued job applies both, in order
        jobs._run(jobs.enqueue("dump_actions"))
        assert not free_path.exists()
        with session_scope() as db:
            assert db.get(Comic, free_comic).trashed
    finally:
        client.__exit__(None, None, None)
        _finish(job)
        jobs.release_items(jobs.RELEASED_STOPPED, [item_id])


def test_a_failure_after_the_move_leaves_a_finished_comic_not_a_ghost(libs, monkeypatch):  # noqa: F811
    """After the checkpoint the file is in the library. A failure in the rest (series, sidecar, final commit) used
    to roll the item back to "error": a Dump card whose file is gone, and a comic without a series on no list.
    Now the item is applied with the reason, the comic has its series and the job reports the failed item."""
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)
    monkeypatch.setattr(organizer, "save_sidecar", lambda db, comic: (_ for _ in ()).throw(OSError("sidecar: disk full")))
    item_id, comic_id, path = _dump_item(libs, "Ghost 001")
    job_id = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
    jobs._run(job_id)
    with session_scope() as db:
        item, comic, job = db.get(OrganizeItem, item_id), db.get(Comic, comic_id), db.get(Job, job_id)
        assert not path.exists() and Path(comic.path).exists() and not comic.library.is_dump
        assert item.status == "applied" and "disk full" in item.message and item.dest_path == comic.path
        assert comic.series_id is not None and comic.series_name == "Ghost 001"
        assert job.status == "done" and json.loads(job.result_json)["failed"][0]["id"] == item_id
        assert "disk full" in job.message or "errors: 1" in job.message
    from app.services.retry import preflight

    with session_scope() as db:
        check = preflight(db, db.get(Job, job_id))
        assert check["items"] == 0 and check["skipped"][0]["reason"] == "Already moved to the library"
