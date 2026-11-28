"""0.90: one passing TLS error of the Azure provider moved the AI jobs to the local model, which had been unreachable
for days, and the jobs ended "Stopped: Local model is unavailable".
A passing fault (no connection, TLS, a timeout, HTTP 5xx) is asked again twice before anyone moves on, a fallback that
failed a moment ago or does not answer a probe is skipped, and a job goes back to the first provider later."""

import threading

import httpx
import pytest

from app import jobs
from app.services import ai, service_alerts as sa
from app.services.ai import AIError, ContentFiltered, ProviderChain, ProviderUnavailable

REQ = httpx.Request("POST", "http://x/v1/chat/completions")
REAL_PROBE = ai._probe  # conftest replaces it in every test
GOOD = {"choices": [{"message": {"content": '{"series": "X"}'}}]}


def _settings(pid: str, kind: str = "openai") -> dict:
    return {"ai_provider": kind, "ai_model": "m", "ai_base_url": f"http://{pid}/v1", "_provider_id": pid,
            "_provider_label": pid.upper()}


@pytest.fixture
def retries(monkeypatch):
    """Retries on, with the pauses recorded instead of slept."""
    waits: list[float] = []
    monkeypatch.setattr(ai, "TRANSIENT_DELAYS", (5.0, 20.0))
    monkeypatch.setattr(ai, "_retry_wait", lambda s: waits.append(s) or True)
    sa.reset()
    yield waits
    sa.reset()


def _replies(monkeypatch, *answers):
    """httpx.post answers in turn: an exception is raised, an int is that HTTP status, else the good answer."""
    calls = []

    def post(url, **kw):
        calls.append(url)
        a = answers[min(len(calls) - 1, len(answers) - 1)]
        if isinstance(a, BaseException):
            raise a
        if isinstance(a, int):
            return httpx.Response(a, text="busy", request=REQ)
        return httpx.Response(200, json=GOOD, request=REQ)

    monkeypatch.setattr(httpx, "post", post)
    return calls


def test_a_tls_error_is_asked_again_and_the_answer_is_used(monkeypatch, retries):
    tls = httpx.ConnectError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol")
    calls = _replies(monkeypatch, tls, httpx.ReadTimeout("timed out"), "ok")
    assert ai._ask(_settings("azure"), "p", None) == {"series": "X"}
    assert len(calls) == 3 and retries == [5.0, 20.0]
    entry = sa._state["ai:azure"]  # each failed attempt is recorded, the answer ends the episode
    assert entry["count"] == 2 and entry["recovered_at"] is not None
    assert not ai.recently_down(_settings("azure"))


def test_a_server_error_is_retried_but_gives_up_after_three_attempts(monkeypatch, retries):
    calls = _replies(monkeypatch, 503)
    with pytest.raises(ProviderUnavailable) as exc:
        ai._ask(_settings("azure"), "p", None)
    assert exc.value.transient and len(calls) == 3 and retries == [5.0, 20.0]
    assert ai.recently_down(_settings("azure"))


@pytest.mark.parametrize("status", [401, 403, 404, 429])
def test_a_rejected_key_a_wrong_address_or_a_quota_is_not_retried(monkeypatch, retries, status):
    calls = _replies(monkeypatch, status)
    with pytest.raises(ProviderUnavailable) as exc:
        ai._ask(_settings("azure"), "p", None)
    assert not exc.value.transient and len(calls) == 1 and retries == []


def test_a_plain_4xx_and_a_content_filter_refusal_are_not_retried(monkeypatch, retries):
    calls = _replies(monkeypatch, 400)
    with pytest.raises(AIError) as exc:
        ai._ask(_settings("azure"), "p", None)
    assert not isinstance(exc.value, ProviderUnavailable) and len(calls) == 1

    refusal = {"error": {"code": "content_filter", "message": "filtered"}}
    calls.clear()
    monkeypatch.setattr(httpx, "post", lambda url, **kw: calls.append(url) or httpx.Response(400, json=refusal,
                                                                                               request=REQ))
    with pytest.raises(ContentFiltered):
        ai._ask(_settings("azure"), "p", None)
    assert len(calls) == 1 and retries == []


def test_a_provider_down_a_moment_ago_and_a_request_path_call_are_asked_once(monkeypatch, retries):
    calls = _replies(monkeypatch, httpx.ConnectError("refused"))
    ai.mark_down(_settings("local"))
    with pytest.raises(ProviderUnavailable):
        ai._ask(_settings("local"), "p", None)
    assert len(calls) == 1
    calls.clear()
    with pytest.raises(ProviderUnavailable):
        ai._ask(_settings("other") | {"_timeout": 10}, "p", None)
    assert len(calls) == 1 and retries == []


def test_a_cut_short_pause_ends_the_retries(monkeypatch, retries):
    monkeypatch.setattr(ai, "_retry_wait", lambda s: False)
    calls = _replies(monkeypatch, httpx.ConnectError("refused"), "ok")
    with pytest.raises(ProviderUnavailable):
        ai._ask(_settings("azure"), "p", None)
    assert len(calls) == 1


def test_retry_wait_is_cut_short_by_a_stop_or_a_job_that_must_step_aside(monkeypatch):
    assert jobs.retry_wait(0.01) is True
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(jobs, "_stop", stop)
    assert jobs.retry_wait(30) is False
    monkeypatch.setattr(jobs, "_stop", threading.Event())

    class Ctx:
        def should_yield(self):
            return True

    jobs._current.ctx = Ctx()
    try:
        assert jobs.retry_wait(30) is False
    finally:
        jobs._current.ctx = None


# --- the fallback -------------------------------------------------------------------------------------------------

def test_a_job_does_not_move_to_a_fallback_that_failed_a_moment_ago():
    chain = ProviderChain([_settings("azure"), _settings("local")])
    ai.mark_down(_settings("local"))
    assert not chain.has_fallback()
    # the job's own provider stays (the job stops on it with its own error, not "Local model is unavailable")
    assert chain.failed(ProviderUnavailable("tls")) == "skip" and chain.settings["_provider_id"] == "azure"


def test_a_fallback_that_does_not_answer_a_probe_is_skipped_and_remembered(monkeypatch):
    probed = []

    def probe(settings):
        probed.append(settings["_provider_id"])
        return settings["_provider_id"] != "local"

    monkeypatch.setattr(ai, "_probe", probe)
    chain = ProviderChain([_settings("azure"), _settings("local"), _settings("claude", "anthropic")])
    assert chain.failed(ProviderUnavailable("tls")) == "retry" and chain.settings["_provider_id"] == "claude"
    assert probed == ["local", "claude"] and ai.recently_down(_settings("local"))
    chain2 = ProviderChain([_settings("azure"), _settings("local")])
    assert not chain2.has_fallback() and probed == ["local", "claude"]  # remembered: no second probe


def test_the_probe_asks_the_model_list_and_counts_any_answer_but_a_server_error(monkeypatch):
    monkeypatch.setattr(ai, "_probe", REAL_PROBE)
    got = []

    def get(url, **kw):
        got.append((url, kw.get("timeout")))
        return httpx.Response(404 if "azure" in url else 502, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    assert ai._probe(_settings("azure")) is True
    assert ai._probe(_settings("local", "local")) is False
    assert got[0] == ("http://azure/v1/models", ai.PROBE_TIMEOUT)

    def refused(url, **kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", refused)
    assert ai._probe(_settings("local", "local")) is False
    assert ai._probe(_settings("claude", "anthropic")) is True  # not probed


def test_a_job_goes_back_to_the_first_provider_after_a_while(monkeypatch):
    chain = ProviderChain([_settings("azure"), _settings("local")])
    assert chain.failed(ProviderUnavailable("tls")) == "retry" and chain.settings["_provider_id"] == "local"
    chain.ok()
    assert chain.settings["_provider_id"] == "local"  # a moment later: still the fallback
    ai._down["azure"] -= ai.RETURN_AFTER + 1
    chain.end_detour()  # the next item
    assert chain.settings["_provider_id"] == "azure"
    assert "back to the provider before it" in chain.summary()


def test_a_single_request_skips_a_fallback_that_is_down(monkeypatch):
    asked = []

    def call(settings):
        asked.append(settings["_provider_id"])
        raise ProviderUnavailable("down")

    ai.mark_down(_settings("b"))
    with pytest.raises(ProviderUnavailable):
        ai.with_fallback([_settings("a"), _settings("b"), _settings("c")], call)
    assert asked == ["a", "c"]
