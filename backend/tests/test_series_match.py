"""The research prototype ``services/series_match.py``: a series is a run; join, start a run, or ask."""

from app.services import series_match as M
from app.services.series_match import Rec, SeriesView, decide


def issue(i, n, year, writer="a writer", name="Example Hero", **kw):
    return Rec(id=i, name=name, fmt="issue", number=float(n), year=year, writers=frozenset({writer}), **kw)


def book(i, name, number, year, first=None, last=None, *, fmt="tpb", writer="a writer", run_year=None, **kw):
    ranges = ()
    if first is not None:
        ranges = ({"title": "Example Hero", "start": str(first), "end": str(last), "year": run_year},)
    return Rec(id=i, name=name, fmt=fmt, number=float(number) if number is not None else None, year=year,
               writers=frozenset({writer}), ranges=ranges, **kw)


def run_series(sid, start, numbers, writer="a writer", *, exact=True, first_id=1000):
    members = [issue(first_id + sid * 100 + n, n, start + (n - 1) // 12, writer) for n in numbers]
    return SeriesView(id=sid, name="Example Hero", members=members, run=start, exact=exact)


CATALOGUE = {
    1: {"name": "Example Hero", "start_year": 1964, "count_of_issues": 380, "publisher": "Example Comics"},
    2: {"name": "Example Hero", "start_year": 2011, "count_of_issues": 36, "publisher": "Example Comics"},
    3: {"name": "Example Hero", "start_year": 2012, "count_of_issues": 2, "publisher": "Example Comics"},
    4: {"name": "Example Hero", "start_year": 2013, "count_of_issues": 30, "publisher": "Beispiel Verlag"},
}


def test_line_names():
    line = M.line_of("Example Hero by Ann Writer Vol. 3 Collection")
    assert (line.head, sorted(line.creators), line.bare) == ("examplehero", ["writer"], False)
    assert M.line_of("Example Hero Omnibus").bare and M.line_of("Example Hero").head == "examplehero"
    assert M.line_of("Example Hero Epic Collection").head != "examplehero"  # a title of its own
    assert M.head_title("Example Hero by Ann Writer & Bo Artist Omnibus") == "Example Hero"
    assert M.person_key("Walter Example") == M.person_key("W. Example") == M.person_key("Walt Example Jr.")


def test_catalogue_runs_leave_out_books_and_translations():
    runs = M.known_runs("examplehero", [], CATALOGUE, "Example Comics")
    assert sorted(r.start for r in runs) == [1964, 2011]  # not the 2-issue volume, not the other publisher's


def test_list_year_joins_the_run_or_starts_it():
    old, new = run_series(1, 1998, range(1, 6)), run_series(2, 2011, range(1, 6))
    rec = book(1, "Example Hero by Ann Writer", 1, 2012, 1, 6, run_year=2011)
    d = decide(rec, [old, new])
    assert (d.action, d.series_id, d.run, d.strength) == ("join", 2, 2011, "strong")
    omnibus = book(2, "Example Hero Omnibus", 1, 2023, 1, 41, fmt="omnibus", run_year=1964)
    d = decide(omnibus, [old, new], catalogue=CATALOGUE)
    assert (d.action, d.run, d.exact) == ("new", 1964, True)  # a run the library has no series of yet


def test_a_run_begun_after_the_edition_is_impossible():
    later = run_series(1, 2019, range(1, 10))
    rec = book(1, "Example Hero Omnibus", 1, 2016, 1, 20, fmt="omnibus")
    d = decide(rec, [later])
    assert d.action == "abstain" and d.series_id is None


def test_creators_and_dates_pick_the_run():
    old = run_series(1, 1998, range(1, 13), "old writer")
    new = run_series(2, 2011, range(1, 13), "ann writer")
    rec = book(1, "Example Hero by Ann Writer", 1, 2012, 1, 6, writer="ann writer")
    d = decide(rec, [old, new])
    assert (d.action, d.series_id) == ("join", 2)
    assert any("writers" in r for r in d.reasons)


def test_same_issues_by_other_writers_count_against_a_run():
    only = run_series(1, 2019, range(1, 30), "new writer")
    rec = book(1, "Example Hero Omnibus", 1, 2022, 1, 20, fmt="omnibus", writer="old writer")
    d = decide(rec, [only])  # the only known run, but its #1-20 are by someone else: an older run nobody listed
    assert d.action == "abstain"
    plain = book(2, "Example Hero", 1, 2020, 1, 6, writer="new writer")
    assert decide(plain, [only]).action == "join"


def test_without_evidence_it_asks_and_lists_the_candidates():
    a, b = run_series(1, 2011, [], exact=True), run_series(2, 2014, [], exact=True)
    rec = book(1, "Example Hero", 2, 2016, 7, 12)
    d = decide(rec, [a, b])
    assert d.action == "abstain" and {c[0] for c in d.candidates} == {2011, 2014}


def test_pending_collected_list_asks():
    a, b = run_series(1, 2011, range(1, 6)), run_series(2, 2014, range(1, 6))
    rec = book(1, "Example Hero", 1, 2015, pending=True)
    assert decide(rec, [a, b]).action == "abstain"


def test_issue_goes_by_number_and_year():
    old = run_series(1, 1991, range(1, 101))
    d = decide(issue(1, 5, 2019), [old])
    assert (d.action, d.run) == ("new", 2019)  # #5 of 2019 is no issue of the 1991 run
    d = decide(issue(2, 101, 1999), [old])
    assert (d.action, d.series_id) == ("join", 1)
    rough = decide(issue(3, 50, 1999), [SeriesView(id=1, name="Example Hero", run=1991, exact=True, members=[
        m for m in old.members if m.number != 50])])
    assert rough.action == "join"  # inside the numbers and years the run holds


def test_issue_of_a_listed_run_starts_its_series():
    d = decide(issue(1, 3, 2011), [], catalogue=CATALOGUE)
    assert (d.action, d.run) == ("new", 2011)


def test_comicvine_volume_names_the_run_of_a_renamed_issue():
    series = [run_series(1, 1998, range(1, 6)), run_series(2, 2011, range(1, 6))]
    rec = issue(1, 7, 2011, name="Example Hero: Night Shift", cv_volume_id=2)
    d = decide(rec, series, catalogue=CATALOGUE)
    assert (d.action, d.series_id) == ("join", 2)


def test_annuals_translations_and_copies():
    annual = Rec(id=1, name="Example Hero Annual", fmt="issue", number=1.0, year=2020)
    assert decide(annual, []).action == "new"
    home = SeriesView(id=1, name="Example Hero", run=2011, exact=True, members=[
        book(10, "Example Hero", 1, 2012, 1, 6, language="en")])
    pl = book(11, "Example Hero", 1, 2014, language="pl")
    d = decide(pl, [home, run_series(2, 2014, [])])
    assert (d.action, d.series_id) == ("join", 1)


def test_one_known_run_keeps_filing_and_a_first_file_starts_a_series():
    assert decide(book(1, "Example Hero", 1, 2012), []).action == "new"
    home = SeriesView(id=1, name="Example Hero", members=[book(10, "Example Hero", 1, 2012)])
    d = decide(book(11, "Example Hero", 2, 2013), [home])
    assert (d.action, d.series_id, d.strength) == ("join", 1, "weak")
