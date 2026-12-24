"""The corrections review of books' authors and titles (services/book_corrections.py): what it proposes for stored books,
what it leaves alone, applying and taking back. Invented names only."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import BookRename, Comic, Series
from app.services import book_authors, book_corrections, book_titles, corrections
from app.services.library import assign_series, cleanup_empty_series, lock, locked_fields, mark_unsure, unsure_fields
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

KIND = "book_names"


@pytest.fixture
def shelf(libs, monkeypatch):  # noqa: F811
    """Library books as an older version stored them; the review sees only these. ``add(db, file, title, authors)``."""
    made: list[int] = []
    real = book_titles.library_candidates
    monkeypatch.setattr(book_titles, "library_candidates", lambda db: [c for c in real(db) if c.id in made])

    def add(db, file_name: str, title: str, authors: list[str], *, series: str | None = None, number: str | None = None,
            **values) -> Comic:
        lib = _books_lib(db, libs)
        comic = Comic(path=str(Path(lib.path) / "zqreview" / file_name), library_id=lib.id, file_name=file_name,
                      file_ext=Path(file_name).suffix, format="book", title=title, series_name=series or title,
                      number=number, creators_json=json.dumps({"author": authors} if authors else {}, ensure_ascii=False),
                      **values)
        comic.library = lib
        db.add(comic)
        db.flush()
        if comic.file_role != "format":
            assign_series(db, comic, lib)
        book_authors.link(db, comic)
        db.flush()
        made.append(comic.id)
        return comic

    yield add
    with session_scope() as db:
        for cid in reversed(made):
            for row in db.scalars(select(BookRename).where(BookRename.comic_id == cid)):
                db.delete(row)
            if (comic := db.get(Comic, cid)) is not None:
                db.delete(comic)
        db.flush()
        cleanup_empty_series(db)
        book_authors.prune(db)


def _proposed(db) -> list[tuple]:
    db.flush()
    return [(fix.new, fix.reason, fix.sure) for fix in book_corrections.propose(db)]


def _applied(db, fix):
    """Applies like the review does: the values it goes by are checked before and after."""
    kind = corrections.KINDS[KIND]
    assert kind.current(db, fix) == fix.old
    kept = json.loads(json.dumps(kind.apply(db, fix)))
    db.flush()
    assert kind.current(db, fix) == fix.new
    return kept


def _taken_back(db, fix, kept) -> None:
    from dataclasses import replace

    corrections.KINDS[KIND].undo(db, replace(fix, kept=kept))
    db.flush()
    assert corrections.KINDS[KIND].current(db, fix) == fix.old


# --- what is proposed --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("file_name,title,stored,authors,reason,sure", [
    ("Zqviet Rooms - Mara Zqellwood.pdf", "Zqviet Rooms", ["Unknown author"], ["Mara Zqellwood"], "PLACEHOLDER", True),
    ("Zqviet Rooms.pdf", "Zqviet Rooms", ["user"], [], "PLACEHOLDER", True),
    ("Zqviet Rooms - Mara Zqellwood.pdf", "Zqviet Rooms", [], ["Mara Zqellwood"], "IN_NAME", True),
    ("Zqviet Rooms.pdf", "Zqviet Rooms", ["Zqellwood Adam"], ["Adam Zqellwood"], "ORDER", True),
    ("Zqviet Rooms.pdf", "Zqviet Rooms", ["Zqellwood M.", "Zqverrill T."], ["M. Zqellwood", "T. Zqverrill"], "ORDER", True),
    ("Zqviet Rooms.pdf", "Zqviet Rooms", ["Daniel Zqellwood, M.D."], ["Daniel Zqellwood"], "EXTRA", True),
    ("Zqviet Rooms.pdf", "Zqviet Rooms", ["Daniel Zqellwood Adam Zqverrill"], ["Daniel Zqellwood", "Adam Zqverrill"], "TWO", True),
    ("Qadam Zqverrill, Zqbor Zqellwood - Zqviet Rooms.pdf", "Zqviet Rooms", ["Zqbor Zqellwood Qadam Zqverrill"],
     ["Zqbor Zqellwood", "Qadam Zqverrill"], "TWO", True),
])
def test_the_authors_a_book_should_have(shelf, file_name, title, stored, authors, reason, sure):
    with session_scope() as db:
        shelf(db, file_name, title, stored)
        assert _proposed(db) == [({"creators": authors}, getattr(book_corrections, reason), sure)]


@pytest.mark.parametrize("file_name,title,stored,new,reason", [
    ("Zqdun 02 - The Salt Road - Adam Zqverrill.pdf", "Zqdun 02 - The Salt Road", ["Adam Zqverrill"],
     {"title": "The Salt Road", "series_name": "Zqdun", "number": "2"}, "CYCLE"),
    ("Zqserwer.pdf", "Zqserwer. Kompendium. Wydanie II", ["Adam Zqverrill"],
     {"title": "Zqserwer. Kompendium", "series_name": "Zqserwer. Kompendium", "edition": "Wydanie II"}, "EDITION"),
    ("Zqviet Rooms - Adam Zqverrill.pdf", "Zqwork7.indd", ["Adam Zqverrill"],
     {"title": "Zqviet Rooms", "series_name": "Zqviet Rooms"}, "JUNK"),
    ("Zqviet Rooms - Adam Zqverrill.pdf", "Zqviet Rooms - Verrill", ["Adam Zqverrill"], None, None),
    ("Zqviet Rooms - Adam Zqverrill.pdf", "Zqviet Rooms - Adam Zqverrill", ["Adam Zqverrill"],
     {"title": "Zqviet Rooms", "series_name": "Zqviet Rooms"}, "AUTHOR"),
])
def test_the_name_a_book_should_have(shelf, file_name, title, stored, new, reason):
    with session_scope() as db:
        shelf(db, file_name, title, stored)
        assert _proposed(db) == ([(new, getattr(book_corrections, reason), True)] if new else [])


def test_author_and_title_that_changed_places(shelf):
    with session_scope() as db:
        book = shelf(db, "Zqviet Rooms of Glass - Adam Zqverrill.pdf", "Adam Zqverrill", ["Zqviet Rooms of Glass"])
        [fix] = book_corrections.propose(db)
        assert (fix.old, fix.new) == ({"creators": ["Zqviet Rooms of Glass"], "title": "Adam Zqverrill"},
                                      {"creators": ["Adam Zqverrill"], "title": "Zqviet Rooms of Glass"})
        assert fix.reason == book_corrections.SWAPPED and fix.sure
        kept = _applied(db, fix)
        assert book.series_name == "Zqviet Rooms of Glass" == db.get(Series, book.series_id).name  # the stand-in follows
        book_authors.sync(db)  # after a run, by the review
        assert [a["name"] for a in book_authors.authors_of_books(db, [book.id])[book.id]] == ["Adam Zqverrill"]
        _taken_back(db, fix, kept)
        assert book.series_name == "Adam Zqverrill"


@pytest.mark.parametrize("file_name,title,stored,extra", [
    # right as they are, or nothing says better
    ("Zqviet Rooms - Mara Zqellwood.pdf", "Zqviet Rooms", ["Mara Zqellwood"], {}),
    ("Zqviet Rooms.pdf", "Zqviet Rooms", [], {}),
    ("Zqviet Rooms.pdf", "Zqviet Rooms", ["Zqbor Qadam"], {}),  # nobody listed: the order says nothing
    ("Zqviet Rooms.pdf", "Zqviet Rooms", ["Piers Anthony"], {}),
    ("Zqviet Rooms.pdf", "Zqviet Rooms", ["Mystery"], {}),
    ("Zqbor Qadam - Zqviet Rooms.pdf", "Zqviet Rooms", [], {}),  # only the shape of the name: a guess
    ("Zqviet Rooms - Ann Zqother.pdf", "Zqviet Rooms", ["Mara Zqellwood"], {}),  # the metadata said it
    ("Zqdun 2. The Salt Road.pdf", "Zqdun 2. The Salt Road", ["Adam Zqverrill"], {}),  # one bare number
    ("Zqviet Rooms.pdf", "Zqviet rooms.", ["Adam Zqverrill"], {}),
    ("Zqdun 02 - The Salt Road.pdf", "The Salt Road", ["Adam Zqverrill"], {"series": "Zqdun", "number": "2"}),
])
def test_books_that_are_left_alone(shelf, file_name, title, stored, extra):
    with session_scope() as db:
        shelf(db, file_name, title, stored, **extra)
        assert _proposed(db) == []


def test_the_first_volume_is_offered_when_the_others_are_there(shelf):
    with session_scope() as db:
        first = shelf(db, "Zqdun 1. The Salt Road.pdf", "Zqdun 1. The Salt Road", ["Adam Zqverrill"])
        shelf(db, "Zqdun 2. The Glass Tower.pdf", "The Glass Tower", ["Adam Zqverrill"], series="Zqdun", number="2")
        db.flush()
        [fix] = book_corrections.propose(db)
        assert fix.entity_id == first.id
        assert fix.new == {"title": "The Salt Road", "series_name": "Zqdun", "number": "1"}
        kept = _applied(db, fix)
        assert len({c.series_id for c in db.scalars(select(Comic).where(Comic.series_name == "Zqdun"))}) == 1
        assert first.number_value == 1 and first.number_kind == "issue"
        _taken_back(db, fix, kept)
        assert first.number is None and db.get(Series, first.series_id).name == "Zqdun 1. The Salt Road"


def test_two_corrections_of_one_book_are_two_decisions(shelf):
    with session_scope() as db:
        book = shelf(db, "Zqdun 02 - The Salt Road - Adam Zqverrill.pdf", "Zqdun 02 - The Salt Road", ["Unknown author"])
        fixes = list(book_corrections.propose(db))
        assert [set(f.new) for f in fixes] == [{"creators"}, {"title", "series_name", "number"}]
        kept = [_applied(db, f) for f in fixes]
        assert list(book_corrections.propose(db)) == []  # nothing is left to say
        for fix, values in zip(fixes, kept, strict=True):
            _taken_back(db, fix, values)
        assert book_authors.book_names(book) == ["Unknown author"] and book.title == "Zqdun 02 - The Salt Road"


# --- applying and taking back --------------------------------------------------------------------------------------------

def test_the_other_formats_follow_unless_they_differ(shelf):
    with session_scope() as db:
        book = shelf(db, "Zqviet Rooms.pdf", "Zqviet Rooms", ["Zqellwood Adam"])
        same = shelf(db, "Zqviet Rooms.epub", "Zqviet Rooms", ["Adam Zqellwood"], book_id=book.id, file_role="format")
        same.creators_json = json.dumps({"author": ["Zqellwood Adam"], "translator": ["Tom Zq"]})
        mine = shelf(db, "Zqviet Rooms.mobi", "Zqviet Rooms", ["Zqellwood Adam"], book_id=book.id, file_role="format")
        other = shelf(db, "Zqviet Rooms.azw3", "Zqviet Rooms", ["Ann Zqother"], book_id=book.id, file_role="format")
        lock(mine, "creators")
        mark_unsure(book, {"creators"})
        db.flush()
        fix = next(f for f in book_corrections.propose(db) if f.entity_id == book.id)
        kept = _applied(db, fix)
        assert json.loads(same.creators_json) == {"author": ["Adam Zqellwood"], "translator": ["Tom Zq"]}
        assert book_authors.book_names(mine) == ["Zqellwood Adam"] and book_authors.book_names(other) == ["Ann Zqother"]
        assert set(kept["comic_ids"]) == {book.id, same.id}
        assert "creators" not in locked_fields(book) and unsure_fields(book) == set()
        _taken_back(db, fix, kept)
        assert book_authors.book_names(same) == ["Zqellwood Adam"] and unsure_fields(book) == {"creators"}


def test_the_edition_of_the_other_formats_comes_and_goes(shelf):
    with session_scope() as db:
        title = "Zqserwer. Kompendium. Wydanie II"
        book = shelf(db, "Zqserwer.pdf", title, ["Adam Zqverrill"])
        same = shelf(db, "Zqserwer.epub", title, ["Adam Zqverrill"], book_id=book.id, file_role="format")
        [fix] = book_corrections.propose(db)
        kept = _applied(db, fix)
        assert (same.title, same.edition) == ("Zqserwer. Kompendium", "Wydanie II")
        _taken_back(db, fix, kept)
        assert (same.title, same.edition) == (title, None) == (book.title, book.edition)


def test_a_value_changed_since_is_not_taken_back(shelf):
    with session_scope() as db:
        book = shelf(db, "Zqdun 02 - The Salt Road.pdf", "Zqdun 02 - The Salt Road", ["Adam Zqverrill"])
        [fix] = book_corrections.propose(db)
        kept = _applied(db, fix)
        book.title = "The user's own"
        db.flush()
        assert corrections.KINDS[KIND].current(db, fix) != fix.new  # what the review checks first
        with pytest.raises(ValueError):
            _taken_back(db, fix, kept)
        assert book.title == "The user's own"


def test_a_name_taken_back_in_the_book_names_tool_is_not_offered_again(shelf):
    with session_scope() as db:
        shelf(db, "Zqserwer.pdf", "Zqserwer. Kompendium. Wydanie II", ["Adam Zqverrill"])
        [fix] = book_corrections.propose(db)
        kept = _applied(db, fix)
        book_titles.undo(db, kept["rename"])
        db.flush()
        assert list(book_corrections.propose(db)) == []


def test_the_people_of_the_library_split_a_joined_name(shelf):
    """No listed given name says it, but both halves are authors of other books."""
    with session_scope() as db:
        shelf(db, "Zqone.pdf", "Zqone", ["Zqbor Zqellwood"])
        shelf(db, "Zqtwo.pdf", "Zqtwo", ["Qadam Zqverrill"])
        joined = shelf(db, "Zqthree.pdf", "Zqthree", ["Zqbor Zqellwood Qadam Zqverrill"])
        assert [(f.entity_id, f.new, f.reason) for f in book_corrections.propose(db)] == [
            (joined.id, {"creators": ["Zqbor Zqellwood", "Qadam Zqverrill"]}, book_corrections.TWO)]


def test_the_review_is_linear_in_the_books(shelf):
    """The people and cycles are read once for all books: the statements do not grow with the square of the list."""
    from sqlalchemy import event

    counts = []
    with session_scope() as db:
        for size in (10, 40):
            for n in range(size):
                shelf(db, f"Zqmany {size} {n}.pdf", f"Zqmany {size} {n}", [f"Zqperson{size}x{n} Zq"])
            db.flush()
            seen: list[int] = []
            hook = lambda *a, seen=seen: seen.append(1)  # noqa: E731
            event.listen(db.get_bind(), "before_cursor_execute", hook)
            assert list(book_corrections.propose(db)) == []
            event.remove(db.get_bind(), "before_cursor_execute", hook)
            counts.append(len(seen) / len(list(db.scalars(select(Comic.id).where(Comic.file_name.like("Zqmany%"))))))
        assert counts[1] <= counts[0] * 1.2, counts
