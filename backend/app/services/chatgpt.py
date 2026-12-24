"""EXPERIMENTAL — TO VERIFY with a real ChatGPT Plus/Pro account.

"Sign in with ChatGPT" plan usage for open-source / self-hosted apps, following
https://developers.openai.com/siwc/token-sharing-open-source (sign-in, token
reference, models and inference pages, Oct 2026):

* OAuth 2 + PKCE at auth.openai.com; the first sign-in registers the app
  (client_id=dynamic_agent_client) and the callback returns the issued client_id.
* The redirect must be http://127.0.0.1:<port>/callback. RealLibrary usually runs on a
  server (e.g. a NAS), so the browser cannot reach it there: the user copies the address the
  browser was sent to and pastes it into the admin panel, or runs the optional
  one-line helper from the admin panel on 127.0.0.1:1455, which sends the browser
  back to /admin?chatgpt_callback=<address>; either way the server exchanges the code.
* Inference: POST https://api.openai.com/v1/responses with store=false, stream=true.
* Session lifetime (token reference, errors and recovery pages): access tokens live
  1 hour, refresh tokens 30 days and every refresh returns a fresh 30-day one.
  The token-endpoint errors in SIGN_IN_AGAIN mean "clear the tokens and sign in
  again, keep the issued client_id"; an API 401 means "sign in again". The last
  failure is kept in "_chatgpt_error" (admins see a notice bar and a Diagnostics
  warning) and keep_alive() refreshes every few hours from the scheduler, so the
  30-day window stays open and a revoked session is noticed within hours.
  A refresh token works once: one refresh at a time (``_tokens``), and whoever waited for it takes its token.

Tokens are stored in the settings table (keys starting with "_", never returned
by the settings API) and are part of database backups.
"""

import base64
import hashlib
import json
import secrets
import threading
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import Setting

AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
API_BASE = "https://api.openai.com/v1"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
REDIRECT_URI = "http://127.0.0.1:1455/callback"
APP_NAME_HINT = "RealLibrary"


# token-endpoint errors after which the stored tokens are useless (the docs: sign in again, keep client_id)
SIGN_IN_AGAIN = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                 "refresh_token_invalidated", "refresh_token_reused"}
# keep_alive refreshes when the access token has less than this left (the scheduler calls it every 6 hours)
KEEP_ALIVE_MARGIN = 10 * 60
# held while the stored tokens are refreshed or replaced
_tokens = threading.Lock()


class ChatGPTError(Exception):
    pass


def _get(db: Session, key: str):
    return settings_store.get_setting(db, key)


def _get_now(db: Session, key: str):
    """As stored at this moment: another session may have written it since ``db`` read it."""
    value = db.scalar(select(Setting.value).where(Setting.key == key))
    return json.loads(value) if value is not None else None


def _set(db: Session, key: str, value) -> None:
    settings_store.set_setting(db, key, value)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwt_claims(token: str | None) -> dict:
    """Display-only decoding of the ID token (signature is not checked here)."""
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception:  # noqa: BLE001
        return {}


def _record_error(db: Session, message: str, code: str | None = None, *, clear_tokens: bool = False) -> None:
    """Remember why the session stopped working (shown to admins until a refresh or sign-in succeeds)."""
    now = time.time()
    # "since": when this problem began. Failed calls repeat the error with a new "at"; a notice an admin hid stays
    # hidden until the session worked in between (the error is cleared) or the problem is a different one
    since = (_get(db, "_chatgpt_error") or {}).get("since") or now
    _set(db, "_chatgpt_error", {"message": message, "code": code, "at": now, "since": since})
    from . import service_alerts  # the admins' banner

    service_alerts.record_failure("chatgpt", "ChatGPT", service_alerts.classify(message), message)
    if clear_tokens:  # unusable: drop them, keep the issued client_id, host id and e-mail for the next sign-in
        for key in ("_chatgpt_access_token", "_chatgpt_refresh_token", "_chatgpt_expires_at"):
            _set(db, key, None)
    db.commit()


def _error_code(resp: httpx.Response) -> str | None:
    try:
        data = resp.json()
    except ValueError:
        return None
    code = data.get("error") if isinstance(data, dict) else None
    if isinstance(code, dict):  # API errors: {"error": {"code": ..., "message": ...}}
        code = code.get("code") or code.get("type")
    return code if isinstance(code, str) else None


def status(db: Session) -> dict:
    expires = _get(db, "_chatgpt_expires_at") or 0
    error = _get(db, "_chatgpt_error")
    return {
        "connected": bool(_get(db, "_chatgpt_refresh_token")),
        "email": _get(db, "_chatgpt_email"),
        "client_id": _get(db, "_chatgpt_client_id"),
        "access_valid_until": expires or None,
        "expires_at": expires or None,
        "pending": bool(_get(db, "_chatgpt_pending")),
        "error": {"message": error.get("message"), "at": error.get("at")} if error else None,
    }


def start_login(db: Session) -> dict:
    host_id = _get(db, "_chatgpt_host_id")
    if not host_id:
        host_id = f"urn:uuid:{uuid.uuid4()}"  # one stable id per installation
        _set(db, "_chatgpt_host_id", host_id)
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(64)
    client_id = _get(db, "_chatgpt_client_id") or "dynamic_agent_client"
    params = {
        "client_id": client_id,
        "ext_agent_host_id": host_id,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "resource": RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
    }
    if client_id == "dynamic_agent_client":
        params["agent_name_hint"] = APP_NAME_HINT
    _set(db, "_chatgpt_pending", {"state": state, "nonce": nonce, "verifier": verifier, "client_id": client_id,
                                  "created": time.time()})
    db.commit()
    return {"authorize_url": f"{AUTHORIZE_URL}?{urlencode(params)}", "redirect_uri": REDIRECT_URI}


def _store_tokens(db: Session, data: dict) -> None:
    if not data.get("access_token"):
        raise ChatGPTError("The token response has no access token")
    _set(db, "_chatgpt_access_token", data["access_token"])
    if data.get("refresh_token"):
        _set(db, "_chatgpt_refresh_token", data["refresh_token"])
    if data.get("id_token"):
        _set(db, "_chatgpt_email", _jwt_claims(data["id_token"]).get("email"))
    _set(db, "_chatgpt_expires_at", int(time.time()) + int(data.get("expires_in") or 3600))


def finish_login(db: Session, callback_url: str) -> dict:
    pending = _get(db, "_chatgpt_pending")
    if not pending:
        raise ChatGPTError("Start the sign-in first")
    if time.time() - pending.get("created", 0) > 15 * 60:
        raise ChatGPTError("The sign-in attempt expired — start again")
    query = parse_qs(urlparse(callback_url.strip()).query)
    first = lambda k: (query.get(k) or [None])[0]  # noqa: E731
    if first("error"):
        raise ChatGPTError(f"Sign-in was not completed: {first('error')}")
    if first("state") != pending["state"]:
        raise ChatGPTError("The pasted address does not belong to this sign-in attempt")
    code = first("code")
    if not code:
        raise ChatGPTError("The pasted address has no authorization code")
    client_id = first("client_id") or pending["client_id"]
    if client_id == "dynamic_agent_client":
        raise ChatGPTError("The callback did not include the issued client_id")
    try:
        resp = httpx.post(TOKEN_URL, data={
            "grant_type": "authorization_code", "client_id": client_id, "code": code,
            "code_verifier": pending["verifier"], "redirect_uri": REDIRECT_URI, "resource": RESOURCE,
        }, timeout=30)
    except httpx.HTTPError as exc:
        raise ChatGPTError(f"Cannot reach auth.openai.com: {exc}") from exc
    if resp.status_code != 200:
        raise ChatGPTError(f"Token exchange failed ({resp.status_code}): {resp.text[:200]}")
    with _tokens:
        _set(db, "_chatgpt_client_id", client_id)
        _store_tokens(db, resp.json())
        _set(db, "_chatgpt_pending", None)
        _set(db, "_chatgpt_error", None)
        db.commit()
    _session_ok()
    return status(db)


def disconnect(db: Session) -> None:
    with _tokens:
        for key in ("_chatgpt_access_token", "_chatgpt_refresh_token", "_chatgpt_expires_at", "_chatgpt_email",
                    "_chatgpt_pending", "_chatgpt_error"):
            _set(db, key, None)
        db.commit()  # the issued client_id and host id stay, as the docs ask for re-authorization


def access_token(db: Session, min_valid: int = 60) -> str:
    """The access token, refreshed first when it has less than `min_valid` seconds left."""
    if token := _valid_token(db, min_valid):
        return token
    with _tokens:  # another question may have refreshed it meanwhile
        return _valid_token(db, min_valid) or _refresh(db)


def _valid_token(db: Session, min_valid: int) -> str | None:
    token, expires = _get_now(db, "_chatgpt_access_token"), _get_now(db, "_chatgpt_expires_at") or 0
    return token if token and expires - min_valid > time.time() else None


def _refresh(db: Session) -> str:
    """Gets a new access token with the stored refresh token (``_tokens`` is held)."""
    from ..jobs import write_retrying

    refresh, client_id = _get_now(db, "_chatgpt_refresh_token"), _get_now(db, "_chatgpt_client_id")
    if not refresh or not client_id:
        raise ChatGPTError("Not connected to ChatGPT (Admin → Metadata and AI)")
    body = {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh, "resource": RESOURCE}
    try:
        resp = httpx.post(TOKEN_URL, data=body, timeout=30)
        if resp.status_code == 400:  # the docs do not state whether "resource" belongs here
            body.pop("resource")
            resp = httpx.post(TOKEN_URL, data=body, timeout=30)
    except httpx.HTTPError as exc:  # the network, not the session: nothing recorded, tokens kept
        raise ChatGPTError(f"Cannot reach auth.openai.com: {exc}") from exc
    if resp.status_code != 200:
        code = _error_code(resp)
        # only a revoked/expired grant (or a 401) ends the session; another 400 (invalid_request,
        # unsupported_grant_type, ...) is a request-shape problem: recorded, the tokens are kept
        sign_in_again = code in SIGN_IN_AGAIN or resp.status_code == 401
        if sign_in_again:
            message = "The ChatGPT session has expired or was revoked — sign in again"
        else:
            message = f"Refreshing the ChatGPT session failed ({resp.status_code}" + (f": {code})" if code else ")")
        _record_error(db, message, code, clear_tokens=sign_in_again)
        raise ChatGPTError(message)
    data = resp.json()

    def write() -> None:
        _store_tokens(db, data)
        _set(db, "_chatgpt_error", None)

    write_retrying(db, write)  # the old refresh token is used up: the new one must not get lost
    _session_ok()
    return _get(db, "_chatgpt_access_token")


def _session_ok() -> None:
    """The sign-in works (again): a ChatGPT alert of the admins' banner shows as recovered."""
    from . import service_alerts

    service_alerts.record_ok("chatgpt")


def keep_alive(db: Session) -> None:
    """Scheduler hook: refresh when the access token is expired or about to be. Each refresh extends the 30-day
    refresh token, and a revoked session is noticed (and recorded) within hours instead of at the next AI use.
    Does nothing while the access token is still valid, so it costs at most one token call per run."""
    if not _get(db, "_chatgpt_refresh_token"):
        return
    if (_get(db, "_chatgpt_expires_at") or 0) - KEEP_ALIVE_MARGIN > time.time():
        return
    try:
        access_token(db, KEEP_ALIVE_MARGIN)
    except ChatGPTError:
        pass  # recorded in _chatgpt_error by access_token()


def list_models(db: Session) -> list[str]:
    token = access_token(db)
    try:
        resp = httpx.get(f"{API_BASE}/models", headers={"Authorization": f"Bearer {token}"}, timeout=30)
    except httpx.HTTPError as exc:
        raise ChatGPTError(f"Cannot reach the OpenAI API: {exc}") from exc
    if resp.status_code in (401, 403):
        _record_error(db, "ChatGPT rejected the session — sign in again", _error_code(resp))
        raise ChatGPTError("ChatGPT rejected the session — sign in again")
    if resp.status_code >= 400:
        raise ChatGPTError(f"Listing models failed ({resp.status_code})")
    data = resp.json()
    if isinstance(data.get("models"), list):  # plan-usage catalogue
        return [m["slug"] for m in data["models"] if m.get("slug") and m.get("visibility", "list") == "list"]
    return sorted(m.get("id") for m in data.get("data", []) if m.get("id"))


def respond(db: Session, model: str, instructions: str, text: str, image_jpeg: bytes | None,
            usage_out: dict | None = None, tools: list[dict] | None = None,
            response_out: dict | None = None) -> str:
    """One streamed Responses API call; returns the final text. ``usage_out`` receives the response's ``usage``
    (input/output tokens) from the completed event, when it has one. 0.43: ``tools`` (the web search) go with
    the request; ``response_out`` receives the completed response (its output items: searches, citations)."""
    token = access_token(db)
    content: list[dict] = [{"type": "input_text", "text": text}]
    if image_jpeg:
        content.append({"type": "input_image",
                        "image_url": "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode()})
    body = {"model": model, "instructions": instructions, "store": False, "stream": True,
            "input": [{"role": "user", "content": content}]}
    if tools:
        body["tools"] = tools
        body["include"] = ["web_search_call.action.sources"]
    for attempt in range(2):
        chunks: list[str] = []
        try:
            with httpx.stream("POST", f"{API_BASE}/responses", json=body, timeout=300,
                              headers={"Authorization": f"Bearer {token}"}) as resp:
                if resp.status_code == 400 and image_jpeg and attempt == 0:
                    # image input is not documented for plan usage — retry text-only
                    body["input"][0]["content"] = content[:1]
                    continue
                if resp.status_code in (401, 403):
                    resp.read()
                    _record_error(db, "ChatGPT rejected the session — sign in again", _error_code(resp))
                    raise ChatGPTError("ChatGPT rejected the session — sign in again")
                if resp.status_code == 429:
                    raise ChatGPTError("ChatGPT plan limit reached — try again later")
                if resp.status_code >= 400:
                    raise ChatGPTError(f"ChatGPT error {resp.status_code}: {resp.read()[:200]!r}")
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    event = json.loads(payload)
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        chunks.append(event.get("delta", ""))
                    elif kind in ("response.failed", "response.incomplete", "error"):
                        raise ChatGPTError(f"ChatGPT did not finish the answer ({kind})")
                    elif kind == "response.completed":
                        usage = (event.get("response") or {}).get("usage")
                        if usage_out is not None and isinstance(usage, dict):
                            usage_out.update(usage)
                        if response_out is not None and isinstance(event.get("response"), dict):
                            response_out.update(event["response"])
                        return "".join(chunks)
        except httpx.HTTPError as exc:
            raise ChatGPTError(f"Cannot reach the OpenAI API: {exc}") from exc
        raise ChatGPTError("The answer stream ended before completion")
    raise ChatGPTError("ChatGPT rejected the request")
