"""0.40 "resilience": failures of this machine or of the database never cost the user a file, a job or a batch."""

import errno
import os
import shutil
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_config
from app.db import session_scope
from app.models import Comic, Library
from app.services import pages, scanner, unreadable
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)


def _old(path, seconds=3600):
    t = time.time() - seconds
    os.utime(path, (t, t))
    return path


@pytest.fixture
def own_lib():
    """A library of its own: a scan here reads only this test's files."""
    root = get_config().library_dir / "Resilience"
    root.mkdir(parents=True, exist_ok=True)
    with session_scope() as db:
        lib = Library(name="Resilience", path=str(root), kind="comic")
        db.add(lib)
        db.flush()
        lib_id = lib.id
    yield lib_id, root
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.library_id == lib_id)):
            db.delete(c)
        db.delete(db.get(Library, lib_id))
    shutil.rmtree(root, ignore_errors=True)


def _scan(lib_id):
    with session_scope() as db:
        return scanner.scan_library(db, db.get(Library, lib_id))


def _row(path):
    with session_scope() as db:
        c = db.scalar(select(Comic).where(Comic.path == str(path)))
        db.expunge(c)
        return c


# F1 -------------------------------------------------------------------------------------------------------------


def test_no_room_for_the_cover_is_no_broken_file_and_the_next_scan_reads_it(own_lib, monkeypatch):
    """store_cover raising ENOSPC kept ``error`` for good (stamp None, not listed, never read again)."""
    lib_id, root = own_lib
    path = _old(make_cbz(root / "Saga 001.cbz"))
    calls = []
    real_store = pages.store_cover

    def full_disk(comic, data):
        calls.append(comic.path)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(pages, "store_cover", full_disk)
    stats = _scan(lib_id)
    assert stats["errors"] == 1 and len(calls) == 1
    comic = _row(path)
    assert comic.error is None and comic.read_stamp is None and comic.read_pending
    with session_scope() as db:
        assert db.scalar(select(Comic.id).where(Comic.id == comic.id, *unreadable.listed())) is None
        # automatic readers wait for the scan to be done again
        assert db.scalar(select(Comic.id).where(Comic.id == comic.id, *unreadable.readable())) is None

    _scan(lib_id)  # still no room: tried again (size and mtime did not change)
    assert len(calls) == 2 and _row(path).read_pending

    monkeypatch.setattr(pages, "store_cover", real_store)
    stats = _scan(lib_id)
    comic = _row(path)
    assert stats["new_or_changed"] == 1 and stats["errors"] == 0
    assert comic.error is None and not comic.read_pending and comic.page_count == 3
    assert pages.cover_path(comic).exists()
    assert _scan(lib_id)["new_or_changed"] == 0  # read: unchanged from now on


def test_a_file_moved_away_while_read_is_read_again_not_marked_broken(own_lib, monkeypatch):
    lib_id, root = own_lib
    path = _old(make_cbz(root / "Moved 001.cbz"))
    real_open = scanner.open_container

    def vanished(p, *a, **k):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(p))

    monkeypatch.setattr(scanner, "open_container", vanished)
    _scan(lib_id)
    comic = _row(path)
    assert comic.error is None and comic.read_pending and comic.read_stamp is None
    monkeypatch.setattr(scanner, "open_container", real_open)
    _scan(lib_id)
    assert not _row(path).read_pending and _row(path).page_count == 3


def test_a_real_read_error_still_sets_the_error(own_lib):
    lib_id, root = own_lib
    path = root / "Broken 001.cbz"
    path.write_bytes(b"\0" * 2048)
    _old(path)
    _scan(lib_id)
    comic = _row(path)
    assert comic.error and comic.read_stamp is not None and not comic.read_pending


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


def test_try_again_with_no_room_is_not_readable_and_says_why(own_lib, monkeypatch):
    from app import jobs

    monkeypatch.setattr(jobs, "_follow_up", lambda *a, **k: None)
    lib_id, root = own_lib
    path = root / "Broken 002.cbz"
    path.write_bytes(b"\0" * 2048)
    _old(path)
    _scan(lib_id)
    cid = _row(path).id
    make_cbz(path)  # a good copy now, with the same mtime
    _old(path)

    def full_disk(comic, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(pages, "store_cover", full_disk)
    ctx = Ctx()
    msg = jobs.HANDLERS["read_retry"](ctx, {"comic_ids": [cid]})
    assert msg.startswith("Readable now: 0") and ctx.failed and "Not read now" in ctx.failed[0][1]
    comic = _row(path)
    assert comic.read_pending and comic.error is None


# F2 -------------------------------------------------------------------------------------------------------------


@pytest.fixture
def locked_final_write(monkeypatch):
    """Makes the commit that ends a job (status done/failed) meet "database is locked" ``fails[0]`` times."""
    from sqlalchemy import event
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    from app import jobs
    from app.models import Job

    fails = [0]

    def before_commit(session):
        for obj in list(session.dirty):
            if isinstance(obj, Job) and obj.status in ("done", "failed") and fails[0] > 0:
                fails[0] -= 1
                raise OperationalError("UPDATE jobs", {}, Exception("database is locked"))

    event.listen(Session, "before_commit", before_commit)
    monkeypatch.setattr(jobs, "CRASH_PAUSE", 0)
    import threading

    monkeypatch.setattr(jobs, "_stop", threading.Event())  # another test may have left the module's event set
    yield fails
    event.remove(Session, "before_commit", before_commit)


@pytest.fixture(autouse=True)
def _drop_test_jobs():
    yield
    from sqlalchemy import delete

    from app.models import Job

    from app import jobs

    with session_scope() as db:
        ids = list(db.scalars(select(Job.id).where(Job.type == "test_resilience")))
        db.execute(delete(Job).where(Job.id.in_(ids)))
    for job_id in ids:  # ids are reused once the rows are gone
        jobs._unfinished.pop(job_id, None)
        jobs._crashed.discard(job_id)


def _job(monkeypatch, runs):
    from app import jobs
    from app.models import Job

    def handler(ctx, params):
        runs.append(ctx.job_id)
        ctx.update(progress=3, total=3)
        return "Handled"

    monkeypatch.setitem(jobs.HANDLERS, "test_resilience", handler)
    with session_scope() as db:
        job = Job(type="test_resilience", params_json="{}", status="queued")
        db.add(job)
        db.flush()
        return job.id


def _job_row(job_id):
    from app.models import Job

    with session_scope() as db:
        job = db.get(Job, job_id)
        return job.status, job.message, job.progress


def test_a_locked_final_status_write_is_written_again(monkeypatch, locked_final_write):
    from app import jobs

    runs = []
    job_id = _job(monkeypatch, runs)
    locked_final_write[0] = 1  # one "database is locked", then the write goes through
    jobs._run(job_id)
    assert runs == [job_id] and _job_row(job_id) == ("done", "Handled", 3)
    assert job_id not in jobs._unfinished


def test_a_job_left_running_by_a_failed_final_write_is_finished_by_the_lane_retry(monkeypatch, locked_final_write):
    """A job stayed "running" until a restart; the lane's retry claimed only queued rows."""
    import queue

    from app import jobs

    runs = []
    job_id = _job(monkeypatch, runs)
    locked_final_write[0] = len(jobs.LOCKED_RETRY_DELAYS) + 1  # every try of the end write fails
    lane: queue.Queue = queue.Queue()
    jobs._run_guarded(job_id, lane)  # the real claim path, through the lane
    assert _job_row(job_id)[0] == "running" and lane.get_nowait() == job_id
    jobs._run_guarded(job_id, lane)  # the lane's retry: the database answers again
    assert lane.empty()
    assert _job_row(job_id) == ("done", "Handled", 3)
    assert runs == [job_id]  # finished with the stored result, not run a second time
    assert job_id not in jobs._unfinished and job_id not in jobs._crashed


def test_a_running_row_without_a_stored_result_is_marked_failed_by_the_retry(monkeypatch):
    from app import jobs

    runs = []
    job_id = _job(monkeypatch, runs)
    with session_scope() as db:
        from app.models import Job

        db.get(Job, job_id).status = "running"  # claimed, then the attempt failed before the handler ran
    jobs._crashed.add(job_id)
    jobs._run(job_id)
    status, message, _ = _job_row(job_id)
    assert status == "failed" and "database was busy" in message and runs == []
    jobs._run(job_id)  # an ordinary second look at a finished row changes nothing
    assert _job_row(job_id)[0] == "failed"


# F3 -------------------------------------------------------------------------------------------------------------


def test_the_watcher_keeps_a_batch_it_could_not_queue(caplog):
    import logging

    from sqlalchemy.exc import OperationalError

    from app import watcher

    batcher = watcher._Batcher(30)
    assert batcher.feed([(1, "/c/a.cbz"), (1, "/c/b.cbz")], 0.0) is None
    batch = batcher.feed([], 31.0)
    assert batch == ["/c/a.cbz", "/c/b.cbz"]
    queued = []

    def locked(job_type, params):
        raise OperationalError("INSERT INTO jobs", {}, Exception("database is locked"))

    with caplog.at_level(logging.INFO, logger="app.watcher"):
        assert not watcher._hand_over(batcher, batch, 31.0, locked)
        batch = batcher.feed([], 32.0)  # due again at the next tick
        assert batch == ["/c/a.cbz", "/c/b.cbz"]
        assert not watcher._hand_over(batcher, batch, 32.0, locked)
        assert batcher.feed([(1, "/c/c.cbz")], 33.0) is None  # a new change waits for its quiet period
        batch = batcher.feed([], 63.0)
        assert batch == ["/c/a.cbz", "/c/b.cbz", "/c/c.cbz"]
        assert watcher._hand_over(batcher, batch, 63.0, lambda t, p: queued.append((t, p)))
    assert queued == [("scan_paths", {"paths": ["/c/a.cbz", "/c/b.cbz", "/c/c.cbz"]})]
    assert not batcher.pending and batcher.feed([], 100.0) is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "cannot queue" in r.message]
    assert len(warnings) == 1  # logged once, not at every tick


# F4 -------------------------------------------------------------------------------------------------------------


@pytest.fixture
def second_writer(monkeypatch):
    """While the scanner reads a file (the archive open, an e-book being read), another connection writes and
    commits with a short timeout: before 0.40 the scanner had flushed the row first and held SQLite's write lock
    for the whole read. Records the order of the session's flushes and the reads."""
    import sqlite3
    from contextlib import contextmanager

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    events: list[str] = []

    def write_now():
        events.append("read")
        con = sqlite3.connect(str(get_config().db_path), timeout=0.3)
        try:
            con.execute("BEGIN IMMEDIATE")  # fails with "database is locked" while the scanner holds the lock
            con.execute("UPDATE libraries SET sort_order = sort_order")
            con.commit()
            events.append("other writer committed")
        finally:
            con.close()

    real_open = scanner.open_container

    @contextmanager
    def slow_open(path, *a, **k):
        with real_open(path, *a, **k) as container:
            write_now()  # a slow archive: another writer comes along meanwhile
            yield container

    real_book = scanner.read_book

    def slow_book(path, *a, **k):
        info = real_book(path, *a, **k)
        write_now()
        return info

    def before_flush(session, ctx, instances):
        events.append("flush")

    def ended(session):  # a transaction that ended holds no lock any more
        events.append("end")

    monkeypatch.setattr(scanner, "open_container", slow_open)
    monkeypatch.setattr(scanner, "read_book", slow_book)
    event.listen(Session, "before_flush", before_flush)
    event.listen(Session, "after_commit", ended)
    event.listen(Session, "after_rollback", ended)
    yield events
    event.remove(Session, "before_flush", before_flush)
    event.remove(Session, "after_commit", ended)
    event.remove(Session, "after_rollback", ended)


def _process(lib_id, path):
    with session_scope() as db:
        comic = scanner.process_file(db, db.get(Library, lib_id), path, path.stat())
        return comic.id


def test_a_new_file_is_read_before_anything_is_written(own_lib, second_writer):
    lib_id, root = own_lib
    path = _old(make_cbz(root / "Slow Solid 001.cbz", pages=4))
    cid = _process(lib_id, path)
    _read_without_lock(second_writer)  # no flush before the read, the lock was free
    assert "flush" in second_writer  # written afterwards
    comic = _row(path)
    assert comic.id == cid and comic.page_count == 4 and comic.error is None
    assert pages.cover_path(comic).exists()  # stored under the row's id, given after the read


def test_a_changed_file_is_read_before_its_row_is_written(own_lib, second_writer):
    lib_id, root = own_lib
    path = _old(make_cbz(root / "Slow Solid 002.cbz", pages=3))
    _process(lib_id, path)
    second_writer.clear()
    make_cbz(path, pages=5)
    _old(path, 1800)
    _process(lib_id, path)
    _read_without_lock(second_writer)
    comic = _row(path)
    assert comic.page_count == 5 and pages.cover_path(comic).exists()


def test_a_scan_commits_per_file_and_reads_each_before_writing(own_lib, second_writer):
    lib_id, root = own_lib
    for n in (3, 4, 5):
        _old(make_cbz(root / f"Slow Solid 01{n}.cbz", pages=n))
    stats = _scan(lib_id)
    assert stats["new_or_changed"] == 3 and stats["errors"] == 0
    assert second_writer.count("other writer committed") == 3


def test_an_e_book_is_read_before_anything_is_written(own_lib, second_writer):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import bookfiles

    lib_id, root = own_lib
    with session_scope() as db:
        db.get(Library, lib_id).kind = "book"
    path = _old(bookfiles.make_epub(root / "Slow Book.epub", "Slow Book", ["A. Writer"]))
    second_writer.clear()  # the library's kind was written above
    cid = _process(lib_id, path)
    _read_without_lock(second_writer)
    comic = _row(path)
    assert comic.id == cid and comic.title == "Slow Book" and pages.cover_path(comic).exists()


# F5 -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["rar", "7z"])
def test_too_many_open_files_is_not_an_unreadable_archive(kind, tmp_path, monkeypatch):
    import py7zr
    import rarfile

    from app.services import archive

    def emfile(*a, **k):
        raise OSError(errno.EMFILE, "Too many open files")

    def eio(*a, **k):
        raise OSError(errno.EIO, "Input/output error")

    target = (rarfile, "RarFile") if kind == "rar" else (py7zr, "SevenZipFile")
    cls = archive.RarContainer if kind == "rar" else archive.SevenZipContainer
    path = tmp_path / f"x.{'cbr' if kind == 'rar' else 'cb7'}"
    path.write_bytes(b"\0" * 64)
    monkeypatch.setattr(*target, emfile)
    with pytest.raises(OSError) as raised:
        cls(path)
    assert not isinstance(raised.value, archive.ArchiveError) and raised.value.errno == errno.EMFILE
    assert not unreadable.is_read_error(raised.value)
    monkeypatch.setattr(*target, eio)  # a bad sector is the file's problem: an unreadable archive, as before
    with pytest.raises(archive.ArchiveError):
        cls(path)


def test_a_rar_the_server_could_not_open_now_is_read_again_by_the_next_scan(own_lib, monkeypatch):
    import rarfile

    lib_id, root = own_lib
    path = root / "Solid 001.cbr"
    path.write_bytes(b"Rar!\x1a\x07\x00" + b"\0" * 64)
    _old(path)

    def emfile(*a, **k):
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(rarfile, "RarFile", emfile)
    _scan(lib_id)
    comic = _row(path)
    assert comic.error is None and comic.read_stamp is None and comic.read_pending


# F6 -------------------------------------------------------------------------------------------------------------


@pytest.fixture
def locked_comic_write():
    """``target["ids"]``: comics whose write meets "database is locked" ``target["fails"]`` times (each time a
    commit carries a change to one of them)."""
    from sqlalchemy import event
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    target = {"ids": set(), "fails": 0, "hit": 0}

    def before_flush(session, ctx, instances):  # SQLite answers "locked" to the first write of the transaction
        if target["fails"] <= 0:
            return
        if any(isinstance(o, Comic) and o.id in target["ids"] for o in list(session.dirty)):
            target["fails"] -= 1
            target["hit"] += 1
            raise OperationalError("UPDATE comics", {}, Exception("database is locked"))

    event.listen(Session, "before_flush", before_flush)
    yield target
    event.remove(Session, "before_flush", before_flush)


def _comics(lib_id, root, names, **values):
    ids = []
    with session_scope() as db:
        lib = db.get(Library, lib_id)
        for name in names:
            c = scanner.process_file(db, lib, _old(make_cbz(root / name)), (root / name).stat())
            for key, value in values.items():
                setattr(c, key, value)
            db.flush()
            ids.append(c.id)
    return ids


def _ai_fill_setup(monkeypatch, calls):
    from app.services import ai_fill

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    answer = {"series": "X", "number": "1", "title": "From the AI", "year": 2011, "month": 4, "publisher": None,
              "summary": "A description the local model took minutes to write. " * 2, "writer": ["Ann Writer"],
              "artist": [], "confidence": 0.8, "notes": None}
    monkeypatch.setattr("app.services.ai.suggest", lambda settings, comic: calls.append(comic.id) or dict(answer))


def test_ai_fill_writes_the_answer_again_after_a_locked_commit(own_lib, monkeypatch, locked_comic_write):
    from app import jobs

    lib_id, root = own_lib
    (cid,) = _comics(lib_id, root, ["Ai Locked 001.cbz"], meta_status="pending", summary=None, title=None)
    calls = []
    _ai_fill_setup(monkeypatch, calls)
    locked_comic_write.update(ids={cid}, fails=1)
    ctx = Ctx()
    msg = jobs.HANDLERS["ai_fill"](ctx, {})
    assert locked_comic_write["hit"] == 1 and calls.count(cid) == 1  # asked once, written on the second try
    assert msg.startswith("Filled") and not any(i == cid for i, _ in ctx.failed)
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.meta_status == "ai" and c.title == "From the AI" and c.summary.startswith("A description")


def test_ai_fill_still_locked_fails_that_comic_only(own_lib, monkeypatch, locked_comic_write):
    from app import jobs

    lib_id, root = own_lib
    cid, other = _comics(lib_id, root, ["Ai Locked 002.cbz", "Ai Free 003.cbz"], meta_status="pending",
                         summary=None, title=None)
    calls = []
    _ai_fill_setup(monkeypatch, calls)
    locked_comic_write.update(ids={cid}, fails=99)
    ctx = Ctx()
    msg = jobs.HANDLERS["ai_fill"](ctx, {})  # before 0.40 the job failed as a whole here
    assert "failed" in msg and any(i == cid and "locked" in e for i, e in ctx.failed)
    with session_scope() as db:
        assert db.get(Comic, cid).meta_status == "pending"  # waits for the next run
        assert db.get(Comic, other).meta_status == "ai"  # the rest of the run went on


def test_detect_language_writes_again_after_a_locked_commit_and_fails_one_comic_at_most(own_lib, monkeypatch,
                                                                                         locked_comic_write):
    from app import jobs

    monkeypatch.setattr("app.services.language.from_page_images", lambda data: "pl")
    lib_id, root = own_lib
    first, second, third = _comics(lib_id, root, ["Lang 001.cbz", "Lang 002.cbz", "Lang 003.cbz"], language=None)
    locked_comic_write.update(ids={first}, fails=1)
    jobs.HANDLERS["detect_language"](Ctx(), {"comic_ids": [first]})
    with session_scope() as db:
        assert db.get(Comic, first).language == "pl"
    locked_comic_write.update(ids={second}, fails=99)
    ctx = Ctx()
    msg = jobs.HANDLERS["detect_language"](ctx, {"comic_ids": [second, third]})
    assert msg.startswith("Detected 1 of 2") and [i for i, _ in ctx.failed] == [second]
    with session_scope() as db:
        assert db.get(Comic, second).language is None and db.get(Comic, third).language == "pl"


def test_metadata_cover_sizes_and_previews_fail_one_comic_not_the_job(own_lib, monkeypatch, locked_comic_write):
    from app import jobs

    monkeypatch.setattr("app.services.comicvine.auto_match", lambda cv, **kw: None)  # nothing found: "unmatched"
    monkeypatch.setattr("app.services.comicvine.ComicVine.__init__", lambda self, key: None)  # no key needed
    lib_id, root = own_lib
    locked, free = _comics(lib_id, root, ["Meta 001.cbz", "Meta 002.cbz"], meta_status="pending",
                           cover_width=None, cover_height=None, preview_json=None)
    locked_comic_write.update(ids={locked}, fails=99)
    ctx = Ctx()
    jobs.HANDLERS["metadata"](ctx, {"comic_ids": [locked, free]})
    assert [i for i, _ in ctx.failed] == [locked]
    ctx = Ctx()
    jobs.HANDLERS["cover_sizes"](ctx, {"comic_ids": [locked, free]})
    assert [i for i, _ in ctx.failed] == [locked]
    ctx = Ctx()
    jobs.HANDLERS["page_previews"](ctx, {"comic_ids": [locked, free]})
    assert [i for i, _ in ctx.failed] == [locked]
    with session_scope() as db:
        a, b = db.get(Comic, locked), db.get(Comic, free)
        assert a.meta_status == "pending" and b.meta_status == "unmatched"
        assert a.cover_width is None and b.cover_width
        assert a.preview_json is None and b.preview_json
    locked_comic_write.update(fails=1)  # one lock, then the database answers: written on the retry
    jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": [locked]})
    with session_scope() as db:
        assert db.get(Comic, locked).meta_status == "unmatched"


def test_ai_fill_with_comicvine_facts_keeps_the_description_over_a_locked_write(own_lib, monkeypatch,
                                                                                 locked_comic_write):
    from sqlalchemy.exc import OperationalError

    from app import jobs, settings_store
    from app.services import ai_comicvine

    lib_id, root = own_lib
    cid, broken = _comics(lib_id, root, ["Cv Ai 001.cbz", "Cv Ai 002.cbz"], meta_status="pending", summary=None)
    calls = []
    _ai_fill_setup(monkeypatch, calls)
    monkeypatch.setattr("app.services.comicvine.ComicVine.__init__", lambda self, key: None)

    def match(db, cv, settings, comic, still=None, overwrite=False):
        if comic.id == broken:  # its own commit (after apply_cv) met a locked database
            raise OperationalError("UPDATE comics", {}, Exception("database is locked"))
        db.commit()  # ComicVine's facts are committed by match itself (nothing to write in this fake)
        comic.summary = "The AI's description from ComicVine's facts."  # minutes of a local model
        return True

    monkeypatch.setattr(ai_comicvine, "match", match)
    with session_scope() as db:
        before = {k: settings_store.get_setting(db, k) for k in ("comicvine_api_key", "comicvine_auto",
                                                                  "metadata_order")}
        settings_store.set_setting(db, "comicvine_api_key", "test-key")
        settings_store.set_setting(db, "comicvine_auto", True)
        settings_store.set_setting(db, "metadata_order", "comicvine_first")  # 0.46: ComicVine's facts first
    try:
        locked_comic_write.update(ids={cid}, fails=1)
        ctx = Ctx()
        msg = jobs.HANDLERS["ai_fill"](ctx, {})
    finally:
        with session_scope() as db:
            for key, value in before.items():
                settings_store.set_setting(db, key, value)
    assert locked_comic_write["hit"] == 1 and "failed" in msg
    assert [i for i, _ in ctx.failed] == [broken], ctx.failed  # the job went on past it
    with session_scope() as db:
        assert db.get(Comic, cid).summary == "The AI's description from ComicVine's facts."
        assert db.get(Comic, broken).meta_status == "pending"


# F4, the other callers of process_file ------------------------------------------------------------------------


def _read_without_lock(events):
    """The file was read while another connection could write, and the session flushed nothing before it."""
    assert "read" in events, events
    at = events.index("read")
    since = events[:at][::-1]
    open_tx = since[:since.index("end")] if "end" in since else since  # the read's own transaction so far
    assert events[at + 1] == "other writer committed" and "flush" not in open_tx, events


def test_refresh_comic_rematch_reads_before_its_pending_change_is_written(own_lib, monkeypatch, second_writer):
    from app import jobs

    monkeypatch.setattr("app.services.comicvine.auto_match", lambda cv, **kw: None)
    monkeypatch.setattr("app.services.comicvine.ComicVine.__init__", lambda self, key: None)
    lib_id, root = own_lib
    (cid,) = _comics(lib_id, root, ["Refresh 001.cbz"], meta_status="matched")
    second_writer.clear()
    jobs.HANDLERS["refresh_comic"](Ctx(), {"comic_id": cid, "rematch": True})  # "pending" set before the read
    _read_without_lock(second_writer)
    with session_scope() as db:
        assert db.get(Comic, cid).meta_status == "unmatched"  # the caller's "pending" reached the match


def test_a_trash_restore_of_a_changed_file_reads_it_before_writing(own_lib, second_writer):
    from app.models import TrashItem
    from app.services import trash

    lib_id, root = own_lib
    (cid,) = _comics(lib_id, root, ["Restored 001.cbz"])
    with session_scope() as db:
        item_id = trash.move_to_trash(db, db.get(Comic, cid)).id
    with session_scope() as db:
        trashed = Path(db.get(TrashItem, item_id).trash_path)
    make_cbz(trashed, pages=6)  # changed while in the trash: the restore reads it again
    _old(trashed, 1800)
    second_writer.clear()
    with session_scope() as db:
        restored = trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        assert restored.id == cid
    _read_without_lock(second_writer)
    comic = _row(root / "Restored 001.cbz")
    assert comic.id == cid and comic.page_count == 6 and not comic.trashed and not comic.missing


def test_a_special_dropped_on_a_series_is_read_before_anything_is_written(own_lib, second_writer):
    from tests.test_file_safety_0_26 import H
    from tests.test_v0_29 import _admin

    lib_id, root = own_lib
    (cid,) = _comics(lib_id, root, ["Dropseries 001.cbz"])
    with session_scope() as db:
        sid = db.get(Comic, cid).series_id
    data = make_cbz(root.parent / "special-src.cbz", pages=2).read_bytes()
    (root.parent / "special-src.cbz").unlink()
    second_writer.clear()
    res = _admin().put(f"/api/series/{sid}/upload", params={"name": "Dropseries Special.cbz", "kind": "special"},
                       content=data, headers=H)
    assert res.status_code == 200, res.text
    _read_without_lock(second_writer)
    special = _row(root / "Dropseries Special.cbz")
    assert special.special and special.series_id == sid and special.page_count == 2


def test_a_format_dropped_on_a_book_is_read_before_anything_is_written(libs, second_writer, tmp_path):
    from tests.test_file_safety_0_26 import H, _pdf
    from tests.test_v0_29 import _admin, _book

    book_id, folder = _book(libs, "Ztest Lockfree")
    pdf = _pdf(tmp_path / "lockfree-src.pdf").read_bytes()
    second_writer.clear()
    res = _admin().put(f"/api/comics/{book_id}/book/upload", params={"name": "x.pdf", "role": "format"},
                       content=pdf, headers=H)
    assert res.status_code == 200, res.text
    _read_without_lock(second_writer)
    with session_scope() as db:
        assert db.get(Comic, res.json()["comic_id"]).book_id == book_id


def test_an_exclusive_job_whose_check_met_a_locked_database_goes_back_to_the_queue(monkeypatch):
    """0.45: an exclusive job waiting for the Dump whose ``_still_running`` check raised "locked" had not run
    its handler, yet the lane's retry marked it failed. It goes back to "queued" and runs later."""
    import queue
    import threading

    from sqlalchemy.exc import OperationalError

    from app import jobs, locks

    runs = []
    job_id = _job(monkeypatch, runs)
    monkeypatch.setattr(jobs, "DUMP_EXCLUSIVE", jobs.DUMP_EXCLUSIVE | {"test_resilience"})
    monkeypatch.setattr(jobs, "CRASH_PAUSE", 0)
    monkeypatch.setattr(jobs, "_stop", threading.Event())
    held, release = threading.Event(), threading.Event()

    def scan():  # another lane holds the Dump: the job waits for it
        with locks.DUMP_LOCK:
            held.set()
            release.wait(5)

    holder = threading.Thread(target=scan, daemon=True)
    holder.start()
    assert held.wait(5)
    threading.Timer(0.2, release.set).start()

    def locked(_job_id):
        raise OperationalError("SELECT jobs", {}, Exception("database is locked"))

    monkeypatch.setattr(jobs, "_still_running", locked)
    lane: queue.Queue = queue.Queue()
    jobs._run_guarded(job_id, lane)
    holder.join(5)
    assert lane.get_nowait() == job_id and runs == []
    monkeypatch.undo()  # the database answers again (and the real _still_running)
    monkeypatch.setitem(jobs.HANDLERS, "test_resilience", lambda ctx, params: runs.append(ctx.job_id) or "Handled")
    monkeypatch.setattr(jobs, "_queue", jobs.PriorityLane())  # where the retry puts it back
    jobs._run(job_id)  # the lane's retry
    assert _job_row(job_id)[0] == "queued" and runs == []  # back in the queue, not failed
    assert jobs._queue.get(timeout=1) == job_id
    jobs._run(job_id)
    assert _job_row(job_id)[0] == "done" and runs == [job_id]
