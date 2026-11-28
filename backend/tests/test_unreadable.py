"""0.39: unreadable files are stored with their reason and file stamp, skipped by automatic reads until the file
changes, listed in one place, and leave the list once a retry reads them."""
import os
import time

import pytest

from sqlalchemy import select

from app import jobs
from app.api import admin
from app.db import session_scope
from app.models import Comic, OrganizeItem
from app.services import unreadable
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _leave_no_dump_files(libs):  # noqa: F811
    """These files sit in the shared test Dump without proposals: gone after each test, so later tests' Dump lists
    are not changed by them."""
    yield
    import shutil

    folder = libs / "Dump" / "Unreadable"
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.path.like(str(folder) + "/%"))):
            c.missing = True
    shutil.rmtree(folder, ignore_errors=True)


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


def _old(path, seconds=3600):
    t = time.time() - seconds
    os.utime(path, (t, t))
    return path


def _broken(path, data=b"\0" * 2048):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return _old(path)


def test_reasons_of_typical_failures():
    c = unreadable.classify
    assert c("Corrupt ZIP archive: File is not a zip file", size=0) == unreadable.EMPTY
    assert c("Cannot open RAR: Not a RAR file", size=10, head=b"<html>\r\n<head>") == unreadable.ERROR_PAGE
    assert c("Cannot open RAR: Not a RAR file", size=10, head=b"\0\0\0") == unreadable.NOT_ARCHIVE
    assert c("Corrupt ZIP archive: File is not a zip file", size=10) == unreadable.NOT_ARCHIVE
    assert c("RAR extraction failed: bsdtar: RAR solid archive support unavailable.") == unreadable.RAR_UNSUPPORTED
    assert c("RAR extraction failed: x.JPG: Prefix found: Invalid or incomplete multibyte or wide character") \
        == unreadable.RAR_UNSUPPORTED
    assert c("RAR extraction failed (unrar): CRC failed") == unreadable.RAR_DAMAGED
    assert c("Cannot open PDF: Failed to load document (PDFium: Data format error).") == unreadable.PDF_DAMAGED
    assert c("No pages (images) in the file") == unreadable.NO_PAGES
    assert c("cannot identify image file <_io.BytesIO object at 0x7f>") == unreadable.IMAGE
    assert c("encoding error 5: Image size exceeds WebP limit of 16383 pixels") == unreadable.TOO_LARGE
    assert set(unreadable.REASONS) >= {c("anything else")}


def test_a_saved_error_page_is_recorded_with_stamp_and_listed(libs):  # noqa: F811
    path = _broken(libs / "Dump" / "Unreadable" / "Error Page 001.cbr", b"<html><title>503</title></html>" + b"x" * 999)
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error and comic.read_reason == unreadable.ERROR_PAGE
        st = path.stat()
        assert comic.read_stamp == unreadable.stamp_of(st.st_size, st.st_mtime)
        assert comic.read_failed_at is not None and comic.read_tried_at is not None
        cid = comic.id
        listed = admin.unreadable_files(db=db, user=None)
        row = next(i for i in listed["items"] if i["id"] == cid)
        assert row["in_dump"] and row["reason"] == "error_page" and row["folder"].endswith("Unreadable")
        assert admin.badges(db=db, user=None)["unreadable"] >= 1


def test_automatic_jobs_do_not_read_an_unreadable_file_again(libs, monkeypatch):  # noqa: F811
    from app.services import pages

    path = _broken(libs / "Dump" / "Unreadable" / "Truncated 002.cbz")
    with session_scope() as db:
        cid = import_file(db, path).id
    reads = []

    def no_read(comic, *a, **k):  # other tests' comics are left as they are (not a read error: nothing recorded)
        reads.append(comic.id)
        raise RuntimeError("not read in this test")

    monkeypatch.setattr(pages, "read_pages_direct", no_read)
    jobs.HANDLERS["detect_language"](Ctx(), {})
    jobs.HANDLERS["detect_language"](Ctx(), {"comic_ids": [cid]})
    assert cid not in reads
    with session_scope() as db:  # an unchanged file is not read by a scan either
        comic = db.get(Comic, cid)
        before = comic.read_tried_at
        import_file(db, path)
        assert db.get(Comic, cid).read_tried_at == before


def test_a_job_read_failure_is_kept_so_the_next_run_skips_it(libs, monkeypatch):  # noqa: F811
    """A solid RAR whose listing worked (no scan error) used to fail language detection again and again."""
    from app.services import archive, pages

    path = _old(make_cbz(libs / "Dump" / "Unreadable" / "Solid Like 003.cbz"))
    with session_scope() as db:
        comic = import_file(db, path)
        comic.language = None
        db.commit()
        cid = comic.id
    calls = []

    def failing(*a, **k):
        calls.append(1)
        raise archive.ArchiveError("RAR extraction failed: bsdtar: RAR solid archive support unavailable.")

    monkeypatch.setattr(pages, "read_pages_direct", failing)
    ctx = Ctx()
    jobs.HANDLERS["detect_language"](ctx, {"comic_ids": [cid]})
    assert len(calls) == 1 and ctx.failed
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.read_reason == unreadable.RAR_UNSUPPORTED and comic.read_stamp
    jobs.HANDLERS["detect_language"](Ctx(), {"comic_ids": [cid]})
    assert len(calls) == 1  # not read again


def test_retry_keeps_first_seen_and_a_fixed_file_leaves_the_list(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "_follow_up", lambda *a, **k: None)
    path = _broken(libs / "Dump" / "Unreadable" / "Fixed Later 004.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        cid, first = comic.id, comic.read_failed_at
        db.add(OrganizeItem(comic_id=cid, status="proposed", library_id=comic.library_id))
        db.commit()
    ctx = Ctx()
    jobs.HANDLERS["read_retry"](ctx, {"comic_ids": [cid]})  # still broken: same first seen, new last tried
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.error and comic.read_failed_at == first and comic.read_tried_at >= first
    assert ctx.failed and ctx.failed[0][0] == cid
    st = path.stat()
    make_cbz(path)  # e.g. the user put a good copy there (or a new version reads it now)
    os.utime(path, (st.st_atime, st.st_mtime))
    msg = jobs.HANDLERS["read_retry"](Ctx(), {"comic_ids": [cid]})
    assert msg.startswith("Readable now: 1")
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.error is None and comic.read_reason is None and comic.read_stamp is None
        assert comic.page_count == 3
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
        assert not (item.message or "").startswith("Broken file")
        assert cid not in {i["id"] for i in admin.unreadable_files(db=db, user=None)["items"]}


def test_retry_endpoint_queues_one_job(libs, monkeypatch):  # noqa: F811
    import pytest
    from fastapi import HTTPException

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **k: queued.append((t, p)) or 7)
    with session_scope() as db:
        assert admin.retry_unreadable(admin.RetryUnreadable(all=True), db=db, user=None) == {"job_id": 7}
        admin.retry_unreadable(admin.RetryUnreadable(comic_ids=[3, 2, 3]), db=db, user=None)
        with pytest.raises(HTTPException):
            admin.retry_unreadable(admin.RetryUnreadable(), db=db, user=None)
    assert queued == [("read_retry", {"all": True}), ("read_retry", {"comic_ids": [2, 3]})]


def test_retry_is_resumable_and_not_file_changing():
    assert "read_retry" in jobs.AUTO_RESUME and "read_retry" not in jobs.FILE_CHANGING
