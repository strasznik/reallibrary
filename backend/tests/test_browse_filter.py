"""The library page's tag and language filters mean the same in every layout: the cards of the series and titles are
about the comics that the covers show, and "Mark as read" marks what the cards count. Made-up names."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.db import session_scope
from app.models import Comic, Library, ReadProgress, Series, Tag
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture: the app's own libraries come first)

# series: its comics as (number, language, format, tagged)
SHELF = {
    "Zqlantern": [("1", "en", "issue", True), ("2", "en", "issue", False), ("1", "pl", "tpb", True), ("3", None, "issue", False)],
    "Zqharbour": [("1", "pl", "issue", False), ("2", "pl", "issue", False)],
    "Zqmeteor": [("1", "en", "tpb", False)],
}


@pytest.fixture
def shelf(libs):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Zq Filters", kind="comic", path="/zq-filters")
        tag = Tag(kind="tag", name="Zqnautical")
        db.add_all([lib, tag])
        db.flush()
        ids = {}
        for name, comics in SHELF.items():
            series = Series(library_id=lib.id, key=name.lower(), name=name)
            db.add(series)
            db.flush()
            ids[name] = series.id
            for i, (number, language, fmt, tagged) in enumerate(comics):
                db.add(Comic(path=f"/zq-filters/{name}/{i}.cbz", library_id=lib.id, series_id=series.id, series_name=name,
                             file_name=f"{name} {i}.cbz", file_ext="cbz", number=number, number_value=float(number),
                             language=language, format=fmt, tags=[tag] if tagged else []))
        db.commit()
        lib_id, tag_id = lib.id, tag.id
    yield lib_id, ids
    with session_scope() as db:
        mine = select(Comic.id).where(Comic.library_id == lib_id)
        db.execute(delete(ReadProgress).where(ReadProgress.comic_id.in_(mine)))
        for comic in db.scalars(select(Comic).where(Comic.library_id == lib_id)):
            db.delete(comic)
        db.flush()
        db.execute(delete(Series).where(Series.library_id == lib_id))
        db.execute(delete(Tag).where(Tag.id == tag_id))
        db.execute(delete(Library).where(Library.id == lib_id))


def test_every_layout_filters_by_tag_and_language(shelf):
    from app.main import app

    lib, ids = shelf
    _user("zq-filterer", "zq-filterer-pass-1")
    with TestClient(app) as client:
        _signed_in(client, "zq-filterer", "zq-filterer-pass-1")

        def series(**params):
            res = client.get("/api/series", params={"library_id": lib, **params}, headers=H)
            assert res.status_code == 200, res.text
            return {s["name"]: s["count"] for s in res.json()}

        def check(expected, **params):
            """The series cards, the titles and the covers agree."""
            assert series(**params) == expected, params
            titles = client.get("/api/titles", params={"library_id": lib, **params}, headers=H).json()
            assert sum(x["count"] for x in titles) == sum(expected.values()), params
            covers = client.get("/api/comics", params={"library_id": lib, **params}, headers=H).json()
            assert covers["total"] == sum(expected.values()), params

        check({"Zqlantern": 4, "Zqharbour": 2, "Zqmeteor": 1})
        check({"Zqlantern": 2}, tag="zqNAUTICAL")
        check({"Zqlantern": 1, "Zqharbour": 2}, language="pl")
        check({"Zqlantern": 1}, language="unknown")
        check({"Zqlantern": 1}, language="pl", tag="Zqnautical")
        check({}, tag="Zqnowhere")
        # a tag of a series' name lists that series, as in the covers
        check({"Zqharbour": 2}, tag="Zqharbour")
        # a format with a language: series with a TPB in that language
        assert series(format="tpb", language="en") == {"Zqmeteor": 1}

        # the card tells how much the whole series holds (merging takes all of it), and only with these filters on
        card = client.get("/api/series", params={"library_id": lib, "language": "pl"}, headers=H).json()
        assert {s["name"]: s["count_all"] for s in card} == {"Zqlantern": 4, "Zqharbour": 2}
        assert all("count_all" not in s for s in client.get("/api/series", params={"library_id": lib}, headers=H).json())


def test_ticked_series_are_marked_as_the_cards_count_them(shelf):
    from app.main import app

    lib, ids = shelf
    _user("zq-filterer", "zq-filterer-pass-1")
    with TestClient(app) as client:
        _signed_in(client, "zq-filterer", "zq-filterer-pass-1")
        body = {"series_ids": [ids["Zqlantern"], ids["Zqharbour"]], "completed": True, "language": "pl"}
        assert client.post("/api/comics/series-read", json=body, headers=H).json()["count"] == 3
        cards = client.get("/api/series", params={"library_id": lib}, headers=H).json()
        assert {s["name"]: s["read_count"] for s in cards} == {"Zqlantern": 1, "Zqharbour": 2, "Zqmeteor": 0}
        # the reading status is about the same comics
        read = client.get("/api/series", params={"library_id": lib, "language": "pl", "status": "read"}, headers=H).json()
        assert {s["name"] for s in read} == {"Zqlantern", "Zqharbour"}
        of_format = {"library_id": lib, "language": "pl", "format": "tpb", "status": "read"}
        assert [s["name"] for s in client.get("/api/series", params=of_format, headers=H).json()] == ["Zqlantern"]
        body = {"series_ids": [ids["Zqlantern"]], "completed": True, "tag": "Zqnautical"}
        assert client.post("/api/comics/series-read", json=body, headers=H).json()["count"] == 2
