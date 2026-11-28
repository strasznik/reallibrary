"""0.44: a "Start year" on a Dump frame. A start year set by a user of a run is a boundary: it splits
the frame, and the accept files the files into the library run of that start year or a new ``key@year`` series
whose year nothing moves later (``Series.year_locked``)."""

from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import manage
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import organizer
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _lib(db) -> Library:
    return db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))


def _setup(db, libs, name):  # noqa: F811
    """The library run "<name> (1991)" (#1-3) and a Dump frame of 2019 issues #1-4 without a ComicInfo volume."""
    lib = _lib(db)
    for n in (1, 2, 3):
        comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {n:03d} (1991).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(n), float(n)
        comic.year, comic.volume, comic.language = 1991, None, "en"
        assign_series(db, comic, lib)
        db.flush()
    old = db.scalar(select(Series).where(Series.library_id == lib.id, Series.name == name))
    dump = []
    for n in (11, 12, 13, 14):  # numbers the 1991 run does not hold yet: the old rules would join it
        comic = import_file(db, make_cbz(libs / "Dump" / f"{name} {n:03d} (2019).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(n), float(n)
        comic.year, comic.volume, comic.language = 2019, None, "en"
        dump.append(comic)
    items = [organizer.propose(db, c) for c in dump]
    db.flush()
    return lib, old, dump, items


def _groups(db, comics):
    rows = [(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)), c) for c in comics]
    return organizer.dump_group_keys(db, rows)


def test_an_owner_start_year_splits_the_frame_and_empty_keeps_todays_behaviour(libs):  # noqa: F811
    with session_scope() as db:
        _, old, dump, items = _setup(db, libs, "Stya")
        g = _groups(db, dump)
        assert len(set(g.values())) == 1 and organizer.run_label(g[dump[0].id]) == f"run{old.id}"  # today's
        for it in items[:2]:
            organizer.update_item(db, it, {"run_year": 2019}, propagate=False)
        assert "run_year" in items[0].edited_json
        g = _groups(db, dump)
        assert g[dump[0].id] == g[dump[1].id] != g[dump[2].id] == g[dump[3].id]
        assert organizer.run_label(g[dump[0].id]) == "y2019"
        entry = manage._item_dict(items[0], dump[0], db, g[dump[0].id])
        assert entry["existing_series"] is None and entry["new_run_year"] == 2019 and entry["run_year"] == 2019
        other = manage._item_dict(items[2], dump[2], db, g[dump[2].id])
        assert other["existing_series"]["id"] == old.id and other["run_year_hint"] == 1991
        for it in items[:2]:  # emptied: automatic again
            organizer.update_item(db, it, {"run_year": None}, propagate=False)
        assert "run_year" not in items[0].edited_json
        assert len(set(_groups(db, dump).values())) == 1


def test_accept_with_a_new_start_year_makes_its_own_series(libs):  # noqa: F811
    with session_scope() as db:
        _, old, dump, items = _setup(db, libs, "Styb")
        for it in items:
            organizer.update_item(db, it, {"run_year": 2019}, propagate=False)
        ids, old_id, old_count = [it.id for it in items], old.id, len(old.comics) if hasattr(old, "comics") else 3
    for item_id in ids:
        with session_scope() as db:
            organizer.apply_item(db, db.get(OrganizeItem, item_id))
    with session_scope() as db:
        new = db.scalar(select(Series).where(Series.key == "styb@2019"))
        assert new is not None and new.year == 2019 and new.year_locked
        assert len(list(db.scalars(select(Comic).where(Comic.series_id == new.id)))) == 4
        assert len(list(db.scalars(select(Comic).where(Comic.series_id == old_id)))) == old_count
        assert db.get(Series, old_id).year == 1991 and not db.get(Series, old_id).year_locked


def test_accept_with_the_old_start_year_joins_it(libs):  # noqa: F811
    with session_scope() as db:
        _, old, dump, items = _setup(db, libs, "Styc")
        organizer.update_item(db, items[0], {"run_year": 1991}, propagate=False)
        assert organizer.run_label(_groups(db, dump)[dump[0].id]) == f"run{old.id}"
        item_id, old_id = items[0].id, old.id
    with session_scope() as db:
        organizer.apply_item(db, db.get(OrganizeItem, item_id))
        comic = db.get(OrganizeItem, item_id).comic
        assert comic.series_id == old_id and db.get(Series, old_id).year == 1991


def test_comicvine_does_not_move_an_owner_start_year(libs, monkeypatch):  # noqa: F811
    from app.services import comicvine

    with session_scope() as db:
        _, old, dump, items = _setup(db, libs, "Styd")
        organizer.update_item(db, items[0], {"run_year": 2019}, propagate=False)
        item_id = items[0].id
    with session_scope() as db:
        organizer.apply_item(db, db.get(OrganizeItem, item_id))
    monkeypatch.setattr(comicvine, "cached_volume_start_year", lambda db, vid: 1991)
    with session_scope() as db:
        comic = db.get(OrganizeItem, item_id).comic
        series_id = comic.series_id
        comic.cv_volume_id = 4242  # a later match to the 1991 ComicVine volume
        assign_series(db, comic, comic.library)
        db.flush()
        series = db.get(Series, series_id)
        assert comic.series_id == series_id and series.year == 2019  # stays, and the year stays


def test_the_start_year_is_validated():
    assert manage._clean_changes({"run_year": None}) == {"run_year": None}
    assert manage._clean_changes({"run_year": 2019}) == {"run_year": 2019}
    assert manage._clean_changes({"run_year": date.today().year + 1})
    for bad in (1929, date.today().year + 2, 19, True):
        with pytest.raises(HTTPException):
            manage._clean_changes({"run_year": bad})


def test_a_merge_keeps_the_targets_start_year(libs):  # noqa: F811
    from app.services.series_merge import merge

    with session_scope() as db:
        lib = _lib(db)
        a = Series(library_id=lib.id, key="stye", name="Stye", year=2019)
        b = Series(library_id=lib.id, key="stye@1991", name="Stye", year=1991)
        db.add_all([a, b])
        db.flush()
        comic = import_file(db, make_cbz(Path(lib.path) / "Stye" / "Stye 001 (1991).cbz"))
        comic.series_id = b.id
        db.flush()
        merge(db, b, a, by="test")
        assert a.year == 2019


def test_an_old_file_never_joins_a_newer_run(libs):  # noqa: F811
    """A 1992 annual must never join a 2019 run (as an issue of the name, or a special)."""
    with session_scope() as db:
        lib = _lib(db)

        def add(name, number, year, fmt="issue", special=False):
            comic = import_file(db, make_cbz(Path(lib.path) / "Styf" / name))
            comic.series_name, comic.format, comic.number, comic.number_value = "Styf", fmt, number, float(number)
            comic.year, comic.volume, comic.language, comic.special = year, None, "en", special
            assign_series(db, comic, lib)
            db.flush()
            return comic

        new = [add(f"Styf {n:03d} (2019).cbz", str(n), 2019) for n in (1, 2, 3)]
        assert db.get(Series, new[0].series_id).year == 2019
        annual = add("Styf Annual 001 (1992).cbz", "1", 1992, fmt="one_shot")
        special = add("Styf Holiday Special 001 (1992).cbz", "1", 1992, special=True)
        issue = add("Styf 050 (1992).cbz", "50", 1992)
        for comic in (annual, special, issue):
            assert comic.series_id != new[0].series_id
        assert db.get(Series, issue.series_id).year == 1992
        assert add("Styf 004 (2018).cbz", "4", 2018).series_id == new[0].series_id  # within EARLY_SLACK


def test_dump_issues_of_an_older_run_are_not_put_into_a_newer_one(libs):  # noqa: F811
    """A name with three runs: 2019 issues with ComicInfo volume 2018 and 2014 issues #8-15 knowing only their year,
    both next to the 1991 run that already holds #8-15 from 1992: three frames, never the 2014 issues in the
    2018 run (the old fallback put a file without an earlier run into the first run)."""
    with session_scope() as db:
        lib = _lib(db)
        for n, y in ((8, 1992), (9, 1992), (12, 1992), (15, 1992)):
            comic = import_file(db, make_cbz(Path(lib.path) / "Styg" / f"Styg {n:03d} ({y}).cbz"))
            comic.series_name, comic.format, comic.number, comic.number_value = "Styg", "issue", str(n), float(n)
            comic.year, comic.volume, comic.language = y, None, "en"
            assign_series(db, comic, lib)
            db.flush()
        dump = []
        for n, y, volume in ((8, 2014, None), (9, 2014, None), (12, 2015, None), (15, 2015, None),
                             (1, 2019, 2018), (2, 2019, 2018)):
            comic = import_file(db, make_cbz(libs / "Dump" / f"Styg {n:03d} ({y}).cbz"))
            comic.series_name, comic.format, comic.number, comic.number_value = "Styg", "issue", str(n), float(n)
            comic.year, comic.volume, comic.language = y, volume, "en"
            dump.append(comic)
        for comic in dump:
            organizer.propose(db, comic)
        db.flush()
        g = _groups(db, dump)
        runs = [organizer.run_label(g[c.id]) for c in dump]
        assert runs == ["y2014"] * 4 + ["y2018"] * 2
