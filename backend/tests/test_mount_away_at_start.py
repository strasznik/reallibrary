"""The start looks for a collection that is mounted under another name now. A library whose disk is only not connected
keeps its folder, also when the library folder holds one of the same name. Made-up names only."""

from pathlib import Path

import pytest

from app.db import session_scope
from app.models import Comic, Library
from app.services.maintenance import fix_moved_mount


@pytest.fixture
def places(tmp_path):
    """(the library folder with a "Shelf" in it, the folder of a library on a disk that is not connected)."""
    root = tmp_path / "library"
    (root / "Shelf").mkdir(parents=True)
    yield root, tmp_path / "disk" / "Shelf"
    with session_scope() as db:
        for lib in db.query(Library).filter(Library.path.startswith(str(tmp_path))):
            db.delete(lib)


def _library(db, path: Path, files: int = 0) -> Library:
    lib = Library(name=f"L {path.parent.name}", path=str(path), kind="comic", sort_order=70)
    db.add(lib)
    db.flush()
    for i in range(files):
        name = f"Low Tide {i:03}.cbz"
        db.add(Comic(path=str(path / "Low Tide" / name), file_name=name, file_ext=".cbz", library_id=lib.id))
    db.flush()
    return lib


def test_a_disk_that_is_away_keeps_its_library(places):
    root, away = places
    with session_scope() as db:
        lib = _library(db, away, files=3)
        assert fix_moved_mount(db, root) == 0
        assert lib.path == str(away)


def test_another_library_has_the_folder_of_that_name(places):
    root, away = places
    with session_scope() as db:
        home, lib = _library(db, root / "Shelf"), _library(db, away)
        assert fix_moved_mount(db, root) == 0  # no error: the app starts
        assert (home.path, lib.path) == (str(root / "Shelf"), str(away))


@pytest.mark.parametrize("found", [2, 1])
def test_a_collection_under_a_new_name_is_followed_when_its_files_are_there(places, found):
    root, old = places
    (root / "Shelf" / "Low Tide").mkdir()
    for i in range(found):
        (root / "Shelf" / "Low Tide" / f"Low Tide {i:03}.cbz").write_bytes(b"x")
    with session_scope() as db:
        lib = _library(db, old, files=3)
        (root / "Empty").mkdir()
        empty = _library(db, old.with_name("Empty"))  # nothing in it: it follows the others
        assert bool(fix_moved_mount(db, root)) is (found == 2)
        assert [Path(x.path).parent for x in (lib, empty)] == [root if found == 2 else old.parent] * 2
