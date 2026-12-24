"""0.39 fixes, second set (1-8): each test reproduces a problem (it failed on the code before the fix) and
checks the fix."""
import errno
import io
import json
import os
import shutil
import time
import zipfile
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic
from app.services import archive, scanner, unreadable
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _cleanup(libs):  # noqa: F811
    yield
    with session_scope() as db:
        for folder in ("Dump", "Comics"):
            root = libs / folder / "Review2"
            for c in db.scalars(select(Comic).where(Comic.path.like(str(root) + "/%"))):
                c.missing = True
            shutil.rmtree(root, ignore_errors=True)


def _old(path, seconds=3600):
    t = time.time() - seconds
    os.utime(path, (t, t))
    return path


def _jpeg(i):
    buf = io.BytesIO()
    Image.new("RGB", (60 + i, 90), (i * 30, 10, 10)).save(buf, "JPEG", comment=b"v039b %d" % i)
    return buf.getvalue()


def _xml_first(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("p000.jpg", "<?xml version='1.0'?><ComicInfo><Series>Xml Zero</Series></ComicInfo>")
        for i in (1, 2, 3):
            zf.writestr(f"p00{i}.jpg", _jpeg(i))
    return _old(path)


def _rescan(db, path):
    lib = scanner.library_for_path(list(db.scalars(select(__import__("app.models", fromlist=["Library"]).Library))), path)
    return scanner.process_file(db, lib, path, path.stat(), force=True)


# --- 1 ---------------------------------------------------------------------------------------------------------

def test_1_a_sidecar_cover_stays_the_same_image_over_rescans(libs):  # noqa: F811
    from app.services import sidecar

    path = _xml_first(libs / "Dump" / "Review2" / "Side Cover 001.cbz")
    sidecar.sidecar_path(path).write_text(json.dumps({"schema": sidecar.SCHEMA, "cover_page": 1}))  # p002
    with session_scope() as db:
        for _ in range(3):
            comic = _rescan(db, path)
            db.commit()
            pages = json.loads(comic.pages_json)
            assert pages == ["p001.jpg", "p002.jpg", "p003.jpg"]
            assert pages[comic.cover_page] == "p002.jpg"


def test_1_a_locked_cover_stays_the_same_image_over_rescans(libs):  # noqa: F811
    path = _xml_first(libs / "Dump" / "Review2" / "Locked Cover 002.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        comic.cover_page = 1  # p002, chosen by hand
        comic.locked_fields_json = json.dumps(["cover_page"])
        from app.services.library import save_sidecar

        save_sidecar(db, comic)  # as the cover chooser does
        db.commit()
        for _ in range(3):
            comic = _rescan(db, path)
            db.commit()
            pages = json.loads(comic.pages_json)
            assert pages == ["p001.jpg", "p002.jpg", "p003.jpg"]  # reading progress keeps its page numbers
            assert pages[comic.cover_page] == "p002.jpg"


def test_1_comicinfo_front_cover_counts_the_archive_pages(libs):  # noqa: F811
    path = libs / "Dump" / "Review2" / "Front Cover 003.cbz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("p000.jpg", "<?xml version='1.0'?><ComicInfo><Series>Front</Series><Pages>"
                                "<Page Image=\"2\" Type=\"FrontCover\"/></Pages></ComicInfo>")
        for i in (1, 2, 3):
            zf.writestr(f"p00{i}.jpg", _jpeg(i))
    _old(path)
    with session_scope() as db:
        for _ in range(2):
            comic = _rescan(db, path)
            db.commit()
            assert json.loads(comic.pages_json)[comic.cover_page] == "p002.jpg"


# --- 2 ---------------------------------------------------------------------------------------------------------

def _rar(tmp_path):
    c = archive.RarContainer.__new__(archive.RarContainer)
    c.path = tmp_path / "x.cbr"
    return c


def test_2_a_full_disk_while_extracting_is_no_broken_archive(monkeypatch, tmp_path):
    monkeypatch.setattr(archive, "BSDTAR", "/usr/bin/bsdtar")
    monkeypatch.setattr(archive, "UNRAR", None)
    monkeypatch.setattr(archive.subprocess, "run", lambda cmd, **_kw: SimpleNamespace(
        returncode=1, stdout=b"", stderr=b"bsdtar: 001.jpg: Write failed: No space left on device"))
    with pytest.raises(OSError) as info:
        _rar(tmp_path).extract_pages(tmp_path / "out", ["001.jpg"])
    assert not isinstance(info.value, archive.ArchiveError)
    assert not unreadable.is_read_error(info.value)


@pytest.mark.parametrize("code", [5, 8, 9])
def test_2_unrar_write_memory_and_create_failures_are_not_counted(monkeypatch, tmp_path, code):
    monkeypatch.setattr(archive, "BSDTAR", None)
    monkeypatch.setattr(archive, "UNRAR", "/usr/bin/unrar")
    monkeypatch.setattr(archive.subprocess, "run",
                        lambda cmd, **_kw: SimpleNamespace(returncode=code, stdout=b"", stderr=b""))
    with pytest.raises(Exception) as info:
        _rar(tmp_path).read("001.jpg")
    assert not unreadable.is_read_error(info.value)


def test_2_a_damaged_archive_still_counts(monkeypatch, tmp_path):
    monkeypatch.setattr(archive, "BSDTAR", None)
    monkeypatch.setattr(archive, "UNRAR", "/usr/bin/unrar")
    monkeypatch.setattr(archive.subprocess, "run",
                        lambda cmd, **_kw: SimpleNamespace(returncode=3, stdout=b"", stderr=b"CRC failed"))
    with pytest.raises(archive.ArchiveError) as info:
        _rar(tmp_path).read("001.jpg")
    assert unreadable.is_read_error(info.value)


def test_2_the_reader_does_not_list_a_file_when_the_cache_disk_is_full(libs, monkeypatch):  # noqa: F811
    from app.services import pages

    path = _xml_first(libs / "Comics" / "Review2" / "Cache Full 004.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        cid, names = comic.id, json.loads(comic.pages_json)

    class Full:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_pages(self, dest, names, on_progress=None, damaged=None):
            raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(pages, "open_container", lambda p: Full())
    with session_scope() as db:
        pages.drop_caches(cid)
        with pytest.raises(OSError):
            pages._ensure_local(db.get(Comic, cid), names)
    getattr(unreadable, "flush", lambda timeout=5: None)()
    with session_scope() as db:
        assert db.get(Comic, cid).read_stamp is None


# --- 3 ---------------------------------------------------------------------------------------------------------

def test_3_decoder_errors_count_as_read_errors():
    import lzma

    import py7zr.exceptions as sevenzip

    assert unreadable.is_read_error(NotImplementedError("That compression method is not supported"))
    assert unreadable.is_read_error(lzma.LZMAError("Corrupt input data"))
    assert unreadable.is_read_error(EOFError("Compressed file ended before the end-of-stream marker was reached"))
    assert unreadable.is_read_error(sevenzip.CrcError(1, 2, "x"))
    assert unreadable.is_read_error(sevenzip.Bad7zFile("not a 7z file"))
    assert not unreadable.is_read_error(NotImplementedError("a method of ours"))


def test_3_a_deflate64_zip_is_listed_by_the_scan(libs, monkeypatch):  # noqa: F811
    path = _xml_first(libs / "Dump" / "Review2" / "Deflate64 005.cbz")
    real_read = zipfile.ZipFile.read

    def deflate64(self, name, pwd=None):
        if name.endswith(".jpg"):
            raise NotImplementedError("That compression method is not supported")
        return real_read(self, name, pwd)

    monkeypatch.setattr(zipfile.ZipFile, "read", deflate64)
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error
        assert comic.read_stamp is not None and comic.read_where == "scan"


# --- 4 ---------------------------------------------------------------------------------------------------------

def test_4_full_page_checks_use_their_own_folder_and_leftovers_go(monkeypatch, tmp_path):
    from app.config import get_config

    assert hasattr(unreadable, "check_root"), "the check unpacked into the reader cache's root"
    root = unreadable._check_root_ready() if hasattr(unreadable, "_check_root_ready") else unreadable.check_root()
    assert root.parent == get_config().reader_root
    leftover = root / ".rc-check-abc123"
    (leftover / "Omnibus").mkdir(parents=True, exist_ok=True)
    (leftover / "Omnibus" / "p1.jpg").write_bytes(b"x" * 100)
    assert unreadable.remove_check_leftovers() == 1 and not leftover.exists()


def test_4_a_retry_job_clears_leftovers_first(monkeypatch):
    called = []
    monkeypatch.setattr(unreadable, "remove_check_leftovers", lambda: called.append(1) or 0)
    jobs.HANDLERS["read_retry"](SimpleNamespace(update=lambda **k: None, fail_item=lambda *a: None),
                                {"comic_ids": [-1]})
    assert called == [1]


# --- 5 ---------------------------------------------------------------------------------------------------------

def _broken_old(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * 4096)
    return _old(path)


def _unstamp(db, cid, error=None):
    comic = db.get(Comic, cid)
    comic.read_stamp = comic.read_reason = comic.read_where = None
    if error is not None:
        comic.error = error
    db.commit()


def test_5_the_backfill_runs_once_and_only_for_read_errors(libs):  # noqa: F811
    from sqlalchemy import text

    from app import migrations
    from app.db import get_engine

    a = _broken_old(libs / "Dump" / "Review2" / "Backfill A 006.cbz")
    b = _broken_old(libs / "Dump" / "Review2" / "Backfill B 007.cbz")
    c = _broken_old(libs / "Dump" / "Review2" / "Backfill C 008.cbz")
    with session_scope() as db:
        ida, idb, idc = (import_file(db, p).id for p in (a, b, c))
        _unstamp(db, ida)  # a 0.38 "not a zip" row: a read error
        _unstamp(db, idb, error="[Errno 28] No space left on device")  # the scanner's, but no read problem
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM settings WHERE key = '_unreadable_backfill_done'"))
        migrations._unreadable(conn)
    with session_scope() as db:
        assert db.get(Comic, ida).read_stamp is not None
        assert db.get(Comic, idb).read_stamp is None
        _unstamp(db, idc)  # an error the scanner left unstamped on purpose after the first start
    with get_engine().begin() as conn:
        migrations._unreadable(conn)  # the next start
    with session_scope() as db:
        assert db.get(Comic, idc).read_stamp is None


# --- 6 ---------------------------------------------------------------------------------------------------------

def test_6_a_job_of_hundreds_of_steps_a_second_gets_a_rate():
    from app.services import job_eta as e

    e.forget(77)
    e.note(77, 0, 100_000, now=0.0)
    t = 0.0
    for i in range(1, 300 * 40):  # 300 steps a second for 40 s
        t = i / 300
        e.note(77, i, None, now=t)
    samples = e.samples_of(77)
    eta = e.rate_eta(samples, 300 * 40 - 1, 100_000, t)
    e.forget(77)
    true = (100_000 - 300 * 40) / 300
    assert eta is not None and abs(eta - true) / true < 0.05


def test_6_after_a_fast_phase_the_slow_recent_steps_decide():
    from app.services import job_eta as e

    samples = [(i * 0.1, i) for i in range(200)] + [(19.9 + i * 10.0, 200 + i) for i in range(1, 11)]
    now = samples[-1][0]
    eta = e.rate_eta(samples, 210, 1000, now)
    true = (1000 - 210) * 10.0
    assert eta is not None and abs(eta - true) / true < 0.15, eta


# --- 7 ---------------------------------------------------------------------------------------------------------

def test_7_jpeg_xl_pages_decode_and_pass_the_full_check(libs):  # noqa: F811
    import subprocess
    import sys

    path = libs / "Comics" / "Review2" / "Jxl Pages 009.cbz"
    path.parent.mkdir(parents=True, exist_ok=True)
    # written in another process: this one must get the JPEG XL decoder from the app itself
    subprocess.run([sys.executable, "-c", (
        "import io, sys, zipfile, pillow_jxl\n"
        "from PIL import Image\n"
        "with zipfile.ZipFile(sys.argv[1], 'w') as zf:\n"
        "    for i in range(3):\n"
        "        b = io.BytesIO(); Image.new('RGB', (64, 96), (i * 60, 20, 20)).save(b, 'JXL')\n"
        "        zf.writestr(f'p{i:02d}.jxl', b.getvalue())\n"), str(path)], check=True)
    _old(path)
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error is None and comic.cover_width == 64
        unreadable.check_pages(comic)  # "Try again" can clear such a file


# --- 8 ---------------------------------------------------------------------------------------------------------

def test_8_the_reader_records_after_releasing_its_lock_and_the_gate(libs, monkeypatch):  # noqa: F811
    from app.services import pages

    path = _xml_first(libs / "Comics" / "Review2" / "Reader Lock 010.cbz")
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

    held = []

    def slow_record(comic_id, error, *, where):
        lock = pages._lock_for(f"extract:{comic_id}")
        free = lock.acquire(blocking=False)
        if free:
            lock.release()
        gate = pages._EXTRACT_GATE.acquire(blocking=False)
        if gate:
            pages._EXTRACT_GATE.release()
        held.append((free, gate))

    monkeypatch.setattr(pages, "open_container", lambda p: Broken())
    monkeypatch.setattr(unreadable, "record_by_id", slow_record)
    with session_scope() as db:
        pages.drop_caches(cid)
        with pytest.raises(archive.ArchiveError):
            pages._ensure_local(db.get(Comic, cid), names)
    getattr(unreadable, "flush", lambda timeout=5: None)()
    assert held == [(True, True)], "the database write waited inside the comic's lock or the gate"


# --- found on the way: a re-attached row keeps no stamp of another version ----------------------------------

def test_a_stale_stamp_goes_when_the_file_fails_again_while_copying(libs):  # noqa: F811
    path = _broken_old(libs / "Dump" / "Review2" / "Stale 011.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.read_stamp is not None
        cid = comic.id
    path.write_bytes(b"\0" * 5000)  # a new copy of it is being written now
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.id == cid and comic.error
        assert comic.read_stamp is None and cid not in {
            i["id"] for i in __import__("app.api.admin", fromlist=["x"]).unreadable_files(db=db, user=None)["items"]}
