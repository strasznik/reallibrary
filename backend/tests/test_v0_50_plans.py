"""0.50: reading plans for a CHARACTER (all of a hero) or an EVENT (a crossover) beside the
universes: candidates by tag, series name, title and story arc, the owner's edit of the preview, the plan stored with
its scope and chosen set, "N new matching comics", and "Recalculate" that takes them in and keeps reading progress.
The AI (and its web step) is a fake. Made-up names only."""

import json

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.api import plans as plans_api
from app.db import session_scope
from app.models import ReadingPlan, ReadProgress, User
from app.services import reading_plans
from app.services.reading_plans import name_in
from app.services.library import set_tags
from tests.test_reading_plans import _Ctx, _comic
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def test_names_match_whole_words():
    assert name_in("Gutsman", "Gutsman & Cablex")
    assert name_in("Spider-Man", "Spiderman 2099") and name_in("Spider-Man", "Amazing Spider-Man")
    assert not name_in("Thor", "The Authority") and not name_in("Gut", "Gutsman")
    assert name_in("Venomverse Zx", "Venomverse Zx: War Stories")


@pytest.fixture()
def shelf(libs):  # noqa: F811
    folder = libs / "Comics" / "Scoped"
    with session_scope() as db:
        made = {
            "own1": _comic(db, folder / "Gutsman Zx 001 (2008).cbz", publisher="Marvel", number=1, year=2008),
            "own2": _comic(db, folder / "Gutsman Zx 002 (2008).cbz", publisher="Marvel", number=2, year=2008),
            "team": _comic(db, folder / "Gutsman Zx & Cablex 001 (2010).cbz", publisher="Marvel", number=1, year=2010),
            # tagged with the character only (another series' name)
            "guest": _comic(db, folder / "Hoppers Zx 005 (2011).cbz", publisher="Marvel", number=5, year=2011),
            "other": _comic(db, folder / "Hoppers Zx 006 (2011).cbz", publisher="Marvel", number=6, year=2011),
            # an event: its own series, a tie-in by title, a tie-in by story-arc tag
            "event": _comic(db, folder / "Venomverse Zx 001 (2017).cbz", publisher="Marvel", number=1, year=2017),
            "titled": _comic(db, folder / "Edgerunner Zx 035 (2017).cbz", publisher="Marvel", number=35, year=2017,
                             title="Venomverse Zx Tie-In"),
            "arced": _comic(db, folder / "Edgerunner Zx 036 (2017).cbz", publisher="Marvel", number=36, year=2017),
        }
        set_tags(db, made["guest"], {"character": ["Gutsman Zx"]}, manual=True)
        set_tags(db, made["arced"], {"arc": ["Venomverse Zx"]}, manual=True)
        db.commit()
        return {k: v.id for k, v in made.items()}


def test_candidates_by_tag_name_title_and_arc(shelf):
    with session_scope() as db:
        hero = reading_plans.candidates(db, "character", "Gutsman Zx")
        assert {shelf["own1"], shelf["own2"], shelf["team"], shelf["guest"]} <= set(hero)
        assert shelf["other"] not in hero and shelf["event"] not in hero
        assert hero[shelf["guest"]] == "tag" and hero[shelf["own1"]] == "name"
        event = reading_plans.candidates(db, "event", "Venomverse Zx")
        assert event[shelf["event"]] == "name" and event[shelf["titled"]] == "title" and event[shelf["arced"]] == "arc"
        assert shelf["own1"] not in event
        assert reading_plans.candidates(db, "nonsense", "Gutsman Zx") == {}


def test_the_preview_and_the_owners_edit(shelf, monkeypatch):
    with session_scope() as db:
        user = db.scalar(select(User))
        out = plans_api.plan_candidates(plans_api.ScopeIn(scope="character", name="  Gutsman   Zx ",
                                                          extra=[shelf["other"]]), db, user)
        ids = {c["id"] for g in out["series"] for c in g["comics"]}
        assert out["name"] == "Gutsman Zx" and shelf["other"] in ids and out["count"] == len(ids)
        whys = {c["id"]: c["why"] for g in out["series"] for c in g["comics"]}
        assert whys[shelf["other"]] == "owner" and whys[shelf["guest"]] == "tag"
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p, **kw: queued.append((t, p)) or 9)
    with session_scope() as db:
        user = db.scalar(select(User))
        body = plans_api.ScopedPlanIn(scope="character", name="Gutsman Zx", item_ids=[shelf["own1"], shelf["other"]],
                                      excluded=[shelf["team"]], focus="start here", tie_ins_id=5,
                                      missing=["Annual #1"])
        assert plans_api.request_scoped_plan(body, db, user) == {"job_id": 9}
        kind, params = queued[0]
        assert kind == "reading_plan" and params["scope"] == "character" and params["universe"] == "Gutsman Zx"
        assert params["item_ids"] == [shelf["own1"], shelf["other"]] and params["excluded"] == [shelf["team"]]
        assert params["tie_ins_id"] == 5 and params["missing"] == ["Annual #1"]
        with pytest.raises(Exception):
            plans_api.request_scoped_plan(plans_api.ScopedPlanIn(scope="planet", name="X", item_ids=[1]), db, user)


def _fake_ai(seen):
    def fake(settings, context, focus, previous=None):
        ids = [i["id"] for s in context["series"] for i in s["items"]]
        seen.append({"context": context, "focus": focus, "previous": previous, "ids": ids})
        return {"title": "Gutsman Zx path", "summary": "In order.",
                "nodes": [{"key": f"s{n}", "label": f"Step {n}", "comic_ids": [i], "series_ranges": []}
                          for n, i in enumerate(sorted(ids))]
                + [{"key": "gone", "label": "A book to get", "comic_ids": [], "series_ranges": []}],
                "edges": []}
    return fake


def _run(params) -> str:
    return jobs.HANDLERS["reading_plan"](_Ctx(), params)


TIE_INS = {"books": [{"series": "Gutsman Zx & Cablex", "numbers": "1", "year": 2010, "label": "Team-up #1",
                       "essential": True},
                      {"series": "Gutsman Zx", "numbers": "2", "year": 2008, "label": "Gutsman #2", "essential": True},
                      {"series": "Gutsman Zx Annual", "numbers": "1", "year": 2009, "label": "Annual #1",
                       "essential": False},
                      {"series": "Gutsman Zx Special", "numbers": "1", "year": 2011, "label": "Special #1",
                       "essential": False}],
           "_web": {"fields": ["books"], "sources": [{"url": "https://example.org/gutsman-order", "title": "Order"}]}}


def _tie_ins_in_the_preview(shelf, monkeypatch, asked_web) -> dict:
    """The preview's "AI: find the tie-ins": the request, the job (web step faked), the stored answer."""
    def tie_ins(settings, scope, name):
        asked_web.append((scope, name))
        return TIE_INS

    monkeypatch.setattr(reading_plans, "ask_tie_ins", tie_ins)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, pid, lang=None: [{"_provider_id": "p1"}])
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p, **kw: queued.append((t, p)) or 11)
    with session_scope() as db:
        user = db.scalar(select(User))
        out = plans_api.request_tie_ins(plans_api.TieInsIn(scope="character", name="Gutsman Zx"), db, user)
    assert out["status"] == "pending" and queued[0][0] == "plan_tie_ins"
    message = jobs.HANDLERS["plan_tie_ins"](_Ctx(), queued[0][1])
    assert "2 in the library, 2 missing" in message
    with session_scope() as db:
        return plans_api.get_tie_ins(out["id"], db, db.scalar(select(User)))


def test_tie_ins_appear_in_the_preview(shelf, monkeypatch):
    asked_web: list = []
    view = _tie_ins_in_the_preview(shelf, monkeypatch, asked_web)
    assert asked_web == [("character", "Gutsman Zx")] and view["status"] == "ready"
    books = {b["label"]: b for b in view["books"]}
    assert [c["id"] for c in books["Team-up #1"]["comics"]] == [shelf["team"]]
    assert [c["id"] for c in books["Gutsman #2"]["comics"]] == [shelf["own2"]]
    assert books["Annual #1"]["missing"] and books["Special #1"]["missing"]
    assert view["sources"][0]["url"] == "https://example.org/gutsman-order"
    assert "plan_tie_ins" in jobs.AI_LANE and "plan_tie_ins" in jobs.JOB_LABELS


def test_an_unticked_tie_in_stays_out_and_generation_asks_no_web(shelf, libs, monkeypatch):  # noqa: F811
    seen: list = []
    asked_web: list = []
    view = _tie_ins_in_the_preview(shelf, monkeypatch, asked_web)
    monkeypatch.setattr(reading_plans, "ask_ai", _fake_ai(seen))
    # the owner keeps the team-up, unticks Gutsman #2 (an AI-added comic) and the "Special" missing book
    message = _run({"scope": "character", "universe": "Gutsman Zx", "kind": "comic",
                    "item_ids": [shelf["own1"], shelf["team"]], "excluded": [shelf["own2"]], "lang": "en",
                    "tie_ins_id": view["id"], "missing": ["Annual #1"]})
    assert message.startswith("Reading plan ready")
    assert len(asked_web) == 1  # the generation sent no second web question
    sent = set(seen[-1]["ids"])
    assert sent == {shelf["own1"], shelf["team"]} and shelf["own2"] not in sent
    hints = seen[-1]["context"]["reading_order_from_the_web"]
    assert [h["label"] for h in hints] == ["Team-up #1", "Annual #1"]  # unticked ones are not hints either
    assert hints[1]["missing"] is True
    with session_scope() as db:
        plan = db.scalars(select(ReadingPlan).order_by(ReadingPlan.id.desc())).first()
        plan_id = plan.id
        assert plan.scope_kind == "character" and plan.scope_name == "Gutsman Zx"
        assert json.loads(plan.item_ids_json) == sorted(sent)
        user = db.scalar(select(User))
        brief = plans_api.get_plan(plan_id, db, user)
        assert brief["scope_kind"] == "character" and brief["new_matching"] == 0
        assert brief["nodes"][-1]["missing"] is True
        # a universe's list never holds it; the scoped list does
        assert all(p["id"] != plan_id for p in plans_api.list_plans(None, None, db, user))
        assert any(p["id"] == plan_id for p in plans_api.list_plans(None, None, db, user, scope="character"))
        db.add(ReadProgress(user_id=user.id, comic_id=shelf["own1"], page=2, completed=True))
        db.commit()
    # a new comic of the character comes: the plan says so; nothing is recalculated by itself
    with session_scope() as db:
        new = _comic(db, libs / "Comics" / "Scoped" / "Gutsman Zx 003 (2009).cbz", publisher="Marvel", number=3,
                     year=2009)
        new_id = new.id
        db.commit()
        user = db.scalar(select(User))
        assert plans_api.get_plan(plan_id, db, user)["new_matching"] == 1
        assert json.loads(db.get(ReadingPlan, plan_id).item_ids_json) == sorted(sent)
    message = jobs.HANDLERS["reading_plan_recalc"](_Ctx(), {"plan_id": plan_id})
    assert "Reading plan recalculated" in message
    assert len(asked_web) == 1  # Recalculate does not ask the web again
    assert new_id in seen[-1]["ids"] and shelf["own2"] not in seen[-1]["ids"]  # taken out stays out
    assert seen[-1]["previous"]
    with session_scope() as db:
        user = db.scalar(select(User))
        out = plans_api.get_plan(plan_id, db, user)
        assert out["new_matching"] == 0
        done = [c for n in out["nodes"] for c in n["comics"] if c["id"] == shelf["own1"]]
        assert done and done[0]["progress"]["completed"] is True  # reading progress kept


def test_tie_ins_are_mapped_to_library_comics(shelf):
    with session_scope() as db:
        hints = reading_plans.map_tie_ins(db, {"books": [
            {"series": "Edgerunner Zx", "numbers": "35-36", "year": None, "label": "Edgerunner #35-36",
             "essential": False},
            {"series": "Venomverse Zx", "numbers": None, "year": 2017, "label": "Venomverse", "essential": True},
            {"series": "Nowhere Zx", "numbers": "1", "year": 2017, "label": "Nowhere #1", "essential": True}]},
            "comic")
        assert hints[0]["ids"] == sorted([shelf["titled"], shelf["arced"]]) and hints[0]["optional"]
        assert hints[1]["ids"] == [shelf["event"]] and hints[2]["missing"]


def test_a_universe_card_does_not_count_a_scoped_plan(shelf):
    with session_scope() as db:
        db.add(ReadingPlan(universe="Marvel Universe", kind="comic", title="x", plan_json="{}", source="ai:x",
                           scope_kind="event", scope_name="Marvel Universe"))
        db.commit()
        before = {u["universe"]: u["plan_count"] for u in reading_plans.universes(db)}
        plans = [p for p in db.scalars(select(ReadingPlan).where(ReadingPlan.universe == "Marvel Universe"))
                 if not reading_plans.is_scoped(p)]
        assert before.get("Marvel Universe", 0) == len(plans)
