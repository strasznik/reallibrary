"""Moves to another disk (services/safe_move.py): a copy, then the source goes. What was written into the source while
it was copied is never lost. Made-up names only."""

import os
import shutil
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import Comic, OrganizeItem
from app.services import organizer, safe_move
from tests.disks import another_disk
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _while_copied(monkeypatch, then) -> None:
    """``then()`` runs once, right after the bytes of a copy were read and before anything else is done with it."""
    real, left = shutil.copyfileobj, [then]

    def copy(fin, fout, *args):
        real(fin, fout, *args)
        if left:
            left.pop()()

    monkeypatch.setattr(safe_move.shutil, "copyfileobj", copy)


def _append(path: Path) -> None:
    with open(path, "ab") as fh:
        fh.write(b" and the rest")


def _rewrite_keeping_size_and_date(path: Path) -> None:
    st = path.stat()
    path.write_bytes(b"x" * st.st_size)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def _replace(path: Path) -> None:  # the way editors save: a new file takes the name
    fresh = path.with_name("fresh.tmp")
    fresh.write_bytes(b"y" * path.stat().st_size)
    os.replace(fresh, path)


@pytest.mark.parametrize("write", [_append, _rewrite_keeping_size_and_date, _replace])
def test_a_file_written_to_while_it_is_copied_stays_with_what_it_holds(tmp_path, monkeypatch, write):
    src, disk = tmp_path / "Tidebook 01.cbz", tmp_path / "disk"
    src.write_bytes(b"the first half")
    another_disk(monkeypatch, disk)
    _while_copied(monkeypatch, lambda: write(src))
    with pytest.raises(safe_move.SourceChanged) as told:
        safe_move.move_file(src, disk / "Tidebook 01.cbz")
    assert str(told.value) == "The file changed while it was being moved, try again"
    assert src.is_file() and src.read_bytes() != b"the first half"
    assert list(disk.iterdir()) == []  # neither the copy nor a part of it
    assert safe_move.move_file(src, disk / "Tidebook 01.cbz").read_bytes() != b"the first half"  # quiet now
    assert not src.exists()


def test_a_write_after_the_copy_took_its_name_is_seen_too(tmp_path, monkeypatch):
    src, disk = tmp_path / "Tidebook 02.cbz", tmp_path / "disk"
    src.write_bytes(b"the first half")
    another_disk(monkeypatch, disk)
    monkeypatch.setattr(safe_move, "_fsync_dir", lambda _folder: _append(src))
    with pytest.raises(safe_move.SourceChanged):
        safe_move.move_file(src, disk / "Tidebook 02.cbz")
    assert src.read_bytes() == b"the first half and the rest" and list(disk.iterdir()) == []


def test_a_source_deleted_meanwhile_leaves_the_only_copy(tmp_path, monkeypatch):
    src, disk = tmp_path / "Tidebook 03.cbz", tmp_path / "disk"
    src.write_bytes(b"all of it")
    another_disk(monkeypatch, disk)
    monkeypatch.setattr(safe_move, "_fsync_dir", lambda _folder: src.unlink())
    assert safe_move.move_file(src, disk / "Tidebook 03.cbz").read_bytes() == b"all of it"


def test_an_accept_of_a_file_still_written_to_leaves_it_in_the_dump(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / "Halfway House 001.cbz"))
        item = organizer.propose(db, comic)
        item.publisher = "Tideprint"
        organizer.refresh_destination(db, item)
        db.commit()
        src = Path(comic.path)
        another_disk(monkeypatch, libs / "Comics")
        _while_copied(monkeypatch, lambda: _append(src))
        with pytest.raises(safe_move.SourceChanged):
            organizer.apply_item(db, item)
        db.rollback()
        assert src.read_bytes().endswith(b" and the rest")
        assert not list((libs / "Comics").rglob("*Halfway*.cbz")) and not list((libs / "Comics").rglob(".rc-move-*"))
        assert db.get(Comic, comic.id).library.is_dump and db.get(OrganizeItem, item.id).status != "applied"
