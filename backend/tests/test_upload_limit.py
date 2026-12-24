"""Upload limit (Admin -> Settings, GB) and free-space guard: refused before writing, checked while streaming."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs
from app.api.admin import put_settings
from app.db import session_scope
from app.models import User
from app.services import upload_guard
from app.services.upload_guard import MIN_FREE, UploadGuard
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

GB = 1024 ** 3


def _request(length=None):
    return SimpleNamespace(headers={} if length is None else {"content-length": str(length)})


def test_declared_size_over_the_limit_is_refused_at_once(tmp_path):
    with session_scope() as db:
        put_settings({"max_upload_gb": 5}, db, db.scalar(select(User)))
        with pytest.raises(HTTPException) as err:
            UploadGuard(db, _request(6 * GB), tmp_path)
        assert err.value.status_code == 413 and "5 GB" in err.value.detail
        UploadGuard(db, _request(4 * GB), tmp_path)  # under the limit: fine (the test disk has room)


def test_streaming_past_the_limit_or_into_a_full_disk_stops(tmp_path, monkeypatch):
    with session_scope() as db:
        put_settings({"max_upload_gb": 1}, db, db.scalar(select(User)))
        guard = UploadGuard(db, _request(), tmp_path)  # no length (chunked): checked while it streams
        guard.add(GB)
        with pytest.raises(HTTPException) as err:
            guard.add(1)
        assert err.value.status_code == 413
        free = {"bytes": 50 * GB}
        monkeypatch.setattr(upload_guard, "free_bytes", lambda folder: free["bytes"])
        put_settings({"max_upload_gb": 50}, db, db.scalar(select(User)))
        with pytest.raises(HTTPException) as err:
            UploadGuard(db, _request(45 * GB), tmp_path)  # under the limit, but would leave 5 GB: under MIN_FREE
        assert err.value.status_code == 507
        guard = UploadGuard(db, _request(), tmp_path)
        free["bytes"] = MIN_FREE - 1  # the disk fills up meanwhile
        with pytest.raises(HTTPException) as err:
            guard.add(upload_guard.CHECK_EVERY)
        assert err.value.status_code == 507


def test_setting_is_checked_and_shown_to_admins():
    with session_scope() as db:
        user = db.scalar(select(User))
        put_settings({"max_upload_gb": 0}, db, user)
        from app.settings_store import get_setting

        assert get_setting(db, "max_upload_gb") == 1  # at least 1 GB
        put_settings({"max_upload_gb": 20}, db, user)
        with pytest.raises(HTTPException):
            put_settings({"max_upload_gb": "lots"}, db, user)


def test_the_api_refuses_a_too_big_upload_before_writing(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 1)
    _user("limit-admin", "admin-pass-1", admin=True)
    with TestClient(app) as client:
        _signed_in(client, "limit-admin", "admin-pass-1")
        status = client.get("/api/auth/status").json()
        assert status["max_upload_gb"] >= 1
        with session_scope() as db:
            put_settings({"max_upload_gb": 1}, db, db.scalar(select(User)))
        dump = libs / "Dump"
        before = set(dump.rglob("*")) if dump.exists() else set()
        # a body that says it is 2 GB: refused on the header, nothing is written
        res = client.put("/api/upload", params={"name": "huge.cbz"}, content=b"PK",
                         headers=H | {"content-length": str(2 * GB)})
        assert res.status_code == 413 and "1 GB" in res.json()["detail"]
        assert set(dump.rglob("*")) == before
        assert client.put("/api/upload", params={"name": "small.cbz"}, content=b"PK small", headers=H).status_code == 200
        with session_scope() as db:
            put_settings({"max_upload_gb": 20}, db, db.scalar(select(User)))


def test_a_browser_that_goes_away_leaves_one_line_in_the_log_and_no_file(libs, caplog):  # noqa: F811
    import asyncio
    import logging

    from app.main import app

    _user("upload-boss", "boss-password-1", admin=True)
    body = [{"type": "http.request", "body": b"half a comic", "more_body": True}]

    async def receive():
        return body.pop() if body else {"type": "http.disconnect"}

    async def send(_message):
        pass

    with TestClient(app) as boss:
        _signed_in(boss, "upload-boss", "boss-password-1")
        cookie = "; ".join(f"{k}={v}" for k, v in boss.cookies.items())
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT", "scheme": "http",
                 "path": "/api/upload", "raw_path": b"/api/upload", "query_string": b"name=Cut%20Off%20001.cbz&kind=comic",
                 "root_path": "", "client": ("127.0.0.1", 1), "server": ("testserver", 80),
                 "headers": [(b"host", b"testserver"), (b"content-length", b"5000"), (b"cookie", cookie.encode()),
                             *((k.lower().encode(), v.encode()) for k, v in H.items())]}
        caplog.clear()
        with caplog.at_level(logging.INFO):
            asyncio.run(app(scope, receive, send))
    assert not [p for p in (libs / "Dump").rglob("*") if p.name.startswith((".rc-upload", "Cut Off"))]
    assert [r.levelname for r in caplog.records if "went away" in r.getMessage()] == ["INFO"]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
