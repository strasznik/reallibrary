"""0.74, security hardening: a request-body limit of 1 MB everywhere except the routes that stream files to disk (a
huge JSON body to /api/auth/login or PUT /kosync/syncs/progress is refused before it is read and parsed)."""

import json

from fastapi.testclient import TestClient

from app import http_guards
from app.main import app
from tests.test_regressions_0_04 import H

BIG = 30 * 1024 * 1024


def test_a_huge_json_login_is_refused_before_it_is_parsed(monkeypatch):
    import app.api.auth as auth

    parsed = []
    monkeypatch.setattr(auth, "verify_password", lambda *a: parsed.append(1) or False)
    body = json.dumps({"username": "x" * 10, "password": "p" * BIG}).encode()
    with TestClient(app) as client:
        res = client.post("/api/auth/login", content=body, headers={**H, "Content-Type": "application/json"})
        assert res.status_code == 413 and res.json() == {"detail": http_guards.TOO_LARGE}
        res = client.put("/kosync/syncs/progress", content=body, headers={"Content-Type": "application/json"})
        assert res.status_code == 413 and res.json()["code"] == 2003
    assert not parsed


def test_a_body_without_content_length_is_counted():
    def chunks():
        for _ in range(3):
            yield b"x" * (600 * 1024)

    with TestClient(app) as client:
        res = client.post("/api/auth/login", content=chunks(), headers={**H, "Content-Type": "application/json"})
        assert res.status_code == 413
        # a normal small body is unaffected
        res = client.post("/api/auth/login", json={"username": "nobody-sec8", "password": "wrong-pass"}, headers=H)
        assert res.status_code == 401


def test_every_streaming_upload_route_is_exempt_and_nothing_else():
    import inspect

    from fastapi.routing import APIRoute

    from app.api import (admin, audiobooks, auth, books, comics, crosspoint, extras, kosync, library, manage,
                         now_reading, plans, reader, reading, videos)

    streaming = set()
    for module in (admin, audiobooks, auth, books, comics, crosspoint, extras, kosync, library, manage, now_reading,
                   plans, reader, reading, videos):
        for route in module.router.routes:
            if isinstance(route, APIRoute):
                source = inspect.getsource(route.endpoint)
                if "stream_to_file" in source or "receive(db, request" in source or "request.stream()" in source:
                    streaming |= {(m, route.path) for m in route.methods}
    assert streaming, "no upload route found"
    assert ("PUT", "/api/videos/{course_id}/attachments/upload") in streaming  # files dropped on a course
    for method, path in streaming:
        concrete = path.replace("{series_id}", "7").replace("{comic_id}", "7").replace("{course_id}", "7")
        assert http_guards.limit_for(method, concrete) is None, (method, path)
    assert http_guards.limit_for("POST", "/api/auth/login") == http_guards.LIMIT
    assert http_guards.limit_for("POST", "/api/upload") == http_guards.LIMIT  # only the method the route has
    assert http_guards.limit_for("PUT", "/api/upload/x") == http_guards.LIMIT


def test_a_big_upload_still_works(libs):  # noqa: F811
    """A 3 MB CBZ through PUT /api/upload (the Dump upload) passes the limit and lands in the Dump."""
    import io
    import zipfile
    from pathlib import Path

    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Library
    from tests.test_duplicates_bulk import _client
    from tests.test_trash_and_dump import make_cbz

    src = make_cbz(Path(libs).parent / "sec8-src" / "Sec8 Big 001.cbz", pages=3)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf, zipfile.ZipFile(src) as orig:
        for info in orig.infolist():
            zf.writestr(info, orig.read(info.filename))
        zf.writestr("zz-notes.txt", b"\x01" * (3 * 1024 * 1024))
    assert buf.tell() > 3 * 1024 * 1024
    client = _client(app, "sec8-admin", admin=True)
    res = client.put("/api/upload?name=Sec8%20Big%20001.cbz&kind=auto", content=buf.getvalue(),
                     headers={**H, "Content-Type": "application/octet-stream"})
    assert res.status_code == 200, res.text
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        assert any(f.name.startswith("Sec8 Big 001") for f in Path(dump.path).rglob("*.cbz"))


from tests.test_trash_and_dump import libs  # noqa: E402,F401 (fixture)
