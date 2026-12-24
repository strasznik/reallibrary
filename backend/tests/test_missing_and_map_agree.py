"""The grey placeholders and the coverage map of a series page name the same issues (services/missing.py): a numbered
one-shot is an issue that is there, and next to collected volumes the issues are counted from the end of what those
volumes collect, when every one of them says it."""

import json

from app.services.coverage import series_coverage
from tests.test_run_numbering import _c, _gaps


def _map(comics):
    return [f"#{e['n']}" for e in series_coverage("Example Hero", comics)["numbers"] if e["status"] == "missing"]


def _volume(id, number, first=None, last=None, language="en", fmt="tpb"):
    book = _c(id, number, 2005, fmt=fmt, language=language)
    if first is not None:
        book.collected_json, book.collected_status = json.dumps([{"title": "Example Hero", "start": str(first),
                                                                  "end": str(last)}]), "found"
    return book


def test_a_numbered_one_shot_is_there():
    comics = [_c(1, 1, 2001, fmt="one_shot"), _c(2, 3, 2001), _c(3, 5, 2001)]
    assert _gaps(comics) == _map(comics) == ["#2", "#4"]


def test_a_one_shot_opens_no_numbering_of_its_own():
    assert _gaps([_c(1, 5, 2001, fmt="one_shot")]) == []
    assert _gaps([_c(1, 1, 2001), _c(2, 2, 2001), _c(3, 90, 2001, fmt="one_shot")]) == []


def test_the_issues_go_on_where_the_volumes_end():
    comics = [_volume(1, 1, 1, 6), _c(2, 9, 2002), _c(3, 11, 2002)]
    assert _gaps(comics) == _map(comics) == ["#7", "#8", "#10"]
    assert _gaps([_volume(1, 1, 1, 6), _c(2, 7, 2002), _c(3, 9, 2002)]) == ["#8"]


def test_a_volume_that_does_not_say_what_it_collects_may_hold_them():
    assert _gaps([_volume(1, 1, 1, 6), _volume(4, 2), _c(2, 12, 2002), _c(3, 14, 2002)]) == ["#13"]
    # a translated volume says nothing about the issues of another language
    assert _gaps([_volume(1, 1, 1, 6), _volume(4, 2, language="pl"), _c(2, 9, 2002)]) == ["#7", "#8"]
