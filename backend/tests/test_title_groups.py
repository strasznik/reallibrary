"""The Titles view: series grouped by character and title (services/title_groups.py, ``GET /api/titles``)."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.main import app
from app.models import Comic, Library, Series
from app.services import title_groups
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


def _series(db, name: str, year: int = 2001, *, title: str | None = None, collected=None) -> Series:
    lib = _comics_lib(db)
    s = Series(library_id=lib.id, key=f"tg{name.lower()}@{year}", name=name, year=year)
    db.add(s)
    db.flush()
    comic = import_file(db, make_cbz(Path(lib.path) / "tg" / f"{s.id} x.cbz"))
    comic.series_id, comic.series_name, comic.title, comic.format, comic.year = s.id, name, title, "tpb", year
    comic.collected_json = json.dumps(collected or [])
    db.flush()
    return s


def _groups(db, *series) -> list[list[str]]:
    found = title_groups.of_library(db, series[0].library_id)
    return [[name for _, name in found[s.id]] for s in series]


def test_a_series_is_shown_under_every_character_its_name_names(libs):  # noqa: F811
    with session_scope() as db:
        a = _series(db, "The Amazing Spider-Man", 1963)
        b = _series(db, "Spider-Man/Deadpool", 2016)
        assert _groups(db, a, b) == [["Spider-Man"], ["Spider-Man", "Deadpool"]]
        db.rollback()


def test_subtitles_annuals_and_edition_lines_join_their_title(libs):  # noqa: F811
    with session_scope() as db:
        rows = [_series(db, n) for n in ("Tgheroine", "Tgheroine: First Light", "Tgheroine- Second Light",
                                         "Tgheroine - Third Light", "Tgheroine Annual", "Tgheroine by Ann Writer",
                                         "Tgheroine Modern Era Epic Collection: Dawn")]
        assert _groups(db, *rows) == [["Tgheroine"]] * len(rows)
        db.rollback()


def test_a_longer_title_joins_the_title_it_begins_with_from_two_words_on(libs):  # noqa: F811
    with session_scope() as db:
        rows = [_series(db, n) for n in ("Tgold Wars", "Tgold Wars Prelude", "Tgodd", "Tgodd Academy")]
        assert _groups(db, *rows) == [["Tgold Wars"], ["Tgold Wars"], ["Tgodd"], ["Tgodd Academy"]]
        db.rollback()


def test_a_collected_list_adds_a_group_and_a_crossover_keeps_its_own_place(libs):  # noqa: F811
    with session_scope() as db:
        one = _series(db, "Tglong Night", collected=[{"title": "Batman", "start": "1", "end": "6"},
                                                     {"title": "Tgother", "start": "1", "end": "1"}])
        many = _series(db, "Tgbig Event", collected=[{"title": "Batman", "start": "1", "end": "2"},
                                                     {"title": "Superman", "start": "1", "end": "2"}])
        titled = _series(db, "Tgcase", title="Batman and the case")
        assert _groups(db, one, many, titled) == [["Tglong Night", "Batman"], ["Tgbig Event"], ["Tgcase", "Batman"]]
        db.rollback()


def test_the_users_choice_stands_alone_and_is_seen_at_once(libs):  # noqa: F811
    client = _admin_client(app)
    with session_scope() as db:
        s = _series(db, "Batman: Tgforeign", 1941)
        sid, lib = s.id, s.library_id
        db.commit()
    try:
        assert [t["name"] for t in client.get(f"/api/series/{sid}").json()["titles"]] == ["Batman"]
        assert client.patch(f"/api/series/{sid}", json={"title_group": " Tgmine "}, headers=H).status_code == 200
        body = client.get(f"/api/series/{sid}").json()
        assert [t["name"] for t in body["titles"]] == ["Tgmine"] and body["title_group"] == "Tgmine"
        cards = client.get("/api/titles", params={"library_id": lib}).json()
        mine = next(c for c in cards if c["name"] == "Tgmine")
        assert (mine["series"], mine["series_id"], mine["count"]) == (1, sid, 1)
        client.patch(f"/api/series/{sid}", json={"title_group": ""}, headers=H)
        assert [t["name"] for t in client.get(f"/api/series/{sid}").json()["titles"]] == ["Batman"]
    finally:
        client.__exit__(None, None, None)
        with session_scope() as db:
            for c in db.scalars(select(Comic).where(Comic.series_id == sid)):
                db.delete(c)
            db.delete(db.get(Series, sid))


def test_the_cards_and_the_series_of_a_group_agree_under_a_filter(libs):  # noqa: F811
    client = _admin_client(app)
    with session_scope() as db:
        ids = [_series(db, n, y).id for n, y in (("Tgpair Team", 1990), ("Tgpair Team Prelude", 2020))]
        lib = db.get(Series, ids[0]).library_id
        db.commit()
    try:
        params = {"library_id": lib, "q": "Prelude", "sort": "year_desc"}  # the parent title is filtered out
        card = next(c for c in client.get("/api/titles", params=params).json() if c["name"].startswith("Tgpair"))
        assert card["name"] == "Tgpair Team" and card["series"] == 1
        rows = client.get("/api/series", params={**params, "title": card["key"]}).json()
        assert [(r["id"], r["title_name"]) for r in rows] == [(ids[1], "Tgpair Team")]
        both = client.get("/api/series", params={"library_id": lib, "title": card["key"], "sort": "year_desc"}).json()
        assert [r["id"] for r in both] == ids[::-1]
    finally:
        client.__exit__(None, None, None)
        with session_scope() as db:
            for c in db.scalars(select(Comic).where(Comic.series_id.in_(ids))):
                db.delete(c)
            for i in ids:
                db.delete(db.get(Series, i))


def test_a_team_up_lends_its_cover_only_when_nothing_else_can():
    item = {"library_id": -1, "count": 1, "read_count": 0, "in_progress": False, "new_count": 0, "year": 2000}
    items = [{**item, "id": 1, "count": 9, "cover_url": "both"}, {**item, "id": 2, "cover_url": "own"}]
    groups = {1: [("u:A", "A"), ("u:B", "B")], 2: [("u:A", "A")]}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(title_groups, "of_library", lambda db, library_id: groups)
        cards = title_groups.cards(None, items)
    assert [(c["name"], c["cover_url"], c["series"], c["series_id"]) for c in cards] == [
        ("A", "own", 2, None), ("B", "both", 1, 1)]


def test_a_publisher_is_no_title(libs):  # noqa: F811
    from app.services.library import get_or_create_publisher
    with session_scope() as db:
        get_or_create_publisher(db, "Tgpress")
        rows = [_series(db, "Tgpress: The First Book"), _series(db, "Tgpress: Another Book")]
        assert _groups(db, *rows) == [["Tgpress: The First Book"], ["Tgpress: Another Book"]]
        assert db.get(Library, rows[0].library_id).kind == "comic"
        db.rollback()
