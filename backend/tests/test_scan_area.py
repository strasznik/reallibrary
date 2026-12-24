"""One changed file in a library of audiobooks, courses or podcasts: only the folder at the top it lies in is looked at
(services/scan_area.py), and nothing is said about the rest of the library. Invented names."""

import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import KIND_AUDIOBOOK, KIND_VIDEO, Library
from app.services import scanner
from tests.test_moved_rows import KINDS, Shelf
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture(params=KINDS)
def shelf(libs, request):  # noqa: F811
    out = Shelf(request.param, libs / f"Shelf area {request.param}")
    yield out
    with session_scope() as db:
        for row in list(db.scalars(select(out.model))):
            if row.path.startswith((str(out.root), f"{out.root}-old")):
                db.delete(row)
        db.flush()
        db.delete(db.get(Library, out.lib_id))
    shutil.rmtree(out.root, ignore_errors=True)


def report(shelf: Shelf, *paths: Path) -> dict:
    with session_scope() as db:
        return scanner.scan_paths(db, list(db.scalars(select(Library))), list(paths))


@pytest.fixture
def listed(shelf, monkeypatch):
    """The folders of the library that were listed, as names below it."""
    seen: list[str] = []
    real = os.scandir

    def spy(path="."):
        if str(path).startswith(str(shelf.root)):
            seen.append(os.path.relpath(path, shelf.root))
        return real(path)
    monkeypatch.setattr(os, "scandir", spy)
    return seen


def test_only_the_reported_folder_is_looked_at(shelf, listed):
    book = shelf.put("Author One/First Tale", 1, 2)
    shelf.put("Author One/Second Tale", 3, 4)
    shelf.put("Author Two/Third Tale", 5, 6)
    shelf.scan()
    before = shelf.rows()
    assert len(before) == 3
    listed.clear()
    shelf.put("Author One/First Tale", 3)
    got = report(shelf, book / f"03 part.{shelf.ext}")
    assert (got["processed"], got["missing"]) == (1, 0)
    assert "Author One/First Tale" in listed
    assert not [f for f in listed if f.startswith("Author Two")]
    assert shelf.rows() == before
    shelf.scan()
    assert shelf.rows() == before


def test_a_new_and_a_deleted_one(shelf):
    for i, author in enumerate(("Author One", "Author Two"), 1):
        shelf.put(f"{author}/Tale {i}", i, i + 1)
    shelf.scan()
    new = shelf.put("Author Three/Tale 3", 7, 8)
    report(shelf, new)
    assert set(shelf.rows()) == {"Author One/Tale 1", "Author Two/Tale 2", "Author Three/Tale 3"}
    shutil.rmtree(shelf.root / "Author Two")
    assert report(shelf, shelf.root / "Author Two")["missing"] == 1
    assert set(shelf.rows()) == {"Author One/Tale 1", "Author Three/Tale 3"}


def test_a_whole_author_deleted(shelf):
    """Nothing is left in the folder looked at: the rest of the library tells this from a disk that is away."""
    for i in range(1, 6):
        shelf.put(f"Author One/Tale {i}", i, i + 1)
    shelf.put("Author Two/Another", 8, 9)
    shelf.scan()
    shutil.rmtree(shelf.root / "Author One")
    assert report(shelf, shelf.root / "Author One")["missing"] == 5
    assert set(shelf.rows()) == {"Author Two/Another"}


def test_a_disk_that_is_away_takes_nothing(shelf):
    for i in range(1, 6):
        shelf.put(f"Author {i}/Tale {i}", i, i + 1)
    shelf.scan()
    before = shelf.rows()
    away = shelf.root.with_name(shelf.root.name + "-old")
    shelf.root.rename(away)
    shelf.root.mkdir()
    try:
        assert report(shelf, shelf.root / "Author 1" / "Tale 1")["missing"] == 0
        assert shelf.rows() == before
    finally:
        shelf.root.rmdir()
        away.rename(shelf.root)


@pytest.mark.parametrize("ends", ["new", "old then new", "new then old", "both"])
def test_moved_to_another_author(shelf, ends):
    """However the watcher tells it (its two ends can come in two batches), the row goes along."""
    old = shelf.put("Author One/First Tale", 1, 2)
    shelf.put("Author Two/Third Tale", 5, 6)
    shelf.scan()
    with session_scope() as db:
        row = db.scalar(select(shelf.model).where(shelf.model.path == str(old)))
        row_id = row.id
    new = shelf.root / "Author Two" / "First Tale"
    old.rename(new)
    for batch in {"new": [[new]], "both": [[new, old]], "old then new": [[old], [new]],
                  "new then old": [[new], [old]]}[ends]:
        report(shelf, *batch)
    rows = shelf.rows()
    assert set(rows) == {"Author Two/First Tale", "Author Two/Third Tale"}
    assert rows["Author Two/First Tale"][0] == row_id


def test_a_folder_that_came_back_is_seen_with_any_change(shelf):
    away = shelf.put("Author One/First Tale", 1, 2)
    shelf.put("Author Two/Third Tale", 5, 6)
    shelf.scan()
    before = shelf.rows()
    hidden = shelf.root.with_name(shelf.root.name + "-old")
    away.rename(hidden)
    shelf.scan()
    assert set(shelf.rows()) == {"Author Two/Third Tale"}
    hidden.rename(away)
    report(shelf, shelf.root / "Author Two" / "Third Tale")
    assert shelf.rows() == before


def test_loose_files_at_the_top(shelf):
    if shelf.kind not in (KIND_AUDIOBOOK, KIND_VIDEO):
        pytest.skip("a loose file at the top is no podcast")
    shelf.put(".", 1, 2)
    shelf.put("Author One/First Tale", 5, 6)
    shelf.scan()
    before = shelf.rows()
    assert len(before) == 3
    shelf.put("Author One/First Tale", 7)
    report(shelf, shelf.root / "Author One" / "First Tale")
    assert shelf.rows() == before
    gone = shelf.root / f"01 part.{shelf.ext}"
    gone.unlink()
    assert report(shelf, gone)["missing"] == 1
    assert set(shelf.rows()) == set(before) - {gone.name}


def test_the_library_itself_reported(shelf, listed):
    shelf.put("Author One/First Tale", 1, 2)
    shelf.put("Author Two/Third Tale", 5, 6)
    report(shelf, shelf.root)
    assert len(shelf.rows()) == 2
