"""The online ISBN lookup (services/isbn_lookup.py) also fills books waiting in the Dump that have
an ISBN, after the library books and at most DUMP_BATCH a run; the Dump proposal is refreshed after a fill, the
manual Dump edits and locks stay, and what was found goes with the file on accept (no second lookup)."""

import sys
from pathlib import Path

import pytest
from sqlalchemy import false, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Job, OrganizeItem
from app.services import isbn_lookup, organizer
from app.services.library import lock
from tests.test_file_safety_0_26 import H, _admin, _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)
from tests.test_v0_56_isbn_lookup import FOX, WISH, Ctx, net  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _dump_book(db, libs, name: str, isbn: str | None):  # noqa: F811
    books = _books_lib(db, libs)
    path = libs / "Dump" / "Books" / f"{name}.epub"
    path.parent.mkdir(parents=True, exist_ok=True)
    bookfiles.make_epub(path, name, ["Zzisbn Author"], isbn=isbn)
    comic = import_file(db, path)
    comic.isbn, comic.isbn_lookup, comic.publisher_name, comic.year, comic.summary = isbn, None, None, None, None
    item = organizer.propose(db, comic)
    organizer.update_item(db, item, {"format": "book", "library_id": books.id})
    db.flush()
    return comic, item


@pytest.fixture
def dump_books(libs, net):  # noqa: F811
    ids = []
    with session_scope() as db:
        sidecars = settings_store.get_setting(db, "write_sidecars")
        settings_store.set_setting(db, "write_sidecars", False)
        # Dump books other test files left behind: their files are gone, but only a background scan says so
        for left in db.scalars(isbn_lookup.dump_books_query()):
            left.missing = True
        for name, isbn in (("Zzisbn Fantastic Fox", FOX), ("Zzisbn No Isbn", None), ("Zzisbn Życzenie", WISH)):
            comic, _item = _dump_book(db, libs, name, isbn)
            ids.append(comic.id)
    yield ids
    with session_scope() as db:
        for cid in ids:
            c = db.get(Comic, cid)
            if c is not None:
                Path(c.path).unlink(missing_ok=True)
                c.tags = []
                db.delete(c)
            isbn_lookup.drop_online_cover(cid)
        settings_store.set_setting(db, "write_sidecars", sidecars)


def test_dump_books_with_an_isbn_wait_after_the_library_ones(dump_books, monkeypatch):
    fox, plain, wish = dump_books
    with session_scope() as db:
        waiting = isbn_lookup.waiting_ids(db)
        assert fox in waiting and wish in waiting and plain not in waiting  # no ISBN: nothing to look up
        library = list(db.scalars(isbn_lookup.books_query().where(Comic.isbn_lookup.is_(None))
                                  .with_only_columns(Comic.id)))
        assert waiting[:len(library)] == sorted(library)  # library books first
        monkeypatch.setattr(isbn_lookup, "DUMP_BATCH", 1)
        assert fox in isbn_lookup.waiting_ids(db) and wish not in isbn_lookup.waiting_ids(db)  # spread over runs


def test_dump_book_is_filled_and_its_proposal_refreshed_manual_edits_stay(dump_books, net):  # noqa: F811
    fox, _plain, wish = dump_books
    with session_scope() as db:
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == wish))
        organizer.update_item(db, item, {"publisher": "Zzisbn Edited Publisher"})
        lock(db.get(Comic, wish), "year")
    result = jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [fox, wish]})
    assert result.startswith("Found 2 of 2")
    with session_scope() as db:
        c = db.get(Comic, fox)
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == fox))
        assert (c.isbn_lookup, c.publisher_name, c.year) == ("found", "Puffin", 1988)
        assert (item.publisher, item.year) == ("Puffin", 1988)  # the Dump card shows it at once
        w = db.get(Comic, wish)
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == wish))
        assert item.publisher == "Zzisbn Edited Publisher" and w.year is None  # the manual edit and lock


def test_setting_off_queues_nothing(dump_books, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **kw: queued.append(t) or 1)
    monkeypatch.setattr(isbn_lookup, "books_query", lambda q=isbn_lookup.books_query: q().where(false()))
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_AUTO, False)
        settings_store.set_setting(db, isbn_lookup.SETTING_AT, 0)
    assert isbn_lookup.queue_if_due() is None and queued == []
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_AUTO, True)
    assert isbn_lookup.queue_if_due() == 1 and queued == ["isbn_lookup"]  # only Dump books wait: a run is queued


def test_no_second_lookup_after_accept(dump_books, net, libs):  # noqa: F811
    fox = dump_books[0]
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [fox]})
    with session_scope() as db:
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == fox))
        organizer.apply_item(db, item)
        db.commit()
        c = db.get(Comic, fox)
        assert c.library.kind == "book" and not c.library.is_dump
        assert (c.isbn_lookup, c.publisher_name) == ("found", "Puffin")
        assert fox not in isbn_lookup.waiting_ids(db)
    calls = len(net.calls)
    jobs.HANDLERS["isbn_lookup"](Ctx(), {})
    assert not any(FOX in u for u in net.calls[calls:])


def test_the_button_works_for_a_dump_book(dump_books):
    client = _admin()
    res = client.post(f"/api/comics/{dump_books[0]}/isbn-lookup", headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        job = db.get(Job, res.json()["job_id"])
        assert job.type == "isbn_lookup"
        job.status = "done"
    assert client.post(f"/api/comics/{dump_books[1]}/isbn-lookup", headers=H).status_code == 400  # no ISBN
