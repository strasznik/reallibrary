"""0.39 fixes 1-12: each test reproduces a problem (it failed on the code before the fix) and checks the fix."""
import errno
import io
import json
import os
import shutil
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import select, text

from app import jobs
from app.api import admin
from app.db import session_scope
from app.models import Comic
from app.services import archive, unreadable
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


@pytest.fixture(autouse=True)
def _cleanup(libs):  # noqa: F811
    yield
    with session_scope() as db:
        for folder in ("Dump", "Comics"):
            root = libs / folder / "Review"
            for c in db.scalars(select(Comic).where(Comic.path.like(str(root) + "/%"))):
                c.missing = True
            shutil.rmtree(root, ignore_errors=True)


def _old(path, seconds=3600):
    t = time.time() - seconds
    os.utime(path, (t, t))
    return path


def _jpeg(i):
    buf = io.BytesIO()
    Image.new("RGB", (60, 90), (i * 30, 10, 10)).save(buf, "JPEG", comment=b"v039a %d" % i)
    return buf.getvalue()


def _cbz(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    return _old(path)


def _listed_ids(db):
    return {i["id"] for i in admin.unreadable_files(db=db, user=None)["items"]}


# --- 1 ---------------------------------------------------------------------------------------------------------

def test_1_a_full_disk_or_a_bug_is_no_unreadable_file():
    assert not unreadable.is_read_error(OSError(errno.ENOSPC, "No space left on device"))
    assert not unreadable.is_read_error(OSError(errno.EMFILE, "Too many open files"))
    assert not unreadable.is_read_error(MemoryError())
    assert not unreadable.is_read_error(ValueError("a bug of ours"))
    assert not unreadable.is_read_error(IndexError(3))
    assert unreadable.is_read_error(OSError(errno.EIO, "Input/output error"))
    assert unreadable.is_read_error(OSError("image file is truncated (3 bytes not processed)"))
    assert unreadable.is_read_error(archive.ArchiveError("Corrupt ZIP archive"))


def test_1_a_failed_preview_write_marks_nothing(libs, monkeypatch):  # noqa: F811
    from app.services import previews

    path = _old(make_cbz(libs / "Comics" / "Review" / "Full Disk 001.cbz", pages=8))
    with session_scope() as db:
        cid = import_file(db, path).id

    def no_room(comic):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(previews, "build", no_room)
    jobs.HANDLERS["page_previews"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.error is None and comic.read_stamp is None


def test_1_a_job_read_failure_does_not_hide_the_comic(libs, monkeypatch):  # noqa: F811
    from app.services import pages

    path = _old(make_cbz(libs / "Dump" / "Review" / "Page Broken 002.cbz"))
    with session_scope() as db:
        comic = import_file(db, path)
        comic.language = None
        db.commit()
        cid = comic.id

    def failing(*a, **k):
        raise archive.ArchiveError("RAR extraction failed: bsdtar: RAR solid archive support unavailable.")

    monkeypatch.setattr(pages, "read_sample", failing)
    jobs.HANDLERS["detect_language"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.read_stamp and comic.read_where == "language"
        assert comic.error is None  # still offered (OPDS), accept not blocked, metadata jobs still run
        assert cid in _listed_ids(db)


# --- 2 ---------------------------------------------------------------------------------------------------------

def test_2_retry_reads_every_page_before_a_file_leaves_the_list(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "_follow_up", lambda *a, **k: None)
    path = _cbz(libs / "Dump" / "Review" / "Bad Page 003.cbz",
                [("p01.jpg", _jpeg(1)), ("p02.jpg", _jpeg(2)), ("p03.jpg", b"GARBAGE" * 50), ("p04.jpg", _jpeg(4))])
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error is None and comic.page_count == 4  # listing and cover read fine
        try:
            unreadable.record(comic, archive.ArchiveError("page 3 cannot be decoded"), where="previews")
        except TypeError:  # the older signature
            unreadable.record(comic, archive.ArchiveError("page 3 cannot be decoded"))
        db.commit()
        cid = comic.id
    jobs.HANDLERS["read_retry"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert unreadable.damaged_pages(comic) == [2], "a scan-only retry let the file leave the list"
        assert comic.read_stamp is None  # three of its four pages can be read
        assert cid in _listed_ids(db)


# --- 3 ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("step", [0.1, 0.5, 1.0])
def test_3_fast_jobs_get_a_rate(step):
    from app.services import job_eta as e

    samples = [(i * step, i) for i in range(300)]
    now = 299 * step
    eta = e.rate_eta(samples, 299, 1000, now)
    assert eta is not None
    assert abs(eta - 701 * step) / (701 * step) < 0.05  # 701 steps left at `step` seconds each


# --- 4 ---------------------------------------------------------------------------------------------------------

def test_4_a_member_starting_with_at_is_read_through_the_list(monkeypatch, tmp_path):
    monkeypatch.setattr(archive, "BSDTAR", None)
    monkeypatch.setattr(archive, "UNRAR", "/usr/bin/unrar")
    cmds = []

    def fake(cmd, **_kw):
        cmds.append(cmd)
        after = cmd[cmd.index("--") + 1:]
        assert not any(a.startswith("@") for a in after), cmd  # unrar would take it for a list file
        listed = [a for a in cmd if a.startswith("-n@")]
        assert listed and open(listed[0][3:], encoding="utf-8").read() == "@at.jpg\n"
        if cmd[1] == "x":
            Path(cmd[-1], "@at.jpg").write_bytes(b"page")
        return SimpleNamespace(returncode=0, stdout=b"page", stderr=b"")

    monkeypatch.setattr(archive.subprocess, "run", fake)
    c = archive.RarContainer.__new__(archive.RarContainer)
    c.path = tmp_path / "x.cbr"
    assert c.read("@at.jpg") == b"page"
    c.extract_pages(tmp_path / "out", ["@at.jpg"])
    assert len(cmds) == 2


# --- 5 ---------------------------------------------------------------------------------------------------------

def _locked_once(db, write):
    """write_retrying when the first commit met "database is locked": rolled back, write() runs again."""
    write()
    db.rollback()
    write()
    db.commit()


def test_5_collected_failure_survives_a_retried_write(libs, monkeypatch):  # noqa: F811
    from app.services import collected

    path = _old(make_cbz(libs / "Comics" / "Review" / "Locked TPB v01 (2020).cbz"))
    with session_scope() as db:
        comic = import_file(db, path)
        comic.format, comic.collected_status = "tpb", "pending"
        db.commit()
        cid = comic.id

    def failing(*a, **k):
        raise archive.ArchiveError("RAR extraction failed: Prefix found")

    monkeypatch.setattr(collected, "find_in_file", failing)
    monkeypatch.setattr(jobs, "write_retrying", _locked_once)
    jobs.HANDLERS["collected"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.collected_status == "failed"
        assert comic.read_stamp is not None, "the record was rolled back with the first write"


def test_5_isbn_failure_survives_a_retried_write(libs, monkeypatch):  # noqa: F811
    from app.services import isbn as isbn_svc

    path = _old(make_cbz(libs / "Comics" / "Review" / "Locked ISBN v02 (2020).cbz"))
    with session_scope() as db:
        comic = import_file(db, path)
        comic.format, comic.isbn_checked = "tpb", False
        db.commit()
        cid = comic.id

    def failing(*a, **k):
        raise archive.ArchiveError("Corrupt ZIP archive")

    for name in ("candidates_in_file", "find_in_file", "read_file"):
        if hasattr(isbn_svc, name):
            monkeypatch.setattr(isbn_svc, name, failing)
    monkeypatch.setattr(jobs, "write_retrying", _locked_once)
    jobs.HANDLERS["isbn_read"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.isbn_checked
        assert comic.read_stamp is not None


# --- 6 ---------------------------------------------------------------------------------------------------------

def test_6_a_very_long_pdf_page_renders_within_jpeg_limits(tmp_path):
    import pypdfium2 as pdfium

    path = tmp_path / "strip.pdf"
    doc = pdfium.PdfDocument.new()
    doc.new_page(50, 20000)
    doc.save(str(path))
    with archive.PdfContainer(path) as pdf:
        data = pdf.render(0, target_width=900)
    w, h = Image.open(io.BytesIO(data)).size
    assert h <= 65500 and w * h <= 40_000_000


# --- 7 ---------------------------------------------------------------------------------------------------------

def test_7_an_xml_page_0_behind_another_cover_is_no_page(libs):  # noqa: F811
    from app.services import sidecar

    path = _cbz(libs / "Dump" / "Review" / "Xml Zero 004.cbz",
                [("p000.jpg", b"<?xml version='1.0'?><ComicInfo><Series>Xml Zero</Series></ComicInfo>"),
                 ("p001.jpg", _jpeg(1)), ("p002.jpg", _jpeg(2)), ("p003.jpg", _jpeg(3))])
    # the sidecar's index counts without the XML page (how the app saves it)
    sidecar.sidecar_path(path).write_text(json.dumps({"schema": sidecar.SCHEMA, "cover_page": 1}))
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error is None
        assert json.loads(comic.pages_json) == ["p001.jpg", "p002.jpg", "p003.jpg"]
        assert comic.page_count == 3 and comic.cover_page == 1  # still p002


def test_7_a_readable_comic_keeps_its_pages(libs):  # noqa: F811
    path = _old(make_cbz(libs / "Dump" / "Review" / "Plain 005.cbz", pages=4))
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.page_count == 4 and json.loads(comic.pages_json)[0] == "000.jpg"


# --- 8 ---------------------------------------------------------------------------------------------------------

def test_8_a_member_the_extractor_skipped_silently_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(archive, "BSDTAR", "/usr/bin/bsdtar")
    monkeypatch.setattr(archive, "UNRAR", None)
    monkeypatch.setattr(archive.subprocess, "run",
                        lambda cmd, **_kw: SimpleNamespace(returncode=0, stdout=b"", stderr=b""))  # writes nothing
    c = archive.RarContainer.__new__(archive.RarContainer)
    c.path = tmp_path / "x.cbr"
    with pytest.raises(archive.ArchiveError):
        c.extract_pages(tmp_path / "out", ["001.jpg", "002.jpg"])


# --- 9 ---------------------------------------------------------------------------------------------------------

def test_9_cover_size_failure_is_listed(libs, monkeypatch):  # noqa: F811
    from app.services import pages

    path = _old(make_cbz(libs / "Comics" / "Review" / "Cover Size 006.cbz"))
    with session_scope() as db:
        comic = import_file(db, path)
        comic.cover_width = comic.cover_height = None
        db.commit()
        cid = comic.id

    def failing(*a, **k):
        raise archive.ArchiveError("Corrupt ZIP archive: Bad CRC-32")

    monkeypatch.setattr(pages, "read_page_direct", failing)
    jobs.HANDLERS["cover_sizes"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert (comic.cover_width, comic.cover_height) == (0, 0)
        assert comic.read_stamp is not None and cid in _listed_ids(db)


def test_9_dump_content_hash_failure_is_listed(libs, monkeypatch):  # noqa: F811
    from app.services import hashes

    path = _old(make_cbz(libs / "Dump" / "Review" / "Hash Fail 007.cbz"))
    with session_scope() as db:
        comic = import_file(db, path)
        comic.content_hash = None
        db.commit()
        cid = comic.id

    def failing(*a, **k):
        raise archive.ArchiveError("Corrupt ZIP archive")

    monkeypatch.setattr(hashes, "read_content", failing)
    jobs.HANDLERS["content_hashes"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        assert db.get(Comic, cid).read_stamp is not None


def test_9_reader_extraction_failure_is_listed(libs, monkeypatch):  # noqa: F811
    from app.services import pages

    path = _old(make_cbz(libs / "Comics" / "Review" / "Reader Fail 008.cbz"))
    with session_scope() as db:
        comic = import_file(db, path)
        cid, names = comic.id, json.loads(comic.pages_json)

    class Broken:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_pages(self, dest, names, on_progress=None, damaged=None):
            raise archive.ArchiveError("RAR extraction failed: CRC error")

    monkeypatch.setattr(pages, "open_container", lambda p: Broken())
    with session_scope() as db:
        comic = db.get(Comic, cid)
        pages.drop_caches(cid)
        with pytest.raises(archive.ArchiveError):
            pages._ensure_local(comic, names)
    getattr(unreadable, "flush", lambda timeout=5: None)()  # written on a background thread
    with session_scope() as db:
        assert db.get(Comic, cid).read_where == "reader"


# --- 10 --------------------------------------------------------------------------------------------------------

def test_10_a_zip_that_could_not_go_to_the_trash_is_no_unreadable_file(libs):  # noqa: F811
    from app import migrations
    from app.db import get_engine

    path = _old(make_cbz(libs / "Dump" / "Review" / "Unpacked Pack.zip"))
    with session_scope() as db:
        comic = import_file(db, path)
        comic.unpack_status = "extracted"
        comic.error = "Unpacked into Unpacked Pack, but the ZIP could not go to the trash: Permission denied"
        db.commit()
        cid = comic.id
    if hasattr(migrations, "_unreadable"):
        with get_engine().begin() as conn:
            migrations._unreadable(conn)
    with session_scope() as db:
        assert cid not in _listed_ids(db)


# --- 11 --------------------------------------------------------------------------------------------------------

def test_11a_a_file_still_being_copied_is_not_listed(libs):  # noqa: F811
    path = libs / "Dump" / "Review" / "Copying 009.cbz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * 4096)  # changed just now
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error  # as before 0.39: not offered until it reads
        assert comic.read_stamp is None and comic.id not in _listed_ids(db)


def test_11b_a_locked_database_queues_the_retry_again(libs, monkeypatch):  # noqa: F811
    from sqlalchemy.exc import OperationalError

    from app.services import scanner

    path = libs / "Dump" / "Review" / "Locked 010.cbz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * 4096)
    _old(path)
    with session_scope() as db:
        cid = import_file(db, path).id

    def locked(*a, **k):
        raise OperationalError("UPDATE comics", {}, Exception("database is locked"))

    queued = []
    monkeypatch.setattr(scanner, "process_file", locked)
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **k: queued.append((t, p)) or 1)
    msg = jobs.HANDLERS["read_retry"](Ctx(), {"comic_ids": [cid]})
    assert queued == [("read_retry", {"comic_ids": [cid]})] and "queued again" in msg


def test_11c_trash_in_the_list_reports_failures_and_goes_on():
    src = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Unreadable.tsx").read_text()
    body = src[src.index("const trash = async"):src.index("const pickReplacement")]
    assert "await run(" in body and "failed.push" in body


# --- 12 --------------------------------------------------------------------------------------------------------

def test_12_the_badge_count_uses_a_partial_index(libs):  # noqa: F811
    from sqlalchemy import func

    with session_scope() as db:
        q = select(func.count(Comic.id)).where(*unreadable.listed())
        sql = str(q.compile(db.get_bind(), compile_kwargs={"literal_binds": True}))
        plan = " ".join(str(r) for r in db.execute(text("EXPLAIN QUERY PLAN " + sql)))
    assert "ix_comics_unreadable" in plan and "ix_comics_damaged_pages" in plan, plan


def test_12_files_with_an_error_from_before_0_39_are_listed_once(libs):  # noqa: F811
    from app import migrations
    from app.db import get_engine

    path = libs / "Dump" / "Review" / "Old Error 011.cbz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * 4096)
    _old(path)
    with session_scope() as db:
        comic = import_file(db, path)
        comic.read_stamp = comic.read_reason = comic.read_where = None  # as a 0.38 database has it
        db.commit()
        cid = comic.id
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM settings WHERE key = '_unreadable_backfill_done'"))  # as on a 0.38 database
        migrations._unreadable(conn)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.read_stamp == unreadable.stamp_of(comic.file_size, comic.file_mtime)
        assert cid in _listed_ids(db)
