"""File-name forms of scanned public-domain comics: a cover date written as yyyymm after the number, "#nn" for "no
number" with "(Publisher, Year)", and a year followed by source tags (a quality marker first, then a handle)."""

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library
from app.services import scanner
from app.services.filename_parser import parse_filename
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_trailing_year_month_after_the_number():
    p = parse_filename("Rocket_Mole_001_195211.cbr")
    assert (p.series, p.number, p.number_kind, p.year, p.month) == ("Rocket Mole", "1", "issue", 1952, 11)


@pytest.mark.parametrize("name, series, number, year, month", [
    ("Zz Planet 012 194812.cbz", "Zz Planet", "12", 1948, 12),
    ("Zz Planet 7 190501.cbz", "Zz Planet", "7", 1905, 1),
    # not a plausible date: the six digits stay where they were (no number taken from them)
    ("Zz Planet 012 194813.cbz", "Zz Planet 012 194813", None, None, None),
    ("Zz Planet 012 189912.cbz", "Zz Planet 012 189912", None, None, None),
    ("Zz Planet 012 299901.cbz", "Zz Planet 012 299901", None, None, None),
    # a year already in brackets: unchanged
    ("Zz Planet 012 195211 (1953).cbz", "Zz Planet 012 195211", None, 1953, None),
])
def test_year_month_only_when_plausible(name, series, number, year, month):
    p = parse_filename(name)
    assert (p.series, p.number, p.year, p.month) == (series, number, year, month)


def test_no_number_placeholder_with_publisher_and_year():
    p = parse_filename("Rocket to the Moon #nn (Avon, 1951).cbz")
    assert (p.series, p.number, p.number_kind, p.year, p.publisher) == ("Rocket to the Moon", None, "none", 1951, "Avon")
    assert p.tags == []


@pytest.mark.parametrize("name", ["Zz Rocket 88 #nn (Zz Press, 1950).cbz", "Zz Rocket 88 #NN (Zz Press, 1950).cbz",
                                  "Zz Rocket 88 #xx (Zz Press, 1950).cbz"])
def test_a_placeholder_keeps_the_number_of_the_name(name):
    p = parse_filename(name)
    assert (p.series, p.number, p.year, p.publisher) == ("Zz Rocket 88", None, 1950, "Zz Press")


@pytest.mark.parametrize("inner", ["Digital, 2019", "c2c, 1950", "of 6, 2019", "1951, 2"])
def test_no_publisher_from_markers(inner):
    assert parse_filename(f"Zz Hero 001 ({inner}).cbz").publisher is None


@pytest.mark.parametrize("inner, year, month, publisher", [
    ("November, 1951", 1951, 11, None),
    ("Nov., 1951", 1951, 11, None),
    ("listopad, 1990", 1990, 11, None),
    ("Summer, 1990", 1990, None, None),
    # an edition or a place is no publisher, its year stays the year
    ("Second Edition, 2010", 2010, None, None),
    ("Part One, 2010", 2010, None, None),
    ("Paris, 1968", 1968, None, None),
    # names stay publishers, on the shared list or not
    ("Fiction House, 1944", 1944, None, "Fiction House"),
    ("Zz Summer Press, 1944", 1944, None, "Zz Summer Press"),
    ("Zz Edition Comics, 1944", 1944, None, "Zz Edition Comics"),
])
def test_what_stands_before_the_year_in_brackets(inner, year, month, publisher):
    p = parse_filename(f"Zz Hero 001 ({inner}).cbz")
    assert (p.series, p.number, p.year, p.month, p.publisher) == ("Zz Hero", "1", year, month, publisher)


@pytest.mark.parametrize("name, publisher, tags", [
    ("Zz Hero 001 (Image) (2012) (Digital).cbz", "Image", []),
    ("[Viz] Zz Hero v01 (2012).cbz", "Viz", []),
    ("Zz Hero 001 (Dark Horse) (Marvel).cbz", "Dark Horse", ["Marvel"]),  # the first one named
    ("Zz Hero 001 (Mandragora) (2003) (PL).cbz", "Mandragora", []),
    # only a comics publisher of the shared list: other words, groups and book publishers in brackets are none
    ("Zz Hero 001 (Zz Studio) (2012).cbz", None, ["Zz Studio"]),
    ("Zz Hero 001 (Amber) (2012).cbz", None, ["Amber"]),
    ("Zz Hero 001 (2012) (Digital) (Zone-Empire).cbz", None, []),
    ("[Zz Image Group] Zz Hero 001 (2012).cbz", None, []),
])
def test_a_listed_publisher_in_brackets(name, publisher, tags):
    p = parse_filename(name)
    assert (p.series, p.number, p.publisher, p.tags) == ("Zz Hero", "1", publisher, tags)
    assert parse_filename(name, new_forms=False).publisher is None  # a file already read keeps its reading


def test_year_then_source_tags():
    p = parse_filename("Zz_Funny_Comics_035_1947_c2c_Zqscanner.cbz")
    assert (p.series, p.number, p.year, p.tags) == ("Zz Funny Comics", "35", 1947, [])


@pytest.mark.parametrize("name, series, number, year", [
    # without a known marker after the year nothing moves (a handle alone is not recognised)
    ("Zz Hero 035 1947 Zqhandle.cbz", "Zz Hero 035 1947 Zqhandle", None, None),
    ("Zz Hero 035 1947 c2c.cbz", "Zz Hero", "35", 1947),
    ("Zz Hero 035 1947 Upscaled Zqhandle.cbz", "Zz Hero", "35", 1947),
    ("Zz Hero 035 195003 c2c Zqhandle.cbz", "Zz Hero", "35", 1950),
])
def test_year_then_source_tags_only_after_a_known_marker(name, series, number, year):
    p = parse_filename(name)
    assert (p.series, p.number, p.year) == (series, number, year)


def test_a_dump_file_takes_the_month_and_the_publisher(libs):  # noqa: F811
    with session_scope() as db:
        war = import_file(db, make_cbz(libs / "Dump" / "Comics" / "Zz_War_Tales_001_195211.cbz"))
        assert (war.series_name, war.number, war.year, war.month) == ("Zz War Tales", "1", 1952, 11)
        moon = import_file(db, make_cbz(libs / "Dump" / "Comics" / "Zz Moon Trip #nn (Avon, 1951).cbz"))
        assert (moon.series_name, moon.number, moon.year, moon.publisher_name) == ("Zz Moon Trip", None, 1951, "Avon")
        db.rollback()


def test_a_library_file_already_read_keeps_its_old_reading(libs):  # noqa: F811
    # a rescan of a file that has a row reads it with the forms it came in with; a new file gets the new ones
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        path = make_cbz(libs / "Comics" / "Zz Old Press" / "Zz Old War" / "Zz_Old_War_002_195301.cbz")
        old = Comic(library_id=lib.id, path=str(path), file_name=path.name, file_ext=".cbz", file_size=1,
                    file_mtime=0.0, series_name="Zz Old War 002 195301")
        db.add(old)
        db.flush()
        again = scanner.process_file(db, lib, path, path.stat())
        assert (again.id, again.number, again.month) == (old.id, None, None)
        fresh_path = make_cbz(libs / "Comics" / "Zz Old Press" / "Zz Old War" / "Zz_Old_War_003_195302.cbz")
        fresh = scanner.process_file(db, lib, fresh_path, fresh_path.stat())
        assert (fresh.number, fresh.year, fresh.month) == ("3", 1953, 2)
        db.rollback()
