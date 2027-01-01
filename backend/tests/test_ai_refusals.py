"""A model that declines a question (Anthropic ``stop_reason`` "refusal", a ``refusal`` in an OpenAI message) says no to
this item, not to the job: the next provider is asked for this one item, nothing counts towards "three errors in a
row", and the job goes on with the next item. No provider is called: httpx.post is mocked. Made-up names only."""

import types

import httpx2
import pytest
from sqlalchemy import update

from app import jobs
from app.db import session_scope
from app.models import Comic
from app.services import ai, ai_fill
from app.services.ai import AIError, ProviderChain, ProviderUnavailable
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_47_content_filter import (ANSWER, AZURE, STUDIO, Ctx, _completion, _pending, _providers,  # noqa: F401
                                             _resp, posts)

DECLINED_MESSAGE = "The model declined this request"
DECLINED = {"choices": [{"finish_reason": "stop", "message": {
    "role": "assistant", "content": None, "refusal": "I can't help with that."}}],
    "usage": {"prompt_tokens": 1000, "completion_tokens": 5}}


@pytest.fixture(autouse=True)
def nothing_left_pending():
    """The comics these tests leave refused are not the next tests' work."""
    yield
    with session_scope() as db:
        db.execute(update(Comic).where(Comic.meta_status == "pending").values(meta_status="matched"))


def _chain(*names):
    return ProviderChain([{"_provider_id": n, "_provider_label": n} for n in names])


def _declined(posts, settings):
    posts["answer"] = lambda who, cover, text: _resp(200, DECLINED)
    with pytest.raises(AIError) as exc:
        ai._ask(settings, "Identify this file", None)
    return exc.value


def test_a_declined_question_never_counts_towards_three_errors_in_a_row(posts):  # noqa: F811
    exc = _declined(posts, {"ai_provider": "openai", "ai_model": "m", "ai_base_url": AZURE["base_url"],
                            "_provider_id": "azure"})
    assert str(exc) == DECLINED_MESSAGE
    chain = _chain("a")
    for _ in range(5):
        assert chain.failed(exc) == "skip" and chain.item_error(exc) == DECLINED_MESSAGE
        chain.end_detour()
    assert chain.streak == 0 and not chain.stopped
    # the next provider is asked for this one item, and the job keeps its own
    chain = _chain("a", "b")
    assert chain.failed(exc) == "retry" and chain.settings["_provider_id"] == "b"
    chain.ok()
    assert chain.settings["_provider_id"] == "a" and chain.switches == []


def test_anthropics_refusal_is_one_too(monkeypatch):
    reply = types.SimpleNamespace(stop_reason="refusal", content=[], usage=None)
    client = types.SimpleNamespace(messages=types.SimpleNamespace(create=lambda **_kw: reply))
    monkeypatch.setattr("anthropic.Anthropic", lambda **_kw: client)
    with pytest.raises(AIError) as exc:
        ai._ask({"ai_provider": "anthropic", "ai_api_key": "k-made-up-00000001", "ai_model": "m",
                 "_provider_id": "anthropic"}, "Identify this file", None)
    assert str(exc.value) == DECLINED_MESSAGE
    chain = _chain("a")
    assert [chain.failed(exc.value) for _ in range(4)] == ["skip"] * 4


def _anthropic_says(monkeypatch, status: int, kind: str, message: str) -> AIError:
    """What ``_ask`` raises when the real client gets this answer (no request is made)."""
    import anthropic

    answer = httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": message}})
    real = anthropic.Anthropic
    monkeypatch.setattr("anthropic.Anthropic", lambda **kw: real(
        **kw, http_client=httpx2.Client(transport=httpx2.MockTransport(lambda _request: answer))))
    with pytest.raises(AIError) as exc:
        ai._ask({"ai_provider": "anthropic", "ai_api_key": "k-made-up-00000001", "ai_model": "m",
                 "_provider_id": "anthropic"}, "Identify this file", None)
    monkeypatch.undo()
    return exc.value


def test_an_empty_anthropic_balance_is_the_providers_fault_not_the_items(monkeypatch):
    empty = _anthropic_says(monkeypatch, 400, "invalid_request_error",
                            "Your credit balance is too low to access the Anthropic API.")
    billing = _anthropic_says(monkeypatch, 402, "billing_error", "There is a problem with your payment.")
    for exc in (empty, billing):
        assert isinstance(exc, ProviderUnavailable) and not exc.transient and str(exc) == ai.NO_CREDIT
    # every other refused request is about that one item
    other = _anthropic_says(monkeypatch, 400, "invalid_request_error", "messages.0.content: image is too large")
    assert not isinstance(other, ProviderUnavailable) and "image is too large" in str(other)


def test_a_wrong_answer_to_a_refused_item_counts_against_nobody(posts):  # noqa: F811
    exc = _declined(posts, {"ai_provider": "openai", "ai_model": "m", "ai_base_url": AZURE["base_url"],
                            "_provider_id": "azure"})
    chain = _chain("a", "b")
    for _ in range(4):
        assert chain.failed(exc) == "retry"
        assert chain.failed(AIError("The model returned invalid JSON")) == "skip"
        assert chain.item_error(AIError("The model returned invalid JSON")) == DECLINED_MESSAGE
        chain.end_detour()
    assert chain.streak == 0 and chain.settings["_provider_id"] == "a"
    # the job's own provider still stops the job when its answers are unusable three times in a row
    assert [chain.failed(AIError("x")) for _ in range(2)] == ["skip", "skip"]
    assert chain.failed(ProviderUnavailable("down")) in ("retry", "stop")


def test_declined_comics_do_not_stop_the_ai_fill(libs, posts, monkeypatch):  # noqa: F811
    _providers(AZURE)
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    posts["answer"] = lambda who, cover, text: _resp(
        200, DECLINED if "Declined Made-up" in text else _completion(ANSWER))
    ids = _pending(libs, [f"Declined Made-up 00{i} (1995)" for i in range(1, 5)] + ["Willing Made-up 001 (1995)"])
    ctx = Ctx()
    msg = jobs.HANDLERS["ai_fill"](ctx, {"comic_ids": ids})
    assert [f for f in ctx.failed if f[0] in ids] == [(cid, DECLINED_MESSAGE) for cid in ids[:4]]
    assert "Stopped" not in msg, msg
    with session_scope() as db:
        assert db.get(Comic, ids[4]).meta_source == "ai:azure"
    assert not ai_fill.backing_off()


def test_the_next_provider_answers_a_declined_comic(libs, posts, monkeypatch):  # noqa: F811
    _providers(AZURE, STUDIO)
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    posts["answer"] = lambda who, cover, text: _resp(200, DECLINED if who == "azure" else _completion(ANSWER))
    ids = _pending(libs, ["Shared Made-up 001 (1995)"])
    ctx = Ctx()
    jobs.HANDLERS["ai_fill"](ctx, {"comic_ids": ids})
    assert ctx.failed == []
    with session_scope() as db:
        assert db.get(Comic, ids[0]).meta_source == "ai:studio"
