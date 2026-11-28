"""0.47: a content-filter refusal (Azure OpenAI can answer HTTP 400 "The response was
filtered due to the prompt triggering Azure OpenAI's content management policy" for one comic, most likely its cover).
The same provider is asked once more without the cover, then the next provider in the order asks this one question;
when every provider refuses, the comic fails with "Refused by the AI provider's content filter" and the job goes on.
A refusal never switches the job's provider, never counts as one of "three errors in a row", never starts the ai_fill
back-off, and leaves a usage row (ok=0, with the reason) per refused call. No provider is called: httpx.post is
mocked. Made-up names only."""

import json

import httpx
import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import AiUsage, Comic
from app.services import ai, ai_fill, web_search
from app.services.ai import (CONTENT_FILTER_MESSAGE, AIError, ContentFiltered, ProviderChain, ProviderUnavailable,
                             content_filter_error, with_fallback)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_43_web_search import _responses, _settings, web  # noqa: F401 (fixture)

AZURE = {"id": "azure", "kind": "openai", "label": "Azure", "api_key": "k-azure-000000001", "model": "m-azure",
         "base_url": "https://example-resource.openai.azure.com/openai/v1"}
STUDIO = {"id": "studio", "kind": "local", "label": "LM Studio", "api_key": "", "model": "m-local",
          "base_url": "http://127.0.0.1:9/v1"}

# Azure OpenAI's prompt filter (learn.microsoft.com: content filtering, "Inappropriate input prompt")
FILTERED = {"error": {
    "message": "The response was filtered due to the prompt triggering Azure OpenAI's content management policy. "
               "Please modify your prompt and retry. To learn more about our content filtering policies please read "
               "our documentation: https://go.microsoft.com/fwlink/?linkid=2198766",
    "type": None, "param": "prompt", "code": "content_filter", "status": 400,
    "innererror": {"code": "ResponsibleAIPolicyViolation", "content_filter_result": {
        "sexual": {"filtered": False, "severity": "safe"}, "violence": {"filtered": True, "severity": "medium"}}}}}
BAD_PARAMETER = {"error": {"message": "Unrecognized request argument supplied: reasoning_effort",
                           "type": "invalid_request_error", "param": "reasoning_effort", "code": "invalid_parameter"}}
ANSWER = {"title": "From AI", "summary": "A made-up description. " * 3, "confidence": 0.9, "year": 1995,
          "publisher": "Made-up Press", "writer": ["A. Writer"], "artist": []}


def _resp(status: int, body, url: str = "http://x/v1/chat/completions") -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", url))


def _completion(answer: dict | None, finish: str = "stop") -> dict:
    return {"choices": [{"finish_reason": finish, "message": {
        "role": "assistant", "content": json.dumps(answer) if answer is not None else None}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 50}}


def _has_cover(body: dict) -> bool:
    return any(part.get("type") == "image_url" for part in body["messages"][1]["content"])


def _text(body: dict) -> str:
    return "".join(part.get("text", "") for part in body["messages"][1]["content"])


@pytest.fixture
def posts(monkeypatch):
    """Every chat-completions request: (provider "azure"/"studio", cover sent, prompt text). ``answer(provider,
    cover, text)`` in the returned dict decides the reply."""
    state: dict = {"posts": [], "answer": None}

    def post(url, json=None, headers=None, timeout=None):
        who = "azure" if "azure" in url else "studio"
        cover = _has_cover(json)
        state["posts"].append((who, cover, _text(json)))
        return state["answer"](who, cover, _text(json))

    monkeypatch.setattr(ai.httpx, "post", post)
    with session_scope() as db:
        db.execute(delete(AiUsage))
    yield state
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])


def _usage() -> list[tuple]:
    with session_scope() as db:
        return [(u.provider_id, bool(u.ok), u.error) for u in db.scalars(select(AiUsage).order_by(AiUsage.id))]


def _providers(*items):
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", list(items))


def _pending(root, names):
    with session_scope() as db:
        ids = []
        for name in names:
            c = import_file(db, make_cbz(root / "Comics" / "Filter" / f"{name}.cbz"))
            c.meta_status, c.summary = "pending", None
            ids.append(c.id)
        db.commit()
    return ids


class Ctx:
    job_id = 0

    def __init__(self):
        self.failed = []

    def update(self, **_kw): ...

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


# --- recognising a refusal ---------------------------------------------------------------------------

def test_the_azure_refusal_is_recognised_from_the_error_body():
    assert content_filter_error(_resp(400, FILTERED)) == "HTTP 400 content_filter"
    inner_only = {"error": {"message": "x", "code": None, "innererror": {"code": "ResponsibleAIPolicyViolation"}}}
    assert content_filter_error(_resp(400, inner_only)) == "HTTP 400 ResponsibleAIPolicyViolation"
    message_only = {"error": {"message": FILTERED["error"]["message"]}}
    assert content_filter_error(_resp(400, message_only)) == "HTTP 400 content management policy"
    # not a refusal: another 400, the same body with another status, the filter's own "did not run" code
    assert content_filter_error(_resp(400, BAD_PARAMETER)) is None
    assert content_filter_error(_resp(500, FILTERED)) is None
    assert content_filter_error(_resp(400, {"error": {"code": "content_filter_error", "message": "not run"}})) is None


def test_a_refusal_with_the_cover_then_an_answer_without_it_on_the_same_provider(posts):
    posts["answer"] = lambda who, cover, text: _resp(400, FILTERED) if cover else _resp(200, _completion(ANSWER))
    settings = {"ai_provider": "openai", "ai_model": "m", "ai_base_url": AZURE["base_url"], "_provider_id": "azure"}
    assert ai._ask(settings, "Identify this file", b"cover-bytes")["title"] == "From AI"
    assert [(w, c) for w, c, _ in posts["posts"]] == [("azure", True), ("azure", False)]
    (pid1, ok1, err1), (pid2, ok2, err2) = _usage()
    assert (pid1, ok1, pid2, ok2, err2) == ("azure", False, "azure", True, None)
    assert err1 == f"{CONTENT_FILTER_MESSAGE} (HTTP 400 content_filter, cover sent)"


def test_a_filtered_answer_finish_reason_content_filter_is_a_refusal(posts):
    posts["answer"] = lambda who, cover, text: _resp(200, _completion(None, "content_filter"))
    settings = {"ai_provider": "openai", "ai_model": "m", "ai_base_url": AZURE["base_url"], "_provider_id": "azure"}
    with pytest.raises(ContentFiltered) as exc:
        ai._ask(settings, "Identify this file", b"cover-bytes")
    assert str(exc.value) == CONTENT_FILTER_MESSAGE
    assert [c for _, c, _ in posts["posts"]] == [True, False]  # asked again without the cover, refused again
    assert [(ok, err) for _, ok, err in _usage()] == [
        (False, f"{CONTENT_FILTER_MESSAGE} (finish_reason content_filter, cover sent)"),
        (False, f"{CONTENT_FILTER_MESSAGE} (finish_reason content_filter)")]


def test_a_normal_400_is_still_an_error_and_not_asked_again(posts):
    posts["answer"] = lambda who, cover, text: _resp(400, BAD_PARAMETER)
    settings = {"ai_provider": "openai", "ai_model": "m", "ai_base_url": AZURE["base_url"], "_provider_id": "azure"}
    with pytest.raises(AIError) as exc:
        ai._ask(settings, "Identify this file", b"cover-bytes")
    assert not isinstance(exc.value, (ContentFiltered, ProviderUnavailable))
    assert "AI server error 400" in str(exc.value) and len(posts["posts"]) == 1
    # and with_fallback does not ask the next provider for it
    asked = []

    def call(s):
        asked.append(s["_provider_id"])
        return ai._ask(s | settings, "p", None)

    with pytest.raises(AIError):
        with_fallback([{"_provider_id": "azure"}, {"_provider_id": "studio"}], call)
    assert asked == ["azure"]


# --- the chain ---------------------------------------------------------------------------------------

def test_with_fallback_asks_the_next_provider_after_a_refusal():
    asked = []

    def call(s):
        asked.append(s["_provider_id"])
        if s["_provider_id"] == "a":
            raise ContentFiltered("HTTP 400 content_filter")
        return "ok"

    chain = [{"_provider_id": "a"}, {"_provider_id": "b"}]
    assert with_fallback(chain, call) == ("ok", chain[1]) and asked == ["a", "b"]
    with pytest.raises(ContentFiltered, match=CONTENT_FILTER_MESSAGE):
        with_fallback(chain[:1], call)


def test_the_chain_detours_for_one_item_without_a_switch_or_a_streak():
    chain = ProviderChain([{"_provider_id": i, "_provider_label": i} for i in ("a", "b", "c")])
    for _ in range(5):  # more than STREAK refusals: never "stop", never a switch
        assert chain.failed(ContentFiltered()) == "retry" and chain.settings["_provider_id"] == "b"
        assert chain.failed(ContentFiltered()) == "retry" and chain.settings["_provider_id"] == "c"
        assert chain.failed(ContentFiltered()) == "skip" and chain.settings["_provider_id"] == "a"
        assert chain.item_error(ContentFiltered()) == CONTENT_FILTER_MESSAGE
        chain.end_detour()
    assert chain.switches == [] and chain.streak == 0 and not chain.stopped
    # a refusal, then the next provider down: the item still fails as refused, and the job keeps "a"
    assert chain.failed(ContentFiltered()) == "retry"
    assert chain.failed(ProviderUnavailable("down")) == "retry" and chain.settings["_provider_id"] == "c"
    assert chain.failed(ProviderUnavailable("down")) == "skip"
    assert chain.item_error(ProviderUnavailable("down")) == CONTENT_FILTER_MESSAGE
    chain.end_detour()
    assert chain.settings["_provider_id"] == "a" and chain.switches == []
    # an answer ends the detour: the next item starts with "a"
    chain.failed(ContentFiltered())
    chain.ok()
    assert chain.settings["_provider_id"] == "a" and chain.item_error(AIError("x")) == "x"


# --- the AI fill job ---------------------------------------------------------------------------------

def test_a_refusal_without_the_cover_then_the_next_provider_answers(libs, posts, monkeypatch):  # noqa: F811
    _providers(AZURE, STUDIO)
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    posts["answer"] = lambda who, cover, text: _resp(400, FILTERED) if who == "azure" \
        else _resp(200, _completion(ANSWER))
    ids = _pending(libs, ["Venomous Made-up 001 (1995)"])
    ctx = Ctx()
    msg = jobs.HANDLERS["ai_fill"](ctx, {})
    # (other tests' pending comics may be asked too: only this one's requests count)
    mine = [(w, c) for w, c, text in posts["posts"] if "Venomous Made-up" in text]
    assert mine == [("azure", True), ("azure", False), ("studio", True)]
    assert ctx.failed == [] and "failed" not in msg and "switched AI" not in msg, msg
    with session_scope() as db:
        comic = db.get(Comic, ids[0])
        assert comic.meta_source == "ai:studio" and comic.title == "From AI"
    assert not ai_fill.backing_off()
    with session_scope() as db:
        rows = [(u.provider_id, bool(u.ok)) for u in db.scalars(
            select(AiUsage).where(AiUsage.comic_id == ids[0]).order_by(AiUsage.id))]
    assert rows == [("azure", False), ("azure", False), ("studio", True)]
    # the next comic starts with Azure again: the refusal switched nothing
    posts["posts"].clear()
    posts["answer"] = lambda who, cover, text: _resp(200, _completion(ANSWER))
    _pending(libs, ["Calm Made-up 002 (1995)"])
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert [(w, c) for w, c, text in posts["posts"] if "Calm Made-up" in text] == [("azure", True)]


def test_every_provider_refuses_the_comic_fails_and_the_job_goes_on(libs, posts, monkeypatch):  # noqa: F811
    _providers(AZURE, STUDIO)
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)

    def answer(who, cover, text):
        if "Refused Made-up" in text:  # this comic: refused everywhere (LM Studio's own filter: finish_reason)
            return _resp(400, FILTERED) if who == "azure" else _resp(200, _completion(None, "content_filter"))
        return _resp(200, _completion(ANSWER))

    posts["answer"] = answer
    # four refused comics in a row (more than "three errors in a row"), then one that Azure answers
    ids = _pending(libs, [f"Refused Made-up 00{i} (1995)" for i in range(1, 5)] + ["Fine Made-up 001 (1995)"])
    ctx = Ctx()
    msg = jobs.HANDLERS["ai_fill"](ctx, {})
    assert [f for f in ctx.failed if f[0] in ids] == [(cid, CONTENT_FILTER_MESSAGE) for cid in ids[:4]]
    assert "Stopped" not in msg and "switched AI" not in msg and "4 failed" in msg, msg
    assert not ai_fill.backing_off()
    with session_scope() as db:
        assert db.get(Comic, ids[4]).meta_source == "ai:azure"  # the job's own provider answered the last one
        assert db.get(Comic, ids[0]).meta_status == "pending"  # left for the owner's re-run
    with session_scope() as db:
        refused = [(u.provider_id, bool(u.ok), u.error) for u in db.scalars(
            select(AiUsage).where(AiUsage.comic_id.in_(ids), AiUsage.ok.is_(False)))]
    assert len(refused) == 4 * 4  # per comic: Azure with and without the cover, LM Studio with and without
    assert all(err.startswith(CONTENT_FILTER_MESSAGE + " (") for _, _, err in refused)


# --- the web step (Responses API) --------------------------------------------------------------------

@pytest.mark.parametrize("reply", ["error", "incomplete"])
def test_a_refused_web_step_keeps_step_ones_answer_and_records_the_refusal(web, monkeypatch, reply):  # noqa: F811
    def post(url, json=None, headers=None, timeout=None):
        web["posts"].append(url)
        if reply == "error":
            return _resp(400, FILTERED, url)
        return _resp(200, {"status": "incomplete", "incomplete_details": {"reason": "content_filter"},
                           "output": [], "usage": {"input_tokens": 900, "output_tokens": 0}}, url)

    monkeypatch.setattr(web_search.httpx, "post", post)
    web["first"] = {"universe": "Pubweb Universe", "publisher": None, "notes": None}
    with session_scope() as db:
        out = ai.suggest_series(_settings(db), {"series": "Pubweb"})
    assert len(web["posts"]) == 1 and out["publisher"] is None and "web" not in out
    rows = _usage()
    assert [ok for _, ok, _ in rows] == [True, False]  # step 1 answered, step 2 refused
    detail = "HTTP 400 content_filter" if reply == "error" else "incomplete_details content_filter"
    assert rows[1][2] == f"web search: {CONTENT_FILTER_MESSAGE} (web search, {detail})"


def test_a_normal_400_in_the_web_step_is_still_a_plain_error(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(web_search.httpx, "post", lambda url, **_kw: _resp(400, BAD_PARAMETER, url))
    with session_scope() as db:
        settings = _settings(db)
    with pytest.raises(AIError) as exc:
        web_search.call(settings, "p", None, None)
    assert not isinstance(exc.value, ContentFiltered) and "AI server error 400" in str(exc.value)


# --- the context sentence (0.47) ----------------------------------------------------------------

def test_every_call_starts_its_system_text_with_the_context_sentence_once(posts, monkeypatch):
    assert ai.CONTEXT == ("You are cataloguing published comic books, manga and books in a private library; covers "
                          "and pages are published artwork.")
    bodies = []

    def post(url, json=None, headers=None, timeout=None):
        bodies.append(json)
        return _resp(200, _completion({"description": "A made-up text.", "notes": None}))

    monkeypatch.setattr(ai.httpx, "post", post)
    settings = {"ai_provider": "openai", "ai_model": "m", "ai_base_url": AZURE["base_url"], "_provider_id": "azure"}
    ai._ask(settings, "Identify this file", None)  # the default SYSTEM
    ai.describe(settings, {"series": "Made-up"}, "this comic")  # DESCRIBE_SYSTEM
    ai._ask(settings, "p", None, ai.with_context("Own system."))  # already there: not twice
    systems = [b["messages"][0]["content"] for b in bodies]
    assert systems[0] == ai.CONTEXT + "\n" + ai.SYSTEM.format(language="English")
    assert systems[1].startswith(ai.CONTEXT + "\n" + "You write catalogue descriptions")
    assert systems[2] == ai.CONTEXT + "\nOwn system." and all(s.count(ai.CONTEXT) == 1 for s in systems)


def test_the_web_step_gets_the_context_sentence_too(web, monkeypatch):  # noqa: F811
    web["first"] = {"universe": "Pubweb Universe", "publisher": None, "notes": None}
    web["second"] = {"universe": "Pubweb Universe", "publisher": "Web Press", "notes": None}
    with session_scope() as db:
        ai.suggest_series(_settings(db), {"series": "Pubweb"})
    instructions = web["posts"][0]["body"]["instructions"]
    assert instructions.startswith(ai.CONTEXT + "\n") and instructions.count(ai.CONTEXT) == 1
