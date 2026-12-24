"""One ISBN a catalogue always answers with an error does not keep the books after it from being looked up there: the
catalogue is paused when it fails for two different ISBNs in a row, and an item it had no answer for is asked last."""

import httpx
import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Library
from app.services import isbn_lookup
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_56_isbn_lookup import Ctx, net  # noqa: F401 (fixture)

BAD, OTHER_BAD = "9780306406157", "9781861972712"
GOOD = ["9783161484100", "9780262033848"]


class Catalogue:
    """Open Library: a server error (or no answer in time) for ``bad``, a year for every other ISBN."""

    def __init__(self, *bad: str, how: str = "error"):
        self.bad, self.how, self.asked = bad, how, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "openlibrary.org" not in url:
            return httpx.Response(200, json={"bibs": []})
        isbn = isbn_lookup._ISBN_IN_URL.search(url).group()
        if not self.asked or self.asked[-1] != isbn:
            self.asked.append(isbn)
        if isbn in self.bad:
            if self.how == "timeout":
                raise httpx.ReadTimeout("too slow", request=request)
            return httpx.Response(500, text="oops")
        if "api/books" in url:
            return httpx.Response(200, json={f"ISBN:{isbn}": {"title": "Copper Bay", "publish_date": "2001"}})
        return httpx.Response(200, json={"title": "Copper Bay"})


@pytest.fixture
def shelf(net, libs, tmp_path, monkeypatch):  # noqa: F811
    """Books in the order of their ids, only Open Library asked (no Google key, no Polish ISBN)."""
    ids: list[int] = []

    def add(*isbns: str) -> list[int]:
        with session_scope() as db:
            lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
            if lib is None:
                lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
                db.add(lib)
                db.flush()
            for isbn in isbns:
                path = tmp_path / f"Zz Bad Number {isbn}.epub"
                path.write_bytes(b"x")
                c = Comic(path=str(path), library_id=lib.id, file_name=path.name, file_ext=".epub", format="book",
                          series_name=path.stem, title=path.stem, isbn=isbn, isbn_source="manual", meta_status="ai")
                db.add(c)
                db.flush()
                ids.append(c.id)
        return ids

    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_GOOGLE_KEY, "")
    yield add
    with session_scope() as db:
        for cid in ids:
            db.delete(db.get(Comic, cid))


def _use(monkeypatch, catalogue: Catalogue) -> Catalogue:
    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(catalogue))
    return catalogue


def _run(ids: list[int]) -> str:
    """The scheduled run, with only these books."""
    with session_scope() as db:
        mine = [i for i in isbn_lookup.waiting_ids(db) if i in ids]
    return jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": mine}) if mine else ""


def _years(ids: list[int]) -> list[int | None]:
    with session_scope() as db:
        return [db.get(Comic, i).year for i in ids]


@pytest.mark.parametrize("how", ["error", "timeout"])
def test_the_books_after_the_bad_one_are_looked_up(shelf, monkeypatch, how):
    ids = shelf(BAD, *GOOD)
    catalogue = _use(monkeypatch, Catalogue(BAD, how=how))
    assert _run(ids) == "Found 2 of 3 books, filled 2"
    assert _years(ids) == [None, 2001, 2001] and not isbn_lookup.paused_until("openlibrary")
    assert catalogue.asked == [BAD, *GOOD]
    with session_scope() as db:  # it waits for another try, after the books nobody asked about yet
        assert db.get(Comic, ids[0]).isbn_lookup is None
        assert db.get(Comic, ids[0]).isbn_meta_json is not None


def test_a_book_without_an_answer_is_asked_last_the_next_time(shelf, monkeypatch):
    ids = shelf(BAD, OTHER_BAD, *GOOD)
    catalogue = _use(monkeypatch, Catalogue(BAD, OTHER_BAD))
    _run(ids)  # two different ISBNs in a row: the catalogue itself seems to be down, it rests
    assert isbn_lookup.paused_until("openlibrary") and catalogue.asked == [BAD, OTHER_BAD]
    with session_scope() as db:  # the two wait for the pause to end
        assert [i for i in isbn_lookup.waiting_ids(db) if i in ids] == ids[2:]
    isbn_lookup.reset_state()  # the hour is over
    catalogue.asked.clear()
    _run(ids)
    assert catalogue.asked == [*GOOD, BAD, OTHER_BAD] and _years(ids) == [None, None, 2001, 2001]


def test_a_catalogue_that_is_down_is_paused_after_the_second_book(shelf, monkeypatch):
    ids = shelf(BAD, OTHER_BAD, *GOOD)
    catalogue = _use(monkeypatch, Catalogue(BAD, OTHER_BAD, *GOOD))
    _run(ids)
    assert catalogue.asked == [BAD, OTHER_BAD] and isbn_lookup.paused_until("openlibrary")


def test_an_answer_in_between_ends_the_count(shelf, monkeypatch):
    ids = shelf(BAD, GOOD[0], OTHER_BAD, GOOD[1])
    catalogue = _use(monkeypatch, Catalogue(BAD, OTHER_BAD))
    _run(ids)
    assert len(catalogue.asked) == 4 and not isbn_lookup.paused_until("openlibrary")
    assert _years(ids) == [None, 2001, None, 2001]
