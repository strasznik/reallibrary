"""Audit trail of file moves: one INFO line in the application log (reallibrary.log, Diagnostics) per file the
app trashes, restores, deletes for good, replaces or accepts from the Dump, with the comic id, the file name,
where it was, where it went and who asked.

Who: ``actor`` names the user of a request or the job (and the user who queued it) for the code that runs
inside; it is per thread (a request runs in one worker thread, a job in its lane's thread).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("app.audit")
_local = threading.local()


def current_actor() -> str:
    return getattr(_local, "actor", None) or "system"


@contextmanager
def actor(name: str | None) -> Iterator[None]:
    previous = getattr(_local, "actor", None)
    _local.actor = name or previous
    try:
        yield
    finally:
        _local.actor = previous


def record(action: str, comic_id: int | None, file_name: str | None, src: str | Path | None,
           dest: str | Path | None, **extra) -> None:
    """One line per file: ``FILE <action> comic=<id> name="..." from="..." to="..." by=<who>``."""
    try:
        more = "".join(f" {k}={v!r}" if isinstance(v, str) else f" {k}={v}" for k, v in extra.items())
        log.info('FILE %s comic=%s name="%s" from="%s" to="%s" by=%s%s', action, comic_id if comic_id else "-",
                 file_name or "", src or "", dest or "", current_actor(), more)
    except Exception:  # noqa: BLE001 - logging must never break a move
        pass
