"""A publisher written after an item joined its series (the AI, an ISBN catalogue, a file's name) also fills the
publisher of a series that has none, so the series shows under it in the library's filter; one it has stays."""

import json

import pytest

from app import jobs
from app.db import session_scope
from app.models import Comic, Series
from app.services import ai_fill, book_names, fill_after_ban, isbn_lookup
from tests.test_ai_fill import Ctx, _answer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _comic(db, libs, name: str) -> Comic:  # noqa: F811
    comic = import_file(db, make_cbz(libs / "Comics" / "Unknown Publisher" / f"{name} 001 (2011).cbz"))
    comic.meta_status, comic.summary = "pending", None
    db.flush()
    assert comic.publisher_name is None and comic.series.publisher_id is None
    return comic


def _by_ai_job(db, comic, monkeypatch):
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr("app.services.ai.suggest", lambda settings, c: _answer(publisher="Zqfill House"))
    db.commit()
    jobs.HANDLERS["ai_fill"](Ctx(), {"comic_ids": [comic.id]})
    db.refresh(comic)


def _after_a_ban(db, comic, monkeypatch):
    fill_after_ban.apply(db, comic, _answer(publisher="Zqfill House"), "local")


def _by_catalogue(db, comic, monkeypatch):
    monkeypatch.setattr(isbn_lookup, "wanted", lambda db, c: ["publisher_name"])
    record = {"source": "openlibrary", "publisher": "Zqfill House"}
    isbn_lookup.apply(db, comic, {"isbn": "", "records": {"openlibrary": record}, "outcomes": {"openlibrary": "found"}})


@pytest.mark.parametrize("name, fill", [("Zqfill One", _by_ai_job), ("Zqfill Two", _after_a_ban),
                                        ("Zqfill Three", _by_catalogue)])
def test_the_series_gets_the_publisher_too(libs, monkeypatch, name, fill):  # noqa: F811
    with session_scope() as db:
        comic = _comic(db, libs, name)
        fill(db, comic, monkeypatch)
        assert comic.publisher_name == "Zqfill House"
        series = db.get(Series, comic.series_id)
        assert series.publisher is not None and series.publisher.name == "Zqfill House"


def test_a_publisher_the_series_has_stays(libs, monkeypatch):  # noqa: F811
    from app.services.library import get_or_create_publisher

    with session_scope() as db:
        comic = _comic(db, libs, "Zqfill Four")
        comic.series.publisher_id = get_or_create_publisher(db, "Zqkept House").id
        db.flush()
        _after_a_ban(db, comic, monkeypatch)
        db.expire(comic.series, ["publisher"])
        assert comic.publisher_name == "Zqfill House" and comic.series.publisher.name == "Zqkept House"


def test_a_name_from_annas_archive_fills_it_too(libs):  # noqa: F811
    with session_scope() as db:
        comic = _comic(db, libs, "Zqfill Five")
        comic.file_name = ("Zqfill Five -- Jan Zqkowalski -- 2019 -- Zqfill House -- 9788300000000 -- "
                           "0123456789abcdef0123456789abcdef -- Anna’s Archive.epub")
        comic.creators_json = json.dumps({})
        assert "publisher_name" in book_names.refill(db, comic, set(), False)
        assert comic.series.publisher_id is not None
