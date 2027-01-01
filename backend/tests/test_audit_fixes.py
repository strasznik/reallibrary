"""Regression tests."""

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Library, TrashItem
from app.services import organizer, replace, scanner, sidecar
from app.services.archive import ArchiveError, ZipContainer
from app.watcher import _interesting
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_watcher_keeps_folders_with_dots_in_their_names():
    assert _interesting(None, "/lib/Comics/Marvel/Spider-Man Vol. 1")
    assert _interesting(None, "/lib/Comics/J.R.R. Tolkien")
    assert _interesting(None, "/lib/Comics/Marvel/x.cbz")
    assert not _interesting(None, "/lib/Comics/Marvel/cover.jpg")
    assert not _interesting(None, "/lib/Comics/Marvel/x.cbz.part")
    assert not _interesting(None, "/lib/Comics/.hidden/x.cbz")
    assert not _interesting(None, "/lib/Comics/x.cbz.comicvine.json")


def test_a_library_below_a_hidden_folder_is_watched():
    library = SimpleNamespace(id=1, path="/home/reader/.shares/Comics", kind="comic", is_dump=False, in_place=False)
    assert _interesting(None, "/home/reader/.shares/Comics/Lantern/Lantern 001.cbz", [library])
    assert _interesting(None, "/home/reader/.shares/Comics/Lantern", [library])
    assert not _interesting(None, "/home/reader/.shares/Comics/.hidden/Lantern 001.cbz", [library])
    assert not _interesting(None, "/home/reader/.shares/Comics/Lantern/.Lantern 001.cbz.rc-tmp", [library])
    assert not _interesting(None, "/home/reader/.shares/Other/Lantern 001.cbz", [library])


def test_slash_in_series_name_stays_one_folder(libs):  # noqa: F811
    path = make_cbz(libs / "Dump" / "Batman Superman 001 (2013).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        item = organizer.propose(db, comic)
        organizer.update_item(db, item, {"series": "Batman/Superman", "publisher": "DC"})
        rel = Path(item.dest_path).relative_to(libs / "Comics")
        assert rel.parts == ("DC", "Batman-Superman", path.name)


def test_apply_item_twice_is_a_no_op(libs):  # noqa: F811
    path = make_cbz(libs / "Dump" / "Twice 001 (2020).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        item = organizer.propose(db, comic)
        organizer.update_item(db, item, {"publisher": "Image"})
        organizer.apply_item(db, item)
        moved = Path(comic.path)
        assert moved.exists() and item.status == "applied"
        organizer.apply_item(db, item)  # second click / retry
        assert Path(comic.path) == moved and moved.exists()
        assert not moved.with_name("Twice 001 (2020) (2).cbz").exists()


def test_replace_failure_leaves_the_old_file_in_place(libs, monkeypatch):  # noqa: F811
    old = make_cbz(libs / "Comics" / "Marvel" / "Keep" / "Keep 001.cbz")
    new = make_cbz(libs / "Dump" / "Keep 001 better.cbz")
    with session_scope() as db:
        comic = import_file(db, old)
        comic_id = comic.id
    with session_scope() as db:
        comic = db.get(Comic, comic_id)

        from app.services import safe_move

        real_move = safe_move.move_file

        def boom(src, dest, **kw):  # the final rename of the staged new file fails
            if Path(src).name.startswith(".rc-new") and Path(dest) == old:
                raise OSError("disk full")
            return real_move(src, dest, **kw)

        monkeypatch.setattr(replace.safe_move, "move_file", boom)
        with pytest.raises(OSError):
            replace.replace_file(db, comic, new)
        db.rollback()
    assert old.exists(), "the old file must be back where it was"
    assert not list(old.parent.glob(".rc-new-*")), "no staged copy left behind"
    with session_scope() as db:
        assert db.scalar(select(TrashItem).where(TrashItem.original_path == str(old))) is None
        assert Path(db.get(Comic, comic_id).path) == old


def test_sidecar_is_not_rewritten_for_a_version_bump(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Side" / "Side 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        side = sidecar.sidecar_path(path)
        assert side.exists()
        data = json.loads(side.read_text())
        data["generator"] = "RealLibrary 0.00-older"
        side.write_text(json.dumps(data))
        assert sidecar.write(comic, "comic") is False


def test_extract_refuses_traversal_and_keeps_double_dot_file_names(tmp_path):
    bad = tmp_path / "bad.cbz"
    with zipfile.ZipFile(bad, "w") as zf:
        buf = io.BytesIO()
        Image.new("RGB", (10, 10)).save(buf, "JPEG")
        zf.writestr("../evil.jpg", buf.getvalue())
        zf.writestr("cover..jpg", buf.getvalue())
    dest = tmp_path / "out"
    with ZipContainer(bad) as container:
        with pytest.raises(ArchiveError):
            container.extract_pages(dest, ["../evil.jpg"])
        container.extract_pages(dest, ["cover..jpg"])
    assert not (tmp_path / "evil.jpg").exists()
    assert (dest / "cover..jpg").exists()


def test_scan_survives_a_file_that_vanishes(libs, monkeypatch):  # noqa: F811
    good = make_cbz(libs / "Comics" / "Vanish" / "Good 001.cbz")
    bad = make_cbz(libs / "Comics" / "Vanish" / "Vanish 001.cbz")
    real = scanner.images.quick_hash

    def flaky(path):
        if "Vanish 001" in str(path):
            raise FileNotFoundError(path)
        return real(path)

    monkeypatch.setattr(scanner.images, "quick_hash", flaky)
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        stats = scanner.scan_library(db, lib)
        assert stats["errors"] >= 1
        assert db.scalar(select(Comic).where(Comic.path == str(good))) is not None
        assert db.scalar(select(Comic).where(Comic.path == str(bad))) is None


def test_jobs_see_edits_made_while_they_run(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Fresh" / "Fresh 001.cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
    with session_scope() as job_db:
        comic = job_db.get(Comic, comic_id)  # loaded "at job start"
        with session_scope() as ui_db:  # the user edits meanwhile
            edited = ui_db.get(Comic, comic_id)
            edited.series_name, edited.locked_fields_json = "Edited by hand", json.dumps(["series_name"])
        assert jobs._fresh(job_db, comic)
        assert comic.series_name == "Edited by hand" and "series_name" in comic.locked_fields_json
        with session_scope() as ui_db:  # ... and then throws it away
            ui_db.delete(ui_db.get(Comic, comic_id))
        assert jobs._fresh(job_db, comic) is False


def test_restore_from_trash_keeps_the_id_without_reading_the_archive(libs, monkeypatch):  # noqa: F811
    from app.models import ReadProgress, TrashItem, User
    from app.services import pages, scanner, trash

    path = make_cbz(libs / "Comics" / "Marvel" / "Keeper" / "Keeper 001 (2020).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        comic_id = comic.id
        user = db.scalar(select(User))
        db.add(ReadProgress(user_id=user.id, comic_id=comic_id, page=3))
        db.flush()
        item = trash.move_to_trash(db, comic)
        item_id = item.id
        assert comic.trashed and comic.missing and comic.series_id is None
    with session_scope() as db:
        # hidden everywhere while in the trash, but the row and its progress are still there
        assert db.get(Comic, comic_id).trashed
        assert db.get(ReadProgress, (user.id, comic_id)).page == 3
    opens = []
    original = scanner.open_container
    monkeypatch.setattr(scanner, "open_container", lambda p: opens.append(p) or original(p))
    with session_scope() as db:
        restored = trash.restore_item(db, db.get(TrashItem, item_id))
        assert restored.id == comic_id and not restored.trashed and not restored.missing
        assert Path(restored.path) == path and restored.series_id is not None
        assert db.get(ReadProgress, (user.id, comic_id)).page == 3
        assert pages.cover_path(restored).exists()
        assert db.get(TrashItem, item_id) is None
    assert opens == [], "an unchanged file must not be read again on restore"
    # deleting for good removes the row too
    with session_scope() as db:
        item = trash.move_to_trash(db, db.get(Comic, comic_id))
        trash.delete_item(db, item)
        assert db.get(Comic, comic_id) is None


def test_comicinfo_keeps_page_entries_from_other_tools(libs):  # noqa: F811
    from app.services.comicinfo_writer import build_comicinfo

    existing = b"""<?xml version="1.0"?><ComicInfo><Series>Old</Series>
      <Pages><Page Image="0" Type="FrontCover" /><Page Image="1" Type="Story" Bookmark="Chapter 1" />
      <Page Image="2" Type="Advertisement" /></Pages></ComicInfo>"""
    path = make_cbz(libs / "Comics" / "Pages" / "Pages 001.cbz", pages=4)
    with session_scope() as db:
        comic = import_file(db, path)
        comic.cover_page = 2
        xml = build_comicinfo(comic, existing).decode()
    import xml.etree.ElementTree as ET

    pages_by_image = {p.get("Image"): p.attrib for p in ET.fromstring(xml).find("Pages").findall("Page")}
    assert set(pages_by_image) == {"0", "1", "2"}
    assert pages_by_image["2"]["Type"] == "FrontCover"
    assert "Type" not in pages_by_image["0"]  # the old cover marker is gone
    assert pages_by_image["1"] == {"Image": "1", "Type": "Story", "Bookmark": "Chapter 1"}  # untouched


def test_move_to_library_moves_the_file_and_sidecar(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Marvel" / "Mover" / "Mover 001.cbz")
    with session_scope() as db:
        manga = db.scalar(select(Library).where(Library.name == "Manga"))
        if manga is None:
            manga = Library(name="Manga", path=str(libs / "Manga"), kind="manga")
            db.add(manga)
            db.flush()
        comic = import_file(db, path)
        assert sidecar.sidecar_path(path).exists()
        dest = organizer.move_to_library(db, comic, manga)
        assert dest == libs / "Manga" / "Marvel" / "Mover" / "Mover 001.cbz"
        assert dest.exists() and not path.exists()
        assert sidecar.sidecar_path(dest).exists() and not sidecar.sidecar_path(path).exists()
        assert comic.library_id == manga.id and comic.reading_direction == "rtl"
        # a scan of both libraries now agrees with the database
        for lib in db.scalars(select(Library).where(Library.is_dump.is_(False))):
            scanner.scan_library(db, lib)
        assert db.get(Comic, comic.id).missing is False
