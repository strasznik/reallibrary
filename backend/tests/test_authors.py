"""0.35: the author page lists a person's other works across the libraries: any role, any spelling and word
order of the name, grouped by library and series; the Dump, switched-off libraries, missing files and a book's
other formats stay out. Database only."""

import json

import pytest
from sqlalchemy import delete, event, func, select

from app.api.library import author_works
from app.db import get_engine, session_scope
from app.models import Comic, Library, ReadProgress, Series, User
from app.services.authors import author_key
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.query_threads import foreground


@pytest.fixture(autouse=True)
def _remove_rows_afterwards(libs):  # noqa: F811
    """The rows made here have no files: other tests (backfills, one-time passes) must not meet them."""
    with session_scope() as db:
        last = db.scalar(select(func.max(Comic.id))) or 0
    yield
    with session_scope() as db:
        db.execute(delete(ReadProgress).where(ReadProgress.comic_id > last))
        db.execute(delete(Comic).where(Comic.id > last))
        db.execute(delete(Series).where(Series.key.like("authorstest-%")))
        db.execute(delete(Library).where(Library.name.like("Authortest %")))


def test_author_key_matches_spellings_and_order():
    assert author_key("Andrzej Zornak") == author_key("Zornak Andrzej") == author_key("ZORNAK, Andrzej")
    assert author_key("Łukasz Zymborski") == author_key("Lukasz Zymborski")
    assert author_key("Andrzej Zornák") == author_key("andrzej zornak")
    assert author_key("J.R.R. Tolkien") == author_key("J. R. R. Tolkien")
    # initials go when two full words remain; with one full word they stay (no merging by surname alone)
    assert author_key("Brian K. Vaughan") == author_key("Brian Vaughan") == author_key("Vaughan, Brian K.") \
        == author_key("brian k vaughan") == "brian vaughan"
    assert author_key("Jean-Claude J. Van Damme") == author_key("Jean-Claude Van Damme")
    assert author_key("J.R.R. Tolkien") != author_key("J. Tolkien") != author_key("Tolkien")
    assert author_key("J.R.R. Tolkien") == "j r r tolkien"
    assert author_key("A. B. Smith") != author_key("Smith")
    assert author_key("Brian Vaughan") != author_key("Brian Michael Vaughan")  # a full middle name is a word
    assert author_key("Stan Lee") != author_key("Stan Lees")
    assert author_key("  ") == ""


def _lib(db, name, kind, **kw):
    lib = db.scalar(select(Library).where(Library.name == name))
    if lib is None:
        lib = Library(name=name, path=f"/nonexistent/authors-test/{name}", kind=kind, **kw)
        db.add(lib)
        db.flush()
    return lib


def _comic(db, lib, name, creators, series=None, **kw):
    c = Comic(library_id=lib.id, path=f"{lib.path}/{name}", file_name=name, file_ext=".cbz", file_size=1,
              file_mtime=0, series_name=series.name if series else name, series_id=series.id if series else None,
              creators_json=json.dumps(creators, ensure_ascii=False), **kw)
    db.add(c)
    db.flush()
    return c


def _series(db, lib, name):
    s = Series(library_id=lib.id, name=name, key=f"authorstest-{name.lower()}")
    db.add(s)
    db.flush()
    return s


def test_author_works_across_libraries(libs):  # noqa: F811
    with session_scope() as db:
        comics = _lib(db, "Comics", "comic")
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        books = _lib(db, "Authortest Books", "book", sort_order=5)
        off = _lib(db, "Authortest Off", "comic", enabled=False)
        run = _series(db, comics, "Quillfeather Saga")
        a1 = _comic(db, comics, "q1.cbz", {"writer": ["Zenobia Quillfeather"], "artist": ["Other Person"]}, run, year=2001, number="1")
        a2 = _comic(db, comics, "q2.cbz", {"writer": ["Zenobia Quillfeather"]}, run, year=2003, number="2")
        _comic(db, comics, "q3.cbz", {"writer": ["Someone Else"]}, run, year=2004, number="3")  # same series, not hers
        guest = _series(db, comics, "Anthology Of Others")
        cover = _comic(db, comics, "anth.cbz", {"writer": ["X"], "cover": ["QUILLFEATHER, Zenobia"]}, guest, year=1999)
        book = _comic(db, books, "book.epub", {"author": ["Quillfeather Zenobia"]}, title="A Book Of Hers", year=2010,
                      format="book")
        # another format of the book (listed with the book), the Dump, a switched-off library, a missing file:
        _comic(db, books, "book.pdf", {"author": ["Zenobia Quillfeather"]}, book_id=book.id, file_role="format")
        _comic(db, dump, "dumped.cbz", {"writer": ["Zenobia Quillfeather"]})
        _comic(db, off, "off.cbz", {"writer": ["Zenobia Quillfeather"]})
        _comic(db, comics, "gone.cbz", {"writer": ["Zenobia Quillfeather"]}, missing=True)
        _comic(db, comics, "near.cbz", {"writer": ["Zenobia Quillfeathers"]})  # a different name
        user = db.scalar(select(User))
        db.add(ReadProgress(user_id=user.id, comic_id=a1.id, page=3, completed=True))
        db.commit()

        out = author_works(name="Quillfeather Zenobia", db=db, user=user)
        assert out["name"] == "Zenobia Quillfeather"  # the spelling most items use
        assert out["total"] == 4
        assert {r["role"]: r["count"] for r in out["roles"]} == {"author": 1, "writer": 2, "cover": 1}
        assert [lib["name"] for lib in out["libraries"]] == ["Comics", "Authortest Books"]  # library order
        groups = out["libraries"][0]["groups"]
        assert [g["name"] for g in groups] == ["Anthology Of Others", "Quillfeather Saga"]  # by year
        saga = groups[1]
        assert (saga["series_id"], saga["count"], saga["series_count"], saga["read_count"]) == (run.id, 2, 3, 1)
        assert saga["years"] == [2001, 2003] and saga["roles"] == ["writer"] and saga["comic"] is None
        assert groups[0]["roles"] == ["cover"] and groups[0]["comic"]["id"] == cover.id  # one item: opens the item
        bk = out["libraries"][1]["groups"][0]
        assert bk["comic"]["id"] == book.id and bk["roles"] == ["author"] and bk["count"] == 1

        assert author_works(name="Nobody Atall", db=db, user=user)["libraries"] == []


def test_author_works_query_count_is_flat(libs):  # noqa: F811
    """A few queries whatever the number of matches: no query per comic or per series."""
    with session_scope() as db:
        comics = _lib(db, "Comics", "comic")
        for n in range(12):
            s = _series(db, comics, f"Flatcount {n}")
            for i in range(3):
                _comic(db, comics, f"flat-{n}-{i}.cbz", {"writer": ["Ignatius Flatcount"]}, s, year=2000 + n)
        db.commit()
        user = db.scalar(select(User))
        count = [0]

        def bump(*a, **kw):
            count[0] += foreground()

        event.listen(get_engine(), "before_cursor_execute", bump)
        try:
            out = author_works(name="Ignatius Flatcount", db=db, user=user)
        finally:
            event.remove(get_engine(), "before_cursor_execute", bump)
        assert out["total"] == 36 and len(out["libraries"][0]["groups"]) == 12
        assert count[0] <= 10, count[0]


def test_author_search(libs):  # noqa: F811
    from app.services.authors import search

    with session_scope() as db:
        comics = _lib(db, "Comics", "comic")
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        _comic(db, comics, "srch1.cbz", {"writer": ["Wilhelmina Ostrowska"], "inker": ["Wilhelmina Ostrowska"]})
        _comic(db, comics, "srch2.cbz", {"author": ["Ostrowska Wilhelmina"]})
        _comic(db, comics, "srch3.cbz", {"writer": ["Wilhelm Ostrowski"]})
        _comic(db, dump, "srch4.cbz", {"writer": ["Wilhelmina Ostrowska"]})  # the Dump does not count
        db.commit()
        hits = search(db, "ostrowsk")
        assert hits == [{"name": "Wilhelmina Ostrowska", "count": 2}, {"name": "Wilhelm Ostrowski", "count": 1}]
        assert search(db, "ostrowska WILHELMINA") == [{"name": "Wilhelmina Ostrowska", "count": 2}]
        assert search(db, "zzzz-nobody") == []


def test_initials_match_through_the_candidate_step(libs):  # noqa: F811
    """The SQL candidate step never requires an initial: both spellings are found from either one."""
    with session_scope() as db:
        comics = _lib(db, "Comics", "comic")
        a = _comic(db, comics, "init1.cbz", {"writer": ["Quentin R. Marlowsky"]})
        b = _comic(db, comics, "init2.cbz", {"writer": ["Quentin Marlowsky"]})
        c = _comic(db, comics, "init3.cbz", {"author": ["Marlowsky, Quentin R."]})
        _comic(db, comics, "init4.cbz", {"writer": ["Q. Marlowsky"]})  # one full word left: another person
        db.commit()
        user = db.scalar(select(User))
        for name in ("Quentin Marlowsky", "Quentin R. Marlowsky", "Marlowsky Quentin R"):
            out = author_works(name=name, db=db, user=user)
            ids = {g["comic"]["id"] for lib in out["libraries"] for g in lib["groups"]}
            assert ids == {a.id, b.id, c.id}, name
        assert author_works(name="Q. Marlowsky", db=db, user=user)["total"] == 1
