"""The review list of what the user corrected on another file of a book than its main one
(services/book_side_corrections.py). A library in memory, made-up names, no file."""

import json

import pytest
from sqlalchemy import select

from app.models import Tag, comic_tags
from app.services import book_side_corrections as sides
from app.services import corrections
from app.services.library import locked_fields
from tests.test_book_link_corrections import Shelf, shelf  # noqa: F401 (fixture)

EWA_JSON = json.dumps({"author": ["Ewa Lind"]})


def _locks(*names) -> str:
    return json.dumps(sorted(("book", *names)))


def _found(shelf: Shelf) -> dict[tuple, bool]:  # noqa: F811
    """(field, before, after) -> ticked."""
    out = {}
    for fix in corrections.KINDS["book_side"].propose(shelf.db):
        assert fix.reason == sides.TYPED and json.loads(json.dumps(fix.new)) == fix.new
        assert corrections._problem(corrections.KINDS["book_side"], fix) is None
        assert corrections.KINDS["book_side"].current(shelf.db, fix) == fix.old
        ((field, old),) = fix.old.items()
        out[field, *(json.dumps(v) if isinstance(v, list) else v for v in (old, fix.new[field]))] = fix.sure
    return out


def test_what_the_book_does_not_say(shelf):  # noqa: F811
    main = shelf.put("Night Lamp.epub", "Night Lamp", summary=None, publisher_name="Shop", year=2004)
    shelf.put("Night Lamp.pdf", "The Night Lamp", of=main, summary="Typed", publisher_name="Lind & Sons", year=2004,
              number="2", locked_fields_json=_locks("title", "summary", "publisher_name", "year", "number"))
    assert _found(shelf) == {
        ("title", "Night Lamp", "The Night Lamp"): False,  # the book has its own: the user decides
        ("summary", None, "Typed"): True, ("number", None, "2"): True,
        ("publisher_name", "Shop", "Lind & Sons"): False}


@pytest.mark.parametrize("main, side", [
    ({"locked_fields_json": _locks("title")}, {"locked_fields_json": _locks("title")}),  # typed on the book too
    ({}, {"locked_fields_json": _locks()}),  # another file, nothing typed
    ({}, {"locked_fields_json": _locks("title"), "trashed": True}),
    ({}, {"locked_fields_json": _locks("title"), "file_role": "attachment"}),
])
def test_nothing_to_say(shelf, main, side):  # noqa: F811
    book = shelf.put("Night Lamp.epub", "Night Lamp", **main)
    file = shelf.put("Night Lamp.pdf", "Lamp of a Night", of=book, **{k: v for k, v in side.items() if k != "file_role"})
    file.file_role = side.get("file_role", "format")
    shelf.db.flush()
    assert _found(shelf) == {}


def test_a_book_without_a_cycle_has_no_series_of_its_own(shelf):  # noqa: F811
    main = shelf.put("Night Lamp.epub", "Night Lamp")
    shelf.put("Night Lamp.pdf", "Night Lamp", cycle="Zorvo Saga", of=main, locked_fields_json=_locks("series_name"))
    assert _found(shelf) == {("series_name", "Night Lamp", "Zorvo Saga"): True}


def _apply(shelf, field: str):  # noqa: F811
    (fix,) = [f for f in corrections.KINDS["book_side"].propose(shelf.db) if field in f.new]
    kept = json.loads(json.dumps(sides._apply(shelf.db, fix)))
    shelf.db.flush()
    shelf.db.expire_all()
    assert sides._current(shelf.db, fix) == fix.new
    return corrections.Fix(fix.entity, fix.entity_id, fix.label, fix.old, fix.new, fix.reason, fix.sure, kept)


@pytest.mark.parametrize("field, lock, old, new", [
    ("title", "title", "Night Lamp", "The Night Lamp"),
    ("title", "title", "Night Lamp", "The  Night Lamp"),  # two spaces: its series has the name with one
    ("series_name", "series_name", "Night Lamp", "Zorvo Saga"),
    ("creators_json", "creators", json.dumps({"author": ["A. Zorvo"]}), EWA_JSON),
    ("summary", "summary", None, "Typed"),
])
def test_given_to_the_book_and_taken_back(shelf, field, lock, old, new):  # noqa: F811
    main = shelf.put("Night Lamp.epub", "Night Lamp")
    side = shelf.put("Night Lamp.pdf", "Night Lamp", of=main, locked_fields_json=_locks(lock))
    setattr(main, field, old)
    setattr(side, field, new)
    shelf.db.flush()
    done = _apply(shelf, field)
    assert lock in locked_fields(main) and _found(shelf) == {}
    if field == "series_name":
        assert main.series.name == "Zorvo Saga"
    sides._undo(shelf.db, done)
    shelf.db.flush()
    shelf.db.expire_all()
    assert getattr(main, field) == old and lock not in locked_fields(main)
    assert main.series.name == "Night Lamp"


def test_genres_and_tags(shelf):  # noqa: F811
    main = shelf.put("Night Lamp.epub", "Night Lamp")
    side = shelf.put("Night Lamp.pdf", "Night Lamp", of=main, locked_fields_json=_locks("genres"))
    shop, essay, plain = Tag(kind="genre", name="Shop"), Tag(kind="genre", name="Essay"), Tag(kind="tag", name="Plain")
    main.tags, side.tags = [shop, plain], [essay]
    shelf.db.flush()
    shelf.db.execute(comic_tags.update().values(source="auto"))
    assert _found(shelf) == {("genres", '["Shop"]', '["Essay"]'): False}
    done = _apply(shelf, "genres")
    assert {t.name for t in main.tags} == {"Essay", "Plain"}
    sides._undo(shelf.db, done)
    shelf.db.flush()
    shelf.db.expire_all()
    assert {t.name for t in main.tags} == {"Shop", "Plain"}
    assert dict(shelf.db.execute(select(comic_tags.c.tag_id, comic_tags.c.source).where(
        comic_tags.c.comic_id == main.id)).all()) == {shop.id: "auto", plain.id: "auto"}
