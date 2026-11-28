"""0.46: a series can show a year none of its comics has ("Zq Hunter (2012)", key
``zqhunter@2012``, holding v03/v04 of 2018), next to another "Zq Hunter (2012)". Nothing changes a start year by itself:
the series page offers "Set start year to YYYY" (an owner year lock) when the year is later than every comic's year
or more than YEAR_HINT_SLACK years before all of them, not on its own for a series the owner merged, joined or dated.
Two series of one library shown under one "Name (year)" carry ``same_label``."""

from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import organizer, series_rules
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _lib(db) -> Library:
    return db.scalar(select(Library).where(Library.name == "Comics"))


def _series(db, libs, key, name, year, by, volumes):  # noqa: F811
    lib = _lib(db)
    s = Series(library_id=lib.id, key=key, name=name, year=year, year_locked=by is not None, year_locked_by=by)
    db.add(s)
    db.flush()
    for n, y in volumes:
        c = import_file(db, make_cbz(Path(lib.path) / key / f"{name} v{n:02d} ({y}).cbz"))
        c.series_id, c.series_name, c.format, c.year = s.id, name, "tpb", y
        c.number, c.number_value = (str(n), float(n)) if n else (None, None)
    db.flush()
    from app.services.library import cleanup_empty_series

    cleanup_empty_series(db)  # the series the import made for the files
    db.flush()
    return s


def test_year_hint():
    hint = series_rules.year_hint
    assert hint(2012, [(3.0, 2018), (4.0, 2018)]) == {"from": 2018, "to": 2018, "year": 2018}
    assert hint(2012, [(3.0, 2018), (4.0, 2012)]) is None  # a comic of the year
    assert hint(2012, [(2.0, 2013), (3.0, 2015)]) is None  # v01 left: within the slack
    assert hint(2012, [(2.0, 2015)]) is None and hint(2012, [(2.0, 2016)])["year"] == 2016
    assert hint(2016, [(1.0, 2012), (2.0, 2014)]) == {"from": 2012, "to": 2014, "year": 2012}  # after every comic
    assert hint(2016, [(1.0, 2012), (2.0, 2018)]) is None  # inside the comics' years: a run may start mid-way
    assert hint(2012, [(5.0, 2019), (2.0, 2020), (None, 2017)])["year"] == 2020  # the earliest number
    assert hint(2012, [(None, 2019), (None, 2018)])["year"] == 2018  # no number: the first comic
    assert hint(2012, [(1.0, None)]) is None and hint(None, [(1.0, 2018)]) is None


def test_the_hint_never_changes_a_year_and_the_owner_sets_it(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.main import app
    from tests.test_delete_tag import H, _client

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    with session_scope() as db:
        hunter = _series(db, libs, "hunterhint@2012", "Hunterhint", 2012, "rule", [(3, 2018), (4, 2018)])
        merged = _series(db, libs, "mergedhint@2012", "Mergedhint", 2012, None, [(3, 2018)])
        merged.name_locked, merged.name_locked_by = True, "merge"
        dated = _series(db, libs, "datedhint@2012", "Datedhint", 2012, "owner", [(3, 2018)])
        linked = _series(db, libs, "linkedhint", "Linkedhint", 2012, None, [(3, 2018)])
        linked.cv_volume_id = 555001  # ComicVine's start year, reprints dated later: on purpose
        db.commit()
        ids = hunter.id, merged.id, dated.id, linked.id
    admin = _client(app, "yearhint-admin", admin=True)
    try:
        got = admin.get(f"/api/series/{ids[0]}", headers=H).json()
        assert got["year"] == 2012 and got["year_hint"] == {"from": 2018, "to": 2018, "year": 2018, "hidden": False}
        assert [admin.get(f"/api/series/{i}", headers=H).json()["year_hint"]["hidden"] for i in ids[1:]] == [True, True, True]
        # an accept into the rule's run changes no year (0.46 before the decision rewrote it)
        with session_scope() as db:
            comic = import_file(db, make_cbz(libs / "Dump" / "Hunterhint v05 (2018).cbz"))
            comic.series_name, comic.format, comic.number, comic.number_value = "Hunterhint", "tpb", "5", 5.0
            comic.year = 2018
            item = organizer.propose(db, comic)
            item.library_id, item.series, item.format, item.year, item.number = _lib(db).id, "Hunterhint", "tpb", 2018, "5"
            db.commit()
            monkeypatch.setattr(organizer, "accept_target", lambda *a, **k: ("own_year", 2012))
            organizer.apply_item(db, item)
            db.commit()
            assert db.get(Comic, comic.id).series_id == ids[0] and db.get(Series, ids[0]).year == 2012
            assert db.scalar(select(OrganizeItem.status).where(OrganizeItem.id == item.id)) == "applied"
        res = admin.patch(f"/api/series/{ids[0]}", json={"year": 2018}, headers=H)  # "Set start year to 2018"
        assert res.status_code == 200, res.text
        got = admin.get(f"/api/series/{ids[0]}", headers=H).json()
        assert got["year"] == 2018 and got["year_locked_by"] == "owner" and got["year_hint"] is None
        with session_scope() as db:
            assert db.get(Series, ids[0]).key == "hunterhint@2012"  # keys never change
        assert admin.patch(f"/api/series/{ids[0]}", json={"year": 0}, headers=H).status_code == 400
    finally:
        admin.__exit__(None, None, None)


def test_two_series_shown_under_one_name_and_year_carry_same_label(libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        a = _series(db, libs, "hunterlabel@2018", "Hunterlabel", 2018, "rule", [(3, 2018)])
        c = _series(db, libs, "hunterlabel@2017", "Hunterlabel", 2017, None, [(1, 2017)])
        b = _series(db, libs, "hunterlabel@2018-2", "Hunterlabel", 2018, None, [(1, 2018)])
        db.commit()
        ids, lib_id = (a.id, b.id, c.id), a.library_id
    admin = _client(app, "label-admin", admin=True)
    try:
        listed = {s["id"]: s for s in admin.get(f"/api/series?library_id={lib_id}&q=Hunterlabel", headers=H).json()}
        assert listed[ids[0]]["same_label"] and listed[ids[1]]["same_label"] and not listed[ids[2]]["same_label"]
        assert admin.get(f"/api/series/{ids[0]}", headers=H).json()["same_label"]
        assert not admin.get(f"/api/series/{ids[2]}", headers=H).json()["same_label"]
    finally:
        admin.__exit__(None, None, None)
