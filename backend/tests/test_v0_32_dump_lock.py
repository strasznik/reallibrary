"""Nothing holds the database's write lock for long.

The Dump list must not propose every Dump file without a proposal inline, in one write transaction (each proposal reads
every other proposal of the Dump several times): every other writer would fail with "database is locked" (the watcher's
scan_paths would drop a file per timeout). Same class: scan_paths must not commit a whole folder at once (an unpacked
ZIP, a folder copied over the network). Plus checks of unpacking, ISBN reading, Diagnostics, special uploads and the ISBN
name clean-up."""

import sqlite3
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import delete, event, func, select
from sqlalchemy.exc import OperationalError

from app import jobs, locks
from app.api import manage
from app.config import get_config
from app.db import get_engine, session_scope
from app.models import Comic, Job, Library, OrganizeItem, Series, Setting
from app.services import dump_cache, organizer, scanner, unzip
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.query_threads import foreground


# --- helpers ----------------------------------------------------------------------------------------------------

def _other_write() -> bool:
    """Another writer (its own connection, no patience): True when it got the write lock at once."""
    conn = sqlite3.connect(get_config().db_path, timeout=0.05)
    try:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('_probe_other_writer', '1')")
        conn.commit()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


@contextmanager
def _counting():
    count = [0]

    def bump(*a, **kw):
        count[0] += foreground()

    event.listen(get_engine(), "before_cursor_execute", bump)
    try:
        yield count
    finally:
        event.remove(get_engine(), "before_cursor_execute", bump)


@contextmanager
def _loads(model):
    seen: list[int] = []

    def on_load(target, context):
        seen.append(target.id)

    event.listen(model, "load", on_load)
    try:
        yield seen
    finally:
        event.remove(model, "load", on_load)


@contextmanager
def _dump_rows(prefix: str, n: int, *, proposed: bool = False, per_series: int = 5):
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        comics = []
        for i in range(n):
            series = f"{prefix} Series {i // per_series}"
            comics.append(Comic(
                path=f"{dump.path}/{prefix}/{series} {i:04}.cbz", library_id=dump.id,
                file_name=f"{series} {i:04}.cbz", file_ext=".cbz", file_size=5000 + i, quick_hash=f"{prefix}q{i}",
                full_hash=f"{prefix}f{i}", content_hash=f"{prefix}c{i}", series_name=series, number=str(i % per_series + 1),
                number_value=float(i % per_series + 1), format="tpb", page_count=150, language="en"))
        db.add_all(comics)
        db.flush()
        if proposed:
            comics_lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
            for c in comics:
                db.add(OrganizeItem(comic_id=c.id, library_id=comics_lib.id, series=c.series_name, number=c.number,
                                    format="tpb", publisher="Pub"))
        db.commit()
        ids = [c.id for c in comics]
    try:
        yield ids
    finally:
        with session_scope() as db:
            db.execute(delete(OrganizeItem).where(OrganizeItem.comic_id.in_(ids)))
            db.execute(delete(Comic).where(Comic.id.in_(ids)))


def _only(ids, monkeypatch):
    pending = organizer.pending_dump_comics
    monkeypatch.setattr(organizer, "pending_dump_comics", lambda db: [c for c in pending(db) if c.id in set(ids)])
    dump_cache.invalidate("test: only this test's files")


def _locked() -> OperationalError:
    return OperationalError("INSERT ...", {}, sqlite3.OperationalError("database is locked"))


@pytest.fixture
def no_jobs(monkeypatch):
    queued: list[tuple[str, dict]] = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append((job_type, params)) or 0)
    return queued


# --- the Dump list --------------------------------------------------------------------------------------------

def test_dump_list_proposes_a_few_queues_the_rest_and_never_blocks_a_writer(libs, monkeypatch):  # noqa: F811
    queued: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda ids=None: queued.append(sorted(ids or [])), raising=False)
    probes: list[bool] = []
    real = manage.propose

    def probing(db, comic):
        probes.append(_other_write())  # between two proposals nothing of the list is open
        return real(db, comic)

    monkeypatch.setattr(manage, "propose", probing)
    # the number of files is what limits this list: on a slow runner the first proposal (cold caches) alone took the
    # whole second, and with one proposal there is no "between two"
    monkeypatch.setattr(manage, "INLINE_SECONDS", 5.0)
    with _dump_rows("Lockl", 500) as ids:
        _only(ids, monkeypatch)
        started = time.monotonic()
        with session_scope() as db:
            out = manage.get_dump(page=1, per_page=100, db=db, user=None)
        elapsed = time.monotonic() - started
        with session_scope() as db:
            proposed = set(db.scalars(select(OrganizeItem.comic_id).where(OrganizeItem.comic_id.in_(ids))))
        assert 1 <= len(proposed) <= manage.INLINE_PROPOSALS
        assert len(probes) >= 2 and all(probes), probes
        assert queued == [sorted(set(ids) - proposed)]  # the rest: the dump_analyze job
        assert out["total"] == 500 and len(out["items"]) >= 100
        waiting = [i for i in out["items"] if i["status"] == "new"]
        assert waiting and all(i["id"] is None for i in waiting)  # shown as "analysing"
        newest = sorted(ids, reverse=True)[:len(proposed)]  # the newest first (same added_at: by list order)
        assert proposed <= set(ids) and len(newest) == len(proposed)
        assert elapsed < 15, elapsed


def test_dump_list_waits_at_most_briefly_for_another_writer(libs, monkeypatch):  # noqa: F811
    queued: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda ids=None: queued.append(sorted(ids or [])), raising=False)
    with _dump_rows("Lockw", 30) as ids:
        _only(ids, monkeypatch)
        holder = sqlite3.connect(get_config().db_path, timeout=1)
        holder.execute("BEGIN IMMEDIATE")  # another writer keeps the database
        try:
            started = time.monotonic()
            with session_scope() as db:
                out = manage.get_dump(page=1, per_page=100, db=db, user=None)
            elapsed = time.monotonic() - started
        finally:
            holder.rollback()
            holder.close()
        assert elapsed < 3, elapsed
        assert out["total"] == 30 and queued == [sorted(ids)]  # nothing written: all to the job
    with session_scope() as db:  # the request's connection went back with the usual patience
        assert db.connection().exec_driver_sql("PRAGMA busy_timeout").scalar() == 30000


def test_queue_dump_analysis_once_per_waiting_job(libs):  # noqa: F811
    with session_scope() as db:  # analyses other tests left waiting (no workers here) would cover these files
        db.execute(delete(Job).where(Job.type == "dump_analyze", Job.status.in_(["queued", "running"])))
    with _dump_rows("Lockj", 3) as ids:
        try:
            first = jobs.queue_dump_analysis(ids)
            assert first is not None
            assert jobs.queue_dump_analysis(ids) is None  # the waiting job covers them (the page polls)
            with session_scope() as db:
                params = db.get(Job, first).params_json
            assert all(str(i) in params for i in ids)
        finally:
            with session_scope() as db:
                db.execute(delete(Job).where(Job.type == "dump_analyze", Job.status == "queued"))


# --- propose() is cheap ---------------------------------------------------------------------------------------

def _propose_cost(comic_id: int) -> tuple[int, int]:
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        with _counting() as queries, _loads(OrganizeItem) as loaded:
            organizer.propose(db, comic)
            db.flush()
        db.rollback()
    return queries[0], len(loaded)


def test_propose_does_not_read_the_whole_dump(libs):  # noqa: F811
    # the cheaper of two runs each: a cache that expires by time (write guard roots, folder cover counts, ...)
    # between the two sizes on a slow runner adds a query or two that have nothing to do with the Dump's size
    with _dump_rows("Costa", 1) as (target,), _dump_rows("Costb", 20, proposed=True):
        small = min(_propose_cost(target), _propose_cost(target))
        with _dump_rows("Costc", 400, proposed=True):
            big = min(_propose_cost(target), _propose_cost(target))
    assert big[1] == small[1] == 0  # no other proposal is loaded (its series is its own)
    assert big[0] <= small[0] + 1, (small, big)


def test_series_key_is_stored_and_follows_edits(libs):  # noqa: F811
    with _dump_rows("Keys", 2, per_series=1) as ids, session_scope() as db:
        items = [organizer.propose(db, db.get(Comic, i)) for i in ids]
        db.flush()
        assert [it.series_key for it in items] == ["keysseries0", "keysseries1"]
        organizer.update_item(db, items[0], {"series": "Keys Series 1"})
        db.flush()
        assert items[0].series_key == "keysseries1"
        siblings = organizer._dump_siblings(db, items[1].comic, {"keysseries1"})
        assert [c.id for _, c in siblings] == [ids[0]]
        db.execute(OrganizeItem.__table__.update().where(OrganizeItem.id == items[0].id).values(series_key=None))
        db.expire_all()
        assert organizer.backfill_series_keys(db) >= 1
        assert db.get(OrganizeItem, items[0].id).series_key == "keysseries1"
        db.rollback()


# --- scan_paths -------------------------------------------------------------------------------------------------

def test_scan_paths_requeues_the_rest_when_the_database_is_locked(libs, monkeypatch, no_jobs):  # noqa: F811
    folder = libs / "Comics" / "Locked Batch"
    files = [make_cbz(folder / f"Locked Batch {i:03}.cbz") for i in range(1, 4)]
    real, calls = scanner.process_file, []

    def flaky(db, library, path, st, **kw):
        calls.append(path)
        if len(calls) == 2:
            raise _locked()
        return real(db, library, path, st, **kw)

    monkeypatch.setattr(scanner, "process_file", flaky)
    ctx = jobs.JobContext(0)
    out = jobs.HANDLERS["scan_paths"](ctx, {"paths": [str(f) for f in files]})
    assert "Database busy; 2 paths queued again" in out
    assert ("scan_paths", {"paths": [str(files[1]), str(files[2])]}) in no_jobs
    assert ctx.state["total"] == 3  # progress per file
    with session_scope() as db:
        assert db.scalar(select(Comic.id).where(Comic.path == str(files[0]))) is not None  # the first one stays


def test_scan_paths_commits_and_locks_per_file_in_a_folder(libs, monkeypatch, no_jobs):  # noqa: F811
    assert "scan_paths" not in jobs.DUMP_EXCLUSIVE
    folder = libs / "Dump" / "Unpacked Folder"
    for i in range(1, 5):
        make_cbz(folder / f"Unpacked {i:03}.cbz")
    real, seen = scanner.process_file, []

    def watched(db, library, path, st, **kw):
        seen.append((_other_write(), locks.DUMP_LOCK._is_owned()))
        return real(db, library, path, st, **kw)

    monkeypatch.setattr(scanner, "process_file", watched)
    ctx = jobs.JobContext(0)
    out = jobs.HANDLERS["scan_paths"](ctx, {"paths": [str(folder)]})
    assert out.startswith("Processed: 4")
    assert seen == [(True, True)] * 4  # each file: the lock of the Dump held, the database free before it
    assert not locks.DUMP_LOCK._is_owned() and ctx.state["total"] == 4


def test_full_scan_reads_files_a_locked_batch_skipped(libs):  # noqa: F811
    """What scan_paths dropped before 0.32 (no row) is read by the next full scan: a file without a row is new."""
    path = make_cbz(libs / "Comics" / "Skipped" / "Skipped 001.cbz")
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        scanner.scan_library(db, lib)
        assert db.scalar(select(Comic.id).where(Comic.path == str(path))) is not None


# --- recovery: un-proposed Dump files always get a job ------------------------------------------------------------

def test_startup_and_quiet_follow_ups_queue_the_analysis(libs, monkeypatch):  # noqa: F811
    calls: list = []
    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda ids=None: calls.append(ids), raising=False)
    monkeypatch.setattr(jobs, "release_items", lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "_queue_dump_actions", lambda: None)
    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 0)
    jobs._recover()
    assert calls == [None]
    with session_scope() as db:
        jobs._follow_up(db, changed=False)  # a resumed scan that found nothing new
    assert calls == [None, None]


def test_unproposed_query_finds_dump_files_without_a_proposal(libs):  # noqa: F811
    with _dump_rows("Unprop", 2) as ids, session_scope() as db:
        found = set(db.scalars(organizer.unproposed_dump_query(db)))
        assert set(ids) <= found
        organizer.propose(db, db.get(Comic, ids[0]))
        db.flush()
        found = set(db.scalars(organizer.unproposed_dump_query(db)))
        assert ids[0] not in found and ids[1] in found
        db.rollback()


# --- unpacking -------------------------------------------------------------------------------------------

@pytest.fixture
def unpack_setting():
    from app import settings_store

    def put(value: bool):
        with session_scope() as db:
            settings_store.set_setting(db, unzip.SETTING, value)

    yield put
    put(True)


def _zip_of_comics(path: Path) -> Path:
    """A ZIP holding two CBZ files (the Dump unpacks it), copied in an hour ago."""
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    data = make_cbz(path.parent / ".inner.cbz").read_bytes()
    (path.parent / ".inner.cbz").unlink()
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Pack/Pack 001.cbz", data + path.name.encode())
        zf.writestr("Pack/Pack 002.cbz", data + b"2" + path.name.encode())
    old = time.time() - 3600
    os.utime(path, (old, old))
    return path


def test_a_pending_zip_is_read_as_a_file_once_unpacking_is_off(libs, unpack_setting, no_jobs):  # noqa: F811
    path = _zip_of_comics(libs / "Dump" / "Off" / "Pack Off.zip")
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.unpack_status == "pending"
        cid = comic.id
    unpack_setting(False)
    from app.api.admin import _read_zips_as_files

    with session_scope() as db:
        _read_zips_as_files(db)
    assert any(t == "scan_paths" and str(path) in p["paths"] for t, p in no_jobs)
    with session_scope() as db:  # the file did not change: read anyway (it was only the placeholder)
        scanner.scan_paths(db, list(db.scalars(select(Library))), [path])
    with session_scope() as db:
        assert db.get(Comic, cid).unpack_status is None


def test_accept_files_a_pending_zip_when_unpacking_is_off(libs, unpack_setting):  # noqa: F811
    path = _zip_of_comics(libs / "Dump" / "OffAccept" / "Pack Accept.zip")
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.unpack_status == "pending"
        item = organizer.propose(db, comic)
        db.commit()
        item_id = item.id
    unpack_setting(False)
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        try:
            organizer.apply_item(db, item, allow_duplicate=True)
        except ValueError as exc:
            assert str(exc) != organizer.UNPACK_PENDING
        else:
            assert item.status == "applied"


def test_unzip_job_removes_leftover_temps_and_marks_unexpected_failures(libs, monkeypatch, no_jobs):  # noqa: F811
    from app.services.disk_cleanup import is_app_temp

    assert is_app_temp(".rc-unzip-0123456789ab")
    path = _zip_of_comics(libs / "Dump" / "Boom" / "Pack Boom.zip")
    leftover = path.parent / ".rc-unzip-deadbeef0001"
    (leftover / "Pack").mkdir(parents=True)
    (leftover / "Pack" / "half.cbz").write_bytes(b"x" * 10)
    with session_scope() as db:
        cid = import_file(db, path).id

    def boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(unzip, "extract", boom)
    out = jobs.HANDLERS["dump_unzip"](jobs.JobContext(0), {"comic_ids": [cid]})
    assert "not unpacked: 1" in out
    assert not leftover.exists()
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.unpack_status == "failed" and "boom" in (comic.unpack_note or "")
        assert cid not in {c.id for c in unzip.pending(db)}  # the scheduler does not queue it every minute


# --- Diagnostics, ISBN reading, special upload, ISBN names ------------------------------------------------

def test_books_outside_books_reads_only_candidate_rows(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        rows = [Comic(path=f"{lib.path}/Plain/p{i}.cbz", library_id=lib.id, file_name=f"p{i}.cbz", file_ext=".cbz",
                      file_size=1, format="issue") for i in range(60)]
        rows.append(Comic(path=f"{lib.path}/Plain/Novel.mobi", library_id=lib.id, file_name="Novel.mobi",
                          file_ext=".mobi", file_size=1, format="book"))
        db.add_all(rows)
        db.commit()
        ids = [c.id for c in rows]
    try:
        with session_scope() as db, _loads(Comic) as loaded:
            found = organizer.books_outside_books(db)
        assert ids[-1] in {c.id for c in found}
        assert not set(ids[:-1]) & set(loaded)  # no plain comic read
    finally:
        with session_scope() as db:
            db.execute(delete(Comic).where(Comic.id.in_(ids)))


def test_pdf_and_epub_books_are_opened_once_for_their_isbn(libs, monkeypatch, tmp_path):  # noqa: F811
    from app.services import archive, books, isbn
    from tests.test_v0_31_isbn import _epub, _pdf_with_text

    opened: list[str] = []
    real_init = archive.PdfContainer.__init__

    def counting(self, path):
        opened.append(str(path))
        real_init(self, path)

    monkeypatch.setattr(archive.PdfContainer, "__init__", counting)
    pdf = _pdf_with_text(tmp_path / "Book.pdf", [["Copyright"], ["ISBN 978-0-306-40615-7"]],
                         keywords="ISBN 9780000000118")
    info = books.read_book(pdf)
    found = isbn.book_candidates(".pdf", info, None)
    assert info.printed.isbns == ("9780306406157",) and not info.printed.sure
    assert found == [("9780000000118", "pdf")]  # beside a known one, only an imprint page's join it
    assert len(opened) == 1  # its pages are read in the same open

    zips: list[str] = []
    real_zip = zipfile.ZipFile.__init__

    def zip_counting(self, file, *a, **kw):
        zips.append(str(file))
        real_zip(self, file, *a, **kw)

    epub = _epub(tmp_path / "Book.epub", [], {"copyright.xhtml": "ISBN 978-0-306-40615-7"})
    monkeypatch.setattr(zipfile.ZipFile, "__init__", zip_counting)
    info = books.read_book(epub)
    found = isbn.book_candidates(".epub", info, None)
    assert ("9780306406157", "epub") in found
    assert zips.count(str(epub)) == 1  # the copyright page read in the same open as the metadata


def test_special_upload_that_fails_to_import_is_undone(libs, monkeypatch):  # noqa: F811
    from app.services import variants

    folder = libs / "Comics" / "Special Series"
    part = make_cbz(folder / ".rc-upload-0123abcd.part")
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        series = Series(library_id=lib.id, name="Special Series", key="specialseries")
        db.add(series)
        db.commit()

        def fails(*a, **kw):
            raise RuntimeError("cannot read")

        monkeypatch.setattr(scanner, "process_file", fails)
        with pytest.raises(RuntimeError):
            variants.add_special(db, series, part, "Special One.cbz")
    assert not (folder / "Special One.cbz").exists()  # a retry gets the same name, not "(2)"
    assert part.exists()  # the request's working file: the request removes it


def test_isbn_name_cleanup_keeps_comics_with_their_kept_apart_series(libs):  # noqa: F811
    from app.services import isbn_names

    with session_scope() as db:
        books = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        made = books is None
        if made:
            books = Library(name="Books32", path=str(libs / "Books32"), kind="book")
            db.add(books)
            db.flush()
        other = Series(library_id=books.id, name="Clean Title", key="cleantitle")
        dirty = Series(library_id=books.id, name="Clean Title (9780000000118)", key="cleantitle9780000000118")
        db.add_all([other, dirty])
        db.flush()
        comic = Comic(path=f"{books.path}/x.epub", library_id=books.id, file_name="x.epub", file_ext=".epub",
                      file_size=1, format="book", series_id=dirty.id, series_name="Clean Title (9780000000118)")
        db.add(comic)
        db.flush()
        isbn_names.clean_names(db)
        assert dirty.key == "cleantitle9780000000118"  # the other series has that name: the two stay apart
        assert comic.series_name == "Clean Title (9780000000118)"  # so the comic does not re-attach elsewhere
        assert comic.isbn == "9780000000118"
        db.rollback()


# --- request handlers write their rows first, files after -----------------------------------------------

def test_tag_delete_writes_sidecars_after_the_commit(libs, monkeypatch):  # noqa: F811
    from app.services import library as library_svc

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        comic = Comic(path=f"{lib.path}/Tagged/t.cbz", library_id=lib.id, file_name="t.cbz", file_ext=".cbz",
                      file_size=1, format="issue")
        db.add(comic)
        db.flush()
        comic.tags.append(library_svc.get_or_create_tag(db, "tag", "Lockprobe"))
        db.commit()
        cid = comic.id
    probes: list[bool] = []
    monkeypatch.setattr(library_svc, "save_sidecar", lambda db, c: probes.append(_other_write()))
    from app.main import app
    from tests.test_delete_tag import H, _client

    client = _client(app, "lockadmin", True)
    res = client.delete("/api/tags", params={"name": "Lockprobe"}, headers=H)
    assert res.status_code == 200, res.text
    assert probes and all(probes)
    with session_scope() as db:
        assert not db.get(Comic, cid).tags
        db.execute(delete(Comic).where(Comic.id == cid))


def test_settings_probe_row_is_harmless(libs):  # noqa: F811
    _other_write()
    with session_scope() as db:
        assert db.scalar(select(func.count(Setting.key)).where(Setting.key == "_probe_other_writer")) == 1
        db.execute(delete(Setting).where(Setting.key == "_probe_other_writer"))


def test_one_broken_file_does_not_stop_the_analysis_nor_loop_it(libs, monkeypatch):  # noqa: F811
    with _dump_rows("Broken", 3, per_series=1) as ids:
        real = organizer.propose

        def flaky(db, comic):
            if comic.id == ids[0]:
                raise RuntimeError("cannot propose")
            return real(db, comic)

        monkeypatch.setattr(organizer, "propose", flaky)
        ctx = jobs.JobContext(0)
        jobs.HANDLERS["dump_analyze"](ctx, {"comic_ids": ids})
        assert [f["id"] for f in ctx.failed] == [ids[0]]
        with session_scope() as db:
            assert set(db.scalars(select(OrganizeItem.comic_id).where(OrganizeItem.comic_id.in_(ids)))) == set(ids[1:])
        queued: list = []
        monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append(params) or 7)
        monkeypatch.setattr(jobs, "_analysis_asked", {})
        assert jobs.queue_dump_analysis([ids[0]]) == 7
        assert jobs.queue_dump_analysis([ids[0]]) is None  # not again within the hour (page polls, scheduler)
