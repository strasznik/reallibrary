"""Cycles of books: how titles and file names write a volume (``books.cycle_pattern``), and a first volume read before
the others of its cycle (``book_titles.propose_cycle``, ``cycle_mates``). Invented names only."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, OrganizeItem
from app.services import book_authors, book_titles, organizer
from app.services.books import cycle_pattern
from tests.test_file_safety_0_26 import _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


@pytest.mark.parametrize("text,series,number,title", [
    ("Zqvaldor 02 - The Salt Road", "Zqvaldor", "2", "The Salt Road"),
    ("Zqvaldor 02 The Salt Road", "Zqvaldor", "2", "The Salt Road"),
    ("Zqvaldor.02 - The Salt Road", "Zqvaldor", "2", "The Salt Road"),
    # the cycle's name opens the title
    ("Zqvaldor 02 and the Glass Tower", "Zqvaldor", "2", "Zqvaldor and the Glass Tower"),
    ("Zqvaldor 02 i Szklana Wieża", "Zqvaldor", "2", "Zqvaldor i Szklana Wieża"),
])
def test_a_leading_zero_says_a_volume(text, series, number, title):
    assert cycle_pattern(text) == {"series": series, "number": number, "title": title, "strong": True}


@pytest.mark.parametrize("text", ["Zqvaldor 2 - The Salt Road", "Zqvaldor 2: The Salt Road", "Zqvaldor II The Salt Road",
                                  "Zqvaldor II: The Salt Road"])
def test_a_bare_number_needs_another_volume(text):
    assert cycle_pattern(text) == {"series": "Zqvaldor", "number": "2", "title": "The Salt Road", "strong": False}


@pytest.mark.parametrize("text", [
    "World War II The Long Winter", "Henry IV The Play", "Zqvaldor 007 Licence", "Zqvaldor 02.5 Rest", "Zqvaldor 02/2019 Rest",
    "Tom 02 - Droga", "Chapter 02 - Tides", "Rozdział 03 - Droga", "Wydanie 02 Droga", "Rok 01 - Droga", "1984", "02 - Tides",
])
def test_a_number_that_is_no_volume(text):
    assert cycle_pattern(text) is None


# --- the order files come in ------------------------------------------------------------------------------------------------

@pytest.fixture
def dump(libs):  # noqa: F811
    folder = libs / "Dump" / "Books"  # no folder of its own: that one would name the cycle
    folder.mkdir(parents=True, exist_ok=True)
    yield folder
    with session_scope() as db:
        rows = list(db.scalars(select(Comic).where(Comic.file_name.like("%Zqorder%"))))
        for comic in rows:
            for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)):
                db.delete(item)
            Path(comic.path).unlink(missing_ok=True)
            db.delete(comic)
        db.flush()
        book_authors.prune(db)


def _arrives(db, path: Path) -> tuple[int, list[int]]:
    """A file copied into the Dump: read, then the proposals its arrival may change are made again."""
    comic = import_file(db, _pdf(path))
    db.flush()
    again = organizer.reproposal_ids(db, [comic.id], changed=True)
    for cid in again:
        organizer.propose(db, db.get(Comic, cid))
    db.flush()
    return comic.id, again


def _item(db, cid: int) -> tuple:
    item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
    return item.series, item.number, item.title


def test_the_first_volume_joins_the_cycle_when_the_second_comes(libs, dump):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        first, _ = _arrives(db, dump / "Zqorderdor 1. The Salt Road - Adam Zqorder.pdf")
        assert _item(db, first) == ("Zqorderdor 1. The Salt Road", None, "Zqorderdor 1. The Salt Road")  # alone: a title
        other, again = _arrives(db, dump / "Zqorderdor 7. Elsewhere - Ann Zqother.pdf")
        assert first not in again  # somebody else's book
        second, again = _arrives(db, dump / "Zqorderdor 2. The Glass Tower - Adam Zqorder.pdf")
        assert first in again and other not in again
        assert _item(db, second) == ("Zqorderdor", "2", "The Glass Tower")
        assert _item(db, first) == ("Zqorderdor", "1", "The Salt Road")
        assert _item(db, other)[1] is None


def test_letters_the_database_cannot_fold(libs, dump):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        first, _ = _arrives(db, dump / "Zqorderłąka 1. Droga soli - Adam Zqorder.pdf")
        _arrives(db, dump / "Zqorderłąka 2. Szklana wieża - Adam Zqorder.pdf")
        assert _item(db, first) == ("Zqorderłąka", "1", "Droga soli")


def test_the_same_volume_in_another_format_confirms_nothing(libs, dump):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        first, _ = _arrives(db, dump / "Zqorderlab 5. Network Basics - Adam Zqorder.pdf")
        second, _ = _arrives(db, dump / "copy" / "Zqorderlab 5. Network Basics - Adam Zqorder (1).pdf")
        assert _item(db, first)[1] is None and _item(db, second)[1] is None


def test_the_users_edit_and_lock_stay(libs, dump):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        first, _ = _arrives(db, dump / "Zqorderkin 1. The Salt Road - Adam Zqorder.pdf")
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == first))
        item.series, item.edited_json = "My own cycle", json.dumps(["series"])
        locked, _ = _arrives(db, dump / "Zqorderkin 3. The Long Tide - Adam Zqorder.pdf")
        # (the third volume was read with the first one beside it)
        assert _item(db, locked) == ("Zqorderkin", "3", "The Long Tide")
        _arrives(db, dump / "Zqorderkin 2. The Glass Tower - Adam Zqorder.pdf")
        assert _item(db, first)[0] == "My own cycle"


def test_the_volumes_a_cycle_has(libs, dump):  # noqa: F811
    """``cycles`` (the book names list): a bare number needs two different volumes, in this list or among the books."""
    with session_scope() as db:
        _books_lib(db, libs)
        made = [Comic(file_name=f"Zqorderfen {n}. {t}.pdf", title=f"Zqorderfen {n}. {t}", format="book", id=900000 + n * 10 + k,
                      creators_json=json.dumps({"author": ["Adam Zqorder"]}))
                for n, t, k in ((4, "Basics", 0), (4, "Basics", 1))]
        assert book_titles.cycles(db, made)[0] == {}
        made.append(Comic(file_name="Zqorderfen 5. More.pdf", title="Zqorderfen 5. More", format="book", id=900099,
                          creators_json=json.dumps({"author": ["Adam Zqorder"]})))
        found = book_titles.cycles(db, made)[0]
        assert {f["number"] for f in found.values()} == {"4", "5"} and len(found) == 3
