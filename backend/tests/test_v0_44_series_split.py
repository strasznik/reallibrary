"""0.44: a library series whose collected editions mix several runs shows a hint and "Split by runs"
(preview, then apply): the same rule as the Dump (``library.volume_runs``). Pinned series are never split."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import library as library_api
from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import run_split
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

ADMIN = SimpleNamespace(username="owner", is_admin=True, id=1)


def _lib(db) -> Library:
    return db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))


def _series_with(db, name, issues, tpbs) -> Series:
    """A series as older versions left it: its issues and, put into it, TPBs of several runs."""
    lib = _lib(db)
    series = None
    for n, y in issues:
        comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {n:03d} ({y}).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(n), float(n)
        comic.year, comic.volume, comic.language = y, None, "en"
        assign_series(db, comic, lib)
        db.flush()
        series = comic.series
    for n, y, title in tpbs:
        comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} v{n:02d} - {title} ({y}).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "tpb", str(n), float(n)
        comic.year, comic.volume, comic.language, comic.title = y, None, "en", title
        if series is None:
            assign_series(db, comic, lib)
            db.flush()
            series = comic.series
        comic.series_id = series.id  # as an older version filed it
        db.flush()
    return series


def test_a_mixed_series_is_split_by_runs_and_its_issues_stay(libs):  # noqa: F811
    with session_scope() as db:
        s = _series_with(db, "Xlib", [(1, 1991), (2, 1991)],
                         [(1, 2002, "First Light"), (2, 2003, "Last Ember"), (1, 2009, "Wings"),
                          (2, 2009, "Cold Echoes")])
        sid = s.id
        p = run_split.plan(db, s)
        assert p["mixed"] and [g["year"] for g in p["groups"]] == [2002, 2009]
        assert not any(g["stays"] for g in p["groups"])  # the series holds the 1991 issues: both runs move
        assert library_api.get_series(sid, db=db, user=ADMIN)["mixed_runs"] is True
        db.commit()
    with session_scope() as db:
        out = library_api.series_run_split(sid, db=db, user=ADMIN)
        assert sorted(x["year"] for x in out["series"]) == [2002, 2009]
    with session_scope() as db:
        lib = _lib(db)
        keys = {x.key: x for x in db.scalars(select(Series).where(Series.library_id == lib.id,
                                                                  Series.key.like("xlib%")))}
        assert set(keys) == {"xlib", "xlib@2002", "xlib@2009"} and keys["xlib@2009"].year_locked
        assert {c.format for c in db.scalars(select(Comic).where(Comic.series_id == sid))} == {"issue"}
        assert not run_split.plan(db, db.get(Series, sid))["mixed"]


def test_a_tpb_only_series_keeps_its_first_run(libs):  # noqa: F811
    with session_scope() as db:
        s = _series_with(db, "Ylib", [], [(1, 2002, "First"), (2, 2003, "Second"), (1, 2014, "Again")])
        p = run_split.plan(db, s)
        assert [(g["year"], g["stays"]) for g in p["groups"]] == [(2002, True), (2014, False)]


def test_one_run_and_pinned_series_are_not_split(libs):  # noqa: F811
    with session_scope() as db:
        nick = _series_with(db, "Zlib Classic", [], [(1, 2012, "A"), (2, 2015, "B")])
        assert not run_split.plan(db, nick)["mixed"]
        pinned = _series_with(db, "Wlib", [(1, 1991)], [(1, 2002, "A"), (1, 2009, "B")])
        assert run_split.plan(db, pinned)["mixed"]
        pinned.name_locked = True  # renamed or merged into by a user
        p = run_split.plan(db, pinned)
        assert p["pinned"] and not p["mixed"]
        with pytest.raises(ValueError):
            run_split.apply(db, pinned)
        pinned.name_locked, pinned.year_locked = False, True  # a start year set by a user
        assert run_split.plan(db, pinned)["pinned"]
        sid = pinned.id
        db.commit()
    with session_scope() as db:
        with pytest.raises(HTTPException):
            library_api.series_run_split(sid, db=db, user=ADMIN)


def _issues(db, series_name, specs, special=False, into=None):
    """Library single issues put into the series ``series_name`` (as older versions filed them): (number, year,
    cv volume)."""
    lib = _lib(db)
    target = into
    out = []
    for n, y, cv in specs:
        tag = "sp" if special else "is"
        comic = import_file(db, make_cbz(Path(lib.path) / series_name / tag / f"{series_name} {n:03d} ({y}).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = series_name, "issue", str(n), float(n)
        comic.year, comic.volume, comic.language, comic.cv_volume_id, comic.special = y, None, "en", cv, special
        db.flush()
        if target is None:
            assign_series(db, comic, lib)
            db.flush()
            target = comic.series
        comic.series_id = target.id
        db.flush()
        out.append(comic)
    return target, out


def test_issues_of_1991_and_2019_split_into_two_series(libs):  # noqa: F811
    """Issues of a 2019 run filed next to a long run that started in 1991."""
    from app.models import ReadProgress, User

    with session_scope() as db:
        s, old = _issues(db, "Ivx", [(n, 1991 + (n - 1) // 12, None) for n in range(1, 41)])
        _, new = _issues(db, "Ivx", into=s, specs=[(n, 2019 + (n - 1) // 12, None) for n in range(4, 9)]
                         + [(n, 2020 + (n - 2) // 12, None) for n in range(2, 4)] + [(n, 2021, None) for n in (14, 15)])
        _, (late_special, old_special) = _issues(db, "Ivx", [(1, 2020, None), (1, 1993, None)], special=True, into=s)
        user = db.scalar(select(User))
        db.add(ReadProgress(user_id=user.id, comic_id=new[0].id, page=1))
        db.flush()
        p = run_split.plan(db, s)
        issues = [g for g in p["groups"] if g["kind"] == "issues"]
        assert [(g["year"], g["stays"], g["count"]) for g in issues] == [(1991, True, 40), (2019, False, 9)]
        assert issues[1]["numbers"] == "2–15" and issues[1]["specials"][0]["id"] == late_special.id
        sid, new_ids, old_ids = s.id, {c.id for c in new}, {c.id for c in old}
        db.commit()
    with session_scope() as db:
        library_api.series_run_split(sid, db=db, user=ADMIN)
    with session_scope() as db:
        target = db.scalar(select(Series).where(Series.key == "ivx@2019"))
        assert target is not None and target.year == 2019 and target.year_locked
        moved = set(db.scalars(select(Comic.id).where(Comic.series_id == target.id)))
        assert moved == new_ids | {late_special.id}
        stayed = set(db.scalars(select(Comic.id).where(Comic.series_id == sid)))
        assert old_ids | {old_special.id} <= stayed and not stayed & new_ids
        assert db.scalar(select(ReadProgress).where(ReadProgress.comic_id == new[0].id)) is not None


def test_a_long_run_with_a_gap_stays_one_series(libs):  # noqa: F811
    with session_scope() as db:
        s, _ = _issues(db, "Ivgap", [(n, 1991 + n // 12, None) for n in range(1, 30)]
                       + [(n, 2005 + (n - 30) // 12, None) for n in range(30, 50)])  # a 6-year gap, no #1 again
        assert not run_split.plan(db, s)["mixed"]


def test_an_issue_of_another_comicvine_volume_moves(libs, monkeypatch):  # noqa: F811
    from app.services import comicvine

    monkeypatch.setattr(comicvine, "cached_volume_start_year", lambda db, vid: 2018 if vid == 9002 else 1991)
    with session_scope() as db:
        s, _ = _issues(db, "Ivcv", [(n, 1991, 9001) for n in range(1, 6)])
        s.cv_volume_id = 9001
        _, (other,) = _issues(db, "Ivcv", [(6, 1991, 9002)], into=s)  # its number and year fit, its volume does not
        p = run_split.plan(db, s)
        moving = [g for g in p["groups"] if not g["stays"]]
        assert len(moving) == 1 and moving[0]["comic_ids"] == [other.id]
        assert moving[0]["cv_volume_id"] == 9002 and moving[0]["year"] == 2018
        run_split.apply(db, s)
        moved_to = db.get(Series, other.series_id)
        assert moved_to.key == "ivcv@2018" and moved_to.cv_volume_id == 9002


def test_pinned_series_issues_are_untouched(libs):  # noqa: F811
    with session_scope() as db:
        s, _ = _issues(db, "Ivpin", [(1, 1991, None), (2, 1991, None), (1, 2019, None), (2, 2019, None)])
        assert run_split.plan(db, s)["mixed"]
        s.name_locked = True
        assert not run_split.plan(db, s)["mixed"]
        with pytest.raises(ValueError):
            run_split.apply(db, s)


def test_one_issue_dated_a_year_apart_is_no_new_run(libs):  # noqa: F811
    """#4 dated 2019 and #4 dated 2020 in one run are one issue twice, not two runs."""
    with session_scope() as db:
        s, _ = _issues(db, "Ivdup", [(n, 1991, None) for n in range(1, 10)])
        _issues(db, "Ivdup", [(4, 2019, None), (5, 2019, None), (4, 2020, None), (6, 2020, None)], into=s)
        moving = [g for g in run_split.plan(db, s)["groups"] if not g["stays"]]
        assert [(g["year"], g["count"]) for g in moving] == [(2019, 4)]
