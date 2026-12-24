"""An automatic ComicVine match of a single issue follows its year: issue 1 of 2016 is not issue 1 of the 1940 series of
the same name, and without a year two series that fit equally well are left for a match by hand. ComicVine is a fake;
invented names."""

import pytest

from app.services import comicvine


def _volume(vid: int, start: int, count: int = 100) -> dict:
    return {"id": vid, "name": "Night Hero", "start_year": str(start), "count_of_issues": count,
            "publisher": {"name": "Big Press"}}


class FakeCv:
    """The series of ``volumes``; issue ``n`` of a series came out in ``dates[(series, n)]``, else there is none."""

    def __init__(self, *volumes: dict, dates: dict | None = None):
        self.volumes = {v["id"]: v for v in volumes}
        self.dates = dates or {}

    def search_volumes(self, _name):
        return list(self.volumes.values())

    def volume(self, vid):
        return self.volumes[vid]

    def find_issue(self, vid, number):
        date = self.dates.get((vid, number))
        return date and {"id": vid * 1000 + int(number), "cover_date": date}

    def issue(self, iid):
        vid, number = iid // 1000, str(iid % 1000)
        return {"id": iid, "issue_number": number, "volume": {"id": vid, "name": "Night Hero"},
                "cover_date": self.dates[vid, number], "name": f"Story of {vid}"}


OLD, NEW = _volume(1, 1940, 700), _volume(2, 2016)
DATES = {(1, "1"): "1940-04-01", (2, "1"): "2016-08-01", (2, "7"): "2017-02-01"}


def _match(cv, **kw):
    args = {"series": "Night Hero", "number": "1", "year": 2016, "publisher": None, "fmt": "issue"} | kw
    meta = comicvine.auto_match(cv, **args)
    return meta and meta.cv_volume_id


@pytest.mark.parametrize("pin", [None, 1])
def test_an_issue_of_another_year_is_no_match(pin):
    assert _match(FakeCv(OLD, dates=DATES), pin_volume=pin) is None
    assert _match(FakeCv(OLD, NEW, dates=DATES), pin_volume=pin) == 2


def test_two_years_of_slack_and_the_run_itself():
    cv = FakeCv(NEW, dates=DATES)
    assert _match(cv, year=2018) == 2 and _match(cv, year=2019) is None
    assert _match(cv, number="7", year=2017) == 2
    # no such issue on ComicVine: the series is linked only when the year can belong to it
    assert _match(cv, number="40", year=2019) == 2 and _match(cv, number="3", year=2024) is None


def test_a_file_named_by_the_year_its_series_began():
    cv = FakeCv(OLD, NEW, dates=DATES | {(2, "50"): "2021-03-01"})
    assert _match(cv, number="50", year=2016) == 2 and _match(cv, number="50", year=2018) is None


def test_the_series_the_user_accepted_is_used_as_it_is():
    cv = FakeCv(NEW, dates=DATES | {(2, "24"): "2021-03-01"})
    assert _match(cv, number="24", year=2018, pin_volume=2) == 2  # its number fits the run's years


def test_without_a_year_two_equal_series_are_left_open():
    assert _match(FakeCv(OLD, NEW, dates=DATES), year=None) is None
    assert _match(FakeCv(NEW, OLD, dates=DATES), year=None) is None
    assert _match(FakeCv(NEW, dates=DATES), year=None) == 2
    assert _match(FakeCv(OLD, NEW, dates=DATES), year=None, prefer_volume=2) == 2  # the other issues' series
    assert _match(FakeCv(OLD, NEW, dates=DATES), year=None, pin_volume=1) == 1  # the user's accepted series
    assert _match(FakeCv(OLD | {"count_of_issues": 3}, NEW, dates=DATES | {(2, "40"): "2019-05-01"}),
                  number="40", year=None) == 2  # only one of them has so many issues


def test_volumes_of_a_manga_or_a_collection_keep_their_own_rules():
    assert _match(FakeCv(NEW, dates=DATES), fmt="manga", year=2024) == 2
    trades = NEW | {"name": "Night Hero TPB"}
    assert _match(FakeCv(trades, dates=DATES), series="Night Hero TPB", fmt="tpb", year=2019) == 2
