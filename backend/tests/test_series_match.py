"""The research prototype ``services/series_match.py``: a series is a run; join, start a run, or ask."""

import time

import pytest

from app.services import series_match as M
from app.services.filename_parser import default_tags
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


@pytest.mark.parametrize("name, title", [
    ("Example Hero Vol. 3 Collection", "Example Hero"), ("Example Hero - The Complete Collection vol2", "Example Hero"),
    ("Example Hero: Omnibus, 2nd Edition (fan-made)", "Example Hero"), ("Example Hero Deluxe  Edition - Vol 1 ", "Example Hero"),
    ("Collection of Example Heroes", "Collection of Example Heroes"), ("Omnibus", "Omnibus"),
    ("Example Hero Vol 1 Again", "Example Hero Vol 1 Again"),
])
def test_what_an_edition_adds_to_a_title(name, title):
    assert M.head_title(name) == title


def test_a_name_that_repeats_the_words_of_an_edition_is_read_at_once():
    began = time.process_time()
    for word in (" fan made", " vol 1", " collection", " vol 1 collection", " 1st edition", " omnibus"):
        name = "Example Hero" + word * 24
        assert M.head_title(name) == "Example Hero"
        assert M.head_title(f"{name} Again") == f"{name} Again"
    assert default_tags("Example Hero" + " vol 1" * 24) == ["example-hero"]
    default_tags("Example Hero" + " vol 1" * 24 + " Again")
    assert time.process_time() - began < 5  # each repeat more took twice as long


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


def _omnibus_series(sid, start, numbers, file_line, *, year=2022):
    members = [book(2000 + sid * 100 + n, "Example Hero", n, year, fmt="omnibus", file_line=file_line)
               for n in numbers]
    return SeriesView(id=sid, name="Example Hero", members=members, run=start, exact=True)


def test_volumes_named_like_the_file_decide_the_run():
    # the 1963 series holds "Example Hero Omnibus" v01-v04; the 2018 one only the omnibuses of a writer's line
    a = _omnibus_series(1, 1963, [1, 2, 3, 4], "examplehero")
    b = _omnibus_series(2, 2018, [1, 2], "exampleherobyannwriter")
    rec = book(1, "Example Hero", 7, 2026, fmt="omnibus", file_line="examplehero")
    assert M.same_name_volumes(rec, [a, b]) == {1: [1.0, 2.0, 3.0, 4.0]}
    d = decide(rec, [a, b])
    assert d.action == "join" and d.series_id == 1 and d.run == 1963
    assert d.reasons == ["it already holds Omnibus v01–v04 of the same name"]
    # a TPB of the same name is another format: no hint
    tpb = book(1, "Example Hero", 7, 2026, fmt="tpb", file_line="examplehero")
    assert M.same_name_volumes(tpb, [a, b]) == {}


def test_volumes_named_like_the_file_in_two_runs_still_ask():
    a = _omnibus_series(1, 1963, [1, 2], "examplehero")
    b = _omnibus_series(2, 2018, [3], "examplehero")
    rec = book(1, "Example Hero", 7, 2026, fmt="omnibus", file_line="examplehero")
    assert decide(rec, [a, b]).action == "abstain"


def test_volumes_label():
    assert M.volumes_label("omnibus", [1, 2, 3, 4]) == "Omnibus v01–v04"
    assert M.volumes_label("tpb", [2, 5]) == "TPB v02, v05"
    assert M.volumes_label("omnibus", [1, 2]) == "Omnibus v01, v02"


def test_a_same_name_volume_of_another_book_does_not_decide():
    # "Example Hero v01" of 2002 in one run: a "v01" of 2014 with another title is another book, the question stays
    a = SeriesView(id=1, name="Example Hero", run=1991, exact=True,
                   members=[book(2001, "Example Hero", 1, 2002, title="Old", file_line="examplehero")])
    b = run_series(2, 2014, [], exact=True)
    rec = book(1, "Example Hero", 1, 2014, title="Dirty", file_line="examplehero")
    assert M._same_name_join(rec, [M.RunInfo(1991, series=[a]), M.RunInfo(2014, series=[b])], []) is None


def dated(sid, start, issues, **kw):
    """A series of single issues given as {number: year}."""
    return SeriesView(id=sid, name="Example Hero", run=start, exact=start is not None,
                      members=[issue(sid * 1000 + n, n, y, **kw) for n, y in issues.items()])


def test_an_issue_joins_the_series_that_holds_its_neighbours():
    # one run kept as two series: the start year alone cannot choose between them
    first, second = dated(1, 2011, {1: 2011, 2: 2011, 3: 2011}), dated(2, 2011, {20: 2013, 21: 2013})
    d = decide(issue(1, 22, 2013), [first, second])
    assert (d.action, d.series_id, d.run, d.strength) == ("join", 2, 2011, "medium")
    assert d.reasons == ["the series holds its neighbouring issues (#20, #21)"]
    # two runs whose dates both fit
    old, new = dated(3, 2012, {11: 2013, 13: 2013}), dated(4, 2013, {1: 2013, 2: 2013})
    assert decide(issue(1, 12, 2013), [old, new]).series_id == 3
    assert decide(issue(1, 3, 2013), [old, new]).series_id == 4
    # a series whose run nobody knows yet
    assert decide(issue(1, 41, 2013), [dated(5, None, {39: 2013, 40: 2013}), old]).series_id == 5


def test_neighbours_of_another_run_do_not_count():
    # a short series relaunched the next year: the same few numbers, a year apart
    relaunch = dated(1, 1994, {1: 1994, 2: 1994, 3: 1994, 4: 1994})
    assert M._neighbours(issue(1, 3, 1993), M.known_runs("examplehero", [relaunch], None)) is None
    # the years run against the numbers
    later = dated(2, 2015, {5: 2015, 6: 2015})
    assert M._neighbours(issue(1, 4, 2016), M.known_runs("examplehero", [later], None)) is None
    # one issue a year away says little, two say enough
    one, two = dated(3, 2015, {5: 2015}), dated(4, 2015, {4: 2015, 5: 2015})
    assert M._neighbours(issue(1, 6, 2016), M.known_runs("examplehero", [one], None)) is None
    assert M._neighbours(issue(1, 6, 2016), M.known_runs("examplehero", [two], None))[0].id == 4
    # both hold neighbours: still a question
    a, b = dated(5, 2015, {5: 2015}), dated(6, 2014, {7: 2015})
    assert M._neighbours(issue(1, 6, 2015), M.known_runs("examplehero", [a, b], None)) is None
    # a series that holds two runs: the same number from decades ago says nothing about the neighbours
    mixed = dated(8, 1991, {11: 1992, 12: 1992, 13: 1992, 14: 2020})
    assert M._neighbours(issue(1, 14, 1992), M.known_runs("examplehero", [mixed], None))[0].id == 8
    # another language is another run of files
    foreign = dated(7, 2015, {5: 2015, 7: 2015}, language="de")
    assert M._neighbours(issue(1, 6, 2015, language="en"), M.known_runs("examplehero", [foreign], None)) is None


# --- names in every script -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("a, b", [
    ("Łukasz Świerk", "Ł. Świerk"), ("Łukasz Świerk", "Lukasz Swierk"), ("José Example", "J. Example"),
    ("Анна Иванова", "А. Иванова"), ("山田 花子", "山田花子"), ("O'Example Ann", "O’Example Ann"),
])
def test_one_person_spelled_two_ways(a, b):
    assert M.person_key(a) and M.person_key(a) == M.person_key(b)


@pytest.mark.parametrize("a, b", [
    ("Анна Иванова", "Пётр Сидоров"), ("山田 花子", "鈴木 一郎"), ("Marek Łosiecki", "Marek Osiecki"),
    ("Άννα Παππά", "Νίκος Ρήγας"),
])
def test_two_persons(a, b):
    assert M.person_key(a) and M.person_key(b) and M.person_key(a) != M.person_key(b)


def test_a_name_without_letters_is_nobody():
    assert M.person_keys(["?", "1984", "", None, "Ann Writer"]) == {"a writer"}


@pytest.mark.parametrize("ann, bob, one, two", [
    ("Анна Иванова", "Пётр Сидоров", "Зима", "Лето"), ("山田 花子", "鈴木 一郎", "冬", "夏"),
    ("Ann Writer", "Bob Other", "Winter", "Summer"),
])
def test_another_writers_book_of_the_same_title_is_not_filed_alone_in_any_script(ann, bob, one, two):
    def book(id, number, writer, title, year):
        return M.Rec(id=id, name="Example Hero", fmt="tpb", number=number, year=year, title=title,
                     writers=M.person_keys([writer]))

    held = M.SeriesView(1, "Example Hero", [book(1, 1.0, ann, "One", 2012), book(2, 2.0, ann, one, 2012)], run=2012)
    assert M.decide(book(9, 2.0, bob, two, 2013), [held]).action == "abstain"
    assert M.decide(book(9, 3.0, ann, two, 2013), [held]).action == "join"


def test_a_story_title_is_compared_in_any_script():
    from app.services import contents

    assert contents._begins("Зимний кот: начало", "Зимний кот") and not contents._begins("Летний кот", "Зимний кот")
