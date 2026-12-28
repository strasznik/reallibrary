"""When the stories in a comic were first published (services/story_dates.py): from the user, a single issue's own date,
the dated issues an edition collects, the AI; never from the year an edition was printed. Made-up titles only."""

import json

import pytest

from app.db import session_scope
from app.models import Comic, Library, Series, StoryDate
from app.services import story_dates
from app.services.filename_parser import series_key
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


class Shelf:
    """Rows of a library of their own, without files."""

    def __init__(self, db, name="Story dates", *, lib=None, n=0):
        """``lib``: a library made before, with ``n`` comics at most."""
        self.db, self.n = db, n
        self.lib = lib or Library(name=name, path=f"/nowhere/{name}", kind="comic")
        db.add(self.lib)
        db.flush()

    def series(self, name, *, start=None, source=None, **more):
        self.n += 1
        key = series_key(name) + (f"@{self.n}" if start else "")
        s = Series(library_id=self.lib.id, name=name, key=key, run_start=start, run_source=source, **more)
        self.db.add(s)
        self.db.flush()
        return s

    def comic(self, series, number=None, year=None, month=None, *, fmt="issue", by=(), holds=None, **more):
        """``holds``: [(title, run year, first, last)] of a collected edition."""
        self.n += 1
        c = Comic(library_id=self.lib.id, path=f"{self.lib.path}/{self.n}.cbz", file_name=f"{self.n}.cbz", file_ext="cbz",
                  series_id=series.id, series_name=series.name, format=fmt, year=year, month=month,
                  creators_json=json.dumps({"writer": list(by)} if by else {}), **more)
        if number is not None:
            c.number, c.number_value = str(number), float(number)
        if holds:
            c.collected_json = json.dumps([{"title": t, "year": y, "start": str(a), "end": str(b),
                                            "label": f"{t} #{a}-{b}"} for t, y, a, b in holds])
        self.db.add(c)
        self.db.flush()
        return c

    def run(self, series, first, last, year, *, by=("Ann Writer",), month=1):
        """Monthly issues from ``month`` of ``year`` on."""
        out = {}
        for i, n in enumerate(range(first, last + 1)):
            at = year * 12 + month - 1 + i
            out[n] = self.comic(series, n, at // 12, at % 12 + 1, by=by)
        return out

    def facts(self, *comics):
        self.db.flush()
        found, _ = story_dates.facts(self.db, story_dates.rows(self.db, [c.id for c in comics]), [self.lib.id])
        got = [found[c.id] for c in comics]
        return got[0] if len(got) == 1 else got


@pytest.fixture()
def shelf(libs):  # noqa: F811
    with session_scope() as db:
        made = Shelf(db)
        yield made
        db.rollback()


def _dates(facts):
    return facts.first, facts.last, facts.source


def test_a_single_issue_has_its_own_date(shelf):
    s = shelf.series("Lantern Zed")
    with_month, year_only, none = shelf.comic(s, 5, 1998, 4), shelf.comic(s, 40, 2003), shelf.comic(s, 90)
    a, b, c = shelf.facts(with_month, year_only, none)
    assert _dates(a) == ((1998, 4), (1998, 4), "issue")
    assert _dates(b) == ((2003, None), (2003, None), "issue")
    assert _dates(c) == (None, None, None)


def test_an_issue_without_a_date_between_dated_ones(shelf):
    s = shelf.series("Lantern Zed")
    shelf.run(s, 1, 4, 1998)
    shelf.run(s, 6, 9, 1998, month=6)
    assert _dates(shelf.facts(shelf.comic(s, 5))) == ((1998, None), (1998, None), "neighbours")


def test_issues_with_a_year_alone_keep_their_order(shelf):
    s = shelf.series("Lantern Zed")
    held = [shelf.comic(s, n, 1998, 11 if n == 3 else None) for n in range(1, 5)] + [shelf.comic(s, 5, 1999)]
    at = [f.at for f in shelf.facts(*held)]
    assert at == sorted(at) and len(set(at)) == 5


def test_an_edition_is_dated_by_the_issues_it_collects_never_by_its_own_year(shelf):
    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    shelf.run(issues, 1, 30, 1998)
    books = shelf.series("Lantern Zed: The Big Book")
    book = shelf.comic(books, 1, 2026, fmt="tpb", by=["Ann Writer"], holds=[("Lantern Zed", 1998, 13, 18)])
    assert _dates(shelf.facts(book)) == ((1999, 1), (1999, 6), "contents")
    unknown = shelf.comic(books, 2, 2026, fmt="tpb")
    assert shelf.facts(unknown).first is None


def test_the_year_in_a_label_says_which_run_not_when(shelf):
    """"(1998) #82-94" did not come out in 1998, and #20 of the 2011 run is no answer for #20 of the 1998 one."""
    old, new = (shelf.series("Lantern Zed", start=y, source="list") for y in (1998, 2011))
    shelf.run(new, 1, 24, 2011)
    books = shelf.series("Zed Library")
    far = shelf.comic(books, 1, 2015, fmt="tpb", holds=[("Lantern Zed", 1998, 82, 94)])
    twenty = shelf.comic(books, 2, 2015, fmt="tpb", holds=[("Lantern Zed", 1998, 20, 24)])
    newer = shelf.comic(books, 3, 2015, fmt="tpb", holds=[("Lantern Zed", 2011, 20, 24)])
    a, b, c = shelf.facts(far, twenty, newer)
    assert a.first is None and a.since == 1998 and b.first is None
    assert c.first == (2012, 8)
    shelf.run(old, 80, 100, 2005)
    assert _dates(shelf.facts(far)) == ((2005, 3), (2006, 3), "contents")


def test_the_first_issues_of_a_run_came_out_in_its_start_year(shelf):
    books = shelf.series("Zed Library")
    first = shelf.comic(books, 1, 2020, fmt="tpb", holds=[("Copper Moth", 1986, 1, 6)])
    later = shelf.comic(books, 2, 2020, fmt="tpb", holds=[("Copper Moth", 1986, 7, 12)])
    impossible = shelf.comic(books, 3, 1980, fmt="tpb", holds=[("Copper Moth", 1986, 1, 6)])
    a, b, c = shelf.facts(first, later, impossible)
    assert _dates(a) == ((1986, None), None, "contents")
    assert b.first is None and c.first is None


def test_a_list_without_a_year_means_the_books_own_run(shelf):
    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    shelf.run(issues, 70, 90, 2004)
    other = shelf.series("Lantern Zed", start=2011, source="comicvine")
    shelf.run(other, 1, 100, 2011)
    book = shelf.comic(issues, 3, 2026, fmt="tpb", holds=[("Lantern Zed", None, 76, 81)])
    assert shelf.facts(book).first == (2004, 7)


def test_a_title_without_a_year_that_fits_two_runs_needs_the_same_writer(shelf):
    old, new = (shelf.series("Lantern Zed", start=y, source="comicvine") for y in (1980, 2011))
    shelf.run(old, 1, 20, 1980, by=["Old Hand"])
    shelf.run(new, 1, 20, 2011, by=["Ann Writer"])
    books = shelf.series("Zed Library")
    holds = [("Lantern Zed", None, 8, 12)]
    hers = shelf.comic(books, 1, 2020, fmt="tpb", by=["A. Writer"], holds=holds)
    anyones = shelf.comic(books, 2, 2020, fmt="tpb", holds=holds)
    before = shelf.comic(books, 3, 1990, fmt="tpb", by=["Old Hand"], holds=holds)
    strangers = shelf.comic(books, 4, 2020, fmt="tpb", by=["Some Body"], holds=holds)
    a, b, c, d = shelf.facts(hers, anyones, before, strangers)
    assert a.first == (2011, 8) and c.first == (1980, 8)
    assert b.first is None and d.first is None


def test_issues_the_library_lacks_are_dated_by_the_ones_around_them(shelf):
    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    shelf.run(issues, 1, 10, 1998)
    shelf.run(issues, 21, 30, 1999, month=9)
    inside = shelf.comic(issues, 1, 2010, fmt="tpb", holds=[("Lantern Zed", 1998, 14, 18)])
    far = shelf.comic(issues, 2, 2010, fmt="tpb", holds=[("Lantern Zed", 1998, 60, 65)])
    a, b = shelf.facts(inside, far)
    assert _dates(a) == ((1999, None), (1999, None), "contents")
    assert b.first is None


def test_noise_in_a_list_is_not_believed(shelf):
    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    shelf.run(issues, 1, 30, 1998)
    scrap = shelf.comic(issues, 1, 2010, fmt="tpb", holds=[("but : LANTERN ZED", None, 24, 25)])
    junk = shelf.comic(issues, 2, 2010, fmt="tpb", holds=[("Zs", None, 10, 12)])
    long = shelf.comic(issues, 3, 2010, fmt="tpb", holds=[("Lantern Zed", 1998, 1, 900)])
    a, b, c = shelf.facts(scrap, junk, long)
    assert a.first == (1999, 12)
    assert b.first is None and c.first is None
    damaged = shelf.comic(issues, 4, 2010, fmt="tpb", collected_json='[{"title": 5, "start": "x"}, 3]')
    broken = shelf.comic(issues, 5, 2010, fmt="tpb", collected_json="{")
    assert [f.first for f in shelf.facts(damaged, broken)] == [None, None]


def test_a_first_appearance_at_the_back_does_not_date_the_book(shelf):
    issues = shelf.series("Lantern Zed", start=1960, source="comicvine")
    shelf.run(issues, 1, 5, 1960)
    shelf.run(issues, 200, 220, 1978)
    book = shelf.comic(issues, 1, 2010, fmt="omnibus", holds=[("Lantern Zed", 1960, 1, 1), ("Lantern Zed", 1960, 200, 210)])
    assert _dates(shelf.facts(book)) == ((1978, 1), (1978, 11), "contents")


def test_annuals_count_on_their_own(shelf):
    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    shelf.run(issues, 1, 5, 1998)
    shelf.comic(issues, 1, 2004, 8, fmt="annual")
    book = shelf.comic(issues, 1, 2010, fmt="tpb", holds=[("Lantern Zed Annual", None, 1, 1)])
    assert shelf.facts(book).first == (2004, 8)


def test_a_book_without_credits_has_the_writer_of_its_issues(shelf):
    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    shelf.run(issues, 1, 6, 1998, by=["Ann Writer"])
    shelf.run(issues, 7, 7, 1998, by=["Guest Hand"], month=7)
    book = shelf.comic(issues, 1, 2010, fmt="tpb", holds=[("Lantern Zed", 1998, 1, 7)])
    assert shelf.facts(book).writers == ("Ann Writer",)


def test_the_user_comes_first_and_the_ai_last(shelf):
    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    held = shelf.run(issues, 1, 12, 1998)
    book = shelf.comic(issues, 1, 2010, fmt="tpb", holds=[("Lantern Zed", 1998, 1, 6)])
    lost = shelf.comic(issues, 2, 2010, fmt="tpb")
    for c in (book, lost, held[3]):
        shelf.db.add(StoryDate(comic_id=c.id, source="ai", year=1950, writer="Machine"))
    a, b, c = shelf.facts(book, lost, held[3])
    assert (a.first, a.source) == ((1998, 1), "contents") and a.writers == ("Ann Writer",)
    assert _dates(b) == ((1950, None), (1950, None), "ai") and b.writers == ("Machine",)
    assert (c.first, c.source) == ((1998, 3), "issue")
    shelf.db.add(StoryDate(comic_id=book.id, source="user", year=1997, month=5, year_to=1999, writer="Real Hand"))
    shelf.db.add(StoryDate(comic_id=held[3].id, source="user", writer="Real Hand"))
    a, c = shelf.facts(book, held[3])
    assert _dates(a) == ((1997, 5), (1999, None), "user") and a.writers == ("Real Hand",)
    assert (c.first, c.source) == ((1998, 3), "issue") and c.writers == ("Real Hand",)


def test_an_estimate_where_little_room_is_left(shelf):
    """#44 of a run begun in 2018 was not out before late 2019, and a book printed in 2020 holds nothing newer."""
    books = shelf.series("Lantern Zed", start=2018, source="owner")
    holds = [("Lantern Zed", None, 44, 47)]
    soon, late = shelf.comic(books, 9, 2020, fmt="tpb", holds=holds), shelf.comic(books, 1, 2032, fmt="omnibus", holds=holds)
    named = shelf.comic(shelf.series("Zed Library"), 1, 2020, fmt="tpb", holds=[("Copper Moth", 2018, 44, 47)])
    no_year = shelf.comic(books, 3, None, fmt="tpb", holds=holds)
    a, b, c, d = shelf.facts(soon, late, named, no_year)
    assert a.source == "estimate" and a.first[0] in (2019, 2020) and a.first[1] is None
    assert c.source == "estimate" and b.first is None and d.first is None
    shelf.db.add(StoryDate(comic_id=soon.id, source="ai", year=2020, month=2))
    assert _dates(shelf.facts(soon)) == ((2020, 2), (2020, 2), "ai")


def test_an_estimate_between_dated_issues_far_apart(shelf):
    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    shelf.run(issues, 1, 6, 1998)
    shelf.comic(issues, 40, 2001, 6)
    book = shelf.comic(issues, 1, 2024, fmt="tpb", holds=[("Lantern Zed", 1998, 33, 38)])
    far = shelf.comic(issues, 1, 2024, fmt="tpb", holds=[("Lantern Zed", 1998, 14, 18)])
    a, b = shelf.facts(book, far)
    assert a.source == "estimate" and a.first[0] == 2000 and b.source == "estimate" and b.first[0] == 1999


def test_two_issues_of_one_number_years_apart_date_nothing(shelf):
    mixed = shelf.series("Lantern Zed")
    shelf.comic(mixed, 2, 1998, 2)
    shelf.comic(mixed, 2, 2011, 2)
    book = shelf.comic(mixed, 1, 2015, fmt="tpb", holds=[("Lantern Zed", None, 2, 2)])
    assert shelf.facts(book).first is None


def test_a_creative_run_of_two_volumes(shelf):
    s = shelf.series("Lantern Zed", creative_json=json.dumps({"volumes": [2011, 2014], "writer": "Ann Writer"}))
    for volume in (2011, 2014):
        for n in range(1, 11):
            shelf.comic(s, n, volume, n, volume=volume, by=["Ann Writer"])
    a, b = (shelf.comic(s, i, 2016, fmt="tpb", holds=[("Lantern Zed", y, 7, 10)]) for i, y in ((1, 2011), (2, 2014)))
    assert [f.first for f in shelf.facts(a, b)] == [(2011, 7), (2014, 7)]


def test_the_number_of_queries_does_not_grow(shelf):
    from sqlalchemy import event

    issues = shelf.series("Lantern Zed", start=1998, source="comicvine")
    comics = list(shelf.run(issues, 1, 60, 1998).values())
    for i in range(20):
        s = shelf.series(f"Zed Book {i}")
        comics.append(shelf.comic(s, 1, 2010, fmt="tpb", holds=[("Lantern Zed", 1998, i + 1, i + 5)]))
    asked = []
    event.listen(shelf.db.get_bind(), "before_cursor_execute", lambda *a: asked.append(a[2]))
    shelf.facts(*comics)
    many = len(asked)
    asked.clear()
    shelf.facts(comics[0], comics[-1])
    assert many == len(asked) <= 5


def _ai(shelf, comic, first, last):
    shelf.db.add(StoryDate(comic_id=comic.id, source="ai", year=first[0], month=first[1], year_to=last[0], month_to=last[1],
                           mark=story_dates.mark(comic), writer="Ann Writer"))


def test_an_ai_span_no_run_of_numbers_takes(shelf):
    s = shelf.series("Lantern Zed")
    wrong = shelf.comic(s, 2, 2022, fmt="omnibus", holds=[("Lantern Zed", None, 61, 81)])
    slow = shelf.comic(s, 3, 2022, fmt="omnibus", holds=[("Lantern Zed", None, 82, 90)])
    begins = shelf.comic(s, 4, 2022, fmt="omnibus", holds=[("Lantern Zed", None, 1, 12)])
    mixed = shelf.comic(s, 5, 2022, fmt="omnibus", holds=[("Lantern Zed", None, 54, 55), ("Lantern Zed", None, 160, 160)])
    _ai(shelf, wrong, (1991, 12), (2006, 3))
    _ai(shelf, slow, (2006, 4), (2008, 4))
    _ai(shelf, begins, (2005, 4), (2012, 6))
    _ai(shelf, mixed, (1968, 7), (1981, 1))
    got = shelf.facts(wrong, slow, begins, mixed)
    assert [(f.first, f.last) for f in got] == [((2004, None), (2006, 3)), ((2006, 4), (2008, 4)), ((2005, 4), (2012, 6)),
                                                ((1968, 7), (1981, 1))]
    assert got[0].source == "ai" and got[0].at == 2004 * 12 + 6


def test_an_ai_date_of_a_reprint_at_the_back(shelf):
    s = shelf.series("Lantern Zed")
    long = shelf.comic(s, 2, 2022, fmt="omnibus", holds=[("Lantern Zed", None, 61, 81), ("What If Zed Fell", None, 6, 8)])
    early = shelf.comic(s, 5, 2023, fmt="tpb", holds=[("Lantern Zed", 2018, 46, 62), ("Lantern Zed", None, 1, 1)])
    fits = shelf.comic(s, 6, 2023, fmt="tpb", holds=[("Lantern Zed", 2018, 46, 62), ("Lantern Zed", None, 1, 1)])
    _ai(shelf, long, (1991, 12), (2006, 3))
    _ai(shelf, early, (2018, 5), (2023, 8))
    later = shelf.comic(s, 7, 2009, fmt="tpb", holds=[("Lantern Zed", None, 185, 191), ("Lantern Zed", None, 219, 219)])
    _ai(shelf, fits, (2021, 11), (2023, 8))
    _ai(shelf, later, (1981, 8), (1985, 6))
    assert [f.first for f in shelf.facts(long, early, fits, later)] == [(2004, None), (2022, None), (2021, 11), (1981, 8)]


def test_a_stray_number_before_the_rest_does_not_date_the_book(shelf):
    s = shelf.series("Lantern Zed", start=2019, source="comicvine")
    shelf.run(s, 1, 30, 2019)
    stray = shelf.comic(s, 3, 2022, fmt="tpb", holds=[("Lantern Zed", None, 1, 1), ("Lantern Zed", None, 21, 30)])
    close = shelf.comic(s, 4, 2022, fmt="tpb", holds=[("Lantern Zed", None, 1, 1), ("Lantern Zed", None, 5, 9)])
    assert [f.first for f in shelf.facts(stray, close)] == [(2020, 9), (2019, 1)]


def test_a_sources_number_after_a_writers_name_is_not_part_of_it():
    assert story_dates.writers_of('{"writer": ["Ann Writer [40861]", "Ann Writer", "[12]"]}') == ("Ann Writer",)
