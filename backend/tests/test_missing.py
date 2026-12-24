"""Missing volumes on the series page: gaps in each numbering, ComicVine's count, long gaps as one range, the
main search engine."""

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.admin import put_settings
from app.api.library import finish_shelf, get_series, search_links
from app.db import session_scope
from app.models import User
from app.services.library import assign_series
from app.services.missing import MAX_SINGLE, missing_numbers
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _user(db) -> User:
    return db.scalar(select(User))


def _add(db, folder, name, number, fmt="tpb", cv_volume=None, year=2020):
    c = import_file(db, make_cbz(folder / name))
    c.format, c.number, c.number_value, c.cv_volume_id, c.year = fmt, str(number), float(number), cv_volume, year
    assign_series(db, c, c.library)
    db.flush()
    return c


def test_gaps_between_owned_volumes(libs):  # noqa: F811
    folder = libs / "Comics" / "Gaps"
    with session_scope() as db:
        v1 = _add(db, folder, "Gappy Saga v01 (2020).cbz", 1)
        _add(db, folder, "Gappy Saga v07 (2021).cbz", 7)
        _add(db, folder, "Gappy Saga v07.5 (2021).cbz", 7.5)  # a .5 special is no gap source
        out = missing_numbers(v1.series, list(db.scalars(select(type(v1)).where(type(v1).series_id == v1.series_id))))
    assert [m["number"] for m in out] == ["2", "3", "4", "5", "6"]
    assert out[0]["label"] == "Vol. 2" and out[0]["query"] == "Gappy Saga Vol. 2" and out[0]["source"] == "gap"


def test_each_format_and_run_counts_on_its_own(libs):  # noqa: F811
    folder = libs / "Comics" / "Runs"
    with session_scope() as db:
        a = _add(db, folder, "Two Runs 001 (1963).cbz", 1, fmt="issue", cv_volume=11, year=1963)
        _add(db, folder, "Two Runs 003 (1963).cbz", 3, fmt="issue", cv_volume=11, year=1963)
        _add(db, folder, "Two Runs 002 (2018).cbz", 2, fmt="issue", cv_volume=22, year=2018)
        # 1.3: an edition without evidence of its run joins the latest run begun by its year: the 1963 one here
        _add(db, folder, "Two Runs Omnibus v02 (1970).cbz", 2, fmt="omnibus", year=1970)
        db.flush()
        out = get_series(a.series_id, db, _user(db))
        missing = {(m["format"], m["run"], m["number"]) for m in out["missing"]}
        assert ("issue", "11", "2") in missing and ("omnibus", "None", "1") in missing
        assert next(c["run"] for c in out["comics"] if c["number"] == "1") == "11"  # placeholders find their run
        omni = next(m for m in out["missing"] if m["format"] == "omnibus")
        assert omni["query"] == "Two Runs Omnibus Vol. 1"
        # two runs in one list (the app usually splits them into series of their own): counted apart
        comics = list(db.scalars(select(type(a)).where(type(a).file_name.like("Two Runs 00%"))))
        both = {(m["run"], m["number"]) for m in missing_numbers(a.series, comics) if m["format"] == "issue"}
        assert both == {("11", "2"), ("22", "1")}


def test_comicvine_count_adds_the_volumes_after_the_last_one(libs):  # noqa: F811
    folder = libs / "Comics" / "CvTail"
    with session_scope() as db:
        c = _add(db, folder, "Tail Saga v01 (2020).cbz", 1, cv_volume=77)
        _add(db, folder, "Tail Saga v03 (2020).cbz", 3, cv_volume=77)
        c.series.cv_volume_id, c.series.cv_issue_count = 77, 5
        db.flush()
        out = get_series(c.series_id, db, _user(db))["missing"]
    assert [(m["number"], m["source"]) for m in out] == [("2", "gap"), ("4", "comicvine"), ("5", "comicvine")]


def test_a_long_gap_is_one_range(libs):  # noqa: F811
    folder = libs / "Comics" / "Long"
    with session_scope() as db:
        c = _add(db, folder, "Lengthy Gap Run 001 (1963).cbz", 1, fmt="issue")
        _add(db, folder, "Lengthy Gap Run 300 (1990).cbz", 300, fmt="issue")
        out = get_series(c.series_id, db, _user(db))["missing"]
    assert len(out) == 1 and out[0]["source"] == "range"
    assert (out[0]["first"], out[0]["last"], out[0]["count"]) == (2, 299, 298) and 298 > MAX_SINGLE
    assert out[0]["label"] == "#2–299" and out[0]["query"] == "Lengthy Gap Run"


def test_main_search_link_is_flagged_and_checked():
    with session_scope() as db:
        user = _user(db)
        links = [{"name": "ComicVine", "url": "https://cv.example/?q={query}", "kind": "comic"},
                 {"name": "Shop", "url": "https://shop.example/s?q={query}", "kind": "all"}]
        put_settings({"search_links": links, "main_search_link": "Shop"}, db, user)
        out = search_links(db, user)
        assert [l["main"] for l in out] == [False, True]
        with pytest.raises(HTTPException):
            put_settings({"main_search_link": "Nowhere"}, db, user)
        put_settings({"main_search_link": ""}, db, user)  # back to "the first that fits"
        assert not any(l["main"] for l in search_links(db, user))


def test_chapters_after_volumes_start_at_the_first_chapter_owned(libs):  # noqa: F811
    folder = libs / "Comics" / "Chapters"
    with session_scope() as db:
        v1 = _add(db, folder, "Chapter Saga v01 (2020).cbz", 1)
        _add(db, folder, "Chapter Saga v02 (2020).cbz", 2)
        _add(db, folder, "Chapter Saga 097 (2021).cbz", 97, fmt="issue")
        _add(db, folder, "Chapter Saga 099 (2021).cbz", 99, fmt="issue")
        comics = list(db.scalars(select(type(v1)).where(type(v1).series_id == v1.series_id)))
        out = missing_numbers(v1.series, comics)
    assert [(m["format"], m["number"]) for m in out] == [("issue", "98")]  # no "#1-96": those are in the volumes


def test_a_number_no_series_counts_up_to_leaves_no_gap(libs):  # noqa: F811
    """A day or an event as the number ("#20230115", "#1000000"): the page and Home name the real gap only."""
    folder = libs / "Comics" / "Huge"
    with session_scope() as db:
        c = _add(db, folder, "Example Daily #1 (2023).cbz", 1, fmt="issue")
        _add(db, folder, "Example Daily #3 (2023).cbz", 3, fmt="issue")
        big = import_file(db, make_cbz(folder / "Example Daily #20230115 (2023).cbz"))
        assert big.number == "20230115" and big.series_id == c.series_id
        page = get_series(c.series_id, db, _user(db))
        assert [m["number"] for m in page["missing"]] == ["2"]
        assert [n["n"] for n in page["coverage"]["numbers"]] == ["1", "2", "3", "20230115"]
        shelf = {s["id"]: s for s in finish_shelf(db, _user(db), limit=500)}
        assert (shelf[c.series_id]["status"], shelf[c.series_id]["missing"]) == ("one_gap", ["2"])
