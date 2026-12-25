"""0.36: the Home page kept between requests, per user.

``GET /api/home`` builds seven shelves; "Series to finish" alone reads every listed comic of the libraries and maps
the coverage of every series (a large library: a noticeable part of a second even with summary columns only, more before 0.36). The
page is opened often and changes rarely, so the finished answer is kept per user until something it reads changes.

When is it stale? Everything the shelves read is a row of ``comics``, ``series``, ``libraries``, ``read_progress``,
``tags``/``comic_tags``, ``publishers``, ``own_places`` (which cards tell of notes) or ``settings``
(``track_new_volumes``; 0.46: never a "_"-prefixed internal one, ``internal_setting``). A session event (below) bumps
``_version`` whenever such a row is written through the ORM: a flush of a new, changed or deleted object (a
``Comic`` unless only bookkeeping fields changed: hashes, page lists, previews, cover sizes), a bulk
``update()``/``delete()``/``insert()`` and a text statement naming one of those tables; and once more when that
session commits or rolls back, so a page computed between the flush and the commit is dropped too. Read progress
is per user but any user's write bumps the one counter: simpler, and a page is cheap enough to rebuild.

Safety nets for a write that bypasses the ORM: a page is used for at most ``TTL`` seconds, only on the day it was
made (new manga volumes turn "released" by date) and only while a cheap fingerprint (counts and newest ids of
comics and series, the user's progress count and newest change, the switched-on libraries) is the one it was made
with. Whose page it is belongs to it too: the libraries open to a limited user (``library_access``, read anew with every
request) and whether the user is an administrator (their cards tell of notes). One page per user, some 100 KB.

Single process, as ``dump_cache`` (``single_instance.py``): a module-level dict under a ``threading.Lock``.
A session with relevant changes not committed yet builds the page on its own and stores nothing.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import date
from collections.abc import Callable
from typing import Any

from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from .. import library_access
from ..models import Comic, Library, OwnPlace, Publisher, ReadProgress, Series, Setting, Tag, User

log = logging.getLogger(__name__)

TTL = 300.0  # seconds a page is used at most, whatever the events say
FLAG = "home_cache_changed"  # Session.info: this session wrote something Home reads, not committed yet
TABLES = {"comics", "series", "libraries", "read_progress", "tags", "comic_tags", "publishers", "own_places",
          "settings"}
WHOLE_ROW = (Series, Library, ReadProgress, Tag, Publisher, OwnPlace, Setting)
# fields of a comic no shelf shows or filters on: background jobs write them often (hashes, previews, cover sizes)
COMIC_IGNORED = frozenset({"ko_hash", "quick_hash", "full_hash", "content_hash", "content_extras_json",
                           "pages_json", "cover_hash", "cover_width", "cover_height", "preview_json",
                           "meta_checked_at", "updated_at", "isbn_checked", "unpack_status", "unpack_note",
                           "collected_raw", "companion_mtime", "read_reason", "read_failed_at", "read_tried_at",
                           "read_stamp", "read_where", "read_message", "damaged_pages",
                           "authors_dirty"})  # 0.56: author links to redo (book_authors.sync)
_TEXT_WRITE = re.compile(r"\b(insert|update|delete|replace)\b[^;]*\b(" + "|".join(sorted(TABLES)) + r")\b", re.IGNORECASE)

_lock = threading.Lock()
_version = 0
_pages: dict[int, _Entry] = {}
stats = {"hits": 0, "misses": 0}  # for tests and the measure script


@dataclass
class _Entry:
    value: Any
    version: int
    fingerprint: tuple
    made: float
    day: str
    bind: int


def invalidate(reason: str = "") -> None:
    """Drops every kept page: the next ``GET /home`` builds it again."""
    global _version
    with _lock:
        _version += 1
        _pages.clear()
    if reason:
        log.debug("Home cache dropped: %s", reason)


def version() -> int:
    return _version


def _fingerprint(db: Session, user: User) -> tuple:
    rows = (
        db.execute(select(func.count(Comic.id), func.max(Comic.id), func.sum(Comic.missing),
                          func.sum(Comic.trashed))).one(),
        db.execute(select(func.count(Series.id), func.max(Series.id))).one(),
        db.execute(select(func.count(), func.max(ReadProgress.updated_at))
                   .where(ReadProgress.user_id == user.id)).one(),
        db.execute(select(func.count(Library.id), func.sum(Library.enabled))).one(),
    )
    return (user.is_admin, library_access.open_libraries(db), *(tuple(r) for r in rows))


def _has_own_changes(db: Session) -> bool:
    if db.info.get(FLAG):
        return True
    return any(_relevant(obj, new=obj in db.new) for obj in [*db.new, *db.dirty, *db.deleted])


def get(db: Session, user: User, build: Callable[[Session], Any]) -> Any:
    """The user's Home page: the kept one when nothing changed since it was made, else ``build(session)`` (and
    kept). The page is built in a session of its own (with the rules of ``db``), opened after the version was read: the
    request's session may hold a read transaction older than that version (SQLite WAL keeps the snapshot of its first
    read)."""
    if _has_own_changes(db):
        return build(db)  # this session's own writes are not visible elsewhere yet: as before, nothing kept
    bind = db.get_bind()
    with _lock:
        current, seen = _version, _pages.get(user.id)
    today = date.today().isoformat()
    with library_access.with_rules_of(db, Session(bind=bind)) as own:
        fingerprint = _fingerprint(own, user)
        if (seen is not None and seen.version == current and seen.bind == id(bind) and seen.day == today
                and time.monotonic() - seen.made < TTL and seen.fingerprint == fingerprint):
            stats["hits"] += 1
            return seen.value
        stats["misses"] += 1
        value = build(own)  # the same read transaction as the fingerprint
        own.rollback()
    with _lock:
        if _version == current:  # nothing was written meanwhile: keep it
            _pages[user.id] = _Entry(value, current, fingerprint, time.monotonic(), today, id(bind))
    return value


# --- what makes a page stale ------------------------------------------------------------------------------------

def internal_setting(obj) -> bool:
    """0.46: a "_"-prefixed setting is the app's own bookkeeping (``_cv_requests`` on every ComicVine request, job
    markers, pauses): no shelf reads one, so writing it never drops the Home page."""
    return isinstance(obj, Setting) and (obj.key or "").startswith("_")


def _relevant(obj, *, new: bool = False) -> bool:
    if internal_setting(obj):
        return False
    if isinstance(obj, WHOLE_ROW):
        return True
    if isinstance(obj, Comic):
        if new:
            return True
        state = inspect(obj)
        if state.deleted or state.was_deleted:
            return True
        return any(attr.key not in COMIC_IGNORED and attr.history.has_changes() for attr in state.attrs)
    return False


def _mark(session: Session) -> None:
    session.info[FLAG] = True
    invalidate()


def _before_flush(session, _context, _instances) -> None:
    if any(_relevant(o, new=True) for o in session.new) or any(_relevant(o) for o in session.dirty) \
            or any(isinstance(o, (Comic, *WHOLE_ROW)) and not internal_setting(o) for o in session.deleted):
        _mark(session)


def _on_execute(state) -> None:
    statement = state.statement
    if state.is_update or state.is_delete or state.is_insert:
        table = getattr(statement, "table", None)
        if getattr(table, "name", None) in TABLES:
            _mark(state.session)
    elif isinstance(statement, TextClause) and _TEXT_WRITE.search(statement.text):
        _mark(state.session)


def _settled(session, *_args) -> None:
    if session.info.pop(FLAG, False):
        invalidate()


event.listen(Session, "before_flush", _before_flush)
event.listen(Session, "do_orm_execute", _on_execute)
event.listen(Session, "after_commit", _settled)
event.listen(Session, "after_rollback", _settled)
event.listen(Session, "after_soft_rollback", _settled)
