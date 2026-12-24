"""Problems of the external services (AI providers, ComicVine, the ChatGPT sign-in, the ISBN catalogues, Whisper)
reach the admins' banner and Diagnostics. A provider can fail for hours (e.g. TLS "unexpected EOF") while the jobs
switch to the local model; without an alert nobody sees it."""

import ssl
import time

import httpx
import pytest

from app import settings_store
from app.db import session_scope
from app.services import ai, isbn_lookup, service_alerts as sa
from app.services.ai import ProviderChain, ProviderUnavailable

H = {"X-Requested-With": "RealLibrary"}


# --- the registry ----------------------------------------------------------------------------------------------------

def test_failures_count_into_one_episode_and_recover_until_acknowledged(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(sa.time, "time", lambda: now[0])
    sa.record_failure("ai:azure", "Azure", sa.TLS, "Cannot reach https://x.openai.azure.com/openai/v1: [SSL] EOF")
    now[0] += 3600
    sa.record_failure("ai:azure", "Azure", sa.TIMEOUT, "timed out", fallback="Local model")
    [alert] = sa.active()
    assert alert["id"] == "ai:azure" and alert["group"] == "ai" and alert["label"] == "Azure"
    assert alert["count"] == 2 and alert["kinds"] == {"tls": 1, "timeout": 1} and alert["kind"] == "timeout"
    assert alert["first_at"] == 1_000_000.0 and alert["last_at"] == 1_003_600.0
    assert alert["state"] == "failing" and alert["fallback"] == "Local model"

    now[0] += 60
    sa.record_ok("ai:azure")  # works again: still listed (a night-time burst is there in the morning)
    [alert] = sa.active()
    assert alert["state"] == "recovered" and alert["recovered_at"] == 1_003_660.0 and alert["count"] == 2
    sa.record_ok("ai:azure")  # nothing changes on further successes
    assert sa.active()[0]["recovered_at"] == 1_003_660.0

    assert sa.acknowledge("ai:azure") == 1
    assert sa.active() == []
    sa.record_ok("ai:azure")
    assert sa.active() == []


def test_a_failure_after_the_acknowledgement_opens_a_new_episode(monkeypatch):
    now = [2_000_000.0]
    monkeypatch.setattr(sa.time, "time", lambda: now[0])
    for _ in range(3):
        sa.record_failure("comicvine", "ComicVine", sa.CONNECT, "Cannot connect")
    assert sa.acknowledge() == 1
    now[0] += 10
    sa.record_failure("comicvine", "ComicVine", sa.SERVER, "HTTP 503")
    [alert] = sa.active()
    assert alert["count"] == 1 and alert["first_at"] == now[0] and alert["kinds"] == {"server": 1}


def test_an_old_recovered_episode_is_not_shown_and_a_new_failure_starts_again(monkeypatch):
    now = [3_000_000.0]
    monkeypatch.setattr(sa.time, "time", lambda: now[0])
    sa.record_failure("whisper", "Whisper", sa.CONNECT, "Whisper is not reachable: ConnectError")
    sa.record_ok("whisper")
    now[0] += sa.WINDOW + 1
    assert sa.active() == []
    sa.record_failure("whisper", "Whisper", sa.CONNECT, "Whisper is not reachable: ConnectError")
    assert sa.active()[0]["count"] == 1


def test_a_failing_episode_stays_listed_after_a_day_until_recovered_or_acknowledged(monkeypatch):
    """0.90: WINDOW (24 h) equals the ISBN sources' longest pause: a still-failing service vanished after a
    day without a single success. It stays listed now, marked ``stale`` ("no call since") once quiet for an hour."""
    now = [3_500_000.0]
    monkeypatch.setattr(sa.time, "time", lambda: now[0])
    for _ in range(3):
        sa.record_failure("isbn:google", "Google Books", sa.RATE_LIMIT, "HTTP 429")
    assert sa.active()[0]["stale"] is False
    now[0] += sa.WINDOW + 3600
    [alert] = sa.active(banner=True)
    assert alert["state"] == "failing" and alert["stale"] is True and alert["count"] == 3
    sa.record_failure("isbn:google", "Google Books", sa.RATE_LIMIT, "HTTP 429")  # still the same episode
    assert sa.active()[0]["count"] == 4 and sa.active()[0]["stale"] is False
    sa.flush()
    now[0] += sa.KEEP + 1
    sa._dirty = True
    sa.flush()  # saving drops old entries, but not a failing one
    assert "isbn:google" in sa._state
    assert sa.acknowledge() == 1 and sa.active() == []


def test_one_blip_stays_off_the_banner_three_in_a_row_or_ten_minutes_put_it_there(monkeypatch):
    """0.90: one passing error showed the banner on every admin page until "Got it"."""
    now = [3_700_000.0]
    monkeypatch.setattr(sa.time, "time", lambda: now[0])
    sa.record_failure("ai:azure", "Azure", sa.TLS, "SSL EOF")
    sa.record_ok("ai:azure")
    sa.record_failure("ai:azure", "Azure", sa.TLS, "SSL EOF")
    sa.record_failure("ai:azure", "Azure", sa.TLS, "SSL EOF")
    assert sa.active(banner=True) == []  # two in a row, a success between: Diagnostics only
    [row] = sa.active()
    assert row["banner"] is False and row["state"] == "failing"
    assert sa.acknowledge() == 0  # "Got it, all" takes what the banner showed
    sa.record_failure("ai:azure", "Azure", sa.TLS, "SSL EOF")  # the third in a row
    [alert] = sa.active(banner=True)
    assert alert["banner"] is True and alert["count"] == 4
    sa.record_ok("ai:azure")
    assert sa.active(banner=True)[0]["state"] == "recovered"  # stays on the banner until acknowledged
    assert sa.acknowledge() == 1

    sa.record_failure("comicvine", "ComicVine", sa.SERVER, "HTTP 503")
    now[0] += sa.BANNER_AFTER - 1
    assert sa.active(banner=True) == []  # one failure and no call since: no evidence of a lasting fault
    sa.record_failure("comicvine", "ComicVine", sa.SERVER, "HTTP 503")
    assert sa.active(banner=True) == []
    now[0] += 1
    sa.record_failure("comicvine", "ComicVine", sa.SERVER, "HTTP 503")  # failing for ten minutes
    assert [a["id"] for a in sa.active(banner=True)] == ["comicvine"]


def test_a_stored_episode_of_0_89_keeps_its_banner_by_its_count():
    sa._state["ai:old"] = {"first_at": time.time() - 60, "last_at": time.time() - 30, "count": 4, "kinds": {"tls": 4},
                           "acked_at": None, "recovered_at": None, "label": "Old", "kind": "tls", "message": ""}
    sa._state["ai:blip"] = {"first_at": time.time() - 60, "last_at": time.time() - 60, "count": 1,
                            "kinds": {"tls": 1}, "acked_at": None, "recovered_at": None, "label": "Blip",
                            "kind": "tls", "message": ""}
    assert [a["id"] for a in sa.active(banner=True)] == ["ai:old"]


def test_an_acknowledgement_is_never_overwritten_by_an_older_snapshot(monkeypatch):
    """0.90: the timer's flush took its snapshot under the lock and wrote it outside: an acknowledgement's
    flush in between could be overwritten by the older state, and the alert came back after a restart."""
    import threading

    from app import settings_store as store

    for _ in range(3):
        sa.record_failure("ai:azure", "Azure", sa.TLS, "SSL")
    written = []
    first_write = threading.Event()
    release = threading.Event()
    real_set = store.set_setting

    def slow_set(db, key, value):
        if key == sa.SETTING and not first_write.is_set():
            first_write.set()
            release.wait(5)  # the timer's write is slow; the acknowledgement comes meanwhile
        written.append({k: v.get("acked_at") for k, v in value.items()})
        return real_set(db, key, value)

    monkeypatch.setattr(store, "set_setting", slow_set)
    timer = threading.Thread(target=sa.flush)
    timer.start()
    assert first_write.wait(5)
    acker = threading.Thread(target=sa.acknowledge, args=("ai:azure",))
    acker.start()
    time.sleep(0.2)
    release.set()
    timer.join(5)
    acker.join(5)
    assert written[-1]["ai:azure"] is not None  # the last write holds the acknowledgement
    sa.reset(loaded=False)
    assert sa.active() == []
    with session_scope() as db:
        real_set(db, sa.SETTING, {})


def test_acknowledge_all_and_newest_first(monkeypatch):
    now = [4_000_000.0]
    monkeypatch.setattr(sa.time, "time", lambda: now[0])
    for _ in range(3):
        sa.record_failure("isbn:google", "Google Books", sa.RATE_LIMIT, "HTTP 429")
    now[0] += 5
    for _ in range(3):
        sa.record_failure("ai:studio", "LM Studio", sa.CONNECT, "refused")
    assert [a["id"] for a in sa.active()] == ["ai:studio", "isbn:google"]
    assert sa.acknowledge() == 2 and sa.active() == []
    assert sa.acknowledge() == 0


@pytest.mark.parametrize("raw,leak", [
    ("Cannot reach https://comicvine.gamespot.com/api/search/?api_key=abcd1234secret&format=json: boom",
     "abcd1234secret"),
    ("https://www.googleapis.com/books/v1/volumes?q=isbn:978&key=AIzaSyA-very-secret", "AIzaSyA-very-secret"),
    ("Authorization: Bearer sk-proj-1234567890abcdef rejected", "sk-proj-1234567890abcdef"),
    ("bad key sk-ant-api03-zzzzzzzzzzzz given", "sk-ant-api03-zzzzzzzzzzzz"),
    ("api-key: 0123456789abcdef0123456789abcdef was refused", "0123456789abcdef0123456789abcdef"),
    ("token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl expired", "eyJhbGciOiJIUzI1NiJ9"),
])
def test_messages_never_keep_a_secret(raw, leak):
    sa.record_failure("x", "X", sa.AUTH, raw)
    message = sa.active()[0]["message"]
    assert leak not in message and "secret" not in message.lower()


def test_sanitize_keeps_the_address_and_is_short():
    text = sa.sanitize("Cannot reach https://my-resource.openai.azure.com/openai/v1: [SSL: UNEXPECTED_EOF_WHILE_READING]\n"
                       + "x" * 1000)
    assert text.startswith("Cannot reach https://my-resource.openai.azure.com/openai/v1: [SSL:")
    assert "\n" not in text and len(text) <= sa.MAX_MESSAGE


@pytest.mark.parametrize("error,kind", [
    (httpx.ConnectError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol"), "tls"),
    (httpx.ConnectError("All connection attempts failed"), "connect"),
    (httpx.ReadTimeout("The read operation timed out"), "timeout"),
    (ssl.SSLError("bad record"), "tls"),
    ("The API key was rejected", "auth"),
    ("Whisper refused the API key (HTTP 401)", "auth"),
    ("Rate limit or quota reached — try again later", "rate_limit"),
    ("HTTP 429", "rate_limit"),
    ("HTTP 403", "auth"),
    ("AI server error 503: overloaded", "server"),
    ("no answer: ConnectTimeout", "timeout"),
    ("no answer: ConnectError", "connect"),
    ("Something odd", "other"),
    # 0.90: the status first, then whole words
    ("classless routing failed", "other"),
    ("ComicVine answered HTTP 503 after an SSL renegotiation", "server"),
    ("HTTP 401: the certificate of the key was rejected", "auth"),
    ("keyboard layout invalid", "other"),
    ("httpx.ReadTimeout", "timeout"),
    ("ssl.SSLError: EOF", "tls"),
    ("[SSL: UNEXPECTED_EOF_WHILE_READING]", "tls"),
    ("TLSV1_ALERT_INTERNAL_ERROR", "tls"),
    ("the session expired", "auth"),
    ("Disconnected while reading", "connect"),
])
def test_classify(error, kind):
    assert sa.classify(error) == kind


def test_classify_reads_the_cause_of_a_wrapped_error():
    try:
        try:
            raise httpx.ConnectError("[SSL: UNEXPECTED_EOF_WHILE_READING]")
        except httpx.ConnectError as exc:
            raise ProviderUnavailable("Cannot reach https://x/v1") from exc
    except ProviderUnavailable as wrapped:
        assert sa.classify(wrapped) == "tls"


def test_the_state_survives_a_restart(monkeypatch):
    sa.record_failure("ai:azure", "Azure", sa.TLS, "Cannot reach https://x/v1: SSL")
    sa.flush()
    with session_scope() as db:
        stored = settings_store.get_setting(db, sa.SETTING)
    assert stored["ai:azure"]["count"] == 1
    sa.reset(loaded=False)  # a new process: memory empty, reads the setting
    [alert] = sa.active()
    assert alert["id"] == "ai:azure" and alert["count"] == 1
    sa.acknowledge("ai:azure")  # saved at once
    sa.reset(loaded=False)
    assert sa.active() == []
    with session_scope() as db:
        settings_store.set_setting(db, sa.SETTING, {})


def test_saving_happens_in_a_timer_thread_not_in_the_caller(monkeypatch):
    started = []

    class FakeTimer:
        def __init__(self, delay, fn):
            started.append((delay, fn))
            self.daemon = False

        def start(self): ...

        def cancel(self): ...

    monkeypatch.setattr(sa.threading, "Timer", FakeTimer)
    writes = []
    monkeypatch.setattr(settings_store, "set_setting", lambda db, k, v: writes.append(k))
    for _ in range(5):
        sa.record_failure("comicvine", "ComicVine", sa.CONNECT, "x")
    assert len(started) == 1 and writes == []  # one pending save for the whole burst, nothing written yet
    started[0][1]()
    assert writes == [sa.SETTING]


def test_never_raises_into_the_caller(monkeypatch):
    monkeypatch.setattr(sa, "_load", lambda: (_ for _ in ()).throw(RuntimeError("db gone")))
    sa.record_failure("x", "X", sa.CONNECT, "boom")
    sa.record_ok("x")
    sa.note_fallback("x", "Y")
    assert sa.active() == []


def test_record_ok_without_a_failure_writes_nothing(monkeypatch):
    calls = []
    monkeypatch.setattr(sa, "_save_later", lambda: calls.append(1))
    for _ in range(100):
        sa.record_ok("ai:studio")
    assert calls == []


# --- the AI hooks ----------------------------------------------------------------------------------------------------

AZURE = {"ai_provider": "openai", "ai_model": "m", "ai_base_url": "https://my-resource.openai.azure.com/openai/v1",
         "ai_api_key": "k-azure-secret-000001", "_provider_id": "azure", "_provider_label": "Azure"}
STUDIO = {"ai_provider": "local", "ai_model": "m", "ai_base_url": "http://127.0.0.1:9/v1",
          "_provider_id": "studio", "_provider_label": "LM Studio"}


def test_an_unreachable_ai_provider_is_recorded_and_its_next_answer_recovers_it(monkeypatch):
    def tls_eof(*_a, **_kw):
        raise httpx.ConnectError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol")

    monkeypatch.setattr(httpx, "post", tls_eof)
    with pytest.raises(ProviderUnavailable):
        ai._ask(AZURE, "p", None)
    [alert] = sa.active()
    assert alert["id"] == "ai:azure" and alert["label"] == "Azure" and alert["kind"] == "tls"
    assert alert["state"] == "failing" and "k-azure-secret" not in alert["message"]

    answer = {"choices": [{"message": {"content": '{"title": "x"}'}}]}
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json=answer,
                                                                       request=httpx.Request("POST", "http://x")))
    ai._ask(AZURE, "p", None)
    assert sa.active()[0]["state"] == "recovered"


@pytest.mark.parametrize("status,kind", [(401, "auth"), (403, "auth"), (429, "rate_limit"), (503, "server")])
def test_ai_status_errors_are_recorded_with_their_kind(monkeypatch, status, kind):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(status, json={"error": "nope"},
                                                                       request=httpx.Request("POST", "http://x")))
    with pytest.raises(ProviderUnavailable):
        ai._ask(AZURE, "p", None)
    assert sa.active()[0]["kind"] == kind


def test_a_bad_answer_or_no_ai_setup_is_no_service_problem(monkeypatch):
    body = {"choices": [{"message": {"content": "not json at all"}}]}
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json=body,
                                                                       request=httpx.Request("POST", "http://x")))
    with pytest.raises(ai.AIError):
        ai._ask(AZURE, "p", None)
    with pytest.raises(ProviderUnavailable):
        ai._ask({"ai_provider": "off"}, "p", None)
    assert sa.active() == []


def test_a_job_switching_provider_names_the_fallback(monkeypatch):
    def refused(*_a, **_kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "post", refused)
    chain = ProviderChain([AZURE, STUDIO])
    with pytest.raises(ProviderUnavailable) as exc:
        ai._ask(chain.settings, "p", None)
    assert chain.failed(exc.value) == "retry"
    [alert] = sa.active()
    assert alert["id"] == "ai:azure" and alert["fallback"] == "LM Studio"


def test_with_fallback_names_the_fallback(monkeypatch):
    def call(settings):
        if settings["_provider_id"] == "azure":
            raise ProviderUnavailable("Cannot reach https://x/v1: timed out")
        return {"ok": True}

    sa.record_failure("ai:azure", "Azure", sa.TIMEOUT, "timed out")  # what ai._ask records inside ``call``
    assert ai.with_fallback([AZURE, STUDIO], call)[0] == {"ok": True}
    assert sa.active()[0]["fallback"] == "LM Studio"


# --- the ISBN hook ---------------------------------------------------------------------------------------------------

def test_a_paused_isbn_source_is_recorded_and_its_next_answer_recovers_it(monkeypatch):
    isbn_lookup.reset_state()
    monkeypatch.setattr(isbn_lookup, "_google_key", lambda: "AIza-secret-key")  # with a key set
    answers = iter([httpx.Response(429), httpx.Response(200, json={"ok": 1})])
    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(lambda request: next(answers)))
    with pytest.raises(isbn_lookup.Unavailable):
        isbn_lookup._request("google", "https://www.googleapis.com/books/v1/volumes?q=isbn:1&key=AIza-secret-key")
    [alert] = sa.active()
    assert alert["id"] == "isbn:google" and alert["label"] == "Google Books" and alert["kind"] == "rate_limit"
    assert "paused for 1440 min" in alert["message"] and "AIza" not in alert["message"]

    isbn_lookup.reset_state()  # the pause is over
    assert isbn_lookup._request("google", "https://www.googleapis.com/books/v1/volumes?q=isbn:1") == {"ok": 1}
    assert sa.active()[0]["state"] == "recovered"
    isbn_lookup.reset_state()


def test_keyless_google_refusing_is_no_alert(monkeypatch):
    """Keyless Google answers 429 to everyone (shared quota 0): expected, the banner must not nag until a key is set."""
    isbn_lookup.reset_state()
    monkeypatch.setattr(isbn_lookup, "_google_key", lambda: "")
    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(lambda request: httpx.Response(429)))
    with pytest.raises(isbn_lookup.Unavailable):
        isbn_lookup._request("google", "https://www.googleapis.com/books/v1/volumes?q=isbn:1")
    assert sa.active() == []
    isbn_lookup.reset_state()


def test_an_isbn_source_without_an_answer_is_a_connection_problem(monkeypatch):
    isbn_lookup.reset_state()

    def down(request):
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(down))
    with pytest.raises(isbn_lookup.Unavailable):
        isbn_lookup._request("openlibrary", "https://openlibrary.org/isbn/1.json")
    assert sa.active()[0]["kind"] == "connect"
    isbn_lookup.reset_state()


@pytest.mark.parametrize("blip", ["connect", 503])
def test_open_library_is_asked_once_more_before_the_pause(monkeypatch, blip):
    """0.90: one blip of Open Library paused it for an hour (and showed the banner)."""
    isbn_lookup.reset_state()
    calls = []

    def flaky(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            if blip == "connect":
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": 1})

    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(flaky))
    assert isbn_lookup._request("openlibrary", "https://openlibrary.org/isbn/1.json") == {"ok": 1}
    assert len(calls) == 2 and not isbn_lookup.paused_until("openlibrary") and sa.active() == []

    calls.clear()  # twice in a row: this question failed; a second one failing too is the source: paused
    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(lambda r: calls.append(1) or httpx.Response(502)))
    for n, paused in ((2, False), (3, True)):
        with pytest.raises(isbn_lookup.Unavailable):
            isbn_lookup._request("openlibrary", f"https://openlibrary.org/isbn/{n}.json")
        assert len(calls) == 2 and bool(isbn_lookup.paused_until("openlibrary")) is paused
        calls.clear()
    with pytest.raises(isbn_lookup.Unavailable):  # BN: no retry
        isbn_lookup._request("bn", "https://data.bn.org.pl/api/x.json")
    assert len(calls) == 1
    isbn_lookup.reset_state()


# --- ComicVine, ChatGPT, Whisper -------------------------------------------------------------------------------------

def test_comicvine_unreachable_rejected_and_recovered(monkeypatch):
    from app.services import comicvine

    monkeypatch.setattr(comicvine, "MIN_INTERVAL", 0)

    def down(*_a, **_kw):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", down)
    cv = comicvine.ComicVine("cv-key-123456", manual=True)
    with pytest.raises(comicvine.ComicVineUnavailable):
        cv._get("search", {"query": "alerts-down"}, ttl=comicvine.timedelta(0))
    [alert] = sa.active()
    assert alert["id"] == "comicvine" and alert["kind"] == "connect" and "cv-key-123456" not in alert["message"]

    ok = {"status_code": 1, "results": []}
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(200, json=ok,
                                                                      request=httpx.Request("GET", "http://x")))
    cv._get("search", {"query": "alerts-up"}, ttl=comicvine.timedelta(0))
    assert sa.active()[0]["state"] == "recovered"

    sa.acknowledge()
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(401, json={"status_code": 100},
                                                                      request=httpx.Request("GET", "http://x")))
    with pytest.raises(comicvine.ComicVineKeyRejected):
        cv._get("search", {"query": "alerts-key"}, ttl=comicvine.timedelta(0))
    assert sa.active()[0]["kind"] == "auth"


def test_chatgpt_session_error_and_recovery(monkeypatch):
    from app.services import chatgpt

    with session_scope() as db:
        chatgpt._record_error(db, "ChatGPT rejected the session — sign in again", "invalid_grant")
    [alert] = sa.active()
    assert alert["id"] == "chatgpt" and alert["kind"] == "auth"
    chatgpt._session_ok()
    assert sa.active()[0]["state"] == "recovered"
    with session_scope() as db:
        settings_store.set_setting(db, "_chatgpt_error", None)


def test_whisper_failure_and_recovery(monkeypatch, tmp_path):
    from app.services import video_subtitles as vs

    audio = tmp_path / "a.ogg"
    audio.write_bytes(b"x")

    def fail(*_a, **_kw):
        raise vs.Unreachable("Whisper is not reachable: ConnectError")

    monkeypatch.setattr(vs, "_transcribe", fail)
    with pytest.raises(vs.WhisperError):
        vs.transcribe({"url": "http://192.168.1.2:8000"}, audio, None, 60)
    assert sa.active()[0]["id"] == "whisper" and sa.active()[0]["kind"] == "connect"
    monkeypatch.setattr(vs, "_transcribe", lambda *a, **kw: ("1\n", "en"))
    assert vs.transcribe({"url": "http://192.168.1.2:8000"}, audio, None, 60) == ("1\n", "en")
    assert sa.active()[0]["state"] == "recovered"


# --- the API and Diagnostics -----------------------------------------------------------------------------------------

def test_the_api_is_for_admins_only_and_acknowledges():
    from app.main import app
    from tests.test_delete_tag import _client

    for _ in range(3):
        sa.record_failure("ai:azure", "Azure", sa.TLS, "Cannot reach https://x/v1: SSL")
        sa.record_failure("isbn:bn", "Biblioteka Narodowa", sa.SERVER, "HTTP 502")
    sa.record_failure("whisper", "Whisper", sa.CONNECT, "refused")  # one blip: Diagnostics only (0.90)
    reader = _client(app, "alerts-reader", admin=False)
    assert reader.get("/api/admin/service-alerts").status_code == 403
    assert reader.post("/api/admin/service-alerts/ack", json={}, headers=H).status_code == 403
    admin = _client(app, "alerts-admin", admin=True)
    body = admin.get("/api/admin/service-alerts").json()
    assert [a["id"] for a in body["alerts"]] == ["isbn:bn", "ai:azure"] and body["window_s"] == sa.WINDOW
    assert admin.post("/api/admin/service-alerts/ack", json={"id": "ai:azure"}, headers=H).json() == {"acked": 1}
    assert [a["id"] for a in admin.get("/api/admin/service-alerts").json()["alerts"]] == ["isbn:bn"]
    assert admin.post("/api/admin/service-alerts/ack", json={}, headers=H).json() == {"acked": 1}
    assert admin.get("/api/admin/service-alerts").json()["alerts"] == []
    assert [a["id"] for a in sa.active()] == ["whisper"]  # "Got it, all" took what the banner showed
    with session_scope() as db:
        settings_store.set_setting(db, sa.SETTING, {})


def test_diagnostics_has_a_row_per_alerting_service():
    from app.services.health import run_checks

    sa.record_failure("ai:azure", "Azure", sa.TLS, "Cannot reach https://x/v1: SSL")
    sa.record_failure("whisper", "Whisper", sa.CONNECT, "Whisper is not reachable")
    sa.record_ok("whisper")
    with session_scope() as db:
        rows = {c["key"]: c for c in run_checks(db) if c["key"].startswith("service_alert:")}
    assert rows["service_alert:ai:azure"]["status"] == "info"  # 0.90: one blip, not on the banner: a note
    assert rows["service_alert:whisper"]["status"] == "info"  # works again, listed until acknowledged
    assert rows["service_alert:ai:azure"]["alert"]["count"] == 1
    for _ in range(2):
        sa.record_failure("ai:azure", "Azure", sa.TLS, "Cannot reach https://x/v1: SSL")
    with session_scope() as db:
        rows = {c["key"]: c for c in run_checks(db) if c["key"].startswith("service_alert:")}
    assert rows["service_alert:ai:azure"]["status"] == "warning"
    assert time.time() - rows["service_alert:ai:azure"]["at"] < 60
