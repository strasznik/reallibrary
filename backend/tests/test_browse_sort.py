"""Orders of the Covers layout and the search results (services/browse_sort.py): by run start with each run kept
together in number order, by the item's own release year, by relevance; items without a year last; ties broken by
the id so paging never repeats a card. Database only."""

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import browse_sort
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

NAME = "Quillfeather"


@pytest.fixture
def shelfful(libs):  # noqa: F811
    """Two runs of one name (1980 and 2011), a spin-off run (2005), a run without a year and a related title."""
    folder = libs / "Comics" / "Browse sort"
    with session_scope() as db:
        if db.scalar(select(Comic.id).where(Comic.series_name == NAME)) is not None:
            return
        lib = db.scalar(select(Library).where(Library.name == "Comics"))

        def run(name, year):
            s = Series(library_id=lib.id, key=f"{name.lower()}@{year}", name=name, year=year)
            db.add(s)
            db.flush()
            return s

        old, new = run(NAME, 1980), run(NAME, 2011)
        spin, undated = run(f"{NAME}: Ember", 2005), run(f"{NAME} Tales", None)
        other = run(f"The {NAME} Affair", 1999)

        def add(series, fname, fmt, number, year, month=None, title=None):
            c = import_file(db, make_cbz(folder / fname))
            c.series_id, c.series_name, c.format, c.title = series.id, series.name, fmt, title
            c.number, c.number_value = (str(number), float(number)) if number is not None else (None, None)
            c.year, c.month = year, month
            db.flush()

        add(old, "QF 1980 002.cbz", "issue", 2, 1980, 6)
        add(old, "QF 1980 001.cbz", "issue", 1, 1980, 3)
        add(old, "QF 1980 v01.cbz", "tpb", 1, 1995)
        add(new, "QF 2011 001.cbz", "issue", 1, 2011)
        add(new, "QF 2011 v01.cbz", "tpb", 1, 2012)
        add(new, "QF 2011 omni.cbz", "omnibus", 1, 2020)
        add(spin, "QF Ember v01.cbz", "tpb", 1, 2006)
        add(undated, "QF Tales v01.cbz", "tpb", 1, None)
        add(other, "QF Affair 001.cbz", "issue", 1, 1999, title=f"{NAME} returns")


def _list(client, **params):
    res = client.get("/api/comics", params={"q": NAME, "limit": 100, **params}, headers=H)
    assert res.status_code == 200, res.text
    return res.json()["items"]


def _runs(client, items):
    return [(c["series_name"], c["year"], c["format"], c["number"]) for c in items]


def test_run_start_keeps_each_run_together_in_number_order(shelfful):
    from app.main import app

    client = _admin_client(app)
    rows = _runs(client, _list(client, sort="year_asc"))
    assert rows[:3] == [(NAME, 1980, "issue", "1"), (NAME, 1995, "tpb", "1"), (NAME, 1980, "issue", "2")]
    assert [r[0] for r in rows[3:]] == [f"The {NAME} Affair", f"{NAME}: Ember", NAME, NAME, NAME, f"{NAME} Tales"]
    newest = _runs(client, _list(client, sort="year_desc"))
    assert newest[0][:2] == (NAME, 2011) and newest[-1][0] == f"{NAME} Tales"  # no year: last both ways
    assert [r[2] for r in newest[:3]] == ["issue", "tpb", "omnibus"]  # number 1 of the 2011 run, by format


def test_the_series_order_never_mixes_two_runs_of_one_name(shelfful):
    from app.main import app

    rows = [r for r in _runs(None, _list(_admin_client(app), sort="series")) if r[0] == NAME]
    assert [r[1] for r in rows] == [1980, 1995, 1980, 2011, 2012, 2020]  # the 1980 run's #1, v01, #2, then the 2011 run


def test_release_year_orders_the_items_themselves(shelfful):
    from app.main import app

    client = _admin_client(app)
    tpbs = _list(client, sort="release_asc", format="tpb,omnibus")
    assert [c["year"] for c in tpbs] == [1995, 2006, 2012, 2020, None]
    assert [c["year"] for c in _list(client, sort="release_desc", format="tpb,omnibus")] == [2020, 2012, 2006, 1995,
                                                                                              None]
    issues = _list(client, sort="release_asc", format="issue")
    assert [(c["year"], c["number"]) for c in issues] == [(1980, "1"), (1980, "2"), (1999, "1"), (2011, "1")]  # month


def test_relevance_puts_the_series_of_that_name_first(shelfful):
    from app.main import app

    client = _admin_client(app)
    rows = _runs(client, _list(client, sort="relevance"))
    names = [r[0] for r in rows]
    assert names[:6] == [NAME] * 6 and rows[0][1] == 1980  # the exact name, oldest run first
    # longer names that begin with it (a leading "The" does not count), the oldest first, no year last
    assert names[6:] == [f"The {NAME} Affair", f"{NAME}: Ember", f"{NAME} Tales"]


def test_paging_over_ties_never_repeats_a_card(shelfful):
    from app.main import app

    client = _admin_client(app)
    for sort in browse_sort.COMIC_SORTS:
        whole = [c["id"] for c in _list(client, sort=sort)]
        paged = []
        for offset in range(0, len(whole), 2):
            paged += [c["id"] for c in _list(client, sort=sort, offset=offset, limit=2)]
        assert paged == whole, sort


def test_series_results_sort_by_run_start(shelfful):
    from app.main import app

    client = _admin_client(app)

    def names(sort):
        res = client.get("/api/series", params={"q": NAME, "sort": sort}, headers=H)
        assert res.status_code == 200
        return [(s["name"], s["year"]) for s in res.json()]

    assert names("year_asc") == [(NAME, 1980), (f"The {NAME} Affair", 1999), (f"{NAME}: Ember", 2005), (NAME, 2011),
                                 (f"{NAME} Tales", None)]
    assert names("release_desc") == [(NAME, 2011), (f"{NAME}: Ember", 2005), (f"The {NAME} Affair", 1999),
                                     (NAME, 1980), (f"{NAME} Tales", None)]
    assert names("relevance")[:2] == [(NAME, 1980), (NAME, 2011)]
    assert names("relevance")[2:] == [(f"The {NAME} Affair", 1999), (f"{NAME}: Ember", 2005), (f"{NAME} Tales", None)]


def test_relevance_without_a_search_is_the_series_order(shelfful):
    from app.main import app

    client = _admin_client(app)
    assert [str(t) for t in browse_sort.comic_order("relevance")] == [str(t) for t in browse_sort.comic_order("series")]
    for path in ("/api/comics", "/api/series"):
        rows = [client.get(path, params={"q": "  ", "sort": sort}, headers=H).json() for sort in ("relevance", "name")]
        assert rows[0] == rows[1]
