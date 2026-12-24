"""A ZIP that lands in the Dump holding comics or books is unpacked into a folder there
(checked first, written to a hidden folder, put in place, the ZIP to the trash); a ZIP of images stays a comic, a
book's attachment stays an attachment, anything unsafe or broken stays as it is with the reason."""

import io
import os
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select, update

from app import jobs
from app.db import session_scope
from app.models import Comic, Job, Library, OrganizeItem, TrashItem
from app.services import scanner, trash, unzip
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


class Ctx:
    job_id = 0
    failed: list = []

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


def _page(seed: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 60), (len(seed) * 7 % 255, 30, 30)).save(buf, "JPEG", comment=seed.encode())
    return buf.getvalue()


def _cbz_bytes(seed: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(2):
            zf.writestr(f"{i:03d}.jpg", _page(f"{seed}-{i}"))
    return buf.getvalue()


def _dump(libs) -> Path:  # noqa: F811
    return libs / "Dump"


def _zip(path: Path, members: dict[str, bytes], compression=zipfile.ZIP_STORED) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    old = time.time() - 3600  # copied in an hour ago: complete
    os.utime(path, (old, old))
    return path


def _scan(path: Path) -> int:
    with session_scope() as db:
        return import_file(db, path).id


@pytest.fixture
def run(monkeypatch):
    """Runs the dump_unzip job; the scan_paths job it queues for the new files runs right after it."""
    queued: list[tuple[str, dict]] = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append((job_type, params)) or 0)

    def go(**params):
        Ctx.failed = []
        result = jobs.HANDLERS["dump_unzip"](Ctx(), params)
        for job_type, p in queued:
            if job_type == "scan_paths":
                with session_scope() as db:
                    scanner.scan_paths(db, list(db.scalars(select(Library))), [Path(x) for x in p["paths"]])
        queued.clear()
        return result

    return go


def test_zip_with_a_top_folder_of_cbz_files_is_unpacked_flat_and_trashed(libs, run):  # noqa: F811
    path = _zip(_dump(libs) / "Saga Pack.zip", {"Saga Pack/Saga 001.cbz": _cbz_bytes("s1"),
                                                "Saga Pack/Saga 002.cbz": _cbz_bytes("s2"),
                                                "__MACOSX/._Saga 001.cbz": b"junk", "Saga Pack/.DS_Store": b"x"})
    cid = _scan(path)
    with session_scope() as db:
        assert db.get(Comic, cid).unpack_status == "pending"
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
        assert item is None or item.status != "applied"
    assert "Unpacked: 1" in run()
    folder = _dump(libs) / "Saga Pack"
    names = sorted(p.name for p in folder.iterdir() if not p.name.endswith(".comicvine.json"))  # + the scan's sidecars
    assert names == ["Saga 001.cbz", "Saga 002.cbz"]  # flat, no junk, no marker
    assert not path.exists() and not list(_dump(libs).glob(".rc-unzip-*"))
    with session_scope() as db:
        zip_row = db.get(Comic, cid)
        assert zip_row.trashed and zip_row.unpack_status == "extracted" and zip_row.unpack_note == str(folder)
        item = db.scalar(select(TrashItem).where(TrashItem.comic_id == cid))
        assert item.reason == "extracted" and Path(item.trash_path).exists()
        new = db.scalars(select(Comic).where(Comic.path.like(f"{folder}/%"))).all()
        assert sorted(c.file_name for c in new) == ["Saga 001.cbz", "Saga 002.cbz"]
        assert all(c.page_count == 2 for c in new)  # scanned into the Dump as usual


def test_mixed_subfolders_keep_their_structure(libs, run):  # noqa: F811
    path = _zip(_dump(libs) / "Mixed.zip", {"Vol 1/a.cbz": _cbz_bytes("m1"), "Vol 2/b.cbz": _cbz_bytes("m2"),
                                            "readme.txt": b"hello", "cover.jpg": _page("c")})
    _scan(path)
    run()
    folder = _dump(libs) / "Mixed"
    assert (folder / "Vol 1" / "a.cbz").is_file() and (folder / "Vol 2" / "b.cbz").is_file()
    assert (folder / "readme.txt").read_bytes() == b"hello" and (folder / "cover.jpg").is_file()


def test_a_zip_of_images_is_a_comic_and_stays(libs, run):  # noqa: F811
    path = _zip(_dump(libs) / "Just Pages.zip", {f"{i:03d}.jpg": _page(f"jp{i}") for i in range(3)})
    cid = _scan(path)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.unpack_status is None and comic.page_count == 3 and comic.error is None
    run()
    assert path.exists() and not (_dump(libs) / "Just Pages").exists()


def test_a_book_attachment_zip_is_not_unpacked(libs, run):  # noqa: F811
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import bookfiles

    folder = _dump(libs) / "Books" / "Novel"
    bookfiles.make_epub(folder / "The Novel.epub", "The Novel", ["Ann Writer"], cover=False)
    path = _zip(folder / "The Novel.zip", {"extras/map.pdf": b"%PDF-1.4 x", "extras/bonus.epub": b"PK"})
    cid = _scan(path)
    with session_scope() as db:
        assert db.get(Comic, cid).unpack_status is None
    run()
    assert path.exists() and not (folder / "The Novel").exists()


@pytest.mark.parametrize("name, why", [("../escape.cbz", "Unsafe path"), ("/abs/x.cbz", "Unsafe path"),
                                       ("link.cbz", "symbolic link")])
def test_zip_slip_and_symlinks_are_refused(libs, run, name, why):  # noqa: F811
    path = _dump(libs) / f"Evil {why[:6]} {len(name)}.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("ok.cbz", _cbz_bytes("ok" + name))
        info = zipfile.ZipInfo(name)
        if why == "symbolic link":
            info.external_attr = (0o120777 << 16)
        zf.writestr(info, b"target")
    old = time.time() - 3600
    os.utime(path, (old, old))
    cid = _scan(path)
    run()
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.unpack_status == "failed" and why in comic.unpack_note and why in comic.error
        assert not comic.trashed
    assert path.exists() and not (libs / "escape.cbz").exists() and not list(_dump(libs).glob(".rc-unzip-*"))
    assert not (_dump(libs) / path.stem).exists()


def _encrypt_flags(path: Path) -> None:
    data = bytearray(path.read_bytes())
    for sig, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = data.find(sig)
        while i != -1:
            data[i + offset] |= 0x1
            i = data.find(sig, i + 4)
    path.write_bytes(bytes(data))
    old = time.time() - 3600
    os.utime(path, (old, old))


def test_password_protected_zip_is_reported_not_unpacked(libs, run):  # noqa: F811
    path = _zip(_dump(libs) / "Locked.zip", {"a.cbz": _cbz_bytes("lock")})
    _encrypt_flags(path)
    cid = _scan(path)
    run()
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.unpack_status == "failed" and "password" in comic.unpack_note
    assert path.exists()


def test_zip_bomb_limits(libs, run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(unzip, "RATIO_FROM", 1024)
    path = _zip(_dump(libs) / "Bomb.zip", {"a.cbz": _cbz_bytes("bomb"), "zeros.bin": b"\0" * 2_000_000},
                zipfile.ZIP_DEFLATED)
    cid = _scan(path)
    run()
    with session_scope() as db:
        assert "ZIP bomb" in db.get(Comic, cid).unpack_note
    monkeypatch.setattr(unzip, "MAX_MEMBERS", 1)
    path2 = _zip(_dump(libs) / "Many.zip", {"a.cbz": _cbz_bytes("many1"), "b.cbz": _cbz_bytes("many2")})
    cid2 = _scan(path2)
    run()
    with session_scope() as db:
        assert "Too many files" in db.get(Comic, cid2).unpack_note
    monkeypatch.setattr(unzip, "MAX_MEMBERS", 5000)
    from app.services import upload_guard

    monkeypatch.setattr(upload_guard, "free_bytes", lambda folder: 10 * 1024 ** 3)  # only the floor left
    path3 = _zip(_dump(libs) / "Full Disk.zip", {"a.cbz": _cbz_bytes("full")})
    cid3 = _scan(path3)
    run()
    with session_scope() as db:
        assert "free space" in db.get(Comic, cid3).unpack_note
    assert path.exists() and path2.exists() and path3.exists()


def test_a_taken_name_gets_a_number(libs, run):  # noqa: F811
    (_dump(libs) / "Clash").mkdir(parents=True, exist_ok=True)
    (_dump(libs) / "Clash" / "keep.txt").write_text("mine")
    path = _zip(_dump(libs) / "Clash.zip", {"x.cbz": _cbz_bytes("clash")})
    _scan(path)
    run()
    assert (_dump(libs) / "Clash" / "keep.txt").read_text() == "mine"
    assert (_dump(libs) / "Clash (2)" / "x.cbz").is_file()


def test_a_zip_still_being_copied_waits(libs, run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    path = _zip(_dump(libs) / "Copying.zip", {"c.cbz": _cbz_bytes("copying")})
    now = time.time()
    os.utime(path, (now, now))  # written moments ago
    with session_scope() as db:
        scanner.scan_paths(db, list(db.scalars(select(Library))), [path])
        assert db.scalar(select(Comic).where(Comic.path == str(path))) is None  # left alone, remembered
    assert str(path) not in scanner.copies_done()
    old = now - 3600
    os.utime(path, (old, old))  # the copy finished long ago
    scanner.copies_done()  # first quiet look
    assert str(path) in scanner.copies_done()
    with session_scope() as db:
        scanner.scan_paths(db, list(db.scalars(select(Library))), [path])
    run()
    assert (_dump(libs) / "Copying" / "c.cbz").is_file() and not path.exists()


def test_a_damaged_zip_is_left_untouched_with_its_error(libs, run):  # noqa: F811
    path = _zip(_dump(libs) / "Damaged.zip", {"d.cbz": _cbz_bytes("damaged") * 3})
    data = bytearray(path.read_bytes())
    data[200] ^= 0xFF  # inside the member's bytes: the directory is fine, the CRC is not
    path.write_bytes(bytes(data))
    old = time.time() - 3600
    os.utime(path, (old, old))
    before = path.read_bytes()
    cid = _scan(path)
    run()
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.unpack_status == "failed" and "damaged" in comic.unpack_note.lower()
        assert comic.error.startswith("Not unpacked")
    assert path.read_bytes() == before and not (_dump(libs) / "Damaged").exists()
    assert not list(_dump(libs).glob(".rc-unzip-*"))


def test_restored_zip_comes_back_and_is_not_unpacked_again(libs, run):  # noqa: F811
    path = _zip(_dump(libs) / "Restore Me.zip", {"r.cbz": _cbz_bytes("restore")})
    cid = _scan(path)
    run()
    assert not path.exists()
    with session_scope() as db:
        item = db.scalar(select(TrashItem).where(TrashItem.comic_id == cid))
        restored = trash.restore_item(db, item)
        assert Path(restored.path) == path and path.exists() and restored.unpack_status == "extracted"
    run()
    with session_scope() as db:
        comic = scanner.process_file(db, db.get(Comic, cid).library, path, path.stat(), force=True)
        assert comic.unpack_status == "extracted" and not comic.trashed
    assert path.exists() and not (_dump(libs) / "Restore Me (2)").exists()


def test_an_interrupted_unpack_is_finished_not_repeated(libs, run):  # noqa: F811
    path = _zip(_dump(libs) / "Halfway.zip", {"h.cbz": _cbz_bytes("half")})
    cid = _scan(path)
    temp = unzip.extract(path, cid)
    unzip.publish(temp, path)  # the job stopped right after the folder took its place
    run()
    assert (_dump(libs) / "Halfway" / "h.cbz").is_file() and not (_dump(libs) / "Halfway (2)").exists()
    assert not path.exists() and not (_dump(libs) / "Halfway" / unzip.MARKER).exists()


def test_a_zip_that_is_gone_starts_no_job(libs, monkeypatch):  # noqa: F811
    """Deleted outside the app while nothing watches the Dump: the scheduler looked at it again every minute."""
    path = _zip(_dump(libs) / "Taken Away.zip", {"Taken 001.cbz": _cbz_bytes("t1")})
    cid, kept = _scan(path), path.with_name("elsewhere")
    queued: list[str] = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, *_a, **_kw: queued.append(job_type) or 0)
    with session_scope() as db:
        others = [c.id for c in unzip.pending(db) if c.id != cid]
        db.execute(update(Comic).where(Comic.id.in_(others)).values(unpack_status="failed"))
    path.rename(kept)
    jobs._queue_unzip()
    assert queued == []
    Ctx.failed = []
    assert jobs.HANDLERS["dump_unzip"](Ctx(), {"comic_ids": [cid]}) == "Unpacked: 0"
    assert Ctx.failed == [(cid, jobs.FILE_NOT_THERE)]
    kept.rename(path)
    jobs._queue_unzip()
    assert queued == ["dump_unzip"]


def test_setting_off_keeps_zips_as_they_are(libs, run):  # noqa: F811
    from app import settings_store

    with session_scope() as db:
        settings_store.set_setting(db, "unpack_zips", False)
    try:
        path = _zip(_dump(libs) / "Off.zip", {"o.cbz": _cbz_bytes("off")})
        cid = _scan(path)
        with session_scope() as db:
            assert db.get(Comic, cid).unpack_status is None
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "unpack_zips", True)


def test_a_failed_commit_never_leaves_the_zip_in_the_trash_without_its_item(libs, run, monkeypatch):  # noqa: F811
    """unzip.finish used to move the ZIP to the trash and leave the commit to the caller; a failed commit
    left the ZIP in the trash folder without a trash item. Now the trash commits itself and moves the ZIP back."""
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    from app.services import safe_move

    path = _zip(_dump(libs) / "Commit Pack.zip", {"Commit Pack/Commit 001.cbz": _cbz_bytes("c1"),
                                                  "Commit Pack/Commit 002.cbz": _cbz_bytes("c2")})
    cid = _scan(path)
    armed = {"on": False}
    real_move, real_commit = safe_move.move_file, Session.commit

    def move_file(src, *a, **kw):
        dest = real_move(src, *a, **kw)
        if Path(src) == path:
            armed["on"] = True  # the ZIP just went to the trash folder: its commit fails
        return dest

    def commit(self):
        if armed["on"]:
            armed["on"] = False
            raise OperationalError("COMMIT", {}, Exception("database is locked"))
        return real_commit(self)

    monkeypatch.setattr(safe_move, "move_file", move_file)
    monkeypatch.setattr(Session, "commit", commit)
    run()
    monkeypatch.setattr(Session, "commit", real_commit)
    assert path.is_file()  # back in place
    with session_scope() as db:
        assert db.scalar(select(TrashItem.id).where(TrashItem.comic_id == cid)) is None
        assert not db.get(Comic, cid).trashed
        trash_dir = trash.settings_store.trash_dir(db)
    assert not [p for p in trash_dir.rglob("Commit Pack*.zip")]  # nothing of it in the trash folder
    with session_scope() as db:  # out of the Dump list of the later test files (they count unproposed files)
        for c in db.scalars(select(Comic).where(Comic.path.like(f"{_dump(libs)}/Commit Pack%"))):
            c.missing = True


def test_a_stop_between_two_zips_leaves_the_second_for_the_next_start(libs, monkeypatch):  # noqa: F811
    """The files of the first are scanned at once, and the job goes on with the second after the restart."""
    ids = [_scan(_zip(_dump(libs) / f"Stopped {n}.zip", {f"Stop {n} 001.cbz": _cbz_bytes(f"st{n}")})) for n in (1, 2)]
    asked: list[tuple[str, dict]] = []
    job_id = jobs.enqueue("dump_unzip", {"comic_ids": ids}, dedupe=False)
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: asked.append((job_type, params)) or 0)
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda _ctx: (_dump(libs) / "Stopped 1").is_dir()
                        and not asked)
    jobs._run(job_id)
    assert not (_dump(libs) / "Stopped 2").exists()
    assert [(kind, [Path(p).name for p in params["paths"]]) for kind, params in asked] \
        == [("scan_paths", ["Stop 1 001.cbz"])]
    jobs._run(job_id)
    with session_scope() as db:
        assert db.get(Job, job_id).message == "Unpacked: 2"
    assert (_dump(libs) / "Stopped 2" / "Stop 2 001.cbz").is_file()
