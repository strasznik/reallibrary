"""0.52: a single issue joins the TPB series of its run when that series took the first TPB's later release
year as its start (``library._collected_of_run``)."""

import json
from pathlib import Path

from app.db import session_scope
from app.models import CvCache, Series
from app.services.comicvine import volume_cache_key
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


def test_an_issue_joins_the_tpb_series_of_its_run(libs):  # noqa: F811
    """E.g. a TPB #4 of 2018 made the series (year 2018, no ComicVine link); issue #50
    of 2019, of the ComicVine volume that started in 2016, became "key@2016". It is one 2016-2019 run."""
    with session_scope() as db:
        lib = _comics_lib(db)
        tpb = import_file(db, make_cbz(Path(lib.path) / "Tpbrun" / "Tpbrun-Deadpool v04 (2018).cbz", pages=150))
        tpb.series_name, tpb.format, tpb.number, tpb.number_value, tpb.year = "Tpbrun/Deadpool", "tpb", "4", 4.0, 2018
        tpb.series_id = None
        assign_series(db, tpb, lib)
        db.flush()
        series = db.get(Series, tpb.series_id)
        assert series.year == 2018 and not series.cv_volume_id
        db.add(CvCache(key=volume_cache_key(987050), payload=json.dumps(
            {"id": 987050, "name": "Tpbrun/Deadpool", "start_year": "2016", "count_of_issues": 50})))
        issue = import_file(db, make_cbz(Path(lib.path) / "Tpbrun" / "Tpbrun-Deadpool 050 (2019).cbz"))
        issue.series_name, issue.format, issue.number, issue.number_value, issue.year = \
            "Tpbrun/Deadpool", "issue", "50", 50.0, 2019
        issue.cv_volume_id, issue.series_id = 987050, None
        assign_series(db, issue, lib)
        db.flush()
        assert issue.series_id == series.id
        assert series.cv_volume_id == 987050 and series.year == 2016  # the run's start, from ComicVine


def test_a_tpb_series_of_a_later_run_stays_apart(libs):  # noqa: F811
    """The other way round stays as it was: TPBs released after the issue (a later relaunch's) and a year-locked
    TPB run never take an issue of an older volume."""
    with session_scope() as db:
        lib = _comics_lib(db)
        tpb = import_file(db, make_cbz(Path(lib.path) / "Tpblater" / "Tpblater v01 (2024).cbz", pages=150))
        tpb.series_name, tpb.format, tpb.number, tpb.number_value, tpb.year = "Tpblater", "tpb", "1", 1.0, 2024
        tpb.series_id = None
        assign_series(db, tpb, lib)
        db.flush()
        db.add(CvCache(key=volume_cache_key(987051), payload=json.dumps(
            {"id": 987051, "name": "Tpblater", "start_year": "2016", "count_of_issues": 50})))
        issue = import_file(db, make_cbz(Path(lib.path) / "Tpblater" / "Tpblater 050 (2019).cbz"))
        issue.series_name, issue.format, issue.number, issue.number_value, issue.year = "Tpblater", "issue", "50", 50.0, 2019
        issue.cv_volume_id, issue.series_id = 987051, None
        assign_series(db, issue, lib)
        db.flush()
        assert issue.series_id != tpb.series_id


def _forget_scan_series(db):
    """The test sets the comic's values after the scan filed it: the series the scan made goes."""
    from app.services.library import cleanup_empty_series

    db.flush()
    cleanup_empty_series(db)


def _tpb(db, lib, folder, name, number, year, *, pinned=False):
    from app.services.library import lock

    comic = import_file(db, make_cbz(Path(lib.path) / folder / f"{name} v{number:02d} ({year}).cbz", pages=150))
    comic.series_name, comic.format, comic.number, comic.number_value = name, "tpb", str(number), float(number)
    comic.year, comic.volume, comic.cv_volume_id, comic.series_id = year, None, None, None
    lock(comic, "series_name")  # the series name was typed by hand
    _forget_scan_series(db)
    assign_series(db, comic, lib)
    db.flush()
    return comic


def _issue(db, lib, folder, name, number, year, volume):
    comic = import_file(db, make_cbz(Path(lib.path) / folder / f"{name} {number:03d} ({year}) (Digital).cbr"))
    comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", f"{number:03d}", float(number)
    comic.year, comic.volume, comic.cv_volume_id, comic.series_id = year, volume, None, None
    _forget_scan_series(db)
    assign_series(db, comic, lib)
    db.flush()
    return comic


def test_the_usual_shape_without_comicvine(libs):  # noqa: F811
    """The shape: a series (year 2018, no ComicVine link) holds TPB v04 (2018); issue 050 (2019) with
    ComicInfo Volume 2016 and no ComicVine link made "key@2016". The volume year is a trusted run start."""
    with session_scope() as db:
        lib = _comics_lib(db)
        tpb = _tpb(db, lib, "Twinshape", "Twinshape Deadpool", 4, 2018)
        series = db.get(Series, tpb.series_id)
        assert series.year == 2018 and series.cv_volume_id is None and not series.year_locked
        issue = _issue(db, lib, "Twinshape", "Twinshape Deadpool", 50, 2019, 2016)
        assert issue.series_id == series.id
        assert series.year == 2018  # the year is not moved by itself (series_rules.year_hint offers the fix)


def test_the_reverse_order_lands_the_tpb_in_the_run(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        issue = _issue(db, lib, "Revshape", "Revshape Deadpool", 50, 2019, 2016)
        run = db.get(Series, issue.series_id)
        assert run.year == 2016
        tpb = _tpb(db, lib, "Revshape", "Revshape Deadpool", 4, 2018)
        assert tpb.series_id == run.id


def test_two_issue_runs_never_join_and_pins_stay(libs):  # noqa: F811
    from app.models import LOCK_OWNER

    with session_scope() as db:
        lib = _comics_lib(db)
        older = _issue(db, lib, "Tworuns", "Tworuns", 10, 2018, 2018)
        newer = _issue(db, lib, "Tworuns", "Tworuns", 50, 2019, 2016)
        assert newer.series_id != older.series_id  # the 2018 series holds single issues: no join this way
        tpb = _tpb(db, lib, "Pinrun", "Pinrun", 4, 2018)
        pinned = db.get(Series, tpb.series_id)
        pinned.name_locked, pinned.name_locked_by = True, LOCK_OWNER
        db.flush()
        issue = _issue(db, lib, "Pinrun", "Pinrun", 50, 2019, 2016)
        assert issue.series_id != pinned.id  # the owner's renamed series is not joined by this rule
