"""Disk cleanup of the library folders (Admin -> System -> "Disk cleanup").

What builds up in the library folders over time, none of it a comic:
- junk: ``.DS_Store``, ``._*`` (only real AppleDouble files: their magic number, under 1 MB; 0.27),
  ``Thumbs.db``, ``desktop.ini`` that macOS and Windows leave on SMB shares;
- the app's own working files left behind when it was stopped mid-write (a container restart kills a job
  thread): ``.<name>.rc-tmp`` (ComicInfo.xml rewrite), ``.rc-convert-<id>[.cbz]`` (CBR -> CBZ),
  ``.rc-upload-<hex>.part`` and ``.rc-replace-<id>...`` (uploads), ``*.comicvine.json.tmp`` (sidecars of older versions),
  ``.rc-move-<hex>`` (a move to another disk, also in the trash folder), ``.rc-tmp-<hex>-<name>`` (atomic writes). Only
  those older than STALE_AFTER go: a write in progress touches its file all the time;
- empty folders (or holding only junk) in regular libraries. The Dump keeps its folders: they are drop
  targets (uploads, SMB). A hidden folder stays everywhere, with what is above it: programs mark a place with an empty
  one (``.stfolder`` of Syncthing, which stops syncing without it).

``scan`` only lists (one directory walk, no file reads); ``run`` (job ``disk_cleanup``) deletes, and with
``move_files`` also puts files where the folder template says (services/reorganize.py). The scheduler runs it
once a day when the setting ``auto_disk_cleanup`` is on and the scan finds something; ``auto_tidy_folders``
adds the moves to that daily run.
"""

import logging
import os
import re
import shutil
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import Library
from .folders import is_junk_file, remove_empty_tree
from .sidecar import SUFFIX as SIDECAR_SUFFIX

log = logging.getLogger(__name__)

STALE_AFTER = 24 * 3600  # seconds since the last change: no app write runs that long
SAMPLE = 200  # paths listed per kind in the preview

# 0.32: + .rc-unzip-<hex>, the hidden folder of an unpacking that was cut short (services/unzip.py)
# 0.46: + .rc-move-<12 hex>[.ext], the copy of a move to another disk cut short before it took its name
# (services/safe_move.py: the original is still in place then), and .rc-tmp-<hex>-<name> (services/atomic.py)
_APP_TEMP = re.compile(
    r"^\.(rc-convert-\d+(\.cbz)?|rc-upload-[0-9a-f]+\.part|rc-replace-\d+.*|rc-unzip-[0-9a-f]+|.+\.rc-tmp"
    r"|rc-move-[0-9a-f]{12}.*|rc-tmp-[0-9a-f]{12}-.+)$")
_MOVE_TEMP = re.compile(r"^\.rc-move-[0-9a-f]{12}")


# a replace's staged new file (services/replace.py) and a file being given another spelling of its name
# (safe_move.respell): the user's, never deleted
_REVIEW = re.compile(r"^\.(rc-new-\d+|rc-name-[0-9a-f]{12}$)")


def is_review(name: str) -> bool:
    """A working file that may be the only copy of a user's file (a replace or a rename stopped halfway): listed in
    Admin -> Diagnostics as a leftover to review, never removed by the cleanup."""
    return bool(_REVIEW.match(name))


def is_app_temp(name: str) -> bool:
    return bool(_APP_TEMP.match(name)) or name.endswith(SIDECAR_SUFFIX + ".tmp")


def _size(path: Path) -> int:
    try:
        if path.is_dir():
            return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
        return path.stat().st_size
    except OSError:
        return 0


def _libraries(db: Session) -> list[Library]:
    """The folders the cleanup looks at: never an in-place library (nothing is removed there, so it is not walked
    either)."""
    return [lib for lib in db.scalars(select(Library).where(Library.enabled.is_(True) | Library.is_dump.is_(True)))
            if not lib.in_place]


def _skip_dirs(db: Session) -> set[Path]:
    """Folders inside a library root that are not library content: the trash."""
    return {settings_store.trash_dir(db)}


def scan(db: Session, now: float | None = None) -> dict:
    """What a cleanup would remove: {junk, temps, empty: [paths], temp_bytes, junk_bytes}."""
    now = time.time() if now is None else now
    skip = _skip_dirs(db)
    junk: list[Path] = []
    temps: list[Path] = []
    empty: list[Path] = []
    review: list[Path] = []
    for lib in _libraries(db):
        root = Path(lib.path)
        if not root.is_dir():
            continue  # an unmounted disk: nothing to say about it
        gone: set[Path] = set()  # folders that end up empty (bottom-up)
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            here = Path(dirpath)
            if here in skip or any(p in skip for p in here.parents):
                continue
            if any(is_app_temp(part) for part in here.relative_to(root).parts):
                continue  # inside a leftover .rc-convert-<id> folder: it goes as a whole
            kept = False
            for name in dirnames:
                sub = here / name
                if sub in skip:
                    kept = True
                elif is_app_temp(name):  # .rc-convert-<id> is a folder
                    if _stale(sub, now):
                        temps.append(sub)
                    else:
                        kept = True
                elif sub not in gone:
                    kept = True
            for name in filenames:
                path = here / name
                if is_review(name):
                    kept = True
                    if _stale(path, now):
                        review.append(path)
                elif is_junk_file(path):
                    junk.append(path)
                elif is_app_temp(name) and _stale(path, now):
                    temps.append(path)
                else:
                    kept = True
            hidden = any(part.startswith(".") for part in here.relative_to(root).parts)
            if not kept and here != root and not lib.is_dump and not hidden:
                gone.add(here)
        # only the top of an empty branch is listed: removing it removes what is below
        empty += sorted(p for p in gone if p.parent not in gone)
    temps += _trash_move_temps(skip, now)
    note_review(db, review)
    return {
        "junk": junk,
        "temps": temps,
        "empty": empty,
        "review": review,
        "junk_bytes": sum(_size(p) for p in junk),
        "temp_bytes": sum(_size(p) for p in temps),
    }


def _trash_move_temps(skip: set[Path], now: float) -> list[Path]:
    """0.46: a move into the trash on another disk stages its copy as ``.rc-move-*`` in the trash folder, which the
    library walk skips. Only those (stale) are listed there: nothing else in the trash folder is ever touched."""
    found: list[Path] = []
    for root in skip:
        if not root.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                path = Path(dirpath) / name
                if _MOVE_TEMP.match(name) and _stale(path, now):
                    found.append(path)
    return found


def note_review(db: Session, found: list[Path]) -> None:
    """Keeps the list of leftovers to review (setting, read by Diagnostics without touching the disk): what this
    walk found plus what a replace recorded that is still on disk."""
    from .replace import LEFTOVERS

    known = [p for p in (settings_store.get_setting(db, LEFTOVERS) or []) if Path(p).exists()]
    merged = sorted(set(known) | {str(p) for p in found})
    if merged != sorted(settings_store.get_setting(db, LEFTOVERS) or []):
        settings_store.set_setting(db, LEFTOVERS, merged)


def _stale(path: Path, now: float) -> bool:
    try:
        return now - path.stat().st_mtime > STALE_AFTER
    except OSError:
        return False


def found_anything(found: dict) -> bool:
    return bool(found["junk"] or found["temps"] or found["empty"])


def summary(db: Session, found: dict) -> dict:
    """The preview for the admin panel: counts, sizes and a sample of paths per kind (relative where possible)."""
    from .reorganize import plan

    roots = [Path(lib.path) for lib in _libraries(db)]

    def rel(p: Path) -> str:
        for r in roots:
            if r in p.parents:
                return f"{r.name}/{p.relative_to(r)}"
        return str(p)

    return {
        "junk": len(found["junk"]),
        "temps": len(found["temps"]),
        "empty": len(found["empty"]),
        "junk_bytes": found["junk_bytes"],
        "temp_bytes": found["temp_bytes"],
        "misplaced": len(plan(db)),
        "paths": {k: [rel(p) for p in found[k][:SAMPLE]] for k in ("junk", "temps", "empty")},
    }


def _remove(path: Path) -> bool:
    from .write_guard import covers, note_blocked

    if covers(path):  # never under an in-place library, whatever the scan found
        note_blocked(path, "disk cleanup")
        return False
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
        return True
    except OSError as exc:
        log.warning("Cleanup: cannot remove %s: %s", path, exc)
        return False


def run(db: Session, move_files: bool = False, progress=None) -> dict:
    """Deletes what ``scan`` finds (scanned again now, so nothing that changed since the preview goes), then
    optionally moves files to their template folders."""
    found = scan(db)
    junk = sum(_remove(p) for p in found["junk"])
    temps = sum(_remove(p) for p in found["temps"])
    folders = 0
    for p in found["empty"]:
        # still empty (a file may have arrived since the scan): each folder listed once, junk unlinked, rmdir
        # (never rmtree a folder judged empty - a file copied in meanwhile kept its folder, not deleted)
        if remove_empty_tree(p):
            folders += 1
    moved = 0
    if move_files:
        from .reorganize import apply

        moved = apply(db, None, progress)["moved"]
    freed = found["temp_bytes"] + found["junk_bytes"]
    if junk or temps or folders or moved:
        log.info("Disk cleanup: %d junk file(s), %d leftover working file(s) (%d MB), %d empty folder(s), "
                 "%d file(s) moved", junk, temps, freed // (1024 * 1024), folders, moved)
    return {"junk": junk, "temps": temps, "folders": folders, "moved": moved, "freed_bytes": freed}
