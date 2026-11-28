"""EXPERIMENTAL feature — these tests cover our side of the flow with a mocked OpenAI."""
import base64
import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.db import create_schema, init_engine, session_scope
from app.services import chatgpt


@pytest.fixture(autouse=True)
def _signed_out():
    """Every test starts without a ChatGPT session: one shared database, tests must not depend on their order."""
    from sqlalchemy import delete

    from app.models import Setting

    init_engine()
    create_schema()
    with session_scope() as db:
        db.execute(delete(Setting).where(Setting.key.like("\\_chatgpt\\_%", escape="\\")))


def _id_token(email):
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).rstrip(b"=").decode()
    return f"x.{payload}.y"


def test_sign_in_flow_and_streamed_answer(monkeypatch):
    init_engine()
    create_schema()
    with session_scope() as db:
        start = chatgpt.start_login(db)
    q = parse_qs(urlparse(start["authorize_url"]).query)
    assert q["client_id"] == ["dynamic_agent_client"] and q["redirect_uri"] == ["http://127.0.0.1:1455/callback"]
    assert "chatgpt.tokens.use.direct" in q["scope"][0] and q["code_challenge_method"] == ["S256"]
    assert q["ext_agent_host_id"][0].startswith("urn:uuid:") and q["agent_name_hint"] == ["RealLibrary"]

    posted = {}

    def fake_post(url, data=None, timeout=None, **kw):
        posted.update(data)
        return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": 3600,
                                         "id_token": _id_token("me@example.com")})

    monkeypatch.setattr(chatgpt.httpx, "post", fake_post)
    callback = f"http://127.0.0.1:1455/callback?code=abc&state={q['state'][0]}&client_id=oaiapp_123"
    with session_scope() as db:
        st = chatgpt.finish_login(db, callback)
    assert st["connected"] and st["email"] == "me@example.com" and st["client_id"] == "oaiapp_123"
    assert posted["grant_type"] == "authorization_code" and posted["client_id"] == "oaiapp_123"

    events = [
        {"type": "response.output_text.delta", "delta": '{"series": '},
        {"type": "response.output_text.delta", "delta": '"Saga"}'},
        {"type": "response.completed"},
    ]
    sse = "".join(f"data: {json.dumps(e)}\n\n" for e in events)

    class FakeStream:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_lines(self):
            return iter(sse.splitlines())

    monkeypatch.setattr(chatgpt.httpx, "stream", lambda *a, **kw: FakeStream())
    with session_scope() as db:
        assert chatgpt.respond(db, "gpt-x", "instr", "hello", None) == '{"series": "Saga"}'
        chatgpt.disconnect(db)
        assert not chatgpt.status(db)["connected"]


def _connected(db, expired=False):
    chatgpt._set(db, "_chatgpt_host_id", "urn:uuid:test-host")  # start_login sets it in real use
    chatgpt._set(db, "_chatgpt_client_id", "oaiapp_123")
    chatgpt._set(db, "_chatgpt_email", "me@example.com")
    chatgpt._store_tokens(db, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600})
    if expired:
        chatgpt._set(db, "_chatgpt_expires_at", 1)
    chatgpt._set(db, "_chatgpt_error", None)
    db.commit()


@pytest.mark.parametrize("status_code,code", [(400, "refresh_token_expired"), (401, None)])
def test_revoked_refresh_token_is_recorded_and_cleared(monkeypatch, status_code, code):
    """refresh_token_expired (and the other "sign in again" codes) or a 401: tokens dropped, client_id kept,
    error shown."""
    calls = []

    def fake_post(url, data=None, timeout=None, **kw):
        calls.append(data)
        return httpx.Response(status_code, json={"error": code} if code else {})

    monkeypatch.setattr(chatgpt.httpx, "post", fake_post)
    with session_scope() as db:
        _connected(db, expired=True)
        with pytest.raises(chatgpt.ChatGPTError):
            chatgpt.access_token(db)
    with session_scope() as db:
        assert calls and calls[0]["grant_type"] == "refresh_token"
        for key in ("_chatgpt_access_token", "_chatgpt_refresh_token", "_chatgpt_expires_at"):
            assert chatgpt._get(db, key) is None
        assert chatgpt._get(db, "_chatgpt_client_id") == "oaiapp_123" and chatgpt._get(db, "_chatgpt_host_id")
        err = chatgpt._get(db, "_chatgpt_error")
        assert err["code"] == code and err["at"]
        st = chatgpt.status(db)
        assert not st["connected"] and "sign in again" in st["error"]["message"] and st["expires_at"] is None


def test_a_refresh_request_rejected_for_its_shape_keeps_the_tokens(monkeypatch):
    """A 400 that is not a revoked grant (invalid_request, unsupported_grant_type) is recorded, but the
    session is kept: a request-shape problem must not force a new sign-in."""
    calls = []

    def fake_post(url, data=None, timeout=None, **kw):
        calls.append(dict(data))
        return httpx.Response(400, json={"error": "invalid_request"})

    monkeypatch.setattr(chatgpt.httpx, "post", fake_post)
    with session_scope() as db:
        _connected(db, expired=True)
        refresh = chatgpt._get(db, "_chatgpt_refresh_token")
        with pytest.raises(chatgpt.ChatGPTError, match=r"failed \(400: invalid_request\)"):
            chatgpt.access_token(db)
    with session_scope() as db:
        assert len(calls) == 2 and "resource" in calls[0] and "resource" not in calls[1]
        assert chatgpt._get(db, "_chatgpt_refresh_token") == refresh and chatgpt._get(db, "_chatgpt_access_token")
        err = chatgpt._get(db, "_chatgpt_error")
        assert err["code"] == "invalid_request" and "sign in again" not in err["message"]


def test_successful_refresh_clears_the_error_and_keep_alive_waits(monkeypatch):
    calls = []

    def fake_post(url, data=None, timeout=None, **kw):
        calls.append(data)
        return httpx.Response(200, json={"access_token": "at2", "refresh_token": "rt2", "expires_in": 3600})

    monkeypatch.setattr(chatgpt.httpx, "post", fake_post)
    with session_scope() as db:
        _connected(db)
        chatgpt.keep_alive(db)  # the access token is still valid: no token call
        assert calls == []
        chatgpt._set(db, "_chatgpt_error", {"message": "old", "code": None, "at": 1})
        chatgpt._set(db, "_chatgpt_expires_at", 0)
        chatgpt.keep_alive(db)
        assert len(calls) == 1 and chatgpt._get(db, "_chatgpt_refresh_token") == "rt2"
        assert chatgpt.status(db)["error"] is None


def test_auth_status_tells_admins_about_the_chatgpt_session(monkeypatch):
    from app.api.auth import auth_status
    from app.models import User
    from app.settings_store import set_setting

    with session_scope() as db:
        admin, reader = User(username="cg-admin", password_hash="x", is_admin=True), User(username="cg-u", password_hash="x")
        db.add_all([admin, reader])
        _connected(db)
        set_setting(db, "ai_providers", [{"id": "cg", "kind": "chatgpt", "label": "ChatGPT", "api_key": "",
                                          "model": "gpt", "base_url": ""}])
        db.flush()
        assert auth_status(db, admin)["ai_problem"] is None
        chatgpt._record_error(db, "ChatGPT rejected the session — sign in again", "session_rejected")
        problem = auth_status(db, admin)["ai_problem"]
        assert problem["provider"] == "chatgpt" and "rejected" in problem["message"] and problem["at"]
        assert auth_status(db, reader)["ai_problem"] is None
        chatgpt.disconnect(db)  # clears the error; no tokens left -> "not connected"
        assert auth_status(db, admin)["ai_problem"]["message"] == "Not connected to ChatGPT"
        set_setting(db, "ai_providers", [])
        assert auth_status(db, admin)["ai_problem"] is None
