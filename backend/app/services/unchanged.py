"""Answers of the admin pages that count over every comic, kept while the database has not changed.

``/api/auth/status`` (asked with every page an admin opens) and Admin -> Updates (asks again by itself) read every comic
to count what is left to do: a noticeable part of a second in a large library, and nearly always the same numbers.

When is an answer old? As soon as anybody committed anything: SQLite counts that itself (``PRAGMA data_version`` differs
when another connection has written since it was last asked), and the connection asked here is one of its own that never
writes. So jobs, requests, plain SQL and a restored backup all count, whatever table they wrote, and no list of tables has
to be kept right. Besides, no answer is used for more than ``TTL`` seconds.

A handful of small answers of one database, all dropped with the first change; single process (``single_instance.py``).
"""

import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

TTL = 60.0
MAX = 20  # answers kept at once (the page can ask for descriptions under 1 to 100 words)

_lock = threading.Lock()
_engine: Engine | None = None  # the database of the kept answers
_watch: sqlite3.Connection | None = None  # its connection that only asks for the version
_version: int | None = None
_kept: dict[Any, tuple[float, Any]] = {}  # key -> (when it was made, the answer)


def forget() -> None:
    """Nothing is kept, the connection is closed."""
    global _engine, _watch, _version
    with _lock:
        _kept.clear()
        if _watch is not None:
            _watch.close()
        _engine = _watch = _version = None


def _now(engine: Engine) -> int:
    """The database's version, with ``_lock`` held; answers made before a change are gone after this."""
    global _engine, _watch, _version
    if _watch is None or _engine is not engine:
        if _watch is not None:
            _watch.close()
        _kept.clear()
        _engine, _version = engine, None
        _watch = sqlite3.connect(engine.url.database, check_same_thread=False, timeout=30)
    version = _watch.execute("PRAGMA data_version").fetchall()[0][0]  # all of it: an open cursor would hold a snapshot
    if version != _version:
        _kept.clear()
        _version = version
    return version


def _sees_more_or_less(db: Session) -> bool:
    """A session with writes of its own nobody else sees yet, or one that is shown some libraries only."""
    return ("library_scope" in db.info or bool(db.new or db.dirty or db.deleted)
            or db.connection().connection.dbapi_connection.in_transaction)


def answer(db: Session, key: Any, build: Callable[[Session], Any]) -> Any:
    """``build(session)``, or what it said the last time when nothing was written since. Not to be changed by the caller.
    It gets a session of its own, opened after the version was read: ``db`` may still see the database as it was before."""
    engine = db.get_bind()
    if not isinstance(engine, Engine) or engine.url.database in (None, "", ":memory:") or _sees_more_or_less(db):
        return build(db)
    with _lock:
        version = _now(engine)
        made, value = _kept.get(key, (None, None))
        if made is not None and time.monotonic() - made < TTL:
            return value
    with Session(bind=engine) as own:
        value = build(own)
    with _lock:
        if _engine is engine and _now(engine) == version:  # nothing was written meanwhile
            while len(_kept) >= MAX:
                del _kept[next(iter(_kept))]
            _kept[key] = (time.monotonic(), value)
    return value
