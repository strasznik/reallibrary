"""The issue list of a very long ComicVine series is complete; where it is cut, the log says so."""

import logging

import pytest

from app import settings_store
from app.db import session_scope
from app.services import comicvine
from tests.test_comicvine_ban import FakeResponse
from tests.test_v0_46_cv_switch import cv  # noqa: F401 (fixture)


@pytest.fixture
def weekly(cv, monkeypatch):  # noqa: F811
    """A series of 2350 issues."""
    issues = [{"id": n, "issue_number": str(n)} for n in range(1, 2351)]

    def get(url, params=None, **_kw):
        start = int(params["offset"])
        return FakeResponse(200, {"status_code": 1, "error": "OK", "results": issues[start:start + 100]})

    monkeypatch.setattr(comicvine.httpx, "get", get)
    with session_scope() as db:
        return comicvine.ComicVine(settings_store.get_setting(db, "comicvine_api_key"), manual=True)


def test_every_issue_of_a_long_series_is_listed(weekly):
    listed = weekly.volume_issues(880001)
    assert len(listed) == 2350 and listed[-1]["issue_number"] == "2350"


def test_a_cut_list_is_named_in_the_log(weekly, monkeypatch, caplog):
    monkeypatch.setattr(comicvine, "MAX_ISSUES", 500)
    caplog.set_level(logging.WARNING)
    assert len(weekly.volume_issues(880002)) == 500
    assert "880002 has more than 500 issues" in caplog.text
