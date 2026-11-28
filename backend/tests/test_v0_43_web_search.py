"""0.43: web search when the AI does not know (services/web_search.py). Step 1 is the plain call; step 2 (the
same question with the provider's web search tool) runs only when step 1 left a field that matters empty, the
provider has web search on and its test passed, and today's budget is not used up. Only empty fields are taken,
owner-locked fields stay, the cited pages are kept and returned, every search is counted in the AI usage. No
provider is called: step 1 is mocked (ai._send), step 2 and the provider test go through a mocked httpx.post.
Made-up names only."""

import json

import httpx
import pytest
from sqlalchemy import delete, select

from app import settings_store
from app.api import admin, common
from app.db import session_scope
from app.models import AiUsage, utcnow
from app.services import ai, ai_fill, ai_usage, web_search
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

AZURE = {"id": "azure", "kind": "openai", "label": "Azure", "api_key": "k-azure-000000001", "model": "m-web",
         "base_url": "https://example-resource.openai.azure.com/openai/v1"}
LOCAL = {"id": "lm", "kind": "local", "label": "LM", "api_key": "", "model": "m-local",
         "base_url": "http://127.0.0.1:9/v1"}
SOURCE = {"url": "https://example.org/series/pubweb", "title": "Pubweb Series at Example"}


def _responses(answer: dict | str, searched: bool = True) -> dict:
    text = answer if isinstance(answer, str) else json.dumps(answer)
    output = [{"type": "reasoning", "summary": []}]
    if searched:
        output.append({"type": "web_search_call", "status": "completed",
                       "action": {"type": "search", "query": "pubweb publisher",
                                  "sources": [{"url": "https://example.net/consulted", "title": "Consulted"}]}})
    output.append({"type": "message", "content": [{"type": "output_text", "text": text, "annotations": [
        {"type": "url_citation", "url": SOURCE["url"], "title": SOURCE["title"], "start_index": 0, "end_index": 4}]}]})
    return {"output": output, "usage": {"input_tokens": 8179, "output_tokens": 92}}


@pytest.fixture
def web(monkeypatch):
    """Azure with web search on and tested; step 1 answers from ``state["first"]``, step 2 from
    ``state["second"]``; the requests to /responses are kept."""
    state: dict = {"first": {}, "second": {}, "posts": [], "searched": True}

    def send(settings, prompt, cover, system=None, schema=None):
        ai._got_usage("openai", {"prompt_tokens": 100, "completion_tokens": 10})
        return dict(state["first"])

    def post(url, json=None, headers=None, timeout=None):
        state["posts"].append({"url": url, "body": json, "headers": headers})
        return httpx.Response(200, json=_responses(state["second"], state["searched"]),
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(ai, "_send", send)
    monkeypatch.setattr(web_search.httpx, "post", post)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [AZURE | {"web_search": True, "web_search_ok": True}])
        settings_store.set_setting(db, "web_search_daily", 50)
        db.execute(delete(AiUsage))
    yield state
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])
        settings_store.set_setting(db, "web_search_daily", 50)


def _settings(db, pid: str = "azure") -> dict:
    return settings_store.provider_settings(db, pid, allow_disabled=True)


def test_step_two_only_when_step_one_left_a_field_empty(web):
    web["first"] = {"universe": "Pubweb Universe", "publisher": "Known Press", "notes": None}
    web["second"] = {"universe": "Other", "publisher": "Web Press", "notes": None}
    with session_scope() as db:
        out = ai.suggest_series(_settings(db), {"series": "Pubweb"})
    assert not web["posts"] and out["publisher"] == "Known Press" and "web" not in out
    web["first"] = {"universe": "Pubweb Universe", "publisher": None, "notes": None}
    with session_scope() as db:
        out = ai.suggest_series(_settings(db), {"series": "Pubweb"})
    assert len(web["posts"]) == 1
    sent = web["posts"][0]
    assert sent["url"].endswith("/openai/v1/responses")
    assert sent["body"]["tools"] == [{"type": "web_search"}] and sent["body"]["text"]["format"]["type"] == "json_schema"
    assert sent["headers"]["api-key"] == AZURE["api_key"]  # Azure's own header next to the Bearer one
    # only the empty field is taken; the known one stays as step 1 gave it
    assert out["publisher"] == "Web Press" and out["universe"] == "Pubweb Universe"
    assert out["web"]["fields"] == ["publisher"]
    assert out["web"]["sources"][0] == SOURCE  # cited pages first, then the consulted ones
    assert {s["url"] for s in out["web"]["sources"]} == {SOURCE["url"], "https://example.net/consulted"}
    with session_scope() as db:  # every search counted with the call
        rows = db.scalars(select(AiUsage).where(AiUsage.web_searches.is_not(None))).all()
        assert [(r.web_searches, r.input_tokens) for r in rows] == [(1, 8179)]
        report = ai_usage.report(db, "today")
        assert sum(r["web_searches"] for r in report["rows"]) == 1
        assert sum(t["web_searches"] for t in report["totals"]) == 1


@pytest.mark.parametrize("case", ["toggle_off", "test_failed", "never_tested", "budget_used", "local"])
def test_no_search_when_not_allowed(web, case):
    provider = AZURE | {"web_search": True, "web_search_ok": True}
    if case == "toggle_off":
        provider["web_search"] = False
    elif case == "test_failed":
        provider["web_search_ok"] = False
    elif case == "never_tested":
        provider.pop("web_search_ok")
    elif case == "local":
        provider = LOCAL | {"web_search": True, "web_search_ok": True}
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [provider])
        if case == "budget_used":
            settings_store.set_setting(db, "web_search_daily", 2)
            db.add(AiUsage(provider_id="azure", provider_kind="openai", model="m", web_searches=2, at=utcnow()))
    web["first"] = {"universe": None, "publisher": None, "notes": None}
    web["second"] = {"universe": "U", "publisher": "P", "notes": None}
    with session_scope() as db:
        out = ai.suggest_series(_settings(db, provider["id"]), {"series": "Pubweb"})
    assert not web["posts"] and out["publisher"] is None and "web" not in out


def test_a_local_model_never_gets_the_toggle(web):
    with session_scope() as db:
        settings_store.save_ai_providers(db, [LOCAL | {"web_search": True}, AZURE | {"web_search": True}])
        stored = {p["id"]: p for p in settings_store.ai_providers(db)}
        assert "web_search" not in stored["lm"] and stored["azure"]["web_search"] is True
        assert not web_search.enabled_for(stored["lm"] | {"web_search": True, "web_search_ok": True})
        assert _settings(db, "lm")["_web_search"] is False


def test_the_provider_test_needs_a_real_search_and_a_failure_switches_it_off(web):
    with session_scope() as db:
        settings_store.save_ai_providers(db, [AZURE | {"web_search": True}])
    web["second"] = "Image Comics publishes Saga."
    from app.main import app
    from tests.test_duplicates_bulk import H, _client

    client = _client(app, "websearch-admin", admin=True)
    try:  # through the real request: the result is saved (committed), not only answered
        res = client.post("/api/admin/ai/providers/azure/test-web-search", headers=H)
    finally:
        client.__exit__(None, None, None)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        entry = next(p for p in settings_store.public_ai_providers(db) if p["id"] == "azure")
    assert entry["web_search_ok"] is True and entry["web_search"] is True and entry["web_search_checked_at"]
    assert web["posts"][-1]["body"]["tools"] == [{"type": "web_search"}]
    with session_scope() as db:  # kept while the provider stays the same; another model must be tested again
        settings_store.save_ai_providers(db, [AZURE | {"web_search": True}])
        assert _settings(db)["_web_search"] is True
        settings_store.save_ai_providers(db, [AZURE | {"web_search": True, "model": "m-other"}])
        assert _settings(db)["_web_search"] is False
    web["searched"] = False  # the model answered from memory: no web_search_call
    with session_scope() as db:
        entry = admin.test_web_search("azure", db, None)
    assert entry["web_search_ok"] is False and entry["web_search"] is False
    assert "web_search_call" in entry["web_search_error"]


def test_parse_responses_counts_searches_and_keeps_citations():
    text, sources, searches = web_search.parse_responses(_responses({"a": 1}))
    assert json.loads(text) == {"a": 1} and searches == 1
    assert sources[0]["url"] == SOURCE["url"] and len(sources) == 2


def test_the_ai_fill_keeps_owner_locked_fields_and_stores_the_sources(libs, web):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Pubweb" / "Pubweb Saga 001 (2020).cbz"))
        comic.publisher_name = "Owner Press"
        comic.locked_fields_json = json.dumps(["publisher_name"])
        comic.year = None
        db.commit()  # nothing open while the AI answers (usage rows are written by their own session)
        settings = _settings(db)
        web["first"] = {"series": "Pubweb Saga", "number": "1", "publisher": None, "year": None, "title": None,
                        "summary": None, "writer": [], "artist": [], "confidence": 0.8}
        web["second"] = {"series": "Pubweb Saga", "publisher": "Web Press", "year": 2020, "title": None,
                         "summary": None, "writer": ["Ann Example"], "artist": [], "confidence": 0.9}
        data = ai.suggest(settings, comic)
        assert data["_web"]["fields"] == ["year", "publisher", "writer"]
        filled = ai_fill.apply(comic, data, "azure")
        assert comic.publisher_name == "Owner Press" and "publisher_name" not in filled  # locked: untouched
        assert comic.year == 2020 and "writer" in filled
        stored = json.loads(comic.web_sources_json)
        assert stored["fields"] == ["year", "writer"] and stored["sources"][0]["url"] == SOURCE["url"]
        db.flush()
        detail = common.comic_detail(comic, None, None, None)
        assert detail["web_sources"]["fields"] == ["year", "writer"]


def test_a_dump_publisher_from_the_web_shows_its_sources(libs, web):  # noqa: F811
    from app import jobs
    from app.api import manage
    from app.models import Job, OrganizeItem
    from app.services import dump_publishers, organizer

    with session_scope() as db:
        settings_store.set_setting(db, "auto_ai_fill", True)
        # 0.46: the Dump publishers have their own share (5%): other tests' Dump frames in the shared database go in
        # earlier batches, so the day's budget must leave room for ours
        settings_store.set_setting(db, "web_search_daily", 1000)
        comics = [import_file(db, make_cbz(libs / "Dump" / "Pubsearch" / f"Pubsearch Saga v{n:02d} (2020).cbz"))
                  for n in (1, 2)]
        for c in comics:
            c.language = "en"
        db.flush()
        ids = [organizer.propose(db, c).id for c in comics]
    # step 1: nobody knows any series; step 2: the web knows ours
    web["first"] = {"frames": []}
    real_send = ai._send

    def send(settings, prompt, cover, system=None, schema=None):
        entries = json.loads(prompt.split("\n\n", 1)[1])["series"]
        web["second"] = {"frames": [{"id": e["id"], "publisher": "Searched Press" if e.get("series") ==
                                     "Pubsearch Saga" else None, "source_url": SOURCE["url"]}  # 0.45: per entry
                                    for e in entries]}
        return {"frames": [{"id": e["id"], "publisher": None} for e in entries]}

    ai._send = send
    try:
        job_id = jobs.enqueue("dump_publishers")
        jobs._run(job_id)
    finally:
        ai._send = real_send
    with session_scope() as db:
        assert db.get(Job, job_id).status == "done"
        item = db.get(OrganizeItem, ids[0])
        edited = json.loads(item.edited_json)
        assert item.publisher == "Searched Press"
        assert dump_publishers.AI_PUBLISHER in edited and dump_publishers.WEB_PUBLISHER in edited
        entry = manage._item_dict(item, item.comic, db)
        assert entry["publisher_sources"][0]["url"] == SOURCE["url"]
        # a file proposed again keeps the hint and its sources (the kept answer)
        organizer.propose(db, item.comic)
        assert manage._item_dict(item, item.comic, db)["publisher_sources"][0]["url"] == SOURCE["url"]
