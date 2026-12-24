"""A Dump book whose title or name says a cycle the Books library has joins it (services/known_cycles.py)."""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import Comic, Library, OrganizeItem, Series
from app.services import known_cycles

ADAM, EWA = "Adam Zorvo", "Ewa Zorn"

# (series, author, [(title, number)]) of the library
SHELF = [
    ("Night Lamps", ADAM, [("First Winter", "1"), ("Second Winter", "2")]),
    ("Night Lamps of the North", ADAM, [("Snow", "1")]),
    ("Garden Work for Beginners", EWA, [("Roses", None), ("Tulips", None)]),
    ("Winter Gardens", EWA, [("Winter Gardens", None)]),  # one book, no cycle
    ("The Book", ADAM, [("One", "1"), ("Two", "2")]),  # says nothing
    ("Adam Zorvo", ADAM, [("Letters", "1"), ("Diaries", "2")]),  # the author
    ("Metro", ADAM, [("Metro 2050", "1"), ("Metro 2051", "2")]),
    ("Lamps in C++", ADAM, [("Basics", "1"), ("Templates", "2")]),
]


@pytest.fixture
def ask():
    """The library above in memory: (series, number) proposed for a Dump book."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = Session(engine)
    books = Library(name="Books", path="/b", kind="book")
    dump = Library(name="Dump", path="/d", kind="comic", is_dump=True)
    comics = Library(name="Comics", path="/c", kind="comic")
    db.add_all([books, dump, comics])
    db.flush()
    known_cycles.forget()

    def row(library, name, title, author, **cols) -> Comic:
        cols = {"file_ext": ".epub", "format": "book", "series_name": title} | cols
        comic = Comic(library_id=library.id, library=library, path=f"{library.path}/{name}", file_name=name, title=title,
                      creators_json=json.dumps({"author": [author]} if author else {}), **cols)
        db.add(comic)
        db.flush()
        return comic

    for name, author, held in SHELF:
        series = Series(library_id=books.id, key=name.lower(), name=name)
        db.add(series)
        db.flush()
        for title, number in held:
            row(books, f"{name} {title}.epub", title, author, number=number, series_id=series.id, series_name=name)

    def ask(name: str, title: str, author=ADAM, *, edited=(), number=None, series=None, target=books, **cols):
        comic = row(dump, name, title, author, number=number, series_name=series or title, **cols)
        item = OrganizeItem(comic_id=comic.id, library_id=target.id, title=title, format="book", status="proposed")
        auto = {"library_id": target.id, "series": series or title, "number": number, "title": title, "format": "book"}
        known_cycles.propose(db, item, comic, auto, set(edited))
        assert auto["title"] == title
        return auto["series"], auto["number"]

    ask.db, ask.books, ask.comics, ask.row = db, books, comics, row
    yield ask
    db.close()
    known_cycles.forget()


@pytest.mark.parametrize("name, title, found", [
    ("a.epub", "Night Lamps. The Third Winter", ("Night Lamps", None)),
    ("a.epub", "Night Lamps 3. The Third Winter", ("Night Lamps", "3")),
    ("a.epub", "The Third Winter (Night Lamps, #3)", ("Night Lamps", "3")),
    ("a.epub", "The Third Winter (Night Lamps 3) 2nd printing", ("Night Lamps", "3")),
    ("a.epub", "Night Lamps, Vol. 3", ("Night Lamps", "3")),
    ("a.epub", "The Third Winter - night lamps", ("Night Lamps", None)),
    ("Night Lamps 03 - The Third Winter - Adam Zorvo.mobi", "The Third Winter", ("Night Lamps", "3")),
    ("Adam Zorvo - Night Lamps III The Third Winter.mobi", "The Third Winter", ("Night Lamps", "3")),
    ("Night Lamps - The Third Winter (III) - Adam Zorvo.mobi", "The Third Winter", ("Night Lamps", "3")),
    ("Night Lamps - Book Three - The Third Winter.mobi", "The Third Winter", ("Night Lamps", "3")),
    ("03 - Night Lamps - The Third Winter.mobi", "The Third Winter", ("Night Lamps", "3")),
    ("night-lamps-the-third-winter-adam-zorvo.pdf", "The Third Winter", ("Night Lamps", None)),
    # "i" is "and" in some languages, and a year is no volume
    ("a.epub", "Night Lamps i zima", ("Night Lamps", None)),
    ("a.epub", "Night Lamps 2031", ("Night Lamps", None)),
    # the longest name
    ("a.epub", "Night Lamps of the North 2. Ice", ("Night Lamps of the North", "2")),
    ("a.epub", "Metro 2052", ("Metro", None)),
    ("a.epub", "Lamps in C++: Threads", ("Lamps in C++", None)),
])
def test_a_book_joins_the_cycle_it_names(ask, name, title, found):
    assert ask(name, title) == found


@pytest.mark.parametrize("name, title, author", [
    ("a.epub", "Night Lamps. The Third Winter", EWA),  # another author
    ("a.epub", "Night Lamps. The Third Winter", None),
    ("a.epub", "Garden Work for Beginners. Lilies", ADAM),  # a publisher's line
    ("a.epub", "The Winter of Night Lamps", ADAM),  # inside a sentence
    ("a.epub", "Night Lampshades", ADAM),
    ("a.epub", "The Book of Snow", ADAM),
    ("The Third Winter - Adam Zorvo.epub", "The Third Winter", ADAM),
    ("a.epub", "Winter Gardens. A Diary", EWA),  # one book is no cycle
    ("a.epub", "Lamps in C: Threads", ADAM),
    ("a.epub", "", ADAM),
])
def test_what_names_no_cycle(ask, name, title, author):
    assert ask(name, title, author) == (title, None)


def test_a_line_of_books_when_the_author_agrees(ask):
    assert ask("a.epub", "Garden Work for Beginners. Lilies", EWA) == ("Garden Work for Beginners", None)


def test_never_over_the_user_or_the_file(ask):
    title = "Night Lamps 3. The Third Winter"
    assert ask("a.epub", title, edited=["series"]) == (title, None)
    assert ask("b.epub", title, locked_fields_json='["series_name"]') == (title, None)
    assert ask("c.epub", title, locked_fields_json='["number"]') == ("Night Lamps", None)
    assert ask("d.epub", title, number="7") == ("Night Lamps", "7")  # the file's own volume
    assert ask("e.epub", title, series="Other Lamps") == ("Other Lamps", None)
    assert ask("f.epub", title, target=ask.comics) == (title, None)


def test_the_cycles_follow_the_library(ask):
    title = "Winter Gardens. A Diary"
    assert ask("a.epub", title, EWA) == (title, None)
    series = ask.db.query(Series).filter_by(name="Winter Gardens").one()
    ask.row(ask.books, "Winter Gardens 2.epub", "Ferns", EWA, number="2", series_id=series.id, series_name="Winter Gardens")
    assert ask("b.epub", title, EWA) == ("Winter Gardens", None)
