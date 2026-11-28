"""Locks shared by the two job lanes (``jobs.py``) and the requests that move files.

``DUMP_LOCK`` makes an accept from the Dump (the ``dump_apply`` job, which runs on its own fast lane) and the work
that must never see it half done take turns:

* held for the whole job by ``dump_apply`` and by the jobs in ``jobs.DUMP_EXCLUSIVE`` (scans, which would find
  a moved file before the database knows it; a restore; the database cleanup's VACUUM);
* held per comic (``jobs.dump_guard`` / ``jobs.dump_write``) by jobs that write a comic waiting in the Dump
  (proposals, ComicVine matching, OCR, page indexing), so the row is re-read while no accept moves the file.
  Only for the short write: the slow part (reading the archive, OCR, ComicVine) runs without the lock and the
  write checks the file is still the same one at the same place (``jobs.FileStamp``), else drops the result
  (a long OCR per comic under the lock would answer the user's Dump edits with 409);
* held by ``replace.replace_file`` from its first database write to the final rename, so a conversion or a
  replace never picks the same new name in a library folder as an accept at the same moment.

Rule: take it before the session's first write, never while holding an uncommitted write. The holder may need
to write, and SQLite lets one writer at a time: waiting for the lock with a write open would leave both sides
waiting until SQLite's busy timeout gives up. Re-entrant, so a job holding it may call code that takes it again.

The user first: a request or a user's job (an accept, queued Dump edits) waiting for the lock is counted
(``acquire_for_owner``), and background work asking for it (``background_hold``, the start of a DUMP_EXCLUSIVE
job) lets it go first, so a job working through many Dump comics never keeps an edit waiting between two comics.
An user's Dump edit or trash that still cannot get the lock quickly (a scan holds it for the whole job) is not
refused: it is stored and applied by the ``dump_actions`` job on the fast lane once the Dump is free
(``services/dump_actions.py``).
"""

import contextvars
import threading
from collections.abc import Iterator
from contextlib import contextmanager

DUMP_LOCK = threading.RLock()

# 0.45: "Delete selected" on the Duplicates page and "Move to trash" of a large selection run on the fast
# lane, beside the main lane, instead of waiting behind a long scan or metadata job. FILES_LOCK keeps them off the
# files the main lane's file-changing jobs move, rewrite or delete (tidy-up, publisher merge, conversion, ComicInfo
# writes, unpacking, emptying the trash, a backup restore): those jobs hold it for the whole job, and so does a
# fast-lane trash job (``jobs.FILES_EXCLUSIVE``). A fast-lane trash job that finds it taken does not wait on the
# fast lane (accepts would wait behind it): it goes to the main lane's tier 1, as before 0.45. Order: FILES_LOCK
# before DUMP_LOCK, always.
FILES_LOCK = threading.RLock()

BEING_MOVED = "This file is being moved to the library."
DUMP_LOCK_WAIT = 10  # seconds a request waits for a job holding the Dump (an accept takes milliseconds)
OWNER_INLINE_WAIT = 2  # seconds a Dump edit / trash waits before it is queued instead (answered 202)
BACKGROUND_YIELD_MAX = 60  # seconds background work lets the user's waiting actions go first (never starves)

_owners = threading.Condition()
_owners_waiting = 0


def owners_waiting() -> int:
    return _owners_waiting


# 0.45: inside ``short_patience`` (a fast-lane trash job), once one timed wait for DUMP_LOCK gave up, the later
# timed waits of the same job do not wait: a full scan holds the Dump for the whole scan, and waiting 2-10 s for
# every Dump file of a large selection would keep the fast lane (and every accept) busy for minutes
_patience: contextvars.ContextVar[list | None] = contextvars.ContextVar("owner_patience", default=None)


@contextmanager
def short_patience() -> Iterator[None]:
    token = _patience.set([False])
    try:
        yield
    finally:
        _patience.reset(token)


def acquire_for_owner(timeout: float | None = None) -> bool:
    """DUMP_LOCK for a user's action: counted while it waits, so background work yields to it. timeout None:
    wait as long as it takes. Returns whether the lock was taken (release it as usual)."""
    global _owners_waiting
    latch = _patience.get()
    if timeout is not None and latch is not None and latch[0]:
        return DUMP_LOCK.acquire(blocking=False)  # the Dump was busy a moment ago in this job: no new wait
    with _owners:
        _owners_waiting += 1
    try:
        got = DUMP_LOCK.acquire() if timeout is None else DUMP_LOCK.acquire(timeout=timeout)
        if not got and latch is not None:
            latch[0] = True
        return got
    finally:
        with _owners:
            _owners_waiting -= 1
            _owners.notify_all()


def yield_to_owners() -> None:
    """Background work about to take DUMP_LOCK waits while a user's action waits for it (at most
    BACKGROUND_YIELD_MAX). Not when this thread holds the lock already (re-entry would only delay the user)."""
    if DUMP_LOCK._is_owned():  # noqa: SLF001 - RLock's own owner check
        return
    with _owners:
        _owners.wait_for(lambda: _owners_waiting == 0, timeout=BACKGROUND_YIELD_MAX)


@contextmanager
def background_hold() -> Iterator[None]:
    """DUMP_LOCK for a short write of background work, after any user action waiting for it."""
    yield_to_owners()
    with DUMP_LOCK:
        yield
DUMP_BUSY = "Another job is working on the Dump right now; try again in a moment."


FILES_BUSY = "Another job is moving files right now; the trash runs right after it."
# 0.46: a request that moves a file (restore from the trash, restore the original name, the editor's
# library move and "Move to Books", "Fix books outside Books") waits this long for FILES_LOCK, then answers 409
FILES_REQUEST_WAIT = 1.0
FILES_MOVING = "Another job is moving files right now; try again when it has finished."


class FilesBusy(RuntimeError):
    """0.45: a request found FILES_LOCK taken (a main-lane job moving files, e.g. a tidy-up): it does not move a
    library file now; the caller queues the work as a job instead."""


@contextmanager
def files_for_request(wait: float = FILES_REQUEST_WAIT) -> Iterator[None]:
    """0.46: FILES_LOCK around a request's file move (a main-lane job moving files, e.g. a tidy-up, holds
    it for the whole job; a fast-lane trash job too): at most ``wait`` seconds, else FilesBusy (the caller answers
    409). Taken before DUMP_LOCK, always; no write may be open."""
    if not FILES_LOCK.acquire(timeout=wait):
        raise FilesBusy(FILES_MOVING)
    try:
        yield
    finally:
        FILES_LOCK.release()


class DumpBusy(RuntimeError):
    """A request could not get DUMP_LOCK within DUMP_LOCK_WAIT (a scan or a long job holds it)."""


class BeingMoved(RuntimeError):
    """The Dump file was accepted (its job moves it) or already left the Dump."""
