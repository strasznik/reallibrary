"""Application log: an in-memory ring buffer for the admin panel plus a rotating file
in ``<data>/logs`` that can be downloaded."""

import logging
import re
import threading
from collections import deque
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import unquote

from .config import get_config

_BUFFER: deque[dict] = deque(maxlen=2000)
_LOCK = threading.Lock()
_installed = False


# secrets that travel in URLs: the ComicVine key (query string of every ComicVine request) and OPDS keys in the
# key-in-URL mount (/opds/key/<key>/..., and "/odps/", a spelling the app accepts); logs are shown in Diagnostics,
# downloaded and attached to bug reports
_SECRETS = (re.compile(r"(api_key=)[^&\s\"']+", re.IGNORECASE), re.compile(r"(/o(?:pds|dps)/key/)[^/\s\"'?]+"),
            re.compile(r"([?&]key=)[^&\s\"']+"),  # device keys in an address (/api/now-reading?key=, /opds?key=)
            re.compile(r"(/api/listen/)[^/\s\"'?]+"),  # 0.74: signed audiobook stream addresses (30 days)
            re.compile(r"(/api/(?:watch|vfile)/)[^/\s\"'?]+"),  # the video courses' signed addresses
            re.compile(r"(/api/pcast/)[^/\s\"'?]+"),  # the podcasts' signed addresses (external players)
            re.compile(r"(/api/aorig/)[^/\s\"'?]+"),  # a saved article's original, shown in a sandboxed tab
            re.compile(r"(/api/wlater/)[^/\s\"'?]+"))  # a Watch later video's signed address (external players)


def _mask(text: str) -> str:
    for rx in _SECRETS:
        text = rx.sub(r"\1***", text)
    return text


def redact(text: str) -> str:
    text = _mask(text)
    if "%" in text:
        # uvicorn's access log shows the request target as the client sent it (raw, since 0.55), while the router
        # matches the decoded path: "/opds%2Fkey/<key>/" reaches the key mount. When only the decoded form shows a
        # secret, log the decoded form with the secret masked.
        decoded = unquote(text)
        masked = _mask(decoded)
        if masked != decoded:
            return masked
    return text


def _redact_arg(value: object) -> object:
    """A log argument with its secrets masked; an exception whose text holds one (a failed request names its address)
    becomes that text, everything else stays the object it is (a format may need it: ``%d``)."""
    if isinstance(value, BaseException):
        text = str(value)
        masked = redact(text)
        return value if masked == text else masked
    return redact(value) if isinstance(value, str) else value


def _traceback(record: logging.LogRecord) -> str:
    """The record's traceback, masked line by line."""
    text = record.exc_text or logging.Formatter().formatException(record.exc_info)
    return "\n".join(redact(line) for line in text.split("\n"))


class RedactFilter(logging.Filter):
    """Masks secrets in a record's message, arguments and traceback (in place, so formatters that unpack the arguments,
    like uvicorn's access log, keep working; every formatter takes the traceback from ``exc_text`` when it is set)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact(record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(_redact_arg(a) for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: _redact_arg(v) for k, v in record.args.items()}
            if record.exc_info and record.exc_info[0] is not None:
                record.exc_text = _traceback(record)
        except Exception:  # noqa: BLE001 - logging must never raise
            pass
        return True


class _BufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = {
                "time": datetime.fromtimestamp(record.created).isoformat(timespec="seconds"),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage()[:4000],
            }
            if record.exc_info:
                entry["message"] += "\n" + _traceback(record)[-4000:]
            with _LOCK:
                _BUFFER.append(entry)
        except Exception:  # noqa: BLE001 - logging must never raise
            pass


class _FailedRequests(logging.Handler):
    """0.90: a request uvicorn answered with a server error (5xx), or a client error other than 401/404, as one line
    in the log file (``target``): method, path without its query string (keys travel there; the path is redacted
    too) and status. uvicorn's access log itself stays on the console."""

    def __init__(self, target: logging.Handler):
        super().__init__()
        self.target = target

    def emit(self, record: logging.LogRecord) -> None:
        try:
            args = record.args
            if not (isinstance(args, tuple) and len(args) == 5):  # uvicorn: client, method, path, version, status
                return
            status = int(args[4])
            if status < 400 or status in (401, 404):
                return
            path = redact(str(args[2]).split("?", 1)[0].split("#", 1)[0])
            line = logging.LogRecord("app.http", logging.WARNING if status >= 500 else logging.INFO, record.pathname,
                                     record.lineno, "%s %s answered %d", (str(args[1]), path, status), None)
            line.created, line.msecs = record.created, record.msecs
            self.target.handle(line)
        except Exception:  # noqa: BLE001 - logging must never raise
            pass


def _reaches_root(logger: logging.Logger) -> bool:
    """A record of ``logger`` gets to the root logger's handlers (no logger on the way stops it)."""
    node: logging.Logger | None = logger
    while node is not None and node is not logging.getLogger():
        if not node.propagate:
            return False
        node = node.parent  # type: ignore[assignment]
    return True


def log_file() -> Path:
    return get_config().data_dir / "logs" / "reallibrary.log"


def install(level: str) -> None:
    global _installed
    if _installed:
        return
    _installed = True
    root = logging.getLogger()
    root.setLevel(level.upper())
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not any(isinstance(h, logging.StreamHandler) for h in root.handlers):
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)
    buffer = _BufferHandler()
    root.addHandler(buffer)
    file_handler: logging.Handler | None = None
    try:
        log_file().parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(log_file(), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except OSError as exc:
        root.warning("File logging disabled: %s", exc)
    # uvicorn's logger does not propagate to root; "uvicorn.error" propagates to it
    # (the access log stays on the console only)
    logging.getLogger("uvicorn").addHandler(buffer)
    redacting = RedactFilter()
    for handler in root.handlers:
        handler.addFilter(redacting)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):  # the access log: "GET /opds/key/<key>/..."
        logging.getLogger(name).addFilter(redacting)
    if file_handler is not None:
        # 0.90: uvicorn's errors (the traceback of a failed request, "Exception in ASGI application") reached
        # only the console and the in-memory buffer: its "uvicorn" logger does not propagate to root
        error_log = logging.getLogger("uvicorn.error")
        if not _reaches_root(error_log) and file_handler not in error_log.handlers:
            error_log.addHandler(file_handler)
        failed = _FailedRequests(file_handler)
        failed.addFilter(redacting)
        logging.getLogger("uvicorn.access").addHandler(failed)
    # httpx logs every request URL at INFO, the ComicVine key included: only its warnings are of interest
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # watchfiles logs "N changes detected" at INFO for every raw batch (thousands of lines a day, many times the
    # app's own watcher lines); the app's watcher logs what it does with them
    logging.getLogger("watchfiles").setLevel(logging.WARNING)


LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


def recent(min_level: str = "INFO", query: str = "", limit: int = 300) -> list[dict]:
    threshold = LEVELS.get(min_level.upper(), 20)
    q = query.lower().strip()
    with _LOCK:
        items = list(_BUFFER)
    out = [e for e in items if LEVELS.get(e["level"], 0) >= threshold and (not q or q in e["message"].lower()
                                                                             or q in e["logger"].lower())]
    return out[-limit:][::-1]
