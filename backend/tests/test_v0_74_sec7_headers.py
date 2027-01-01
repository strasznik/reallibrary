"""0.74, security hardening: nosniff and Referrer-Policy on every response, and on documents
a Content-Security-Policy (inline scripts of index.html allowed by hash only) and X-Frame-Options. The policy was
checked in a browser over the home page, comic/PDF/EPUB readers, the audiobook player (also offline Blob audio),
Dump and Admin with zero violations."""

import base64
import hashlib

from fastapi.testclient import TestClient

from app import http_guards
from app.config import get_config
from app.main import app


def test_api_answers_carry_nosniff_and_referrer_policy():
    with TestClient(app) as client:
        res = client.get("/api/health")
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["referrer-policy"] == "same-origin"
    assert "content-security-policy" not in res.headers  # JSON is no document


def test_documents_get_the_csp_with_the_hash_of_the_inline_script(tmp_path, monkeypatch):
    script = b'\n      var t = "dark"; document.documentElement.dataset.theme = t;\n    '
    (tmp_path / "index.html").write_bytes(b"<!doctype html><html><head><script>" + script
                                         + b'</script></head><body><script type="module" src="/assets/x.js"></script>'
                                         + b"</body></html>")
    monkeypatch.setattr(get_config(), "static_dir", tmp_path)
    http_guards._csp_cache = None
    try:
        policy = http_guards.page_csp()
    finally:
        http_guards._csp_cache = None
    digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
    assert f"script-src 'self' 'sha256-{digest}'" in policy
    assert "'unsafe-inline'" not in policy.split("script-src", 1)[1].split(";", 1)[0]
    for part in ("default-src 'self'", "object-src 'none'", "frame-ancestors 'self'", "base-uri 'self'"):
        assert part in policy
    with TestClient(app) as client:
        page = client.get("/some/app/page")  # the SPA answer (or the "not built" notice) is text/html or JSON
        if page.headers.get("content-type", "").startswith("text/html"):
            assert page.headers["x-frame-options"] == "SAMEORIGIN" and "content-security-policy" in page.headers


def test_an_address_no_file_can_have_gets_the_page_like_any_other(tmp_path, monkeypatch):
    from app import main

    (tmp_path / "index.html").write_text("<html>the app</html>")
    (tmp_path / "robots.txt").write_text("text")
    monkeypatch.setattr(main, "_static", tmp_path)
    with TestClient(main.app, raise_server_exceptions=False) as client:
        for address in ("/%00", "/series/%00", "/" + "a" * 300, "/some/app/page"):
            res = client.get(address)
            assert (res.status_code, res.text) == (200, "<html>the app</html>"), address[:20]
        assert client.get("/robots.txt").text == "text"
        assert client.get("/api/%00").status_code == 404


def test_the_middleware_adds_the_csp_to_every_document():
    import asyncio

    async def run(path, ctype):
        sent = []

        async def inner(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", ctype)]})
            await send({"type": "http.response.body", "body": b""})

        async def send(message):
            sent.append(message)

        await http_guards.SecurityHeaders(inner)({"type": "http", "path": path}, None, send)
        return dict(sent[0]["headers"])

    html = asyncio.run(run("/", b"text/html; charset=utf-8"))
    assert b"content-security-policy" in html and html[b"x-frame-options"] == b"SAMEORIGIN"
    svg = asyncio.run(run("/api/comics/1/file", b"image/svg+xml"))
    assert b"content-security-policy" in svg
    docs = asyncio.run(run("/api/docs", b"text/html"))
    assert b"content-security-policy" in docs and docs[b"x-content-type-options"] == b"nosniff"
