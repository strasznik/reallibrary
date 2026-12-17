"""The held follow-up (accepts made with "run follow-up jobs" off) ran only in the scheduler
ticks of 3:00-3:59; an app that was down then waited another day. Now it runs at the first tick from the next 3:00 on."""

from datetime import datetime as real_datetime

import pytest

from app import jobs, settings_store
from app.db import session_scope


def test_due_from_the_first_night_hour_after_it_was_held():
    since = "2026-11-08T14:00:00"
    due = jobs.held_follow_up_due
    assert not due(since, real_datetime(2026, 11, 8, 23, 0))
    assert not due(since, real_datetime(2026, 11, 9, 2, 59))
    assert due(since, real_datetime(2026, 11, 9, 3, 0))
    assert due(since, real_datetime(2026, 11, 9, 9, 30))  # the app was down at 3:00: the first tick after it
    assert due(since, real_datetime(2026, 11, 12, 18, 0))
    assert not due("2026-11-09T01:00:00", real_datetime(2026, 11, 9, 2, 0))  # held after midnight: the same night
    assert due("2026-11-09T01:00:00", real_datetime(2026, 11, 9, 4, 0))
    assert not due("2026-11-09T03:30:00", real_datetime(2026, 11, 9, 4, 0))  # held at 3:30: the next night
    assert due(None, real_datetime(2026, 11, 9, 3, 10)) and not due(None, real_datetime(2026, 11, 9, 9, 0))
    assert not due("garbage", real_datetime(2026, 11, 9, 9, 0))


@pytest.fixture
def clean():
    def reset():
        with session_scope() as db:
            settings_store.set_setting(db, jobs.HELD_FOLLOW_UP, False)
            settings_store.set_setting(db, jobs.HELD_FOLLOW_UP_SINCE, None)
    reset()
    yield
    reset()


def _at(monkeypatch, when):
    class At(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return when

    monkeypatch.setattr(jobs, "datetime", At)


def test_a_missed_night_runs_at_the_next_tick(clean, monkeypatch):
    followed = []
    monkeypatch.setattr(jobs, "_follow_up", lambda db, changed=True, accepted=None, **kw: followed.append(accepted))
    _at(monkeypatch, real_datetime(2026, 11, 8, 14, 0))
    with session_scope() as db:
        jobs.hold_follow_up(db, [5])
    _at(monkeypatch, real_datetime(2026, 11, 8, 15, 0))
    with session_scope() as db:
        jobs.hold_follow_up(db, [6])  # held again later: the first time counts
        assert settings_store.get_setting(db, jobs.HELD_FOLLOW_UP_SINCE) == "2026-11-08T14:00:00"
    jobs._held_follow_up_at_night()
    assert followed == []
    _at(monkeypatch, real_datetime(2026, 11, 9, 10, 0))  # the app was down from 2:00 to 9:59
    jobs._held_follow_up_at_night()
    assert followed == [[5, 6]]
    with session_scope() as db:
        assert not settings_store.get_setting(db, jobs.HELD_FOLLOW_UP)
        assert not settings_store.get_setting(db, jobs.HELD_FOLLOW_UP_SINCE)


def test_scan_tonight_waits_for_the_next_night_when_chosen_at_three():
    """The setup wizard's "scan tonight" chosen at 3:xx scanned at once (held_follow_up_due counts
    the whole hour); ``first_night_due`` waits for the next 3:00. The Dump follow-up keeps the hour (above)."""
    due = jobs.first_night_due
    assert not due("2026-11-26T03:20:00", real_datetime(2026, 11, 26, 3, 21))
    assert not due("2026-11-26T03:20:00", real_datetime(2026, 11, 27, 2, 59))
    assert due("2026-11-26T03:20:00", real_datetime(2026, 11, 27, 3, 0))
    assert not due("2026-11-26T02:30:00", real_datetime(2026, 11, 26, 2, 59))
    assert due("2026-11-26T02:30:00", real_datetime(2026, 11, 26, 3, 0))  # before 3:00: the same night
    assert due("2026-11-26T14:00:00", real_datetime(2026, 11, 28, 12, 0))  # the app was down at 3:00
    assert due(None, real_datetime(2026, 11, 26, 3, 5)) and not due("garbage", real_datetime(2026, 11, 26, 9, 0))
    assert jobs.held_follow_up_due("2026-11-26T03:20:00", real_datetime(2026, 11, 26, 3, 21))  # unchanged


def test_scan_tonight_tick_uses_the_next_night(monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, *a, **kw: queued.append(job_type))
    with session_scope() as db:
        settings_store.set_setting(db, jobs.SCAN_TONIGHT, "2026-11-26T03:20:00")
    try:
        _at(monkeypatch, real_datetime(2026, 11, 26, 3, 40))
        jobs._scan_tonight()
        assert queued == []
        _at(monkeypatch, real_datetime(2026, 11, 27, 3, 1))
        monkeypatch.setattr(jobs, "enqueue", lambda *_: None)
        jobs._scan_tonight()
        with session_scope() as db:
            assert settings_store.get_setting(db, jobs.SCAN_TONIGHT)
        monkeypatch.setattr(jobs, "enqueue", lambda job_type: queued.append(job_type) or 1)
        jobs._scan_tonight()
        assert queued == ["scan"]
        with session_scope() as db:
            assert settings_store.get_setting(db, jobs.SCAN_TONIGHT) is None
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, jobs.SCAN_TONIGHT, None)
