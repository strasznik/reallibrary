"""1.3: the daily new-version check (services/update_check.py): counters compared as numbers, the stored answer, quiet
when offline, off by its setting, the admins' notice. No network: the fetch is replaced."""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from app import settings_store
from app.db import session_scope
from app.services import notices, update_check


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(update_check, "APP_VERSION", "1.9")
    monkeypatch.setattr(update_check, "FETCH", lambda url: pytest.fail("no network in tests"))
    with session_scope() as db:
        settings_store.set_setting(db, update_check.SETTING, True)
        settings_store.set_setting(db, update_check.STATE, {})
    yield
    with session_scope() as db:
        settings_store.set_setting(db, update_check.SETTING, True)
        settings_store.set_setting(db, update_check.STATE, {})


def test_versions_are_counters_never_decimals():
    assert update_check.newer("1.10", "1.9") and update_check.newer("v1.3", "1.2")
    assert not update_check.newer("1.9", "1.10") and not update_check.newer("1.2", "1.2")
    assert not update_check.newer("1.3-beta", "1.2") and not update_check.newer(None, "1.2")


def test_the_check_stores_a_newer_release_and_the_pages_read_it(fresh, monkeypatch):
    asked = []

    def fetch(url):
        asked.append(url)
        return [{"name": "v1.9"}, {"name": "v1.10"}, {"name": "v1.8"}, {"name": "nightly"}]  # in any order

    with session_scope() as db:
        assert update_check.due(db)
        update_check.check(db, fetch)
        assert asked == [update_check.API] and asked[0].startswith("https://api.github.com/repos/")
        assert update_check.available(db) == {"version": "1.10", "url": update_check.RELEASES + "/tag/v1.10"}
        assert not update_check.due(db)  # once a day
        later = datetime.now(UTC) + timedelta(hours=25)
        assert update_check.due(db, now=later)
        # the admins' notice: hidden until a still newer version appears
        sig = notices.signatures(db, proposals_n=0, tasks=[], ai_problem=None, only={notices.NEW_VERSION})
        assert sig[notices.NEW_VERSION] == {"version": "1.10"}
        # the same version as installed: nothing to show
        monkeypatch.setattr(update_check, "APP_VERSION", "1.10")
        assert update_check.available(db) is None


def test_offline_is_quiet_and_tried_again_tomorrow(fresh, caplog):
    def offline(url):
        raise OSError("Network is unreachable")

    with session_scope() as db, caplog.at_level(logging.INFO, logger=update_check.log.name):
        state = update_check.check(db, offline)
        assert "checked_at" in state and update_check.available(db) is None
        assert not update_check.due(db)  # not asked again before tomorrow
    records = [r for r in caplog.records if r.name == update_check.log.name]
    assert records and all(r.levelno == logging.INFO for r in records)
    with session_scope() as db:  # no service alert for it
        assert "github" not in str(settings_store.get_setting(db, "_service_alerts") or {})


def test_after_a_used_up_limit_the_next_try_is_at_another_hour(fresh, caplog):
    import httpx

    def limited(url):
        httpx.Response(403, request=httpx.Request("GET", url)).raise_for_status()

    now = datetime.now(UTC)
    with session_scope() as db, caplog.at_level(logging.INFO, logger=update_check.log.name):
        update_check.check(db, limited, now=now)
        assert "HTTP 403" in caplog.text
        assert not update_check.due(db, now=now + timedelta(hours=25)) and update_check.due(db, now=now + timedelta(hours=30))
        update_check.check(db, lambda url: [{"name": "v1.10"}], now=now)
        assert update_check.due(db, now=now + timedelta(hours=25))  # an answer: a day later, as always


def test_an_odd_answer_or_a_prerelease_is_ignored(fresh):
    with session_scope() as db:
        for answer in ([], [{"name": "nightly"}, {"name": "v1.11-beta"}], {"message": "Not Found"}, [None, {"name": 7}]):
            update_check.check(db, lambda url, answer=answer: answer)
            assert update_check.available(db) is None


def test_switched_off_it_never_asks_and_shows_nothing(fresh):
    with session_scope() as db:
        update_check.check(db, lambda url: [{"name": "v1.12"}])
        settings_store.set_setting(db, update_check.SETTING, False)
        assert not update_check.due(db)
        assert update_check.check(db, lambda url: pytest.fail("asked while off")) is None
        assert update_check.available(db) is None


def test_the_status_tells_admins_only(fresh):
    from app.main import app
    from tests.test_delete_tag import _client

    with session_scope() as db:
        update_check.check(db, lambda url: [{"name": "v1.10"}])
    admin = _client(app, "update-admin", admin=True)
    guest = _client(app, "update-guest", admin=False)
    try:
        assert admin.get("/api/auth/status").json()["new_version"]["version"] == "1.10"
        assert guest.get("/api/auth/status").json()["new_version"] is None
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
