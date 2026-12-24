"""Two authors who were made one are two again after Undo and "Separate this spelling", with their books and their
biographies, whatever letters their names have (services/book_authors.py). Made-up names only."""

import json

import pytest
from sqlalchemy import select, text

from app.db import get_engine, session_scope
from app.migrations import AUTHORS_APART_PASS, _authors_taken_apart
from app.models import Author, AuthorAlias, AuthorMerge, BookAuthor, Comic
from app.services import book_authors
from app.services.authors import author_key
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_56_authors_cycles import _author_of, _book


@pytest.fixture
def two(libs, request):  # noqa: F811
    """Books of two authors, a third book by both: (the first author, the second, the ids of the three books)."""
    mark = f"Zq{abs(hash(request.node.name)) % 10 ** 6}"
    first, second = f"Michał Gołąb{mark}", "Żółć Łódź"
    with session_scope() as db:
        for alias in db.scalars(select(AuthorAlias).where(AuthorAlias.key == author_key(second))):
            author = db.get(Author, alias.author_id)
            db.delete(alias)
            db.flush()
            db.delete(author)
        books = [_book(db, libs, mark, f"{mark} {n}", who) for n, who in
                 (("One", [first]), ("Two", [second]), ("Three", [first, second]))]
        db.commit()
        book_authors.sync_all(db)
        a, b = _author_of(db, books[2])
        yield a.id, b.id, [c.id for c in books]


def _linked(book_ids):
    with session_scope() as db:
        book_authors.sync_all(db)
        return [[a.id for a in _author_of(db, db.get(Comic, cid))] for cid in book_ids]


def _merge(target, source):
    with session_scope() as db:
        return book_authors.merge(db, db.get(Author, target), db.get(Author, source)).id


def _undo(merge_id):
    with session_scope() as db:
        return book_authors.undo_merge(db, db.get(AuthorMerge, merge_id)).id


def test_undo_returns_the_books(two):
    a, b, books = two
    merge = _merge(a, b)
    assert _linked(books) == [[a], [a], [a]]
    assert _undo(merge) == b
    assert _linked(books) == [[a], [b], [a, b]]


def test_separate_returns_the_books(two):
    a, b, books = two
    _merge(a, b)
    with session_scope() as db:
        new = book_authors.separate(db, db.get(Author, a), author_key("Żółć Łódź")).id
    assert _linked(books) == [[a], [new], [a, new]]


@pytest.mark.parametrize(("own", "since", "left"), [
    (None, None, None),  # the biography the merge brought goes back with its author
    ("Of the first", None, "Of the first"),
    (None, "Written since", "Written since"),
])
def test_undo_returns_the_biography(two, own, since, left):
    a, b, _ = two
    with session_scope() as db:
        book_authors.set_bio(db, db.get(Author, b), "Of the second")
        if own:
            book_authors.set_bio(db, db.get(Author, a), own)
        else:
            db.get(Author, a).bio_source = "none"  # nobody knew the person
    merge = _merge(a, b)
    if since:
        with session_scope() as db:
            book_authors.set_bio(db, db.get(Author, a), since)
    _undo(merge)
    with session_scope() as db:
        first, second = db.get(Author, a), db.get(Author, b)
        assert (first.bio, second.bio) == (left, "Of the second")
        assert first.bio_source == ("owner" if left else "none")


def test_the_same_biography_of_its_own_stays(two):
    a, b, _ = two
    with session_scope() as db:
        for author in (a, b):
            book_authors.set_bio(db, db.get(Author, author), "One text")
    _undo(_merge(a, b))
    with session_scope() as db:
        assert db.get(Author, a).bio == "One text"


def test_a_merge_of_an_older_version_is_undone_too(two):
    a, b, books = two
    with session_scope() as db:
        book_authors.set_bio(db, db.get(Author, b), "Of the second")
    merge = _merge(a, b)
    with session_scope() as db:
        row = db.get(AuthorMerge, merge)
        snap = json.loads(row.source_json)
        row.source_json = json.dumps({k: v for k, v in snap.items() if k not in ("bio_given", "target_bio_source")})
    _undo(merge)
    with session_scope() as db:
        assert db.get(Author, a).bio is None and db.get(Author, a).bio_source is None
    assert _linked(books) == [[a], [b], [a, b]]


def test_books_an_older_version_left_with_the_other_author(two):
    a, b, books = two
    merge = _merge(a, b)
    _undo(merge)
    with session_scope() as db:  # as it was left: the alias is back, the books are not
        for comic in db.scalars(select(Comic).where(Comic.id.in_(books))):
            comic.authors_dirty = False
    assert _linked(books) == [[a], [a], [a]]
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM settings WHERE key = :k"), {"k": AUTHORS_APART_PASS})
        _authors_taken_apart(conn)
        _authors_taken_apart(conn)
    assert _linked(books) == [[a], [b], [a, b]]
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.id.in_(books))):
            assert not comic.authors_dirty
    with get_engine().begin() as conn:
        _authors_taken_apart(conn)  # once
    with session_scope() as db:
        assert not db.scalar(select(Comic.id).where(Comic.authors_dirty.is_(True), Comic.id.in_(books)))
        assert db.scalar(select(BookAuthor.author_id).where(BookAuthor.comic_id == books[1])) == b
