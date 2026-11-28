"""0.50/A3: the AI + web check
of series runs for Dump frames of collected editions and for library series (services/run_check.py). No AI is
called: ``run_check.ask`` is replaced by a fake that answers from the question; the providers that "can search" are
a made-up settings dict. Made-up names only."""

import json
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import AiFrameSuggestion, Job, OrganizeItem, RunCheck, Series
from app.services import run_check, web_search
from app.services.library import assign_series
from tests.test_ai_comicvine import Ctx
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib, _dump_tpbs, _groups

SOURCE = {"url": "https://example.org/grimx-runs", "title": "Grimx runs"}
FAKE = [{"_provider_id": "fake-web", "ai_provider": "openai", "_web_search": True}]


@pytest.fixture
def ai(monkeypatch):
    """The fake AI: a frame or series named in ``state["split"]`` is two runs (by the files' years: up to 2012 /
    later), everything else one run. Every question is recorded."""
    state = {"asked": [], "split": set(), "split_by": {}, "contexts": []}

    def ask(settings, context):
        name = (context.get("frame") or context.get("series") or {}).get("series") or \
            (context.get("series") or {}).get("name")
        state["asked"].append(name)
        state["contexts"].append(context)
        files = context["files"]
        if name in state["split"] or name in state["split_by"]:
            upto = state["split_by"].get(name, 2012)
            early = [f["id"] for f in files if (f.get("year") or f.get("proposal", {}).get("year") or 0) <= upto]
            late = [f["id"] for f in files if f["id"] not in early]
            return {"same_run": False, "notes": "Two numberings.", "_web": {"fields": ["runs"], "sources": [SOURCE]},
                    "runs": [{"name": name, "start_year": 2010, "file_ids": early, "collects": "#1-12",
                              "evidence_url": SOURCE["url"], "same_run_as_library_series_id": None},
                             {"name": name, "start_year": 2016, "file_ids": late, "collects": "#1-6",
                              "evidence_url": SOURCE["url"], "same_run_as_library_series_id": None}]}
        return {"same_run": True, "runs": None, "notes": "One run.", "_web": {"fields": ["runs"], "sources": [SOURCE]}}

    monkeypatch.setattr(run_check, "ask", ask)
    monkeypatch.setattr(run_check, "web_providers", lambda db: list(FAKE))
    monkeypatch.setattr(run_check, "owner_providers", lambda db: list(FAKE))
    monkeypatch.setattr(run_check, "other_ai_waiting", lambda db, me: False)
    monkeypatch.setattr(web_search, "skipped", lambda: None)
    with session_scope() as db:
        settings_store.set_setting(db, run_check.SETTING, True)
        settings_store.set_setting(db, run_check.DUE, None)
    yield state
    with session_scope() as db:
        settings_store.set_setting(db, run_check.DUE, None)
        db.execute(delete(Job).where(Job.type.in_(run_check.JOBS)))


def test_which_editions_need_a_check():
    tpb = {"format": "tpb", "name": "Grimx"}
    assert run_check.need_reason([tpb | {"number": 1, "year": 2010}, tpb | {"number": 2, "year": 2016}]) == "spread"
    assert run_check.need_reason([tpb | {"number": 1, "year": 2010}, tpb | {"number": 2, "year": 2012}]) is None
    assert run_check.need_reason([tpb | {"number": None, "year": 2010}, tpb | {"number": 2, "year": 2011}]) \
        == "unnumbered"
    assert run_check.need_reason([tpb | {"number": 1, "year": 2010, "name": "Grimx"},
                                  tpb | {"number": 2, "year": 2011, "name": "Grimx Unleashed"}]) == "titles"
    # "The Punisher" and "Punisher" are one name
    assert run_check.need_reason([tpb | {"number": 1, "year": 2010, "name": "The Grimx"},
                                  tpb | {"number": 2, "year": 2011}]) is None
    issue = {"format": "issue", "name": "Grimx"}
    assert run_check.need_reason([issue | {"number": 1, "year": 2010}, issue | {"number": 2, "year": 2020}]) is None
    assert run_check.need_reason([tpb | {"number": 1, "year": 2010}]) is None  # one book


GRIM = [("v01 - First", "1", 2010), ("v02 - Second", "2", 2012), ("v03 - Third", "3", 2016)]


def _frame(db, libs, name, specs=GRIM):  # noqa: F811
    tpbs = _dump_tpbs(db, libs, name, specs)
    g = _groups(db, tpbs)
    assert len({g[c.id] for c in tpbs}) == 1  # the rule keeps it one frame (in order, no repeat)
    items = [db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)) for c in tpbs]
    return g[tpbs[0].id], [i.id for i in items], [c.id for c in tpbs]


def test_the_frame_check_stores_its_answer_and_proposes_the_split(libs, ai):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        key, item_ids, _ = _frame(db, libs, "Grimx")
        _frame(db, libs, "Calmx")
    ai["split"].add("Grimx")
    msg = jobs.HANDLERS[run_check.JOB_FRAMES](Ctx(), {})
    assert "several runs" in msg and "Grimx" in ai["asked"] and "Calmx" in ai["asked"]
    with session_scope() as db:
        row = db.scalar(select(RunCheck).where(RunCheck.kind == "frame", RunCheck.frame_key == key))
        assert row.status == "ready" and row.verdict == "several" and row.suggestion_id
        payload = json.loads(row.payload_json)
        assert payload["web"]["sources"][0]["url"] == SOURCE["url"] and len(payload["runs"]) == 2
        suggestion = db.get(AiFrameSuggestion, row.suggestion_id)
        assert suggestion.status == "ready" and json.loads(suggestion.payload_json)["runs"]
        # nothing changed by itself: the proposals keep no start year
        assert all(db.get(OrganizeItem, i).run_year is None for i in item_ids)
    asked = len(ai["asked"])
    jobs.HANDLERS[run_check.JOB_FRAMES](Ctx(), {})
    assert len(ai["asked"]) == asked  # answered frames are not asked again while they stay the same
    client = _admin_client(app)
    page = client.get("/api/dump", headers=H).json()
    shown = page["run_checks"][key]
    assert shown["needed"] == "spread" and shown["check"]["verdict"] == "several" and shown["check"]["runs"] == 2
    assert shown["check"]["sources"][0]["url"] == SOURCE["url"]
    calm = [k for k, v in page["run_checks"].items() if "calmx" in k]
    assert calm and page["run_checks"][calm[0]]["check"]["verdict"] == "one"
    listed = [s for s in client.get("/api/dump/ai-frames", headers=H).json() if s["id"] == row.suggestion_id]
    assert listed and listed[0]["payload"]["runs"]
    # the one click: the existing AI split
    res = client.post(f"/api/dump/ai-frames/{row.suggestion_id}/split", headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        years = sorted(db.get(OrganizeItem, i).run_year for i in item_ids)
        assert years == [2010, 2010, 2016]


def test_an_unchecked_frame_needs_the_confirm(libs, ai, monkeypatch):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        _key, item_ids, _ = _frame(db, libs, "Waitx")
    sent = []
    monkeypatch.setattr(jobs, "enqueue", lambda job, params=None, **kw: sent.append((job, params)) or 1)
    client = _admin_client(app)
    page = client.get("/api/dump", headers=H).json()
    assert page["run_check_available"] is True
    res = client.post("/api/dump/apply", json={"item_ids": item_ids}, headers=H)
    assert res.status_code == 428 and res.json()["detail"] == run_check.UNCHECKED and not sent
    res = client.post("/api/dump/apply", json={"item_ids": item_ids, "unchecked_ok": True}, headers=H)
    assert res.status_code == 200 and sent[0][0] == "dump_apply"
    # switched off: nothing is checked, nothing is asked before an accept
    with session_scope() as db:
        settings_store.set_setting(db, run_check.SETTING, False)
    sent.clear()
    assert client.post("/api/dump/apply", json={"item_ids": item_ids}, headers=H).status_code == 200
    with session_scope() as db:
        settings_store.set_setting(db, run_check.SETTING, True)


def test_a_checked_frame_is_accepted_without_a_question(libs, ai, monkeypatch):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        _key, item_ids, _ = _frame(db, libs, "Fine")
    jobs.HANDLERS[run_check.JOB_FRAMES](Ctx(), {})
    monkeypatch.setattr(jobs, "enqueue", lambda job, params=None, **kw: 1)
    client = _admin_client(app)
    assert client.post("/api/dump/apply", json={"item_ids": item_ids}, headers=H).status_code == 200


def test_the_budget_stops_the_job_until_tomorrow(libs, ai, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _frame(db, libs, "Budgx")
    monkeypatch.setattr(web_search, "budget_left", lambda db=None, job=None: False)
    msg = jobs.HANDLERS[run_check.JOB_FRAMES](Ctx(), {})
    assert msg.startswith("Waiting") and "Budgx" not in ai["asked"]
    with session_scope() as db:
        assert settings_store.get_setting(db, run_check.DUE)


def _library_series(db, name: str, specs, **flags) -> Series:
    lib = _comics_lib(db)
    sid = None
    for title, number, year in specs:
        comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {title} ({year}).cbz"))
        comic.series_name, comic.format, comic.year, comic.number, comic.number_value = name, "tpb", year, number, \
            float(number)
        comic.language, comic.title, comic.volume = "en", title, None
        if sid is None:
            assign_series(db, comic, lib)
            sid = comic.series_id
        else:
            comic.series_id = sid  # one series, as an accept before 0.50 made it
        db.flush()
    series = db.get(Series, sid)
    for k, v in flags.items():
        setattr(series, k, v)
    db.flush()
    return series


def test_library_series_are_checked_in_the_background_but_never_owner_merged_ones(libs, ai):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        free = _library_series(db, "Serx", GRIM)
        merged = _library_series(db, "Mergx", GRIM, name_locked=True, name_locked_by="merge")
        free_id, merged_id = free.id, merged.id
        comic_ids = sorted(c.id for c in run_check.series_comics(db, free))
    ai["split"] |= {"Serx", "Mergx"}
    msg = jobs.HANDLERS[run_check.JOB_SERIES](Ctx(), {})
    assert "library series" in msg and "Serx" in ai["asked"] and "Mergx" not in ai["asked"]
    with session_scope() as db:
        assert db.scalar(select(RunCheck).where(RunCheck.series_id == merged_id)) is None
        row = db.scalar(select(RunCheck).where(RunCheck.series_id == free_id))
        assert row.verdict == "several" and row.status == "ready"
        # a proposal only: the series still holds every book
        assert sorted(c.id for c in run_check.series_comics(db, db.get(Series, free_id))) == comic_ids
    asked = len(ai["asked"])
    jobs.HANDLERS[run_check.JOB_SERIES](Ctx(), {})
    assert "Serx" not in ai["asked"][asked:]  # checked: not again until its comics change
    client = _admin_client(app)
    detail = client.get(f"/api/series/{free_id}", headers=H).json()
    check = detail["run_check"]
    assert check["verdict"] == "several" and len(check["runs"]) == 2 and not check["stale"]
    assert check["sources"][0]["url"] == SOURCE["url"] and check["runs"][0]["books"]
    # the owner merged series: only on demand ("AI Assist")
    res = client.post(f"/api/series/{merged_id}/run-check", headers=H)
    assert res.status_code == 200 and res.json()["status"] == "pending"
    jobs.HANDLERS[run_check.JOB_OWNER](Ctx(), _owner_params())
    assert "Mergx" in ai["asked"]
    merged_check = client.get(f"/api/series/{merged_id}", headers=H).json()["run_check"]
    assert merged_check["verdict"] == "several" and merged_check["by"] == "fast-admin"


def _owner_params() -> dict:
    with session_scope() as db:
        job = db.scalar(select(Job).where(Job.type == run_check.JOB_OWNER).order_by(Job.id.desc()))
        return json.loads(job.params_json)


def test_the_split_applies_only_on_click(libs, ai):  # noqa: F811
    """A background answer waits for the owner's "Split" (0.63: the "AI Assist" click applies by itself,
    tests/test_v0_63_series_ai_apply.py)."""
    from app.main import app

    with session_scope() as db:
        series = _library_series(db, "Splx", GRIM)
        sid = series.id
    ai["split"].add("Splx")
    client = _admin_client(app)
    jobs.HANDLERS[run_check.JOB_SERIES](Ctx(), {})
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    check = {"id": view["id"]}
    assert view["verdict"] == "several"
    with session_scope() as db:  # nothing moved yet
        assert len(run_check.series_comics(db, db.get(Series, sid))) == 3
    res = client.post(f"/api/series/{sid}/run-check/{check['id']}/split", headers=H)
    assert res.status_code == 200, res.text
    out = res.json()
    assert len(out["series"]) == 1 and out["series"][0]["year"] == 2016 and out["series"][0]["count"] == 1
    with session_scope() as db:
        assert [c.year for c in run_check.series_comics(db, db.get(Series, sid))] == [2010, 2012]
        moved = db.get(Series, out["series"][0]["id"])
        assert moved.year_locked and moved.year_locked_by == "owner" and moved.key.endswith("@2016")
        assert db.get(RunCheck, check["id"]).decided == "split"
    # decided: a second click is refused
    assert client.post(f"/api/series/{sid}/run-check/{check['id']}/split", headers=H).status_code == 400


def test_budget_shares_keep_ten_percent_for_the_owner(libs):  # noqa: F811
    defaults = web_search.default_share_percents()
    assert defaults["dump_run_check"] == 5 and defaults["series_run_check"] == 5
    assert sum(defaults.values()) == 100 - web_search.OWNER_MIN_PERCENT
    # a value stored by 0.46-0.49 (four jobs, 90% together): the new jobs get their default from ai_fill
    old = {"ai_fill": 70, "fill_after_ban": 10, "dump_publishers": 5, "coverage_recalc_ai": 5}
    fixed = web_search.check_share_percents(web_search.rebalanced(old))
    assert fixed["ai_fill"] == 55 and fixed["dump_run_check"] == 5 and sum(fixed.values()) == 90  # 0.53: 55 (+ series texts)
    # the owner's own lower choice stays and leaves more for him
    mine = web_search.check_share_percents(web_search.rebalanced({"ai_fill": 40, "fill_after_ban": 10}))
    assert mine["ai_fill"] == 40 and sum(mine.values()) <= 90
    with pytest.raises(ValueError):
        web_search.check_share_percents(defaults | {"dump_run_check": 20})  # over 90% together
    with session_scope() as db:
        settings_store.set_setting(db, "web_search_job_shares", old)
        shares = web_search.job_shares(db)
        assert shares["series_run_check"] == 0.05 and abs(sum(shares.values()) - 0.9) < 1e-9
        settings_store.set_setting(db, "web_search_job_shares", defaults)


def test_the_jobs_are_on_the_ai_lane():
    for job in run_check.JOBS:
        assert job in jobs.AI_LANE and job in jobs.AUTO_RESUME and job in jobs.JOB_LABELS and job in jobs.HANDLERS
    assert run_check.JOB_OWNER in run_check.YIELD_TO
