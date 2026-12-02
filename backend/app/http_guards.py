"""0.74 (security hardening): ASGI layers that guard every request.

``BodyLimit``: a request body is at most ``LIMIT`` bytes (1 MB), refused with 413 by its Content-Length before
the app runs, and by the bytes actually received when it has none (chunked) or lies. A 30 MB JSON body to
``/api/auth/login`` was read and parsed before; so was one to ``PUT /kosync/syncs/progress`` before its 401. The routes
that legitimately take big bodies are listed in ``BIG_BODIES``: the file uploads stream to disk with their own checks
(``services/upload_guard``: largest-upload setting, free space; a backup upload: 2 GB), and the highlights import takes a
whole Kindle "My Clippings" text (``highlights.MAX_UPLOAD_CHARS`` characters)."""

from __future__ import annotations

import json
import re

LIMIT = 1024 * 1024
TOO_LARGE = "Request body too large"

# (method, path pattern, limit in bytes or None = the route checks the size itself while streaming to disk)
BIG_BODIES: list[tuple[str, re.Pattern[str], int | None]] = [
    ("PUT", re.compile(r"/api/upload"), None),  # Dump / library upload (api/manage.upload)
    ("PUT", re.compile(r"/api/series/[0-9]+/upload"), None),  # files dropped on a series (api/extras)
    ("PUT", re.compile(r"/api/comics/[0-9]+/book/upload"), None),  # a book's format or attachment (api/extras)
    ("PUT", re.compile(r"/api/comics/[0-9]+/replace"), None),  # a new version of a comic file (api/comics)
    ("PUT", re.compile(r"/api/admin/backups/upload"), None),  # a backup to restore from (api/admin, 2 GB)
    ("PUT", re.compile(r"/api/videos/[0-9]+/attachments/upload"), None),  # a file dropped on a course (api/videos)
    ("PUT", re.compile(r"/api/podcasts/[0-9]+/upload"), None),  # episodes dropped on a podcast (api/podcasts)
    ("PUT", re.compile(r"/api/own/(video|series|comic|article|watch_later)/[0-9]+/upload"), None),  # the user's files (api/own_files)
    ("POST", re.compile(r"/api/articles/capture"), 9 * 1024 * 1024),  # the page the bookmarklet's popup sends
    ("POST", re.compile(r"/api/highlights/import"), 100 * 1024 * 1024),  # 20 M characters of clippings as JSON
]


def limit_for(method: str, path: str) -> int | None:
    for big_method, pattern, limit in BIG_BODIES:
        if method == big_method and pattern.fullmatch(path):
            return limit
    return LIMIT


def _payload(path: str, limit: int) -> bytes:
    text = f"{TOO_LARGE} (at most {limit // (1024 * 1024)} MB)"
    if path.startswith("/kosync"):
        return json.dumps({"code": 2003, "message": text}).encode()
    return json.dumps({"detail": TOO_LARGE}).encode()


class BodyLimit:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = limit_for(scope["method"], scope["path"])
        if limit is None:
            return await self.app(scope, receive, send)
        declared = None
        for key, value in scope.get("headers") or []:
            if key == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = None
        if declared is not None and declared > limit:
            await _refuse(send, scope["path"], limit)
            return
        received, overflow, started = 0, False, False

        async def counted():
            nonlocal received, overflow
            if overflow:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # the app sees a client that went away (it stops reading); its answer is replaced by 413 below
                    overflow = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded(message):
            nonlocal started
            if overflow:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, guarded)
        except Exception:
            if not overflow:
                raise
        if overflow and not started:
            await _refuse(send, scope["path"], limit)


async def _refuse(send, path: str, limit: int) -> None:
    body = _payload(path, limit)
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


# --- security headers --------------------------------------------------------------------------------------

def _csp(script_hashes: list[str]) -> str:
    """The Content-Security-Policy of the app's pages, checked in a real browser over every screen (home, comic and
    PDF reader, EPUB reader, audiobook player incl. offline Blob audio, Dump, Admin). What is wider than 'self' and why:

    * script-src: the one inline script of index.html (theme before first paint) by its hash, nothing else inline.
    * style-src 'unsafe-inline': EPUB chapters (epub.js renders them in an about:blank iframe, which inherits this
      policy) carry their own style attributes and <style> elements, and epub.js injects its theme as <style>.
      The iframe never runs scripts (allowScriptedContent: false, sandbox without allow-scripts).
    * img-src https: data: blob:: ComicVine search results show the cover thumbnails ComicVine hosts; EPUB images
      and offline copies are blob:/data: URLs.
    * media-src / font-src blob: data:: audiobooks downloaded to the browser play from Blob URLs; EPUB fonts.
    """
    scripts = " ".join(["'self'", *(f"'sha256-{h}'" for h in script_hashes)])
    return "; ".join([
        "default-src 'self'",
        f"script-src {scripts}",
        "style-src 'self' 'unsafe-inline' blob:",
        "img-src 'self' data: blob: https:",
        "media-src 'self' blob:",
        "font-src 'self' data: blob:",
        "connect-src 'self'",
        "worker-src 'self'",
        "manifest-src 'self'",
        "frame-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'self'",
    ])


_INLINE_SCRIPT = re.compile(rb"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)
_csp_cache: tuple[float | None, str] | None = None


def page_csp() -> str:
    """The policy with the hashes of the inline scripts of the built index.html (read again when the file changes)."""
    import base64
    import hashlib

    from .config import get_config

    global _csp_cache
    index = get_config().static_dir / "index.html"
    try:
        stamp: float | None = index.stat().st_mtime
    except OSError:
        stamp = None
    if _csp_cache is not None and _csp_cache[0] == stamp:
        return _csp_cache[1]
    hashes: list[str] = []
    if stamp is not None:
        try:
            for body in _INLINE_SCRIPT.findall(index.read_bytes()):
                hashes.append(base64.b64encode(hashlib.sha256(body).digest()).decode())
        except OSError:
            pass
    _csp_cache = (stamp, _csp(hashes))
    return _csp_cache[1]


# documents a browser may render: the app's pages, but also a book file served as HTML or an SVG opened on its own,
# which then cannot run a script in the app's origin
_DOCUMENT_TYPES = (b"text/html", b"application/xhtml+xml", b"image/svg+xml")
_NO_CSP_PATHS = ("/api/docs",)  # the admin's Swagger page loads its scripts from a CDN (FastAPI's get_swagger_ui_html)


class SecurityHeaders:
    """``nosniff`` and Referrer-Policy on every response; on documents also the CSP and X-Frame-Options (the app
    frames nothing of its own but EPUB chapters in about:blank iframes, so 'self' framing is enough)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {k.lower() for k, _ in headers}
                extra = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"same-origin")]
                ctype = next((v for k, v in headers if k.lower() == b"content-type"), b"").lower()
                if ctype.startswith(_DOCUMENT_TYPES) and not path.startswith(_NO_CSP_PATHS):
                    extra += [(b"content-security-policy", page_csp().encode()), (b"x-frame-options", b"SAMEORIGIN")]
                headers += [(k, v) for k, v in extra if k not in present]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, with_headers)
