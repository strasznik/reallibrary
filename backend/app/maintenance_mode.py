"""Single-process admission gate. Hold no locks while a request or job runs."""
import threading
from collections import Counter

from starlette.responses import JSONResponse

_lock = threading.Lock()
_paused = False
_active = Counter()


def status(enabled: bool | None = None) -> dict:
    global _paused
    with _lock:
        if enabled is not None:
            _paused = enabled
        return {"enabled": _paused, "ready": _paused and not _active, "active": dict(_active)}


def paused() -> bool:
    with _lock:
        return _paused


def enter(kind: str) -> bool:
    with _lock:
        if _paused:
            return False
        _active[kind] += 1
        return True


def leave(kind: str) -> None:
    with _lock:
        _active[kind] -= 1
        if not _active[kind]:
            del _active[kind]


class Gate:
    """Hold admission through the last response byte, including streamed uploads and downloads."""
    controls = {"/api/health", "/api/admin/maintenance", "/api/auth/status",
                "/api/auth/login", "/api/auth/logout", "/api/auth/me"}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (scope["type"] != "http" or path in self.controls or
                (scope["method"] in ("GET", "HEAD") and
                 not path.startswith(("/api/", "/opds", "/mcp", "/sync", "/kosync", "/now-reading", "/crosspoint")))):
            return await self.app(scope, receive, send)
        if not enter("requests"):
            response = JSONResponse({"detail": "Maintenance in progress"}, status_code=503,
                                    headers={"Retry-After": "30", "Cache-Control": "no-store"})
            return await response(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            leave("requests")
