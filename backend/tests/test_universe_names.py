"""The names of a built-in book universe in several languages are one universe (services/book_universes.py)."""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import install_language
from app.db import Base
from app.models import Comic, Library, OrganizeItem, Series
from app.services import book_universes


@pytest.fixture
def shelf():
    """A Books library in memory: (session, add a series with these columns and one book)."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = Session(engine)
    books = Library(name="Books", path="/b", kind="book")
    db.add(books)
    db.flush()

    def series(name: str, **cols) -> tuple[Series, Comic]:
        s = Series(library_id=books.id, key=name.lower(), name=name, **cols)
        db.add(s)
        db.flush()
        book = Comic(library_id=books.id, library=books, path=f"/b/{name}", file_name=name, file_ext=".epub", title=name,
                     format="book", series_id=s.id, series=s, series_name=name, creators_json=json.dumps({}))
        db.add(book)
        db.flush()
        return s, book

    language = install_language.current()
    yield db, series
    install_language.set_current(language)
    db.close()


@pytest.mark.parametrize("language, proposed, written", [
    ("pl", "Discworld", "Świat Dysku"), ("en", "Świat Dysku", "Discworld"), ("en", "Discworld", "Discworld"),
    ("pl", "Gwiezdne wojny", "Star Wars"), ("pl", "Lantern Tales", "Lantern Tales"),
])
def test_a_proposal_takes_the_name_of_the_install(shelf, language, proposed, written):
    db, series = shelf
    install_language.set_current(language)
    s, book = series("Lamps")
    assert book_universes.apply_ai(db, book, {"universe": proposed, "confidence": 0.95}) == written
    assert s.universe is None and s.universe_ai == written


def test_the_library_decides_how_a_universe_is_written(shelf):
    db, series = shelf
    install_language.set_current("pl")
    series("One", universe="Discworld")
    s, book = series("Two")
    # sure enough for a universe the library has, under any of its names
    assert book_universes.apply_ai(db, book, {"universe": "Świat Dysku", "confidence": 0.7}) == "Discworld"
    assert book_universes.canonical(db, "świat dysku") == "Discworld"
    assert book_universes.canonical(db, "swiat dysku") == "Discworld"


def test_a_name_only_proposed_decides_nothing(shelf):
    db, series = shelf
    install_language.set_current("pl")
    old, _ = series("One", universe_ai="Discworld")  # proposed by an older version
    _, book = series("Two")
    assert book_universes.canonical(db, "swiat dysku") == "Świat Dysku"
    assert book_universes.apply_ai(db, book, {"universe": "Discworld", "confidence": 0.7}) == "Świat Dysku"
    assert [p["universe_ai"] for p in book_universes.proposals(db)] == ["Świat Dysku", "Świat Dysku"]
    assert old.universe_ai == "Discworld"  # nothing stored is rewritten


def test_the_user_can_give_a_universe_its_other_name(shelf):
    db, series = shelf
    one, _ = series("One", universe="Discworld")
    assert book_universes.set_for_series(db, one, "Świat Dysku") and one.universe == "Świat Dysku"
    assert book_universes.set_for_series(db, one, "Discworld") and one.universe == "Discworld"
    two, _ = series("Two", universe="Discworld")
    assert not book_universes.set_for_series(db, one, "Świat Dysku")  # the other series decides
    both = [one.id, two.id]  # all of them at once
    assert [book_universes.set_for_series(db, s, "Świat Dysku", but=both) for s in (one, two)] == [True, True]
    assert one.universe == two.universe == "Świat Dysku"
    assert not book_universes.set_for_series(db, one, "swiat DYSKU", but=both)  # the same name, typed carelessly
    one.universe = two.universe = None
    card = OrganizeItem(comic_id=one.id, universe="Discworld", status="proposed")  # the only one with that name
    db.add(card)
    db.flush()
    assert book_universes.canonical(db, "Świat Dysku") == "Discworld"
    assert book_universes.canonical(db, "Świat Dysku", but_items=[card.id]) == "Świat Dysku"


def test_what_the_user_types_stays(shelf):
    db, series = shelf
    series("One", universe="Star Wars")
    series("Two", universe="Cosmere")
    install_language.set_current("pl")
    assert book_universes.canonical(db, "Discworld") == "Discworld"  # nothing else is in use
    assert book_universes.canonical(db, "Mistborn") == "Mistborn"  # a part of a universe, not its name
    assert book_universes.canonical(db, "star  WARS") == "Star Wars"
    assert book_universes.canonical(db, "wiedzmin") == "Wiedźmin"
    assert book_universes.canonical(db, "Lantern Tales") == "Lantern Tales"
    assert book_universes.canonical(db, " ") is None
