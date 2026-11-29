"""The one chokepoint that keeps in-place libraries untouched.

A library in the "in place" mode (``Library.mode``) is a folder the app only reads: nothing is created, renamed,
moved, rewritten or deleted anywhere under it - no sidecar, no ComicInfo.xml, no own notes, no subtitles, no
cover.jpg, no tidy-up, no trash, no empty-folder cleanup, no temp file. Everything the app keeps about such items lives
in the database and the data folder.

Every function that writes under the collection asks here first: ``writes_allowed(path)`` (a quiet "no", for writes
that are optional by design such as sidecars) or ``guard_write(path, cause)`` (raises ``WriteBlocked``, a
``PermissionError``, so the existing ``except OSError`` paths treat it as a failed write and no job crashes). The rule
holds whatever the settings say (``write_sidecars``, ``auto_disk_cleanup``, ``auto_tidy_folders``,
``write_comicinfo``): a setting decides what the app wants to write, this module where it may.

The roots are read from the database lazily and cached in the process; any change to a ``Library`` row (commit) or
a database restore drops the cache (``invalidate``), and the cache is read again at most every ``TTL`` seconds so
another process changing the libraries is seen too. Paths are compared as text on folder boundaries
(``/x/Comics`` is not inside ``/x/Comics2``), without touching the disk.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

TTL = 30.0  # seconds a loaded set of roots is trusted before it is read again
BLOCKED = "This library keeps its files in place: the app does not change anything in its folder"

_lock = threading.Lock()
_state: dict = {"at": 0.0, "roots": None}
_warned: set[str] = set()


class WriteBlocked(PermissionError):
    """A write under an in-place library was refused (the path and the cause are in the message)."""

    def __init__(self, path: str | Path, cause: str):
        super().__init__(13, BLOCKED, str(path))
        self.path, self.cause = str(path), cause

    def __str__(self) -> str:  # what an API answer shows: the plain reason (translated in the UI), no errno or path
        return BLOCKED


def _norm(path: str | Path) -> str:
    text = os.path.normpath(os.path.abspath(os.fspath(path)))
    return text.rstrip(os.sep) or os.sep


def invalidate() -> None:
    """The libraries changed (a commit touching a Library row, a restored backup, a test): read them again."""
    with _lock:
        _state.update(at=0.0, roots=None)


def _load() -> tuple[str, ...] | None:
    """The roots from the database; None when they could not be read (the caller keeps what it had)."""
    try:
        from sqlalchemy import select

        from ..db import SessionLocal
        from ..models import LIBRARY_IN_PLACE, Library

        with SessionLocal() as db:
            rows = db.execute(select(Library.path).where(Library.mode == LIBRARY_IN_PLACE)).all()
    except Exception as exc:  # noqa: BLE001 - no database yet (first start, a test without tables): nothing in place
        log.debug("In-place roots not read: %s", exc)
        return None
    return tuple(sorted({_norm(r[0]) for r in rows if r[0]}, key=len, reverse=True))


def roots() -> tuple[str, ...]:
    """The folders of the in-place libraries (normalised, longest first)."""
    now = time.monotonic()
    with _lock:
        cached = _state["roots"]
        if cached is not None and now - _state["at"] < TTL:
            return cached
    loaded = _load()
    with _lock:
        if loaded is None:  # never fail open: a failed read keeps the roots known so far (and is tried again)
            return cached if cached is not None else ()
        _state.update(at=now, roots=loaded)
    return loaded


def root_of(path: str | Path) -> str | None:
    """The in-place library folder that holds ``path`` (or is it), else None."""
    found = roots()
    if not found:
        return None
    text = _norm(path)
    for root in found:
        if text == root or text.startswith(root + os.sep) or root == os.sep:
            return root
    return None


def covers(path: str | Path) -> bool:
    """``path`` is an in-place library folder, inside one, or a folder that holds one (a write there could reach
    it: a recursive delete, a tidy-up of the parent, a library move of the parent)."""
    if root_of(path) is not None:
        return True
    text = _norm(path)
    return any(root.startswith(text + os.sep) for root in roots())


def writes_allowed(path: str | Path) -> bool:
    """May the app create, change or remove ``path``? False under an in-place library."""
    return root_of(path) is None


def note_blocked(path: str | Path, cause: str) -> None:
    """Logs a refused write at WARNING once per cause (then at DEBUG), so a long job does not flood the log."""
    if cause not in _warned:
        _warned.add(cause)
        log.warning("Not written (in-place library, files stay as they are): %s - %s", cause, path)
    else:
        log.debug("Not written (in-place library): %s - %s", cause, path)


def guard_write(path: str | Path, cause: str) -> None:
    """Raises WriteBlocked when ``path`` is under an in-place library (logged once per cause)."""
    if root_of(path) is not None:
        note_blocked(path, cause)
        raise WriteBlocked(path, cause)


def guard_tree(path: str | Path, cause: str) -> None:
    """Like ``guard_write`` for an operation on a whole folder (removing, moving or tidying it): also refused when an
    in-place library lies inside it."""
    if covers(path):
        note_blocked(path, cause)
        raise WriteBlocked(path, cause)


class InPlaceRefused(ValueError):
    """An action that would change files was asked for an item of an in-place library (API: 400 with the reason)."""


# the reasons the API gives (and the UI explains) for actions an in-place library does not have
NO_ADD = "An in-place library keeps its folder as it is: files cannot be added to it"
NO_MOVE = "An in-place library keeps its files where they are: they are not moved or renamed"
NO_REWRITE = "An in-place library keeps its files as they are: they are not rewritten, converted or replaced"


def refuse_in_place(library, reason: str = NO_MOVE) -> None:
    """Raises InPlaceRefused (logged once per reason) when ``library`` is in place."""
    if is_in_place(library):
        note_blocked(getattr(library, "path", ""), reason)
        raise InPlaceRefused(reason)


def is_in_place(library) -> bool:
    """A Library row (or anything with ``mode``) in the in-place mode."""
    from ..models import LIBRARY_IN_PLACE

    return getattr(library, "mode", None) == LIBRARY_IN_PLACE


def _after_commit(session) -> None:
    if session.info.pop("_libraries_changed", False):
        invalidate()


def _before_flush(session, _ctx, _instances) -> None:
    from ..models import Library

    for obj in (*session.new, *session.dirty, *session.deleted):
        if isinstance(obj, Library):
            session.info["_libraries_changed"] = True
            return


def install_listeners() -> None:
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    if not event.contains(Session, "after_commit", _after_commit):
        event.listen(Session, "before_flush", _before_flush)
        event.listen(Session, "after_commit", _after_commit)


install_listeners()
