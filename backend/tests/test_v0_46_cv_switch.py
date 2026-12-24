"""0.46: "Use ComicVine automatically" (setting ``comicvine_auto``) is ONE global switch. Off:
no automatic path sends a ComicVine request (ai_fill in both orders, the metadata job for new comics and its retries,
series texts, fill_creators / fill_descriptions from ComicVine, check_new_volumes, the story-arc list, follow-up
queueing); the owner's own ComicVine actions (match dialog, editor fields, series describe, releases, the key test)
still ask. On: nothing changes. Enforced in ``ComicVine._get`` for every client not made with ``manual=True``.

Nothing talks to ComicVine: ``comicvine.httpx.get`` is faked and every request is counted, as in the 0.45's
proof (tests/test_comicvine_ban.py). Made-up names only."""

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.api import admin, comics, library, manage
from app.db import session_scope
from app.models import Comic, Series, Tag, User
from app.services import ai_fill, comicvine, releases, upgrades
from tests.test_comicvine_ban import FakeResponse, Ctx
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

KEY = "switch-test-key-0001"
VOLUME = {"id": 4601, "name": "Switch Saga", "start_year": "2001", "count_of_issues": 3, "publisher": {"name": "Pub"},
          "deck": "A deck.", "description": "<p>Series text.</p>", "site_detail_url": "https://example.org/v",
          "people": [{"name": "Sam Writer", "count": 3}]}
ISSUE = {"id": 9901, "issue_number": "1", "name": "One", "cover_date": "2001-05-01",
         "volume": {"id": 4601, "name": "Switch Saga"}, "description": "<p>Issue text long enough to count.</p>",
         "site_detail_url": "https://example.org/i", "person_credits": [{"name": "Sam Writer", "role": "writer"}],
         "character_credits": []}


def _answer(url: str) -> FakeResponse:
    if "/search" in url:
        results = [VOLUME]
    elif "/volume/" in url:
        results = VOLUME
    elif "/issue/" in url:
        results = ISSUE
    elif "/story_arc/" in url:
        results = {"id": 77, "name": "Arc", "issues": [{"id": 9901}]}
    else:  # issues lists
        results = [ISSUE]
    return FakeResponse(200, {"status_code": 1, "error": "OK", "results": results})


@pytest.fixture
def cv(monkeypatch):
    """A fake ComicVine counting every request; the key set, every automatic ComicVine setting on except the global
    switch (each test sets it); the ComicVine cache emptied so nothing is answered from it."""
    from app.models import CvCache

    monkeypatch.setattr(comicvine, "MIN_INTERVAL", 0)
    monkeypatch.setattr(comicvine, "_seeded", True)
    monkeypatch.setattr(comicvine, "_by_resource", comicvine.defaultdict(comicvine.deque))
    monkeypatch.setattr(comicvine, "_save_requests", lambda: None)
    # the shared database holds other tests' pending comics: no budget or pause of theirs decides here
    monkeypatch.setattr(comicvine, "_all", comicvine.deque())
    monkeypatch.setattr(comicvine, "hourly_total", lambda: 100000)
    monkeypatch.setattr(comicvine, "window_total", lambda: 100000)
    monkeypatch.setattr(comicvine, "HOURLY_BUDGET", 100000)
    monkeypatch.setattr(comicvine, "_paused_until", 0.0)
    monkeypatch.setattr(comicvine, "_pause_reason", "")
    monkeypatch.setattr(comicvine, "_key_rejected", "")
    monkeypatch.setattr(comicvine, "_pause_loaded", True)
    monkeypatch.setattr(ai_fill, "backing_off", lambda: False)
    sent: list[str] = []

    def fake_get(url, **_kw):
        sent.append(url)
        return _answer(url)

    monkeypatch.setattr(comicvine.httpx, "get", fake_get)
    with session_scope() as db:
        before = settings_store.get_setting(db, "auto_ai_fill")
        db.execute(delete(CvCache))
        for k, v in (("comicvine_api_key", KEY), ("cv_series_descriptions", True), ("track_new_volumes", True),
                     ("metadata_order", "ai_first"), ("auto_ai_fill", True)):
            settings_store.set_setting(db, k, v)
    yield sent
    with session_scope() as db:
        db.execute(delete(CvCache))
        for k, v in (("comicvine_api_key", ""), ("cv_series_descriptions", False), ("track_new_volumes", True),
                     ("comicvine_auto", True), (comicvine.PAUSE_SETTING, {}), ("_cv_deferred", []),
                     ("auto_ai_fill", before), ("metadata_order", "ai_first")):
            settings_store.set_setting(db, k, v)


def _switch(on: bool) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_auto", on)


_made = [0]


def _world(libs) -> dict:  # noqa: F811
    """Work for every automatic ComicVine path: a new comic waiting for its match, a linked comic without creators
    and without a description, a linked series without a text, a story arc."""
    _made[0] += 1
    name = f"Switch Saga {chr(64 + _made[0])}"  # one series per test: the database is shared
    with session_scope() as db:
        db.execute(delete(Tag).where(Tag.name == "Switch Arc"))
        new = import_file(db, make_cbz(libs / "Comics" / name / f"{name} 002 (2001) new.cbz"))
        new.series_name, new.number, new.format, new.meta_status = name, "2", "issue", "pending"
        linked = import_file(db, make_cbz(libs / "Comics" / name / f"{name} 001 (2001) linked.cbz"))
        linked.series_name, linked.number, linked.format, linked.meta_status = name, "1", "issue", "matched"
        linked.cv_volume_id, linked.cv_issue_id, linked.summary, linked.creators_json = 4601, 9901, None, "{}"
        db.flush()
        series = db.get(Series, linked.series_id)
        series.cv_volume_id, series.description = 4601, None
        tag = Tag(name="Switch Arc", kind="arc", cv_id=77)
        linked.tags.append(tag)  # an arc without a comic in the library is none of an ordinary user's
        db.commit()
        return {"new": new.id, "linked": linked.id, "series": series.id, "tag": tag.id,
                "user": db.scalar(select(User)).id}


def _ai(monkeypatch) -> None:
    """A switched-on AI that answers without the year, publisher and writer (so "ai_first" would want ComicVine)."""
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr("app.services.ai.suggest", lambda s, c, plan=None: {
        "title": "AI title", "year": None, "month": None, "publisher": None, "summary": "AI text.", "writer": [],
        "artist": [], "confidence": 0.8})
    monkeypatch.setattr("app.services.ai_comicvine._ask", lambda *a, **kw: {"choice": None, "confidence": 0})


def _every_automatic_path(world: dict, monkeypatch, everything: bool = True) -> dict:
    """Runs every automatic ComicVine caller once; returns what each said. ``everything`` False: the metadata job
    only for this test's comic (the shared database holds other tests' pending comics)."""
    out = {}
    if everything:
        out["metadata"] = jobs.HANDLERS["metadata"](Ctx(), {})
        out["metadata_retry"] = jobs.HANDLERS["metadata"](Ctx(), {"include_errors": True})
    out["metadata_ids"] = jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": [world["new"]]})
    out["fill_creators"] = jobs.HANDLERS["fill_creators"](Ctx(), {})
    out["fill_descriptions"] = jobs.HANDLERS["fill_descriptions"](Ctx(), {"source": "comicvine", "min_words": 7,
                                                                          "include": ["empty", "short"]})
    with session_scope() as db:
        monkeypatch.setattr(releases, "due_series", lambda db, force=False: [db.get(Series, world["series"])])
        out["check_new_volumes"] = jobs.HANDLERS["check_new_volumes"](Ctx(), {"force": True})
        out["series_texts"] = jobs._fill_series_descriptions(db, comicvine.ComicVine(KEY))
        db.commit()
        out["arc"] = library.arc_missing(world["tag"], db, db.get(User, world["user"]))
    for order in ("ai_first", "comicvine_first"):
        with session_scope() as db:
            settings_store.set_setting(db, "metadata_order", order)
            c = db.get(Comic, world["new"])
            c.meta_status, c.title, c.summary, c.year, c.publisher_name = "pending", None, None, None, None
        out[f"ai_fill_{order}"] = jobs.HANDLERS["ai_fill"](Ctx(), {})
    return out


def test_with_the_switch_off_no_automatic_path_sends_a_request(libs, cv, monkeypatch):  # noqa: F811
    _switch(False)
    world = _world(libs)
    _ai(monkeypatch)
    out = _every_automatic_path(world, monkeypatch)
    assert cv == [], cv  # not one ComicVine request from any automatic path
    for job in ("metadata", "metadata_retry", "metadata_ids", "fill_creators", "fill_descriptions",
                "check_new_volumes"):
        assert out[job] == f"Not run: {comicvine.AUTO_OFF_MESSAGE}", (job, out[job])
    assert out["series_texts"] == 0
    assert out["arc"]["status"] == "error" and out["arc"]["message"] == comicvine.AUTO_OFF_MESSAGE
    with session_scope() as db:
        new = db.get(Comic, world["new"])
        assert new.meta_status == "ai" and new.summary == "AI text."  # the AI filled it alone, never marked "error"
        assert not new.cv_pending  # nothing waits for ComicVine either
        assert db.get(Series, world["series"]).description is None


def test_with_the_switch_off_nothing_queues_comicvine_work(libs, cv, monkeypatch):  # noqa: F811
    _switch(False)
    _world(libs)
    queued: list[str] = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append(job_type) or 1)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local"}])
    with session_scope() as db:
        jobs._follow_up(db)
    assert "metadata" not in queued and "ai_fill" in queued  # the AI takes the comic the metadata job would have
    assert not jobs.new_volumes_due()
    with session_scope() as db:
        user = db.scalar(select(User))
        settings_store.set_setting(db, "track_new_volumes", False)
        admin.put_settings({"comicvine_api_key": "switch-test-key-0002", "track_new_volumes": True}, db, user)
    assert "metadata" not in queued and "check_new_volumes" not in queued
    with pytest.raises(HTTPException) as exc:  # Admin -> "Fetch metadata"
        manage.start_job(manage.JobIn(type="metadata", params={}), None)
    assert exc.value.status_code == 400 and exc.value.detail == comicvine.AUTO_OFF_MESSAGE
    with session_scope() as db, pytest.raises(HTTPException) as exc:  # Admin -> Updates: descriptions from ComicVine
        admin.fill_descriptions(admin.FillDescriptions(source="comicvine"), db, db.scalar(select(User)))
    assert exc.value.detail == comicvine.AUTO_OFF_MESSAGE
    with session_scope() as db:
        task = next(t for t in upgrades.report(db) if t["key"] == "creators")
        assert task["blocked"] == comicvine.AUTO_OFF_MESSAGE
    assert cv == []


def test_with_the_switch_off_the_owners_own_actions_still_ask(libs, cv):  # noqa: F811
    _switch(False)
    world = _world(libs)
    with session_scope() as db:
        user = db.get(User, world["user"])
        assert manage.cv_search("Switch Saga", db, user)[0]["id"] == 4601  # the match dialog
        assert manage.cv_issues(4601, db, user)
        assert comics.comicvine_fields(world["linked"], db=db, user=user)["issue_id"] == 9901  # the editor
        assert library.describe_series(world["series"], db=db, user=user)["source"] == "comicvine"
        assert library.series_releases(world["series"], db, user)["status"] != "unmatched"
        assert admin.test_comicvine(admin.CvTest(), db, user) == {"ok": True}
    assert len(cv) >= 5


def test_an_automatic_client_gets_cached_answers_only(cv):
    _switch(False)
    automatic = comicvine.ComicVine(KEY)
    with pytest.raises(comicvine.ComicVineOff):
        automatic.volume(4601)
    assert cv == []
    assert comicvine.ComicVine(KEY, manual=True).volume(4601)["id"] == 4601  # the owner's action: asked, cached
    assert automatic.volume(4601)["id"] == 4601  # from the cache: still no request of its own
    assert len(cv) == 1
    assert comicvine.is_off(comicvine.ComicVineOff()) and not comicvine.is_limit(comicvine.ComicVineOff())


def test_with_the_switch_on_nothing_changes(libs, cv, monkeypatch):  # noqa: F811
    _switch(True)
    world = _world(libs)
    _ai(monkeypatch)
    out = _every_automatic_path(world, monkeypatch, everything=False)
    for job in ("metadata_ids", "fill_creators", "fill_descriptions", "check_new_volumes"):
        assert not out[job].startswith("Not run"), (job, out[job])
    assert out["arc"]["status"] != "error"
    asked = {u.split("/api/", 1)[1].split("/", 1)[0] for u in cv}
    assert {"search", "volume", "issue", "story_arc"} <= asked, asked
    with session_scope() as db:
        assert db.get(Series, world["series"]).description  # the series text came from ComicVine
    queued: list[str] = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append(job_type) or 1)
    with session_scope() as db:
        c = db.get(Comic, world["new"])
        c.meta_status = "pending"
        db.commit()
        jobs._follow_up(db)
    # 0.46: "ComicVine first" (the order the paths above left) with an AI: the AI fill asks ComicVine first
    assert "ai_fill" in queued and "metadata" not in queued
    queued.clear()
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [])  # no AI: the metadata job matches it
    with session_scope() as db:
        jobs._follow_up(db)
    assert "metadata" in queued
    assert manage.start_job(manage.JobIn(type="metadata", params={}), None) == {"job_id": 1}
