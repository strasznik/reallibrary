"""0.79: books may have universes (a shared world of several cycles and authors): universes of books
(services/book_universes.py). The Dump card's universe is stored as the owner's edit, shared across the frame, written
to the book series on accept (the owner's value wins over another universe, a followed one only fills an empty one);
the Books filter lists a universe's books across cycles and authors; the bulk call is the admin's; the book AI only
proposes (``Series.universe_ai``) and never over a universe. Made-up titles and names."""

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import ai, book_types, book_universes, organizer
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H, _admin, _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_55_dump_book_type import _epub
from tests.test_trash_and_dump import import_file


def _dump_book(db, libs, file: str, *, title: str, cycle: str | None = None, author: str | None = None):  # noqa: F811
    books = _books_lib(db, libs)
    comic = import_file(db, _epub(libs / "Dump" / f"{file}.epub", title))
    item = organizer.propose(db, comic)
    changes = {"format": "book", "library_id": books.id, "title": title, "series": cycle or title}
    if cycle:
        changes["number"] = file[-1]
    if author:
        changes["author"] = author
    organizer.update_item(db, item, changes, propagate=False)
    db.flush()
    return books, comic, item


def _series_of(db, comic: Comic) -> Series:
    book = book_types.target(db, comic)
    return db.get(Series, book.series_id)


def test_dump_field_is_stored_and_carried_to_the_series_on_accept(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _b, _c, item = _dump_book(db, libs, "Zz079 Store", title="Zz079 Store Tunnels")
        db.commit()
        item_id = item.id
    r = client.patch(f"/api/dump/items/{item_id}", json={"universe": "  Uniwersum   Zz079 Tunnels "}, headers=H)
    assert r.status_code in (200, 202), r.text
    assert r.json()["universe"] == "Uniwersum Zz079 Tunnels" and "universe" in r.json()["edited"]
    # the spelling the library already uses (here: the one typed on the card)
    r = client.patch(f"/api/dump/items/{item_id}", json={"universe": "uniwersum zz079 TUNNELS"}, headers=H)
    assert r.json()["universe"] == "Uniwersum Zz079 Tunnels"
    # suggestions of a Books library hold the universes typed on Dump cards
    books_id = r.json()["library_id"]
    assert "Uniwersum Zz079 Tunnels" in client.get(f"/api/suggest/universe?library_id={books_id}").json()
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        organizer.propose(db, item.comic)  # a proposal pass keeps the owner's value
        assert item.universe == "Uniwersum Zz079 Tunnels" and "universe" in organizer.edited_now(item)
        comic = item.comic
        organizer.apply_item(db, item)
        db.commit()
        assert _series_of(db, comic).universe == "Uniwersum Zz079 Tunnels"
    r = client.get(f"/api/comics/{comic.id}")
    assert r.json()["front_line"]["universe"] == "Uniwersum Zz079 Tunnels"
    assert r.json()["front_line"]["universe_books"] is True  # a link to the universe's books


def test_emptied_field_is_no_owner_value(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _b, _c, item = _dump_book(db, libs, "Zz079 Empty", title="Zz079 Empty Book")
        db.commit()
        item_id = item.id
    client.patch(f"/api/dump/items/{item_id}", json={"universe": "Zz079 Somewhere"}, headers=H)
    r = client.patch(f"/api/dump/items/{item_id}", json={"universe": ""}, headers=H)
    assert r.json()["universe"] is None and "universe" not in r.json()["edited"]


def test_universe_is_shared_across_the_frame(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _b, _c, one = _dump_book(db, libs, "Zz079 Frame 1", title="Zz079 Frame First", cycle="Zz079 Frame Cycle")
        _b, _c, two = _dump_book(db, libs, "Zz079 Frame 2", title="Zz079 Frame Second", cycle="Zz079 Frame Cycle")
        db.commit()
        ids = [one.id, two.id]
    # a card's edit follows to the other volumes of its frame (like the series)
    r = client.patch(f"/api/dump/items/{ids[0]}", json={"universe": "Zz079 Frame World"}, headers=H)
    assert r.status_code in (200, 202), r.text
    with session_scope() as db:
        assert [db.get(OrganizeItem, i).universe for i in ids] == ["Zz079 Frame World"] * 2
        assert "universe" not in organizer.edited_now(db.get(OrganizeItem, ids[1]))  # followed, not his own
    # a frame edit gives it to every file as his own
    r = client.patch("/api/dump/frame", json={"item_ids": ids, "changes": {"universe": "Zz079 Frame Other"}}, headers=H)
    assert r.status_code == 200 and r.json()["edited"] == 2, r.text
    with session_scope() as db:
        rows = [db.get(OrganizeItem, i) for i in ids]
        assert [r.universe for r in rows] == ["Zz079 Frame Other"] * 2
        assert all("universe" in organizer.edited_now(r) for r in rows)


def test_owner_value_wins_a_followed_one_fills_only_an_empty_universe(libs):  # noqa: F811
    with session_scope() as db:
        _b, first, item = _dump_book(db, libs, "Zz079 Keep 1", title="Zz079 Keep One", cycle="Zz079 Keep Cycle")
        organizer.apply_item(db, item)
        db.commit()
        series = _series_of(db, first)
        book_universes.set_for_series(db, series, "Zz079 Keep Old")  # e.g. the series editor
        db.commit()
        # a value only followed from the frame (not the owner's edit of this card): the series keeps its own
        _b, second, item = _dump_book(db, libs, "Zz079 Keep 2", title="Zz079 Keep Two", cycle="Zz079 Keep Cycle")
        item.universe = "Zz079 Keep Followed"
        organizer.apply_item(db, item)
        db.commit()
        assert _series_of(db, second).id == series.id and series.universe == "Zz079 Keep Old"
        # the owner's own value on the card wins
        _b, third, item = _dump_book(db, libs, "Zz079 Keep 3", title="Zz079 Keep Three", cycle="Zz079 Keep Cycle")
        organizer.update_item(db, item, {"universe": "Zz079 Keep New"}, propagate=False)
        organizer.apply_item(db, item)
        db.commit()
        assert _series_of(db, third).id == series.id and series.universe == "Zz079 Keep New"
        # a followed value fills a series without a universe
        _b, fourth, item = _dump_book(db, libs, "Zz079 Fill", title="Zz079 Fill Alone")
        item.universe = "Zz079 Keep New"
        organizer.apply_item(db, item)
        db.commit()
        assert _series_of(db, fourth).universe == "Zz079 Keep New"


def test_filter_lists_books_of_a_universe_across_cycles_and_authors(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        made = {}
        for file, title, cycle, author in (
                ("Zz079 Depot 1", "Zz079 Depot First", "Zz079 Depot", "Darek Zz079a"),
                ("Zz079 Depot 2", "Zz079 Depot Second", "Zz079 Depot", "Darek Zz079a"),
                ("Zz079 Harbour", "Zz079 Harbour", None, "Simon Zz079b"),
                ("Zz079 Outside", "Zz079 Outside", None, "Other Zz079c")):
            books, comic, item = _dump_book(db, libs, file, title=title, cycle=cycle, author=author)
            organizer.apply_item(db, item)
            db.commit()
            made[file] = comic.id
        books_id = books.id
        depot = db.get(Comic, made["Zz079 Depot 1"]).series_id
        harbour = db.get(Comic, made["Zz079 Harbour"]).series_id
        assert depot == db.get(Comic, made["Zz079 Depot 2"]).series_id and depot != harbour
    r = client.post("/api/books/universes/set", json={"universe": "Uniwersum Zz079 Depot",
                                                      "series_ids": [depot, harbour]}, headers=H)
    assert r.status_code == 200 and r.json()["series"] == 2, r.text
    names = [s["name"] for s in client.get(f"/api/series?library_id={books_id}&universe=Uniwersum Zz079 Depot").json()]
    assert sorted(names) == ["Zz079 Depot", "Zz079 Harbour"]
    got = client.get("/api/comics?universe=Uniwersum Zz079 Depot&limit=100").json()
    assert got["total"] == 3
    assert {c["id"] for c in got["items"]} == {made["Zz079 Depot 1"], made["Zz079 Depot 2"], made["Zz079 Harbour"]}
    row = next(u for u in client.get("/api/books/universes").json() if u["name"] == "Uniwersum Zz079 Depot")
    assert row == {"name": "Uniwersum Zz079 Depot", "series": 2, "books": 3}
    r = client.get(f"/api/series/{depot}")
    assert r.json()["front_line"]["universe"] == "Uniwersum Zz079 Depot" and r.json()["front_line"]["universe_books"]


def test_bulk_set_is_admin_only_and_takes_dump_cards(libs):  # noqa: F811
    from app.main import app

    reader = _client(app, "zz079-reader", admin=False)
    r = reader.post("/api/books/universes/set", json={"universe": "Zz079 Nope", "series_ids": [1]}, headers=H)
    assert r.status_code == 403
    assert reader.get("/api/books/universes/proposals").status_code == 403
    assert reader.post("/api/books/universes/proposals/dismiss", json={"series_ids": [1]}, headers=H).status_code == 403
    client = _admin()
    with session_scope() as db:
        _b, _c, item = _dump_book(db, libs, "Zz079 Bulk", title="Zz079 Bulk Card")
        comic_lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        other = Series(name="Zz079 Comic Series", key="zz079comicseries", library_id=comic_lib.id)
        db.add(other)
        db.commit()
        item_id, other_id = item.id, other.id
    r = client.post("/api/books/universes/set", json={"universe": "Zz079 Bulk World", "item_ids": [item_id],
                                                      "series_ids": [other_id]}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["items"] == 1 and r.json()["series_skipped"] == 1  # comic series are not touched
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert item.universe == "Zz079 Bulk World" and "universe" in organizer.edited_now(item)
        assert db.get(Series, other_id).universe is None
    assert client.post("/api/books/universes/set", json={"universe": "x"}, headers=H).status_code == 400


def test_ai_only_proposes_and_never_overwrites(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _b, owned, item = _dump_book(db, libs, "Zz079 Ai Owned", title="Zz079 Ai Owned")
        organizer.apply_item(db, item)
        _b, free, item = _dump_book(db, libs, "Zz079 Ai Free", title="Zz079 Ai Free")
        organizer.apply_item(db, item)
        db.commit()
        owned_series, free_series = _series_of(db, owned), _series_of(db, free)
        book_universes.set_for_series(db, owned_series, "Zz079 Ai Known")
        db.commit()
        # a series with a universe (the owner's, the Dump's): no proposal at all
        assert book_universes.apply_ai(db, owned, {"universe": "Zz079 Ai Else", "confidence": 1}) is None
        assert owned_series.universe == "Zz079 Ai Known" and owned_series.universe_ai is None
        # a new name needs high confidence; a known one is written in the library's spelling
        assert book_universes.apply_ai(db, free, {"universe": "Zz079 Ai Brand New", "confidence": 0.8}) is None
        assert book_universes.apply_ai(db, free, {"universe": "zz079 ai KNOWN", "confidence": 0.7}) == "Zz079 Ai Known"
        assert free_series.universe is None and free_series.universe_ai == "Zz079 Ai Known"  # a proposal only
        assert book_universes.apply_ai(db, free, {"universe": "Zz079 Ai Brand New", "confidence": 0.95}) \
            == "Zz079 Ai Brand New"
        assert free_series.universe is None
        db.commit()
        free_id, free_series_id = free.id, free_series.id
    # the admin sees the proposal on the series page and in the list; accepting is the bulk call
    assert client.get(f"/api/series/{free_series_id}").json()["universe_ai"] == "Zz079 Ai Brand New"
    assert any(p["series_id"] == free_series_id for p in client.get("/api/books/universes/proposals").json())
    r = client.post("/api/books/universes/proposals/dismiss", json={"series_ids": [free_series_id]}, headers=H)
    assert r.json()["dismissed"] == 1
    with session_scope() as db:
        assert db.get(Series, free_series_id).universe_ai is None
        assert db.get(Comic, free_id).series_id == free_series_id


def test_ai_answer_and_prompt_carry_the_universe(libs):  # noqa: F811
    assert ai._clean({"universe": "  Uniwersum   Zz079 ", "confidence": 0.9})["universe"] == "Uniwersum Zz079"
    assert "universe" not in ai._clean({"confidence": 0.9})  # comics: no key
    schema = ai.book_schema(["IT"])
    assert "universe" in schema["required"] and "universe" in schema["properties"]
    assert "known_universes" in ai.book_prompt()


def test_ai_fill_job_writes_a_proposal_only(libs, monkeypatch):  # noqa: F811
    """The ai_fill job's book write: the AI's universe becomes the series' proposal, never its universe, and a
    series with a universe gets nothing."""
    from app import jobs
    from tests.test_v0_29 import Ctx, _ai, _plain_epub

    folder = libs / "Books" / "Zz079 Job"
    with session_scope() as db:
        _books_lib(db, libs)
        book = import_file(db, _plain_epub(folder / "Zz079 Job Novel - Anna Zz079job.epub"))
        kept = import_file(db, _plain_epub(folder / "Zz079 Job Kept - Anna Zz079job.epub"))
        db.commit()
        assert book.meta_status == "ai_wait" and kept.meta_status == "ai_wait"
        book_universes.set_for_series(db, db.get(Series, kept.series_id), "Zz079 Job Owner")
        db.commit()
        ids = (book.id, kept.id)
    _ai(monkeypatch, {"title": None, "writer": ["Anna Zz079job"], "series": None, "number": None,
                      "universe": "Zz079 Job World", "confidence": 0.95})
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    with session_scope() as db:
        series = db.get(Series, db.get(Comic, ids[0]).series_id)
        assert series.universe is None and series.universe_ai == "Zz079 Job World"
        owned = db.get(Series, db.get(Comic, ids[1]).series_id)
        assert owned.universe == "Zz079 Job Owner" and owned.universe_ai is None
