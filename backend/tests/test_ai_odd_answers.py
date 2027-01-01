"""An answer of an unexpected shape costs one question, never the job: the item fails with a plain message, a usage row
says so and the next item is asked. A name sent as text is one name, not a list of its letters. What a reasoning model
thinks aloud before the JSON is skipped. "Found with a web search" is the app's own mark. No provider is called."""

import json
import types

import pytest
from sqlalchemy import delete, func, select, update

from app import jobs
from app.db import session_scope
from app.models import AiFailure, AiUsage, Comic
from app.services import ai, ai_fill, ai_search, web_search
from app.services.ai import NO_KEY, UNEXPECTED, AIError, ProviderUnavailable
from tests.test_ai_failures import Ctx
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_43_web_search import _responses, _settings, web  # noqa: F401 (fixture)
from tests.test_v0_47_content_filter import ANSWER, AZURE, STUDIO, _pending, _providers, _resp, posts  # noqa: F401

SETTINGS = {"ai_provider": "openai", "ai_model": "m", "ai_base_url": AZURE["base_url"], "_provider_id": "azure"}
CLAUDE = {"id": "claude", "kind": "anthropic", "label": "Claude", "api_key": "", "model": "m-claude"}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    yield
    with session_scope() as db:
        db.execute(update(Comic).where(Comic.meta_status == "pending").values(meta_status="matched"))
        db.execute(delete(AiFailure))


def _message(content) -> dict:
    return {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}]}


ODD = {
    "no message": (200, {"choices": [{"message": None}]}),
    "a list": (200, [1, 2]),
    "choices without a list": (200, {"choices": {"0": 1}}),
    "deeply nested": (200, _message('{"a":' + "[" * 200_000 + "]" * 200_000 + "}")),
    "an error as a list": (400, [{"error": "bad"}]),
    "an error as text": (400, "bad request"),
}


@pytest.mark.parametrize("name", ODD)
def test_an_odd_answer_fails_one_comic_and_the_job_goes_on(libs, posts, name):  # noqa: F811
    status, body = ODD[name]
    _providers(AZURE)
    posts["answer"] = lambda who, cover, text: _resp(status, body) if "Odd Made-up" in text \
        else _resp(200, _message(json.dumps(ANSWER)))
    ids = _pending(libs, [f"Odd Made-up {name} 001 (1995)", f"Even Made-up {name} 002 (1995)"])
    ctx = Ctx()
    message = jobs.HANDLERS["ai_fill"](ctx, {})
    assert "1 failed" in message and [i for i, _ in ctx.failed] == ids[:1]
    with session_scope() as db:
        assert db.get(Comic, ids[1]).meta_source == "ai:azure"
        assert db.scalar(select(func.count(AiUsage.id)).where(AiUsage.comic_id == ids[0], AiUsage.ok.is_(False)))


def test_a_content_in_parts_is_read(posts):  # noqa: F811
    posts["answer"] = lambda *_: _resp(200, _message([{"type": "text", "text": '{"title": '},
                                                      {"type": "text", "text": '"In parts"}'}, "odd"]))
    assert ai._ask(SETTINGS, "p", None) == {"title": "In parts"}


@pytest.mark.parametrize("value, names", [
    ("Ann Writer", ["Ann Writer"]), (["Ann Writer", " ", 7, None], ["Ann Writer"]), (1, []), (True, []),
    ({"name": "Ann"}, []), (None, []), ("  ", [])])
def test_a_list_field_never_becomes_letters(value, names):
    assert ai._clean(ANSWER | {"writer": value})["writer"] == names


@pytest.mark.parametrize("text, title", [
    ('<think>Maybe {"title": "No"}? The file says {1}.</think>\n{"title": "Yes"}', "Yes"),
    ('The file says {1}.\n</think>\n\n```json\n{"title": "Yes"}\n```', "Yes"),
    ('{"title": "Yes"}\nI took {1} from the name.', "Yes"),
    ('Here it is: {"title": "Yes"}', "Yes")])
def test_the_json_is_found_after_the_thoughts(text, title):
    assert ai._parse_json(text) == {"title": title}


@pytest.mark.parametrize("text", ["No.", '{"files": [{"id": 1}, {"id": 2}', '{"a": }'])
def test_a_cut_answer_is_not_read_in_part(text):
    with pytest.raises(AIError):
        ai._parse_json(text)


def test_claude_without_a_key_hands_over_to_the_next_provider(libs, posts, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(ai, "usable_fallback", lambda settings: True)
    with pytest.raises(ProviderUnavailable, match="No API key"):
        ai._ask({"ai_provider": "anthropic", "ai_api_key": "", "ai_model": "m"}, "p", None)
    _providers(CLAUDE, STUDIO)
    posts["answer"] = lambda *_: _resp(200, _message(json.dumps(ANSWER)))
    ids = _pending(libs, ["Keyless Made-up 001 (1995)"])
    assert NO_KEY in jobs.HANDLERS["ai_fill"](Ctx(), {})  # "switched AI: Claude -> LM Studio (...)"
    with session_scope() as db:
        assert db.get(Comic, ids[0]).meta_source == "ai:studio"


def test_one_question_is_not_repeated_by_the_client_too(monkeypatch):
    """The app asks again itself after a passing fault; the Anthropic client did so as well, inside each try."""
    made = []

    def client(**kw):
        made.append(kw)
        reply = types.SimpleNamespace(stop_reason="end_turn", usage=None,
                                      content=[types.SimpleNamespace(type="text", text='{"title": "T"}')])
        return types.SimpleNamespace(messages=types.SimpleNamespace(create=lambda **_kw: reply))

    monkeypatch.setattr("anthropic.Anthropic", client)
    ai._ask({"ai_provider": "anthropic", "ai_api_key": "k-made-up-00000001", "ai_model": "m"}, "p", None)
    assert [kw["max_retries"] for kw in made] == [0]


# --- the web search's own mark -----------------------------------------------------------------------------------

INVENTED = {"fields": ["title", "summary"], "sources": [{"url": "https://example.org/invented", "title": "x"}]}


def test_the_model_cannot_claim_a_web_search(posts):  # noqa: F811
    posts["answer"] = lambda *_: _resp(200, _message(json.dumps(ANSWER | {"_web": INVENTED})))
    assert "_web" not in ai._ask(SETTINGS, "p", None)
    assert "_web" not in ai._ask_web(SETTINGS, "p", None, None, None, web_search.WebPlan(("title",)))


def test_an_answer_without_a_search_names_no_web(web, monkeypatch):  # noqa: F811
    """The second question may be answered from memory although the search was offered: its fields are taken, without
    "found with a web search"."""
    web["first"] = {"universe": "Pubweb Universe", "publisher": None, "notes": None}
    second = {"universe": "Pubweb Universe", "publisher": "Memory Press", "notes": None, "_web": INVENTED}
    reply = _responses(second)
    reply["output"] = [o for o in reply["output"] if o.get("type") != "web_search_call"]
    monkeypatch.setattr(web_search.httpx, "post", lambda url, **_kw: _resp(200, reply, url))
    with session_scope() as db:
        out = ai.suggest_series(_settings(db), {"series": "Pubweb"})
    assert out["publisher"] == "Memory Press" and not out.get("web")


def test_an_odd_answer_of_the_search_keeps_the_first_answer(web, monkeypatch):  # noqa: F811
    web["first"] = {"universe": "Pubweb Universe", "publisher": None, "notes": None}
    monkeypatch.setattr(web_search.httpx, "post", lambda url, **_kw: _resp(200, {"output": [1], "usage": 3}, url))
    with session_scope() as db:
        settings = _settings(db)
        out = ai.suggest_series(settings, {"series": "Pubweb"})
        assert out["universe"] == "Pubweb Universe" and out["publisher"] is None
    monkeypatch.setitem(web_search.CALLS, "openai", lambda *a: {}["gone"])
    with pytest.raises(AIError, match=UNEXPECTED):
        web_search.call(settings, "p", None, None)


def test_a_number_without_end_is_an_empty_field():
    answer = ai._parse_json('{"year": 1e400, "month": -Infinity, "volume": 2, "confidence": Infinity, "cycle_total": 1e999}')
    assert answer == {"year": None, "month": None, "volume": 2, "confidence": None, "cycle_total": None}
    endless = float("inf")
    cleaned = ai._clean({"year": endless, "month": -endless, "volume": 2, "cycle_total": endless})
    assert (cleaned["year"], cleaned["month"], cleaned["volume"], cleaned["cycle_total"]) == (None, None, 2, None)
    assert ai_search._year(endless) is None and ai_search._year(1995.0) == 1995
