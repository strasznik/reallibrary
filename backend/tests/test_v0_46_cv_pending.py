"""0.46: the comics ai_fill marks ``cv_pending`` (ComicVine was wanted after the AI but could not be asked) really
wait for ComicVine: the job ``cv_pending_fill`` asks it, fill-only, a few comics an hour, only while ComicVine is
used automatically, not paused, and the AI fill can run; with the switch off nothing is queued and no request is
sent. Diagnostics shows the count. No real AI or ComicVine call: ``ComicVine._get`` / ``httpx`` are refused and
counted, ``ai_comicvine.match`` is replaced where a match is wanted."""

import json
import time

import httpx
import pytest
from sqlalchemy import delete, select, update

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Job
from app.services import ai_comicvine, ai_fill, comicvine, cv_pending, health
from tests.test_ai_comicvine import Ctx
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def waiting(monkeypatch):
    sent: list = []

    def refuse(*a, **kw):
        sent.append(a[:2])
        raise httpx.ConnectError("no network in tests")

    monkeypatch.setattr(httpx, "get", refuse)
    monkeypatch.setattr(httpx.Client, "send", refuse)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr(ai_fill, "ai_available", lambda db: True)
    monkeypatch.setattr(cv_pending, "other_ai_waiting", lambda db: False)
    with session_scope() as db:
        db.execute(update(Comic).values(cv_pending=False))
        db.execute(delete(Job).where(Job.type == cv_pending.JOB))
        settings_store.set_setting(db, "comicvine_api_key", "cvpending-key-0001")
        settings_store.set_setting(db, "comicvine_auto", True)
        settings_store.set_setting(db, cv_pending.LAST, None)
    made: list[int] = []
    yield {"sent": sent, "made": made}
    with session_scope() as db:
        db.execute(update(Comic).values(cv_pending=False).where(Comic.id.in_(made)))
        db.execute(delete(Job).where(Job.type == cv_pending.JOB))
        settings_store.set_setting(db, "comicvine_api_key", "")
        settings_store.set_setting(db, cv_pending.LAST, None)


def _marked(libs, state, name, *, year=None, writer=None, web_recheck=False) -> int:  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Cvpending Saga" / name))
        c.series_name, c.number, c.number_value, c.format = "Cvpending Saga", "3", 3.0, "issue"
        c.meta_status, c.meta_source, c.cv_pending, c.web_recheck = "ai", "ai:local", True, web_recheck
        c.year, c.publisher_name = year, "Some Press"
        c.creators_json = json.dumps({"writer": [writer]} if writer else {})
        db.commit()
        state["made"].append(c.id)
        return c.id


def test_switch_off_sends_nothing_and_queues_nothing(libs, waiting, monkeypatch):  # noqa: F811
    cid = _marked(libs, waiting, "Cvpending 001.cbz")
    asked = []
    monkeypatch.setattr(ai_comicvine, "match", lambda *a, **k: asked.append(1) or True)
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_auto", False)
        assert cv_pending.why_not(db) == cv_pending.OFF
    assert cv_pending.queue_if_due() is None
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.type == cv_pending.JOB)) is None
        out = cv_pending.run(db, Ctx())
        assert out.startswith("Not run:")
        assert db.get(Comic, cid).cv_pending  # still waiting
        status = cv_pending.status(db)
        assert status["count"] >= 1 and "not used automatically" in status["reason"]
        settings_store.set_setting(db, "comicvine_auto", True)
        settings_store.set_setting(db, "comicvine_api_key", "")
        assert cv_pending.why_not(db) == cv_pending.OFF  # no key either
    assert not asked and waiting["sent"] == []


def test_the_pass_asks_fill_only_and_clears_the_marks(libs, waiting, monkeypatch):  # noqa: F811
    open_id = _marked(libs, waiting, "Cvpending 002.cbz")  # year and writer empty: asked
    done_id = _marked(libs, waiting, "Cvpending 003.cbz", year=2001, writer="Wanda Writer")  # nothing left open
    nofit_id = _marked(libs, waiting, "Cvpending 004.cbz", year=2002)  # writer empty: asked, nothing fits
    ban_id = _marked(libs, waiting, "Cvpending 005.cbz", web_recheck=True)  # the web check's, never this job's
    calls = []

    def match(db, cv, settings, comic, still=None, overwrite=True):
        calls.append((comic.id, overwrite))
        if comic.id == open_id:
            comic.year = 2003  # what apply_cv(overwrite=False) would fill
            db.commit()
            return True
        return False

    monkeypatch.setattr(ai_comicvine, "match", match)
    assert cv_pending.queue_if_due() is not None
    assert cv_pending.queue_if_due() is None  # one run queued, and an hour between runs
    with session_scope() as db:
        assert ban_id not in list(db.scalars(cv_pending.waiting_query()))
        out = cv_pending.run(db, Ctx())
        assert "1 matched, 1 not found, 1 with nothing left open" in out
    assert sorted(calls) == [(open_id, False), (nofit_id, False)]  # fill-only, the filled one not asked
    with session_scope() as db:
        assert [db.get(Comic, i).cv_pending for i in (open_id, done_id, nofit_id, ban_id)] == [False, False, False,
                                                                                                True]
        assert db.get(Comic, open_id).year == 2003
    assert waiting["sent"] == []


def test_a_refusal_stops_the_run_and_keeps_the_marks(libs, waiting, monkeypatch):  # noqa: F811
    first = _marked(libs, waiting, "Cvpending 006.cbz")
    second = _marked(libs, waiting, "Cvpending 007.cbz")
    calls = []

    def limited(db, cv, settings, comic, still=None, overwrite=True):
        calls.append(comic.id)
        raise comicvine.ComicVineLimit()

    monkeypatch.setattr(ai_comicvine, "match", limited)
    with session_scope() as db:
        out = cv_pending.run(db, Ctx())
        assert out.startswith("Stopped:") and calls == [first]
        assert db.get(Comic, first).cv_pending and db.get(Comic, second).cv_pending
    # paused: not queued, and a run sends nothing
    monkeypatch.setattr(comicvine, "paused_until", lambda: time.time() + 600)
    with session_scope() as db:
        assert cv_pending.why_not(db) == cv_pending.PAUSED
        assert cv_pending.run(db, Ctx()).startswith("Not run:")
    assert calls == [first] and waiting["sent"] == []


def test_diagnostics_and_job_wiring(libs, waiting):  # noqa: F811
    _marked(libs, waiting, "Cvpending 008.cbz")
    with session_scope() as db:
        row = next(c for c in health.run_checks(db) if c["key"] == "cv_pending")
    assert row["count"] >= 1 and row["detail"] == ""  # it can ask: the page says it asks by itself
    assert cv_pending.JOB in jobs.AI_LANE and cv_pending.JOB in jobs.AUTO_RESUME
    assert cv_pending.JOB not in jobs.FILE_CHANGING and cv_pending.JOB in jobs.JOB_LABELS
