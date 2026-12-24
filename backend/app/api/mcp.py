"""1.7: the MCP endpoint for AI clients (Claude Code, Codex CLI, LM Studio ...): ``POST /mcp``, on the app's own port.

Off by default (setting ``mcp_enabled``): while it is off every method answers 404 and no key works. On: a key made
in Account -> AI clients (``ApiKey.scope`` "mcp") is sent as ``Authorization: Bearer <key>``; nothing else signs in
here (no ``?key=``, no cookie, no Basic). A reading-app key, a home-network password (``lan_only``) and a key limited
to some file types are refused, and an MCP key never opens the reading-app endpoints (``opds.reading_app_key``).

Transport: MCP Streamable HTTP, stateless, one JSON answer per POST (no SSE, no session, no GET stream: GET and DELETE
answer 405). Both eras of the protocol are served on the same endpoint:

* modern (``2026-07-28``): every request carries ``_meta`` with ``io.modelcontextprotocol/protocolVersion`` and
  ``clientCapabilities``, mirrored in the headers ``MCP-Protocol-Version``, ``Mcp-Method`` and ``Mcp-Name`` (checked
  against the body: 400 / -32020 on a mismatch); ``server/discover``; results carry ``resultType``; an unknown
  method answers 404 / -32601 and an unknown version 400 / -32022 with the supported ones;
* legacy (``2025-11-25``, ``2025-06-18``, ``2025-03-26``): the ``initialize`` handshake, ``notifications/initialized``,
  ``ping``; no session id is issued; a request without ``MCP-Protocol-Version`` is taken as ``2025-03-26``.

A browser's ``Origin`` must be this app's own (403 otherwise, against DNS rebinding); a client without one is fine.
Not under ``/api/``, so the X-Requested-With guard of the app's own pages does not apply (a Bearer key is no cookie a
foreign page could ride on). Refused calls are logged at WARNING, each write at INFO in ``app.audit``
(services/mcp_tools.py).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import secrets
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import APP_NAME, APP_VERSION
from ..library_access import bind_user
from ..db import get_db
from ..models import KEY_SCOPE_MCP, KEY_SCOPE_OPDS, ApiKey, User, utcnow
from ..security import current_user
from ..services import mcp_tools
from ..settings_store import get_setting
from .common import PathId
from .opds import hash_key

log = logging.getLogger(__name__)

router = APIRouter(tags=["mcp"])
keys_router = APIRouter(prefix="/api/mcp-keys", tags=["mcp"])

MODERN = ("2026-07-28",)
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED = MODERN + LEGACY
LEGACY_DEFAULT = "2025-03-26"  # a request without the version header (2025-03-26 clients did not send one)
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPS = "io.modelcontextprotocol/clientCapabilities"
META_SERVER = "io.modelcontextprotocol/serverInfo"
TOOLS_TTL_MS = 60_000  # tools/list and discover: the list depends on the key (write tools, admin tools)

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL = -32700, -32600, -32601, -32602, -32603
HEADER_MISMATCH, UNSUPPORTED_VERSION = -32020, -32022

DISABLED = "Not Found"


class McpRefused(Exception):
    def __init__(self, status: int, message: str, headers: dict | None = None):
        self.status, self.message, self.headers = status, message, headers or {}


async def _raw_body(request: Request) -> bytes:
    """The body as bytes (the endpoint itself stays a plain def: database work runs in a worker thread)."""
    return await request.body()


def _error(code: int, message: str, msg_id: Any = None, data: Any = None, status: int = 200) -> JSONResponse:
    error: dict = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    body: dict = {"jsonrpc": "2.0", "error": error}
    if msg_id is not None:
        body["id"] = msg_id
    return JSONResponse(body, status_code=status)


def _result(msg_id: Any, result: dict, modern: bool) -> JSONResponse:
    if modern:
        result = {"resultType": "complete", **result,
                  "_meta": {**(result.get("_meta") or {}), META_SERVER: _server_info()}}
    return JSONResponse({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _server_info() -> dict:
    return {"name": APP_NAME, "title": APP_NAME, "version": APP_VERSION}


def _capabilities() -> dict:
    return {"tools": {"listChanged": False}}


# --- guards --------------------------------------------------------------------------------------------------------

def _enabled(db: Session) -> bool:
    return bool(get_setting(db, "mcp_enabled"))


def _origin_ok(request: Request) -> bool:
    """No Origin: a command-line client or a desktop app. With one: only the app's own origin (a page of another site
    in the user's browser must not reach the endpoint through DNS rebinding)."""
    from ..services.client_ip import same_host

    origin = request.headers.get("origin")
    if origin is None:
        return True
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and same_host(parts.scheme, parts.netloc, request.headers.get("host") or "")


def _key_user(request: Request, db: Session) -> tuple[ApiKey, User]:
    from ..services.client_ip import client_address as client_ip, throttle

    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer ") or not header[7:].strip():
        log.warning("MCP: a request without a key from %s refused", client_ip(request))
        raise McpRefused(401, "An MCP key is required (Authorization: Bearer <key>)",
                         {"WWW-Authenticate": 'Bearer realm="RealLibrary MCP"'})
    secret = header[7:].strip()
    row = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(secret), ApiKey.lan_only.is_not(True)))
    if row is None:
        if throttle.blocked(request):  # after the lookup: a right key works whatever others at this address do
            raise McpRefused(429, "Too many wrong keys; try again in a few minutes")
        throttle.failed(request)
        log.warning("MCP: an unknown key (%s...) from %s refused", secret[:6], client_ip(request))
        raise McpRefused(401, "Unknown key", {"WWW-Authenticate": 'Bearer realm="RealLibrary MCP", error="invalid_token"'})
    why = None
    if (row.scope or KEY_SCOPE_OPDS) != KEY_SCOPE_MCP:
        why = "a reading-app key"
    elif row.formats:
        why = "a key limited to some file types"
    if why:
        log.warning('MCP: key "%s" of %s refused: %s is not an MCP key', row.name, row.user.username, why)
        raise McpRefused(403, "This key is not an MCP key: make one in Account → AI clients")
    now = utcnow()
    if row.last_used_at is None or (now - row.last_used_at).total_seconds() > 900:  # one write per quarter hour
        row.last_used_at = now
        db.commit()
    return row, bind_user(db, row.user)


# --- the endpoint --------------------------------------------------------------------------------------------------

@router.api_route("/mcp", methods=["GET", "DELETE", "PUT", "PATCH"], include_in_schema=False)
def mcp_other(db: Session = Depends(get_db)):
    if not _enabled(db):
        return JSONResponse({"detail": DISABLED}, status_code=404)
    return Response(status_code=405, headers={"Allow": "POST"})


@router.post("/mcp", include_in_schema=False)
def mcp_post(request: Request, body: bytes = Depends(_raw_body), db: Session = Depends(get_db)):
    if not _enabled(db):
        return JSONResponse({"detail": DISABLED}, status_code=404)
    if not _origin_ok(request):
        log.warning("MCP: a request from the foreign origin %s refused", request.headers.get("origin"))
        return _error(INVALID_REQUEST, "Origin not allowed", status=403)
    try:
        key, user = _key_user(request, db)
    except McpRefused as exc:
        return JSONResponse({"detail": exc.message}, status_code=exc.status, headers=exc.headers)
    try:
        message = json.loads(body or b"")
    except (ValueError, UnicodeDecodeError):
        return _error(PARSE_ERROR, "Parse error", status=400)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(INVALID_REQUEST, "Invalid request: one JSON-RPC 2.0 message per POST", status=400)
    if "method" not in message:  # a response from the client: this server never asks anything
        return Response(status_code=202)
    method, msg_id, params = message.get("method"), message.get("id"), message.get("params")
    if not isinstance(method, str) or (params is not None and not isinstance(params, dict)):
        return _error(INVALID_REQUEST, "Invalid request", msg_id, status=400)
    params = params or {}
    if "id" not in message:  # a notification (notifications/initialized, cancelled): nothing to answer
        return Response(status_code=202)
    if msg_id is None or isinstance(msg_id, bool) or not isinstance(msg_id, (str, int)):
        return _error(INVALID_REQUEST, "Invalid request: the id must be a string or an integer", status=400)
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    header_version = request.headers.get("mcp-protocol-version")
    if META_VERSION in meta or (header_version in MODERN):
        return _modern(request, db, key, user, method, msg_id, params, meta, header_version)
    return _legacy(db, key, user, method, msg_id, params, header_version)


def _modern(request: Request, db: Session, key: ApiKey, user: User, method: str, msg_id: Any, params: dict,
            meta: dict, header_version: str | None) -> JSONResponse:
    version = meta.get(META_VERSION)
    if not isinstance(version, str) or not isinstance(meta.get(META_CAPS), dict):
        return _error(INVALID_PARAMS, f"Invalid params: _meta needs {META_VERSION} and {META_CAPS}", msg_id, status=400)
    if version not in MODERN:
        return _error(UNSUPPORTED_VERSION, "Unsupported protocol version", msg_id,
                      {"supported": list(SUPPORTED), "requested": version}, status=400)
    mismatch = _header_mismatch(request, method, params, version, header_version)
    if mismatch:
        return _error(HEADER_MISMATCH, f"Header mismatch: {mismatch}", msg_id, status=400)
    if method == "server/discover":
        return _result(msg_id, {"supportedVersions": list(SUPPORTED), "capabilities": _capabilities(),
                                "instructions": mcp_tools.INSTRUCTIONS, "ttlMs": TOOLS_TTL_MS,
                                "cacheScope": "private"}, True)
    if method == "tools/list":
        return _result(msg_id, _tools_list(key, user) | {"ttlMs": TOOLS_TTL_MS, "cacheScope": "private"}, True)
    if method == "tools/call":
        return _tools_call(db, key, user, msg_id, params, modern=True)
    return _error(METHOD_NOT_FOUND, f"Method not found: {method}", msg_id, status=404)


def _decoded(value: str) -> str | None:
    if value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
    return value


def _header_mismatch(request: Request, method: str, params: dict, version: str, header_version: str | None) -> str | None:
    if header_version is None:
        return "MCP-Protocol-Version header missing"
    if header_version != version:
        return f"MCP-Protocol-Version header {header_version!r} does not match the body's {version!r}"
    header_method = request.headers.get("mcp-method")
    if header_method is None:
        return "Mcp-Method header missing"
    if header_method != method:
        return f"Mcp-Method header {header_method!r} does not match the body's {method!r}"
    if method == "tools/call":
        header_name = request.headers.get("mcp-name")
        if header_name is None:
            return "Mcp-Name header missing"
        if _decoded(header_name) != params.get("name"):
            return "Mcp-Name header does not match the body's name"
    return None


def _legacy(db: Session, key: ApiKey, user: User, method: str, msg_id: Any, params: dict,
            header_version: str | None) -> JSONResponse:
    if method == "initialize":
        asked = params.get("protocolVersion")
        version = asked if asked in LEGACY else LEGACY[0]
        return _result(msg_id, {"protocolVersion": version, "capabilities": _capabilities(),
                                "serverInfo": _server_info(), "instructions": mcp_tools.INSTRUCTIONS}, False)
    if header_version is not None and header_version not in LEGACY:
        return _error(INVALID_REQUEST, f"Unsupported MCP-Protocol-Version: {header_version}", msg_id,
                      {"supported": list(SUPPORTED), "requested": header_version}, status=400)
    if method == "ping":
        return _result(msg_id, {}, False)
    if method == "server/discover":
        return _result(msg_id, {"supportedVersions": list(SUPPORTED), "capabilities": _capabilities(),
                                "serverInfo": _server_info(), "instructions": mcp_tools.INSTRUCTIONS}, False)
    if method == "tools/list":
        return _result(msg_id, _tools_list(key, user), False)
    if method == "tools/call":
        return _tools_call(db, key, user, msg_id, params, modern=False)
    return _error(METHOD_NOT_FOUND, f"Method not found: {method}", msg_id)


def _tools_list(key: ApiKey, user: User) -> dict:
    return {"tools": [t.listing() for t in mcp_tools.available(key, user)]}


def _tools_call(db: Session, key: ApiKey, user: User, msg_id: Any, params: dict, *, modern: bool) -> JSONResponse:
    name = params.get("name")
    t = mcp_tools.TOOLS.get(name) if isinstance(name, str) else None
    if t is None:
        return _error(INVALID_PARAMS, f"Unknown tool: {name}", msg_id, status=400 if modern else 200)
    why = mcp_tools.refusal(t, key, user)
    if why:
        log.warning('MCP: key "%s" of %s may not call %s: %s', key.name, user.username, t.name, why)
        return _result(msg_id, _tool_error(why), modern)
    ctx = mcp_tools.Context(db=db, user=user, key=key)
    try:
        args = mcp_tools.check_args(t, params.get("arguments"))
        out = t.run(ctx, args)
    except mcp_tools.ToolError as exc:
        db.rollback()
        return _result(msg_id, _tool_error(str(exc)), modern)
    except Exception:  # noqa: BLE001 - one failing tool must not look like a broken server
        db.rollback()
        log.exception("MCP: tool %s failed", t.name)
        return _result(msg_id, _tool_error("The tool failed; the app's log has the details"), modern)
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)
    return _result(msg_id, {"content": [{"type": "text", "text": text}],
                            "structuredContent": json.loads(text), "isError": False}, modern)


def _tool_error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


# --- the keys (Account -> AI clients) ------------------------------------------------------------------------------

class McpKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    allow_write: bool = False


def _key_dict(k: ApiKey) -> dict:
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "allow_write": bool(k.allow_write),
            "created_at": k.created_at.isoformat() + "Z",
            "last_used_at": k.last_used_at.isoformat() + "Z" if k.last_used_at else None}


@keys_router.get("")
def list_mcp_keys(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {"enabled": _enabled(db),
            "keys": [_key_dict(k) for k in db.scalars(select(ApiKey).where(
                ApiKey.user_id == user.id, ApiKey.scope == KEY_SCOPE_MCP).order_by(ApiKey.id))]}


MCP_OFF = "The MCP endpoint is switched off (Admin → Metadata and AI → AI clients (MCP))"


@keys_router.post("")
def create_mcp_key(body: McpKeyIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not _enabled(db):
        raise HTTPException(400, MCP_OFF)
    key = "rc_mcp_" + secrets.token_urlsafe(32)
    # no sync_md5: an MCP key never signs in to KOSync / CrossPoint Sync (api/kosync.py)
    row = ApiKey(user_id=user.id, name=body.name.strip(), key_hash=hash_key(key), prefix=key[:12],
                 scope=KEY_SCOPE_MCP, allow_write=body.allow_write)
    db.add(row)
    db.commit()
    log.info('MCP key "%s" made by %s (%s)', row.name, user.username, "changes allowed" if row.allow_write else "read only")
    return _key_dict(row) | {"key": key}  # shown once


@keys_router.delete("/{key_id}")
def delete_mcp_key(key_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    row = db.get(ApiKey, key_id)
    if row is None or row.user_id != user.id or row.scope != KEY_SCOPE_MCP:
        raise HTTPException(404, "Key not found")
    db.delete(row)
    db.commit()
    log.info('MCP key "%s" of %s revoked', row.name, user.username)
    return {"ok": True}
