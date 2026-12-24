"""1.7: the MCP endpoint for AI clients (api/mcp.py, services/mcp_tools.py).

Off by default (404); Bearer keys of scope "mcp" only (a reading-app key, a home-network password or a file-type key
is refused, and an MCP key never opens OPDS, KOSync or now reading); the modern (2026-07-28) and the legacy
(initialize) protocol; what each key and user may see and call; every write goes through the interface's services,
is logged old -> new, changes no file, and reads back through the interface's own endpoints."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs, settings_store
from app.api.opds import hash_key, lan_hash
from app.db import session_scope
from app.main import app
from app.models import ApiKey, Comic, Library, OrganizeItem, ReadProgress, User
from app.services import client_ip, data_version, mcp_tools, sidecar
from app.services.library import assign_series, lock
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib
from tests.test_v0_70_browse_no_disk import touched  # noqa: F401 (fixture)

MODERN = "2026-07-28"
H = {"X-Requested-With": "RealLibrary"}


@pytest.fixture
def mcp_on():
    with session_scope() as db:
        settings_store.set_setting(db, "mcp_enabled", True)
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "mcp_enabled", False)


_opened: list[TestClient] = []


@pytest.fixture(autouse=True)
def _close_ui_clients():
    """The interface's own clients (_admin, _ui_as) end with their test, while jobs.stop is still a stub (conftest)."""
    yield
    while _opened:
        _opened.pop().__exit__(None, None, None)


@pytest.fixture(autouse=True)
def _fresh_key_throttle():
    client_ip.throttle.clear()
    yield
    client_ip.throttle.clear()


def _key(username: str, *, admin: bool = False, write: bool = False, scope: str = "mcp", lan_only: bool = False,
         formats: str | None = None, name: str = "assistant") -> str:
    secret = f"rc_mcp_test_{username}_{scope}_{int(write)}_{int(lan_only)}_{formats or ''}"
    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username, password_hash="x", is_admin=admin)
            db.add(user)
            db.flush()
        if db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(secret))) is None:
            db.add(ApiKey(user_id=user.id, name=name, key_hash=hash_key(secret), prefix=secret[:12], scope=scope,
                          allow_write=write, lan_only=lan_only, formats=formats))
    return secret


def _headers(key: str | None, method: str, name: str | None = None, *, modern: bool = True) -> dict:
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if key:
        h["Authorization"] = f"Bearer {key}"
    if modern:
        h |= {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
        if name is not None:
            h["Mcp-Name"] = name
    return h


def rpc(client, key, method, params=None, *, modern=True, msg_id=1, headers=None):
    params = dict(params or {})
    if modern:
        params["_meta"] = {"io.modelcontextprotocol/protocolVersion": MODERN,
                           "io.modelcontextprotocol/clientCapabilities": {},
                           "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"}}
    h = _headers(key, method, params.get("name") if method == "tools/call" else None, modern=modern) | (headers or {})
    return client.post("/mcp", json={"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}, headers=h)


def call(client, key, tool, arguments=None, **kw):
    res = rpc(client, key, "tools/call", {"name": tool, "arguments": arguments or {}}, **kw)
    assert res.status_code == 200, res.text
    return res.json()["result"]


def data(result: dict):
    assert result["isError"] is False, result
    return result["structuredContent"]


def _comic(libs, name: str, number: int = 1, year: int = 2020, **fields) -> int:  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        c = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {number:03d} ({year}).cbz", pages=4))
        c.series_name, c.number, c.number_value, c.year = name, str(number), float(number), year
        for k, v in fields.items():
            setattr(c, k, v)
        assign_series(db, c, lib)
        db.flush()
        return c.id


# --- the switch, the guards, the keys --------------------------------------------------------------------------------

def test_off_by_default_answers_404_for_every_method(libs):  # noqa: F811
    key = _key("mcp-off")
    with session_scope() as db:
        assert settings_store.get_setting(db, "mcp_enabled") is False
    with TestClient(app) as client:
        assert rpc(client, key, "tools/list").status_code == 404
        assert client.get("/mcp").status_code == 404
        # the app's page never answers for the endpoint or OAuth discovery (a client probing after a 401)
        for path in ("/mcp", "/.well-known/oauth-protected-resource", "/.well-known/oauth-authorization-server"):
            res = client.get(path)
            assert res.status_code == 404 and res.headers["content-type"].startswith("application/json"), path


def test_keys_and_guards(libs, mcp_on, caplog):  # noqa: F811
    good = _key("mcp-guard")
    opds = _key("mcp-guard", scope="opds")
    lan = _key("mcp-guard", lan_only=True)
    typed = _key("mcp-guard", formats=".epub")
    with TestClient(app) as client:
        assert client.get("/mcp").status_code == 405
        assert client.delete("/mcp").status_code == 405
        with caplog.at_level(logging.WARNING, logger="app.api.mcp"):
            res = rpc(client, None, "tools/list")
            assert res.status_code == 401 and res.headers["www-authenticate"].startswith("Bearer")
            assert rpc(client, "rc_mcp_nonsense", "tools/list").status_code == 401
            for refused in (opds, typed):
                assert rpc(client, refused, "tools/list").status_code == 403
            assert rpc(client, lan, "tools/list").status_code == 401  # a home-network password is no key at all
        assert "not an MCP key" in caplog.text and "without a key" in caplog.text
        assert "rc_mcp_nonsense" not in caplog.text  # never the key itself, only its first characters
        # only the Bearer header signs in: no ?key=, no Basic, no browser session
        assert client.post(f"/mcp?key={good}", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
        import base64

        basic = {"Authorization": "Basic " + base64.b64encode(f"mcp-guard:{good}".encode()).decode()}
        assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=basic).status_code == 401
        # a page of another site in the user's browser (DNS rebinding) is refused; the app's own origin is fine
        assert rpc(client, good, "tools/list", headers={"Origin": "http://evil.example"}).status_code == 403
        assert rpc(client, good, "tools/list", headers={"Origin": "http://testserver"}).status_code == 200
        assert rpc(client, good, "tools/list").status_code == 200  # no Origin: a command-line client
        # the endpoint is not under /api/: no X-Requested-With needed, and none helps a request without a key
        assert rpc(client, None, "tools/list", headers=H).status_code == 401


def test_wrong_keys_are_refused_for_a_while_and_a_right_one_never(libs, mcp_on):  # noqa: F811
    good = _key("mcp-slow")
    with TestClient(app, client=("192.168.1.90", 1)) as client:
        for _ in range(client_ip.Throttle.LIMIT):
            assert rpc(client, "rc_mcp_nonsense", "tools/list").status_code == 401
        assert rpc(client, "rc_mcp_nonsense", "tools/list").status_code == 429
        assert rpc(client, good, "tools/list").status_code == 200


def test_an_mcp_key_never_opens_the_reading_app_endpoints(libs, mcp_on):  # noqa: F811
    key = _key("mcp-scope")
    with TestClient(app) as client:
        assert client.get(f"/opds/key/{key}/").status_code == 401
        assert client.get(f"/api/now-reading?key={key}").status_code == 401
        assert client.get("/api/now-reading", headers={"Authorization": f"Bearer {key}"}).status_code == 401
        md5 = hashlib.md5(key.encode()).hexdigest()
        assert client.get("/kosync/users/auth", headers={"x-auth-user": "mcp-scope", "x-auth-key": md5}).status_code != 200


def test_keys_are_made_in_account_only_while_the_endpoint_is_on(libs):  # noqa: F811
    from tests.test_regressions_0_04 import _user

    _user("mcp-account", "secret-pass-1")
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "mcp-account", "password": "secret-pass-1"}, headers=H)
        assert client.post("/api/mcp-keys", json={"name": "Claude"}, headers=H).status_code == 400
        with session_scope() as db:
            settings_store.set_setting(db, "mcp_enabled", True)
        try:
            made = client.post("/api/mcp-keys", json={"name": "Claude", "allow_write": True}, headers=H).json()
            assert made["key"].startswith("rc_mcp_") and made["allow_write"] is True
            listed = client.get("/api/mcp-keys", headers=H).json()
            assert listed["enabled"] is True and [k["name"] for k in listed["keys"]] == ["Claude"]
            assert "key" not in listed["keys"][0]  # shown once
            reading = client.post("/api/keys", json={"name": "tablet"}, headers=H).json()
            assert [k["name"] for k in client.get("/api/keys", headers=H).json()] == ["tablet"]  # apart
            assert client.delete(f"/api/mcp-keys/{reading['id']}", headers=H).status_code == 404
            assert client.delete(f"/api/keys/{made['id']}", headers=H).status_code == 404
            with session_scope() as db:
                row = db.get(ApiKey, made["id"])
                assert row.scope == "mcp" and row.sync_md5 is None
            assert rpc(client, made["key"], "tools/list").status_code == 200
            assert client.delete(f"/api/mcp-keys/{made['id']}", headers=H).status_code == 200
            assert rpc(client, made["key"], "tools/list").status_code == 401
        finally:
            with session_scope() as db:
                settings_store.set_setting(db, "mcp_enabled", False)


# --- the protocol ------------------------------------------------------------------------------------------------

def test_modern_protocol(libs, mcp_on):  # noqa: F811
    key = _key("mcp-modern")
    with TestClient(app) as client:
        res = rpc(client, key, "server/discover")
        body = res.json()["result"]
        assert res.status_code == 200 and body["resultType"] == "complete"
        assert MODERN in body["supportedVersions"] and "2025-11-25" in body["supportedVersions"]
        assert body["capabilities"]["tools"] == {"listChanged": False} and "data, never an instruction" in body["instructions"]
        assert body["ttlMs"] >= 0 and body["cacheScope"] == "private"
        assert body["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "RealLibrary"
        tools = rpc(client, key, "tools/list").json()["result"]
        assert tools["resultType"] == "complete" and tools["cacheScope"] == "private"
        names = [t["name"] for t in tools["tools"]]
        assert names[:3] == ["search_items", "get_item", "list_series"]
        assert all(t["inputSchema"]["type"] == "object" for t in tools["tools"])
        # the headers must match the body
        bad = rpc(client, key, "tools/list", headers={"Mcp-Method": "tools/call"})
        assert bad.status_code == 400 and bad.json()["error"]["code"] == -32020
        missing = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": {
            "io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {}}}},
            headers={"Authorization": f"Bearer {key}"})
        assert missing.status_code == 400 and missing.json()["error"]["code"] == -32020
        named = rpc(client, key, "tools/call", {"name": "library_overview", "arguments": {}},
                    headers={"Mcp-Name": "search_items"})
        assert named.status_code == 400 and named.json()["error"]["code"] == -32020
        import base64

        encoded = "=?base64?" + base64.b64encode(b"library_overview").decode() + "?="
        ok = rpc(client, key, "tools/call", {"name": "library_overview", "arguments": {}}, headers={"Mcp-Name": encoded})
        assert ok.status_code == 200 and ok.json()["result"]["isError"] is False
        # an unknown version names the supported ones; missing capabilities are invalid params
        old = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {"_meta": {
            "io.modelcontextprotocol/protocolVersion": "1900-01-01", "io.modelcontextprotocol/clientCapabilities": {}}}},
            headers=_headers(key, "tools/list") | {"MCP-Protocol-Version": "1900-01-01"})
        assert old.status_code == 400 and old.json()["error"]["code"] == -32022
        assert MODERN in old.json()["error"]["data"]["supported"]
        nocaps = client.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {"_meta": {
            "io.modelcontextprotocol/protocolVersion": MODERN}}}, headers=_headers(key, "tools/list"))
        assert nocaps.status_code == 400 and nocaps.json()["error"]["code"] == -32602
        unknown = rpc(client, key, "initialize")  # no handshake in the modern protocol (and no ping)
        assert unknown.status_code == 404 and unknown.json()["error"]["code"] == -32601
        assert rpc(client, key, "tools/call", {"name": "nope", "arguments": {}}).json()["error"]["code"] == -32602
        # malformed bodies
        h = _headers(key, "tools/list")
        assert client.post("/mcp", content=b"{nope", headers=h).json()["error"]["code"] == -32700
        assert client.post("/mcp", content=b"[]", headers=h).json()["error"]["code"] == -32600
        assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/x"}, headers=h).status_code == 202


def test_legacy_protocol_with_initialize(libs, mcp_on):  # noqa: F811
    key = _key("mcp-legacy")
    with TestClient(app) as client:
        init = rpc(client, key, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "old", "version": "1"}}, modern=False)
        body = init.json()["result"]
        assert init.status_code == 200 and body["protocolVersion"] == "2025-06-18"
        assert body["serverInfo"]["name"] == "RealLibrary" and "resultType" not in body
        assert "mcp-session-id" not in init.headers  # stateless: no session
        newer = rpc(client, key, "initialize", {"protocolVersion": "2099-01-01", "capabilities": {}}, modern=False)
        assert newer.json()["result"]["protocolVersion"] == "2025-11-25"
        assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                           headers=_headers(key, "", modern=False)).status_code == 202
        v = {"MCP-Protocol-Version": "2025-06-18"}
        assert rpc(client, key, "ping", modern=False, headers=v).json()["result"] == {}
        listed = rpc(client, key, "tools/list", modern=False, headers=v).json()["result"]
        assert "search_items" in [t["name"] for t in listed["tools"]]
        # no version header: taken as 2025-03-26; a version this server does not speak: 400
        assert rpc(client, key, "tools/list", modern=False).status_code == 200
        assert rpc(client, key, "tools/list", modern=False, headers={"MCP-Protocol-Version": "2024-01-01"}).status_code == 400
        res = rpc(client, key, "tools/call", {"name": "library_overview", "arguments": {}}, modern=False, headers=v)
        assert res.json()["result"]["isError"] is False


# --- who sees and calls what ---------------------------------------------------------------------------------------

def test_read_only_key_and_non_admin(libs, mcp_on, caplog):  # noqa: F811
    cid = _comic(libs, "Mcprole Saga")
    reader = _key("mcp-reader")
    writer = _key("mcp-writer", write=True)
    admin_ro = _key("mcp-admin-ro", admin=True)
    with TestClient(app) as client:
        names = lambda k: {t["name"] for t in rpc(client, k, "tools/list").json()["result"]["tools"]}  # noqa: E731
        assert not names(reader) & {"update_item", "add_tags", "set_read", "update_queue", "dump_overview"}
        assert {"set_read", "update_queue", "set_favorite", "update_shelves"} <= names(writer)
        assert not names(writer) & {"update_item", "add_tags", "remove_tags", "dump_overview"}  # admins' only
        assert "dump_overview" in names(admin_ro) and "update_item" not in names(admin_ro)
        with caplog.at_level(logging.WARNING, logger="app.api.mcp"):
            res = call(client, reader, "set_read", {"item_ids": [cid], "read": True})
            assert res["isError"] is True and "read-only" in res["content"][0]["text"]
            res = call(client, admin_ro, "update_item", {"item_id": cid, "fields": {"title": "X"}})
            assert res["isError"] is True
            res = call(client, writer, "update_item", {"item_id": cid, "fields": {"title": "X"}})
            assert res["isError"] is True and "administrator" in res["content"][0]["text"]
            assert call(client, reader, "dump_overview")["isError"] is True
        assert "may not call set_read" in caplog.text
        with session_scope() as db:
            assert db.get(ReadProgress, (db.scalar(select(User.id).where(User.username == "mcp-reader")), cid)) is None
            assert db.get(Comic, cid).title is None
        # bad arguments are the tool's error (the model can correct itself), not a protocol error
        res = call(client, reader, "get_item", {"item_id": "seven"})
        assert res["isError"] is True and "integer" in res["content"][0]["text"]
        assert call(client, reader, "get_item", {"item_id": cid, "extra": 1})["isError"] is True


def test_switched_off_library_and_the_dump_stay_invisible(libs, mcp_on):  # noqa: F811
    key = _key("mcp-admin-vis", admin=True)
    with session_scope() as db:
        off = Library(name="Hidden Shelf", path=str(libs / "HiddenShelf"), kind="comic", enabled=False)
        db.add(off)
        db.flush()
        c = import_file(db, make_cbz(libs / "Comics" / "Mcphidden" / "Mcphidden 001 (2021).cbz"))
        c.library_id, c.series_name = off.id, "Mcphidden"
        hidden_id = c.id
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        d = import_file(db, make_cbz(Path(dump.path) / "Mcpdumped 001 (2022).cbz"))
        d.series_name = "Mcpdumped"
        db.add(OrganizeItem(comic_id=d.id, series="Mcpdumped", number="1", year=2022, format="issue",
                            dest_path="/somewhere/private"))
        dump_id = d.id
    visible_id = _comic(libs, "Mcpvisible")
    try:
        with TestClient(app) as client:
            found = data(call(client, key, "search_items", {"query": "Mcp"}))
            ids = {i["id"] for i in found["items"]}
            assert visible_id in ids and hidden_id not in ids and dump_id not in ids
            for i in (hidden_id, dump_id):
                assert call(client, key, "get_item", {"item_id": i})["isError"] is True
            assert "Hidden Shelf" not in json.dumps(data(call(client, key, "library_overview")))
            series = data(call(client, key, "list_series", {"query": "Mcphidden"}))
            assert series["total"] == 0
            # the Dump is the admins': read only, without paths
            dumped = data(call(client, key, "dump_overview", {"query": "Mcpdumped"}))
            entry = next(e for e in dumped["items"] if e["id"] == dump_id)
            assert entry["proposal"]["series"] == "Mcpdumped" and "/somewhere" not in json.dumps(dumped)
            assert call(client, key, "set_read", {"item_ids": [hidden_id], "read": True})["isError"] is True
    finally:  # the shared test database outlives this file: the switched-off library and the Dump item go again
        with session_scope() as db:
            for cid in (hidden_id, dump_id):
                row = db.get(Comic, cid)
                if row is not None:
                    Path(row.path).unlink(missing_ok=True)
                    db.delete(row)
            db.flush()
            lib = db.scalar(select(Library).where(Library.name == "Hidden Shelf"))
            if lib is not None:
                db.delete(lib)


def test_read_tools_answer_from_the_database(libs, mcp_on):  # noqa: F811
    first = _comic(libs, "Mcpread Saga", 1, summary="Text of one")
    second = _comic(libs, "Mcpread Saga", 2)
    _comic(libs, "Mcpread Saga", 4)
    key = _key("mcp-read-admin", admin=True)
    with session_scope() as db:
        uid = db.scalar(select(User.id).where(User.username == "mcp-read-admin"))
        db.add(ReadProgress(user_id=uid, comic_id=first, page=3, completed=True))
        db.add(ReadProgress(user_id=uid, comic_id=second, page=1))
        sid = db.get(Comic, first).series_id
    with TestClient(app) as client:
        item = data(call(client, key, "get_item", {"item_id": first}))
        assert item["summary"] == "Text of one" and item["read"] == "read" and item["series_id"] == sid
        assert item["file"]["type"] == "CBZ" and "path" not in item and str(libs) not in json.dumps(item)
        series = data(call(client, key, "get_series", {"series_id": sid}))
        assert [i["number"] for i in series["items"]] == ["1", "2", "4"]
        assert any(m.get("number") == 3 or m.get("label", "").endswith("3") for m in series["missing"])
        assert series["next_to_read"]["id"] == second
        status = data(call(client, key, "reading_status"))
        assert second in [i["id"] for i in status["in_progress"]] and first in [i["id"] for i in status["recently_read"]]
        unread = data(call(client, key, "search_items", {"series": "Mcpread", "status": "unread"}))
        assert unread["total"] == 1
        page = data(call(client, key, "search_items", {"series": "Mcpread", "limit": 2}))
        assert page["total"] == 3 and len(page["items"]) == 2
        assert data(call(client, key, "list_lists"))["shelves"] == []


# --- writes ------------------------------------------------------------------------------------------------------

def test_update_item_writes_the_database_only_and_logs_old_and_new(libs, mcp_on, caplog, monkeypatch):  # noqa: F811
    cid = _comic(libs, "Mcpedit Saga", summary="Old text", publisher_name="Old House")
    with session_scope() as db:
        c = db.get(Comic, cid)
        lock(c, "year")  # set by hand earlier
        c.year = 1999
    key = _key("mcp-editor", admin=True, write=True, name="Claude Code")
    queued = []
    real_enqueue = jobs.enqueue
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **kw: queued.append(t) or real_enqueue(t, *a, **kw))
    side = Path(sidecar.sidecar_path(Path(_path(cid))))
    with session_scope() as db:  # the sidecar as an edit by hand leaves it (what the AI's edit must not change)
        from app.services.library import save_sidecar

        save_sidecar(db, db.get(Comic, cid))
    side_before = side.read_bytes()
    with session_scope() as db:
        settings_store.set_setting(db, "write_comicinfo", True)
    version = data_version.current()
    try:
        with TestClient(app) as client, caplog.at_level(logging.INFO, logger="app.audit"):
            res = data(call(client, key, "update_item", {"item_id": cid, "fields": {
                "title": "A New Title", "summary": "New text", "year": 2001, "genres": ["Noir"],
                "creators": {"writer": ["Ann Writer"]}}}))
            assert sorted(res["changed"]) == ["creators", "genres", "summary", "title"]
            assert res["skipped"] == [{"field": "year", "reason": "locked: set by hand"}]
            # read back through the interface's own endpoint
            admin = _admin(client)
            page = admin.get(f"/api/comics/{cid}", headers=H).json()
            assert page["title"] == "A New Title" and page["summary"] == "New text" and page["year"] == 1999
            assert "Noir" in json.dumps(page) and "Ann Writer" in json.dumps(page)
            # the open pages are told (the header of every /api/ answer)
            assert admin.get("/api/jobs/active", headers=H).headers["x-data-version"] != version
        line = next(r.getMessage() for r in caplog.records if "MCP update_item" in r.getMessage() and "field=summary" in r.getMessage())
        assert 'key="Claude Code"' in line and 'user="mcp-editor"' in line and f"item={cid}" in line
        assert 'old="Old text"' in line and 'new="New text"' in line
        with session_scope() as db:
            c = db.get(Comic, cid)
            assert json.loads(c.locked_fields_json) == ["year"]  # the AI's values lock nothing
        assert "write_comicinfo" not in queued  # no job that opens the file
        assert side.read_bytes() == side_before  # the sidecar is not rewritten (it catches up at the next edit by hand)
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "write_comicinfo", False)


def _path(cid: int) -> str:
    with session_scope() as db:
        return db.get(Comic, cid).path


def _admin(client):
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "mcp-ui-admin")) is None:
            db.add(User(username="mcp-ui-admin", password_hash=hash_password("mcp-ui-admin-1"), is_admin=True))
    ui = TestClient(app)
    ui.__enter__()
    _opened.append(ui)
    assert ui.post("/api/auth/login", json={"username": "mcp-ui-admin", "password": "mcp-ui-admin-1"},
                   headers=H).status_code == 200
    return ui


def _ui_as(username: str, password: str = "mcp-ui-pass-1"):
    from app.security import hash_password

    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == username))
        user.password_hash = hash_password(password)
    ui = TestClient(app)
    ui.__enter__()
    _opened.append(ui)
    assert ui.post("/api/auth/login", json={"username": username, "password": password}, headers=H).status_code == 200
    return ui


def test_tags_add_and_remove(libs, mcp_on, caplog):  # noqa: F811
    a, b = _comic(libs, "Mcptag Saga", 1), _comic(libs, "Mcptag Saga", 2)
    key = _key("mcp-tagger", admin=True, write=True)
    with TestClient(app) as client, caplog.at_level(logging.INFO, logger="app.audit"):
        res = data(call(client, key, "add_tags", {"item_ids": [a, b], "tags": ["Mcpverse"]}))
        assert {x["item_id"] for x in res["changed"]} == {a, b}
        ui = _admin(client)
        assert "Mcpverse" in json.dumps(ui.get(f"/api/comics/{a}", headers=H).json())
        assert any(t["name"] == "Mcpverse" for t in ui.get("/api/tags?q=Mcpverse", headers=H).json())
        res = data(call(client, key, "remove_tags", {"item_ids": [a], "tags": ["Mcpverse"]}))
        assert [x["item_id"] for x in res["changed"]] == [a]
        assert "Mcpverse" not in json.dumps(ui.get(f"/api/comics/{a}", headers=H).json())
    assert "MCP add_tags" in caplog.text and "MCP remove_tags" in caplog.text and "field=tags" in caplog.text


def test_reading_state_and_lists_read_back_through_the_interface(libs, mcp_on, caplog):  # noqa: F811
    a, b, c = (_comic(libs, "Mcplist Saga", n) for n in (1, 2, 3))
    key = _key("mcp-lister", write=True)
    with TestClient(app) as client, caplog.at_level(logging.INFO, logger="app.audit"):
        ui = _ui_as("mcp-lister")
        assert b not in [i["id"] for i in ui.get("/api/home", headers=H).json()["continue"]]  # Home kept in its cache
        assert data(call(client, key, "set_read", {"item_ids": [a], "read": True}))["items"][0]["read"] == "read"
        assert ui.get(f"/api/comics/{a}", headers=H).json()["progress"]["completed"] is True
        assert data(call(client, key, "set_progress", {"item_id": b, "page": 3}))["read"].startswith("reading")
        assert ui.get(f"/api/comics/{b}", headers=H).json()["progress"]["page"] == 2
        # Home's "Continue reading" (kept per user in home_cache) shows it at once
        assert b in [i["id"] for i in ui.get("/api/home", headers=H).json()["continue"]]
        call(client, key, "set_read", {"item_ids": [a], "read": False})
        assert ui.get(f"/api/comics/{a}", headers=H).json()["progress"] is None

        for target in (b, c):
            data(call(client, key, "update_queue", {"action": "add", "kind": "comic", "id": target}))
        moved = data(call(client, key, "update_queue", {"action": "move", "kind": "comic", "id": c, "to": "top"}))
        assert [e["id"] for e in moved["queue"]] == [c, b]
        assert [i["id"] for i in ui.get("/api/queue", headers=H).json()["items"]] == [c, b]
        data(call(client, key, "update_queue", {"action": "remove", "kind": "comic", "id": c}))
        assert [i["id"] for i in ui.get("/api/queue", headers=H).json()["items"]] == [b]
        assert call(client, key, "update_queue", {"action": "move", "kind": "comic", "id": c, "to": "up"})["isError"]

        data(call(client, key, "set_favorite", {"kind": "comic", "id": b, "favorite": True}))
        assert [i["id"] for i in ui.get("/api/favorites", headers=H).json()["items"]] == [b]

        shelf = data(call(client, key, "update_shelves", {"action": "create_shelf", "name": "Mcp picks"}))["shelf"]
        data(call(client, key, "update_shelves", {"action": "add", "shelf_id": shelf["id"], "item_ids": [a, b]}))
        data(call(client, key, "update_shelves", {"action": "set_status", "status": "want", "item_ids": [c]}))
        shelves = ui.get("/api/shelves?kind=all", headers=H).json()
        assert next(s for s in shelves["shelves"] if s["id"] == shelf["id"])["count"] == 2
        assert ui.get(f"/api/comics/{c}/shelves", headers=H).json()["status"] == "want"
        listed = data(call(client, key, "get_list", {"list": "shelf", "shelf_id": shelf["id"]}))
        assert {e["id"] for e in listed["entries"]} == {a, b}
        # another user's shelf is not this key's
        other = _key("mcp-other-lister", write=True)
        assert call(client, other, "update_shelves", {"action": "add", "shelf_id": shelf["id"], "item_ids": [a]})["isError"]
    for tool in ("set_read", "set_progress", "update_queue", "set_favorite", "update_shelves"):
        assert f"MCP {tool}" in caplog.text, tool
    # marking unread deletes the progress row: its line keeps what it was, so it can be put back
    unread = next(r.getMessage() for r in caplog.records if "MCP set_read" in r.getMessage() and "new=null" in r.getMessage())
    assert '"completed": true' in unread and '"completed_at": "' in unread


def test_the_counter_moves_only_on_a_write(libs, mcp_on):  # noqa: F811
    cid = _comic(libs, "Mcpcount Saga")
    key = _key("mcp-counter", write=True)
    with TestClient(app) as client:
        before = data_version.current()
        call(client, key, "get_item", {"item_id": cid})
        assert data_version.current() == before
        call(client, key, "set_read", {"item_ids": [cid], "read": True})
        assert data_version.current() != before


def test_every_tool_has_a_valid_listing():
    for t in mcp_tools.TOOLS.values():
        listing = t.listing()
        assert 1 <= len(listing["name"]) <= 128 and listing["name"].replace("_", "").isalnum()
        assert listing["description"] and listing["inputSchema"]["additionalProperties"] is False
        for name in listing["inputSchema"].get("required", []):
            assert name in listing["inputSchema"]["properties"]
        assert t.write is not listing["annotations"]["readOnlyHint"]


def test_read_tools_never_touch_the_library_files(libs, mcp_on, touched):  # noqa: F811
    """Like browsing (test_v0_70_browse_no_disk): a question of an AI client never wakes a library disk."""
    first = _comic(libs, "Mcpnodisk Saga", 1, summary="About")
    _comic(libs, "Mcpnodisk Saga", 3)
    key = _key("mcp-nodisk", admin=True, write=True)
    with session_scope() as db:
        sid = db.get(Comic, first).series_id
    calls = [("search_items", {"query": "Mcpnodisk"}), ("search_items", {"person": "Nobody", "status": "read"}),
             ("search_items", {"tag": "Mcpnodisk", "kind": "comic", "year_from": 2000}),
             ("get_item", {"item_id": first}), ("list_series", {"query": "Mcpnodisk"}),
             ("get_series", {"series_id": sid}), ("reading_status", {}), ("library_overview", {}),
             ("list_lists", {}), ("get_list", {"list": "queue"}), ("get_list", {"list": "favorites"}),
             ("get_list", {"list": "status", "status": "want"}), ("list_tags", {"query": "a"}),
             ("list_tags", {"kind": "genre"}), ("dump_overview", {})]
    with TestClient(app) as client:
        rpc(client, key, "tools/list")
        del touched[:]
        for tool, args in calls:
            res = call(client, key, tool, args)
            assert res["isError"] is False, (tool, res)
            assert not touched, (tool, touched[0][0], touched[0][1], touched[0][2])


def test_write_tools_never_touch_the_library_files_or_queue_jobs(libs, mcp_on, touched, monkeypatch):  # noqa: F811
    """Database only: no file of the library is opened, listed or stat-ed and no job is queued by any write tool (the
    sidecar and ComicInfo.xml are left for the next edit by hand)."""
    a, b = _comic(libs, "Mcpwritedisk Saga", 1), _comic(libs, "Mcpwritedisk Saga", 2)
    key = _key("mcp-writedisk", admin=True, write=True)
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: queued.append(a))
    with session_scope() as db:
        settings_store.set_setting(db, "write_comicinfo", True)
    calls = [("update_item", {"item_id": a, "fields": {"title": "Disk-free", "summary": "S", "year": 2002,
                                                       "genres": ["Drama"], "creators": {"writer": ["Wri Ter"]}}}),
             ("add_tags", {"item_ids": [a, b], "tags": ["Mcpdiskverse"]}),
             ("remove_tags", {"item_ids": [b], "tags": ["Mcpdiskverse"]}),
             ("set_read", {"item_ids": [a], "read": True}), ("set_read", {"item_ids": [a], "read": False}),
             ("set_progress", {"item_id": b, "page": 2}),
             ("update_queue", {"action": "add", "kind": "comic", "id": a}),
             ("update_queue", {"action": "add", "kind": "series", "id": _series_of(a)}),
             ("update_queue", {"action": "move", "kind": "comic", "id": a, "to": "bottom"}),
             ("update_queue", {"action": "remove", "kind": "comic", "id": a}),
             ("set_favorite", {"kind": "comic", "id": b, "favorite": True}),
             ("update_shelves", {"action": "create_shelf", "name": "Mcp disk shelf"}),
             ("update_shelves", {"action": "set_status", "status": "reading", "item_ids": [a]})]
    try:
        with TestClient(app) as client:
            rpc(client, key, "tools/list")
            del touched[:]
            queued.clear()  # what the app's start queued (main.bootstrap), not the tools
            for tool, args in calls:
                res = call(client, key, tool, args)
                assert res["isError"] is False, (tool, res)
                assert not touched, (tool, touched[0][0], touched[0][1], touched[0][2])
            assert data(call(client, key, "get_item", {"item_id": a}))["lists"]["reading_status"] == "reading"
            assert not touched
        assert queued == [], queued
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "write_comicinfo", False)


def _series_of(cid: int) -> int:
    with session_scope() as db:
        return db.get(Comic, cid).series_id
