"""Files still being copied are left alone by scans and watcher batches (no row, no error) and read once complete
(a scan during a large copy into the Dump used to store hundreds of "not a zip file" errors). A row
that got an error from a half-written file is read again once the file changed. And a job write that meets
"database is locked" waits and writes again instead of failing the whole job."""

import os
import shutil
import time

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app import jobs
from app.db import session_scope
from app.models import Comic, Library
from app.services import scanner
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def quiet60(monkeypatch):
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    scanner._copying.clear()
    yield
    scanner._copying.clear()


def _age(path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


def _row(db, path):
    return db.scalar(select(Comic).where(Comic.path == str(path)))


def test_scan_skips_files_being_written_and_reads_them_when_done(libs, quiet60, monkeypatch):  # noqa: F811
    folder = libs / "Dump" / "CopyInProgress"
    folder.mkdir(parents=True, exist_ok=True)
    complete = make_cbz(folder / "Copytest Done 001.cbz")
    _age(complete, 600)
    empty = folder / "Copytest Empty 002.cbz"
    empty.write_bytes(b"")
    _age(empty, 600)  # created long ago by the copy, still waiting for its bytes
    partial = folder / "Copytest Partial 003.cbz"
    whole = make_cbz(libs / "staging" / "Copytest Partial 003.cbz")
    partial.write_bytes(whole.read_bytes()[:100])  # half written, changed just now
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        stats = scanner.scan_library(db, dump)
        assert stats.get("copying", 0) >= 2
        assert _row(db, complete) is not None and _row(db, complete).error is None
        assert _row(db, empty) is None and _row(db, partial) is None  # no row, no error
    assert {str(empty), str(partial)} <= set(scanner._copying)

    # the copy goes on: nothing is done yet (the Dump may hold files of other tests)
    assert [p for p in scanner.copies_done() if p.startswith(str(folder))] == []
    # the partial file is complete now and quiet; the first look sees the new size, the second one confirms it
    shutil.copyfile(whole, partial)
    _age(partial, 120)
    assert str(partial) not in scanner.copies_done()
    done = [p for p in scanner.copies_done() if p.startswith(str(folder))]
    assert done == [str(partial)] and str(empty) in scanner._copying  # the empty one keeps waiting

    # the scheduler hands it to a scan_paths job
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or 1)
    scanner.note_copying(partial, partial.stat())  # noted with its final size: done at the next look
    jobs._read_finished_copies()
    assert [kind for kind, _ in queued] == ["scan_paths"] and str(partial) in queued[0][1]["paths"]
    with session_scope() as db:
        scanner.scan_paths(db, list(db.scalars(select(Library))), [partial])
        row = _row(db, partial)
        assert row is not None and row.error is None and row.page_count == 3


def test_watcher_batch_skips_a_file_still_growing(libs, quiet60):  # noqa: F811
    folder = libs / "Dump" / "CopyWatcher"
    fresh = make_cbz(folder / "Copytest Watch 001.cbz")  # mtime: now
    with session_scope() as db:
        out = scanner.scan_paths(db, list(db.scalars(select(Library))), [fresh])
        assert out["processed"] == 0 and _row(db, fresh) is None
    assert str(fresh) in scanner._copying


def test_a_row_with_a_copy_error_is_read_again_once_complete(libs, quiet60):  # noqa: F811
    folder = libs / "Dump" / "CopyError"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "Copytest Broken 001.cbz"
    whole = make_cbz(libs / "staging" / "Copytest Broken 001.cbz")
    path.write_bytes(whole.read_bytes()[:150])
    _age(path, 600)  # an older version's scan read it half written (before this fix)
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        scanner.process_file(db, dump, path, path.stat())
        db.commit()
        assert _row(db, path).error
    shutil.copyfile(whole, path)
    _age(path, 300)  # the copy finished a while ago: other size and mtime
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        scanner.scan_library(db, dump)
        row = _row(db, path)
        assert row.error is None and row.page_count == 3


def test_locked_write_waits_and_writes_again(libs):  # noqa: F811
    calls = []

    def write():
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("UPDATE comics", {}, Exception("database is locked"))

    with session_scope() as db:
        jobs.write_retrying(db, write)
    assert len(calls) == 2

    def broken():
        raise OperationalError("UPDATE comics", {}, Exception("no such column: x"))

    with session_scope() as db, pytest.raises(OperationalError):
        jobs.write_retrying(db, broken)  # only "locked" is waited out

    def always_locked():
        raise OperationalError("UPDATE comics", {}, Exception("database is locked"))

    with session_scope() as db, pytest.raises(OperationalError):
        jobs.write_retrying(db, always_locked)  # gives up after LOCKED_RETRY_DELAYS; the caller records the comic
