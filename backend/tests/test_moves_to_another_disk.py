"""Moves to another disk (services/safe_move.py): a copy, then the source goes. What was written into the source while
it was copied is never lost, and a disk that refuses dates and permissions gets the file all the same. Made-up names
only."""

import os
import shutil
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import Comic, OrganizeItem
from app.services import library_move, organizer, replace, safe_move, samples
from tests.disks import another_disk, disk_of_another_user
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_45_file_races import _shelf_comic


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
        comic = import_file(db, make_cbz(libs / "Dump" / "Lantern Quay 001.cbz"))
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
        assert not list((libs / "Comics").rglob("*Lantern Quay*.cbz")) and not list((libs / "Comics").rglob(".rc-move-*"))
        assert db.get(Comic, comic.id).library.is_dump and db.get(OrganizeItem, item.id).status != "applied"


# --- a disk that refuses dates and permissions -----------------------------------------------------------------------

def _dated(path: Path, content: bytes = b"all of it") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (1_500_000_000, 1_500_000_000))
    return path


def test_a_disk_that_refuses_dates_gets_the_file_and_gives_it_back(tmp_path, monkeypatch):
    src, disk = _dated(tmp_path / "Tidebook 04.cbz"), tmp_path / "disk"
    disk_of_another_user(monkeypatch, disk)
    before = safe_move.stamp(src)
    dest = safe_move.move_file(src, disk / "Tidebook 04.cbz")
    assert dest.read_bytes() == b"all of it" and not src.exists() and dest.stat().st_mtime > 1_600_000_000
    assert safe_move.move_back(src, dest, before)  # the database write failed: known without its date
    assert src.read_bytes() == b"all of it" and not dest.exists()
    dest = safe_move.move_file(src, disk / "Tidebook 04.cbz")
    (disk / "stranger").write_bytes(b"not it at all")
    os.replace(disk / "stranger", dest)
    assert not safe_move.move_back(src, dest, before)  # another file took its place


def test_a_library_copy_and_the_samples_do_not_need_the_date_either(tmp_path, monkeypatch):
    src, disk = _dated(tmp_path / "Tidebook 05.cbz"), tmp_path / "disk"
    disk.mkdir()
    disk_of_another_user(monkeypatch, disk)
    sha, _before = library_move.copy_file(src, disk / "copy.part")
    assert sha == samples.sha256_of(src) and (disk / "copy.part").read_bytes() == b"all of it"
    assert samples._place(src, disk / "Sample" / "Tidebook 05.cbz", sha) == "added"


def test_an_accept_to_such_a_disk_keeps_the_date_the_file_came_with(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        path = make_cbz(libs / "Dump" / "Quiet Mill 001.cbz")
        os.utime(path, (1_500_000_000, 1_500_000_000))
        comic = import_file(db, path)
        item = organizer.propose(db, comic)
        item.publisher = "Tideprint"
        organizer.refresh_destination(db, item)
        db.commit()
        disk_of_another_user(monkeypatch, libs / "Comics")
        organizer.apply_item(db, item)
        db.commit()
        dest = Path(comic.path)
        assert libs / "Comics" in dest.parents and dest.is_file() and not path.exists()
        assert comic.original_mtime == 1_500_000_000 and comic.file_mtime == dest.stat().st_mtime


def test_a_replace_on_such_a_disk_keeps_the_date_of_the_new_file(libs, monkeypatch):  # noqa: F811
    shelf = _shelf_comic(libs, "Quiet Mill", "Quiet Mill 002.cbz")
    with session_scope() as db:
        path = make_cbz(libs / "Dump" / "Quiet Mill 002 (better).cbz", pages=5)
        os.utime(path, (1_500_000_000, 1_500_000_000))
        dump = import_file(db, path)
        db.commit()
        disk_of_another_user(monkeypatch, libs / "Comics")
        comic = replace.replace_from_dump(db, dump, db.get(Comic, shelf))
        db.commit()
        dest = Path(comic.path)
        assert comic.page_count == 5 and dest.is_file() and not path.exists()
        assert comic.original_mtime == 1_500_000_000 and comic.file_mtime == dest.stat().st_mtime
