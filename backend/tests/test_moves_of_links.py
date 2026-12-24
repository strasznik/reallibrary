"""A symlink in a library moves as a link that leads to the same file; the file itself stays where it is. Made-up names
only."""

import os
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import Comic, TrashItem
from app.services import audiobooks, reorganize, safe_move, trash
from tests.disks import another_disk
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _link(path: Path, target: Path | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    return path


def test_a_relative_link_leads_to_the_same_file_from_its_new_folder(tmp_path):
    pool = tmp_path / "pool" / "a.cbz"
    pool.parent.mkdir()
    pool.write_bytes(b"x")
    src = _link(tmp_path / "Shelf" / "Old" / "Tide 001.cbz", "../../pool/a.cbz")
    before = safe_move.stamp(src)
    dest = safe_move.move_file(src, tmp_path / "Shelf" / "New" / "deep" / "Tide 001.cbz")
    assert dest.is_symlink() and os.readlink(dest) == "../../../pool/a.cbz" and dest.read_bytes() == b"x"
    assert not src.is_symlink()
    assert safe_move.move_back(src, dest, before) and os.readlink(src) == "../../pool/a.cbz"
    absolute = _link(tmp_path / "Shelf" / "Old" / "Tide 002.cbz", pool)
    dest = safe_move.move_file(absolute, src)  # a taken name, as for any file
    assert dest.name == "Tide 001 (2).cbz" and os.readlink(dest) == str(pool)
    with pytest.raises(FileExistsError):
        safe_move.move_file(dest, src, unique=False)
    assert dest.is_symlink() and pool.is_file()


def test_a_link_through_a_linked_folder(tmp_path):
    (tmp_path / "disk" / "pool").mkdir(parents=True)
    (tmp_path / "disk" / "pool" / "a.cbz").write_bytes(b"x")
    (tmp_path / "disk" / "shelf").mkdir()
    _link(tmp_path / "Shelf", tmp_path / "disk" / "shelf")
    src = _link(tmp_path / "Shelf" / "Tide 001.cbz", "../pool/a.cbz")  # from the real folder, not from the linked one
    dest = safe_move.move_file(src, tmp_path / "Shelf" / "New" / "Tide 001.cbz")
    assert os.readlink(dest) == "../../pool/a.cbz" and dest.read_bytes() == b"x"


def test_to_another_disk_goes_the_link_not_the_file(tmp_path, monkeypatch):
    pool = tmp_path / "pool" / "a.cbz"
    pool.parent.mkdir()
    pool.write_bytes(b"x")
    disk = tmp_path / "disk"
    another_disk(monkeypatch, disk)
    src = _link(tmp_path / "Shelf" / "Tide 001.cbz", "../pool/a.cbz")
    dest = safe_move.move_file(src, disk / "Tide 001.cbz")
    assert dest.is_symlink() and dest.read_bytes() == b"x" and pool.is_file()

    def refused(*_a, **_kw):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "symlink", refused)  # exFAT
    with pytest.raises(OSError):
        safe_move.move_file(dest, tmp_path / "Shelf" / "Tide 001.cbz")
    assert dest.is_symlink() and not (tmp_path / "Shelf" / "Tide 001.cbz").exists()


def test_a_folder_moved_file_by_file_keeps_its_inner_links(tmp_path, monkeypatch):
    old, new = tmp_path / "disk" / "Audiobooks" / "The Tide", tmp_path / "bin" / "disk" / "Audiobooks" / "The Tide"
    (old / "CD 1").mkdir(parents=True)
    (old / "CD 1" / "01.mp3").write_bytes(b"one")
    (tmp_path / "disk" / "jingle.mp3").write_bytes(b"jingle")
    _link(old / "CD 2" / "01.mp3", "../CD 1/01.mp3")
    _link(old / "CD 2" / "00.mp3", "../../../jingle.mp3")
    _link(old / "Bonus", "CD 1")  # a linked folder
    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    another_disk(monkeypatch, tmp_path / "bin")
    move = audiobooks.move_folder(old, new)
    assert os.readlink(new / "CD 2" / "01.mp3") == "../CD 1/01.mp3"
    assert os.readlink(new / "Bonus") == "CD 1" and (new / "Bonus" / "01.mp3").is_file() and not old.exists()
    assert (new / "CD 2" / "01.mp3").read_bytes() == b"one" and (new / "CD 2" / "00.mp3").read_bytes() == b"jingle"
    move.undo()
    assert os.readlink(old / "Bonus") == "CD 1" and not new.exists()
    assert (old / "CD 2" / "01.mp3").read_bytes() == b"one" and (old / "CD 2" / "00.mp3").read_bytes() == b"jingle"


def test_tidy_up_the_trash_and_a_restore_keep_a_linked_comic(libs):  # noqa: F811
    pool = make_cbz(libs / "pool" / "a.cbz")
    with session_scope() as db:
        comic = import_file(db, _link(libs / "Comics" / "Linked Lagoon" / "Linked Lagoon 001.cbz", "../../pool/a.cbz"))
        comic.publisher_name = "Tideprint"
        db.commit()
        for item in reorganize.plan(db):
            if item["comic_id"] == comic.id:
                reorganize.apply(db)
        path = Path(comic.path)
        assert path.parent.parent.name == "Tideprint" and path.is_symlink() and path.samefile(pool)
        item = trash.move_to_trash(db, comic, commit=True)
        assert Path(item.trash_path).is_symlink() and Path(item.trash_path).samefile(pool)
        trash.restore_item(db, db.get(TrashItem, item.id), commit=True)
        path = Path(db.get(Comic, comic.id).path)
        assert path.is_symlink() and path.samefile(pool) and pool.is_file()
