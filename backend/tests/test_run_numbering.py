"""The numbering of a comic series is told by its issues together (services/run_numbering.py): a run of which ComicVine
matched only a part is one numbering, two runs of one name stay two."""

import json
from types import SimpleNamespace

from app.api.common import next_to_read, numbering, series_order
from app.services.coverage import series_coverage
from app.services.missing import missing_numbers


def _c(id, number, year=None, cv=None, volume=None, fmt="issue", language="en", locked=()):
    return SimpleNamespace(
        id=id, number=str(number), number_value=float(number), number_last=None, format=fmt, cv_volume_id=cv, volume=volume,
        year=year, language=language, file_name=f"Example Hero {number} ({year}) {id}.cbz", library=SimpleNamespace(kind="comic"),
        locked_fields_json=json.dumps(list(locked)), collected_json=None, collected_status="na", title=None, missing=False)


SERIES = SimpleNamespace(name="Example Hero", library=SimpleNamespace(kind="comic"), cv_volume_id=None, cv_issue_count=None)


def _runs(comics):
    """The numbers of each run, in reading order."""
    run_of, out = numbering(comics), {}
    for c in series_order(comics):
        out.setdefault(str(run_of(c)), []).append(c.number)
    return list(out.values())


def _gaps(comics):
    return [m["label"] for m in missing_numbers(SERIES, comics)]


def test_a_partly_matched_run_is_one_numbering():
    comics = [_c(n, n, 2001 + n // 12, cv=77 if n in (2, 23) else None) for n in range(1, 30) if n != 7]
    assert [c.number_value for c in series_order(comics)] == [n for n in range(1, 30) if n != 7]
    assert _gaps(comics) == ["#7"]  # what the map says too: #2 and #23 are here, and nothing is missing before them
    assert [e["n"] for e in series_coverage("Example Hero", comics)["numbers"] if e["status"] == "missing"] == ["7"]
    read = {c.id: SimpleNamespace(completed=True) for c in comics if c.number_value <= 22}
    assert next_to_read(series_order(comics), read).number == "23"


def test_volumes_named_by_the_files_do_not_cut_a_run_either():
    comics = [_c(1, 1, 2024, volume=1), _c(2, 2, 2024, volume=1), _c(3, 3, 2024), _c(4, 4, 2024), _c(5, 5, 2025, volume=1)]
    assert _runs(comics) == [["1", "2", "3", "4", "5"]] and _gaps(comics) == []


def test_two_runs_of_one_name_stay_apart():
    old = [_c(n, n, 1963 + n // 12, cv=11) for n in range(1, 6)]
    assert _runs(old + [_c(20 + n, n, 2018, cv=22) for n in range(1, 4)]) == [["1", "2", "3", "4", "5"], ["1", "2", "3"]]
    assert _runs(old + [_c(20 + n, n, 2018) for n in range(1, 4)]) == [["1", "2", "3", "4", "5"], ["1", "2", "3"]]
    # no number twice, but the years go back between the numbers
    assert _runs([_c(1, 1, 1963, cv=11), _c(3, 3, 1963, cv=11), _c(2, 2, 2018, cv=22)]) == [["1", "3"], ["2"]]
    # two volumes of the same months: one shared number is enough when ComicVine knows both, most of them when not
    assert _runs([_c(1, 1, 2014, cv=11), _c(2, 2, 2014, cv=11), _c(3, 3, 2014, cv=11), _c(4, 3, 2014, cv=22),
                  _c(5, 4, 2014, cv=22), _c(6, 5, 2014, cv=22)]) == [["1", "2", "3"], ["3", "4", "5"]]
    assert _runs([_c(n, n, 2014, volume=4) for n in (1, 2, 3)] + [_c(10 + n, n, 2014) for n in (1, 2, 3, 4, 5)]) \
        == [["1", "2", "3"], ["1", "2", "3", "4", "5"]]


def test_a_run_that_goes_on_in_another_volume_is_read_through():
    """The old numbering taken up again: #1-3 of one volume, #500-501 of the next."""
    comics = [_c(n, n, 1998, cv=11) for n in (1, 2, 3)] + [_c(n, n, 2003, cv=22) for n in (500, 501)]
    assert _runs(comics) == [["1", "2", "3", "500", "501"]]


def test_an_issue_without_a_run_joins_the_one_it_fits():
    runs = [_c(n, n, 1963, cv=11) for n in (1, 2, 4)] + [_c(20 + n, n, 2018, cv=22) for n in (1, 2, 4)]
    assert _runs([*runs, _c(50, 3, 2018)]) == [["1", "2", "4"], ["1", "2", "3", "4"]]
    assert _runs([*runs, _c(50, 3, 1963)]) == [["1", "2", "3", "4"], ["1", "2", "4"]]
    assert _runs([*runs, _c(50, 3, 1990)]) == [["1", "2", "4"], ["3"], ["1", "2", "4"]]  # neither
    assert _runs([*runs, _c(50, 4, 1990)]) == [["1", "2", "4"], ["4"], ["1", "2", "4"]]  # the number is taken
    both = [_c(n, n, 2018, cv=11) for n in (1, 2, 4)] + [_c(20 + n, n, 2018, cv=22) for n in (1, 2, 4)]
    assert len(_runs([*both, _c(50, 3, 2018)])) == 3  # either would do: it stands apart


def test_files_of_two_runs_without_any_match_go_to_the_matched_ones():
    comics = [_c(5, 5, 1998, cv=11), *(_c(10 + n, n, 1998) for n in (1, 2, 3, 4)), *(_c(20 + n, n, 2009 + n // 3) for n in range(1, 7))]
    assert _runs(comics) == [["1", "2", "3", "4", "5"], ["1", "2", "3", "4", "5", "6"]]


def test_copies_languages_specials_and_one_wrong_year_cut_nothing():
    run = [_c(n, n, 1990 + n // 6, cv=11 if n % 2 else None) for n in range(1, 31)]
    assert len(_runs(run)) == 1
    assert len(_runs([*run, _c(90, 8, 1991, cv=11)])) == 1  # a second scan of #8
    polish = [_c(100 + n, n, 1996, language="pl") for n in (1, 2, 3)]
    assert len(_runs([*(_c(n, n, 1996, cv=11) for n in (1, 2, 3)), *polish])) == 1
    assert len(_runs([*run, _c(91, 0, 1997, cv=12)])) == 1  # a #0 comes out at any time
    run[9].year = 2022  # a scan dated by its release
    assert len(_runs(run)) == 1


def test_a_locked_volume_year_stays_that_issues_numbering():
    first = [_c(n, n, 2011, volume=2011, locked=["volume"]) for n in (1, 2, 3)]
    second = [_c(10 + n, n, 2014, volume=2014, locked=["volume"]) for n in (4, 5)]
    assert _runs(first + second) == [["1", "2", "3"], ["4", "5"]]  # two of them never become one
    assert _runs([*first, *second, _c(50, 6, 2014)]) == [["1", "2", "3"], ["4", "5", "6"]]  # another issue may join
    assert _runs([*first, _c(50, 4, 2012)]) == [["1", "2", "3", "4"]]


def test_a_series_of_very_many_runs_keeps_them():
    comics = [_c(n, 1, 1970 + n % 50, cv=n) for n in range(1, 400)]
    assert len(_runs(comics)) == 399
