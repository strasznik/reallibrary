"""How an in-place library notices changes made outside the app.

Managed libraries keep what they always had: the watcher (inotify, or polling when the admin forces it) and the
manual "Scan for changes". An in-place library chooses per library (``Library.change_detection``):

* ``auto`` (the default): events where the file system delivers them, else the scheduled check. The file system
  type comes from ``/proc/mounts`` (the longest mount point above the folder): network shares (NFS, SMB/CIFS, sshfs,
  ...) and FUSE mounts deliver no inotify events for changes made by other machines, and an unknown type counts as
  "no events" too. Nothing is ever written into the folder to probe it (the app writes nothing there).
* ``events``: the watcher, as for managed libraries (needs watching on and not forced to polling).
* ``scheduled``: a light stat-only check (a directory listing with sizes and dates; contents are read only for a
  new or changed file, as every scan does) every ``in_place_check_hours`` hours (default 6) and once at night.
* ``manual``: only the "Scan now" button.

The scheduled check is the one periodic library walk the app makes (a deliberate exception to the disk-access
budget, docs/DEVELOPMENT.md): only for in-place libraries whose file system gives no events, or whose admin chose it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import Library, utcnow

AUTO, EVENTS, SCHEDULED, MANUAL = "auto", "events", "scheduled", "manual"
NIGHT_HOUR = 3  # the nightly check (like jobs.HELD_FOLLOW_UP_HOUR)
# local file systems whose changes reach inotify (also changes made by another container on the same host)
EVENT_FS = frozenset({"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "jfs", "reiserfs", "bcachefs", "tmpfs",
                      "overlay", "vfat", "exfat", "ntfs3", "hfsplus", "nilfs2", "ramfs"})


def fstype_of(path: str | Path) -> str:
    from .setup import mount_of, read_mounts

    try:
        return (mount_of(path, read_mounts()).get("fstype") or "").lower()
    except OSError:
        return ""


def auto_method(path: str | Path) -> tuple[str, str, str]:
    """(method, reason code, file system type) the ``auto`` setting picks for a folder."""
    from .setup import is_network

    fs = fstype_of(path)
    if fs and is_network(fs):
        return SCHEDULED, "network", fs
    if fs == "fuse" or fs.startswith("fuse.") or fs == "fuseblk":
        return SCHEDULED, "fuse", fs
    if fs in EVENT_FS:
        return EVENTS, "local", fs
    return SCHEDULED, "unknown", fs


def _settings() -> dict:
    from ..db import session_scope

    with session_scope() as db:
        return settings_store.all_settings(db)


def _watching(s: dict) -> bool:
    return bool(s.get("watch_enabled")) and not s.get("watch_force_polling")


def effective(lib: Library, s: dict | None = None) -> tuple[str, str, str]:
    """(method, reason code, file system type) in use for an in-place library now. Reason codes: "chosen", "local",
    "network", "fuse", "unknown", "watch_off" (events would need the watcher: watching is off or forced to polling)."""
    s = _settings() if s is None else s
    chosen = lib.change_detection or AUTO
    if chosen == MANUAL:
        return MANUAL, "chosen", ""
    if chosen == SCHEDULED:
        return SCHEDULED, "chosen", ""
    if chosen == EVENTS:
        return (EVENTS, "chosen", "") if _watching(s) else (MANUAL, "watch_off", "")
    method, reason, fs = auto_method(lib.path)
    if method == EVENTS and not _watching(s):
        return SCHEDULED, "watch_off", fs
    return method, reason, fs


def every_hours(s: dict | None = None) -> int:
    s = _settings() if s is None else s
    try:
        return max(1, int(s.get("in_place_check_hours") or 6))
    except (TypeError, ValueError):
        return 6


def _night_mark(now_local: datetime) -> datetime:
    """The last NIGHT_HOUR at or before ``now_local``."""
    mark = now_local.replace(hour=NIGHT_HOUR, minute=0, second=0, microsecond=0)
    return mark if mark <= now_local else mark - timedelta(days=1)


def due(lib: Library, s: dict, now_utc: datetime | None = None, now_local: datetime | None = None) -> bool:
    """A scheduled in-place library is due: never checked, checked ``every_hours`` ago or more, or not checked since
    the last night mark."""
    now_utc = now_utc or utcnow()
    now_local = now_local or datetime.now()
    last = lib.checked_at
    if last is None:
        return True
    if now_utc - last >= timedelta(hours=every_hours(s)):
        return True
    offset = now_local - now_utc  # the night mark in UTC, like checked_at
    return last < _night_mark(now_local) - offset


def watched_ids(db: Session, s: dict) -> set[int]:
    """In-place libraries the watcher takes (method events)."""
    return {lib.id for lib in db.scalars(select(Library).where(Library.mode == "in_place"))
            if effective(lib, s)[0] == EVENTS}


def queue_due(db: Session) -> list[int]:
    """The scheduler's tick: a stat-only scan for every switched-on in-place library whose method is the scheduled
    check and which is due. Marks them checked (so a restart does not check again at once). Returns the ids."""
    from .. import jobs
    from . import scan_place

    s = settings_store.all_settings(db)
    out = []
    for lib in db.scalars(select(Library).where(Library.mode == "in_place", Library.enabled.is_(True))):
        if effective(lib, s)[0] != SCHEDULED or not due(lib, s) or scan_place.left_out(db, lib.id):
            continue
        if not Path(lib.path).is_dir():
            continue  # an unmounted share: nothing to check (the scan's own guard would skip it too)
        if jobs.enqueue("scan", {"library_id": lib.id, "scheduled": True}) is not None:
            lib.checked_at = utcnow()
            out.append(lib.id)
    if out:
        db.commit()
    return out


def describe(db: Session, lib: Library) -> dict:
    """For Admin -> Libraries: the setting, the method in use and why, and the scheduled check's times."""
    s = settings_store.all_settings(db)
    method, reason, fs = effective(lib, s)
    out = {"setting": lib.change_detection or AUTO, "method": method, "reason": reason, "fstype": fs or None,
           "checked_at": lib.checked_at.isoformat() + "Z" if lib.checked_at else None}
    if method == SCHEDULED:
        out["every_hours"] = every_hours(s)
        if lib.checked_at is not None:
            out["next_at"] = (lib.checked_at + timedelta(hours=every_hours(s))).isoformat() + "Z"
    return out


def skip_in_auto_scan(lib: Library, s: dict) -> bool:
    """A scan nobody asked for by hand (the startup catch-up, a watcher restart, "scan tonight") leaves out in-place
    libraries that are not watched: they are checked on their schedule, or only by hand."""
    return lib.in_place and effective(lib, s)[0] != EVENTS
