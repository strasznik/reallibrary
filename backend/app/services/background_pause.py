"""0.51: "Pause background work for 1 h".

One click holds the background work for a while: the main lane's tier-3 jobs (what the scheduler and the follow-ups
queue: OCR, hashes, page sizes, previews, proposals, ...) and the automatic AI jobs (``jobs.BACKGROUND_AI_JOBS``).
The user's own requests (tier 1 and 2, the user's AI requests) and the fast lane (accepts, Dump edits, the trash
jobs) keep running. ``jobs.pausable`` decides per job; this module only keeps the time.

The end of the pause is stored in the setting ``PAUSED_UNTIL`` (epoch seconds), so a restart keeps it; a time in
the past is no pause at all (nothing to clear). Read from memory, re-read from the database at most every
``REREAD`` seconds (a restored backup brings its own value).

What a pause does to a job (``jobs.py``): a running tier-3 main-lane job steps aside at its next yield point
(``JobYielded``, same row, the items it had left), a background AI job stops between two items and queues itself
again, and the lanes hold queued background jobs (``jobs._hold``) until the pause is over (``jobs.release_held``,
every lane loop and the scheduler). Nothing is marked failed; nothing is dropped.
"""

import logging
import threading
import time
from datetime import datetime, timezone

log = logging.getLogger(__name__)

PAUSED_UNTIL = "_background_paused_until"  # setting: epoch seconds the pause lasts until (None / past: no pause)
DEFAULT_MINUTES = 60
MAX_MINUTES = 24 * 60  # a pause never reaches further than this from now (also when extended)
REREAD = 30.0  # seconds the remembered value is trusted before the database is asked again
RETRY = 5.0  # seconds before a failed read is tried again

_lock = threading.Lock()
_until: float | None = None
_read_at: float | None = None  # time.monotonic() of the last database read (None: never read)


def _load() -> float | None:
    from ..db import session_scope
    from ..settings_store import get_setting

    with session_scope() as db:
        value = get_setting(db, PAUSED_UNTIL)
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def forget() -> None:
    """Drops the remembered value: the next question reads the database (a start, a restored backup, tests)."""
    global _read_at
    with _lock:
        _read_at = None


def until(now: float | None = None) -> float | None:
    """The end of the running pause (epoch seconds), or None when there is none (never set, resumed, expired)."""
    global _until, _read_at
    now = time.time() if now is None else now
    with _lock:
        if _read_at is None or time.monotonic() - _read_at > REREAD:
            try:
                _until = _load()
                _read_at = time.monotonic()
            except Exception:  # noqa: BLE001 - a busy database: the value known so far (none at first), asked again soon
                log.warning("Could not read the background pause; asking again in %.0f s", RETRY)
                _read_at = time.monotonic() - REREAD + RETRY
        value = _until
    return value if value is not None and value > now else None


def active(now: float | None = None) -> bool:
    return until(now) is not None


def _store(value: float | None) -> None:
    global _until, _read_at
    from ..db import session_scope
    from ..settings_store import set_setting

    with session_scope() as db:
        set_setting(db, PAUSED_UNTIL, value)
    with _lock:
        _until, _read_at = value, time.monotonic()


def pause(minutes: int = DEFAULT_MINUTES, *, extend: bool = False, now: float | None = None) -> float:
    """Starts a pause of ``minutes`` from now; ``extend``: adds them to a running pause instead. Capped at
    ``MAX_MINUTES`` from now. Returns the end."""
    now = time.time() if now is None else now
    minutes = max(1, min(int(minutes), MAX_MINUTES))
    start = until(now) if extend else None
    end = min((start or now) + minutes * 60, now + MAX_MINUTES * 60)
    _store(end)
    return end


def resume() -> None:
    """Ends the pause now (the lanes hand the held jobs back at their next look, ``jobs.release_held``)."""
    _store(None)


def status(now: float | None = None) -> dict:
    """For the jobs dock: whether background work is paused, until when (UTC ISO) and the seconds left."""
    now = time.time() if now is None else now
    end = until(now)
    return {"paused": end is not None,
            "until": datetime.fromtimestamp(end, timezone.utc).isoformat().replace("+00:00", "Z") if end else None,
            "seconds_left": int(end - now) if end else 0,
            "server_now": datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z"),
            "default_minutes": DEFAULT_MINUTES, "max_minutes": MAX_MINUTES}
