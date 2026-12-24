"""Alphabetical order of names (services/sort_names.py): accents, punctuation, numbers, and the setting that skips a
leading "The", "A" or "An". Made-up names."""

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Series, Setting
from app.services.library import assign_series
from app.services.sort_names import sort_key
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


@pytest.mark.parametrize("names", [
    ["Lato", "Lord", "Luna", "Łapacz", "Łowca", "Moon"],  # the Polish letters after their base letter
    ["Zebra", "Zorro", "Źródło", "Żaba"],
    ["Cukier", "Czas", "Ćma", "Dom"],
    ["Osa", "Owoc", "Ósmy dzień", "Pan"],
    ["Ela", "Émile", "Emu", "Era"],  # another accent: with the base letter
    ["Oder", "Ørsted", "Osa"],
    ['"Dawn"', "«Dune»", "...Dusk", "#Dwarf", "Echo"],  # by the first letter
    ["#2 Zebra", "10 Zebras", "Alpha"],
    ["Tom 2", "Tom 9", "Tom 10", "Tom 100"],
    ["Night", "Night 007", "Night 8", "Night Owl", "Nightjar"],
    ["O'Hara", "Ohio"],
    ["ALPHA", "beta", "Gamma"],  # capitals do not matter
    ["???", "Alpha"],
    ["Star Warden", "Star-Warden 2", "Starling"],
    ["Война", "Мир"],
    ["A Boy", "Alpha", "The Boy"],  # an article counts by default
])
def test_names_in_order(names):
    keys = [sort_key(n) for n in names]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)


@pytest.mark.parametrize("a, b", [
    ("Star Warden", "Star-Warden"), ("star warden", "STAR  WARDEN!"), ("Tom 007", "Tom 7"), ("Naïve", "Naive"),
    ("Mówca", "Mówca"), ("Under_score", "under score"),
])
def test_the_same_place(a, b):
    assert sort_key(a) == sort_key(b)


def test_the_leading_article_is_skipped_only_when_asked():
    names = ["The Boy", "Apple", "A Cat", "An Actor", "Thebes", "Another", "The", "A", "Ant"]
    assert sorted(names, key=lambda n: sort_key(n, True)) == [
        "A", "An Actor", "Another", "Ant", "Apple", "The Boy", "A Cat", "The", "Thebes"]
    assert sort_key("The Boy") > sort_key("Apple") and sort_key("A") == sort_key("A", True)


@pytest.mark.parametrize("name", [None, "", "   ", "~", "}", "́", "٣ ٤", "x" * 5000, "9" * 5000])
def test_any_text_has_a_place(name):
    assert isinstance(sort_key(name), str) and isinstance(sort_key(name, True), str)


NAMES = ["Zzsort Lord", "Zzsort Łowca", "Zzsort Moon", "Zzsort Route 2 North", "Zzsort Route 10 North"]


def test_the_lists_use_it_and_the_setting(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        lib = _comics_lib(db)
        for name in [*reversed(NAMES), "The Zzsort Adder"]:
            c = import_file(db, make_cbz(libs / "Comics" / "Sort names" / f"{name} 001.cbz"))
            c.series_name, c.title = name, None
            assign_series(db, c, lib)
        lib_id = lib.id
    client = _admin_client(app)

    def lists():
        def mine(rows, key):
            return [n for r in rows if "Zzsort" in (n := r[key] or "")]

        def every(**params):  # page after page: other tests leave items in this library
            rows, total = [], 1
            while len(rows) < total:
                page = client.get("/api/comics", params={"library_id": lib_id, "limit": 500, "offset": len(rows),
                                                         **params}, headers=H).json()
                rows, total = rows + page["items"], page["total"] if page["items"] else 0
            return rows

        comics, titles = every(), every(sort="title")
        series = client.get("/api/series", params={"library_id": lib_id}, headers=H).json()
        groups = client.get("/api/titles", params={"library_id": lib_id}, headers=H).json()
        return [mine(comics, "series_name"), mine(titles, "series_name"), mine(series, "name"),
                mine(groups, "name")]

    assert lists() == [["The Zzsort Adder", *NAMES]] * 4  # "T" stands before "Z"
    with session_scope() as db:  # one more name that tells the two orders apart
        c = import_file(db, make_cbz(libs / "Comics" / "Sort names" / "Zzsort 001.cbz"))
        c.series_name, c.title = "Zzsort", None
        assign_series(db, c, _comics_lib(db))
    assert lists() == [["The Zzsort Adder", "Zzsort", *NAMES]] * 4
    try:
        assert client.put("/api/admin/settings", json={"sort_ignore_articles": "yes"}, headers=H).status_code == 400
        assert client.put("/api/admin/settings", json={"sort_ignore_articles": True}, headers=H).status_code == 200
        assert lists() == [["Zzsort", "The Zzsort Adder", *NAMES]] * 4
    finally:
        with session_scope() as db:
            if (row := db.get(Setting, "sort_ignore_articles")) is not None:
                db.delete(row)
            for s in db.scalars(select(Series).where(Series.name.contains("Zzsort"))):
                for c in db.scalars(select(Comic).where(Comic.series_id == s.id)):
                    c.missing = c.trashed = True
