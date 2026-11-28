"""0.36: gzip for the app's text responses, and long caching for the built frontend's hashed files.

The main script of the SPA and lists like ``GET /api/series`` are hundreds of KB; without this nothing would
be compressed. ``TextGZip`` compresses only what is text and worth it: JSON, JavaScript, CSS, HTML
(``COMPRESSED``) of at least ``minimum_size`` bytes, for a client that accepts gzip. Never: images, comic files,
page and download streams (their types are not in the list), OPDS (``/opds``: e-reader clients and downloads),
range requests and partial answers (a reader resuming a download), HEAD requests, or an answer that already has a
``Content-Encoding``. Large bodies are compressed in a worker thread, so the event loop is not held.

Starlette's own ``GZipMiddleware`` works the other way round (everything except a list of types), which would
compress PDFs, EPUBs and comic archives streamed to the readers; hence this small one.
"""

from __future__ import annotations

import zlib

import anyio.to_thread
from starlette.datastructures import Headers, MutableHeaders
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COMPRESSED = frozenset({"application/json", "text/html", "text/css", "text/javascript", "application/javascript",
                        "application/manifest+json"})
SKIP_PREFIXES = ("/opds",)
THREAD_MINIMUM = 128 * 1024  # bytes: a bigger body is compressed in a worker thread
IMMUTABLE = "public, max-age=31536000, immutable"


class TextGZip:
    def __init__(self, app: ASGIApp, minimum_size: int = 1024, compresslevel: int = 6) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") == "HEAD" or scope["path"].startswith(SKIP_PREFIXES):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if "gzip" not in headers.get("accept-encoding", "").lower() or "range" in headers:
            await self.app(scope, receive, send)
            return
        await _Responder(self, send)(scope, receive)


class _Responder:
    def __init__(self, owner: TextGZip, send: Send) -> None:
        self.owner = owner
        self.send = send
        self.start: Message | None = None
        self.compress = False
        self.started_body = False
        self.compressor = None

    async def __call__(self, scope: Scope, receive: Receive) -> None:
        await self.owner.app(scope, receive, self.on_send)

    def _wanted(self, message: Message) -> bool:
        if message["status"] != 200:
            return False
        headers = Headers(raw=message.get("headers", []))
        if "content-encoding" in headers:
            return False
        media = headers.get("content-type", "").partition(";")[0].strip().lower()
        return media in COMPRESSED

    async def _deflate(self, body: bytes, final: bool) -> bytes:
        if self.compressor is None:
            self.compressor = zlib.compressobj(self.owner.compresslevel, zlib.DEFLATED, 16 + zlib.MAX_WBITS)

        def run() -> bytes:
            out = self.compressor.compress(body)
            return out + (self.compressor.flush() if final else b"")

        if len(body) >= THREAD_MINIMUM:
            return await anyio.to_thread.run_sync(run)
        return run()

    def _mark(self, length: int | None) -> None:
        headers = MutableHeaders(raw=self.start["headers"])
        headers["Content-Encoding"] = "gzip"
        headers.add_vary_header("Accept-Encoding")
        if length is None:
            if "content-length" in headers:
                del headers["Content-Length"]
        else:
            headers["Content-Length"] = str(length)
        etag = headers.get("etag")
        if etag and not etag.startswith("W/"):  # another representation of the same file: a weak validator
            headers["ETag"] = "W/" + etag

    async def on_send(self, message: Message) -> None:
        kind = message["type"]
        if kind == "http.response.start":
            self.start = message
            message.setdefault("headers", [])
            self.compress = self._wanted(message)
            if not self.compress:
                await self.send(message)
            return
        if not self.compress or kind != "http.response.body":
            if self.compress and self.start is not None and not self.started_body:
                self.started_body = True  # something else than a body (trailers, pathsend): sent as it is
                await self.send(self.start)
            await self.send(message)
            return
        body = message.get("body", b"")
        more = message.get("more_body", False)
        if not self.started_body:
            self.started_body = True
            if not more:
                if len(body) < self.owner.minimum_size:
                    await self.send(self.start)
                    await self.send(message)
                    return
                packed = await self._deflate(body, final=True)
                self._mark(len(packed))
                await self.send(self.start)
                await self.send({"type": "http.response.body", "body": packed, "more_body": False})
                return
            self._mark(None)  # streamed: the length is not known up front
            await self.send(self.start)
        packed = await self._deflate(body, final=not more)
        await self.send({"type": "http.response.body", "body": packed, "more_body": more})


class ImmutableAssets(StaticFiles):
    """The built frontend's ``/assets``: file names carry a content hash (Vite), so a browser may keep them for
    a year without asking again. ``index.html`` (which names them) and ``sw.js`` stay ``no-cache``."""

    async def get_response(self, path: str, scope: Scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = IMMUTABLE
        return response
