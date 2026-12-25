"""Lists and counts over a whole library read rows of the columns they need, in a number of queries that does not grow
with the library: whole items carry the names of all their pages, and a large library passed the memory of the app.
Made-up names only."""

import json
import re
from contextlib import contextmanager

import pytest
from sqlalchemy import delete, event, select

from app.api import admin, books, library, manage
from app.db import get_engine, session_scope
from app.models import (
    Author, BookAuthor, Comic, DuplicateGroup, DuplicateMember, Library, Series, Tag, TagSuggestion, User,
)
from app.services import book_duplicates, reading_plans, series_fixes, universe_cleanup
from tests.query_threads import foreground
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

MARK = "Zylarge"


@contextmanager
def statements():
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_a):
        if foreground():
            seen.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.fixture
def lib(libs):  # noqa: F811
    """An empty library of a kind; everything in it goes at the end."""
    made = []

    def make(kind: str) -> int:
        with session_scope() as db:
            row = Library(name=f"{MARK} {kind} {len(made)}", path=f"/{MARK}/{kind}/{len(made)}", kind=kind)
            db.add(row)
            db.flush()
            made.append(row.id)
            return row.id

    yield make
    with session_scope() as db:
        for lib_id in made:
            for comic in db.scalars(select(Comic).where(Comic.library_id == lib_id)):
                db.delete(comic)
            db.flush()
            db.delete(db.get(Library, lib_id))
        for author in db.scalars(select(Author).where(Author.name.startswith(MARK))):
            db.delete(author)


def _series(db, lib_id: int, name: str, **values) -> Series:
    row = Series(library_id=lib_id, name=f"{MARK} {name}", **{"key": f"{MARK} {name}".replace(" ", "").lower()} | values)
    db.add(row)
    db.flush()
    return row


def _item(db, series: Series, n: int, **values) -> Comic:
    name = f"{series.key.replace('@', '-')} {n:03}.cbz"
    row = Comic(**{"library_id": series.library_id, "series_id": series.id, "series_name": series.name, "number": str(n),
                   "number_value": float(n), "path": f"/{MARK}/{series.library_id}/{name}", "file_name": name, "file_ext": ".cbz",
                   "file_size": 10 + n, "file_mtime": float(n), "format": "issue", "page_count": 2,
                   "pages_json": json.dumps(["1.jpg", "2.jpg"])} | values)
    db.add(row)
    db.flush()
    return row


def _admin(db) -> User:
    return db.scalar(select(User).where(User.is_admin.is_(True))) or User(username="x", password_hash="x", is_admin=True)


def _light(seen: list[str]) -> bool:
    """No statement reads the names of the pages (a filter by them is no reading)."""
    return not [s for s in seen if "comics.pages_json" in re.split(r"\bFROM\b", s)[0]]


def _grows(ask, more, *, whole=False) -> tuple[int, int]:
    """How many queries ``ask`` makes, before and after ``more`` adds rows (``whole``: it may read whole items)."""
    counts = []
    for step in (None, more):
        if step:
            step()
        with session_scope() as db, statements() as seen:
            ask(db)
        assert whole or _light(seen)
        counts.append(len(seen))
    return counts[0], counts[1]


def test_the_universes_of_the_plans_page(lib):
    lib_id = lib("comic")
    with session_scope() as db:
        s = _series(db, lib_id, "Hero", universe=f"{MARK} World")
        first, second = _item(db, s, 2, cover_page=3), _item(db, s, 1)
        _item(db, s, 3, missing=True)
        _item(db, s, 4, book_id=first.id)
        cover = f"/api/comics/{second.id}/cover?v={second.cover_page}-1"

    def ask(db):
        return next(u for u in reading_plans.universes(db) if u["universe"] == f"{MARK} World")

    with session_scope() as db:
        assert ask(db) | {} == {"universe": f"{MARK} World", "kind": "comic", "series_count": 1, "comic_count": 2,
                                "covers": [cover], "series": [f"{MARK} Hero"], "plan_count": 0}

    def more():
        with session_scope() as db:
            for n in range(5):
                other = _series(db, lib_id, f"Hero {n}", universe=f"{MARK} World")
                for i in range(1, 4):
                    _item(db, other, i)

    few, many = _grows(ask, more)
    assert few == many


def test_the_series_to_put_right(lib):
    """Only annuals and collected editions next to a run of single issues are looked into, the rest is counted."""
    lib_id = lib("comic")

    def books(n: int) -> list[str]:
        with session_scope() as db:
            run = _series(db, lib_id, f"Run {n}", key=f"zylargerun{n}", year=1995)
            for i in range(1, 4):
                _item(db, run, i, year=1995)
            tpb = _series(db, lib_id, f"Run {n}", key=f"zylargerun{n}@2001", year=2001)
            _item(db, tpb, 1, format="tpb", year=2001, collected_json=json.dumps(
                [{"title": f"{MARK} Run {n}", "start": "1", "end": "3", "year": 1995, "label": "#1-3"}]))
            annual = _series(db, lib_id, f"Run {n} Annual", key=f"zylargerun{n}annual", year=1996)
            _item(db, annual, 1, year=1996, special=True)
            _item(db, annual, 2, year=1997, special=True)
            alone = _series(db, lib_id, f"Alone {n}", key=f"zylargealone{n}")
            _item(db, alone, 1, format="tpb")
            _item(db, alone, 2, missing=True)
            return [f"collected_join:{tpb.id}", f"annual_split:{annual.id}"]

    def ask(db) -> dict:
        return {item["id"]: item for item in series_fixes.proposals(db)["items"] if item["series"]["name"].startswith(MARK)}

    ids = books(0)
    with session_scope() as db:
        found = ask(db)
        assert sorted(found) == sorted(ids)
        assert found[ids[0]]["series"]["comics"] == 1 and found[ids[0]]["target"]["comics"] == 3
        assert found[ids[1]]["groups"] == [{"year": 1996, "comics": 1}, {"year": 1997, "comics": 1}]

    def plain():  # what needs no look costs no query
        with session_scope() as db:
            for n in range(5):
                s = _series(db, lib_id, f"Plain {n}", key=f"zylargeplain{n}")
                _item(db, s, 1), _item(db, s, 2, format="tpb")

    few, many = _grows(ask, plain)
    assert few == many


def test_the_tag_suggestions(lib):
    lib_id = lib("comic")

    def suggest(numbers) -> None:
        with session_scope() as db:
            s = db.scalar(select(Series).where(Series.library_id == lib_id)) or _series(db, lib_id, "Hero")
            for n in numbers:
                c = _item(db, s, n, title=f"Title {n}", missing=n == 3, cover_source="google" if n == 2 else None)
                db.add(TagSuggestion(tag_name=f"{MARK} Two", tag_key="zylargetwo", comic_id=c.id, source="title"))
                if n == 1:
                    db.add(TagSuggestion(tag_name=f"{MARK} One", tag_key="zylargeone", comic_id=c.id))

    def ask(db):
        return [g for g in library.tag_suggestions(db=db, user=_admin(db)) if g["key"].startswith("zylarge")]

    suggest((1, 2, 3))
    with session_scope() as db:
        two, one = ask(db)
        ids = list(db.scalars(select(Comic.id).where(Comic.library_id == lib_id).order_by(Comic.id)))
    assert (one["key"], one["name"], one["kind"], len(one["comics"])) == ("zylargeone", f"{MARK} One", "tag", 1)
    assert two["comics"] == [
        {"id": ids[0], "series_name": f"{MARK} Hero", "number": "1", "title": "Title 1", "found_in": "title",
         "cover_url": f"/api/comics/{ids[0]}/cover?v=0-1"},
        {"id": ids[1], "series_name": f"{MARK} Hero", "number": "2", "title": "Title 2", "found_in": "title",
         "cover_url": f"/api/comics/{ids[1]}/cover?v=0-2-google"}]
    with session_scope() as db:  # a file without a series is named by its own text
        db.get(Comic, ids[0]).series_id = None
        db.get(Comic, ids[0]).series_name = "Loose"
    with session_scope() as db:
        assert [c["series_name"] for c in ask(db)[0]["comics"]] == ["Loose", f"{MARK} Hero"]
    few, many = _grows(ask, lambda: suggest(range(4, 12)))
    assert few == many

    with session_scope() as db, statements() as seen:  # and what "Tidy tags" reads of them
        assert set(universe_cleanup.make_plan(db).suggestions) >= set(
            db.scalars(select(TagSuggestion.id).where(TagSuggestion.tag_key == "zylargetwo")))
    assert not [s for s in seen if "tag_suggestions.created_at" in s] and _light(seen)


def test_the_languages_read_from_the_pages(lib):
    lib_id = lib("comic")
    with session_scope() as db:
        before = {r["language"]: r["count"] for r in admin.detected_languages(db=db, user=_admin(db))["items"]}
        s = _series(db, lib_id, "Hero")
        for n, (language, source, locked) in enumerate((
                ("xx", "ocr", []), ("xx", "ocr", ["title"]), ("xx", "ocr", ["language", "title"]), ("xx", "manual", []),
                ("xy", "ocr", ["other_language"]), ("xz", "ocr", ["language"]), ("xy", "ocr", []), ("xw", "ocr", []))):
            _item(db, s, n, language=language, language_source=source, locked_fields_json=json.dumps(locked))
    with session_scope() as db, statements() as seen:
        items = admin.detected_languages(db=db, user=_admin(db))["items"]
        assert {r["language"]: r["count"] for r in items if r["count"]} == before | {"xx": 2, "xy": 2, "xw": 1}
        assert [r["count"] for r in items] == sorted((r["count"] for r in items), reverse=True)
        assert [r["language"] for r in items if r["language"] in ("xx", "xy")] == ["xx", "xy"]  # equal counts: as found
    assert _light(seen)


def test_the_download_of_all_books(lib):
    lib_id = lib("book")

    def shelve(numbers) -> None:
        with session_scope() as db:
            for n in numbers:
                s = _series(db, lib_id, f"Cycle {n}")
                book = _item(db, s, n, format="book", file_ext=".epub", title=f"Book {n}",
                             creators_json=json.dumps({"author": [f"Own Name {n}"]}))
                _item(db, s, n, format="book", file_ext=".mobi", book_id=book.id, file_role="format", path=f"/{MARK}/{n}.mobi")
                if n % 2:
                    author = Author(name=f"{MARK} Author {n}")
                    db.add(author)
                    db.flush()
                    db.add(BookAuthor(comic_id=book.id, author_id=author.id, position=0, spelling=f"Own Name {n}"))

    def ask(db):
        return books.export_summary(lang="en", db=db, user=_admin(db))

    with session_scope() as db:
        before = ask(db)["all"]["books"]
    shelve((1, 2))
    from app.services import book_export

    with session_scope() as db:
        assert ask(db)["all"]["books"] == before + 2
        entries, _stats = book_export.plan(db, None, check_files=False, library_ids=[lib_id])
        assert [e.name.split("/")[1:3] for e in entries] == [["Own Name 2", f"{MARK} Cycle 2"],
                                                             [f"{MARK} Author 1", f"{MARK} Cycle 1"]]
    few, many = _grows(ask, lambda: shelve(range(3, 13, 2)))
    assert few == many


def test_the_duplicates_decided_before(lib):
    lib_id = lib("comic")

    def group(numbers) -> None:
        with session_scope() as db:
            for n in numbers:
                s = _series(db, lib_id, f"Twice {n}")
                g = DuplicateGroup(reason="same_issue", signature=f"{MARK}:{n}", status="resolved")
                g.members = [DuplicateMember(comic_id=_item(db, s, i, number="1", title=f"Copy {i}").id) for i in (1, 2)]
                db.add(g)

    def ask(db):
        return manage.list_duplicates(status="resolved", db=db, user=_admin(db))

    group((1,))
    with session_scope() as db:
        (row,) = [g for g in ask(db) if g["members"] and g["members"][0]["path"].startswith(f"/{MARK}")]
        assert [(m["title"], m["series_name"], m["library_id"]) for m in row["members"]] == [
            ("Copy 2", f"{MARK} Twice 1", lib_id), ("Copy 1", f"{MARK} Twice 1", lib_id)]
    few, many = _grows(ask, lambda: group(range(2, 8)))
    assert few == many


def test_the_duplicates_among_books(lib):
    """What the rules for books ask of a copy (its other files, its tags) is asked once for the whole list."""
    lib_id = lib("book")
    titles = {}

    def group(numbers) -> None:
        with session_scope() as db:
            tag = db.scalar(select(Tag).where(Tag.name == MARK)) or Tag(kind="tag", name=MARK)
            for n in numbers:
                s = _series(db, lib_id, f"Cycle {n}")
                g = DuplicateGroup(reason="book_title", signature=f"{MARK}:book:{n}", status="resolved")
                copies = [_item(db, s, i, format="book", file_ext=".epub", number=None, title=f"Copy {i}") for i in range(4)]
                _item(db, s, 9, format="book", file_ext=".pdf", book_id=copies[1].id, file_role="format")
                copies[2].tags.append(tag)
                g.members = [DuplicateMember(comic_id=c.id) for c in copies]
                db.add(g)
                db.flush()
                titles[n] = g.id

    def ask(db):
        found = {g["id"]: g for g in manage.list_duplicates(status="resolved", db=db, user=_admin(db))}
        return [found[i] for i in titles.values()]

    try:
        group((1,))
        with session_scope() as db:
            (row,) = ask(db)
            # the one with another file, then the one with a tag, then the larger one
            assert [m["title"] for m in row["members"]] == ["Copy 1", "Copy 2", "Copy 3", "Copy 0"]
            assert row["members"][0]["best"] and row["members"][0]["quality_reason"] == [book_duplicates.MORE_FILES]
            db.get(DuplicateGroup, titles[1]).reason = "identical"  # not ranked by what else a book has: its files say so
            (row,) = ask(db)
            assert [m["title"] for m in row["members"]][0] == "Copy 3"
            assert {m["title"]: m["protected"] for m in row["members"]} == {
                "Copy 0": None, "Copy 1": book_duplicates.HAS_FILES, "Copy 2": None, "Copy 3": None}
            db.rollback()
        few, many = _grows(ask, lambda: group(range(2, 8)))
        assert few == many
    finally:
        with session_scope() as db:
            for i in titles.values():
                db.delete(db.get(DuplicateGroup, i))
            for c in db.scalars(select(Comic).where(Comic.library_id == lib_id)):
                c.tags = []
            db.flush()
            db.execute(delete(Tag).where(Tag.name == MARK))
