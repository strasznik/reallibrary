"""A match on ComicVine chosen on a Dump card: the user's last word about the fields ComicVine gives, never written over
a file an accept moved meanwhile. Made-up names; ComicVine is a stub."""

import json
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import locks
from app.api import comics as api
from app.db import session_scope
from app.models import Comic, OrganizeItem, Series, User
from app.services import organizer, run_match
from tests.test_run_match import _run
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


class Stub:
    """One volume of ComicVine with its issues; ``meanwhile`` runs while the request waits for the answer."""

    def __init__(self, name: str, year: int, *, title: str | None = "A Quiet Story", meanwhile=None):
        self.name, self.year, self.title, self.meanwhile = name, year, title, meanwhile

    def issue(self, issue_id: int) -> dict:
        if self.meanwhile:
            self.meanwhile()
        return {"id": issue_id, "issue_number": "4", "name": self.title, "cover_date": f"{self.year}-10-01",
                "volume": {"id": 77, "name": self.name}, "site_detail_url": None}

    def volume(self, volume_id: int) -> dict:
        return {"id": volume_id, "name": self.name, "start_year": str(self.year), "count_of_issues": 40,
                "publisher": {"id": 10, "name": "Orchard House"}}


def _items(libs: Path, *names: str) -> list[int]:  # noqa: F811
    with session_scope() as db:
        items = [organizer.propose(db, import_file(db, make_cbz(libs / "Dump" / f"{n}.cbz"))) for n in names]
        db.flush()
        return [i.id for i in items]


def _match(monkeypatch, item_id: int, stub: Stub, **body) -> None:
    monkeypatch.setattr(api, "_cv", lambda _db: stub)
    monkeypatch.setattr(api, "get_comic", lambda *_a: None)  # the answer: the test's user is no administrator
    with session_scope() as db:
        api.match(db.get(OrganizeItem, item_id).comic_id, api.MatchIn(**(body or {"issue_id": 555})), db,
                  db.scalar(select(User)))


def test_a_match_replaces_what_was_typed_before_it(libs, monkeypatch):  # noqa: F811
    ids = _items(libs, "Cvlantrn 004 (2016)", "Cvlantrn 005 (2016)")
    with session_scope() as db:
        organizer.update_item(db, db.get(OrganizeItem, ids[0]), {
            "series": "Cvlanternn", "publisher": "Orchrd", "number": "40", "title": "Typo", "year": 2015,
            "format": "one_shot"})
    _match(monkeypatch, ids[0], Stub("Cvlantern", 2016))
    with session_scope() as db:
        item, other = (db.get(OrganizeItem, i) for i in ids)
        assert (item.series, item.publisher, item.number, item.title, item.year) == (
            "Cvlantern", "Orchard House", "4", "A Quiet Story", 2016)
        assert item.format == "one_shot"  # ComicVine says nothing about it: the user's stays
        assert set(json.loads(item.edited_json)) == {"format", "publisher", "series"}
        # the file that followed the typed name follows the match; what is its own stays its own
        assert (other.series, other.publisher, other.number) == ("Cvlantern", "Orchard House", "5")
        organizer.apply_item(db, item)
        comic = db.get(Comic, item.comic_id)
        assert (comic.series_name, comic.number, comic.title) == ("Cvlantern", "4", "A Quiet Story")


def test_what_comicvine_does_not_say_stays_typed(libs, monkeypatch):  # noqa: F811
    [item_id] = _items(libs, "Cvharbr 004 (2016)")
    with session_scope() as db:
        organizer.update_item(db, db.get(OrganizeItem, item_id), {"number": "4A", "title": "My Title", "year": 2017})
    _match(monkeypatch, item_id, Stub("Cvharbor", 2016), volume_id=77)  # a volume: no number, no title, no cover date
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert (item.series, item.number, item.title, item.year) == ("Cvharbor", "4A", "My Title", 2017)
        assert set(json.loads(item.edited_json)) == {"number", "title", "year"}
    _match(monkeypatch, item_id, Stub("Cvharbor", 2016, title=None))  # an issue without a title of its own
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert (item.number, item.title, item.year) == ("4", "My Title", 2016)


def test_a_run_picked_for_the_old_name_goes(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        picked = _run(db, "Cvmeadow", 2011).id
    [item_id] = _items(libs, "Cvmeadow 004 (2016)")
    with session_scope() as db:
        organizer.update_item(db, db.get(OrganizeItem, item_id), {"run_choice": f"s:{picked}"})
    _match(monkeypatch, item_id, Stub("Cvmeadow", 2016))
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert "choice" not in run_match.load(item)
        organizer.update_item(db, item, {"run_year": 1999})
    _match(monkeypatch, item_id, Stub("Cvmeadow", 2016))
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert item.run_year is None and json.loads(item.edited_json) == []
        assert organizer.accept_target(db, item, item.comic) != ("series", picked)


def test_accepted_while_comicvine_was_asked(libs, monkeypatch):  # noqa: F811
    [item_id] = _items(libs, "Cvorchard 004 (2016)")

    def accept():
        with session_scope() as db:
            organizer.apply_item(db, db.get(OrganizeItem, item_id))

    _match(monkeypatch, item_id, Stub("Cvwindmill", 2016, meanwhile=accept))
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        comic = db.get(Comic, item.comic_id)
        assert item.status == "applied" and not comic.library.is_dump and Path(comic.path).exists()
        assert comic.series_name == db.get(Series, comic.series_id).name == "Cvwindmill"


def test_trashed_meanwhile_or_the_dump_is_busy(libs, monkeypatch):  # noqa: F811
    [item_id] = _items(libs, "Cvcopper 004 (2016)")
    monkeypatch.setattr(locks, "DUMP_LOCK_WAIT", 0.05)
    held, free = threading.Event(), threading.Event()

    def hold():
        with locks.DUMP_LOCK:
            held.set()
            free.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(10)
    try:
        with pytest.raises(HTTPException) as busy:
            _match(monkeypatch, item_id, Stub("Cvsilver", 2016))
        assert busy.value.status_code == 409
    finally:
        free.set()
        thread.join()

    def trash():
        with session_scope() as db:
            db.get(OrganizeItem, item_id).comic.trashed = True

    with pytest.raises(HTTPException) as gone:
        _match(monkeypatch, item_id, Stub("Cvsilver", 2016, meanwhile=trash))
    assert gone.value.status_code == 404
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).comic.series_name == "Cvcopper"
