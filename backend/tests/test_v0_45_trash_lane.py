"""0.45: the trash jobs of a large selection ("Delete selected" on the Duplicates page, "Move to trash" of
more than 20 comics) run on the fast lane: they no longer wait behind a long main-lane job that does not step
aside (such as a long ``collected`` job). They never change files
while a main-lane file-changing job runs (locks.FILES_LOCK): such a job makes them run on the main lane right after
it, and a main-lane file-changing job waits for a running trash job. Made-up names only."""

import threading
import time

import pytest
from sqlalchemy import select

from app import jobs, locks
from app.db import session_scope
from app.models import Comic, Job
from tests.test_duplicates_bulk import _group
from tests.test_fast_accept import _blocking_handler, _dump_item, _finish, _job_status, _wait, lanes  # noqa: F401
from tests.test_fast_accept import _clean_queues  # noqa: F401 (autouse fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_lanes_and_tiers_of_the_trash_jobs():
    for job_type in ("trash_duplicates", "trash_comics"):
        assert jobs.lane_of(job_type) == "fast"
        assert jobs._lane_queue(job_type) is jobs._fast_queue
        assert job_type in jobs.FILE_CHANGING and job_type in jobs.FILES_EXCLUSIVE
        assert job_type not in jobs.AUTO_RESUME  # still a checked, manual retry after an interruption
        # their main-lane tier when a file-changing job there makes them wait: a file change, tier 1
        assert jobs.tier_for(job_type) == jobs.tier_for(job_type, by_owner=True) == jobs.TIER_FILES
    for job_type in ("trash_purge", "restore", "reorganize_folders", "convert_cbz", "write_comicinfo"):
        assert jobs.lane_of(job_type) == "main" and jobs.tier_for(job_type) == jobs.TIER_FILES
        assert job_type in jobs.FILES_EXCLUSIVE
    for job_type in ("dump_apply", "dump_actions"):  # accepts and stored Dump edits: DUMP_LOCK keeps them apart
        assert jobs.lane_of(job_type) == "fast" and job_type not in jobs.FILES_EXCLUSIVE


def _library_comics(libs, folder: str, n: int) -> list[int]:  # noqa: F811
    with session_scope() as db:
        return [import_file(db, make_cbz(libs / "Comics" / folder / f"{folder} {i:03d}.cbz")).id for i in range(n)]


def _trashed(ids) -> list[bool]:
    with session_scope() as db:
        return [bool(db.get(Comic, i).trashed) for i in ids]


@pytest.mark.parametrize("busy_type", ["scan", "metadata"])
def test_a_trash_job_starts_at_once_beside_a_long_main_job(libs, lanes, monkeypatch, busy_type):  # noqa: F811
    """A full scan (holds the Dump for the whole job) or a metadata job (never steps aside) keeps running."""
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)
    started, release = threading.Event(), threading.Event()
    monkeypatch.setitem(jobs.HANDLERS, busy_type, _blocking_handler(started, release))
    with session_scope() as db:
        group, (keep, drop) = _group(db, libs, f"Lanefrog{busy_type}")
    picks = [{"group_id": group, "comic_ids": [drop]}]
    busy = jobs.enqueue(busy_type, {"library_id": -1} if busy_type == "scan" else {})
    try:
        assert started.wait(5)
        trash = jobs.enqueue("trash_duplicates", {"groups": picks, "by": "u"}, dedupe=False, by_owner=True)
        assert _wait(lambda: _job_status(trash) == "done"), "the trash job waited for the main lane"
        assert not release.is_set() and _job_status(busy) == "running"  # the long job still runs
        assert _trashed([keep, drop]) == [False, True]
    finally:
        release.set()
    assert _wait(lambda: _job_status(busy) == "done")


def test_dump_files_of_a_trash_job_wait_for_a_busy_dump_only_once(libs, lanes, monkeypatch):  # noqa: F811
    """A full scan holds the Dump: the first Dump file waits OWNER_INLINE_WAIT and is stored for the dump_actions
    job, the next ones are stored without waiting again; library comics go to the trash at once."""
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)
    monkeypatch.setattr(locks, "OWNER_INLINE_WAIT", 0.5)
    started, release = threading.Event(), threading.Event()
    monkeypatch.setitem(jobs.HANDLERS, "scan", _blocking_handler(started, release))
    shelf = _library_comics(libs, "Patience Shelf", 2)
    dump = [_dump_item(libs, f"Patience Dump {i}")[1] for i in range(6)]
    scan = jobs.enqueue("scan", {"library_id": -1})
    try:
        assert started.wait(5)
        t0 = time.monotonic()
        trash = jobs.enqueue("trash_comics", {"comic_ids": dump + shelf, "with_files": True, "by": "u"},
                             dedupe=False, by_owner=True)
        assert _wait(lambda: _job_status(trash) == "done", 10)
        took = time.monotonic() - t0
        assert took < 0.5 * 3, took  # one wait of 0.5 s, not six
        assert _trashed(shelf) == [True, True] and _trashed(dump) == [False] * 6  # stored for the Dump
        with session_scope() as db:
            assert "waiting for the Dump" in (db.get(Job, trash).message or "")
    finally:
        release.set()
    assert _wait(lambda: _job_status(scan) == "done")
    assert _wait(lambda: all(_trashed(dump)), 10)  # the dump_actions job trashed them once the Dump was free
    _finish(*list(_jobs_of("dump_actions")))


def _jobs_of(job_type: str):
    with session_scope() as db:
        return list(db.scalars(select(Job.id).where(Job.type == job_type)))


def _recording(monkeypatch, job_type: str, spans: list, inner=None):
    """Wraps a handler: (start, end, name) of every run; ``inner`` replaces the real handler."""
    real = inner or jobs.HANDLERS[job_type]

    def run(ctx, params):
        start = time.monotonic()
        try:
            return real(ctx, params)
        finally:
            spans.append((start, time.monotonic(), job_type))
    monkeypatch.setitem(jobs.HANDLERS, job_type, run)


def _apart(spans) -> bool:
    spans = sorted(spans)
    return all(a_end <= b_start for (_s, a_end, _n), (b_start, _e, _m) in zip(spans, spans[1:]))


def test_a_fast_trash_job_waits_for_a_tidy_up_on_the_main_lane(libs, lanes, monkeypatch):  # noqa: F811
    """A tidy-up moves library files for the whole job: the trash job does not touch a file meanwhile; it goes to
    the main lane (tier 1) and runs right after it. An accept on the fast lane is not held up by it."""
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)
    started, release = threading.Event(), threading.Event()
    spans: list = []
    _recording(monkeypatch, "reorganize_folders", spans, _blocking_handler(started, release))
    _recording(monkeypatch, "trash_comics", spans)
    shelf = _library_comics(libs, "Tidy Shelf", 3)
    tidy = jobs.enqueue("reorganize_folders", {}, by_owner=True)
    try:
        assert started.wait(5)
        trash = jobs.enqueue("trash_comics", {"comic_ids": shelf, "with_files": True, "by": "u"}, dedupe=False,
                             by_owner=True)
        assert _wait(lambda: _job_message(trash) == jobs.WAITING_FOR_FILES)
        with session_scope() as db:
            assert db.get(Job, trash).priority == jobs.TIER_FILES and db.get(Job, trash).status == "queued"
        item_id, comic_id, _path = _dump_item(libs, "Tidy Accept 001")  # the fast lane is free for accepts
        jobs.enqueue("dump_apply", {"item_ids": [item_id]}, dedupe=False)
        time.sleep(0.5)
        assert _trashed(shelf) == [False] * 3  # nothing moved under the tidy-up
    finally:
        release.set()
    assert _wait(lambda: _job_status(tidy) == "done" and _job_status(trash) == "done", 10)
    assert _trashed(shelf) == [True] * 3
    assert len(spans) == 2 and _apart(spans), spans


def test_a_main_lane_file_job_waits_for_a_running_fast_trash_job(libs, lanes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "FOLLOW_UP_QUIET", 3600)
    started, release = threading.Event(), threading.Event()
    spans: list = []
    real_trash = jobs.HANDLERS["trash_comics"]

    def slow_trash(ctx, params):
        started.set()
        release.wait(20)
        return real_trash(ctx, params)

    _recording(monkeypatch, "trash_comics", spans, slow_trash)
    _recording(monkeypatch, "reorganize_folders", spans, lambda ctx, params: "tidied")
    shelf = _library_comics(libs, "Running Shelf", 2)
    trash = jobs.enqueue("trash_comics", {"comic_ids": shelf, "with_files": True, "by": "u"}, dedupe=False,
                         by_owner=True)
    try:
        assert started.wait(5)
        tidy = jobs.enqueue("reorganize_folders", {}, by_owner=True)
        assert _wait(lambda: (jobs.live_state(tidy) or {}).get("message") == jobs.WAITING_FOR_FILES)
        time.sleep(0.3)
        assert _job_status(tidy) == "running" and not any(n == "reorganize_folders" for *_x, n in spans)
    finally:
        release.set()
    assert _wait(lambda: _job_status(tidy) == "done" and _job_status(trash) == "done", 10)
    assert _trashed(shelf) == [True, True]
    assert len(spans) == 2 and _apart(spans), spans


def _job_message(job_id: int) -> str | None:
    with session_scope() as db:
        return db.get(Job, job_id).message


def test_a_dump_copy_skipped_for_a_busy_dump_can_be_retried(libs, monkeypatch):  # noqa: F811
    """trash_duplicates: a Dump copy skipped because a long job kept the Dump is a failed item (Retry failed
    items), and with short patience the next Dump copy does not wait again."""
    from app.models import DuplicateGroup, DuplicateMember
    from app.services.duplicates import trash_selected

    monkeypatch.setattr(locks, "DUMP_LOCK_WAIT", 0.3)
    dumps = [_dump_item(libs, f"Busy Dump Copy {i}")[1] for i in range(3)]
    with session_scope() as db:
        shelf = import_file(db, make_cbz(libs / "Comics" / "Busy Shelf" / "Busy Shelf 001.cbz"))
        groups = []
        for i, cid in enumerate(dumps):
            g = DuplicateGroup(reason="same_issue", signature=f"same_issue:busy{i}")
            g.members = [DuplicateMember(comic_id=cid), DuplicateMember(comic_id=shelf.id)]
            db.add(g)
            db.flush()
            groups.append({"group_id": g.id, "comic_ids": [cid]})
        db.commit()

    class Ctx:
        def __init__(self):
            self.failed = []

        def update(self, **kw):
            pass

        def fail_item(self, item_id, error):
            self.failed.append(item_id)

    holder_has, release = threading.Event(), threading.Event()

    def hold():
        with locks.DUMP_LOCK:
            holder_has.set()
            release.wait(10)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    try:
        assert holder_has.wait(5)
        ctx = Ctx()
        start = time.monotonic()
        with locks.short_patience(), session_scope() as db:
            out = trash_selected(db, groups, ctx)
        took = time.monotonic() - start
    finally:
        release.set()
        t.join(5)
    assert out["trashed"] == 0 and sorted(ctx.failed) == sorted(dumps)
    assert took < 0.3 * 2, took  # one wait, not three
    assert _trashed(dumps) == [False] * 3
