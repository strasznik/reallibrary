"""A disk that ignores upper and lower case ("Dc" and "DC" are one folder): a file never stands in its own way, and a new
spelling is really given. Made-up names only."""

import os
import unicodedata
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import Comic, Library, Publisher, ReadProgress, TrashItem, User
from app.services import (audiobooks, disk_cleanup, folder_case, organizer, own_files, reorganize, replace, safe_move,
                          scanner)
from tests.disks import case_ignoring_disk
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture(params=[False, True], ids=["linux", "macos"])
def disk(tmp_path, monkeypatch, request) -> Path:
    root = tmp_path / "disk"
    root.mkdir()
    case_ignoring_disk(monkeypatch, root, renames_case=request.param)
    return root


def _files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
                  and not p.name.endswith(".comicvine.json"))


# --- one entry or two ------------------------------------------------------------------------------------------------

def test_two_spellings_are_one_entry_only_on_such_a_disk(tmp_path, disk):
    for root, one in ((disk, True), (tmp_path / "plain", False)):
        (root / "Dc").mkdir(parents=True)
        (root / "Dc" / "Tide 001.cbz").write_bytes(b"x")
        assert safe_move.same_entry(root / "Dc" / "Tide 001.cbz", root / "DC" / "tide 001.CBZ") is one
        assert safe_move.ignores_case(root / "Dc" / "Tide 001.cbz") is one
        assert safe_move.same_entry(root / "Dc", root / "Dc") and not safe_move.same_entry(root / "Dc", root)


def test_hard_links_and_symlinks_are_entries_of_their_own(tmp_path):
    a, b, c = (tmp_path / n for n in ("tide.cbz", "TIDE.cbz", "link.cbz"))
    a.write_bytes(b"x")
    os.link(a, b)
    c.symlink_to(a)
    assert not safe_move.same_entry(a, b) and not safe_move.same_entry(a, c)
    assert safe_move.move_file(a, b).name == "TIDE (2).cbz" and b.exists()  # as before: never over it


def test_a_hard_link_elsewhere_does_not_hide_that_it_is_one_entry(tmp_path, disk):
    a = disk / "tide.cbz"
    a.write_bytes(b"x")
    os.link(a, disk / "seeded.cbz")
    assert safe_move.same_entry(a, disk / "TIDE.cbz") and not safe_move.same_entry(a, disk / "seeded.cbz")


# --- a new spelling --------------------------------------------------------------------------------------------------

def test_a_file_gets_its_new_spelling(disk):
    src = disk / "tide harbor 001.cbz"
    src.write_bytes(b"x")
    dest = safe_move.move_file(src, disk / "Tide Harbor 001.cbz")
    assert dest.name == "Tide Harbor 001.cbz" and os.listdir(disk) == ["Tide Harbor 001.cbz"]
    assert safe_move.move_file(dest, src, unique=False) == src and os.listdir(disk) == ["tide harbor 001.cbz"]
    assert not audiobooks.pending_moves(safe_move.RESPELL)


def test_a_new_spelling_that_fails_halfway_leaves_the_old_one(tmp_path, monkeypatch):
    disk = tmp_path / "disk"
    disk.mkdir()
    case_ignoring_disk(monkeypatch, disk)
    src = disk / "tide harbor 001.cbz"
    src.write_bytes(b"x")
    real = audiobooks._put

    def fails(a, b, along=None):
        if b.name == "Tide Harbor 001.cbz":
            raise OSError(5, "Input/output error")
        real(a, b, along)

    monkeypatch.setattr(audiobooks, "_put", fails)
    with pytest.raises(OSError):
        safe_move.move_file(src, disk / "Tide Harbor 001.cbz")
    assert os.listdir(disk) == ["tide harbor 001.cbz"] and not audiobooks.pending_moves(safe_move.RESPELL)


def test_a_start_after_a_stop_between_two_spellings_gives_the_name_back(tmp_path, monkeypatch, libs):  # noqa: F811
    disk = tmp_path / "disk"
    disk.mkdir()
    case_ignoring_disk(monkeypatch, disk)
    src = disk / "tide harbor"
    src.mkdir()
    (src / "Tide Harbor 001.cbz").write_bytes(b"x")
    real = audiobooks._put

    class Killed(BaseException):
        pass

    def killed(a, b, along=None):
        if a.name.startswith(safe_move.RESPELL_TEMP):
            raise Killed
        real(a, b, along)

    with monkeypatch.context() as mp:
        mp.setattr(audiobooks, "_put", killed)
        mp.setattr(audiobooks.Move, "undo", lambda self: None)  # the process is gone: nothing puts it back
        with pytest.raises(Killed):
            safe_move.respell(src, disk / "Tide Harbor")
    [hidden] = os.listdir(disk)
    assert hidden.startswith(".rc-name-") and disk_cleanup.is_review(hidden) and not disk_cleanup.is_app_temp(hidden)
    with session_scope() as db:
        assert audiobooks.recover_moves(db, kind=safe_move.RESPELL, done=lambda _data: False) == 1
    assert _files(disk) == ["tide harbor/Tide Harbor 001.cbz"] and not audiobooks.pending_moves(safe_move.RESPELL)


# --- Tidy up folders -------------------------------------------------------------------------------------------------

@pytest.fixture
def shelf(disk):
    """A comics library on such a disk."""
    with session_scope() as db:
        settings_store.set_setting(db, "folder_template", "{publisher}/{series}")
        lib = Library(name="Blind Shelf", path=str(disk), kind="comic", sort_order=60)
        db.add(lib)
        db.flush()
        lib_id = lib.id
    yield lib_id
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.library_id == lib_id)):
            db.delete(c)
        db.flush()
        db.delete(db.get(Library, lib_id))


def _comic(db, path: Path, publisher: str, series: str) -> Comic:
    comic = import_file(db, make_cbz(path))
    comic.publisher_name = publisher
    row = db.scalar(select(Publisher).where(Publisher.name == publisher)) or Publisher(name=publisher)
    db.add(row)
    comic.series.name, comic.series.publisher = series, row
    db.commit()
    return comic


def _tidy(db, lib_id: int) -> tuple[list[tuple[str, str]], dict]:
    preview = [(x["from"], x["to"]) for x in reorganize.plan(db, lib_id)]
    return preview, reorganize.apply(db, lib_id)


def test_tidy_up_spells_the_folders_anew_once(disk, shelf):
    with session_scope() as db:
        reader = User(username="blind-shelf-reader", password_hash="x")
        db.add(reader)
        db.flush()
        for n in (1, 2):
            c = _comic(db, disk / "Tideprint" / "harbor lights" / f"Harbor Lights 00{n}.cbz", "TidePrint", "Harbor Lights")
            db.add(ReadProgress(user_id=reader.id, comic_id=c.id, page=n))
        db.commit()
        ids = sorted(db.scalars(select(Comic.id).where(Comic.library_id == shelf)))
        preview, out = _tidy(db, shelf)
        want = ["TidePrint/Harbor Lights/Harbor Lights 001.cbz", "TidePrint/Harbor Lights/Harbor Lights 002.cbz"]
        assert [to for _from, to in preview] == want == _files(disk)  # the preview is what happens
        assert (out["moved"], out["failed"], out["renamed"]) == (2, 0, 0)
        assert sorted(db.scalars(select(Comic.path).where(Comic.library_id == shelf))) == [str(disk / w) for w in want]
        scanner.scan_library(db, db.get(Library, shelf))
        assert _tidy(db, shelf) == ([], {"moved": 0, "failed": 0, "planned": 0, "renamed": 0, "variants_moved": 0})
        assert _files(disk) == want
        assert sorted(db.scalars(select(Comic.id).where(Comic.library_id == shelf, Comic.missing.is_(False)))) == ids
        assert sorted(db.scalars(select(ReadProgress.page).where(ReadProgress.user_id == reader.id))) == [1, 2]
        db.delete(db.get(User, reader.id))


def test_a_folder_two_publishers_share_keeps_its_spelling(disk, shelf):
    with session_scope() as db:
        _comic(db, disk / "tideprint" / "Harbor Lights" / "Harbor Lights 001.cbz", "TidePrint", "Harbor Lights")
        _comic(db, disk / "tideprint" / "old reef" / "Old Reef 001.cbz", "TIDEPRINT", "Old Reef")
        for _run in range(2):
            _tidy(db, shelf)
            assert _files(disk) == ["tideprint/Harbor Lights/Harbor Lights 001.cbz", "tideprint/Old Reef/Old Reef 001.cbz"]
        assert reorganize.plan(db, shelf) == []


def test_a_name_in_another_unicode_form_is_left_as_the_disk_has_it(disk, shelf):
    split = unicodedata.normalize("NFD", "Żaglówka")
    with session_scope() as db:
        c = _comic(db, disk / "Tideprint" / split / f"{split} 001.cbz", "Tideprint", unicodedata.normalize("NFC", split))
        assert _tidy(db, shelf)[0] == [] and c.path == str(disk / "Tideprint" / split / f"{split} 001.cbz")


def test_a_folder_that_cannot_be_spelled_anew_is_told_and_nothing_moves(disk, shelf, monkeypatch):
    with session_scope() as db:
        c = _comic(db, disk / "tideprint" / "Harbor Lights" / "Harbor Lights 001.cbz", "TidePrint", "Harbor Lights")
        db.add(Comic(path=str(disk / "TidePrint" / "Harbor Lights" / "Harbor Lights 001.cbz"), missing=True,
                     file_name="Harbor Lights 001.cbz", file_ext=".cbz", file_size=1, library_id=shelf))
        db.commit()  # an older entry holds the path the file would get
        out = reorganize.apply(db, shelf)
        assert (out["moved"], out["failed"]) == (0, 1)
        assert c.path == str(disk / "tideprint" / "Harbor Lights" / "Harbor Lights 001.cbz")
        assert _files(disk) == ["tideprint/Harbor Lights/Harbor Lights 001.cbz"]


# --- the other renames -----------------------------------------------------------------------------------------------

def test_the_original_name_comes_back_when_only_its_case_differs(disk, shelf):
    with session_scope() as db:
        c = _comic(db, disk / "Tideprint" / "Reef" / "Reef 001.cbz", "Tideprint", "Reef")
        c.original_name = "REEF 001.cbz"
        assert organizer.restore_original_name(db, c).name == "REEF 001.cbz"
        db.commit()
        assert _files(disk) == ["Tideprint/Reef/REEF 001.cbz"] and c.original_name is None


def test_a_file_with_an_upper_case_ending_can_be_replaced(disk, shelf, tmp_path):
    with session_scope() as db:
        c = _comic(db, disk / "Tideprint" / "Reef" / "Reef 002.CBZ", "Tideprint", "Reef")
        old = Path(c.path).read_bytes()
        new = make_cbz(tmp_path / "new" / "better.cbz", pages=5)
        bytes_ = new.read_bytes()
        replace.replace_file(db, c, new)
        assert c.file_name == "Reef 002.cbz" and Path(c.path).read_bytes() == bytes_
        assert _files(disk) == ["Tideprint/Reef/Reef 002.cbz"]
        item = db.scalar(select(TrashItem).where(TrashItem.original_path == str(disk / "Tideprint/Reef/Reef 002.CBZ")))
        assert Path(item.trash_path).read_bytes() == old


def test_the_users_note_survives_a_new_spelling_of_its_folder(disk):
    old, new = disk / "harbor lights" / "My notes", disk / "Harbor Lights" / "My notes"
    old.mkdir(parents=True)
    (old / own_files.own_names().note).write_text("read this again", encoding="utf-8")
    (old / "map.txt").write_text("x", encoding="utf-8")
    own_files._move_tree(old, new, whole=True)
    assert (new / own_files.own_names().note).read_text(encoding="utf-8") == "read this again"
    assert len(_files(disk)) == 2 and (new / "map.txt").is_file()


def test_an_audiobook_folder_gets_its_new_spelling_and_goes_back(disk):
    old, new = disk / "the tide", disk / "The Tide"
    (old / "CD 1").mkdir(parents=True)
    (old / "CD 1" / "01.mp3").write_bytes(b"x")
    move = audiobooks.move_folder(old, new)
    assert move.target == new and _files(disk) == ["The Tide/CD 1/01.mp3"]
    move.undo()
    assert _files(disk) == ["the tide/CD 1/01.mp3"] and not audiobooks.pending_moves()


def test_names_taken_in_the_plan_count_in_any_spelling():
    names = folder_case.Names(["/x/Tide.epub"], fold=True)
    names.add("/x/Ćma.epub")
    assert "/x/TIDE.epub" in names and unicodedata.normalize("NFD", "/x/ćma.epub") in names
    assert "/x/TIDE.epub" not in folder_case.Names(["/x/Tide.epub"])
