"""Disk-access counter for the admin Diagnostics panel.

Every operation that touches the *library* disks (archive opened, comic extracted,
fingerprint or full hash read, sidecar written, archive rewritten, file moved) is
recorded in memory with the job that caused it. The reader cache on the SSD and the
database are not counted. The rule is "read and write as little as possible";
this panel shows whether the app keeps it.
"""

import threading
import time
from collections import Counter, deque
from contextvars import ContextVar, Token
from datetime import UTC, datetime

KINDS = ["archive_open", "extract", "quick_hash", "full_hash", "sidecar_write", "archive_write", "file_move",
         "file_read",  # file_read: a whole library file sent as it is (e.g. "Download to browser")
         "file_write", "file_delete", "audio_stream", "video_stream", "archive_member", "variant_read"]  # 0.70: a variant cover image read to build its thumbnail (was counted, never shown)

# Who is doing the I/O: a job type (set by the worker), "opds" (set by the middleware)
# or "web" for everything else (browser requests and the threads they start).
_source: ContextVar[str] = ContextVar("io_source", default="web")
_events: deque[tuple[float, str, str, int | None, int | None]] = deque(maxlen=200_000)
_lock = threading.Lock()
STARTED_AT = time.time()


def set_source(name: str) -> Token:
    return _source.set(name)


def reset_source(token: Token) -> None:
    _source.reset(token)


def record(kind: str, *, read: int | None = None, written: int | None = None) -> None:
    with _lock:
        _events.append((time.time(), kind, _source.get(), read, written))


def summary(hours: int = 24) -> dict:
    cutoff = time.time() - hours * 3600
    with _lock:
        events = [e for e in _events if e[0] >= cutoff]
    totals: Counter[str] = Counter()
    per_source: dict[str, Counter[str]] = {}
    volume = {}
    for _ts, kind, source, read, written in events:
        row = volume.setdefault(source, {"read": 0, "written": 0, "measured": 0})
        if read is not None or written is not None:
            row["measured"] += 1
            row["read"] += read or 0
            row["written"] += written or 0
        totals[kind] += 1
        per_source.setdefault(source, Counter())[kind] += 1
    rows = [
        {"source": source, **volume[source], "total": sum(counts.values()), "counts": {k: counts.get(k, 0) for k in KINDS}}
        for source, counts in per_source.items()
    ]
    rows.sort(key=lambda r: -r["total"])
    since = datetime.fromtimestamp(max(cutoff, STARTED_AT), UTC)
    return {
        "window_hours": hours,
        "since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kinds": KINDS,
        "totals": {k: totals.get(k, 0) for k in KINDS},
        "rows": rows,
    }
