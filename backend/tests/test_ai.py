import json
from types import SimpleNamespace

import httpx

from app.services import ai


def fake_comic():
    lib = SimpleNamespace(path="/library/Dump", kind="comic", is_dump=True)
    return SimpleNamespace(
        path="/library/Dump/spawn_300.cbz", library=lib, file_name="spawn_300.cbz", page_count=48,
        file_size=40 * 1024 * 1024, series_name="spawn", number="300", volume=None, year=None, title=None,
        publisher_name=None, format="issue", summary=None, tags=[], collected_json="[]", meta_status="unmatched", language=None,
        creators_json="{}",
    )


def test_openai_compatible_suggestion(monkeypatch):
    sent = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        sent["url"], sent["body"] = url, json
        content = '```json\n{"series": "Spawn", "number": "300", "year": 2019, "month": 13, "publisher": "Image", ' \
                  '"format": "issue", "kind": "comic", "tags": ["Al Simmons", " "], "collected": [], ' \
                  '"confidence": 1.4, "notes": "Cover reads Spawn #300", "title": null, "volume": null, "summary": null}\n```'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(ai.httpx, "post", fake_post)
    settings = {"ai_provider": "local", "ai_model": "llava", "ai_base_url": "http://ollama:11434/v1", "ai_send_cover": False}
    result = ai.suggest(settings, fake_comic())
    assert sent["url"] == "http://ollama:11434/v1/chat/completions"
    assert "spawn_300.cbz" in json.dumps(sent["body"])
    assert result["series"] == "Spawn" and result["year"] == 2019 and result["publisher"] == "Image"
    assert result["month"] is None            # invalid month dropped
    assert result["tags"] == ["Al Simmons"]   # blanks removed
    assert result["confidence"] == 1.0        # clamped


def test_ai_off_is_an_error():
    try:
        ai.suggest({"ai_provider": "off"}, fake_comic())
    except ai.AIError as exc:
        assert "not configured" in str(exc)
    else:
        raise AssertionError("expected AIError")


def _lm_studio(monkeypatch, *, vision: bool):
    """LM Studio: knows only json_schema/text, and a text-only model refuses images."""
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(json)
        if json["response_format"]["type"] != "json_schema":
            return httpx.Response(400, json={"error": "'response_format.type' must be 'json_schema' or 'text'"})
        if not vision and any(p.get("type") == "image_url" for p in json["messages"][1]["content"]):
            return httpx.Response(400, json={"error": {"message": "The provided messages contain images, but "
                                                                  "gemma does not support image inputs."}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"series": "Spawn"}'}}]})

    monkeypatch.setattr(ai.httpx, "post", fake_post)
    monkeypatch.setattr(ai, "_cover_jpeg", lambda comic: b"jpeg")
    return calls


def test_text_only_model_is_asked_again_without_the_cover(monkeypatch):
    calls = _lm_studio(monkeypatch, vision=False)
    settings = {"ai_provider": "local", "ai_model": "gemma", "ai_base_url": "http://pc:1234"}
    assert ai.suggest(settings, fake_comic())["series"] == "Spawn"
    assert len(calls) == 2 and all(p["type"] == "text" for p in calls[1]["messages"][1]["content"])


def test_other_400_is_shown_as_is_not_hidden_by_a_json_object_retry(monkeypatch):
    def fake_post(url, json=None, headers=None, timeout=None):
        if json["response_format"]["type"] != "json_schema":
            return httpx.Response(400, json={"error": "'response_format.type' must be 'json_schema' or 'text'"})
        return httpx.Response(400, json={"error": {"message": "Context length exceeded"}})

    monkeypatch.setattr(ai.httpx, "post", fake_post)
    settings = {"ai_provider": "local", "ai_model": "gemma", "ai_base_url": "http://pc:1234", "ai_send_cover": False}
    try:
        ai.suggest(settings, fake_comic())
    except ai.AIError as exc:
        assert "Context length exceeded" in str(exc)
    else:
        raise AssertionError("expected AIError")


def test_schema_refused_falls_back_to_json_object(monkeypatch):
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(json["response_format"]["type"])
        if json["response_format"]["type"] == "json_schema":
            return httpx.Response(400, json={"error": {"message": "response_format json_schema is not supported"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"series": "Spawn"}'}}]})

    monkeypatch.setattr(ai.httpx, "post", fake_post)
    settings = {"ai_provider": "local", "ai_model": "old", "ai_base_url": "http://pc:1234", "ai_send_cover": False}
    assert ai.suggest(settings, fake_comic())["series"] == "Spawn"
    assert calls == ["json_schema", "json_object"]
