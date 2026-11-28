"""0.45: a ComicVine budget over all resources together (default 150 an hour, setting comicvine_hourly_total), at
least MIN_INTERVAL between requests, and the effective rate in the log. httpx is faked: nothing reaches ComicVine."""

import logging
import re
import time
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import settings_store
from app.api.admin import put_settings
from app.db import session_scope
from app.models import CvCache, User, utcnow
from app.services import comicvine, health
from tests.test_comicvine_ban import ok, http  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture
def budget():
    def set_total(value):
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_hourly_total", value)

    yield set_total
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_hourly_total", comicvine.HOURLY_TOTAL)


def test_the_budget_over_all_resources_stops_before_comicvine_would(http, budget):
    sent, state = http
    state["answer"] = lambda: ok()
    budget(10)
    client = comicvine.ComicVine("budget-test-key-01")
    for i in range(10):  # three resources, each far under its own 180
        path = ("search", f"volume/4050-{i}", f"issue/4000-{i}")[i % 3]
        client._get(path, {"n": i, "t": time.time()}, ttl=timedelta(0))
    with pytest.raises(comicvine.ComicVineLimit) as exc:
        client._get("story_arc/4045-1", {}, ttl=timedelta(0))
    assert len(sent) == 10  # the eleventh was never sent
    assert not comicvine.is_blocked(exc.value) and comicvine.pause_reason() == ""
    until = comicvine.paused_until()
    assert until and until <= time.time() + 3600  # until the oldest request of the hour drops out


def test_the_default_and_the_range_of_the_budget(budget):
    assert comicvine.HOURLY_TOTAL == 150 and comicvine.hourly_total() == 150
    assert comicvine.HOURLY_TOTAL < comicvine.HOURLY_BUDGET  # stricter than the per-resource budget
    budget(5)
    assert comicvine.hourly_total() == 10
    budget(500)
    assert comicvine.hourly_total() == 190  # never up to ComicVine's ~200
    budget("nonsense")
    assert comicvine.hourly_total() == 150


def test_the_admin_setting_is_clamped(libs, budget):  # noqa: F811
    with session_scope() as db:
        user = db.scalar(select(User))
        put_settings({"comicvine_hourly_total": 1000}, db, user)
        assert settings_store.get_setting(db, "comicvine_hourly_total") == 190
        put_settings({"comicvine_hourly_total": "120"}, db, user)
        assert settings_store.get_setting(db, "comicvine_hourly_total") == 120
        assert "comicvine_hourly_total" in settings_store.PUBLIC_KEYS


def test_the_budget_counts_the_requests_before_a_restart(http, budget, monkeypatch):
    sent, state = http
    state["answer"] = lambda: ok()
    budget(10)
    with session_scope() as db:  # ten real answers in the last hour, each left a cache row
        for i in range(10):
            db.add(CvCache(key=f"issue/4000-{880000 + i}?", payload="{}", fetched_at=utcnow() - timedelta(minutes=5)))
        settings_store.set_setting(db, comicvine.REQUESTS_SETTING, None)  # the first start of 0.45: no stored times
    monkeypatch.setattr(comicvine, "_seeded", False)
    with pytest.raises(comicvine.ComicVineLimit):
        comicvine.ComicVine("budget-test-key-02")._get("search", {"q": "after restart"}, ttl=timedelta(0))
    assert sent == []


def test_requests_keep_at_least_a_second_apart(http, monkeypatch):
    sent, state = http
    state["answer"] = lambda: ok()
    monkeypatch.setattr(comicvine, "MIN_INTERVAL", 1.2)  # the shipped value (the fixture sets 0)
    slept = []
    monkeypatch.setattr(comicvine.time, "sleep", lambda s: slept.append(s))
    client = comicvine.ComicVine("budget-test-key-03")
    client._get("search", {"q": "one", "t": time.time()}, ttl=timedelta(0))
    client._get("search", {"q": "two", "t": time.time()}, ttl=timedelta(0))
    assert len(sent) == 2 and slept and slept[-1] >= 1.0
    from pathlib import Path

    shipped = re.search(r"^MIN_INTERVAL = ([\d.]+)", Path(comicvine.__file__).read_text(), re.M)
    assert shipped and float(shipped.group(1)) >= 1.0  # the shipped interval stays at least a second


def test_the_effective_rate_is_logged(http, monkeypatch, caplog):
    sent, state = http
    state["answer"] = lambda: ok()
    monkeypatch.setattr(comicvine, "RATE_LOG_EVERY", 3)
    monkeypatch.setattr(comicvine, "_sent", 0)
    client = comicvine.ComicVine("budget-test-key-04")
    with caplog.at_level(logging.INFO, logger="app.services.comicvine"):
        for i in range(3):
            client._get("search", {"q": f"rate {i}", "t": time.time()}, ttl=timedelta(0))
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("ComicVine rate:")]
    assert len(lines) == 1 and "budget 150/h over all resources" in lines[0] and "search 3" in lines[0]


def test_diagnostics_shows_the_budget(libs, budget):  # noqa: F811
    budget(120)
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "budget-test-key-05")
        try:
            checks = {c["key"]: c for c in health.run_checks(db)}
        finally:
            settings_store.set_setting(db, "comicvine_api_key", "")
    assert checks["comicvine"]["detail"].endswith(" / 120")


@pytest.fixture
def window():
    def set_window(value):
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_window_total", value)

    yield set_window
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_window_total", comicvine.WINDOW_TOTAL)
        settings_store.set_setting(db, comicvine.REQUESTS_SETTING, None)


def test_the_ten_minute_budget_spreads_the_hour(http, budget, window):
    """150 an hour could go out in 3 minutes. 25 per 10 minutes stops the 26th, pauses only until
    the oldest of the window drops out, and is never more than the hourly budget."""
    sent, state = http
    state["answer"] = lambda: ok()
    assert comicvine.WINDOW_TOTAL == 25 and comicvine.window_total() == 25
    client = comicvine.ComicVine("budget-test-key-06")
    for i in range(25):
        client._get(("search", f"volume/4050-{i}")[i % 2], {"n": i, "t": time.time()}, ttl=timedelta(0))
    with pytest.raises(comicvine.ComicVineLimit) as exc:
        client._get("issue/4000-1", {}, ttl=timedelta(0))
    assert len(sent) == 25 and not comicvine.is_blocked(exc.value) and comicvine.pause_reason() == ""
    until = comicvine.paused_until()
    assert until and time.time() + comicvine.WINDOW_S - 30 < until <= time.time() + comicvine.WINDOW_S
    budget(10)
    window(40)
    assert comicvine.window_total() == 10  # never above the hourly budget
    budget(150)
    window(1000)
    assert comicvine.window_total() == comicvine.WINDOW_TOTAL_RANGE[1]
    window("x")
    assert comicvine.window_total() == 25


def test_old_requests_leave_the_ten_minute_window(http, window):
    sent, state = http
    state["answer"] = lambda: ok()
    window(3)
    eleven_min_ago = time.time() - 660
    comicvine._all.extend([eleven_min_ago] * 3)  # an hour's budget left, the window is free again
    comicvine._by_resource["search"].extend([eleven_min_ago] * 3)
    comicvine.ComicVine("budget-test-key-07")._get("search", {"q": "later", "t": time.time()}, ttl=timedelta(0))
    assert len(sent) == 1


def test_the_admin_window_setting_is_clamped(libs, window):  # noqa: F811
    with session_scope() as db:
        user = db.scalar(select(User))
        put_settings({"comicvine_window_total": 0}, db, user)
        assert settings_store.get_setting(db, "comicvine_window_total") == comicvine.WINDOW_TOTAL_RANGE[0]
        put_settings({"comicvine_window_total": "30"}, db, user)
        assert settings_store.get_setting(db, "comicvine_window_total") == 30
        assert "comicvine_window_total" in settings_store.PUBLIC_KEYS


def test_refused_and_failed_requests_count_after_a_restart(http, window, monkeypatch):
    """Errors and bans leave no cache row: the stored request times count them after a restart."""
    sent, state = http
    window(3)
    state["answer"] = lambda: comicvine_error_page()
    client = comicvine.ComicVine("budget-test-key-08")
    for i in range(3):
        with pytest.raises(comicvine.ComicVineError):
            client._get("issue/4000-77", {"n": i, "t": time.time()}, ttl=timedelta(0))
    assert len(sent) == 3
    with session_scope() as db:
        stored = settings_store.get_setting(db, comicvine.REQUESTS_SETTING)
        assert len(stored) == 3 and all(res == "issue" for _, res in stored)
        assert not db.scalar(select(CvCache).where(CvCache.key.like("issue/4000-77%")))  # no cache row
    # a restart: the memory is empty, the stored times say the window is full
    comicvine._all.clear()
    monkeypatch.setattr(comicvine, "_by_resource", comicvine.defaultdict(comicvine.deque))
    monkeypatch.setattr(comicvine, "_seeded", False)
    state["answer"] = lambda: ok()
    with pytest.raises(comicvine.ComicVineLimit):
        client._get("search", {"q": "after restart", "t": time.time()}, ttl=timedelta(0))
    assert len(sent) == 3


def comicvine_error_page():
    from tests.test_comicvine_ban import FakeResponse

    return FakeResponse(200, {"status_code": 101, "error": "Object Not Found", "results": []})


def test_pause_waits_for_a_request_in_flight(http):
    """pause() takes the throttle lock: it never lands between a request's budget check and its send."""
    import threading

    sent, state = http
    inside, release, paused = threading.Event(), threading.Event(), threading.Event()

    def slow():
        inside.set()
        release.wait(5)
        return ok()

    state["answer"] = slow
    t = threading.Thread(target=lambda: comicvine.ComicVine("budget-test-key-09")._get(
        "search", {"q": "in flight", "t": time.time()}, ttl=timedelta(0)))
    t.start()
    assert inside.wait(5)
    p = threading.Thread(target=lambda: (comicvine.pause(60), paused.set()))
    p.start()
    assert not paused.wait(0.3)  # held while the request is in flight
    release.set()
    t.join(5)
    assert paused.wait(5) and comicvine.paused_until()
    p.join(5)


def test_diagnostics_counts_the_hour_and_ten_minutes_from_the_budgets_times_after_a_restart(
        libs, budget, window, monkeypatch):  # noqa: F811
    """0.45: Diagnostics read a separate list a restart emptied; both rows now come from the times the
    budget counts (refilled from REQUESTS_SETTING), with a row for the 10-minute budget."""
    budget(120)
    window(25)
    now = time.time()
    stored = [[now - 40 * 60, "search"]] * 3 + [[now - 5 * 60, "issue"]] * 4 + [[now - 2 * 3600, "issue"]]
    with session_scope() as db:
        settings_store.set_setting(db, comicvine.REQUESTS_SETTING, stored)
    comicvine._all.clear()  # a restart: the memory is empty
    monkeypatch.setattr(comicvine, "_by_resource", comicvine.defaultdict(comicvine.deque))
    monkeypatch.setattr(comicvine, "_seeded", False)
    assert comicvine.budget_counts() == (7, 4)
    assert comicvine.requests_last_hour() == 7 and comicvine.requests_last_window() == 4
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "budget-test-key-09")
        try:
            checks = {c["key"]: c for c in health.run_checks(db)}
        finally:
            settings_store.set_setting(db, "comicvine_api_key", "")
    assert checks["comicvine"]["detail"] == "7 / 120" and checks["comicvine"]["status"] == "ok"
    assert checks["comicvine_window"]["title"] == "ComicVine requests in the last 10 minutes"
    assert checks["comicvine_window"]["detail"] == "4 / 25" and checks["comicvine_window"]["status"] == "ok"
    window(4)
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "budget-test-key-09")
        try:
            checks = {c["key"]: c for c in health.run_checks(db)}
        finally:
            settings_store.set_setting(db, "comicvine_api_key", "")
    assert checks["comicvine_window"]["status"] == "warning"
