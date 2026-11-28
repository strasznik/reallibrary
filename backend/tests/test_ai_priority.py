"""AI providers in a priority order: AI actions use the first switched-on provider; background
jobs fall back to the next one when a provider is unavailable and stop only when every one failed. A switched-off
provider is never used."""


import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, User
from app.services import ai, ai_fill
from app.services.ai import AIError, ProviderChain, ProviderUnavailable, with_fallback
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

THREE = [
    {"id": "studio", "kind": "local", "label": "LM Studio", "api_key": "", "model": "m-local",
     "base_url": "http://127.0.0.1:9/v1"},
    {"id": "azure", "kind": "openai", "label": "Azure", "api_key": "k-azure-000001", "model": "m-azure",
     "base_url": "http://azure.invalid/v1"},
    {"id": "claude", "kind": "anthropic", "label": "Claude", "api_key": "sk-ant-000001", "model": "claude-x",
     "base_url": ""},
]


@pytest.fixture
def providers():
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", THREE)
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])
        settings_store.set_setting(db, "auto_ai_provider", "")
        settings_store.set_setting(db, "_ai_priority_migrated", True)


class Ctx:
    job_id = 0

    def __init__(self):
        self.failed = []

    def update(self, **_kw): ...

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


def _chain(*ids):
    return [{"_provider_id": i, "_provider_label": i.title(), "_language": "English"} for i in ids]


# --- the order and the on/off switch -------------------------------------------------------------

def test_the_order_is_the_list_order_and_switched_off_ones_are_left_out(providers):
    with session_scope() as db:
        assert [s["_provider_id"] for s in settings_store.provider_chain(db, None)] == ["studio", "azure", "claude"]
        assert [s["_provider_id"] for s in settings_store.provider_chain(db, "auto", "pl")] == \
            ["studio", "azure", "claude"]
        assert settings_store.provider_chain(db, "auto", "pl")[0]["_language"] == "Polish"
        # a provider picked by hand: that one alone, no fallback
        assert [s["_provider_id"] for s in settings_store.provider_chain(db, "claude")] == ["claude"]
        settings_store.set_setting(db, "ai_providers", [THREE[0] | {"enabled": False}] + THREE[1:])
        assert [s["_provider_id"] for s in settings_store.provider_chain(db, None)] == ["azure", "claude"]
        assert settings_store.provider_settings(db, None)["_provider_id"] == "azure"
        with pytest.raises(AIError, match="switched off"):
            settings_store.provider_chain(db, "studio")
        assert [s["_provider_id"] for s in ai_fill.providers_for(db)] == ["azure", "claude"]


def test_reordering_in_the_panel_keeps_keys(providers):
    from app.api import admin

    with session_scope() as db:
        user = db.scalar(select(User))
        cards = admin.get_settings(db, user)["ai_providers"]
        admin.put_settings({"ai_providers": [cards[2], cards[0], cards[1]]}, db, user)
        stored = settings_store.ai_providers(db)
        assert [p["id"] for p in stored] == ["claude", "studio", "azure"]
        assert stored[0]["api_key"] == "sk-ant-000001" and stored[2]["api_key"] == "k-azure-000001"
        with pytest.raises(HTTPException):  # "auto" means the order: no provider may be called so
            admin.put_settings({"ai_providers": [{"id": "auto", "kind": "local"}]}, db, user)


def test_the_provider_of_the_automatic_fill_becomes_first_once(providers):
    with session_scope() as db:
        settings_store.set_setting(db, "_ai_priority_migrated", False)
        settings_store.set_setting(db, "auto_ai_provider", "azure")
        settings_store.migrate_ai_priority(db)
        assert [p["id"] for p in settings_store.ai_providers(db)] == ["azure", "studio", "claude"]
        settings_store.set_setting(db, "ai_providers", THREE)  # the admin orders them again later ...
        settings_store.migrate_ai_priority(db)
        assert [p["id"] for p in settings_store.ai_providers(db)] == ["studio", "azure", "claude"]  # ... it stays
        # not set (or a provider that is gone): nothing changes
        for chosen in ("", "gone"):
            settings_store.set_setting(db, "_ai_priority_migrated", False)
            settings_store.set_setting(db, "auto_ai_provider", chosen)
            settings_store.migrate_ai_priority(db)
            assert [p["id"] for p in settings_store.ai_providers(db)] == ["studio", "azure", "claude"]
        assert "auto_ai_provider" not in settings_store.PUBLIC_KEYS


# --- which errors mean "this provider is unavailable" ----------------------------------------------

@pytest.mark.parametrize("status,unavailable", [(401, True), (403, True), (429, True), (500, True), (503, True),
                                                (404, True), (400, False)])
def test_openai_compatible_errors(monkeypatch, status, unavailable):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(status, json={"error": "nope"},
                                                                       request=httpx.Request("POST", "http://x")))
    with pytest.raises(AIError) as exc:
        ai._ask({"ai_provider": "openai", "ai_model": "m", "ai_base_url": "http://x/v1"}, "p", None)
    assert isinstance(exc.value, ProviderUnavailable) is unavailable


def test_connection_refused_and_timeout_are_unavailable(monkeypatch):
    for error in (httpx.ConnectError("refused"), httpx.ReadTimeout("slow")):
        def boom(*_a, error=error, **_kw):
            raise error

        monkeypatch.setattr(httpx, "post", boom)
        with pytest.raises(ProviderUnavailable):
            ai._ask({"ai_provider": "local", "ai_model": "m", "ai_base_url": "http://x/v1"}, "p", None)


def test_bad_json_is_an_error_about_the_answer_only(monkeypatch):
    body = {"choices": [{"message": {"content": "not json at all"}}]}
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json=body,
                                                                       request=httpx.Request("POST", "http://x")))
    with pytest.raises(AIError) as exc:
        ai._ask({"ai_provider": "openai", "ai_model": "m", "ai_base_url": "http://x/v1"}, "p", None)
    assert not isinstance(exc.value, ProviderUnavailable)


# --- the chain ------------------------------------------------------------------------------------

def test_chain_switches_on_unavailable_and_after_three_bad_answers():
    chain = ProviderChain(_chain("a", "b", "c"))
    assert chain.failed(ProviderUnavailable("refused")) == "retry" and chain.settings["_provider_id"] == "b"
    assert [chain.failed(AIError("bad json")) for _ in range(2)] == ["skip", "skip"]
    chain.ok()  # a good answer resets the streak
    assert [chain.failed(AIError("bad json")) for _ in range(3)] == ["skip"] * 3
    assert chain.settings["_provider_id"] == "c"
    assert "A -> B (refused)" in chain.summary() and "B -> C (3 AI errors in a row" in chain.summary()
    # the last provider: one timeout does not end the job, three in a row do
    assert chain.failed(ProviderUnavailable("timeout")) == "skip"
    assert chain.failed(ProviderUnavailable("timeout")) == "skip"
    assert chain.failed(ProviderUnavailable("timeout")) == "stop" and chain.stopped
    assert chain.stop_message(ProviderUnavailable("timeout")).startswith("Stopped: every switched-on AI provider")


def test_with_fallback_asks_the_next_one_only_when_unavailable():
    asked = []

    def call(settings):
        asked.append(settings["_provider_id"])
        if settings["_provider_id"] == "a":
            raise ProviderUnavailable("refused")
        return "ok"

    assert with_fallback(_chain("a", "b"), call) == ("ok", _chain("a", "b")[1]) and asked == ["a", "b"]

    def wrong(settings):
        asked.append(settings["_provider_id"])
        raise AIError("bad json")

    asked.clear()
    with pytest.raises(AIError, match="bad json"):
        with_fallback(_chain("a", "b"), wrong)
    assert asked == ["a"]  # an answer the model got wrong: no other provider is asked (nor paid)
    with pytest.raises(ProviderUnavailable):
        with_fallback(_chain("a"), call)


# --- the automatic fill ---------------------------------------------------------------------------

def _pending(db, root, name, n):
    ids = []
    for i in range(n):
        c = import_file(db, make_cbz(root / "Comics" / "Priority" / f"{name} 00{i}.cbz"))
        c.meta_status, c.summary = "pending", None
        ids.append(c.id)
    db.commit()
    return ids


def _answer():
    return {"title": "From AI", "summary": "A description. " * 3, "confidence": 0.9, "writer": [], "artist": []}


def test_the_fill_falls_back_when_the_first_provider_refuses(libs, providers, monkeypatch):  # noqa: F811
    asked = []

    def suggest(settings, comic):
        asked.append(settings["_provider_id"])
        if settings["_provider_id"] == "studio":
            raise ProviderUnavailable("Cannot reach http://127.0.0.1:9/v1: [Errno 111] Connection refused")
        return _answer()

    monkeypatch.setattr(ai, "suggest", suggest)
    with session_scope() as db:
        ids = _pending(db, libs, "Fallback Saga", 3)
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert asked == ["studio", "azure", "azure", "azure"]  # the first comic asked again, not lost
    assert msg.startswith("Filled 3 of") and "switched AI: LM Studio -> Azure (Cannot reach" in msg
    with session_scope() as db:
        assert {db.get(Comic, i).meta_source for i in ids} == {"ai:azure"}
    # the next job starts with #1 again
    asked.clear()
    with session_scope() as db:
        _pending(db, libs, "Again Saga", 1)
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert asked[0] == "studio"


@pytest.mark.parametrize("error", ["The API key was rejected", "Rate limit or quota reached — try again later"])
def test_the_fill_falls_back_on_a_rejected_key_or_a_rate_limit(libs, providers, monkeypatch, error):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [THREE[1], THREE[2]])

    def suggest(settings, comic):
        if settings["_provider_id"] == "azure":
            raise ProviderUnavailable(error)
        return _answer()

    monkeypatch.setattr(ai, "suggest", suggest)
    with session_scope() as db:
        _pending(db, libs, f"Key Saga {len(error)}", 2)
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert f"Azure -> Claude ({error})" in msg and ", 0 failed" not in msg and "failed" not in msg


def test_the_fill_stops_when_every_provider_failed(libs, providers, monkeypatch):  # noqa: F811
    asked = []

    def suggest(settings, comic):
        asked.append(settings["_provider_id"])
        raise ProviderUnavailable(f"{settings['_provider_id']} is down")

    monkeypatch.setattr(ai, "suggest", suggest)
    from app.services import ai_fill

    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)  # the back-off below ends with the test
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", THREE[:2])
        ids = _pending(db, libs, "Down Saga", 5)
    ctx = Ctx()
    msg = jobs.HANDLERS["ai_fill"](ctx, {})
    # 0.45: the last provider unreachable: stopped at once, no comic failed, the automatic fill waits
    assert msg.startswith("Stopped: Azure is unavailable") and "LM Studio -> Azure" in msg
    assert asked == ["studio", "azure"] and len(ctx.failed) == 0 and ai_fill.backing_off()
    with session_scope() as db:  # the rest waits for the next run
        assert db.get(Comic, ids[-1]).meta_status == "pending"


def test_one_bad_answer_does_not_switch(libs, providers, monkeypatch):  # noqa: F811
    asked = []

    def suggest(settings, comic):
        asked.append(settings["_provider_id"])
        if len(asked) == 1:
            raise AIError("The model returned invalid JSON")
        return _answer()

    monkeypatch.setattr(ai, "suggest", suggest)
    with session_scope() as db:
        _pending(db, libs, "Json Saga", 3)
    ctx = Ctx()
    msg = jobs.HANDLERS["ai_fill"](ctx, {})
    assert set(asked) == {"studio"} and len(asked) >= 3 and len(ctx.failed) == 1 and "switched AI" not in msg


def test_a_switched_off_provider_is_never_called(libs, providers, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(ai, "suggest", lambda settings, comic: asked.append(settings["_provider_id"]) or _answer())
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [THREE[0] | {"enabled": False}, THREE[1]])
        _pending(db, libs, "Off Saga", 2)
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert asked and set(asked) == {"azure"}
    # every one switched off: nothing is called at all, even as a fallback
    asked.clear()
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [p | {"enabled": False} for p in THREE])
        _pending(db, libs, "All Off Saga", 1)
    assert jobs.HANDLERS["ai_fill"](Ctx(), {}).startswith("No AI configured or switched on") and asked == []


# --- manual actions -------------------------------------------------------------------------------

def test_a_manual_action_uses_the_first_and_falls_back(libs, providers, monkeypatch):  # noqa: F811
    from app.api import auth
    from app.api import comics as comics_api

    asked = []

    def fake_ask(settings, prompt, cover, system=None, schema=None):
        asked.append(settings["_provider_id"])
        if settings["_provider_id"] == "studio":
            raise ProviderUnavailable("refused")
        return {"series": "X", "confidence": 0.9}

    monkeypatch.setattr(ai, "_ask", fake_ask)
    with session_scope() as db:
        cid = import_file(db, make_cbz(libs / "Comics" / "Priority" / "Manual Saga 001.cbz")).id
        db.commit()
        user = db.scalar(select(User))
        out = comics_api.ai_suggest(cid, "en", db, user, provider="auto")
        assert asked == ["studio", "azure"] and out["label"] == "Azure"
        asked.clear()
        with pytest.raises(HTTPException):  # picked by hand: that one only
            comics_api.ai_suggest(cid, "en", db, user, provider="studio")
        assert asked == ["studio"]
        admin = User(username="priority-admin", password_hash="x", is_admin=True)
        db.add(admin)
        db.flush()
        status = auth.auth_status(db, admin)
        assert [p["id"] for p in status["ai_providers"]] == ["studio", "azure", "claude"]
        assert status["ai_ask_provider"] is False
        db.delete(admin)
