"""0.36 (A5): JSON, JS, CSS and HTML are gzipped (from 1 KB), nothing else is: images, comic files, page and
download streams, OPDS, range requests. The built frontend's hashed /assets are cached for a year; index.html and
sw.js stay no-cache."""

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from app.compression import IMMUTABLE, ImmutableAssets, TextGZip

BIG = {"items": [{"id": i, "name": f"Series {i}"} for i in range(400)]}


def _app(tmp_path) -> FastAPI:
    app = FastAPI()
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index-abc123.js").write_text("console.log('x');\n" * 2000)
    (assets / "logo-abc123.png").write_bytes(b"\x89PNG" + b"\0" * 5000)
    (tmp_path / "book.epub").write_bytes(b"PK" + b"a" * 50_000)

    @app.get("/api/big")
    def big():
        return BIG

    @app.get("/api/small")
    def small():
        return {"ok": True}

    @app.get("/api/page")
    def page():
        return Response(b"\xff\xd8" + b"\0" * 50_000, media_type="image/jpeg")

    @app.get("/api/file")
    def file():
        return FileResponse(tmp_path / "book.epub", media_type="application/epub+zip")

    @app.get("/api/stream")
    def stream():
        return StreamingResponse((b'{"a": "' + b"x" * 70_000 + b'"}' for _ in range(1)), media_type="application/json")

    @app.get("/opds/feed")
    def feed():
        return Response("<feed>" + "<entry/>" * 1000 + "</feed>", media_type="application/json")

    @app.get("/api/error")
    def error():
        return JSONResponse({"detail": "x" * 5000}, status_code=404)

    app.mount("/assets", ImmutableAssets(directory=assets), name="assets")
    app.add_middleware(TextGZip, minimum_size=1024)
    return app


def test_text_is_gzipped_and_reads_the_same(tmp_path):
    client = TestClient(_app(tmp_path))
    res = client.get("/api/big")
    assert res.headers["content-encoding"] == "gzip" and "Accept-Encoding" in res.headers["vary"]
    assert res.json() == BIG  # httpx inflates it
    assert int(res.headers["content-length"]) < len(res.content)
    js = client.get("/assets/index-abc123.js")
    assert js.headers["content-encoding"] == "gzip" and js.text.startswith("console.log")
    assert js.headers["etag"].startswith("W/")
    streamed = client.get("/api/stream")
    assert streamed.headers["content-encoding"] == "gzip" and len(streamed.json()["a"]) == 70_000


def test_not_compressed(tmp_path):
    client = TestClient(_app(tmp_path))
    assert "content-encoding" not in client.get("/api/small").headers  # below 1 KB
    assert "content-encoding" not in client.get("/api/page").headers  # an image
    f = client.get("/api/file")
    assert "content-encoding" not in f.headers and len(f.content) == 50_002  # a download keeps its length
    ranged = client.get("/api/file", headers={"Range": "bytes=0-99"})
    assert ranged.status_code == 206 and "content-encoding" not in ranged.headers and len(ranged.content) == 100
    assert "content-encoding" not in client.get("/opds/feed").headers
    assert "content-encoding" not in client.get("/api/error").headers  # only 200 answers
    assert "content-encoding" not in client.get("/api/big", headers={"Accept-Encoding": "identity"}).headers
    assert "content-encoding" not in client.head("/assets/index-abc123.js").headers


def test_assets_cached_for_a_year(tmp_path):
    client = TestClient(_app(tmp_path))
    first = client.get("/assets/logo-abc123.png")
    assert first.headers["cache-control"] == IMMUTABLE
    again = client.get("/assets/logo-abc123.png", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"] == IMMUTABLE
    missing = client.get("/assets/nope-123.js")
    assert missing.status_code == 404 and "cache-control" not in missing.headers


def test_app_index_and_service_worker_stay_no_cache(tmp_path, monkeypatch):
    from app import main

    (tmp_path / "index.html").write_text("<html>" + "x" * 3000 + "</html>")
    (tmp_path / "sw.js").write_text("self.addEventListener('fetch', () => {});")
    monkeypatch.setattr(main, "_static", tmp_path)
    client = TestClient(main.app)
    index = client.get("/library/1")
    assert index.headers["cache-control"] == "no-cache" and index.headers["content-encoding"] == "gzip"
    assert index.text.startswith("<html>")
    assert client.get("/sw.js").headers["cache-control"] == "no-cache"
    health = client.get("/api/health")
    assert health.json()["status"] == "ok"
