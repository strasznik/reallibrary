"""Minimally destructive: the app keeps what the user has. Nothing is deleted, converted or
renamed for good on its own — only on the user's explicit request (trash, duplicates)."""

import zipfile
from datetime import timedelta
from pathlib import Path

from app import settings_store
from app.db import session_scope
from app.models import Comic, TrashItem, utcnow
from app.services import organizer, sidecar, trash
from app.services.comicinfo_writer import ORIGINAL_NAME, write_into_cbz
from app.services.comicvine import CvMetadata
from app.services.library import apply_cv
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_defaults_do_not_delete_convert_or_rename():
    d = settings_store._defaults()
    assert d["trash_retention_days"] == 0 and d["comicinfo_convert"] is False and d["rename_files"] is False


def test_trash_keeps_files_until_the_user_deletes_them(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Keep" / "Keep 001.cbz")
    with session_scope() as db:
        settings_store.set_setting(db, "trash_retention_days", 0)
        item = trash.move_to_trash(db, import_file(db, path))
        item.trashed_at = utcnow() - timedelta(days=400)
        trash_file, item_id = Path(item.trash_path), item.id
    with session_scope() as db:
        assert not trash.has_expired(db)
        assert trash.purge_expired(db) == (0, 0)
        assert trash_file.exists() and db.get(TrashItem, item_id) is not None
        trash.delete_item(db, db.get(TrashItem, item_id))  # the user's explicit "Delete now"
    assert not trash_file.exists()


def test_rename_is_remembered_and_reversible(libs):  # noqa: F811
    path = make_cbz(libs / "Dump" / "Hellboy 03 - Seed of Destruction (1994) (Scan).cbz")
    with session_scope() as db:
        settings_store.set_setting(db, "rename_files", True)
        try:
            comic = import_file(db, path)
            item = organizer.propose(db, comic)
            item.publisher, item.series, item.number, item.year = "Dark Horse", "Hellboy", "3", 1994
            organizer.refresh_destination(db, item)
            organizer.apply_item(db, item)
        finally:
            settings_store.set_setting(db, "rename_files", False)
        renamed = Path(comic.path)
        assert renamed.name != path.name and comic.original_name == path.name
        assert sidecar.read(renamed)["original_name"] == path.name  # survives a database loss
        comic_id = comic.id
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        restored = organizer.restore_original_name(db, comic)
        assert restored.name == path.name and restored.exists() and not renamed.exists()
        assert comic.original_name is None and comic.file_name == path.name
        assert "original_name" not in sidecar.read(restored) and not sidecar.sidecar_path(renamed).exists()


def test_unique_suffix_counts_as_a_rename(libs):  # noqa: F811
    taken = make_cbz(libs / "Comics" / "Unknown Publisher" / "Twins" / "Twins 001.cbz")
    path = make_cbz(libs / "Dump" / "Twins 001.cbz")
    with session_scope() as db:
        import_file(db, taken)
        comic = import_file(db, path)
        item = organizer.propose(db, comic)
        item.series = "Twins"
        organizer.refresh_destination(db, item)
        organizer.apply_item(db, item)
        assert Path(comic.path).name == "Twins 001 (2).cbz" and comic.original_name == "Twins 001.cbz"
        try:
            organizer.restore_original_name(db, comic)
        except FileExistsError:
            pass  # the original name is taken by another file: nothing is overwritten
        else:
            raise AssertionError("restore overwrote or silently skipped an existing file")
        assert Path(comic.path).name == "Twins 001 (2).cbz" and taken.exists()


def test_first_comicinfo_write_keeps_the_foreign_original(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Keep" / "Keep 002.cbz")
    foreign = b"<ComicInfo><Series>Keep</Series><Notes>Tagged with ComicTagger</Notes></ComicInfo>"
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("ComicInfo.xml", foreign)
    with session_scope() as db:
        comic = import_file(db, path)
        comic.summary = "First write."
        assert write_into_cbz(comic) == "written"
        comic.summary = "Second write."
        assert write_into_cbz(comic) == "written"
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        assert names.count(ORIGINAL_NAME) == 1 and names.count("ComicInfo.xml") == 1
        assert zf.read(ORIGINAL_NAME) == foreign
        assert b"Second write." in zf.read("ComicInfo.xml")


def test_our_own_comicinfo_is_not_backed_up(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Keep" / "Keep 003.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        assert write_into_cbz(comic) == "written"  # no ComicInfo.xml before: nothing to keep
        comic.summary = "Changed."
        assert write_into_cbz(comic) == "written"  # the one being replaced is ours
    with zipfile.ZipFile(path) as zf:
        assert ORIGINAL_NAME not in zf.namelist()


def test_comicvine_fills_blanks_unless_allowed_to_overwrite(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Keep" / "Keep Title 004 (2001).cbz")
    meta = CvMetadata(cv_issue_id=1, cv_volume_id=2, series="Keep Me", number="4", title="CV Title", year=2002,
                      publisher="CV Pub", summary="From ComicVine.", creators={"writer": ["A. Writer"]},
                      tags={"character": ["Hero"]})
    with session_scope() as db:
        comic = import_file(db, path)
        assert (comic.series_name, comic.number, comic.year, comic.title) == ("Keep Title", "4", 2001, None)
        apply_cv(db, comic, meta, comic.library, overwrite=False)  # automatic match without consent
        assert (comic.series_name, comic.year) == ("Keep Title", 2001)  # what the file said stays
        assert comic.title == "CV Title" and comic.publisher_name == "CV Pub" and comic.summary == "From ComicVine."
        assert comic.cv_issue_id == 1 and "A. Writer" in comic.creators_json and {t.name for t in comic.tags if t.kind == "character"} == {"Hero"}
        apply_cv(db, comic, meta, comic.library)  # consent given, or a match picked by hand
        assert (comic.series_name, comic.year) == ("Keep Me", 2002)
