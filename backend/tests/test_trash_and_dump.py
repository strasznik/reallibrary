import io
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.config import get_config
from app.db import create_schema, init_engine, session_scope
from app.models import Comic, Library, ReadProgress, TrashItem, User, utcnow
from app.services import organizer, scanner, trash


def make_cbz(path: Path, pages: int = 3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(pages):
            buf = io.BytesIO()
            # the path in a JPEG comment: every test file has its own pages (the "same pages" gate compares them)
            Image.new("RGB", (60, 90), (i * 40, 20, 20)).save(buf, "JPEG", comment=str(path).encode())
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        zf.writestr("source.txt", str(path))  # every test file has unique bytes
    return path


@pytest.fixture(scope="module")
def libs():
    cfg = get_config()
    init_engine()
    create_schema()
    with session_scope() as db:
        if db.scalar(select(Library.id).limit(1)) is None:
            db.add_all([
                Library(name="Comics", path=str(cfg.library_dir / "Comics"), kind="comic"),
                Library(name="Dump", path=str(cfg.library_dir / "Dump"), kind="comic", is_dump=True),
            ])
        if db.scalar(select(User.id).limit(1)) is None:
            db.add(User(username="u", password_hash="x"))
    return cfg.library_dir


def import_file(db, path: Path) -> Comic:
    lib = scanner.library_for_path(list(db.scalars(select(Library))), path)
    return scanner.process_file(db, lib, path, path.stat())


def test_trash_restore_keeps_metadata_and_progress(libs):
    path = make_cbz(libs / "Comics" / "Marvel" / "Saga" / "Saga v02 (2013) (Digital).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        user = db.scalar(select(User))
        db.add(ReadProgress(user_id=user.id, comic_id=comic.id, page=2, completed=True))
        db.flush()
        item = trash.move_to_trash(db, comic)
        item_id = item.id
    assert not path.exists()
    with session_scope() as db:
        item = db.get(TrashItem, item_id)
        assert Path(item.trash_path).exists()
        restored = trash.restore_item(db, item)
        assert Path(restored.path) == path and path.exists()
        assert restored.series_name == "Saga" and restored.number == "2"
        progress = db.scalar(select(ReadProgress).where(ReadProgress.comic_id == restored.id))
        assert progress is not None and progress.completed
        assert db.get(TrashItem, item_id) is None


def test_a_restore_gives_reading_progress_only_to_accounts_of_that_time(libs):
    """SQLite gives the id of a deleted account to the next one: the reading of the first is not theirs."""
    path = make_cbz(libs / "Comics" / "Lantern" / "Lantern Bay 001 (2001).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        stays, goes = User(username="stays", password_hash="x"), User(username="goes", password_hash="x")
        db.add_all([stays, goes])
        db.flush()
        for user in (stays, goes):
            db.add(ReadProgress(user_id=user.id, comic_id=comic.id, page=2, completed=True, completed_at=utcnow()))
        db.flush()
        item_id, comic_id = trash.move_to_trash(db, comic).id, comic.id
        ids = stays.id, goes.id
    with session_scope() as db:
        db.delete(db.get(User, ids[1]))
    with session_scope() as db:
        db.add(User(id=ids[1], username="new here", password_hash="x"))
    with session_scope() as db:
        trash.restore_item(db, db.get(TrashItem, item_id))
    with session_scope() as db:
        rows = db.scalars(select(ReadProgress).where(ReadProgress.comic_id == comic_id)).all()
        assert [(r.user_id, r.page, r.completed) for r in rows] == [(ids[0], 2, True)]
        for i in ids:
            db.delete(db.get(User, i))


def test_trash_expires_after_retention(libs):
    from app import settings_store

    path = make_cbz(libs / "Comics" / "Old" / "Old Comic 001.cbz")
    with session_scope() as db:
        settings_store.set_setting(db, "trash_retention_days", 7)  # opt-in: the default keeps files
        item = trash.move_to_trash(db, import_file(db, path))
        item.trashed_at = utcnow() - timedelta(days=8)
        trash_file = Path(item.trash_path)
    assert trash_file.exists()
    with session_scope() as db:
        assert trash.has_expired(db)
        count, _freed = trash.purge_expired(db)
        settings_store.set_setting(db, "trash_retention_days", 0)
    assert count == 1 and not trash_file.exists()


def test_dump_keeps_original_file_name(libs):
    path = make_cbz(libs / "Dump" / "Spider-Man Vol. 3 - Big Time (2011) (Digital) (Group).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        item = organizer.propose(db, comic)
        item.publisher = "Marvel"
        organizer.refresh_destination(db, item)
        dest = Path(item.dest_path)
        assert dest.name == path.name  # name kept, only the folder is chosen
        assert dest.parent == libs / "Comics" / "Marvel" / "Spider-Man"
        organizer.apply_item(db, item)
    assert dest.exists() and not path.exists()


def test_forget_missing_and_cleanup(libs):
    from app.models import Tag
    from app.services import maintenance
    from app.services.library import set_tags

    path = make_cbz(libs / "Comics" / "Gone" / "Gone 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        set_tags(db, comic, {"character": ["Orphan Character"]})
        comic_id = comic.id
    path.unlink()
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        scanner.scan_library(db, lib)
        assert db.get(Comic, comic_id).missing
        assert maintenance.forget_missing(db, comic_ids=[comic_id]) == 1
        assert db.get(Comic, comic_id) is None
    with session_scope() as db:
        stats = maintenance.cleanup(db)
    assert stats["tags"] >= 1
    with session_scope() as db:
        assert db.scalar(select(Tag).where(Tag.name == "Orphan Character")) is None


def test_artbook_pdf_in_dump(libs):
    with session_scope() as db:
        if db.scalar(select(Library).where(Library.kind == "artbook")) is None:
            db.add(Library(name="Artbooks", path=str(libs / "Artbooks"), kind="artbook"))
    path = libs / "Dump" / "The Art of Diablo III.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    pages = [Image.new("RGB", (120, 90), (90, 10, 10)) for _ in range(3)]
    pages[0].save(path, save_all=True, append_images=pages[1:], title="The Art of Diablo III",
                  author="Blizzard Entertainment")
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.format == "book"  # an artbook's format is "book"
        assert comic.meta_status == "skipped"  # no ComicVine lookups for artbooks
        assert comic.series_name == "The Art of Diablo III"
        assert comic.publisher_name == "Blizzard Entertainment"
        item = organizer.propose(db, comic)
        assert db.get(Library, item.library_id).kind == "artbook"
        assert Path(item.dest_path).parent == libs / "Artbooks" / "Blizzard Entertainment" / "The Art of Diablo III"


def test_replace_keeps_progress_and_metadata(libs):
    from app.services.replace import replace_from_dump, replacement_candidate

    old = make_cbz(libs / "Comics" / "Image" / "Invincible" / "Invincible 001 (2003).cbr", pages=3)
    with session_scope() as db:
        comic = import_file(db, old)
        comic.summary = "kept"
        user = db.scalar(select(User))
        db.add(ReadProgress(user_id=user.id, comic_id=comic.id, page=2, completed=False))
        comic_id = comic.id
    better = make_cbz(libs / "Dump" / "Invincible 001 (2003) (HD).cbz", pages=5)
    with session_scope() as db:
        dump_comic = import_file(db, better)
        target = replacement_candidate(db, dump_comic)
        assert target is not None and target.id == comic_id
        replaced = replace_from_dump(db, dump_comic, target)
        assert replaced.id == comic_id and replaced.page_count == 5
        assert replaced.path.endswith("Invincible 001 (2003).cbz")  # old name stem, new extension
        assert db.scalar(select(ReadProgress).where(ReadProgress.comic_id == comic_id)).page == 2
        assert replaced.summary == "kept"  # metadata untouched
        assert db.scalar(select(TrashItem).where(TrashItem.reason == "replaced")) is not None
    assert not old.exists() and not better.exists()


def test_write_comicinfo_into_cbz(libs):
    import zipfile as zf_mod

    from app.services.comicinfo_writer import write_into_cbz
    from app.services.library import set_tags

    path = make_cbz(libs / "Comics" / "Image" / "Paper Girls" / "Paper Girls 001 (2015).cbz", pages=4)
    with zf_mod.ZipFile(path, "a") as zf:  # an existing ComicInfo with a field we don't manage
        zf.writestr("ComicInfo.xml", "<ComicInfo><ScanInformation>scanner-x</ScanInformation></ComicInfo>")
    with session_scope() as db:
        comic = import_file(db, path)
        comic.summary = "Four girls, one paper route."
        set_tags(db, comic, {"character": ["Erin Tieng"]})
        assert write_into_cbz(comic) == "written"
        mtime = comic.file_mtime
        assert write_into_cbz(comic) == "unchanged"   # idempotent
    with zf_mod.ZipFile(path) as zf:
        names = zf.namelist()
        xml = zf.read("ComicInfo.xml").decode()
    assert names.count("ComicInfo.xml") == 1 and len([n for n in names if n.endswith(".jpg")]) == 4
    assert "<Series>Paper Girls</Series>" in xml and "<Characters>Erin Tieng</Characters>" in xml
    assert "<ScanInformation>scanner-x</ScanInformation>" in xml  # unmanaged field kept
    assert abs(path.stat().st_mtime - mtime) < 1  # DB fingerprint updated -> no rescan


def test_convert_cb7_to_cbz_then_write(libs):
    import py7zr

    from app.services.comicinfo_writer import convert_to_cbz, write_into_cbz

    path = libs / "Comics" / "DC" / "Swamp Thing" / "Swamp Thing 021 (1984).cb7"
    path.parent.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(path, "w") as zf:
        for i in range(3):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (20, 20 + i * 40, 20)).save(buf, "JPEG")
            zf.writestr(buf.getvalue(), f"{i:03d}.jpg")
    with session_scope() as db:
        comic = import_file(db, path)
        comic_id = comic.id
        user = db.scalar(select(User))
        db.add(ReadProgress(user_id=user.id, comic_id=comic.id, page=1))
        db.flush()
        convert_to_cbz(db, comic)
        assert comic.id == comic_id and comic.file_ext == ".cbz" and comic.page_count == 3
        assert write_into_cbz(comic) == "written"
        assert db.scalar(select(TrashItem).where(TrashItem.reason == "converted")) is not None
    assert not path.exists() and path.with_suffix(".cbz").exists()


def test_identical_file_blocked_on_import(libs):
    import hashlib
    import shutil

    from app.services.organizer import DuplicateFileError, apply_item, ensure_full_hash, propose

    original = make_cbz(libs / "Comics" / "Image" / "Monstress" / "Monstress 001 (2015).cbz", pages=3)
    copy = libs / "Dump" / "Monstress #1.cbz"
    shutil.copy(original, copy)
    with session_scope() as db:
        import_file(db, original)
        dump_comic = import_file(db, copy)
        assert ensure_full_hash(dump_comic) == hashlib.sha256(copy.read_bytes()).hexdigest()
        item = propose(db, dump_comic)
        assert "identical file" in (item.message or "")
        with pytest.raises(DuplicateFileError):
            apply_item(db, item)
        assert copy.exists()  # nothing moved
        apply_item(db, item, allow_duplicate=True)  # "Import anyway"
    assert not copy.exists()



def test_admin_lists_and_converts_cb7(libs):
    import py7zr

    from app import jobs
    from app.api.admin import convertible

    path = libs / "Comics" / "Convert" / "Convert Me 001 (2001).cb7"
    path.parent.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(path, "w") as zf:
        for i in range(2):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (40, 20 + i * 40, 20)).save(buf, "JPEG")
            zf.writestr(buf.getvalue(), f"{i:03d}.jpg")
    with session_scope() as db:
        comic_id = import_file(db, path).id
    with session_scope() as db:
        assert any(x["id"] == comic_id for x in convertible(db, None))

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *a): raise AssertionError(a)

    assert jobs.HANDLERS["convert_cbz"](Ctx(), {"comic_ids": [comic_id]}) == "Converted 1"
    assert jobs.HANDLERS["convert_cbz"](Ctx(), {"comic_ids": [comic_id]}) == "Converted 0"  # idempotent
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert comic.file_ext == ".cbz" and Path(comic.path).exists() and not path.exists()
        assert db.scalar(select(TrashItem).where(TrashItem.file_name == path.name)) is not None  # original kept
        assert not any(x["id"] == comic_id for x in convertible(db, None))



def test_conversion_keeps_the_original_when_the_copy_is_broken(libs, monkeypatch):
    import py7zr

    from app.services import comicinfo_writer
    from app.services.comicinfo_writer import WriteError, convert_to_cbz

    path = libs / "Comics" / "Convert" / "Broken Copy 001 (2001).cb7"
    path.parent.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(path, "w") as zf:
        for i in range(3):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (40, 20 + i * 40, 20)).save(buf, "JPEG")
            zf.writestr(buf.getvalue(), f"{i:03d}.jpg")
    real_write = zipfile.ZipFile.write

    def drop_last_page(self, filename, arcname=None, *a, **kw):  # simulate a copy that lost a page
        if arcname == "002.jpg":
            return None
        return real_write(self, filename, arcname, *a, **kw)

    with session_scope() as db:
        comic = import_file(db, path)
        monkeypatch.setattr(zipfile.ZipFile, "write", drop_last_page)
        with pytest.raises(WriteError, match="missing"):
            convert_to_cbz(db, comic)
        monkeypatch.undo()
        assert path.exists() and comic.file_ext == ".cb7"  # the original stays in place
        assert not path.with_suffix(".cbz").exists() and not any(path.parent.glob(".rc-convert-*"))
        convert_to_cbz(db, comic)  # a sound copy goes through
        assert comic.file_ext == ".cbz" and not path.exists()


def test_cbz_conversion_leaves_dump_files_to_the_dump_checkbox(libs, monkeypatch):
    from fastapi import HTTPException

    from app import jobs
    from app.api import admin
    from app.services import comicinfo_writer

    with session_scope() as db:
        dump = import_file(db, make_cbz(libs / "Dump" / "Convert Dump 001.cbz"))
        lib = import_file(db, make_cbz(libs / "Comics" / "Convert" / "Convert Lib 001.cbz"))
        done = import_file(db, make_cbz(libs / "Comics" / "Convert" / "Convert Done 001.cbz"))
        dump.file_ext = lib.file_ext = ".cbr"  # only the extension matters before the job opens the file
        db.flush()
        ids = {"dump": dump.id, "lib": lib.id, "done": done.id}
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job, params, dedupe=True, **kw: queued.append(params) or 1)
    with session_scope() as db:
        with pytest.raises(HTTPException) as err:
            admin.start_conversion(admin.ConvertIn(comic_ids=[ids["dump"], ids["done"]]), db, None)
        assert err.value.status_code == 400  # a Dump file and an existing CBZ: nothing to convert
        admin.start_conversion(admin.ConvertIn(comic_ids=list(ids.values())), db, None)
    assert queued == [{"comic_ids": [ids["lib"]]}]  # only what the "convertible" list offers

    converted = []
    monkeypatch.setattr(comicinfo_writer, "convert_to_cbz", lambda db, comic: converted.append(comic.id))

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *a): raise AssertionError(a)

    jobs.HANDLERS["convert_cbz"](Ctx(), {"comic_ids": [ids["dump"], ids["lib"]]})  # e.g. an older queued job
    assert converted == [ids["lib"]]
