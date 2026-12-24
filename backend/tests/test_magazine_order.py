"""A magazine's numbering (services/magazine_order.py): the order of its issues, the next one, the gaps, the coverage map and
the versions of one issue, for magazines that count on for ever and for those that start again every year or volume.
Invented series; the last part goes through the pages (the series page, the Dump)."""

import random

import pytest

from app.api import manage
from app.api.common import next_to_read, series_order
from app.db import session_scope
from app.models import KIND_MAGAZINE, Comic, Library, OrganizeItem, ReadProgress, Series
from app.services import magazine_order, quality
from app.services.coverage import series_coverage
from app.services.filename_parser import series_key
from app.services.missing import missing_numbers
from app.services.replace import replacement_check
from tests.test_duplicates_bulk import H, _client
from tests.test_magazine_scan import _made_in
from tests.test_magazines import _dump, _mag_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

MAGS = Library(id=1, name="Zz", path="/zz", kind=KIND_MAGAZINE)
SERIES = Series(id=1, name="Example World", key="example world")
SERIES.library = MAGS


def issue(i, number, year=None, month=None, volume=None, *, language="en", special=False, title=None, pages=100):
    c = Comic(id=i, number=number, year=year, month=month, volume=volume, language=language, format="issue", title=title,
              file_name=f"{i:04d}.pdf", path=f"/zz/{i:04d}.pdf", special=special, page_count=pages, file_size=10 ** 7,
              series_name="Example World", locked_fields_json="[]", number_value=None)
    c.library = MAGS
    return c


def series(*rows):
    return [issue(i, *row) for i, row in enumerate(rows, 1)]


MONTHS = range(1, 13)
COLLECTIONS = {  # name: (the issues in their true order, the gaps between owned issues)
    "monthly, numbered by the month": (series(*((str(m), y, m) for y in (2012, 2013, 2014) for m in MONTHS)), []),
    "with a double summer issue": (
        series(*(("7-8" if m == 7 else str(m), y, m) for y in (2012, 2013) for m in MONTHS if m != 8)), []),
    "counting on, with a double issue": (
        series(*(("511-512" if n == 511 else str(n), 2023 + (n > 510), None) for n in range(505, 517) if n != 512)), []),
    "a dated weekly": (series(*((f"2024-{m:02d}-{d:02d}", 2024, m) for m in (3, 4) for d in (2, 9, 16, 23))), []),
    "a weekly numbered 1 to 52": (
        series(*((str(n), y, min(12, 1 + (n - 1) // 4)) for y in (2022, 2023) for n in range(1, 53))), []),
    "a number within a volume": (series(*((str(n), None, None, v) for v in range(2, 12) for n in range(1, 5))), []),
    "a volume that begins in September": (
        series(*((str(n), 2010 + v + (n > 4), (n + 7) % 12 + 1, v) for v in (1, 2) for n in range(1, 13))), []),
    "counting on from the first issue": (
        series(*((str(n), 2020 + (n - 1) // 12, (n - 1) % 12 + 1) for n in range(1, 41))), []),
    "counting on, with years a cover date off": (
        series(*((str(n), 2020 + (n - 1) // 12 + (n % 5 == 0), None) for n in range(1, 41))), []),
    "by year with a gap": (
        series(*((str(m), 2012, m) for m in MONTHS), *((str(m), 2013, m) for m in (1, 2, 3, 7, 8, 9, 10, 12))),
        [(2013, 4), (2013, 5), (2013, 6), (2013, 11)]),
    "a few issues of a monthly": (
        series(("6", 2012, 6), ("9", 2012, 9), ("3", 2013, 3)), [(2012, 7), (2012, 8)]),
    "counting on, some known by their date only": (
        series(*((None if n in (5, 6, 7) else str(n), 2020 + (n - 1) // 12, (n - 1) % 12 + 1) for n in range(1, 25))),
        [(None, 5), (None, 6), (None, 7)]),
}


@pytest.mark.parametrize("name", COLLECTIONS)
def test_order_gaps_and_versions(name):
    issues, gaps = COLLECTIONS[name]
    shuffled = random.Random(4).sample(issues, len(issues))
    assert [c.id for c in series_order(shuffled)] == [c.id for c in issues]
    missing = missing_numbers(SERIES, shuffled)
    assert [(m["run_year"], int(m["number"])) for m in missing] == gaps
    coverage = series_coverage("Example World", shuffled, magazine=True)
    assert coverage["stats"]["missing"] == len(gaps) and coverage["stats"]["repeated"] == 0
    assert quality.mark_versions(shuffled, magazine_order.version_key(shuffled)) == {}


@pytest.mark.parametrize("name", COLLECTIONS)
def test_next_is_the_issue_after_the_last_one_read(name):
    issues, _ = COLLECTIONS[name]
    ordered = series_order(list(reversed(issues)))
    for done, after in zip(issues, issues[1:]):
        read = {done.id: ReadProgress(user_id=1, comic_id=done.id, completed=True, page=1)}
        assert next_to_read(ordered, read).id == after.id


def test_specials_come_after_the_issues():
    issues = series(("1", 2012, 1), ("2", 2012, 2), ("1", 2013, 1), ("2", 2013, 2))
    late, early = issue(8, None, 2014, special=True), issue(9, None, 2011, special=True)
    assert [c.id for c in series_order([late, early, *issues])] == [1, 2, 3, 4, 9, 8]


def test_the_place_of_a_gap_is_told_by_its_year_or_volume():
    by_year = missing_numbers(SERIES, series(("1", 2012, 1), ("3", 2012, 3), ("2", 2013, 2), ("1", 2013, 1)))
    assert [(m["label"], m["run_year"], m["query"]) for m in by_year] == [("#2", 2012, "Example World #2 2012")]
    runs = {c.id: str(magazine_order.run_of(c, "y")) for c in series(("1", 2012, 1))}
    assert by_year[0]["run"] == runs[1]
    by_volume = missing_numbers(SERIES, series(("1", 1985, None, 3), ("3", 1985, None, 3), ("1", 1986, None, 4), ("2", 1986, None, 4)))
    assert [(m["label"], m["run_year"]) for m in by_volume] == [("Vol. 3 #2", None)]
    # a long gap is one placeholder; the map starts at the first issue here, never at #1
    long = missing_numbers(SERIES, series(("249", 2020, 1), ("300", 2024, 4)))
    assert [(m["label"], m["count"], m["source"]) for m in long] == [("#250–299", 50, "range")]


def test_the_coverage_map_of_a_magazine_numbered_by_year():
    coverage = series_coverage("Example World", series(("1", 2012, 1), ("3", 2012, 3), ("1", 2013, 1), ("2", 2013, 2)), magazine=True)
    assert [(n["n"], n["status"]) for n in coverage["numbers"]] == [
        ("2012 #1", "issue"), ("2012 #2", "missing"), ("2012 #3", "issue"), ("2013 #1", "issue"), ("2013 #2", "issue")]


def test_versions_of_one_issue():
    def lower(*rows):
        issues = list(rows)
        marks = quality.mark_versions(issues, magazine_order.version_key(issues))
        return sorted(cid for cid, m in marks.items() if m["lower_quality"])

    assert lower(issue(1, "5", 2012, 5, pages=100), issue(2, "5", 2012, 5, pages=60)) == [2]
    assert lower(issue(1, "7-8", 2012, 7, pages=100), issue(2, "007-008", 2012, 7, pages=60)) == [2]
    assert lower(issue(1, "2024-03-16", 2024, 3, pages=100), issue(2, "2024-03-16", 2024, 3, pages=60)) == [2]
    assert lower(issue(1, None, 2024, 3, pages=100), issue(2, None, 2024, 3, pages=60)) == [2]  # both only dated
    assert lower(issue(1, "505", 2023, pages=100), issue(2, "505", None, pages=60)) == [2]
    # another month's, another year's, another language's, or no way to tell
    assert not lower(issue(1, None, 2024, 3), issue(2, None, 2024, 4, pages=60))
    assert not lower(issue(1, None, 2024), issue(2, None, 2024, pages=60))
    assert not lower(issue(1, "5", 2012), issue(2, "5", 2013, pages=60), issue(3, "6", 2012), issue(4, "6", 2013))
    assert not lower(issue(1, "5", 2012), issue(2, "5", 2012, language="pl", pages=60))
    # specials: by their topic
    assert lower(issue(1, None, 2024, special=True, title="Trains"), issue(2, None, 2024, special=True, title="trains", pages=60)) == [2]
    assert not lower(issue(1, None, 2024, special=True), issue(2, None, 2024, special=True, pages=60))


def test_an_issue_read_in_one_language_is_read():
    issues = series(("1", 2012, 1), ("2", 2012, 2), ("1", 2013, 1), ("2", 2013, 2))
    other = issue(9, "2", 2012, 2, language="pl")
    ordered = series_order([*issues, other])
    read = {i: ReadProgress(user_id=1, comic_id=i, completed=True, page=1) for i in (1, 2)}
    assert next_to_read(ordered, read).id == 3  # neither the copy of #2/2012 nor "#1 is read already"


@pytest.mark.parametrize("number, expected", [
    ("7", (7, 7)), ("007", (7, 7)), ("7-8", (7, 8)), ("007-008", (7, 8)), ("12a", (12, 12)), ("8-7", (8, 8)), ("0", (0, 0)),
    ("2024-03-16", None), ("", None), (None, None), ("abc", None), ("7.5", None),
])
def test_the_numbers_of_an_issue(number, expected):
    assert magazine_order.numbers_of(number) == expected


def test_a_long_series_is_ordered_quickly():
    import time

    issues = series(*((str(n), y, None) for y in range(1950, 2024) for n in range(1, 53)))
    started = time.perf_counter()
    assert magazine_order.numbering(issues) == magazine_order.YEAR and len(magazine_order.order(issues)) == len(issues)
    assert time.perf_counter() - started < 2


# --- the pages ------------------------------------------------------------------------------------------------------

def _filed(db, lib, name: str, *issues) -> Series:
    """A series of the Magazines library with (number, year, month) issues."""
    row = Series(library_id=lib.id, name=name, key=series_key(name))
    db.add(row)
    db.flush()
    for number, year, month in issues:
        file = f"{name} {number} ({year or 'no year'}).pdf"
        db.add(Comic(library_id=lib.id, series_id=row.id, series_name=name, number=number, year=year, month=month,
                     number_value=float(number) if (number or "").isdecimal() else None, format="issue", file_name=file,
                     file_ext=".pdf", file_mtime=0,
                     path=f"{lib.path}/{name}/{file}", page_count=100, file_size=10 ** 7, special=False))
    db.flush()
    return row


def test_the_series_page_of_a_magazine_numbered_by_year(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        sid = _filed(db, _mag_lib(db, libs), "Zz Order World", ("2", 2013, 2), ("1", 2012, 1), ("4", 2012, 4),
                     ("1", 2013, 1), ("2", 2012, 2)).id
    client = _client(app, "magorder-admin", admin=True)
    try:
        page = client.get(f"/api/series/{sid}", headers=H).json()
        assert [(c["number"], c["year"]) for c in page["comics"]] == [
            ("1", 2012), ("2", 2012), ("4", 2012), ("1", 2013), ("2", 2013)]
        assert not any(c.get("lower_quality") for c in page["comics"])
        runs = {c["year"]: c["run"] for c in page["comics"]}
        assert runs[2012] != runs[2013] and [(m["number"], m["run"]) for m in page["missing"]] == [("3", runs[2012])]
        card = next(s for s in client.get("/api/series", headers=H).json() if s["id"] == sid)
        assert card["name"] == "Zz Order World"
    finally:
        client.__exit__(None, None, None)


def test_a_number_without_a_year_replaces_nothing_in_a_magazine_numbered_by_year(libs):  # noqa: F811
    with session_scope() as db:
        lib = _mag_lib(db, libs)
        _filed(db, lib, "Zz Yearly World", ("1", 2012, 1), ("5", 2012, 5), ("1", 2013, 1), ("5", 2013, 5))
        _filed(db, lib, "Zz Running World", ("504", 2023, None), ("505", 2023, None), ("506", 2024, None))
        folder = libs / "Dump" / "Magazines"
        bare, item = _dump(db, _made_in(folder / "Zz Yearly World 5.pdf", 2024, 31))
        assert (item.series, item.number, item.year) == ("Zz Yearly World", "5", None)
        twin, others = replacement_check(db, bare, item=item)
        assert twin is None and sorted(c.year for c in others) == [2012, 2013]
        dated, item = _dump(db, _made_in(folder / "Zz Yearly World 5 2013.pdf", 2024, 32))
        assert replacement_check(db, dated, item=item)[0].year == 2013
        running, item = _dump(db, _made_in(folder / "Zz Running World 505.pdf", 2024, 33))
        assert replacement_check(db, running, item=item)[0].number == "505"


def test_the_versions_of_a_magazines_frame_in_the_dump():
    """The proposals say which issue a file is: a dated weekly and a double issue are no versions of another one."""
    files = [issue(1, "2024-03-16", 2024, 3, pages=100), issue(2, "2024-03-23", 2024, 3, pages=60),
             issue(3, "7-8", 2024, 7, pages=100), issue(4, None, 2024, 7, pages=60), issue(5, "5", 2023, pages=100),
             issue(6, "5", 2024, pages=60), issue(7, "4", 2023), issue(8, "4", 2024)]
    items = {c.id: OrganizeItem(comic_id=c.id, series="Example World", number=c.number, year=c.year, format="issue")
             for c in files}
    items[4].number = "7-8"  # corrected on the card
    entries = [{"comic": {"id": c.id}, "group": "frame", "magazine": {"hint": False}} for c in files]
    manage._mark_best_versions(entries, files, items)
    assert [e["comic"]["id"] for e in entries if e.get("lower_quality")] == [4]


def test_a_long_gap_of_a_magazine_is_one_entry():
    from types import SimpleNamespace

    issues = [SimpleNamespace(id=i, number=str(n), year=2020 + i, month=1, volume=None, special=False, language=None,
                              format="book", file_name=f"{n}.pdf", cv_volume_id=None)
              for i, n in enumerate((1, 40000, 40002))]
    cov = series_coverage("Example Daily", issues, magazine=True)
    assert [(e["n"], e.get("count", 1)) for e in cov["numbers"]] == [("1", 1), ("2–39999", 39998), ("40000", 1),
                                                                    ("40001", 1), ("40002", 1)]
    assert cov["stats"]["missing"] == 39999 and (cov["min"], cov["max"]) == ("1", "40002")
    out = magazine_order.missing("Example Daily", issues)
    assert [(m["first"], m["last"], m["count"]) for m in out] == [(2, 40001, 39999)]
