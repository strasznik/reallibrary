"""Which book an imported highlight goes to, and which highlight of an export is one the user has
(services/highlights.py). Made-up names only."""

import json
from pathlib import Path

import pytest
from sqlalchemy import event, select

from app.db import session_scope
from app.models import Comic, Highlight
from app.services import highlight_parsers as hp
from app.services import highlights
from tests.test_file_safety_0_26 import _books_lib
from tests.test_regressions_0_04 import _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture
def shelf(libs):  # noqa: F811
    """A Books library of its own and a way to put a book there without a file."""
    with session_scope() as db:
        lib = _books_lib(db, libs)
        db.execute(Comic.__table__.delete().where(Comic.library_id == lib.id))
        lib_id, root = lib.id, Path(lib.path)

    def put(title, author=None, *, file_name=None, number=None, original_name=None):
        name = file_name or f"{title}.epub".replace(":", "")
        with session_scope() as db:
            at = db.query(Comic).count()
            comic = Comic(library_id=lib_id, path=str(root / str(at) / name), file_name=name, title=title, number=number,
                          original_name=original_name, file_ext=".epub", format="book", file_size=1, file_mtime=1.0,
                          creators_json=json.dumps({"author": [author] if isinstance(author, str) else author or []}))
            db.add(comic)
            db.flush()
            return comic.id

    yield put
    with session_scope() as db:
        db.execute(Comic.__table__.delete().where(Comic.library_id == lib_id))


def clip(title, author, text="A line to keep", location="17-18"):
    who = f" ({author})" if author else ""
    return (f"{title}{who}\n- Your Highlight on page 1 | Location {location} | Added on Monday, 3 January 2022 10:00:00\n\n"
            f"{text}\n==========\n")


def found(title, author=None, file_name=None):
    with session_scope() as db:
        return highlights.Matcher(db).match(hp.Book(title=title, author=author, file_name=file_name))


@pytest.mark.parametrize(("written", "names", "one"), [
    ("Quill, Ada", ["Ada Quill"], True),
    ("A. Quill", ["Ada Quill"], True),
    ("Quill", ["Ada Quill"], True),
    ("Ben Ash; Ada Quill", ["Ada Quill"], True),
    ("Ben Ash, Ada Quill", ["Ada Quill", "Carl Elm"], True),
    ("Żółć, Łucja", ["Lucja Zolc"], True),
    ("Ben Quill", ["Ada Quill"], False),
    ("B. Quill", ["Ada Quill"], False),
    ("Ben Ash", ["Ada Quill", "Carl Elm"], False),
    (None, ["Ada Quill"], None),
    ("Unknown", ["Ada Quill"], None),
    ("Ada Quill", [], None),
    ("Ada Quill", ["Unknown author"], None),
    ("Ада Квилл", ["Ada Quill"], None),  # another alphabet says nothing
    ("Ада Квилл", ["Бен Эш"], False),
])
def test_one_author(written, names, one):
    assert highlights._one_author(written, names) is one


def test_the_title_alone_is_not_the_book(shelf):
    emma = shelf("Red Doors", "Ada Quill")
    assert found("Red Doors", "Quill, Ada") == emma
    assert found("Red Doors (English Edition)", "Ada Quill") == emma
    assert found("Red Doors", None) == emma
    assert found("Red Doors", "Ben Ash") is None  # another book of the same title
    silent = shelf("Red Doors")
    assert found("Red Doors", "Ada Quill") == emma  # the book of the author, not the one that names nobody
    assert found("Red Doors", "Ben Ash") == silent
    assert found("Red Doors") is None


def test_a_subtitle_may_be_missing_on_one_side(shelf):
    aftermath = shelf("Long War: Aftermath", "Carl Elm")
    assert found("Long War", "Carl Elm") == aftermath
    assert found("Long War: Before", "Carl Elm") is None  # two subtitles, two books
    assert found("Long War", "Dana Fir") is None
    whole = shelf("Tea and Rain", "Ada Quill")
    assert found("Tea and Rain - A Novel", "Ada Quill") == whole
    assert found("Tea and Rain: A Novel", "Ben Ash") is None


def test_another_volume_is_another_book(shelf):
    first = shelf("Tea and Rain", "Ada Quill", number="1")
    assert found("Tea and Rain: Volume 1", "Ada Quill") == first
    assert found("Tea and Rain", "Ada Quill") == first
    for title in ("Tea and Rain - Volume 2", "Tea and Rain: tom II", "Tea and Rain: 2. The Pot"):
        assert found(title, "Ada Quill") is None, title
    assert found("Tea and Rain: 1984", "Ada Quill") == first  # a year is no volume


def test_the_file_name_on_the_device(shelf):
    one = shelf("Something Else", "Ada Quill", file_name="story.epub")
    two = shelf("Another", "Ben Ash", file_name="story.epub")
    assert found("Story", "Ada Quill", "Story.epub") == one
    assert found("Story", "Ben Ash", "story.epub") == two
    assert found("Story", "Carl Elm", "story.epub") is None
    assert found("Story", None, "story.epub") is None  # two files of that name
    old = shelf("Third", "Ada Quill", file_name="new name.epub", original_name="Shop/old name.epub")
    assert found("Third one", "Ada Quill", "old name.epub") == old


def _rows(uid):
    with session_scope() as db:
        return [(h.comic_id, h.text, h.location) for h in
                db.scalars(select(Highlight).where(Highlight.user_id == uid).order_by(Highlight.id))]


def _import(uid, text, comic_id=None):
    with session_scope() as db:
        return highlights.import_text(db, uid, "My Clippings.txt", text, comic_id=comic_id)


def test_on_a_books_page_the_file_is_that_book(shelf):
    uid = _user("hl-here", "reader-pass-0117")
    other = shelf("Red Doors", "Ada Quill")
    here = shelf("Rote Tueren", "Ada Quill")
    text = clip("Red Doors", "Ada Quill")
    result = _import(uid, text)
    assert result.matched_books[0]["comic_id"] == other and _rows(uid) == [(other, "A line to keep", "17-18")]
    result = _import(uid, text, here)  # the user says where it belongs: moved, not doubled
    assert (result.added, result.updated) == (0, 1) and _rows(uid) == [(here, "A line to keep", "17-18")]
    result = _import(uid, text)  # the whole file later: it stays where the user put it
    assert (result.added, result.updated, result.unchanged) == (0, 0, 1) and _rows(uid)[0][0] == here
    assert _import(uid, text, here).unchanged == 1


def test_a_file_of_several_books_keeps_its_own_matching(shelf):
    uid = _user("hl-many", "reader-pass-0117")
    one, two = shelf("Red Doors", "Ada Quill"), shelf("Tea and Rain", "Ben Ash")
    page = shelf("Long War", "Carl Elm")
    result = _import(uid, clip("Red Doors", "Ada Quill", "One") + clip("Tea and Rain", "Ben Ash", "Two") +
                     clip("Nothing Here", "Dana Fir", "Three"), page)
    assert [(b["title"], b["comic_id"]) for b in result.matched_books] == [("Red Doors", one), ("Tea and Rain", two)]
    assert [b["title"] for b in result.unmatched_books] == ["Nothing Here"]


def test_a_highlight_put_on_a_page_is_not_doubled_by_the_whole_file(shelf):
    uid = _user("hl-page-first", "reader-pass-0117")
    here = shelf("Rote Tueren", "Ada Quill")
    text = clip("Red Doors", "Ada Quill")
    assert _import(uid, text, here).added == 1
    result = _import(uid, text + clip("Nothing Here", "Dana Fir"))
    assert result.added == 1 and [b["comic_id"] for b in result.matched_books] == [here]
    # the same words in another author's book of that title are that book's
    assert _import(uid, clip("Red Doors", "Ben Ash") + clip("Nothing Here", "Dana Fir")).added == 1


def test_a_short_text_at_two_places_is_two_highlights(shelf):
    uid = _user("hl-short", "reader-pass-0117")
    text = clip("Red Doors", "Ada Quill", "Not today", "100-101") + clip("Red Doors", "Ada Quill", "Not today.", "900-901")
    assert _import(uid, text).added == 2
    again = _import(uid, text)
    assert (again.added, again.updated, again.unchanged) == (0, 0, 2)
    book = shelf("Red Doors", "Ada Quill")
    assert _import(uid, text).updated == 2 and [r[0] for r in _rows(uid)] == [book, book]
    long = "A sentence of a book that nobody would write at two places of it"
    assert _import(uid, clip("Red Doors", "Ada Quill", long, "5-6") + clip("Red Doors", "Ada Quill", long, "7-9")).added == 1
    # an export that does not say the place: the highlight is known
    export = json.dumps({"title": "Red Doors", "author": "Ada Quill", "entries": [{"text": "Not today", "page": 3}]})
    with session_scope() as db:
        assert highlights.import_text(db, uid, "a.json", export).added == 0


def test_highlights_stored_before_short_texts_had_a_place(shelf):
    import hashlib

    uid = _user("hl-old", "reader-pass-0117")
    book = shelf("Red Doors", "Ada Quill")
    with session_scope() as db:
        db.add(Highlight(user_id=uid, comic_id=book, book_title="Red Doors", book_author="Ada Quill", text="Not today",
                         location="100-101", source="kindle",
                         fingerprint=hashlib.sha1(f"c{book}\nnot today".encode()).hexdigest()))
    text = clip("Red Doors", "Ada Quill", "Not today", "100-101") + clip("Red Doors", "Ada Quill", "Not today", "900-901")
    assert _import(uid, text).added == 1
    assert _import(uid, text).added == 0 and [r[2] for r in _rows(uid)] == ["100-101", "900-901"]


def test_a_big_file_is_written_at_the_end(shelf):
    uid = _user("hl-big", "reader-pass-0117")
    shelf("Red Doors", "Ada Quill")
    text = "".join(clip("Red Doors", "Ada Quill", f"Sentence number {i} of a book with many highlights", f"{i}-{i}")
                   for i in range(1, 501))
    said = []

    def note(conn, cursor, statement, parameters, context, executemany):
        said.append(statement.split()[0])

    with session_scope() as db:
        engine = db.get_bind()
        event.listen(engine, "before_cursor_execute", note)
        try:
            assert highlights.import_text(db, uid, "My Clippings.txt", text).added == 500
        finally:
            event.remove(engine, "before_cursor_execute", note)
    assert len([word for word in said if word != "INSERT"]) < 30
    first = next(i for i, word in enumerate(said) if word == "INSERT")
    assert "SELECT" not in said[first:]  # nothing is read once the write has begun
