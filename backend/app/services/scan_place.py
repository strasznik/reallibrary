"""Where the running scan is, so that a scan that kills the server is not started again for ever.

A file that makes the reader take all the memory ends the process at once (the kernel, a container limit): nothing is
written to the database, the job is still "running" at the next start and starts again (``jobs.AUTO_RESUME``), and so
on in a circle. So the scan (and ``scan_paths``, the watcher's) keeps its place in a small file of the data folder
(``at``: the library and the file being read; not in the database, whose write lock a long scan must not take per
file), which only an end of the process leaves behind: the scan itself removes it, and so does an orderly stop of the
app (``clear``).

``killed`` (the start of the app, for a scan that was running) counts how often in a row it ended at the same place.
After ``KILLS`` times the scan is not queued again by itself: the job is failed, Diagnostics names the place, and
automatic scans leave that library out (``left_out``). A scan somebody asks for always runs; the record goes when the
library is scanned to its end (``passed``)."""

from __future__ import annotations

import json
import logging
import re
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.orm import Session

from .. import settings_store
from ..config import get_config
from ..models import Library

log = logging.getLogger(__name__)

KILLS = 2  # so many ends in a row at one place are no accident
KILLED = "_scan_killed"  # setting: {"library_id", "library", "at", "times"}
_COUNT = re.compile(r"\s*\(\d+/\d+\)$")  # "(3/120)" after a file's name in the progress text: another run counts anew


def _file() -> Path:
    return get_config().data_dir / "scan-place.json"


def at(library: Library, what: str = "") -> None:
    """A scan is in this library now, at ``what`` ("<library>: <file> (3/120)", its progress text; "" = listing the
    folders)."""
    try:
        _file().write_text(json.dumps({"library_id": library.id, "library": library.name, "at": _COUNT.sub("", what)},
                                      ensure_ascii=False), encoding="utf-8")
    except OSError as exc:  # a full data disk: the scan goes on, only this safeguard is missing
        log.debug("Scan place not written: %s", exc)


def clear() -> None:
    try:
        _file().unlink(missing_ok=True)
    except OSError as exc:
        log.debug("Scan place not removed: %s", exc)


@contextmanager
def kept():
    """Around a scan: its place stays behind only when the process ends in the middle of it."""
    try:
        yield
    finally:
        clear()


def killed(db: Session) -> dict | None:
    """The process ended while a scan was running. Counts it and returns the record when the scan must not start again
    by itself. The caller commits."""
    try:
        place = json.loads(_file().read_text(encoding="utf-8"))
        place = {k: place[k] for k in ("library_id", "library", "at")}
    except (OSError, ValueError, KeyError, TypeError):
        return None  # an orderly stop, or an older version
    before = settings_store.get_setting(db, KILLED) or {}
    same = all(before.get(k) == v for k, v in place.items())
    record = {**place, "times": before.get("times", 1) + 1 if same else 1}
    settings_store.set_setting(db, KILLED, record)
    clear()
    return record if record["times"] >= KILLS else None


def stuck(db: Session) -> dict | None:
    """The place where scans ended the server again and again, else None."""
    record = settings_store.get_setting(db, KILLED)
    return record if record and record.get("times", 0) >= KILLS else None


def left_out(db: Session, library_id: int) -> bool:
    """An automatic scan does not look into this library."""
    record = stuck(db)
    return record is not None and record["library_id"] == library_id


def passed(db: Session, library_id: int) -> None:
    """The library was scanned to its end. The caller commits."""
    record = settings_store.get_setting(db, KILLED)
    if record and record.get("library_id") == library_id:
        settings_store.set_setting(db, KILLED, None)
