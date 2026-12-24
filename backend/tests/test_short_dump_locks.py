"""Long Dump jobs hold DUMP_LOCK only to write, and a user's Dump actions are never refused because a job
is busy (a collected-issues job holding the lock for the whole OCR of each comic would make the user's edits
and trash fail with 409 "Another job is working on the Dump right now").

Named to run after test_dump_*: its Dump list requests give every Dump file left by earlier files a proposal."""

import threading
import time
from pathlib import Path

import pytest
from app import jobs, locks
from app.db import session_scope
from app.locks import DUMP_LOCK
from app.models import Comic, DumpAction, Job, OrganizeItem
from sqlalchemy import select, update
from tests.test_fast_accept import H, _admin_client, _drain, _dump_item, _finish, _wait  # noqa: F401
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _clean():
    _drain()
    jobs._follow_up_due = None
    yield
    _drain()
    jobs._follow_up_due = None
    with session_scope() as db:
        db.execute(DumpAction.__table__.delete())
        # rows of jobs the requests queued (no worker runs here): never deduplicated into by the next test
        db.execute(update(Job).where(Job.status.in_(["queued", "running"]),
                                     Job.type.in_(["dump_actions", "dump_apply"])).values(status="done"))


def _tpb(libs: Path, name: str) -> tuple[int, int, Path]:  # noqa: F811
    """A Dump TPB waiting for the collected-issues detection: (item id, comic id, file)."""
    item_id, comic_id, path = _dump_item(libs, name)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        comic.format, comic.collected_status = "tpb", "pending"
        db.get(OrganizeItem, item_id).format = "tpb"  # the card says the same, so the accepted file is one too
    return item_id, comic_id, path


def _slow(started: threading.Event, release: threading.Event, result):
    def run(*args, **kwargs):
        started.set()
        assert release.wait(20)
        return result
    return run


def _in_thread(fn, *args) -> tuple[threading.Thread, dict]:
    out: dict = {}

    def target():
        try:
            out["result"] = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - reported by the test
            out["error"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t, out


def _ctx() -> jobs.JobContext:
    return jobs.JobContext(-1)


def test_a_slow_ocr_does_not_block_a_dump_edit_and_its_result_is_written(libs, monkeypatch):  # noqa: F811
    from app.main import app
    from app.services import collected

    item_id, comic_id, path = _tpb(libs, "Short Locks 001")
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(collected, "find_in_file", _slow(started, release, ([(None,)], "Collects #1-6", "indicia")))
    monkeypatch.setattr(collected, "ranges_to_json", lambda ranges: [{"series": "Short Locks", "issues": "1-6"}])
    client = _admin_client(app)
    try:
        worker, out = _in_thread(jobs._collected, _ctx(), {"comic_ids": [comic_id]})
        assert started.wait(5)  # the job is in the middle of the OCR of a Dump comic
        t0 = time.monotonic()
        res = client.patch(f"/api/dump/items/{item_id}", json={"title": "Edited during OCR"}, headers=H)
        took = time.monotonic() - t0
        assert res.status_code == 200, res.text
        assert res.json()["title"] == "Edited during OCR" and not res.json()["pending"]
        assert took < 5.0, took  # was: DUMP_LOCK_WAIT (10 s), then 409; slow CI runners need more than 1 s
        release.set()
        worker.join(10)
        assert "error" not in out, out
        with session_scope() as db:
            comic = db.get(Comic, comic_id)
            assert comic.collected_status == "found"  # nothing changed: the result is written
            assert db.get(OrganizeItem, item_id).title == "Edited during OCR"
    finally:
        release.set()
        client.__exit__(None, None, None)


def test_a_comic_accepted_during_the_slow_part_gets_no_stale_write(libs, monkeypatch):  # noqa: F811
    from app.services import collected

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    item_id, comic_id, path = _tpb(libs, "Short Locks 002")
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(collected, "find_in_file", _slow(started, release, ([(None,)], "Collects #1-6", "indicia")))
    monkeypatch.setattr(collected, "ranges_to_json", lambda ranges: [{"series": "Short Locks", "issues": "1-6"}])
    ctx = _ctx()
    worker, out = _in_thread(jobs._collected, ctx, {"comic_ids": [comic_id]})
    assert started.wait(5)
    accept = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
    done = threading.Event()
    mover, moved = _in_thread(lambda: (jobs._run(accept), done.set()))
    assert done.wait(5), "the accept waited for the slow OCR"  # the lock is free during the slow part
    assert not path.exists()  # moved to the library while the job was reading it
    requeued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: requeued.append((job_type, params)))
    release.set()
    worker.join(10)
    assert "error" not in out, out
    assert out["result"] == "Detected 0 of 1" and not ctx.failed  # no crash, no failure for a file that moved
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert not comic.library.is_dump
        assert comic.collected_status == "pending" and comic.collected_raw is None  # nothing stale written
    assert not Path(str(path) + ".comicvine.json").exists()  # no sidecar left behind in the Dump
    # asked for by id: asked once more, where the comic is now
    assert requeued == [("collected", {"comic_ids": [comic_id], "requeued": True})]
    _finish(accept)


def test_new_bytes_copied_over_the_file_during_the_slow_part_drop_the_result(libs, monkeypatch):  # noqa: F811
    from app.services import language

    item_id, comic_id, path = _dump_item(libs, "Short Locks 003")
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(language, "from_page_images", _slow(started, release, "fr"))
    ctx = _ctx()
    worker, out = _in_thread(jobs._detect_language, ctx, {"comic_ids": [comic_id]})
    assert started.wait(5)
    assert DUMP_LOCK.acquire(timeout=1)  # free while the job runs the OCR
    DUMP_LOCK.release()
    path.write_bytes(path.read_bytes() + b"\0" * 10)  # the file is replaced in place meanwhile
    release.set()
    worker.join(10)
    assert "error" not in out, out
    with session_scope() as db:
        assert db.get(Comic, comic_id).language != "fr"  # the OCR of the old bytes is not written


def test_content_hashes_of_a_dump_comic_are_read_without_the_lock(libs, monkeypatch):  # noqa: F811
    from app.services import hashes

    item_id, comic_id, path = _dump_item(libs, "Short Locks 004")
    with session_scope() as db:
        db.get(Comic, comic_id).content_hash = None
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(hashes, "read_content", _slow(started, release, ("abc123", {"pages": "3"}, True)))
    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: None)
    worker, out = _in_thread(jobs._content_hashes, _ctx(), {"comic_ids": [comic_id]})
    assert started.wait(5)
    assert DUMP_LOCK.acquire(timeout=1)  # free while the archive is read
    DUMP_LOCK.release()
    release.set()
    worker.join(10)
    assert "error" not in out, out
    with session_scope() as db:
        assert db.get(Comic, comic_id).content_hash == "abc123"


def test_comicvine_calls_for_a_dump_comic_run_without_the_lock(libs, monkeypatch):  # noqa: F811
    from app.services import comicvine

    item_id, comic_id, path = _dump_item(libs, "Short Locks 005")
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(comicvine, "ComicVine", lambda key: object())  # no API key in tests
    monkeypatch.setattr(comicvine, "auto_match", _slow(started, release, None))
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    worker, out = _in_thread(jobs._metadata, _ctx(), {"comic_ids": [comic_id]})
    assert started.wait(5)
    assert DUMP_LOCK.acquire(timeout=1)
    DUMP_LOCK.release()
    release.set()
    worker.join(10)
    assert "error" not in out, out
    with session_scope() as db:
        assert db.get(Comic, comic_id).meta_status == "unmatched"  # still in the Dump: written


# --- the user's actions: queued, in order, never refused for a busy job -------------------------------------

def test_an_edit_while_a_scan_holds_the_dump_is_queued_then_applied(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(locks, "OWNER_INLINE_WAIT", 0.1)
    item_id, comic_id, path = _dump_item(libs, "Short Locks 010")
    client = _admin_client(app)
    try:
        with DUMP_LOCK:  # a scan_paths job on the other lane
            res = client.patch(f"/api/dump/items/{item_id}", json={"title": "First", "year": 1999}, headers=H)
            assert res.status_code == 202 and res.json()["pending"] and res.json()["title"] == "First"
            res = client.patch(f"/api/dump/items/{item_id}", json={"title": "Second"}, headers=H)
            assert res.status_code == 202 and res.json()["title"] == "Second" and res.json()["year"] == 1999
            # the 15 s poll shows the edits as they will be
            listed = {i["id"]: i for i in client.get("/api/dump").json()["items"]}[item_id]
            assert listed["pending"] and listed["title"] == "Second" and listed["year"] == 1999
            with session_scope() as db:
                assert db.get(OrganizeItem, item_id).title != "Second"  # nothing written under the job
            queued = list(jobs._fast_queue.queue)
            assert queued  # the user's queue job waits on the fast lane
        jobs._run(queued[0])
        listed = {i["id"]: i for i in client.get("/api/dump").json()["items"]}[item_id]
        assert not listed["pending"] and listed["title"] == "Second" and listed["year"] == 1999
        assert {"title", "year"} <= set(listed["edited"])
        with session_scope() as db:
            assert db.scalar(select(DumpAction.id)) is None
    finally:
        client.__exit__(None, None, None)


def test_a_queued_edit_is_applied_before_a_later_inline_one(libs, monkeypatch):  # noqa: F811
    """Order is the order the user made them: the later edit, made when the Dump was free again, applies the
    waiting one first, so the last edit of a field wins (and the job finds nothing left)."""
    from app.main import app

    monkeypatch.setattr(locks, "OWNER_INLINE_WAIT", 0.1)
    item_id, comic_id, path = _dump_item(libs, "Short Locks 011")
    client = _admin_client(app)
    try:
        with DUMP_LOCK:
            assert client.patch(f"/api/dump/items/{item_id}", json={"title": "Old", "number": "7"},
                                headers=H).status_code == 202
        res = client.patch(f"/api/dump/items/{item_id}", json={"title": "New"}, headers=H)
        assert res.status_code == 200 and res.json()["title"] == "New" and res.json()["number"] == "7"
        jobs._run(jobs.enqueue("dump_actions"))  # the queued job: nothing left to do
        with session_scope() as db:
            item = db.get(OrganizeItem, item_id)
            assert (item.title, item.number) == ("New", "7")
    finally:
        client.__exit__(None, None, None)


def test_a_trash_while_the_dump_is_busy_is_queued_and_an_accept_applies_edits_first(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(locks, "OWNER_INLINE_WAIT", 0.1)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    trash_item, trash_comic, trash_path = _dump_item(libs, "Short Locks 020")
    edit_item, edit_comic, edit_path = _dump_item(libs, "Short Locks 021")
    client = _admin_client(app)
    try:
        with DUMP_LOCK:
            res = client.post(f"/api/dump/items/{trash_comic}/trash", headers=H)
            assert res.status_code == 202 and res.json() == {"ok": True, "queued": True}
            listed = {i["comic"]["id"] for i in client.get("/api/dump").json()["items"]}
            assert trash_comic not in listed and trash_path.exists()
            # an accept of the file waiting for the trash queues nothing
            assert client.post("/api/dump/apply", json={"item_ids": [trash_item]}, headers=H).json() == {"queued": 0}
            assert client.patch(f"/api/dump/items/{edit_item}", json={"series": "Renamed Before Accept"},
                                headers=H).status_code == 202
            accept = client.post("/api/dump/apply", json={"item_ids": [edit_item]}, headers=H).json()["job_id"]
        jobs._run(accept)  # the accept applies the waiting actions first
        assert not trash_path.exists() and not edit_path.exists()
        with session_scope() as db:
            assert db.get(Comic, trash_comic).trashed
            comic = db.get(Comic, edit_comic)
            assert "Renamed Before Accept" in comic.path  # moved by the edited proposal
    finally:
        client.__exit__(None, None, None)


def test_a_trash_of_a_file_accepted_meanwhile_is_a_real_conflict(libs, monkeypatch):  # noqa: F811
    from app.main import app

    item_id, comic_id, path = _dump_item(libs, "Short Locks 030")
    job = jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
    client = _admin_client(app)
    try:
        assert client.post(f"/api/dump/items/{comic_id}/trash", headers=H).status_code == 409
        assert client.patch(f"/api/dump/items/{item_id}", json={"title": "x"}, headers=H).status_code == 409
        assert path.exists()
    finally:
        client.__exit__(None, None, None)
        _finish(job)
        jobs.release_items(jobs.RELEASED_STOPPED, [item_id])


def test_background_work_yields_to_a_waiting_owner_action():
    order: list[str] = []
    holder_release = threading.Event()

    def holder():  # a background write in progress
        with DUMP_LOCK:
            holder_release.wait(5)

    def owner():
        assert locks.acquire_for_owner(5)
        order.append("owner")
        time.sleep(0.05)
        DUMP_LOCK.release()

    def background():
        with locks.background_hold():
            order.append("background")

    h = threading.Thread(target=holder)
    h.start()
    time.sleep(0.05)
    o = threading.Thread(target=owner)
    o.start()
    assert _wait(lambda: locks.owners_waiting() == 1)
    b = threading.Thread(target=background)
    b.start()
    time.sleep(0.1)
    holder_release.set()
    for t in (h, o, b):
        t.join(5)
    assert order == ["owner", "background"]


def test_a_dump_job_lets_a_waiting_owner_action_in_between_two_comics(libs, monkeypatch):  # noqa: F811
    """The job's own write waits while a user's request waits for the lock."""
    item_id, comic_id, path = _dump_item(libs, "Short Locks 040")
    got = threading.Event()
    owner_done = threading.Event()

    def owner():
        assert locks.acquire_for_owner(5)
        got.set()
        time.sleep(0.2)
        DUMP_LOCK.release()
        owner_done.set()

    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        stamp = jobs.file_stamp(db, comic)
        with DUMP_LOCK:
            t = threading.Thread(target=owner)
            t.start()
            assert _wait(lambda: locks.owners_waiting() == 1)
        assert got.wait(5)
        with jobs.dump_write(db, comic, stamp) as current:
            assert current and owner_done.is_set()  # the user's action went first
    t.join(5)


def test_stored_dump_actions_without_a_job_are_queued_again(libs):  # noqa: F811
    """A restart (jobs._recover) or a failed job: the scheduler's safety net queues the stored edits again."""
    from app.services import dump_actions

    item_id, comic_id, path = _dump_item(libs, "Short Locks 050")
    with session_scope() as db:
        dump_actions.record(db, dump_actions.EDIT, comic_id, item_id, {"changes": {"title": "After restart"}})
    jobs._queue_dump_actions()
    queued = list(jobs._fast_queue.queue)
    assert len(queued) == 1
    jobs._queue_dump_actions()  # a waiting job is not added twice
    assert list(jobs._fast_queue.queue) == queued
    jobs._run(queued[0])
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).title == "After restart"
