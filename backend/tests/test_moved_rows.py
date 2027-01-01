"""A course, a podcast or an audiobook moved or renamed outside the app keeps its row (progress, typed title, notes), also
when a file was added or taken away on the same occasion (services/moved_rows.py, services/audiobook_known.py). A copy
decides nothing, and the Dump takes a library's row only when the files really left the library. Invented names."""

import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import (KIND_AUDIOBOOK, KIND_PODCAST, KIND_VIDEO, Audiobook, Library, Podcast, VideoCourse)
from app.services import moved_rows, scanner
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

KINDS = {KIND_AUDIOBOOK: (Audiobook, "mp3", "Audiobooks"), KIND_VIDEO: (VideoCourse, "mp4", "Videos"),
         KIND_PODCAST: (Podcast, "mp3", "Podcasts")}
A, B, C, D = ("a", 1, 1), ("b", 2, 2), ("c", 3, 3), ("d", 4, 4)


@pytest.mark.parametrize("places,rows,expect", [
    ({"new": [A, B, C, D]}, {1: [A, B, C]}, {"new": 1}),  # one added
    ({"new": [A, B]}, {1: [A, B, C]}, {"new": 1}),  # one taken away
    ({"new": [A, D]}, {1: [A, B, C]}, {}),  # one file in common is no evidence
    ({"new": [A, B]}, {1: [A, B, C, D]}, {}),  # half of it went elsewhere
    ({"new": [A, B], "copy": [A, B, C]}, {1: [A, B]}, {}),  # which one is it?
    ({"new": [A, B, C]}, {1: [A, B], 2: [A, B, C]}, {}),  # whose is it?
    ({"new": [A]}, {1: [A]}, {"new": 1}),
    ({"new": [A, B]}, {1: [A]}, {}),  # a single video in a folder with others
    ({"new": [A, B], "other": [C, D]}, {1: [A, B], 2: [C, D]}, {"new": 1, "other": 2}),
    ({}, {1: [A]}, {}),
])
def test_the_evidence(places, rows, expect):
    assert moved_rows.by_files(places, rows) == expect


class Shelf:
    def __init__(self, kind: str, root: Path):
        self.model, self.ext, intake = KINDS[kind]
        self.kind, self.root = kind, root
        with session_scope() as db:
            lib = Library(name=root.name, path=str(root), kind=kind, sort_order=72)
            dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
            db.add(lib)
            db.flush()
            self.lib_id, self.dump_id, self.intake = lib.id, dump.id, Path(dump.path) / intake
        root.mkdir(parents=True)

    def put(self, folder: str, *numbers: int, root: Path | None = None) -> Path:
        path = (root or self.root) / folder
        path.mkdir(parents=True, exist_ok=True)
        for n in numbers:
            f = path / f"0{n} part.{self.ext}"
            f.write_bytes(bytes([n]) * (300 + n))
            os.utime(f, (1_700_000_000 + n, 1_700_000_000 + n))
        return path

    def scan(self, dump: bool = False) -> None:
        with session_scope() as db:
            scanner.scan_library(db, db.get(Library, self.dump_id if dump else self.lib_id))

    def rows(self) -> dict[str, tuple[int, str]]:
        """Path (from the library or the Dump's folder) -> (id, title) of what is there."""
        with session_scope() as db:
            return {r.path.replace(f"{self.root}/", "").replace(f"{self.intake}/", "Dump/"): (r.id, r.title)
                    for r in db.scalars(select(self.model).where(self.model.missing.is_(False)))
                    if r.path.startswith((f"{self.root}/", f"{self.intake}/Zz Tide"))}

    def type_title(self, title: str) -> int:
        from app.services import audiobooks, podcasts, videos

        with session_scope() as db:
            row = db.scalar(select(self.model).where(self.model.library_id == self.lib_id))
            row.title = title
            {KIND_AUDIOBOOK: audiobooks, KIND_VIDEO: videos, KIND_PODCAST: podcasts}[self.kind].lock(row, ["title"])
            return row.id


@pytest.fixture(params=KINDS)
def shelf(libs, request):  # noqa: F811
    out = Shelf(request.param, libs / f"Shelf moved {request.param}")
    yield out
    with session_scope() as db:
        for row in list(db.scalars(select(out.model))):
            if row.path.startswith((str(out.root), f"{out.intake}/Zz Tide")):
                db.delete(row)
        db.flush()
        db.delete(db.get(Library, out.lib_id))
    shutil.rmtree(out.root, ignore_errors=True)
    for folder in out.intake.glob("Zz Tide*"):
        shutil.rmtree(folder)


@pytest.mark.parametrize("change", ["added", "taken away"])
def test_renamed_with_one_more_or_one_less_file(shelf, change):
    if shelf.kind == KIND_AUDIOBOOK and change == "taken away":
        pytest.skip("an audiobook goes only with all its tracks: a position could be on the one that is gone")
    old = shelf.put("Tide Talk 2025", 1, 2, 3)
    shelf.scan()
    row_id = shelf.type_title("Typed title")
    new = old.rename(shelf.root / "Tide Talk 2026")
    if change == "added":
        shelf.put(new.name, 4)
    else:
        (new / f"03 part.{shelf.ext}").unlink()
    shelf.scan()
    assert shelf.rows() == {"Tide Talk 2026": (row_id, "Typed title")}
    shelf.scan()
    assert shelf.rows() == {"Tide Talk 2026": (row_id, "Typed title")}


@pytest.mark.parametrize("away", ["empty mount point", "mount point with a file in it", "no folder"])
def test_a_copy_in_the_dump_leaves_the_library_its_row_while_the_disk_is_away(shelf, away):
    book = shelf.put("Tide Talk", 1, 2, 3)
    shelf.scan()
    row_id = shelf.type_title("Typed title")
    shelf.intake.mkdir(parents=True, exist_ok=True)
    shutil.copytree(book, shelf.intake / "Zz Tide Talk", copy_function=shutil.copy2)
    unplugged = shelf.root.rename(shelf.root.with_name("unplugged"))
    if away != "no folder":
        shelf.root.mkdir()
    if away == "mount point with a file in it":
        (shelf.root / "not mounted.txt").write_text("The disk goes here.")
    try:
        shelf.scan()
        with session_scope() as db:
            db.get(shelf.model, row_id).missing = True  # what an earlier scan of a small library says
        shelf.scan(dump=True)
        assert shelf.rows()["Dump/Zz Tide Talk"][0] != row_id
    finally:
        if away != "no folder":
            shutil.rmtree(shelf.root)
        unplugged.rename(shelf.root)
    shelf.scan()
    assert shelf.rows()["Tide Talk"] == (row_id, "Typed title")


def test_a_book_moved_by_hand_into_the_dump_takes_its_row_along(shelf):
    book = shelf.put("Tide Talk", 1, 2, 3)
    shelf.put("Another One", 5, 6)
    shelf.scan()
    with session_scope() as db:
        row_id = db.scalar(select(shelf.model.id).where(shelf.model.path == str(book)))
    shelf.intake.mkdir(parents=True, exist_ok=True)
    shutil.move(book, shelf.intake / "Zz Tide Talk")
    shelf.scan()
    shelf.scan(dump=True)
    assert shelf.rows()["Dump/Zz Tide Talk"][0] == row_id and "Another One" in shelf.rows()
