"""Several AI providers (Admin -> Metadata and AI), the descriptions fill (Admin -> Updates) and the proposals
those bulk jobs leave for review."""

import json

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Proposal, User
from app.services import descriptions, proposals
from app.services.ai import AIError
from app.services.library import lock
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

TWO = [
    {"id": "claude", "kind": "anthropic", "label": "Claude", "api_key": "sk-ant-secret-0001", "model": "claude-x",
     "base_url": ""},
    {"id": "home", "kind": "local", "label": "Ollama", "api_key": "", "model": "llava", "base_url": "http://o:11434/v1"},
]


@pytest.fixture
def providers():
    """Leaves the provider list (and the legacy keys) empty again for the other tests."""
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])
    yield
    with session_scope() as db:
        for key, value in [("ai_providers", []), ("ai_provider", "off"), ("ai_api_key", ""), ("ai_model", ""),
                           ("_ai_providers_migrated", True)]:
            settings_store.set_setting(db, key, value)


def _user(db) -> User:
    return db.scalar(select(User))


class Ctx:
    job_id = 0

    def __init__(self):
        self.failed = []

    def update(self, **_kw): ...

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


# --- providers --------------------------------------------------------------------------------

def test_the_legacy_provider_migrates_once(providers):
    with session_scope() as db:
        for key, value in [("ai_provider", "anthropic"), ("ai_api_key", "sk-legacy-123456"), ("ai_model", "m1"),
                           ("_ai_providers_migrated", False)]:
            settings_store.set_setting(db, key, value)
        settings_store.migrate_ai_providers(db)
        (entry,) = settings_store.ai_providers(db)
        assert entry == {"id": "anthropic", "kind": "anthropic", "label": "Anthropic (Claude)",
                         "api_key": "sk-legacy-123456", "model": "m1", "base_url": "", "send_cover": True}
        settings_store.set_setting(db, "ai_providers", [])  # the admin removes it later ...
        settings_store.migrate_ai_providers(db)
        assert settings_store.ai_providers(db) == []  # ... and it does not come back
        assert settings_store.get_setting(db, "ai_api_key") == "sk-legacy-123456"  # deleted only at start (0.74)


def test_provider_settings_with_none_one_or_several(providers):
    with session_scope() as db:
        with pytest.raises(AIError, match="not configured"):
            settings_store.provider_settings(db, None)
        settings_store.set_setting(db, "ai_providers", TWO[:1])
        one = settings_store.provider_settings(db, None)
        assert (one["ai_provider"], one["ai_api_key"], one["ai_model"], one["_provider_id"]) == \
            ("anthropic", "sk-ant-secret-0001", "claude-x", "claude")
        settings_store.set_setting(db, "ai_providers", TWO)
        # several: the first in the priority order (0.22; it asked "Choose an AI provider" before)
        assert settings_store.provider_settings(db, None)["_provider_id"] == "claude"
        assert settings_store.provider_settings(db, "auto")["_provider_id"] == "claude"
        home = settings_store.provider_settings(db, "home")
        assert (home["ai_provider"], home["ai_base_url"], home["ai_model"]) == ("local", "http://o:11434/v1", "llava")
        with pytest.raises(AIError, match="Unknown"):
            settings_store.provider_settings(db, "gone")


def test_settings_never_show_keys_and_keep_them(libs, providers):  # noqa: F811
    from app.api import admin

    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", TWO)
        out = admin.get_settings(db, _user(db))
        assert "sk-ant-secret-0001" not in json.dumps(out)
        assert [(p["id"], p["has_key"]) for p in out["ai_providers"]] == [("claude", True), ("home", False)]
        assert all("api_key" not in p for p in out["ai_providers"])
        # the panel sends the cards back without keys: the stored key stays
        sent = [{k: v for k, v in p.items() if k != "has_key"} | {"label": "Claude 2"} for p in out["ai_providers"][:1]]
        admin.put_settings({"ai_providers": sent + [{"kind": "openai", "api_key": " sk-new-key-99 "}]}, db, _user(db))
        stored = settings_store.ai_providers(db)
        assert stored[0]["api_key"] == "sk-ant-secret-0001" and stored[0]["label"] == "Claude 2"
        assert stored[1]["kind"] == "openai" and stored[1]["api_key"] == "sk-new-key-99" and stored[1]["id"]
        assert stored[1]["label"] == "OpenAI"  # the kind's name when none is given
        for bad in ([{"kind": "skynet"}], [{"id": "a", "kind": "local"}, {"id": "a", "kind": "openai"}],
                    [{"kind": "chatgpt"}, {"kind": "chatgpt"}]):
            with pytest.raises(HTTPException) as exc:
                admin.put_settings({"ai_providers": bad}, db, _user(db))
            assert exc.value.status_code == 400
        assert len(settings_store.ai_providers(db)) == 2  # a rejected list changes nothing


def test_ai_suggest_uses_the_chosen_provider(libs, providers, monkeypatch):  # noqa: F811
    from app.api import auth
    from app.api import comics as comics_api
    from app.services import ai

    seen = []
    monkeypatch.setattr(ai, "_ask", lambda settings, prompt, cover, system=None, schema=None:
                        seen.append(settings) or {"series": "Spawn", "confidence": 0.9})
    with session_scope() as db:
        cid = import_file(db, make_cbz(libs / "Comics" / "Chooser" / "Chooser 001.cbz")).id
        settings_store.set_setting(db, "ai_providers", TWO)
        db.commit()
        out = comics_api.ai_suggest(cid, "en", db, _user(db))  # no choice: #1 of the order
        assert out["label"] == "Claude" and seen[-1]["_provider_id"] == "claude"
        out = comics_api.ai_suggest(cid, "en", db, _user(db), provider="home")
        assert out["provider"] == "local" and out["label"] == "Ollama" and out["model"] == "llava"
        assert seen[-1]["ai_provider"] == "local" and seen[-1]["ai_base_url"] == "http://o:11434/v1"
        admin_user = User(username="chooser-admin", password_hash="x", is_admin=True)
        db.add(admin_user)
        db.flush()
        listed = auth.auth_status(db, admin_user)["ai_providers"]
        assert listed == [{"id": "claude", "kind": "anthropic", "label": "Claude", "model": "claude-x"},
                          {"id": "home", "kind": "local", "label": "Ollama", "model": "llava"}]
        db.delete(admin_user)


def test_a_switched_off_provider_is_kept_but_never_used(libs, providers):  # noqa: F811
    from app.api import admin, auth

    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", TWO)
        cards = admin.get_settings(db, _user(db))["ai_providers"]
        assert [p["enabled"] for p in cards] == [True, True]  # no flag stored yet: on
        admin.put_settings({"ai_providers": [cards[0] | {"enabled": False}, cards[1]]}, db, _user(db))
        stored = settings_store.ai_providers(db)
        assert stored[0]["enabled"] is False and stored[0]["api_key"] == "sk-ant-secret-0001"  # key and model kept
        assert stored[0]["model"] == "claude-x"
        # the only switched-on provider is used without asking; the switched-off one is refused by id
        assert settings_store.provider_settings(db, None)["_provider_id"] == "home"
        with pytest.raises(AIError, match="switched off"):
            settings_store.provider_settings(db, "claude")
        # ... except for the admin panel's connection test
        assert settings_store.provider_settings(db, "claude", allow_disabled=True)["_provider_id"] == "claude"
        admin_user = User(username="switch-admin", password_hash="x", is_admin=True)
        db.add(admin_user)
        db.flush()
        assert [p["id"] for p in auth.auth_status(db, admin_user)["ai_providers"]] == ["home"]
        # all switched off: a clear message instead of "not configured"
        admin.put_settings({"ai_providers": [c | {"enabled": False} for c in cards]}, db, _user(db))
        with pytest.raises(AIError, match="All AI providers are switched off"):
            settings_store.provider_settings(db, None)
        assert auth.auth_status(db, admin_user)["ai_providers"] == []
        # switched on again: back with everything it had
        admin.put_settings({"ai_providers": [c | {"enabled": True} for c in cards]}, db, _user(db))
        assert settings_store.provider_settings(db, "claude")["ai_api_key"] == "sk-ant-secret-0001"
        db.delete(admin_user)


def test_the_automatic_fill_never_uses_a_switched_off_provider(libs, providers):  # noqa: F811
    from app.services import ai_fill

    off = [TWO[0] | {"enabled": False}, TWO[1]]
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", off)
        assert [s["_provider_id"] for s in ai_fill.providers_for(db)] == ["home"]  # #1 is off: never in the chain
        settings_store.set_setting(db, "ai_providers", [p | {"enabled": False} for p in TWO])
        assert ai_fill.providers_for(db) == []  # all off: the fill waits
        settings_store.set_setting(db, "ai_providers", TWO)
        assert [s["_provider_id"] for s in ai_fill.providers_for(db)] == ["claude", "home"]


def test_a_switched_off_chatgpt_is_not_kept_alive_or_reported(libs, providers):  # noqa: F811
    from app.services import health

    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [{"id": "gpt", "kind": "chatgpt", "label": "ChatGPT",
                                                         "enabled": False}])
        assert not settings_store.has_chatgpt(db)
        assert not [c for c in health.run_checks(db) if c["key"] == "chatgpt"]
        settings_store.set_setting(db, "ai_providers", [{"id": "gpt", "kind": "chatgpt", "label": "ChatGPT"}])
        assert settings_store.has_chatgpt(db)
        assert [c for c in health.run_checks(db) if c["key"] == "chatgpt"]


# --- B7 + proposals: descriptions -----------------------------------------------------------------

def _described(db, name, summary, *, folder="Comics", cv_issue_id=None, locked=False, missing=False):
    comic = import_file(db, make_cbz(libs_dir() / folder / "Described" / f"{name}.cbz"))
    comic.summary, comic.cv_issue_id, comic.missing = summary, cv_issue_id, missing
    if locked:
        lock(comic, "summary")
    db.flush()
    return comic.id


def libs_dir():
    from app.config import get_config

    return get_config().library_dir


LONG = "A long description of the whole story with many words in it, well over a line."


def test_description_counts(libs):  # noqa: F811
    with session_scope() as db:
        before, before3 = descriptions.report(db), descriptions.report(db, 3)
        _described(db, "Count empty 001", None)
        _described(db, "Count blank 001", "   ")
        _described(db, "Count short 001", "Three word stub", cv_issue_id=501)
        _described(db, "Count long 001", LONG)
        _described(db, "Count locked 001", "Mine", locked=True)
        _described(db, "Count dump 001", None, folder="Dump")
        _described(db, "Count missing 001", None, missing=True)
        after = descriptions.report(db)
        delta = {k: after[k] - before[k] for k in before if k != "min_words"}
        assert delta == {"empty": 2, "short": 1, "locked": 1, "dump_skipped": 1, "comicvine_possible": 1,
                         "total_candidates": 3, "proposals": 0, "comicvine_empty": 0, "comicvine_short": 1}
        assert descriptions.report(db, 3)["short"] == before3["short"]  # 3 words: not short when 3 is enough
        db.rollback()


def test_fill_from_comicvine_proposes_then_applies(libs, monkeypatch):  # noqa: F811
    from app.services import comicvine

    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        ids = {
            "empty": _described(db, "CV empty 001", None, cv_issue_id=601),
            "stub": _described(db, "CV stub 001", "Just three words", cv_issue_id=602),
            "long": _described(db, "CV long 001", LONG, cv_issue_id=603),
            "locked": _described(db, "CV locked 001", None, cv_issue_id=604, locked=True),
            "dump": _described(db, "CV dump 001", None, folder="Dump", cv_issue_id=605),
            "nocv": _described(db, "CV nocv 001", None),
        }
        db.commit()
    asked = []

    class FakeCv:
        def __init__(self, *_a): ...
        def issue(self, issue_id):
            asked.append(issue_id)
            return {"id": issue_id, "issue_number": "1", "volume": {"id": 1},
                    "description": f"<p>The proper text of issue {issue_id}, long enough to be a real line.</p>"
                    if 600 < issue_id < 610 else ""}

    monkeypatch.setattr(comicvine, "ComicVine", FakeCv)
    try:
        out = jobs.HANDLERS["fill_descriptions"](Ctx(), {"source": "comicvine", "min_words": 7})
        assert out.startswith("Found 2 descriptions from ComicVine") and "review" in out
        assert not {603, 604, 605} & set(asked)  # long, locked and Dump comics are never looked up
        with session_scope() as db:
            assert db.get(Comic, ids["empty"]).summary is None  # proposed only
            assert db.get(Comic, ids["stub"]).summary == "Just three words"
            rows = {p["comic_id"]: p for p in proposals.listing(db, "description")}
            assert set(rows) >= {ids["empty"], ids["stub"]}
            assert not {ids["long"], ids["locked"], ids["dump"], ids["nocv"]} & set(rows)
            assert rows[ids["stub"]]["current"] == "Just three words" and rows[ids["stub"]]["source"] == "comicvine"
            assert descriptions.report(db)["proposals"] >= 2
            # a second run does not propose the same comics again
        assert jobs.HANDLERS["fill_descriptions"](Ctx(), {"source": "comicvine"}).startswith("Found 0 descriptions")
        with session_scope() as db:
            lock(db.get(Comic, ids["empty"]), "summary")  # written by hand meanwhile: the proposal must not win
            db.commit()
            result = proposals.apply(db, [rows[ids["empty"]]["id"], rows[ids["stub"]]["id"]])
            assert result == {"applied": 1, "skipped": 1}
            stub = db.get(Comic, ids["stub"])
            assert stub.summary.startswith("The proper text of issue 602") and "summary" not in json.loads(
                stub.locked_fields_json)  # not locked: a hand edit or a better match can replace it
            assert db.get(Comic, ids["empty"]).summary is None
            assert "The proper text of issue 602" in open(stub.path + ".comicvine.json").read()
            assert {p.status for p in db.scalars(select(Proposal).where(
                Proposal.comic_id.in_([ids["empty"], ids["stub"]])))} == {"applied", "rejected"}
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
            proposals.reject(db, [p["id"] for p in proposals.listing(db)])


def test_fill_with_ai_reject_and_stop_after_failures(libs, providers, monkeypatch):  # noqa: F811
    from app.api import admin
    from app.services import ai

    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", TWO)
        mine = _described(db, "AI stub 001", "Short one")
        db.commit()
        # several providers, none picked: the job follows the priority order ("auto")
        queued = []
        monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append(params) or 1)
        admin.fill_descriptions(admin.FillDescriptions(source="ai"), db, _user(db))
        monkeypatch.undo()
        assert queued and queued[0]["provider"] == "auto"
    used = []

    def fake_describe(settings, context, what, cover=None):
        used.append(settings["_provider_id"])
        return "An AI description that is certainly longer than one line." if context["file_name"] == "AI stub 001.cbz" else None

    monkeypatch.setattr(ai, "describe", fake_describe)
    out = jobs.HANDLERS["fill_descriptions"](Ctx(), {"source": "ai", "provider": "home", "lang": "pl"})
    assert out.startswith("Found 1 descriptions from the AI") and set(used) == {"home"}
    with session_scope() as db:
        (row,) = [p for p in proposals.listing(db, "description") if p["comic_id"] == mine]
        assert row["source"] == "ai:home" and row["payload"]["text"].startswith("An AI description")
        assert proposals.reject(db, [row["id"]]) == {"rejected": 1}
        assert db.get(Comic, mine).summary == "Short one" and not proposals.listing(db, "description")

    def broken(*_a, **_kw):
        raise AIError("The API key was rejected")

    monkeypatch.setattr(ai, "describe", broken)
    ctx = Ctx()
    out = jobs.HANDLERS["fill_descriptions"](ctx, {"source": "ai", "provider": "home"})
    assert out.startswith("Stopped after 3 AI errors in a row") and len(ctx.failed) == 3


def test_a_saved_key_is_removed_only_on_request(libs, providers):  # noqa: F811
    from app.api import admin

    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", TWO)
        cards = admin.get_settings(db, _user(db))["ai_providers"]
        admin.put_settings({"ai_providers": cards}, db, _user(db))  # no api_key: kept
        assert settings_store.ai_providers(db)[0]["api_key"] == "sk-ant-secret-0001"
        admin.put_settings({"ai_providers": [cards[0] | {"clear_key": True}, cards[1]]}, db, _user(db))
        stored = settings_store.ai_providers(db)
        assert stored[0]["api_key"] == "" and "clear_key" not in stored[0] and stored[0]["label"] == "Claude"
        assert admin.get_settings(db, _user(db))["ai_providers"][0]["has_key"] is False
        # a newly typed key next to the flag still wins
        admin.put_settings({"ai_providers": [cards[0] | {"clear_key": True, "api_key": "sk-fresh-key-7"}]}, db, _user(db))
        assert settings_store.ai_providers(db)[0]["api_key"] == "sk-fresh-key-7"


def _description_proposals(db, prefix: str, n: int) -> tuple[list[int], list[int]]:
    """n library comics without a description, each with a pending description proposal."""
    comic_ids = [_described(db, f"{prefix} {i:03d}", None) for i in range(1, n + 1)]
    for cid in comic_ids:
        proposals.add(db, "description", cid, {"text": f"{LONG} ({cid})"}, "comicvine")
    db.commit()
    pids = [p.id for p in db.scalars(select(Proposal).where(Proposal.comic_id.in_(comic_ids), Proposal.status == "pending"))]
    return comic_ids, pids


def test_a_few_proposals_are_applied_in_the_request(libs, monkeypatch):  # noqa: F811
    from app.api import admin

    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: pytest.fail("no job for a few rows"))
    with session_scope() as db:
        comic_ids, pids = _description_proposals(db, "Inline apply", proposals.INLINE_APPLY_MAX)
        assert admin.apply_proposals(admin.ProposalIds(ids=pids), db, _user(db)) == {
            "applied": proposals.INLINE_APPLY_MAX, "skipped": 0}
        assert all(db.get(Comic, cid).summary.startswith(LONG) for cid in comic_ids)


def test_a_proposal_that_was_not_written_says_why(libs):  # noqa: F811
    from app.api import admin

    with session_scope() as db:
        comic_ids, pids = _description_proposals(db, "Refused apply", 5)
        written, by_hand, emptied, away, decided = pids
        lock(db.get(Comic, comic_ids[1]), "summary")
        admin.edit_proposal(emptied, admin.ProposalEdit(payload={"text": "  "}), db, _user(db))
        db.get(Comic, comic_ids[3]).missing = True
        proposals.reject(db, [decided])
        gone = max(pids) + 1000
        out = admin.apply_proposals(admin.ProposalIds(ids=[*pids, gone]), db, _user(db))
        assert out["applied"] == 1 and db.get(Comic, comic_ids[0]).summary.startswith(LONG)
        assert out["refused"] == [
            {"id": by_hand, "reason": proposals.BY_HAND}, {"id": emptied, "reason": proposals.NO_TEXT},
            {"id": away, "reason": proposals.FILE_AWAY}, {"id": decided, "reason": proposals.DECIDED},
            {"id": gone, "reason": proposals.DECIDED}]
        assert db.get(Proposal, away).status == "pending"
        proposals.reject(db, [away])


def test_many_proposals_are_applied_by_a_retryable_job(libs, monkeypatch):  # noqa: F811
    from app.api import admin
    from app.models import Job
    from app.services import retry

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append((job_type, params, kw)) or 42)
    with session_scope() as db:
        comic_ids, pids = _description_proposals(db, "Job apply", proposals.INLINE_APPLY_MAX + 3)
        lock(db.get(Comic, comic_ids[0]), "summary")  # written by hand meanwhile
        db.commit()
        assert admin.apply_proposals(admin.ProposalIds(ids=pids + pids[:2]), db, _user(db)) == {
            "job_id": 42, "queued": len(pids)}
        assert queued == [("apply_proposals", {"ids": pids}, {"dedupe": False, "by_owner": True})]
        assert all(db.get(Comic, cid).summary is None for cid in comic_ids)  # nothing written in the request
    assert "apply_proposals" in jobs.JOB_LABELS and "apply_proposals" not in jobs.AUTO_RESUME

    broken_comic = comic_ids[1]
    real_sidecar = proposals.save_sidecar

    def flaky(db, comic):
        if comic.id == broken_comic:
            raise OSError("disk went to sleep")
        return real_sidecar(db, comic)

    monkeypatch.setattr(proposals, "save_sidecar", flaky)
    ctx = Ctx()
    out = jobs.HANDLERS["apply_proposals"](ctx, queued[0][1])
    n = len(pids)
    assert out == f"Applied {n - 2}, skipped 1 (written by hand meanwhile), 1 failed"
    (failed_pid, error), = ctx.failed
    assert "disk went to sleep" in error
    with session_scope() as db:
        assert db.get(Comic, broken_comic).summary is None
        assert db.get(Proposal, failed_pid).status == "pending" and db.get(Proposal, failed_pid).comic_id == broken_comic
        assert db.get(Comic, comic_ids[0]).summary is None
        assert all(db.get(Comic, cid).summary.startswith(LONG) for cid in comic_ids[2:])
        job = Job(type="apply_proposals", params_json=json.dumps({"ids": pids}), status="done",
                  result_json=json.dumps({"failed": [{"id": failed_pid, "error": error}]}))
        db.add(job)
        db.flush()
        check = retry.preflight(db, job, only_failed=True)
        assert check["retryable"] and check["params"]["ids"] == [failed_pid] and check["items"] == 1
        whole = retry.preflight(db, job)
        assert whole["params"]["ids"] == [failed_pid]  # the rest was applied or rejected meanwhile
        assert {s["reason"] for s in whole["skipped"]} == {"Already applied or rejected"}
        db.rollback()

    monkeypatch.setattr(proposals, "save_sidecar", real_sidecar)
    assert jobs.HANDLERS["apply_proposals"](Ctx(), {"ids": pids}) == "Applied 1, skipped 0 (written by hand meanwhile)"
    with session_scope() as db:
        assert db.get(Comic, broken_comic).summary.startswith(LONG)


def test_a_bare_local_server_address_gets_v1_and_a_wrong_path_is_explained(monkeypatch):
    """LM Studio at "http://pc:1234": /models answers 200 with an error object, /v1/models has the list."""
    from app.services import ai

    assert ai.openai_base_url({"ai_base_url": "http://pc:1234"}, local=True) == "http://pc:1234/v1"
    assert ai.openai_base_url({"ai_base_url": "http://pc:1234/"}, local=True) == "http://pc:1234/v1"
    assert ai.openai_base_url({"ai_base_url": "http://pc:1234/v1/"}, local=True) == "http://pc:1234/v1"
    assert ai.openai_base_url({"ai_base_url": "http://pc/api/v1"}, local=True) == "http://pc/api/v1"
    assert ai.openai_base_url({}, local=False) == "https://api.openai.com/v1"

    calls = []

    class Resp:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    def fake_get(url, headers=None, timeout=None):
        calls.append(url)
        if url.endswith("/v1/models"):
            return Resp({"data": [{"id": "gemma-4-12b-it-qat"}, {"id": "whisper"}]})
        return Resp({"error": "Unexpected endpoint or method. (GET /models)"})

    monkeypatch.setattr(ai.httpx, "get", fake_get)
    assert ai.list_models({"ai_provider": "local", "ai_base_url": "http://pc:1234"}) == ["gemma-4-12b-it-qat", "whisper"]
    assert calls == ["http://pc:1234/v1/models"]
    with pytest.raises(ai.AIError, match="model list"):
        ai.list_models({"ai_provider": "local", "ai_base_url": "http://pc:1234/api"})

