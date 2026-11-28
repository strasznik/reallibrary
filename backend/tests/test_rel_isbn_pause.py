"""A book whose only missing answer is from a paused source (Google Books refuses now and then and is
paused 24 h) waits until that pause ends instead of being asked every hour, and the pause is logged once per run, not
once per book (otherwise every hour gives a run and one "Google Books is paused" line per book)."""

import logging

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Library
from app.services import isbn_lookup
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_56_isbn_lookup import Ctx, books, net  # noqa: F401 (fixtures)


UNKNOWN = "9780306406157"  # no catalogue of the fake net knows it: Open Library answers "none"


@pytest.fixture
def unknown_book(libs, tmp_path):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
            db.add(lib)
            db.flush()
        path = tmp_path / "Zz Rel Unknown.epub"
        path.write_bytes(b"x")
        c = Comic(path=str(path), library_id=lib.id, file_name=path.name, file_ext=".epub", format="book",
                  series_name="Zz Rel Unknown", title="Zz Rel Unknown", isbn=UNKNOWN, isbn_source="epub")
        db.add(c)
        db.flush()
        cid = c.id
    yield cid
    with session_scope() as db:
        db.delete(db.get(Comic, cid))


def _waiting(db) -> list[int]:
    return isbn_lookup.waiting_ids(db)


def test_a_book_missing_only_a_paused_answer_waits_for_the_pause(net, unknown_book, monkeypatch):  # noqa: F811
    net.google = (429, {"error": {"code": 429}})  # Google refuses: paused 24 h
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [unknown_book]})
    assert isbn_lookup.paused_until("google") > 0
    with session_scope() as db:
        c = db.get(Comic, unknown_book)
        assert c.isbn_lookup is None  # waits for Google's answer
        assert unknown_book not in _waiting(db)  # ... but not before the pause ends
    # the hourly scheduler: no run for it (before: a run every hour, one log line per book)
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_AUTO, True)
        settings_store.set_setting(db, isbn_lookup.SETTING_AT, 0)
        others = set(_waiting(db)) - {unknown_book}
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **kw: queued.append(t) or 1)
    monkeypatch.setattr(isbn_lookup, "active", lambda db: False)
    isbn_lookup.queue_if_due()
    assert queued == (["isbn_lookup"] if others else [])
    isbn_lookup.reset_state()  # the pause is over
    with session_scope() as db:
        assert unknown_book in _waiting(db)  # asked again now
    net.google = (200, {"kind": "books#volumes", "totalItems": 0})
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [unknown_book]})
    with session_scope() as db:
        assert db.get(Comic, unknown_book).isbn_lookup == "none"  # every catalogue answered: done


def test_waits_for_pause_only_when_every_missing_answer_is_paused(net):  # noqa: F811
    meta = '{"isbn": "1", "sources": {"openlibrary": "none", "google": "unavailable"}}'
    assert not isbn_lookup.waits_for_pause("1", meta)  # not paused: due
    isbn_lookup.pause("google", 3600, "test")
    assert isbn_lookup.waits_for_pause("1", meta)
    assert not isbn_lookup.waits_for_pause("2", meta)  # another ISBN since: due
    both = '{"isbn": "1", "sources": {"openlibrary": "unavailable", "google": "unavailable"}}'
    assert not isbn_lookup.waits_for_pause("1", both)  # Open Library failed without a pause: due
    assert not isbn_lookup.waits_for_pause("1", None) and not isbn_lookup.waits_for_pause("1", "{bad")


def test_a_paused_source_is_logged_once_per_run(net, books, caplog):  # noqa: F811
    isbn_lookup.pause("google", 3600, "test")
    with session_scope() as db:
        for cid in books:
            db.get(Comic, cid).isbn_lookup = None
    caplog.set_level(logging.INFO)
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": books})
    lines = [r.getMessage() for r in caplog.records if "Google Books is paused" in r.getMessage()]
    assert len(lines) == 1 and "2 book(s) wait for it" in lines[0], lines
    with session_scope() as db:
        assert db.scalar(select(Comic.isbn_lookup).where(Comic.id == books[0])) == "found"  # Open Library answered
