"""Rules of manga series: one numbering whatever the years, chapters next to volumes, nothing to look up inside a
volume, and titles that say nothing but the number (also for comics). Invented names only."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import jobs, migrations
from app.db import get_engine, session_scope
from app.models import Comic, Library, OrganizeItem, Series, User
from app.services import organizer, run_check, scanner
from app.services.comicvine import CvMetadata
from app.services.coverage import series_coverage
from app.services.library import apply_cv, assign_series, save_sidecar, settle_collected
from app.services.missing import missing_numbers
from app.services.releases import compare, owned_numbers
from app.services.volume_words import repeats_number
from tests.test_number_range import _clean, c, make, manga_library, scan  # noqa: F401 (autouse fixture)
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


def _volume(n, i, last=None):
    return c(n, "manga", last=last, id=i)


# --- chapters next to volumes -----------------------------------------------------------------------------------

def _missing(comics):
    return [n["n"] for n in series_coverage("Silver Fox Diary", comics)["numbers"] if n["status"] == "missing"]


def test_chapters_inside_owned_volumes_are_not_missing():
    volumes = [_volume(n, n) for n in (1, 2, 3)]
    chapters = [c(n, id=100 + n) for n in (27, 28, 30)]
    assert _missing(volumes + chapters) == ["29"]  # not 1 to 26: the volumes hold them
    assert _missing(chapters) == [str(n) for n in range(1, 27)] + ["29"]  # chapters only: they start at 1
    assert _missing(volumes) == []
    # the volumes' own gaps are another list, by the same rule as before
    series = SimpleNamespace(name="Silver Fox Diary", library=SimpleNamespace(kind="manga"), cv_volume_id=None,
                             cv_issue_count=None)
    assert [m["number"] for m in missing_numbers(series, [_volume(1, 1), _volume(3, 3), *chapters])] == ["2", "29"]


def test_a_comic_with_collected_editions_still_starts_at_1():
    tpbs = [c(n, "tpb", id=n) for n in (1, 2)]
    assert _missing([*tpbs, c(3, id=10), c(5, id=11)]) == ["1", "2", "4"]


def test_new_volumes_are_compared_with_volumes_only():
    issues = [{"issue_number": str(n), "store_date": "2020-01-01"} for n in range(1, 25)]
    owned = [*(_volume(n, n) for n in range(1, 22)), *(c(n, id=n) for n in range(200, 225)), c(3, "omnibus", id=900)]
    numbers = owned_numbers(owned, manga=True)
    assert numbers == set(map(float, range(1, 22)))
    new, _ = compare(issues, numbers, "2024-01-01")
    assert [i["number"] for i in new] == ["22", "23", "24"]
    # only chapters, or only omnibuses: they are what there is to compare
    assert owned_numbers([c(7, id=1), c(8, id=2)], manga=True) == {7, 8}
    assert owned_numbers([c(1, "omnibus", id=1)], manga=True) == {1}
    # comics as before: issues, never the TPBs
    assert owned_numbers([c(7, id=1), c(1, "tpb", id=2)], manga=False) == {7}


def test_the_finish_shelf_does_not_compare_chapters_with_volumes(libs):  # noqa: F811
    from app.api.library import finish_shelf

    with session_scope() as db:
        chapters = [scan(db, libs, f"Mrshelf Fox Ch. {n:03d}.cbz") for n in (1, 2, 3)]
        volumes = [scan(db, libs, f"Mrshelfb Fox v{n:02d}.cbz", 100) for n in (1, 2)] \
            + [scan(db, libs, f"Mrshelfb Fox Ch. {n:03d}.cbz") for n in (20, 21, 23)]
        db.flush()
        for comic in (chapters[0], volumes[0]):
            db.get(Series, comic.series_id).cv_issue_count = 3  # ComicVine: three volumes
        db.flush()
        user = db.scalar(select(User))
        shelf = {i["name"]: i for i in finish_shelf(db, user, limit=100)}
        assert "Mrshelf Fox" not in shelf  # three chapters are no complete series of three volumes
        assert shelf["Mrshelfb Fox"]["missing"] == ["22"]


# --- the AI run check ----------------------------------------------------------------------------------------------

def _frame(kind, *specs):
    kinds = {1: kind}
    members = [(OrganizeItem(library_id=1, number=str(n), year=year, format=fmt),
                Comic(series_name="Silver Fox Diary", creators_json=json.dumps({"writer": [writer]}), special=False))
               for n, year, fmt, writer in specs]
    return run_check.frame_info(members, kinds)["reasons"]


def test_a_long_manga_is_not_asked_about():
    long_run = [(n, 1990 + n, "manga", "A. Example" if n < 12 else "B. Sample") for n in range(1, 25)]
    assert _frame("manga", *long_run) == []
    # the same volumes as comics: the years and the writers are a reason
    assert {"spread", "writers"} <= set(_frame("comic", *[(n, y, "tpb", w) for n, y, _, w in long_run]))


def test_a_real_doubt_about_a_manga_is_still_asked():
    specs = [(1, 2023, "manga", "A. Example"), (2, 2005, "manga", "B. Sample"), (3, 2006, "manga", "B. Sample")]
    reasons = _frame("manga", *specs)
    assert "order" in reasons and "spread" in reasons  # next to another reason they are told too


# --- one series whatever the years ------------------------------------------------------------------------------

def _file(db, root, name, year, pages=100, cv=None):
    """A file that came through the Dump, dated and matched as given."""
    comic = import_file(db, make(root / "Dump" / name, pages))
    comic.year, comic.cv_volume_id = year, cv
    item = organizer.propose(db, comic)
    organizer.update_item(db, item, {"library_id": manga_library(db, root).id, "year": year}, propagate=False)
    organizer.apply_item(db, item)
    return comic


def test_chapters_and_reprints_join_the_only_series(libs):  # noqa: F811
    with session_scope() as db:
        volumes = [_file(db, libs, f"Mrrun Fox v{n:02d}.cbz", year) for n, year in ((1, 2012), (2, 2013), (3, 2013))]
        chapter = _file(db, libs, "Mrrun Fox Ch. 097.cbz", 2024, 20)
        reprint = _file(db, libs, "Mrrun Fox v01 (New Edition).cbz", 2025)
        assert len({x.series_id for x in (*volumes, chapter, reprint)}) == 1


def test_two_works_of_one_title_stay_two(libs):  # noqa: F811
    with session_scope() as db:
        lib = manga_library(db, libs)
        first = _file(db, libs, "Mrtwo Fox v01.cbz", 1998, cv=901)
        db.get(Series, first.series_id).cv_volume_id = 901
        other = _file(db, libs, "Mrtwo Fox v01 (Group).cbz", 2019, cv=902)
        assert other.series_id != first.series_id
        same = _file(db, libs, "Mrtwo Fox v02.cbz", 1999, cv=901)
        assert same.series_id == first.series_id
        # nothing moves on a later look
        for comic in (first, other, same):
            before = comic.series_id
            assign_series(db, comic, lib)
            assert comic.series_id == before


# --- lists of collected issues --------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind, fmt, before, after", [
    ("comic", "tpb", "na", "pending"), ("comic", "issue", "pending", "na"), ("comic", "tpb", "failed", "failed"),
    ("comic", "tpb", "found", "found"), ("comic", "issue", "manual", "manual"),
    ("manga", "manga", "failed", "na"), ("manga", "omnibus", "pending", "na"), ("manga", "omnibus", "na", "na"),
    ("manga", "omnibus", "manual", "manual"), ("artbook", "book", "failed", "na"), ("book", "book", "pending", "na")])
def test_what_waits_for_a_list_of_issues(kind, fmt, before, after):
    comic = Comic(format=fmt, collected_status=before)
    settle_collected(comic, SimpleNamespace(kind=kind))
    assert comic.collected_status == after


def test_a_manga_volume_of_the_dump_is_not_searched(libs):  # noqa: F811
    with session_scope() as db:
        manga = manga_library(db, libs)
        comic = import_file(db, make(libs / "Dump" / "Mrcoll Fox v01.cbz", 120))
        item = organizer.propose(db, comic)
        organizer.update_item(db, item, {"library_id": manga.id}, propagate=False)
        comic.format, comic.collected_status = "tpb", "pending"
        db.flush()
        assert not jobs._kind_known(db, comic, "off")
        comics = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        item.library_id = comics.id
        db.flush()
        assert jobs._kind_known(db, comic, "off")
        item.library_id = manga.id
        comic.collected_status = "failed"  # looked at while it could have been a comic
        organizer.apply_item(db, item)
        assert comic.format == "manga" and comic.collected_status == "na"


def test_stored_failures_of_manga_go(libs):  # noqa: F811
    with session_scope() as db:
        a, b, waiting = (scan(db, libs, f"Mrfail Fox v0{n}.cbz", 100) for n in (1, 2, 3))
        a.collected_status, b.collected_status, waiting.collected_status = "failed", "failed", "pending"
        b.locked_fields_json = json.dumps(["collected"])
        waiting.format = "omnibus"
        db.flush()
        assert waiting.id not in set(db.scalars(jobs.collected_query().with_only_columns(Comic.id)))
        ids = [a.id, b.id, waiting.id]
    migrations.run(get_engine())
    migrations.run(get_engine())
    with session_scope() as db:
        assert [db.get(Comic, i).collected_status for i in ids] == ["na", "failed", "na"]


# --- titles that only repeat the number ----------------------------------------------------------------------------

@pytest.mark.parametrize("title, number, series, repeats", [
    ("v01", "1", None, True), ("v. 1", "1", None, True), ("Vol. 4", "4", None, True), ("Volume 4 ", "4", None, True),
    ("#12", "12", None, True), ("Issue 12", "12", None, True), ("Chapter 7", "7", None, True), ("7", "7", None, True),
    ("第02巻", "2", None, True), ("Tome 5", "5", None, True), ("Volume 4.5", "4.5", None, True),
    ("Silver Fox, Vol. 4", "4", "Silver Fox", True), ("Silver Fox (Vol. 04)", "4", "silver fox", True),
    ("銀のきつね 第2巻", "2", "銀のきつね", True), ("Silver Fox #12", "12", "Silver Fox", True),
    # a title
    ("Volume 2", "1", None, False), ("300", "1", None, False), ("Book One", "1", None, False),
    ("Volume One", "1", None, False), ("Vol. 4: The Return", "4", None, False), ("v01 - First Snow", "1", None, False),
    ("Vol. 1-3", "1", None, False), ("Silver Fox Returns 4", "4", "Silver Fox", False), ("Volume", "1", None, False),
    ("Catch 22", "22", None, False), ("Nov 5", "5", None, False), ("Silver Fox", "4", "Silver Fox", False),
    ("Vol. 4", None, None, False), ("", "4", None, False), (None, "4", None, False)])
def test_a_title_that_repeats_the_number(title, number, series, repeats):
    assert repeats_number(title, number, series) is repeats


def test_a_repeated_title_is_not_taken_from_a_file(libs):  # noqa: F811
    with session_scope() as db:
        info = "<Series>Mrtitle Fox</Series><Number>{0}</Number><Title>{1}</Title>"
        a = scan(db, libs, "Mrtitle Fox v04.cbz", 100, info.format(4, "Volume 4"))
        b = scan(db, libs, "Mrtitle Fox v05.cbz", 100, info.format(5, "First Snow"))
        d = scan(db, libs, "Mrtitle Fox v06.cbz", 100, info.format(6, "Volume 5"))
        assert [x.title for x in (a, b, d)] == [None, "First Snow", "Volume 5"]
        # read again: an empty title stays empty, one the library holds is not touched behind the user's back
        b.title = "Volume 5"
        save_sidecar(db, b)
        for comic in (a, b):
            path = Path(comic.path)
            scanner.process_file(db, comic.library, path, path.stat(), force=True)
        assert (a.title, b.title) == (None, "Volume 5")


def test_a_repeated_title_is_not_taken_from_comicvine(libs):  # noqa: F811
    with session_scope() as db:
        lib = manga_library(db, libs)
        a = scan(db, libs, "Mrcv Fox v04.cbz", 100)
        apply_cv(db, a, CvMetadata(cv_issue_id=1, cv_volume_id=77, series="Mrcv Fox", number="4", title="Volume 4"), lib)
        assert a.title is None
        apply_cv(db, a, CvMetadata(cv_issue_id=1, cv_volume_id=77, series="Mrcv Fox", number="4", title="First Snow"), lib)
        assert a.title == "First Snow"
        apply_cv(db, a, CvMetadata(cv_issue_id=1, cv_volume_id=77, series="Mrcv Fox", number="4", title="Vol. 4"), lib)
        assert a.title == "First Snow"  # what the file said is worth more than the number again
