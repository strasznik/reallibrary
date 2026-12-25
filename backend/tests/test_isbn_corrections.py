"""The corrections of stored ISBNs that are another book's, of what their records filled in, and of publishers' lines taken for
a series (``services/isbn_corrections.py``). Every title, name and number is made up."""

import json
from datetime import timedelta

from sqlalchemy import delete, select

from app.db import session_scope
from app.models import Comic, IsbnCache, Proposal, Tag, utcnow
from app.services import contents_text, corrections, isbn_corrections, isbn_lookup, proposals
from app.services.library import locked_fields
from tests.test_isbn_pages import make
from tests.test_isbn_records import (ADVERT, EBOOK, MAIN, PRINT, THIRD, catalogue, item, look_up,  # noqa: F401
                                     record)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _fixes(ids, key="isbn") -> dict[int, corrections.Fix]:
    with session_scope() as db:
        found = [f for f in corrections.KINDS[key].propose(db) if f.entity_id in ids]
        db.rollback()
    assert len({f.entity_id for f in found}) == len(found)
    return {f.entity_id: f for f in found}


def _apply_and_undo(fix: corrections.Fix, **left) -> dict:
    """Applies the correction, checks what the review checks, returns the item's values then, and undoes it (``left``: what
    is another value after that)."""
    kind = corrections.KINDS["isbn"]
    names = [c.key for c in Comic.__mapper__.column_attrs if c.key != "updated_at"]

    def row(db):
        comic = db.get(Comic, fix.entity_id)
        return {n: getattr(comic, n) for n in names} | {"tags": sorted(t.name for t in comic.tags)}

    with session_scope() as db:
        before = row(db)
        assert kind.current(db, fix) == fix.old
        kept = json.loads(json.dumps(kind.apply(db, fix)))
        db.flush()
        assert kind.current(db, fix) == fix.new
        after = row(db)
    with session_scope() as db:
        kind.undo(db, corrections.Fix(**{**fix.__dict__, "kept": kept}))
        db.flush()
        assert kind.current(db, fix) == fix.old
        assert row(db) == before | left
    return after | {"kept": kept}


def test_an_adverts_isbn_and_its_values(catalogue, item):  # noqa: F811
    catalogue.known[ADVERT] = record("Night Harbor Stories", pages=130, year=2009)
    cid = item("comic", "Night Harbor", isbn=ADVERT, isbn_alternates=json.dumps([THIRD]), year=2020, language="en")
    look_up(cid)
    with session_scope() as db:
        contents_text.keep(db, db.get(Comic, cid), [
            f"Also available: Night Harbor Stories, ISBN {ADVERT}. Tide, ISBN {THIRD}.",
            f"© 2021 Moonlit Press. All rights reserved. First printing. ISBN {EBOOK} (ebook) ISBN {PRINT}"])
    fix = _fixes([cid])[cid]
    assert fix.old == {"isbn": ADVERT, "isbn_alternates": [THIRD], "print_pages": 130}
    assert fix.new == {"isbn": EBOOK, "isbn_alternates": [PRINT], "print_pages": None}
    assert (fix.reason, fix.sure, fix.label) == (isbn_corrections.BY_ADVERT, True, "Night Harbor")
    after = _apply_and_undo(fix)
    assert (after["isbn"], after["isbn_source"], after["isbn_lookup"], after["locked_fields_json"]) == (
        EBOOK, "indicia", None, "[]")


def test_an_undo_takes_back_what_a_lookup_has_filled_in_since(catalogue, item):  # noqa: F811
    catalogue.known[EBOOK] = record("Night Harbor", year=2021, publisher="Moonlit Press", language="en",
                                    description="The tide took the pier.")
    comic, edited, book = (item(kind, "Night Harbor", isbn=ADVERT, isbn_source="indicia", language="pl",
                                language_source="default") for kind in ("comic", "comic", "book"))
    with session_scope() as db:
        db.add(IsbnCache(key=f"openlibrary:{ADVERT}", fetched_at=utcnow(), payload='{"none": true}'))
        for cid in (comic, edited, book):
            contents_text.keep(db, db.get(Comic, cid), [
                f"Also available: Night Harbor Stories, ISBN {ADVERT}.",
                f"© 2021 Moonlit Press. All rights reserved. First printing. ISBN {EBOOK} (ebook)"])
    kind, fixes = corrections.KINDS["isbn"], _fixes([comic, edited, book])

    def offered(db, cid) -> int:
        return len(db.scalars(select(Proposal).where(Proposal.comic_id == cid)).all())

    for cid, filled in ((comic, {"year", "publisher_name"}), (edited, {"year", "publisher_name"}),
                        (book, {"year", "publisher_name", "summary", "language"})):
        with session_scope() as db:
            kept = json.loads(json.dumps(kind.apply(db, fixes[cid])))
        assert set(look_up(cid)) == filled
        with session_scope() as db:
            row = db.get(Comic, cid)
            assert offered(db, cid) == (0 if cid == book else 1)  # a comic's description
            if cid == edited:
                row.year, row.language, row.language_source = 2022, "de", "manual"
            db.flush()
            kind.undo(db, corrections.Fix(**{**fixes[cid].__dict__, "kept": kept}))
            assert (row.isbn, row.publisher_name, row.summary, row.isbn_meta_json) == (ADVERT, None, None, None)
            assert (row.year, row.language, row.language_source) == (
                (2022, "de", "manual") if cid == edited else (None, "pl", "default"))
            assert offered(db, cid) == 0


def test_an_undo_keeps_what_was_filled_in_before(catalogue, item):  # noqa: F811
    catalogue.known[MAIN] = record("Night Harbor", year=2009, publisher="Moonlit Press")
    cid = item("comic", "Night Harbor", isbn=MAIN, publisher_name="Harbor House")
    assert look_up(cid) == ["year"]
    with session_scope() as db:
        db.get(Comic, cid).print_pages = 1
    fix, kind = _fixes([cid])[cid], corrections.KINDS["isbn"]
    assert fix.new == {"print_pages": None}
    with session_scope() as db:
        kept = json.loads(json.dumps(kind.apply(db, fix)))
        db.get(Comic, cid).publisher_name = None  # emptied by the user, so the next lookup fills it
    assert look_up(cid) == ["publisher_name"]
    with session_scope() as db:
        kind.undo(db, corrections.Fix(**{**fix.__dict__, "kept": kept}))
        comic = db.get(Comic, cid)
        assert (comic.print_pages, comic.year, comic.publisher_name) == (1, 2009, None)
        assert isbn_lookup.meta_of(comic)["fields"] == {"year": "openlibrary"}


def test_a_damaged_number(item):  # noqa: F811
    damaged = make("978978123400")  # "978-1-2340-0..." read as an ISBN-10
    texts = ["Night Harbor. ISBN 978-1-2340-0 and more"]
    first = item("comic", "Night Harbor", isbn=damaged)
    second = item("comic", "Night Harbor", isbn=PRINT, isbn_alternates=json.dumps([damaged]))
    elsewhere = item("comic", "Night Harbor", isbn=PRINT)  # not on the kept pages, but nothing says that it is wrong
    with session_scope() as db:
        for cid in (first, second, elsewhere):
            contents_text.keep(db, db.get(Comic, cid), texts)
    got = _fixes([first, second, elsewhere])
    assert got.keys() == {first, second}
    assert (got[first].new, got[first].reason) == ({"isbn": None}, isbn_corrections.BY_DAMAGED)
    assert (got[second].new, got[second].reason) == ({"isbn_alternates": []}, isbn_corrections.BY_ALTERNATE)
    _apply_and_undo(got[first])


def test_a_catalogues_other_book(catalogue, item):  # noqa: F811
    """The number stands in the file's own data: maybe the catalogue is wrong. Not ticked; applied, the field is locked,
    or the next reading of the file would bring it back."""
    with session_scope() as db:
        db.add(IsbnCache(key=f"openlibrary:{MAIN}", fetched_at=utcnow() - timedelta(days=99), payload=json.dumps(
            record("The Glass Garden", authors=["Luc Morel"], year=2009, pages=200, description="Roses.", language="en",
                   publisher="Moonlit Press, Inc.", subjects=["Fantasy"]))))
        db.add(Tag(kind="genre", name="Zq Fantasy"))
    meta = {"isbn": MAIN, "fields": {f: "openlibrary" for f in ("summary", "year", "publisher_name", "language",
                                                                "print_pages", "tags")}}
    values = dict(isbn=MAIN, isbn_lookup="found", isbn_meta_json=json.dumps(meta), year=2009, print_pages=200,
                  summary="Roses.", publisher_name="Moonlit Press", language="en", language_source="isbn",
                  creators_json='{"author": ["Dana Quill"]}')
    cid, typed, locked, own = (item("book", title, **values | more) for title, more in (
        ("Night Harbor", {}), ("Night Harbor", {"isbn_source": "manual"}),
        ("Night Harbor", {"locked_fields_json": '["isbn", "summary"]'}), ("The Glass Garden", {})))
    with session_scope() as db:
        comic = db.get(Comic, cid)
        comic.tags = [db.scalar(select(Tag).where(Tag.kind == "genre", Tag.name == "Fantasy"))
                      or Tag(kind="genre", name="Fantasy")]
        proposals.add(db, "description", cid, {"text": "Roses."}, "isbn:openlibrary")
    got = _fixes([cid, typed, locked, own])
    assert got.keys() == {cid, locked}
    fix = got[cid]
    assert (fix.reason, fix.sure) == (isbn_corrections.BY_RECORD, False)
    assert fix.new == {"isbn": None, "summary": None, "year": None, "publisher_name": None, "language": None,
                       "print_pages": None, "genres": []}
    after = _apply_and_undo(fix, isbn_lookup=None)  # the next lookup proposes the description again
    assert after["locked_fields_json"] == '["isbn"]' and after["kept"]["withdrawn"] == 1
    # the user's own ISBN and text stay, the record's other values are proposed
    assert set(got[locked].new) == {"year", "publisher_name", "language", "print_pages"}
    assert got[locked].reason == isbn_corrections.BY_VALUES
    with session_scope() as db:
        db.execute(delete(Tag).where(Tag.name == "Zq Fantasy"))


def test_a_wrong_record_beside_a_sure_isbn(catalogue, item):  # noqa: F811
    with session_scope() as db:
        db.add(IsbnCache(key=f"openlibrary:{MAIN}", fetched_at=utcnow(), payload=json.dumps(record("The Glass Garden", pages=99))))
    cid = item("comic", "Night Harbor", isbn=MAIN, print_pages=99, isbn_lookup="found",
               isbn_meta_json=json.dumps({"isbn": MAIN, "fields": {"print_pages": "openlibrary"}}))
    with session_scope() as db:
        contents_text.keep(db, db.get(Comic, cid), [f"© 2021 Moonlit. All rights reserved. First printing. ISBN {MAIN}"])
    fix = _fixes([cid])[cid]
    assert (fix.old, fix.new, fix.reason) == ({"print_pages": 99}, {"print_pages": None}, isbn_corrections.BY_VALUES)
    after = _apply_and_undo(fix)
    assert json.loads(after["isbn_meta_json"]) == {"isbn": MAIN, "fields": {}} and after["isbn_lookup"] is None


def test_values_of_an_isbn_the_item_has_no_more(catalogue, item):  # noqa: F811
    with session_scope() as db:
        for number, title in ((MAIN, "The Glass Garden"), (PRINT, "Night Harbor")):
            db.add(IsbnCache(key=f"openlibrary:{number}", fetched_at=utcnow(), payload=json.dumps(record(title, year=2009))))
    wrong, right = (item("book", "Night Harbor", isbn=EBOOK, year=2009, isbn_lookup="found", isbn_meta_json=json.dumps(
        {"isbn": n, "fields": {"year": "openlibrary"}})) for n in (MAIN, PRINT))
    got = _fixes([wrong, right])
    assert got.keys() == {wrong} and got[wrong].new == {"year": None}


def test_impossible_pages_and_other_formats(item):  # noqa: F811
    cid = item("comic", "Night Harbor", isbn=MAIN, isbn_source="manual", print_pages=1)
    fix = _fixes([cid])[cid]
    assert (fix.new, fix.reason) == ({"print_pages": None}, isbn_corrections.BY_PAGES)
    book = item("book", "Night Harbor", isbn=MAIN, year=2009, isbn_lookup="found", isbn_meta_json=json.dumps(
        {"isbn": MAIN, "fields": {"year": "openlibrary"}}))
    other = item("book", "Night Harbor", book_id=book, file_role="format", year=2009)
    with session_scope() as db:
        db.merge(IsbnCache(key=f"openlibrary:{MAIN}", fetched_at=utcnow(), payload=json.dumps(record("Glass", year=2009))))
    fix = _fixes([book])[book]
    kind = corrections.KINDS["isbn"]
    with session_scope() as db:
        kept = kind.apply(db, fix)
        assert db.get(Comic, other).year is None and kept["comic_ids"] == [other]
        kind.undo(db, corrections.Fix(**{**fix.__dict__, "kept": kept}))
        assert db.get(Comic, other).year == 2009 and "isbn" not in locked_fields(db.get(Comic, book))
        db.execute(delete(IsbnCache))


def test_books_filed_under_a_publishers_line(item):  # noqa: F811
    with session_scope() as db:
        for n, name, volume in ((MAIN, "Zq Modern Classics", None), (PRINT, "Zq Harbor Tales", None),
                                (THIRD, "Zq Modern Classics", "4")):
            db.merge(IsbnCache(key=f"openlibrary:{n}", fetched_at=utcnow(),
                               payload=json.dumps(record("Zq Tide", series=name, volume=volume))))

    def book(number, series, **more):
        return item("book", "Zq Tide", series_name=series, isbn=number, isbn_meta_json=json.dumps(
            {"isbn": number, "fields": {"series": "openlibrary"}}), **more)

    line = book(MAIN, "Zq Modern Classics")
    kept = [book(MAIN, "Zq Modern Classics", locked_fields_json='["series_name"]'), book(MAIN, "Zq Tide"),
            book(MAIN, "Zq Own Name"), book(THIRD, "Zq Modern Classics"), book(PRINT, "Zq Harbor Tales"),
            item("book", "Zq Tide", series_name="Zq Modern Classics", isbn=MAIN)]  # the series from elsewhere
    with session_scope() as db:
        numbered = db.get(Comic, item("book", "Zq Lamp", series_name="Zq Harbor Tales", number="2"))
        from app.services.library import assign_series

        assign_series(db, numbered, numbered.library)
    got = _fixes([line, *kept], "isbn_series")
    assert {cid: f.new for cid, f in got.items()} == {line: {"series_name": "Zq Tide"}}
    with session_scope() as db:
        db.execute(delete(IsbnCache))
