"""Search by word forms: a title typed in another grammatical form finds the book and its series (inflected
languages change the endings). Made-up titles only."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Series
from app.services import word_forms
from app.services.library import assign_series
from tests.test_fast_accept import H, _admin_client
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_word_forms():
    m = word_forms.word_match
    assert m("wyprawy", "wyprawa") and m("rozane", "rozanych") and m("rozane", "rozana")
    assert m("wyprawy", "wypraw") and not m("wyprawy", "wyspa")  # a short ending; another word
    assert not m("batman", "batmobile") and not m("kot", "koty")  # short words: only the same word
    assert word_forms.fold("Różana Łąka") == "rozana laka"
    q = word_forms.query_words("Wyprawy różane")
    assert q == "wyprawy rozane"
    assert word_forms.matches(q, "Wyprawa Różana") and word_forms.matches(q, "wyprawa różana: tom 1")
    assert word_forms.matches(q, "Kroniki wypraw różanych")  # "wypraw" and "różanych": other endings of the same words
    assert not word_forms.matches(q, "Wyspa skarbów")
    assert word_forms.query_words("a") == "" and not word_forms.matches("", "anything")


@pytest.mark.parametrize("a, b, same", [
    ("deathlok", "death", False), ("lobocop", "lobo", False), ("hostage", "hostile", False),  # a longer other word
    ("eternity", "eternals", False), ("symbiote", "symbie", False), ("superman", "superboy", False),
    ("star", "starman", False), ("iron", "ironman", False),
    ("rozane", "rozanych", True), ("nowe", "nowego", True), ("smok", "smokami", True),  # an ending of three letters
    ("новые", "новыми", True), ("batman", "batmana", True), ("avenger", "avengers", True), ("kronika", "kronik", True),
    ("programmer", "programming", True), ("wyprawa", "wyprawami", True),  # a long beginning: any short ending
])
def test_a_form_shares_most_of_the_word_or_has_a_known_ending(a, b, same):
    assert word_forms.word_match(a, b) is same and word_forms.word_match(b, a) is same


def test_a_title_in_another_form_finds_the_book_and_its_series(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        lib = _books_lib(db, libs)
        ids = []
        for number, title in (("1", "Wyprawa Różana"), ("2", "Zzforms Smocza Republika")):
            c = import_file(db, make_cbz(Path(lib.path) / "Zzforms Author" / f"Zzforms {number}.cbz"))
            c.format, c.series_name, c.title, c.number, c.number_value = "book", "Zzforms Kroniki", title, number, float(number)
            assign_series(db, c, lib)
            ids.append(c.id)
        db.flush()
        series_id = db.get(Comic, ids[0]).series_id
        assert series_id and db.get(Comic, ids[1]).series_id == series_id
    client = _admin_client(app)
    series = client.get("/api/series", params={"q": "Wyprawy różane"}, headers=H).json()
    assert series_id in [s["id"] for s in series]  # through its first book's title
    assert series_id in [s["id"] for s in client.get("/api/series", params={"q": "wypraw różanych"}, headers=H).json()]
    assert series_id in [s["id"] for s in client.get("/api/series", params={"q": "zzforms kronik"}, headers=H).json()]
    assert series_id in [s["id"] for s in client.get("/api/series", params={"q": "wyprawy rozane"}, headers=H).json()]
    comics = client.get("/api/comics", params={"q": "Wyprawy różane", "limit": 100}, headers=H).json()["items"]
    assert ids[0] in [c["id"] for c in comics] and ids[1] not in [c["id"] for c in comics]
    assert series_id not in [s["id"] for s in client.get("/api/series", params={"q": "Wyspa skarbów"}, headers=H).json()]
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.id.in_(ids))):
            c.missing = True
            c.trashed = True
        db.get(Series, series_id).name = "Zzforms gone"
