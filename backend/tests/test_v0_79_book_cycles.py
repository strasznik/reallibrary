"""0.79 (a cycle with different titles): "<Cycle> <Title>" joins a cycle the SAME author already has (numbered
books in the library or the Dump), its title is the rest, its number comes from the AI (job ``book_titles_ai``)."""

import json

from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, OrganizeItem
from app.services import ai_fill, book_titles, coverage_recalc
from app.services.library import locked_fields
from tests.test_book_titles import Ctx, _add, _dump, rows  # noqa: F401 (fixture)
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

AUTHOR = ["Pierce Zorn"]


def _numbered(db, rows, libs, lib=None):  # noqa: F811
    """Three numbered "Zqanth" books of AUTHOR already in the Dump, (1, 2, 5)."""
    lib = lib or _dump(db)
    return [_add(db, rows, libs, lib, f"Zq{title}.epub", title, series="Zqanth", number=n, authors=AUTHOR)
            for n, title in (("1", "Zaklęcie dla zqkotki"), ("2", "Źródło zqmagii"), ("5", "Smok na zqwieży"))]


def test_distinctive_cycle_and_prefix():
    assert book_titles.distinctive_cycle("Zqanth") and book_titles.distinctive_cycle("Wiedźmin")
    assert not book_titles.distinctive_cycle("The Book") and not book_titles.distinctive_cycle("Księga")
    assert not book_titles.distinctive_cycle("Tom 2") and not book_titles.distinctive_cycle("")
    assert book_titles.cycle_prefix("Zqanth Przesmyk centaura", ["Zqanth"]) == ("Zqanth", "Przesmyk centaura")
    assert book_titles.cycle_prefix("Zqanth: Nocna mara", ["Zqanth"]) == ("Zqanth", "Nocna mara")
    assert book_titles.cycle_prefix("Zqanthology of verse", ["Zqanth"]) is None  # a longer word, not the cycle
    assert book_titles.cycle_prefix("Zqanth 4 Przesmyk", ["Zqanth"]) is None  # a number: the patterns read that
    assert book_titles.cycle_prefix("Zqanth Tom 2", ["Zqanth"]) is None
    assert book_titles.cycle_prefix("Zqanth", ["Zqanth"]) is None  # no title of its own
    assert book_titles.cycle_prefix("The Book of Sand", ["The Book"]) is None  # stop words only


def test_a_dump_book_named_cycle_title_joins_and_gets_its_number_from_the_ai(rows, libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    monkeypatch.setattr(coverage_recalc, "owner_ai_waiting", lambda db: False)
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: None)
    monkeypatch.setattr(book_titles, "ask", lambda settings, comic, known=None, hints=None: {
        "title": "Przesmyk centaura", "series": "Zqanth", "number": "4", "authors": AUTHOR, "confidence": 0.8})
    with session_scope() as db:
        _numbered(db, rows, libs)
        dump = _dump(db)
        x = _add(db, rows, libs, dump, "Zqprzesmyk centaura.epub", "Zqanth Przesmyk centaura", authors=AUTHOR)
        out = book_titles.fix_all(db)
        c = db.get(Comic, x)
        assert (c.series_name, c.title, c.number) == ("Zqanth", "Przesmyk centaura", None)
        assert x in out["cycles"] and x in out["ai_wanted"]
        # the AI's answer gives the volume number
        assert "1 got a name" in book_titles.run(db, Ctx(), {"comic_ids": [x]})
        c = db.get(Comic, x)
        assert (c.series_name, c.title, c.number) == ("Zqanth", "Przesmyk centaura", "4")


def test_an_unsure_ai_leaves_the_number_empty(rows, libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    monkeypatch.setattr(coverage_recalc, "owner_ai_waiting", lambda db: False)
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: None)
    monkeypatch.setattr(book_titles, "ask", lambda settings, comic, known=None, hints=None: {
        "title": "Nocna mara", "series": "Zqanth", "number": "6", "authors": AUTHOR, "confidence": 0.2})
    with session_scope() as db:
        _numbered(db, rows, libs, _books_lib(db, libs))  # the cycle is in the Books library this time
        x = _add(db, rows, libs, _dump(db), "Zqnocna mara.epub", "Zqanth Nocna mara", authors=AUTHOR)
        book_titles.fix_all(db)
        book_titles.run(db, Ctx(), {"comic_ids": [x]})
        c = db.get(Comic, x)
        assert (c.series_name, c.title, c.number) == ("Zqanth", "Nocna mara", None)


def test_another_author_with_the_same_first_word_does_not_join(rows, libs):  # noqa: F811
    with session_scope() as db:
        _numbered(db, rows, libs)
        x = _add(db, rows, libs, _dump(db), "Zqobcy.epub", "Zqanth Obcy ląd", authors=["Xavier Brink"])
        out = book_titles.fix_all(db)
        c = db.get(Comic, x)
        assert (c.series_name, c.title) == ("Zqanth Obcy ląd",) * 2 and x not in out["cycles"]


def test_an_owner_edited_series_stays(rows, libs):  # noqa: F811
    with session_scope() as db:
        _numbered(db, rows, libs)
        dump = _dump(db)
        edited = _add(db, rows, libs, dump, "Zqwlasny.epub", "Zqanth Własny tytuł", authors=AUTHOR,
                      edited=["series"])
        locked = _add(db, rows, libs, dump, "Zqzamek.epub", "Zqanth Zamek", authors=AUTHOR,
                      locked=["series_name", "title"])
        book_titles.fix_all(db)
        assert (db.get(Comic, edited).series_name, db.get(Comic, edited).title) == ("Zqanth Własny tytuł",) * 2
        assert (db.get(Comic, locked).series_name, db.get(Comic, locked).title) == ("Zqanth Zamek",) * 2
        assert edited not in book_titles.cycle_numbers_wanted(db) and locked not in book_titles.cycle_numbers_wanted(db)


def test_the_scanner_joins_a_new_book_and_the_follow_up_asks_the_ai_once(rows, libs, monkeypatch):  # noqa: F811
    queued: list[list[int]] = []
    monkeypatch.setattr(ai_fill, "ai_available", lambda db: True)
    monkeypatch.setattr(book_titles, "queue_ai", lambda ids, by_owner=False: queued.append(sorted(ids)) or 1)
    with session_scope() as db:
        _numbered(db, rows, libs)
        values = {"title": "Zqanth Nocna mara", "series_name": "Zqanth Nocna mara", "number": None}
        probe = Comic(id=None, file_name="Zqnocna mara.epub")
        book_titles.scan_fix(db, probe, probe.file_name, values, AUTHOR, set())
        assert (values["series_name"], values["title"], values["number"]) == ("Zqanth", "Nocna mara", None)
        other = {"title": "Zqanth Nocna mara", "series_name": "Zqanth Nocna mara", "number": None}
        book_titles.scan_fix(db, probe, probe.file_name, other, ["Xavier Brink"], set())
        assert other["series_name"] == "Zqanth Nocna mara"  # another author: no cycle of his
        # the row as the scanner leaves it: the follow-up asks the AI for its number, once per file name
        x = _add(db, rows, libs, _dump(db), "Zqnocna mara.epub", "Nocna mara", series="Zqanth", authors=AUTHOR)
        db.commit()
        assert book_titles.cycle_numbers_wanted(db, [x]) == [x]
        book_titles.queue_cycle_numbers(db, [x])
        book_titles.queue_cycle_numbers(db, [x])
        assert queued == [[x]]
        assert settings_store.get_setting(db, book_titles.CYCLE_ASKED)[str(x)] == "Zqnocna mara"
        settings_store.set_setting(db, book_titles.CYCLE_ASKED, {})
        # a number the owner locked is never asked for
        c = db.get(Comic, x)
        c.locked_fields_json = json.dumps(["number"])
        assert "number" in locked_fields(c) and book_titles.cycle_numbers_wanted(db, [x]) == []
        assert db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == x))
