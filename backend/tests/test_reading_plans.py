"""AI reading plans: universes, the context the AI reads, checking its answer, the job and the API."""

import json

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import jobs, settings_store
from app.api import plans as plans_api
from app.db import session_scope
from app.models import Library, ReadingPlan, ReadProgress, User
from app.services import reading_plans
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _user(db) -> User:
    return db.scalar(select(User))


def _comic(db, path, *, publisher=None, number=None, fmt="issue", year=None, title=None, collected=None):
    c = import_file(db, make_cbz(path))
    c.publisher_name, c.format, c.year, c.title = publisher, fmt, year, title
    if number is not None:
        c.number, c.number_value = str(number), float(number)
    if collected:
        c.collected_json = json.dumps([{"label": x} for x in collected])
    assign_series(db, c, c.library)
    db.flush()
    return c


@pytest.fixture()
def universe(libs):  # noqa: F811
    """Two Marvel series and one indie series in Comics."""
    folder = libs / "Comics" / "Plans"
    with session_scope() as db:
        made = {
            "web1": _comic(db, folder / "Webslinger Plan 001 (1963).cbz", publisher="Marvel", number=1, year=1963),
            "web2": _comic(db, folder / "Webslinger Plan 002 (1963).cbz", publisher="Marvel", number=2, year=1963),
            "web3": _comic(db, folder / "Webslinger Plan 003 (1963).cbz", publisher="Marvel", number=3, year=1963),
            "tpb": _comic(db, folder / "Hammer Plan v01 (2011).cbz", publisher="Marvel", number=1, fmt="tpb",
                          year=2011, title="Origins", collected=["Hammer Plan #1-6"]),
            "indie": _comic(db, folder / "Lonely Plan 001 (2020).cbz", publisher="Image", number=1, year=2020),
        }
        db.commit()
        return {k: v.id for k, v in made.items()}


def test_universes_group_marvel_and_keep_indie_apart(universe):
    with session_scope() as db:
        found = {(u["kind"], u["universe"]): u for u in reading_plans.universes(db)}
    marvel = found[("comic", "Marvel Universe")]
    assert marvel["series_count"] >= 2 and marvel["comic_count"] >= 4 and marvel["covers"]
    assert ("comic", "Lonely Plan") in found  # its own world under its series name


def test_context_lists_items_with_ids_and_collected(universe):
    with session_scope() as db:
        context, allowed = reading_plans.plan_context(db, "Marvel Universe", "comic")
    assert {universe["web1"], universe["tpb"]} <= allowed and universe["indie"] not in allowed
    hammer = next(s for s in context["series"] if s["name"] == "Hammer Plan")
    assert hammer["items"][0]["collects"] == ["Hammer Plan #1-6"] and hammer["items"][0]["format"] == "tpb"


def test_context_sends_long_issue_runs_as_ranges(universe, monkeypatch):
    monkeypatch.setattr(reading_plans, "MAX_ITEMS", 1)
    monkeypatch.setattr(reading_plans, "LONG_RUN", 2)
    with session_scope() as db:
        context, allowed = reading_plans.plan_context(db, "Marvel Universe", "comic")
    web = next(s for s in context["series"] if s["name"] == "Webslinger Plan")
    assert web["single_issues"]["numbers"] == "1-3" and web["items"] == []
    assert universe["web2"] in allowed  # still nameable through series_ranges


def test_clean_plan_checks_everything(universe):
    with session_scope() as db:
        _, allowed = reading_plans.plan_context(db, "Marvel Universe", "comic")
        web_series = db.get(__import__("app.models", fromlist=["Comic"]).Comic, universe["web1"]).series_id
        data = {
            "nodes": [
                {"key": "a", "label": "Early Webslinger", "note": "Start here", "phase": "Origins",
                 "comic_ids": [], "series_ranges": [{"series_id": web_series, "numbers": "1-2"}]},
                {"key": "b", "label": "Hammer", "note": None, "phase": None,
                 "comic_ids": [universe["tpb"], universe["indie"], 999999], "series_ranges": []},
                {"key": "a", "label": "duplicate key", "note": None, "phase": None, "comic_ids": [], "series_ranges": []},
                {"key": "c", "label": "A book to get", "note": "Missing", "phase": None, "comic_ids": [],
                 "series_ranges": []},
                {"key": "d", "label": "Again #1", "note": None, "phase": None, "comic_ids": [universe["web1"]],
                 "series_ranges": []},
            ],
            "edges": [{"from": "a", "to": "b", "optional": False}, {"from": "b", "to": "c", "optional": True},
                      {"from": "c", "to": "a", "optional": False},  # would close a circle
                      {"from": "a", "to": "a", "optional": False}, {"from": "x", "to": "b", "optional": False}],
        }
        plan = reading_plans.clean_plan(db, data, allowed)
    nodes = {n["label"]: n for n in plan["nodes"]}
    assert nodes["Early Webslinger"]["comic_ids"] == [universe["web1"], universe["web2"]]
    assert nodes["Hammer"]["comic_ids"] == [universe["tpb"]]  # another universe and an unknown id dropped
    assert nodes["A book to get"]["comic_ids"] == []  # kept: a book worth getting
    assert "duplicate key" not in nodes
    assert "Again #1" not in nodes  # 0.45: #1 is already in the first step: a repeat, never shown as missing
    keys = {n["label"]: n["key"] for n in plan["nodes"]}
    assert plan["edges"] == [
        {"from": keys["Early Webslinger"], "to": keys["Hammer"], "optional": False},
        {"from": keys["Hammer"], "to": keys["A book to get"], "optional": True},
    ]


def test_clean_plan_refuses_a_plan_without_library_items(universe):
    with session_scope() as db:
        with pytest.raises(ValueError):
            reading_plans.clean_plan(db, {"nodes": [{"key": "a", "label": "x", "comic_ids": [123456789],
                                                     "series_ranges": []}], "edges": []}, {1})


def test_job_stores_the_plan_and_the_api_shows_it_with_progress(universe, monkeypatch):
    seen = {}

    def fake_ai(settings, context, focus):
        seen.update(settings=settings, focus=focus, context=context)
        return {"title": "Marvel for starters", "summary": "Two lines.",
                "nodes": [{"key": "s1", "label": "Webslinger #1-3", "note": None, "phase": "1960s", "comic_ids": [],
                           "series_ranges": [{"series_id": next(s["series_id"] for s in context["series"]
                                                                if s["name"] == "Webslinger Plan"), "numbers": "all"}]},
                          {"key": "s2", "label": "Hammer Vol. 1", "note": "Later", "phase": None,
                           "comic_ids": [universe["tpb"]], "series_ranges": []}],
                "edges": [{"from": "s1", "to": "s2", "optional": False}]}

    monkeypatch.setattr(reading_plans, "ask_ai", fake_ai)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, pid, lang=None: [{"_provider_id": "p1", "ai_provider": "x", "_language": "Polish" if lang == "pl" else "English"}])

    class Ctx:
        def update(self, **kw):
            pass

    message = jobs.HANDLERS["reading_plan"](Ctx(), {"universe": "Marvel Universe", "kind": "comic",
                                                     "focus": "newcomer", "lang": "pl"})
    assert message.startswith("Reading plan ready: Marvel for starters")
    assert seen["focus"] == "newcomer" and seen["settings"]["_language"] == "Polish"
    with session_scope() as db:
        plan = db.scalars(select(ReadingPlan).order_by(ReadingPlan.id.desc())).first()
        assert plan.source == "ai:p1" and plan.language == "pl"
        user = _user(db)
        db.add(ReadProgress(user_id=user.id, comic_id=universe["web1"], page=3, completed=True))
        db.commit()
        out = plans_api.get_plan(plan.id, db, user)
        assert [n["label"] for n in out["nodes"]] == ["Webslinger #1-3", "Hammer Vol. 1"]
        assert [c["id"] for c in out["nodes"][0]["comics"]] == [universe["web1"], universe["web2"], universe["web3"]]
        assert out["nodes"][0]["comics"][0]["progress"]["completed"] is True
        assert out["edges"] == [{"from": "n1", "to": "n2", "optional": False}]
        assert any(p["id"] == plan.id for p in plans_api.list_plans("Marvel Universe", "comic", db, user))
        plans_api.delete_plan(plan.id, db, user)
        assert db.get(ReadingPlan, plan.id) is None


def test_request_plan_validates(universe, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p, **kw: queued.append((t, p)) or 7)
    with session_scope() as db:
        user = _user(db)
        with pytest.raises(HTTPException):
            plans_api.request_plan(plans_api.PlanIn(universe="Marvel Universe", kind="book"), db, user)
        with pytest.raises(HTTPException):
            plans_api.request_plan(plans_api.PlanIn(universe="No Such Universe"), db, user)
        out = plans_api.request_plan(plans_api.PlanIn(universe="Marvel Universe", focus="  x " * 200), db, user)
    assert out == {"job_id": 7} and queued[0][0] == "reading_plan"
    assert len(queued[0][1]["focus"]) <= reading_plans.MAX_FOCUS


def test_a_manga_library_counts(libs):  # noqa: F811
    with session_scope() as db:
        if not db.scalar(select(Library).where(Library.kind == "manga")):
            db.add(Library(name="MangaPlans", path=str(libs / "MangaPlans"), kind="manga"))
            db.commit()
        lib = db.scalar(select(Library).where(Library.kind == "manga"))
        from pathlib import Path

        _comic(db, Path(lib.path) / "Blade Plan" / "Blade Plan v01.cbz", number=1, fmt="manga")
        db.commit()
        assert any(u["kind"] == "manga" and u["universe"] == "Blade Plan" for u in reading_plans.universes(db))


# --- "Recalculate" (0.26) -------------------------------------------------------------------------------------------

class _Ctx:
    def update(self, **kw):
        pass


def _stored_plan(db, universe, ids: list[list[int]]) -> int:
    nodes = [{"key": f"n{i + 1}", "label": f"Step {i + 1}", "note": None, "phase": None, "comic_ids": step}
             for i, step in enumerate(ids)]
    plan = ReadingPlan(universe="Marvel Universe", kind="comic", title="Old order", summary="Old.",
                       focus="newcomer", language="pl", source="ai:p0",
                       plan_json=json.dumps({"nodes": nodes, "edges": [{"from": "n1", "to": "n2", "optional": False}]}))
    db.add(plan)
    db.commit()
    return plan.id


def test_recalculate_picks_up_a_new_comic_and_keeps_progress(universe, libs, monkeypatch):  # noqa: F811
    from app.services.ai import ProviderUnavailable

    with session_scope() as db:
        plan_id = _stored_plan(db, universe, [[universe["web1"], universe["web2"]], [universe["tpb"]]])
        new = _comic(db, libs / "Comics" / "Plans" / "Webslinger Plan 004 (1963).cbz", publisher="Marvel", number=4,
                     year=1963)
        user = _user(db)
        db.merge(ReadProgress(user_id=user.id, comic_id=universe["web1"], page=5, completed=True))
        db.commit()
        new_id = new.id
    seen = {}

    def fake_ai(settings, context, focus, previous=None):
        if settings["_provider_id"] == "down":
            raise ProviderUnavailable("connection refused")
        seen.update(context=context, focus=focus, previous=previous, settings=settings)
        return {"title": "New order", "summary": "Fresh.",
                "nodes": [{"key": "a", "label": "Hammer first", "comic_ids": [universe["tpb"]], "series_ranges": []},
                          {"key": "b", "label": "Webslinger", "comic_ids": [universe["web1"], universe["web2"], new_id],
                           "series_ranges": []}],
                "edges": [{"from": "a", "to": "b", "optional": False}]}

    monkeypatch.setattr(reading_plans, "ask_ai", fake_ai)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, pid, lang=None: [
        {"_provider_id": "down", "_language": "Polish"}, {"_provider_id": "p2", "_language": "Polish"}])
    message = jobs.HANDLERS["reading_plan_recalc"](_Ctx(), {"plan_id": plan_id})
    assert "added 1, removed 0, moved" in message
    # the AI saw the new comic and the earlier steps; the plan's own wish and language stay
    ids_sent = {i["id"] for s in seen["context"]["series"] for i in s["items"]}
    assert new_id in ids_sent and seen["focus"] == "newcomer"
    assert seen["previous"][0]["ids"] == [universe["web1"], universe["web2"]]
    with session_scope() as db:
        plan = db.get(ReadingPlan, plan_id)
        assert plan.title == "New order" and plan.source == "ai:p2" and plan.language == "pl"
        assert plan.updated_at is not None
        diff = json.loads(plan.last_diff_json)
        assert diff["added"] == 1 and diff["removed"] == 0 and diff["moved"] == 3  # the TPB went first
        user = _user(db)
        out = plans_api.get_plan(plan_id, db, user)
        assert out["last_diff"]["added"] == 1
        assert out["nodes"][1]["comics"][0]["progress"]["completed"] is True  # progress is the comic's own


@pytest.mark.parametrize("failure", ["unavailable", "empty", "error"])
def test_a_failed_recalculation_keeps_the_old_plan(universe, monkeypatch, failure):
    from app.services.ai import AIError, ProviderUnavailable

    with session_scope() as db:
        plan_id = _stored_plan(db, universe, [[universe["web1"]], [universe["tpb"]]])
        before = db.get(ReadingPlan, plan_id).plan_json

    def fake_ai(settings, context, focus, previous=None):
        if failure == "unavailable":
            raise ProviderUnavailable("every provider is down")
        if failure == "error":
            raise AIError("not JSON")
        return {"title": "Nothing", "nodes": [{"key": "a", "label": "Gone", "comic_ids": [999999]}], "edges": []}

    monkeypatch.setattr(reading_plans, "ask_ai", fake_ai)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, pid, lang=None: [{"_provider_id": "p1"}])
    with pytest.raises(RuntimeError, match="Plan kept as it was"):
        jobs.HANDLERS["reading_plan_recalc"](_Ctx(), {"plan_id": plan_id})
    with session_scope() as db:
        plan = db.get(ReadingPlan, plan_id)
        assert plan.plan_json == before and plan.title == "Old order" and plan.updated_at is None


def test_recalculate_api_queues_jobs(universe, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append((t, p)) or len(queued))
    with session_scope() as db:
        plan_id = _stored_plan(db, universe, [[universe["web1"]]])
        user = _user(db)
        assert plans_api.recalculate(plan_id, plans_api.RecalcIn(provider="auto"), db, user)["job_id"] == 1
        out = plans_api.recalculate_all(plans_api.RecalcAllIn(universe="Marvel Universe", kind="comic"), db, user)
        assert out["plans"] >= 1 and all(t == "reading_plan_recalc" for t, _ in queued)
        with pytest.raises(HTTPException):
            plans_api.recalculate(999999, plans_api.RecalcIn(), db, user)


def test_plan_diff_counts_order_changes_not_shifts():
    old = {"nodes": [{"comic_ids": [1, 2]}, {"comic_ids": [3]}]}
    new = {"nodes": [{"comic_ids": [9]}, {"comic_ids": [1, 2]}, {"comic_ids": [3]}]}  # a new first step
    assert reading_plans.plan_diff(old, new) == {"added": 1, "removed": 0, "moved": 0, "steps_before": 2,
                                                 "steps_after": 3}


def test_a_locked_plan_is_not_recalculated_or_deleted(universe, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append(p["plan_id"]) or len(queued))
    with session_scope() as db:
        locked, free = (_stored_plan(db, universe, [[universe["web1"]]]) for _ in range(2))
        user = _user(db)
        assert plans_api.get_plan(locked, db, user)["locked"] is False
        assert plans_api.lock_plan(locked, plans_api.LockIn(locked=True), db, user)["locked"] is True
        for call in (lambda: plans_api.recalculate(locked, plans_api.RecalcIn(), db, user),
                     lambda: plans_api.delete_plan(locked, db, user)):
            with pytest.raises(HTTPException) as refused:
                call()
            assert refused.value.status_code == 409
        plans_api.recalculate_all(plans_api.RecalcAllIn(universe="Marvel Universe", kind="comic"), db, user)
        assert free in queued and locked not in queued
        assert db.get(ReadingPlan, locked) is not None
        plans_api.lock_plan(locked, plans_api.LockIn(locked=False), db, user)
        assert plans_api.delete_plan(locked, db, user) == {"ok": True}
        with pytest.raises(HTTPException):
            plans_api.lock_plan(999999, plans_api.LockIn(locked=True), db, user)


@pytest.mark.parametrize("when", ["before the job", "while the AI draws"])
@pytest.mark.parametrize("scope", [None, "character"])
def test_the_job_leaves_a_locked_plan_as_it_was(universe, monkeypatch, when, scope):
    """The lock also counts when it is set after the recalculation was queued."""
    with session_scope() as db:
        plan_id = _stored_plan(db, universe, [[universe["web1"]], [universe["tpb"]]])
        plan = db.get(ReadingPlan, plan_id)
        if scope:
            plan.scope_kind, plan.scope_name = scope, "Webslinger"
            plan.item_ids_json = json.dumps([universe["web1"], universe["tpb"]])
        before = plan.plan_json

    def lock():
        with session_scope() as db:
            plans_api.lock_plan(plan_id, plans_api.LockIn(locked=True), db, _user(db))

    asked = []

    def fake_ai(settings, context, focus, previous=None):
        asked.append(1)
        lock()
        return {"title": "New order", "nodes": [{"key": "a", "label": "Hammer", "comic_ids": [universe["tpb"]]}],
                "edges": []}

    monkeypatch.setattr(reading_plans, "ask_ai", fake_ai)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, pid, lang=None: [{"_provider_id": "p1"}])
    if when == "before the job":
        lock()
    with pytest.raises(RuntimeError, match="locked"):
        jobs.HANDLERS["reading_plan_recalc"](_Ctx(), {"plan_id": plan_id})
    assert len(asked) == (0 if when == "before the job" else 1)  # no AI call is paid for a locked plan
    with session_scope() as db:
        plan = db.get(ReadingPlan, plan_id)
        assert plan.plan_json == before and plan.title == "Old order" and plan.locked
