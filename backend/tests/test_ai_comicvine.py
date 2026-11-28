"""0.12: ComicVine's facts, the AI picking the right ComicVine book; the AI alone when nothing fits.

0.46: this is the "comicvine_first" order (the default became "ai_first": tests/test_v0_46_ai_first.py)."""

import json

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.api.admin import put_settings
from app.db import session_scope
from app.models import Comic, User
from app.services import ai_comicvine, ai_fill, comicvine
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def comicvine_first():
    with session_scope() as db:
        settings_store.set_setting(db, "metadata_order", "comicvine_first")
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "metadata_order", "ai_first")


class Ctx:
    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        pass


class FakeCv:
    def __init__(self, *a, **kw):
        pass

    vols = {
        1990: {"id": 1990, "name": "Spirit Rider", "start_year": "1990", "count_of_issues": 94,
               "publisher": {"name": "Marvel"}, "deck": "The second volume of Spirit Rider."},
        2007: {"id": 2007, "name": "Spirit Rider", "start_year": "2007", "count_of_issues": 3,
               "publisher": {"name": "Marvel"}, "deck": "Trade paperback collections."},
    }

    def search_volumes(self, name):
        return list(self.vols.values())

    def find_issue(self, vid, number):
        year = self.vols[vid]["start_year"]
        return {"id": vid * 100 + int(float(number)), "issue_number": number, "name": f"Issue {number}",
                "cover_date": f"{year}-05-01"}

    def volume(self, vid):
        return self.vols[vid] | {"site_detail_url": f"https://cv/{vid}", "description": "Volume text."}

    def issue(self, iid):
        vid = iid // 100
        return {"id": iid, "issue_number": str(iid % 100), "name": "The Life and Death",
                "cover_date": f"{self.vols[vid]['start_year']}-05-01", "volume": {"id": vid, "name": "Spirit Rider"},
                "description": "<p>ComicVine text about the book.</p>", "site_detail_url": f"https://cv/i/{iid}",
                "person_credits": [{"name": "Daniel Way", "role": "writer"}], "character_credits": []}


def _setup(monkeypatch, answer):
    asked = []
    monkeypatch.setattr(comicvine, "ComicVine", FakeCv)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr(ai_comicvine, "_ask", lambda s, prompt, cover, system, schema: asked.append(prompt) or answer)
    monkeypatch.setattr(ai_comicvine, "describe", lambda s, context, what, cover=None: "An AI text from the facts.")
    monkeypatch.setattr("app.services.ai.suggest", lambda s, c: {
        "title": None, "year": None, "month": None, "publisher": None, "summary": "AI alone.",
        "writer": ["Guess Writer"], "artist": [], "confidence": 0.7})
    with session_scope() as db:
        put_settings({"comicvine_api_key": "key-for-test-123", "comicvine_auto": True, "auto_ai_fill": True}, db,
                     db.scalar(select(User)))
    return asked


def _comic(libs, name, year):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "SpiritRider" / name))
        c.series_name, c.number, c.number_value, c.year, c.format = "Spirit Rider", "2", 2.0, year, "tpb"
        c.meta_status, c.summary = "pending", None
        db.commit()
        return c.id


def test_a_confident_pick_takes_comicvine_facts_and_an_ai_description(libs, monkeypatch):  # noqa: F811
    asked = _setup(monkeypatch, {"choice": "c1", "use_issue": True, "confidence": 0.9, "reason": "trade 2007"})
    cid = _comic(libs, "Spirit Rider Vol. 02 (2007).cbz", 2007)
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert "with ComicVine facts" in msg
    assert "Spirit Rider" in asked[0] and "c1" in asked[0]  # the AI saw the candidates
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.cv_volume_id in (1990, 2007) and c.meta_source == "comicvine+ai:local"
        assert c.summary == "An AI text from the facts."
        assert "Daniel Way" in json.loads(c.creators_json).get("writer", [])
    with session_scope() as db:  # leave the key off for the other tests
        put_settings({"comicvine_api_key": ""}, db, db.scalar(select(User)))


def test_no_confident_pick_falls_back_to_the_ai_alone(libs, monkeypatch):  # noqa: F811
    _setup(monkeypatch, {"choice": None, "use_issue": False, "confidence": 0.9, "reason": "a TPB, not issue #2"})
    cid = _comic(libs, "Spirit Rider Vol. 02 (2014).cbz", 2014)
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.cv_volume_id is None and c.meta_status == "ai" and c.summary == "AI alone."
        put_settings({"comicvine_api_key": ""}, db, db.scalar(select(User)))


def test_a_low_confidence_pick_is_not_used(monkeypatch):
    comic = Comic(file_name="x.cbz", path="/x.cbz", series_name="Spirit Rider", number="2", year=2007, format="tpb",
                  page_count=100, file_size=1)
    monkeypatch.setattr(ai_comicvine, "_ask", lambda *a, **kw: {"choice": "c1", "use_issue": True, "confidence": 0.3,
                                                                "reason": None})
    monkeypatch.setattr(ai_comicvine, "_context", lambda c: "{}")
    assert ai_comicvine.pick({"ai_send_cover": False}, comic, [{"key": "c1", "volume_id": 1, "issue": {"id": 5}}]) is None


def test_a_comicvine_limit_fills_with_the_ai_alone_and_goes_on(libs, monkeypatch):  # noqa: F811
    """A rate-limit or budget pause (not a ban) stopped the whole job at the first comic, so the
    AI-alone work for new comics waited on ComicVine's budget. Now every comic is filled by the AI alone and marked
    (cv_pending), like during a ban; nothing is deferred."""
    _setup(monkeypatch, {"choice": "c1", "use_issue": True, "confidence": 0.9, "reason": None})
    asked = []

    def limited(self, name):
        asked.append(name)
        raise comicvine.ComicVineLimit()

    monkeypatch.setattr(FakeCv, "search_volumes", limited)
    deferred = []
    monkeypatch.setattr(jobs, "defer_for_comicvine", lambda db, t, p: deferred.append(t) or " (continues later)")
    a = _comic(libs, "Spirit Rider Vol. 03 (2008).cbz", 2008)
    b = _comic(libs, "Spirit Rider Vol. 04 (2009).cbz", 2009)
    try:
        msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
        assert not msg.startswith("Stopped") and not deferred and asked
        with session_scope() as db:
            for cid in (a, b):
                c = db.get(Comic, cid)
                assert c.meta_status == "ai" and c.summary == "AI alone." and c.cv_pending is True
    finally:
        with session_scope() as db:
            for cid in (a, b):
                db.get(Comic, cid).cv_pending = False
            put_settings({"comicvine_api_key": ""}, db, db.scalar(select(User)))


def test_a_budget_pause_sends_nothing_and_the_ai_fills_alone(libs, monkeypatch):  # noqa: F811
    """Our own budget paused ComicVine (reason ""): no request at all, every comic filled by the AI alone."""
    _setup(monkeypatch, {"choice": "c1", "use_issue": True, "confidence": 0.9, "reason": None})
    asked = []
    monkeypatch.setattr(FakeCv, "search_volumes", lambda self, name: asked.append(name) or [])
    comicvine.pause(600)
    cid = _comic(libs, "Spirit Rider Vol. 05 (2010).cbz", 2010)
    try:
        msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
        assert asked == [] and not msg.startswith("Stopped")
        with session_scope() as db:
            c = db.get(Comic, cid)
            assert c.meta_status == "ai" and c.cv_pending is True
    finally:
        with session_scope() as db:
            db.get(Comic, cid).cv_pending = False
            put_settings({"comicvine_api_key": ""}, db, db.scalar(select(User)))
