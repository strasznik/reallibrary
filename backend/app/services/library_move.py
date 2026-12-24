"""Moving a library to another folder or disk (Admin -> Libraries -> "Move to another folder / disk").

Two modes, both ending in the same switch:

* ``copy`` - the app copies the library itself. A read-only job (``library_move_scan``) measures it first: every
  file, folder and link under the library folder with ``lstat`` (not only what the database knows: notes, sidecars,
  covers and attachments move too), plus the free space of the target. Nothing is copied before the user confirms.
  Then the ``library_move`` job (main lane, tier 1, holding ``locks.FILES_LOCK``) copies file by file under the same
  relative path into a hidden temp name, verifies it and renames it into place. Every entry has a row
  (``LibraryMoveFile``) committed as it goes, so a stop, a restart, a full disk or a vanished disk loses nothing:
  "Continue" finishes only what is not verified yet. While the job runs, the library is read-only (``refuse_writes``:
  uploads and Dump accepts into it are refused, the watcher leaves it alone, FILES_LOCK keeps the trash and the other
  file-changing jobs off), but it stays readable at its old place until the switch.
* ``manual`` - the user moved the files. A read-only job checks that every file the database knows for the library is
  in the new folder (same relative path and size; on request also the same content as the old copy), lists what is
  missing or different, and the switch happens on the user's click (missing files accepted explicitly turn into
  missing files the usual way). The old folder is never touched.

Verification (copy mode). Each row keeps two separate records: what the COPY in the target is (``created``,
``copy_kind``, ``copy_size``/``copy_mtime_ns`` read back from the target after the write, so a file system with a
coarse clock is compared with what it really stored, and ``sha256`` of the bytes written) and what the SOURCE was
when that hash was taken (``hash_size``/``hash_mtime_ns``, ``hashed_at_ns``). The SHA-256 is computed while the source
is read (once), the temp file is flushed (fsync), its pages dropped (``posix_fadvise DONTNEED``) and read back: the
bytes on the new disk are proved, not the copy in memory; a source whose size, date or status change time moved
during the read is copied again. The hash basis is the source's size, date, status change time (``ctime``: no tool
can set it back) and inode (a file replaced by another one has another), each exact. A row becomes verified only (a)
right after such a copy, or (b) for a copy already in the target (a stop, a restart, a cancel taken up again) when
the source is still exactly at that basis and the target file re-reads to the hash. Any change of the basis sends the
row back to pending and forces a real copy; the old hash then only lets the move recognise (``_ours``) and replace its
own outdated copy. The move never changes a source entry (it only reads: no chmod, no date, no link), so its own work
never moves a status change time.

The source is the folder the move measured (``source_json``: device, inode, mount point or not, the device of the
folder above it). An unmounted disk, a dropped share or a bind mount set up without its disk leaves an EMPTY folder of
another device at the same path, and an empty folder looks exactly like "every file was deleted". So the move never
decides that files left the library from a folder it cannot prove: the identity is checked before every comparison,
before every copy pass, before each copy of a vanished file is dropped and right before the switch; a folder that is
not the measured one or cannot be listed stops the run and changes nothing. A file that went away is never deleted
from the target: its copy, if the move made one, stays (``KEPT``; a vanished file may be on a dying disk and the copy
the only bytes left), and the result names every such file. Nothing can copy such a file again, so its kept copy is
looked at like every verified copy (``_look_at_kept``: size and date in every round, read back by "Check again" and by
a move taken up again); one that changed is ``DAMAGED``: never deleted, and the switch waits for the user's
confirmation of exactly those files (``_damaged_check``). When the files that went away during this move add up
to too many (``_vanish_trips``, counted over every comparison of the move) the run stops; a folder whose listing
failed keeps every row under it as it is. Such a stop goes on only after the user's explicit confirmation
(``confirm_gone``), which covers exactly the set of files (or the folder) the stop showed (``_token``). Right before
the switch every file the database lists for the library is looked up in the source and in the new folder
(``_known_check``): one that went away during the move without a copy stops the switch until confirmed (it then
becomes a missing file, as in the manual mode); one whose copy was kept stays in the library from the new folder.

Before the switch, final passes walk the source again (``lstat`` only): a file that appeared or changed is copied,
one that vanished is noted (its copy kept), an entry that became another kind (a folder now a file) has its old copy dropped first, every
verified copy is ``lstat``ed in the target (exact size and date against the copy's record) and sources whose date lies
within ``RECENT_NS`` of the moment their hash was taken are read again (a rewrite in the same clock tick keeps size
and date; stat cannot see it). The last passes and the switch run under ``locks.DUMP_LOCK`` (no Dump accept in
flight); right before the switch every copy is looked at once more, and the switch is refused while any row is not
verified (``_unsettled``). Limits that remain: a source rewritten twice within one clock tick with its dates restored
each time, a file system that invents status change times or inode numbers, or a copy in the target changed with its
size and date kept, is not seen by the final passes; such a file can switch with its older bytes, and "Remove the old
copy" then keeps the newer old file (it reads both sides).

"Cancel and remove the partial copy" removes a copy only while its original provably still holds the copy's bytes
(``_original_problem``: same kind, exactly at the hash basis, and its bytes read in full from the disk have the
copy's SHA-256) and the library's folder is the measured one, checked right before every removal.

The switch rewrites, in one transaction, every stored path under the old folder (``rewrite_root``), so ids, reading
progress, covers, metadata and lists stay as they are and no rescan is needed. The old copy stays until the user
removes it (``_run_remove_old``): never while the old folder and the new one are the same place on disk or a library
or app folder uses the old one, and each old file only when it is still as copied (size and date), is not the new file
itself (device and inode), its new copy reads back with the recorded SHA-256 AND the old file itself reads back with
it too. Overlap checks follow links and compare folders on disk (``_overlap``), not only the paths as written.

There is no rename shortcut on the same file system: a rename would take the files away from the old folder, so a
cancel could no longer leave the library as it was, and the old copy would not exist. Hard links were rejected too:
both names would share one file, so a change written in place would change "the old copy" as well.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import shutil
import stat
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.orm import Session

from .. import iostats, locks, settings_store
from ..config import get_config
from ..models import (Audiobook, AudioTrack, Comic, Job, Library, LibraryMove, LibraryMoveFile, Podcast,
                      PodcastEpisode, PodcastExtract, VariantCover, VideoCourse, VideoLesson, utcnow)
from .atomic import fsync_dir
from .safe_move import rename_noreplace, unchanged

log = logging.getLogger(__name__)

JOB = "library_move"  # copy, verify, cancel, remove the old copy: changes files (main lane, tier 1)
SCAN_JOB = "library_move_scan"  # measure (copy mode) and check the new folder (manual mode): reads only

MODE_COPY, MODE_MANUAL = "copy", "manual"
MEASURING, PLANNED, COPYING = "measuring", "planned", "copying"
CHECKING, CHECKED = "checking", "checked"
SWITCHED, DONE, CANCELLED = "switched", "done", "cancelled"
STATUSES = (MEASURING, PLANNED, COPYING, CHECKING, CHECKED, SWITCHED, DONE, CANCELLED)
OPEN = (MEASURING, PLANNED, COPYING, CHECKING, CHECKED)  # before the switch: the library's path is still the old one

# file states (copy mode). KEPT: the entry left the source after this move copied it; its copy stays in the target
# (a file that vanishes may be on a dying disk: the copy can be the only bytes left, so the move never deletes it).
# GONE: the entry left the source and nothing of this move is in the target for it. DAMAGED: a kept copy that no
# longer matches what this move wrote (size, date or content, looked at like every verified copy): never deleted,
# never taken as a good copy; the switch waits for the user's confirmation of exactly those files.
PENDING, VERIFIED, FAILED, GONE, KEPT, DAMAGED = "pending", "done", "failed", "gone", "kept", "damaged"
VANISHED_STATES = (GONE, KEPT, DAMAGED)
# file states (manual mode)
OK, MISSING, DIFFERENT = "ok", "missing", "different"

MARKER = ".reallibrary-move.json"  # in the target folder while the move is not switched: whose files these are
TEMP_PREFIX = ".rc-move-"  # a copy being written (never a finished file); the disk cleanup knows ".rc-*" names
# never part of a library: NAS snapshots and recycle bins, file system and desktop folders. Left in the old folder
# and reported (a NAS snapshot folder would be the library many times over)
SKIP_NAMES = frozenset({"#snapshot", ".snapshot", "#recycle", "@Recycle", "$RECYCLE.BIN", "System Volume Information",
                        "lost+found", ".Trashes", ".Spotlight-V100", ".fseventsd", "@eaDir"})
CHUNK = 4 * 1024 * 1024  # bytes per read: long sequential reads suit spinning disks
BLOCK = 4096  # the usual allocation unit: every file takes at least whole blocks
RESERVE = 512 * 1024 ** 2  # kept free on the target during the copy (the system and other writers need room too)
MARGIN_MIN, MARGIN_SHARE = 1024 ** 3, 0.02  # the plan's safety margin: at least 1 GB, or 2 % of the size
PATH_MAX = 4095  # bytes of a full path on Linux (4096 with the NUL)
# a source file whose date lies this close to (or after) the moment its hash was taken may be rewritten within the
# same tick of a coarse clock (FAT/exFAT: 2 s, some network shares: 1 s) with the same size and date: stat cannot see
# that, so the final passes read such files again and compare their hash (only those: they are few)
RECENT_NS = 5_000_000_000
FINAL_ROUNDS = 4  # final passes that may still find changes before the move gives up for now
HOLD_ROUNDS = 3  # passes inside the hold section (no Dump accept in flight) before the switch
# The mass-vanish guard (``_vanish_trips``). A disk that went away, a dropped share or a nested mount point that lost
# its disk makes a whole folder look empty at once, while files removed by hand during a move are a handful (the
# library is read-only to the app while the copy runs). One comparison that would let go of more than VANISH_FILES
# files AND more than VANISH_SHARE of the library's files stops the run: below 20 files a small cleanup never asks,
# and 10 % is far more than anyone deletes by hand in a library that is being moved. A small library cannot reach 20
# files, so there half of its files (at least two) going at once stops too, and so does an empty walk while files
# were measured (the classic empty mount point; even a library of one file). Nothing is dropped until the user looks
# at the disk and confirms. The rule counts every file this move saw go and not confirmed yet, over every comparison,
# "Continue" and measurement (``sync_rows``), against every file it ever saw: losses split into small parts add up.
# A file that vanishes is never deleted from the target (``KEPT``), so the rule protects the user from switching a
# library whose source is falling apart, not the bytes themselves.
VANISH_FILES, VANISH_SHARE = 20, 0.10
LIST_LIMIT = 500  # entries a list answer holds (the download has them all)
SAMPLE = 10  # paths a stop or a result names (the list on the page and the log have them all)

LOCKED = "This library is being moved to another folder; it is read-only until the copy is finished."

# library id -> its folder, while the copy job runs: those libraries are read-only
_active: dict[int, str] = {}
# move id -> live progress of the running job (memory only: the rows are the durable state)
_live: dict[int, dict] = {}
_lock = threading.Lock()


class MoveError(ValueError):
    """A request that cannot be done as asked (answered 400 with this text)."""


class MoveConflict(RuntimeError):
    """A request that clashes with the move's state or another job (answered 409)."""


class _Stop(Exception):
    """Ends a copy run early with a message the user sees; the rows keep what is done."""


# --- read-only while copying ----------------------------------------------------------------------------------------

def _under(path: str | Path, root: str | Path) -> bool:
    p, r = str(path), str(root).rstrip("/")
    return p == r or p.startswith(r + "/")


def _inside(inner: str | Path, outer: str | Path) -> bool:
    """``inner`` lies strictly inside ``outer``: as written, with links resolved, or on disk (bind mounts)."""
    pi, po = Path(os.path.normpath(inner)), Path(os.path.normpath(outer))
    ri, ro = Path(os.path.realpath(pi)), Path(os.path.realpath(po))
    if ri == ro or pi == po:
        return False
    if po in pi.parents or ro in ri.parents:
        return True
    io = _ident(po)
    return io is not None and io != _ident(pi) and io in _chain(pi)


def active_libraries() -> set[int]:
    with _lock:
        return set(_active)


def moving_root(path: str | Path) -> str | None:
    """The folder of a library being copied right now that holds ``path``, else None."""
    with _lock:
        roots = list(_active.values())
    return next((r for r in roots if _under(os.path.normpath(str(path)), r)), None)


def refuse_writes(path: str | Path) -> None:
    """Raises MoveConflict when ``path`` lies in a library the copy job is moving (uploads, Dump accepts)."""
    if moving_root(path) is not None:
        raise MoveConflict(LOCKED)


def library_busy(library_id: int) -> bool:
    with _lock:
        return library_id in _active


# --- the target folder --------------------------------------------------------------------------------------------

def _norm(raw: str | None) -> Path:
    try:
        p = Path(str(raw or "").strip()).expanduser()
    except (RuntimeError, ValueError):
        p = Path("")
    if not raw or "\x00" in str(raw) or not p.is_absolute():
        raise MoveError("Use an absolute path for the new folder (e.g. /library/Comics)")
    p = Path(os.path.normpath(p))
    if p == Path(p.anchor):
        raise MoveError("The new folder cannot be the root folder")
    return p


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _app_folders(db: Session) -> list[tuple[str, Path]]:
    cfg = get_config()
    out = [("the app's data folder", cfg.data_dir), ("the reader cache", cfg.reader_root),
           ("the covers and previews folder", cfg.thumbs_root), ("the trash folder", settings_store.trash_dir(db))]
    return [(name, Path(os.path.normpath(p))) for name, p in out]


def _existing(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _real(path: str | Path) -> Path:
    """The path with every link resolved (the part that does not exist yet is kept as written)."""
    return Path(os.path.realpath(path))


def root_identity(path: str | Path, nested=()) -> dict:
    """What the folder ``path`` leads to (links followed) is on disk: its device and inode, whether it is a mount point
    (another device than the folder above it, or the root of one), and the device of the folder above it; for each
    folder in ``nested`` (relative: the mount points the measurement met inside the library) its device and inode and
    whether it is still a mount point (None: it cannot be looked at). Raises OSError when the folder itself cannot be
    looked at, is not a folder or cannot be listed: a folder that cannot be listed proves nothing about its files."""
    real = os.path.realpath(path)
    st = os.stat(real)
    if not stat.S_ISDIR(st.st_mode):
        raise NotADirectoryError(errno.ENOTDIR, "Not a folder", real)
    above = os.stat(os.path.dirname(real) or "/")
    with os.scandir(real) as it:
        next(it, None)
    inner = {}
    for rel in sorted(nested):
        try:
            here, up = os.lstat(os.path.join(real, rel)), os.lstat(os.path.dirname(os.path.join(real, rel)))
            inner[rel] = [here.st_dev, here.st_ino, stat.S_ISDIR(here.st_mode) and here.st_dev != up.st_dev]
        except OSError:
            inner[rel] = None
    return {"dev": st.st_dev, "ino": st.st_ino, "mount": st.st_dev != above.st_dev or st.st_ino == above.st_ino,
            "parent_dev": above.st_dev, "nested": inner}


def _nested_of(recorded: dict | None) -> list[str]:
    """The mount points inside the library that the measurement recorded."""
    nested = (recorded or {}).get("nested")
    return sorted(nested) if isinstance(nested, dict) else []


def _recorded_root(move: LibraryMove) -> dict | None:
    try:
        value = json.loads(move.source_json or "null")
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _i64(value: int | None) -> int | None:
    """An inode number as SQLite's signed 64-bit integer: one at or above 2**63 (some FUSE and union file systems
    hash their inode numbers) wraps around to a negative number. One-to-one over every value ``st_ino`` can hold, and
    applying it twice changes nothing, so stored values compare exactly with fresh ones."""
    if value is None:
        return None
    return value - 2 ** 64 if value >= 2 ** 63 else value


def _lkind(path: str | Path) -> str | None:
    """The kind of entry at ``path`` (link not followed), None when there is nothing: only "no such entry" (or a
    file where a folder on the way should be) means absent. Any other error (no permission, an I/O error, a link
    loop) is raised: it says nothing about whether the entry is there, so no decision may treat it as absent."""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return _kind_of(st)


def _lkind_or(path: str | Path, default: str) -> str | None:
    """``_lkind`` with an entry that cannot be looked at reported as ``default`` (never as absent)."""
    try:
        return _lkind(path)
    except OSError:
        return default


def _ident(path: str | Path) -> tuple[int, int] | None:
    """(device, inode) of what ``path`` leads to (links followed), None when it does not exist."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return st.st_dev, st.st_ino


def _chain(path: str | Path) -> set[tuple[int, int]]:
    """(device, inode) of the nearest existing folder at or above ``path`` and of every folder above it."""
    out = set()
    here = _existing(_real(path))
    while True:
        ident = _ident(here)
        if ident is not None:
            out.add(ident)
        if here == here.parent:
            return out
        here = here.parent


def _overlap(a: str | Path, b: str | Path) -> bool:
    """``a`` and ``b`` are the same folder or one holds the other, as written, with links resolved, or on disk:
    a bind mount or the same disk mounted twice shows one folder under two names that no path comparison sees, so
    the folders themselves (device and inode) are compared with the other side and every folder above it."""
    pa, pb = Path(os.path.normpath(a)), Path(os.path.normpath(b))
    if _overlaps(pa, pb) or _overlaps(_real(pa), _real(pb)):
        return True
    ia, ib = _ident(pa), _ident(pb)
    return (ia is not None and ia in _chain(pb)) or (ib is not None and ib in _chain(pa))


def _claims(db: Session) -> list[tuple[str, LibraryMove]]:
    """Folders a move holds on to: the new folder of a move that has not switched, the old copy of a switched one."""
    out = []
    for move in db.scalars(select(LibraryMove).where(LibraryMove.status.in_((*OPEN, SWITCHED)))):
        out.append((move.source if move.status == SWITCHED else move.target, move))
    return out


def claim_problem(db: Session, path: str | Path, library_id: int | None = None) -> str | None:
    """Why ``path`` cannot become a library folder (or the trash) now: it is at, inside or around the old copy of a
    moved library that "Remove the old copy" may still delete from, or the new folder of a move under way. None when
    it is free. ``library_id``: the library being edited, whose own open move is checked by its caller."""
    for folder, move in _claims(db):
        if move.status != SWITCHED and move.library_id == library_id:
            continue
        if _overlap(path, folder):
            if move.status == SWITCHED:
                return (f"This folder overlaps the old copy of a moved library ({folder}), which \"Remove the old "
                        "copy\" may still delete from: remove the old copy or keep it first (Admin → Libraries)")
            return (f"This folder overlaps the new folder of a library move under way ({folder}): finish or cancel "
                    "that move first")
    return None


def _free(path: Path) -> int:
    return shutil.disk_usage(_existing(path)).free


def _dev(path: Path) -> int | None:
    try:
        return os.stat(_existing(path)).st_dev
    except OSError:
        return None


def check_target(db: Session, library: Library, raw: str | None, mode: str) -> Path:
    """The new folder, checked without writing anything: absolute, not the root, not inside the library or holding
    it, overlapping no other library and none of the app's own folders. Manual mode: it must exist."""
    target = _norm(raw)
    source = Path(os.path.normpath(library.path))
    if os.path.islink(target):
        # the files would land wherever the link points (maybe inside a library); the real folder is asked for
        raise MoveError("The new folder is a symbolic link: enter the folder it points to instead")
    if target == source or _real(target) == _real(source) \
            or (_ident(target) is not None and _ident(target) == _ident(source)):
        raise MoveError("This is the library's folder already")
    if _overlap(target, source):
        raise MoveError("The new folder cannot be inside the library's folder or hold it")
    for other in db.scalars(select(Library).where(Library.id != library.id)):
        if _overlap(target, other.path):
            raise MoveError(f"The new folder overlaps library \"{other.name}\" ({other.path})")
    for _name, folder in _app_folders(db):
        if _overlap(target, folder):
            raise MoveError(f"The new folder overlaps one of the app's own folders ({folder})")
    for folder, move in _claims(db):
        if move.library_id != library.id and move.status == SWITCHED and _overlap(target, folder):
            raise MoveError(f"The new folder overlaps the old copy of another moved library ({folder}): remove "
                            "that old copy or keep it first")
    if mode == MODE_MANUAL:
        if not target.is_dir():
            raise MoveError("The new folder does not exist: move the files there first")
    elif target.exists() and not target.is_dir():
        raise MoveError("The new path is a file, not a folder")
    return target


def _empty(folder: Path) -> bool:
    try:
        with os.scandir(folder) as it:
            return next(it, None) is None
    except OSError:
        return False


def read_marker(target: Path) -> dict | None:
    try:
        data = json.loads((target / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_marker(move: LibraryMove) -> None:
    body = {"app": "RealLibrary", "about": "A library is being moved into this folder; do not put other files here.",
            "move_id": move.id, "library_id": move.library_id, "source": move.source, "token": move.token}
    tmp = Path(move.target) / f"{TEMP_PREFIX}marker-{uuid.uuid4().hex[:8]}"
    tmp.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, Path(move.target) / MARKER)


def _owns(move: LibraryMove) -> bool:
    marker = read_marker(Path(move.target))
    return bool(marker) and marker.get("token") == move.token


def _case_insensitive(folder: Path) -> bool | None:
    probe = folder / f"{TEMP_PREFIX}case-{uuid.uuid4().hex[:8]}-a"
    try:
        probe.write_bytes(b"")
    except OSError:
        return None
    try:
        return (folder / (probe.name[:-1] + "A")).exists()
    finally:
        probe.unlink(missing_ok=True)


def _writable(folder: Path) -> str | None:
    probe = folder / f"{TEMP_PREFIX}probe-{uuid.uuid4().hex[:8]}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        return exc.strerror or str(exc)
    return None


def open_move(db: Session, library_id: int) -> LibraryMove | None:
    """The library's move that has not switched yet (at most one)."""
    return db.scalar(select(LibraryMove).where(LibraryMove.library_id == library_id, LibraryMove.status.in_(OPEN))
                     .order_by(LibraryMove.id.desc()))


def _unfinished_journals() -> list[str]:
    """Audiobook or video moves a crash left half done (``<data>/<kind>-moves``): finished at the next start."""
    out = []
    for folder in get_config().data_dir.glob("*-moves"):
        try:
            if folder.is_dir() and any(folder.iterdir()):
                out.append(folder.name)
        except OSError:
            continue
    return out


def create(db: Session, library: Library, raw: str | None, mode: str, *, content_check: bool = False,
           by: str | None = None) -> LibraryMove:
    """A new move of ``library`` (not committed by the caller: committed here, then its first job is queued by the
    caller). Copy mode: the target is created when it does not exist (and removed again by a cancel), it must be
    empty, writable and get the marker. A folder holding a part of a cancelled move of this library (its marker)
    takes that move up again: what was copied and verified then is not copied again."""
    if mode not in (MODE_COPY, MODE_MANUAL):
        raise MoveError("Choose how the files get to the new folder")
    if open_move(db, library.id) is not None:
        raise MoveConflict("This library has a move that is not finished: continue or cancel it first")
    busy = db.scalar(select(LibraryMove).where(LibraryMove.status.in_(OPEN)))
    if busy is not None:
        name = db.scalar(select(Library.name).where(Library.id == busy.library_id)) or "?"
        raise MoveConflict(f"Library \"{name}\" is being moved; one move at a time")
    if db.scalar(select(LibraryMove.id).where(LibraryMove.library_id == library.id,
                                              LibraryMove.status == SWITCHED)) is not None:
        raise MoveConflict("The old copy of this library's last move is still there: remove it or keep it first")
    if _unfinished_journals():
        raise MoveConflict("An audiobook or video move is unfinished; restart the app to finish it first")
    source = Path(os.path.normpath(library.path))
    if mode == MODE_COPY and not source.is_dir():  # manual mode: the old folder may be gone already
        raise MoveError("The library's folder cannot be found, so there is nothing to copy; if you moved the files "
                        "yourself, choose \"I moved the files myself\"")
    for _name, folder in _app_folders(db):
        if _inside(folder, source):
            # its settings would follow the library's paths, its files would not: moved apart first
            raise MoveError(f"One of the app's own folders is inside this library ({folder}): move it out first")
    target = check_target(db, library, raw, mode)
    if mode == MODE_MANUAL:
        move = LibraryMove(library_id=library.id, mode=mode, status=CHECKING, source=str(source), target=str(target),
                           token=uuid.uuid4().hex, content_check=content_check, by=by)
        db.add(move)
        db.commit()
        log.info("Library move: checking %s for library \"%s\" (files moved by hand, from %s)", target, library.name,
                 source)
        return move
    reopened = None
    created_target = False
    if target.exists():
        marker = read_marker(target)
        if marker:
            reopened = db.get(LibraryMove, marker.get("move_id")) if isinstance(marker.get("move_id"), int) else None
            if reopened is None or reopened.token != marker.get("token") or reopened.library_id != library.id \
                    or reopened.status != CANCELLED or reopened.source != str(source) \
                    or reopened.target != str(target):
                raise MoveError("The new folder holds a part of another move; choose an empty folder")
        elif not _empty(target):
            raise MoveError("The new folder is not empty; choose an empty folder (files are never mixed with others)")
    else:
        try:
            target.mkdir(parents=True)
        except OSError as exc:
            raise MoveError(f"The new folder cannot be created: {exc.strerror or exc}") from None
        created_target = True
    problem = _writable(target)
    if problem:
        if created_target:
            _remove_empty_tree(target)
        raise MoveError(f"The new folder cannot be written to: {problem}")
    if reopened is not None:
        move = reopened
        move.status, move.message, move.by, move.finished_at = MEASURING, None, by, None
        move.guard_json = None
        move.updated_at = utcnow()
        # the folder was out of the move's hands since the cancel: every copy kept there is read back and compared
        # with its hash before it counts again ("pending" with its hash: the copy run confirms it, never trusts it)
        db.execute(update(LibraryMoveFile).where(LibraryMoveFile.move_id == move.id, LibraryMoveFile.kind != "dir",
                                                 LibraryMoveFile.state == VERIFIED).values(state=PENDING))
        # a "gone" row that still claims its copy (left so only by an earlier build): its copy is kept, not trusted;
        # the measurement reads every kept copy back (``_look_at_kept``)
        db.execute(update(LibraryMoveFile).where(LibraryMoveFile.move_id == move.id, LibraryMoveFile.state == GONE,
                                                 LibraryMoveFile.created).values(state=KEPT, error=KEPT_UNSURE))
        drop_damaged_ok(db, move)  # a confirmation never outlives the move it was given in
    else:
        move = LibraryMove(library_id=library.id, mode=mode, status=MEASURING, source=str(source),
                           target=str(target), token=uuid.uuid4().hex, created_target=created_target, by=by)
        db.add(move)
    db.flush()
    try:
        _write_marker(move)
    except OSError as exc:
        db.rollback()
        if created_target:
            _remove_empty_tree(target)
        raise MoveError(f"The new folder cannot be written to: {exc.strerror or exc}") from None
    db.commit()
    log.info("Library move: measuring library \"%s\" (%s) for a copy to %s", library.name, source, target)
    return move


def _remove_empty_tree(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        pass


# --- walking the source -------------------------------------------------------------------------------------------

@dataclass
class Entry:
    rel: str
    kind: str  # file | link | dir | other
    size: int = 0
    mtime_ns: int = 0
    mode: int = 0
    problem: str | None = None
    ctime_ns: int | None = None
    ino: int | None = None


@dataclass
class Walk:
    entries: dict[str, Entry] = field(default_factory=dict)
    excluded: list[str] = field(default_factory=list)
    problems: list[tuple[str, str]] = field(default_factory=list)  # (path, reason) that cannot even be a row
    root_error: str | None = None
    # folders inside the library that are mount points (another device than the folder above them): a disk mounted
    # there that goes away leaves an empty folder, so the move records them with the library's folder
    mounts: set[str] = field(default_factory=set)
    # folders whose listing failed (no permission, an I/O error): what they hold is unknown, not gone
    unlisted: dict[str, str] = field(default_factory=dict)


def _link_problem(full: Path, source: Path) -> str | None:
    """A link is copied as the same link (never followed). Two kinds would point somewhere else after the move: an
    absolute link into the library (it would point at the old copy) and a relative link out of it."""
    try:
        target = os.readlink(full)
    except OSError as exc:
        return f"The link cannot be read: {exc.strerror or exc}"
    if os.path.isabs(target):
        if _under(os.path.normpath(target), source):
            return "An absolute link into the library would point at the old folder: make it relative first"
        return None
    if not _under(os.path.normpath(os.path.join(os.path.dirname(full), target)), source):
        return "A relative link out of the library would point elsewhere from the new folder"
    return None


def _skip_roots(db: Session, source: Path) -> set[str]:
    """The app's own folders when they lie inside the library (a cache on the library's disk root): never copied."""
    return {str(p) for _, p in _app_folders(db) if _inside(p, source)}


def walk(source: Path, skip: set[str] | None = None) -> Walk:
    """Every entry under ``source`` (lstat only: no file is opened), folders first in the order met."""
    out = Walk()
    skip = skip or set()
    stack = [""]
    try:
        devs = {"": os.stat(source).st_dev}
    except OSError:
        devs = {"": None}
    while stack:
        rel_dir = stack.pop()
        here = source / rel_dir if rel_dir else source
        try:
            with os.scandir(here) as it:
                items = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            if not rel_dir:
                out.root_error = exc.strerror or str(exc)
                return out
            out.entries[rel_dir].problem = f"The folder cannot be listed: {exc.strerror or exc}"
            out.unlisted[rel_dir] = exc.strerror or str(exc)
            continue
        subdirs = []
        for e in items:
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            if e.name in SKIP_NAMES or e.name.startswith(TEMP_PREFIX) or (not rel_dir and e.name == MARKER) \
                    or e.path in skip:
                out.excluded.append(rel)
                continue
            try:
                rel.encode("utf-8")
            except UnicodeEncodeError:
                out.problems.append((os.fsdecode(os.fsencode(rel)), "The name is not valid UTF-8: rename it first"))
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError as exc:
                out.entries[rel] = Entry(rel, "other", problem=f"Cannot be read: {exc.strerror or exc}")
                continue
            if stat.S_ISLNK(st.st_mode):
                out.entries[rel] = Entry(rel, "link", st.st_size, st.st_mtime_ns, stat.S_IMODE(st.st_mode),
                                         _link_problem(Path(e.path), source), st.st_ctime_ns, _i64(st.st_ino))
            elif stat.S_ISDIR(st.st_mode):
                devs[rel] = st.st_dev
                if devs.get(rel_dir) is not None and st.st_dev != devs[rel_dir]:
                    out.mounts.add(rel)
                entry = Entry(rel, "dir", 0, st.st_mtime_ns, stat.S_IMODE(st.st_mode))
                if not os.access(e.path, os.R_OK | os.X_OK):
                    entry.problem = "No permission to read this folder"
                    out.unlisted[rel] = "Permission denied"
                out.entries[rel] = entry
                if entry.problem is None:
                    subdirs.append(rel)
            elif stat.S_ISREG(st.st_mode):
                entry = Entry(rel, "file", st.st_size, st.st_mtime_ns, stat.S_IMODE(st.st_mode), None,
                              st.st_ctime_ns, _i64(st.st_ino))
                if not os.access(e.path, os.R_OK):
                    entry.problem = "No permission to read this file"
                out.entries[rel] = entry
            else:
                out.entries[rel] = Entry(rel, "other", problem="Not a file, folder or link (a device or a pipe)")
        stack.extend(reversed(subdirs))
    return out


TRACKED_LEFT = ("The library lists this file, but it lies in a system folder a move leaves behind (snapshots, recycle "
               "bins and the like): move it out of that folder, or remove it from the library, then measure again")


def _left_behind(rel: str) -> bool:
    """``walk`` leaves this path out: a ``SKIP_NAMES`` folder or a move temp name anywhere on it, or the marker."""
    return rel == MARKER or any(part in SKIP_NAMES or part.startswith(TEMP_PREFIX) for part in rel.split("/"))


def tracked_excluded(db: Session, move: LibraryMove) -> list[str]:
    """Files the database lists for the library inside folders the move leaves behind: they would be missing after
    the switch. Copying them would mean copying a part of a snapshot or a recycle bin, so the move refuses to start
    (and to switch) and names them instead."""
    return sorted(rel for rel in known_files(db, move.library_id, Path(move.source)) if _left_behind(rel))


def _target_problems(entries: dict[str, Entry], target: Path) -> dict[str, str]:
    """Paths too long for the target, names longer than its file system allows, and names that differ only in case
    when the target ignores case."""
    out: dict[str, str] = {}
    base = len(os.fsencode(str(target))) + 1
    try:
        name_max = os.pathconf(_existing(target), "PC_NAME_MAX")
    except (OSError, ValueError):
        name_max = 255
    for rel in entries:
        if base + len(rel.encode("utf-8")) > PATH_MAX:
            out[rel] = "The path would be too long in the new folder"
        elif len(rel.rsplit("/", 1)[-1].encode("utf-8")) > name_max:
            out[rel] = "The name is too long for the new folder's file system"
    if _case_insensitive(target) if target.is_dir() else False:
        seen: dict[str, str] = {}
        for rel in sorted(entries):
            key = rel.casefold()
            if key in seen:
                out[rel] = f"Differs only in upper/lower case from \"{seen[key]}\": the new folder ignores case"
            else:
                seen[key] = rel
    return out


def _token(kind: str, value) -> str:
    """What a stop showed, as a short digest (the kind and the exact set of paths, or the exact folder identity seen).
    The confirmation of a stop carries it, and the run that uses the confirmation derives it again from what it sees
    then: another set of files (even as many) or another folder gives another token, and the run stops again."""
    raw = json.dumps([kind, value], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()[:32]


class _Vanish(Exception):
    """Too many files left the library during this move (``_vanish_trips``, counted over every comparison of the
    move): nothing is written. ``rels``: every file that went and was not confirmed, sorted."""

    def __init__(self, rels: list[str], files: int, empty: bool):
        super().__init__(f"{len(rels)} of {files}")
        self.rels, self.gone, self.files, self.empty = rels, len(rels), files, empty
        self.first = rels[0] if rels else ""

    def guard(self) -> dict:
        return {**_list_guard("vanish", self.rels), "files": self.files, "empty": self.empty}


def _vanish_trips(gone: int, files: int, empty: bool) -> bool:
    """The mass-vanish rule (see ``VANISH_FILES``): ``gone`` of the ``files`` file rows went (this move's count, not
    one comparison's); ``empty``: the walk found nothing at all in the library's folder."""
    if gone <= 0:
        return False
    if empty:
        return True
    if gone > VANISH_FILES and gone > files * VANISH_SHARE:
        return True
    return gone >= 2 and gone * 2 >= files


def _shielded(rel: str, unlisted) -> bool:
    """``rel`` lies under a folder whose listing failed: whether it is still there is unknown."""
    parts = rel.split("/")
    return any("/".join(parts[:i]) in unlisted for i in range(1, len(parts)))


KEPT_NOTE = "No longer in the library's folder: the copy this move made stays in the new folder"
KEPT_UNSURE = ("No longer in the library's folder: the copy this move made stays in the new folder (it was not "
               "verified against the file's last version)")
DAMAGED_NOTE = ("No longer in the library's folder, and the copy this move kept in the new folder changed since it was "
                "written (size, date or content): never deleted, not taken as a good copy; the switch waits for your "
                "confirmation")
DAMAGED_OK = ("No longer in the library's folder, and the copy this move kept in the new folder changed since it was "
              "written: you confirmed the switch with it as it is")
KEPT_RETURNED = ("This name is another kind of entry in the library's folder again (a folder now), but the new folder "
                 "holds the kept copy of the file that left the library under this name (never deleted by the move): "
                 "move that copy out of the new folder, then continue")


def sync_rows(db: Session, move: LibraryMove, found: Walk, target_problems: dict[str, str] | None = None, *,
              confirmed: str | None = None) -> dict:
    """Brings the rows in line with what the source holds now: new entries are added, changed ones go back to
    pending (their copy is outdated), vanished ones become "kept" (this move made a copy: it stays in the new folder,
    never deleted for a vanish) or "gone" (nothing of theirs in the new folder). Returns the counts. Committed in
    batches.

    Never decides from what it cannot see: a row under a folder whose listing failed keeps its state. The mass-vanish
    rule (``_vanish_trips``) counts every file this move saw go that the user did not confirm, also those an earlier
    comparison found gone, against every file the move ever saw; when it trips nothing at all is written (``_Vanish``)
    unless ``confirmed`` is the token of exactly that set (``_token``: the stop the user confirmed showed it)."""
    f = LibraryMoveFile
    existing = {r.rel: r for r in db.execute(
        select(f.id, f.rel, f.kind, f.size, f.mtime_ns, f.state, f.ctime_ns, f.ino, f.mode, f.created, f.vanish_ok,
               f.copy_kind, f.error)
        .where(f.move_id == move.id))}
    vanished = [r for rel, r in existing.items()
                if rel not in found.entries and r.state not in VANISHED_STATES and not _shielded(rel, found.unlisted)]
    earlier = [r for rel, r in existing.items()
               if r.kind != "dir" and r.state in VANISHED_STATES and not r.vanish_ok and rel not in found.entries]
    went = sorted([r.rel for r in vanished if r.kind != "dir"] + [r.rel for r in earlier])
    files = sum(1 for r in existing.values() if r.kind != "dir")
    accept = False
    if _vanish_trips(len(went), files, not found.entries):
        if confirmed is None or confirmed != _token("vanish", went):
            for rel in went:
                log.warning("Library move of %s: %s is no longer in the library's folder (the move stopped)",
                            move.source, rel)
            raise _Vanish(went, files, not found.entries)
        accept = True
    target_problems = target_problems or {}
    added = changed = 0
    batch: list[dict] = []
    for rel, e in found.entries.items():
        problem = e.problem or target_problems.get(rel)
        row = existing.get(rel)
        ino = _i64(e.ino)
        if row is None:
            batch.append({"move_id": move.id, "rel": rel, "kind": e.kind, "size": e.size, "mtime_ns": e.mtime_ns,
                          "ctime_ns": e.ctime_ns, "ino": ino, "mode": e.mode,
                          "state": FAILED if problem else PENDING, "error": problem})
            added += 1
            if len(batch) >= 2000:
                db.execute(insert(LibraryMoveFile), batch)
                db.commit()
                batch.clear()
            continue
        rid, kind, state = row.id, row.kind, row.state
        # a file or link is the same only with exactly the same size, date, status change time and inode
        same = kind == e.kind and (kind == "dir" or (row.size, row.mtime_ns, row.ctime_ns, row.ino)
                                   == (e.size, e.mtime_ns, e.ctime_ns, ino))
        seen = {"kind": e.kind, "size": e.size, "mtime_ns": e.mtime_ns, "ctime_ns": e.ctime_ns, "ino": ino,
                "mode": e.mode}
        back = state in VANISHED_STATES  # it came back: counted again from now on if it goes again
        if (back or (state == FAILED and row.error == KEPT_RETURNED)) and row.created \
                and row.copy_kind in ("file", "link") and row.copy_kind != e.kind:
            # the name came back as another kind of entry (a folder now) while the new folder holds the kept copy of
            # the file that left under it: that copy may be the only one of those bytes, so it is never dropped to
            # make room; the row waits until the user moves the copy away (``_kind_changed``)
            if state != FAILED or row.error != KEPT_RETURNED or not same:
                db.execute(update(f).where(f.id == rid).values(**seen, state=FAILED, error=KEPT_RETURNED,
                                                               vanish_ok=False))
                changed += 1
                log.warning("Library move of %s: %s is %s in the library's folder again, but the new folder holds the "
                            "kept copy of the file that left under this name; it stays (move it away, then continue)",
                            move.source, rel, e.kind)
            continue
        if problem:
            if state != FAILED or not same:
                db.execute(update(f).where(f.id == rid).values(**seen, state=FAILED, error=problem, vanish_ok=False))
                changed += 1
        elif back or not same or (state == FAILED and kind != "dir"):
            db.execute(update(f).where(f.id == rid).values(**seen, state=PENDING, error=None, vanish_ok=False))
            if state in (VERIFIED, *VANISHED_STATES) or not same:  # a pending file that changed again counts too
                changed += 1
        elif state == FAILED:  # a folder that can be listed now
            db.execute(update(f).where(f.id == rid).values(state=PENDING, error=None))
        elif kind == "dir" and (row.mtime_ns, row.mode) != (e.mtime_ns, e.mode):
            # a folder's date and permissions as they are now (given to its copy right before the switch); not a
            # change of the folder's copy
            db.execute(update(f).where(f.id == rid).values(mtime_ns=e.mtime_ns, mode=e.mode))
    if batch:
        db.execute(insert(LibraryMoveFile), batch)
    for state, error, rows in (
            (KEPT, KEPT_NOTE, [r for r in vanished if r.created and r.state == VERIFIED]),
            (KEPT, KEPT_UNSURE, [r for r in vanished if r.created and r.state != VERIFIED]),
            (GONE, None, [r for r in vanished if not r.created])):
        ids = [r.id for r in rows]
        for i in range(0, len(ids), 500):
            db.execute(update(f).where(f.id.in_(ids[i:i + 500])).values(state=state, error=error, vanish_ok=accept))
        for r in rows:
            if r.kind != "dir":
                log.warning("Library move of %s: %s is no longer in the library's folder; %s", move.source, r.rel,
                            "its copy stays in the new folder" if r.created else "it has no copy in the new folder")
    if accept:  # the user confirmed exactly this set: earlier ones too
        ids = [r.id for r in earlier]
        for i in range(0, len(ids), 500):
            db.execute(update(f).where(f.id.in_(ids[i:i + 500])).values(vanish_ok=True))
    db.commit()
    return {"added": added, "changed": changed, "gone": len(vanished)}


def counts(db: Session, move_id: int) -> dict[str, dict[str, int]]:
    """{state: {"files": n, "bytes": b}} over files and links (folders are not counted)."""
    out: dict[str, dict[str, int]] = {}
    for state, n, size in db.execute(
            select(LibraryMoveFile.state, func.count(), func.coalesce(func.sum(LibraryMoveFile.size), 0))
            .where(LibraryMoveFile.move_id == move_id, LibraryMoveFile.kind != "dir")
            .group_by(LibraryMoveFile.state)):
        out[state] = {"files": int(n), "bytes": int(size or 0)}
    return out


def _alloc(size: int) -> int:
    return -(-max(size, 1) // BLOCK) * BLOCK


def needed_bytes(db: Session, move_id: int) -> int:
    """Room the files still to copy take on the target, rounded up to whole blocks."""
    # a copy already in the new folder (kept from a cut-off or cancelled run, confirmed by its hash before it counts)
    # takes its room already
    return sum(_alloc(s) for (s,) in db.execute(
        select(LibraryMoveFile.size).where(LibraryMoveFile.move_id == move_id, LibraryMoveFile.kind == "file",
                                           LibraryMoveFile.state.in_((PENDING, FAILED)),
                                           ~(LibraryMoveFile.created & LibraryMoveFile.sha256.is_not(None)))))


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def margin(need: int) -> int:
    return max(MARGIN_MIN, int(need * MARGIN_SHARE))


def _run_measure(ctx, db: Session, move: LibraryMove, confirmed: dict | None = None) -> str:
    """Copy mode, step 1 (read-only): the rows of every entry, the size, the free space, the problems."""
    source, target = Path(move.source), Path(move.target)
    ctx.update(message=str(source))

    def refused(message: str, guard: dict | None = None) -> str:
        db.rollback()
        fresh = db.get(LibraryMove, move.id)
        fresh.status, fresh.message, fresh.updated_at = PLANNED, message, utcnow()
        fresh.plan_json = json.dumps({"error": message}, ensure_ascii=False)
        if guard is not None:
            fresh.guard_json = json.dumps({**guard, "confirmed": False}, ensure_ascii=False)
        db.commit()
        log.warning("Library move: measuring %s stopped: %s", source, message)
        from ..jobs import StoppedResult

        return StoppedResult(message)

    recorded = _recorded_root(move)
    try:
        now = root_identity(source, _nested_of(recorded))
    except OSError as exc:
        return refused(f"The library's folder cannot be read: {exc.strerror or exc}")
    if recorded is not None and recorded != now and not _confirmed_identity(confirmed, now):
        # a move taken up again (its copies kept) must not measure an empty folder left by an unmounted disk
        return refused(SOURCE_OTHER, _identity_guard(now))
    found = walk(source, _skip_roots(db, source))
    if found.root_error:
        return refused(f"The library's folder cannot be read: {found.root_error}")
    try:
        if root_identity(source, _nested_of(recorded)) != now:
            return refused(SOURCE_OTHER, _identity_guard(now))
        measured = root_identity(source, found.mounts)  # recorded below, with the mount points met inside
    except OSError as exc:
        return refused(f"The library's folder cannot be read: {exc.strerror or exc}")
    problems = _target_problems(found.entries, target)
    try:
        sync_rows(db, move, found, problems, confirmed=_confirmed_token(confirmed, "vanish"))
    except _Vanish as v:
        return refused(_vanish_message(v), v.guard())
    # a move taken up again: its kept copies are read back like its verified ones (only such a move has any)
    try:
        damaged = _look_at_kept(db, move, read_back=True)
    except _Stop as stop:  # a kept copy could not be read: nothing decided from it
        return refused(str(stop))
    # the files the database lists that are not in the folder: a few were missing before (they stay missing files);
    # many (or all) at once is what a library on a disk that is not mounted looks like, and switching it would
    # leave every item missing: the same rule as for files that vanish during the move, confirmed the same way
    known_absent, known_count = _known_absent(db, move, found)
    if _vanish_trips(len(known_absent), known_count, not found.entries) \
            and _confirmed_token(confirmed, "known") != _token("known", known_absent):
        _log_paths(move, known_absent, "(listed by the library) is not in its folder (the measurement stopped)")
        return refused(KNOWN_ABSENT.format(n=len(known_absent), rel=known_absent[0]), _known_guard(known_absent))
    db.refresh(move)
    move.source_json = json.dumps(measured)  # what every later check compares with (committed with the plan)
    by_state = counts(db, move.id)
    files = sum(v["files"] for k, v in by_state.items() if k not in VANISHED_STATES)
    size = sum(v["bytes"] for k, v in by_state.items() if k not in VANISHED_STATES)
    need = needed_bytes(db, move.id)
    free = _free(target)
    source_dev, target_dev, root_dev = _dev(source), _dev(target), _dev(Path("/"))
    warnings = []
    if target_dev is not None and target_dev == root_dev and source_dev != root_dev:
        warnings.append("The new folder is on the system's own disk, not on the disk the library is on: inside a "
                        "container it would be lost with the next update. Mount a disk there first.")
    if source_dev is not None and source_dev == target_dev:
        warnings.append("The new folder is on the same disk as the library: the files are copied all the same "
                        "(the old copy stays until you remove it), so the disk needs room for both.")
    if known_absent:
        warnings.append(f"{len(known_absent)} files the library lists are not in its folder (first: "
                        f"{known_absent[0]}); they become missing files at the switch")
    damaged_all = list(db.scalars(select(LibraryMoveFile.rel).where(LibraryMoveFile.move_id == move.id,
                                                                    LibraryMoveFile.state == DAMAGED)
                                  .order_by(LibraryMoveFile.rel)))
    if damaged or damaged_all:
        warnings.append(f"{len(damaged_all)} copies kept in the new folder from an earlier attempt changed there since "
                        f"they were written (first: {damaged_all[0]}); they are never deleted, and the copy stops "
                        "before the switch to ask you about them")
    if os.path.ismount(source):
        warnings.append("The library's folder is a mount point: removing the old copy later removes the files in "
                        "it, never the folder itself.")
    plan = {
        "files": files,
        "folders": db.scalar(select(func.count()).where(LibraryMoveFile.move_id == move.id,
                                                       LibraryMoveFile.kind == "dir",
                                                       LibraryMoveFile.state.not_in(VANISHED_STATES))) or 0,
        "bytes": size, "need": need, "free": free, "required": need + margin(need),
        "fits": free >= need + margin(need),
        "same_disk": source_dev is not None and source_dev == target_dev,
        "excluded": found.excluded[:50], "excluded_count": len(found.excluded),
        "unstorable": [{"rel": r, "error": e} for r, e in
                       (found.problems + [(rel, TRACKED_LEFT) for rel in tracked_excluded(db, move)])[:50]],
        "warnings": warnings,
        "measured_at": utcnow().isoformat() + "Z",
    }
    move.plan_json = json.dumps(plan, ensure_ascii=False)
    move.status, move.message, move.updated_at = PLANNED, None, utcnow()
    db.commit()
    log.info("Library move: measured %s: %d files, %d bytes; %d free on %s", source, files, size, free, target)
    return f"Measured {files} files"


MEASURE_FAILED = "The library's folder cannot be read"
KNOWN_ABSENT = ("Stopped: {n} files the library lists are not in its folder (first: {rel}): is its disk mounted? Mount "
                "it and measure again; if they were removed on purpose, confirm it in Admin → Libraries (they become "
                "missing files at the switch)")


def _known_absent(db: Session, move: LibraryMove, found: Walk) -> tuple[list[str], int]:
    """Files the database lists for the library that the measurement's walk did not find (sorted), and how many it
    lists."""
    known = known_files(db, move.library_id, Path(move.source))
    return sorted(rel for rel in known if rel not in found.entries and not _left_behind(rel)
                  and not _shielded(rel, found.unlisted)), len(known)


# --- the user's look at the library's folder: stops that ask for it, and the confirmation ----------------------------

def _guard_of(move: LibraryMove) -> dict:
    try:
        value = json.loads(move.guard_json or "null")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _take_confirmation(db: Session, move: LibraryMove) -> dict | None:
    """At the start of every step of a move's job: the stop the user confirmed (or None). The stop and its
    confirmation are cleared either way: a confirmation counts for the one run that comes right after it, and only
    for the exact stop it was given for (its ``token``: the run derives it again from what it sees and stops again
    when it differs). Any other step (check again, cancel, measure again) only clears it."""
    guard = _guard_of(move)
    if move.guard_json is not None:
        move.guard_json = None
        db.commit()
    return guard if guard.get("confirmed") and guard.get("token") else None


def drop_confirmation(move: LibraryMove) -> None:
    """A request for any other step of the move (continue, check again, measure again, cancel): a confirmation that
    waits for its run is dropped (not committed here); a stop that still waits for the user's look stays shown."""
    if _guard_of(move).get("confirmed"):
        move.guard_json = None


def _identity_guard(now: dict) -> dict:
    return {"kind": "identity", "seen": now, "token": _token("identity", now)}


def _list_guard(kind: str, rels: list[str]) -> dict:
    """A stop about a set of files: the numbers and the first few the page shows, every path (``rels``: the page
    offers them all as a download, ``guard_list``) and the token of exactly that set."""
    return {"kind": kind, "count": len(rels), "first": rels[0] if rels else "", "sample": rels[:SAMPLE],
            "rels": list(rels), "token": _token(kind, rels)}


def _known_guard(rels: list[str]) -> dict:
    return _list_guard("known", rels)


def guard_list(move: LibraryMove) -> list[str] | None:
    """Every path of the stop the page shows (None: the stop is not about files, or there is none)."""
    rels = _guard_of(move).get("rels")
    return [str(r) for r in rels] if isinstance(rels, list) else None


def _log_paths(move: LibraryMove, rels: list[str], what: str) -> None:
    """One warning per path of a stop that asks the user's confirmation: the log names every file it covers."""
    for rel in rels:
        log.warning("Library move of %s: %s %s", move.source, rel, what)


def _confirmed_identity(confirmed: dict | None, now: dict) -> bool:
    """The user confirmed this very folder (the identity the stop showed) as the library's folder."""
    return bool(confirmed) and confirmed.get("kind") == "identity" and confirmed.get("seen") == now \
        and confirmed.get("token") == _token("identity", now)


def _confirmed_token(confirmed: dict | None, kind: str) -> str | None:
    """The token of the stop of ``kind`` the user confirmed for this run, else None."""
    return confirmed.get("token") if confirmed and confirmed.get("kind") == kind else None


def confirm_gone(db: Session, move: LibraryMove, kind: str, count: int, token: str | None) -> str:
    """The user looked at the library's folder after a stop that asked for it and confirms exactly what the page
    showed: the folder is right as it is now ("identity"), or the files the stop listed were removed on purpose
    ("vanish", "known"). ``token`` is the one the stop was issued with: a page showing an older stop is refused.
    Returns the step to queue (the run that was stopped, again). The confirmation covers that stop's exact set of
    files (or folder) only: another set, even as large, or another folder stops the next run again."""
    guard = _guard_of(move)
    if move.mode != MODE_COPY or move.status not in (PLANNED, COPYING) or not guard or guard.get("confirmed"):
        raise MoveConflict("This move is not waiting for a confirmation")
    if guard.get("kind") != kind or int(guard.get("count") or 0) != int(count or 0) \
            or not token or guard.get("token") != token:
        raise MoveConflict("The move changed since the page was shown: look at it again")
    move.guard_json = json.dumps({**guard, "confirmed": True}, ensure_ascii=False)
    move.message, move.updated_at = None, utcnow()
    step = "copy"
    if move.status == PLANNED:
        move.status, step = MEASURING, "measure"
    db.commit()
    log.warning("Library move of %s: the user confirmed %s (%s files) after a stop", move.source,
                {"identity": "the library's folder as it is now", "vanish": "files gone from the library's folder",
                 "known": "files the library lists gone from its folder",
                 "damaged": "the switch with changed kept copies"}.get(kind, kind), count)
    return step


def _vanish_message(v: _Vanish) -> str:
    if v.empty:
        return (f"Stopped: the library's folder is empty, but {v.files} files were measured in it; nothing was "
                "changed. Check the disk (a folder whose disk is not mounted looks like this) and try again; if "
                "the files were removed on purpose, confirm it in Admin → Libraries")
    return (f"Stopped: {v.gone} of {v.files} files are no longer in the library's folder (first: {v.first}); nothing "
            "was changed. Check the disk and try again; if they were removed on purpose, confirm it in Admin → "
            "Libraries")


def blocking_problems(db: Session, move: LibraryMove) -> int:
    """Entries that cannot be copied as they are (failed rows) plus names that cannot even be stored."""
    plan = json.loads(move.plan_json or "{}")
    failed = db.scalar(select(func.count()).where(LibraryMoveFile.move_id == move.id,
                                                  LibraryMoveFile.state == FAILED)) or 0
    return int(failed) + len(plan.get("unstorable") or []) + (1 if plan.get("error") else 0)


def start(db: Session, move: LibraryMove) -> None:
    """The user's confirmation: checked again (problems, free space) and the copy may begin."""
    if move.mode != MODE_COPY or move.status != PLANNED:
        raise MoveConflict("This move is not waiting for a confirmation")
    if blocking_problems(db, move):
        raise MoveError("Some files cannot be moved as they are: fix them (see the list), then measure again")
    need = needed_bytes(db, move.id)
    free = _free(Path(move.target))
    if free < need + margin(need):
        raise MoveError(f"Not enough free space in the new folder: {_gb(free)} free, {_gb(need + margin(need))} needed")
    if not _owns(move):
        raise MoveError("The new folder lost its marker file: cancel this move and start again")
    move.status, move.message, move.updated_at = COPYING, None, utcnow()
    db.commit()
    log.info("Library move: copy of %s to %s started by %s", move.source, move.target, move.by or "?")


# --- the copy -----------------------------------------------------------------------------------------------------

class _Changed(Exception):
    """The source changed while it was read: copied again in a later pass."""


def _sha_fd(fd: int, progress=None) -> str:
    """Reads the open file ``fd`` from the disk (its cached pages dropped first) and hashes it; ``progress`` gets the
    number of bytes of every chunk read."""
    h = hashlib.sha256()
    if hasattr(os, "posix_fadvise"):
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass
    while chunk := os.read(fd, CHUNK):
        h.update(chunk)
        if progress is not None:
            progress(len(chunk))
    return h.hexdigest()


def _sha_of(path: Path) -> str:
    """Reads ``path`` back from the disk (its cached pages dropped first) and hashes it."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        return _sha_fd(fd)
    finally:
        os.close(fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def copy_file(src: Path, temp: Path, progress=None) -> tuple[str, os.stat_result]:
    """Copies ``src`` into the new file ``temp`` (never an existing one), hashing what is read; flushes it, gives it
    the source's mtime and permissions (as far as the target's disk takes them), reads it back from the disk and
    compares. Returns (sha256, source stat). Raises _Changed when the source changed meanwhile; OSError for read/write
    errors (``temp`` removed)."""
    fd_in = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        before = os.fstat(fd_in)
        if not stat.S_ISREG(before.st_mode):
            raise _Changed()
        # the source is only ever opened for reading: its status change time stays as it is (a chmod, a date or a
        # link on it would make every later comparison find it changed)
        fd_out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            h = hashlib.sha256()
            try:
                while chunk := os.read(fd_in, CHUNK):
                    h.update(chunk)
                    _write_all(fd_out, chunk)
                    if progress is not None:
                        progress(len(chunk))
                os.fsync(fd_out)
            finally:
                os.close(fd_out)
            if not unchanged(before, os.fstat(fd_in)):
                raise _Changed()
            for keep in (lambda: os.utime(temp, ns=(before.st_atime_ns, before.st_mtime_ns)),
                         lambda: os.chmod(temp, stat.S_IMODE(before.st_mode))):
                try:
                    keep()
                except OSError:  # a file system without Unix permissions, a share of another user: what it gives
                    pass
            sha = h.hexdigest()
            if _sha_of(temp) != sha:
                raise OSError(errno.EIO, "The copy reads back different from the original")
            if os.lstat(temp).st_size != before.st_size:
                raise OSError(errno.EIO, "The copy has another size than the original")
            return sha, before
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
    finally:
        os.close(fd_in)


def _temp_for(final: Path, row_id: int, token: str) -> Path:
    """The temp file a copy of the row is written into, next to its final name. The name holds the move's own random
    token (also in its marker) and the row id: a file of that name is this move's own leftover, never a stranger's
    (one named like an older pattern, or with another token, is never touched)."""
    return final.parent / f"{TEMP_PREFIX}{token[:16]}-{row_id}.part"


def _placeholder(move: LibraryMove, row_id: int) -> bytes:
    """What a file system without RENAME_NOREPLACE and without hard links gets at the final name while the copy is
    renamed over it (``safe_move.rename_noreplace``): the move's token and the row id, so a crash between the two
    leaves a placeholder the next run can prove its own (``_own_placeholder``)."""
    return f"RealLibrary move placeholder {move.token} {row_id}\n".encode()


def _own_placeholder(final: Path, move: LibraryMove, row) -> bool:
    """``final`` is this move's placeholder for the row (a crash left it): a regular file holding exactly the
    placeholder, or, when the crash came while it was written, an empty or partly written one (its content the start
    of the placeholder) that is the very file the move created: its device and inode were recorded on the row right
    after it was created and before anything was written into it (``placeholder_dev``/``placeholder_ino``). An empty
    file proves nothing by its content, so without that record it is never taken as the move's own; and as a file
    system may give a freed inode number to a new file, an empty one must also still have the status change time the
    placeholder had when it was created (``placeholder_ctime_ns``: anything written into a file, or a new file made
    later at that inode, moves it). A partly written one has the start of the placeholder as its content (its write
    moved that time, so it is proved by the inode and the content). A row recorded by an earlier build without that
    time never proves an empty file: the user is told what to do (``PLACEHOLDER_LEFT``)."""
    want = _placeholder(move, row.id)
    try:
        st = os.lstat(final)
        if not stat.S_ISREG(st.st_mode) or st.st_size > len(want):
            return False
        if st.st_size < len(want):
            recorded = (getattr(row, "placeholder_dev", None), getattr(row, "placeholder_ino", None))
            if None in recorded or recorded != (st.st_dev, _i64(st.st_ino)):
                return False
            if st.st_size == 0 and getattr(row, "placeholder_ctime_ns", None) != st.st_ctime_ns:
                return False
        fd = os.open(final, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            got = os.read(fd, len(want) + 1)
        finally:
            os.close(fd)
        return got == want[:st.st_size] and len(got) == st.st_size
    except OSError:
        return False


def _placeholder_left(final: Path, move: LibraryMove, row_id: int) -> bool:
    """``final`` looks like a placeholder of this move cut off before it was written (empty, or the start of the
    placeholder) without the record that would prove it: the user is told exactly that, never left guessing."""
    want = _placeholder(move, row_id)
    try:
        st = os.lstat(final)
        if not stat.S_ISREG(st.st_mode) or st.st_size >= len(want):
            return False
        with open(final, "rb") as fh:
            return want.startswith(fh.read(len(want)))
    except OSError:
        return False


PLACEHOLDER_LEFT = ("An empty or partly written file is at this name in the new folder ({path}): most likely the "
                    "placeholder this move was writing when the app was cut off, but it cannot be proved to be the "
                    "move's own. If it is empty or holds only \"RealLibrary move placeholder\", delete it, then continue")


class _Run:
    """One copy run: the progress numbers and the checks between two files."""

    def __init__(self, ctx, db: Session, move: LibraryMove, confirmed: dict | None = None):
        self.ctx, self.db, self.move = ctx, db, move
        self.confirmed = confirmed  # the stop the user confirmed before this run (``confirm_gone``)
        self.source, self.target = Path(move.source), Path(move.target)
        self.started = time.monotonic()
        self.copied_bytes = 0
        by_state = counts(db, move.id)
        self.total_files = sum(v["files"] for k, v in by_state.items() if k not in VANISHED_STATES)
        self.total_bytes = sum(v["bytes"] for k, v in by_state.items() if k not in VANISHED_STATES)
        self.done_files = by_state.get(VERIFIED, {}).get("files", 0)
        self.done_bytes = by_state.get(VERIFIED, {}).get("bytes", 0)
        self.current = ""
        self._shown = 0.0
        self._show()

    def _show(self) -> None:
        self._shown = time.monotonic()
        elapsed = max(0.001, time.monotonic() - self.started)
        speed = self.copied_bytes / elapsed if self.copied_bytes else 0
        left = max(0, self.total_bytes - self.done_bytes)
        with _lock:
            _live[self.move.id] = {
                "files_done": self.done_files, "files_total": self.total_files, "bytes_done": self.done_bytes,
                "bytes_total": self.total_bytes, "current": self.current, "speed": int(speed),
                "eta_s": int(left / speed) if speed > 0 else None, "job_id": getattr(self.ctx, "job_id", None),
            }
        self.ctx.update(progress=self.done_files, total=self.total_files, message=self.current or None)

    def add_bytes(self, n: int) -> None:
        self.copied_bytes += n
        self.done_bytes += n
        if time.monotonic() - self._shown >= SHOW_EVERY:  # one big file moves the numbers while it is copied
            self._show()

    def between(self) -> None:
        """Between two files: the user's Stop or an app stop (the rows keep what is done)."""
        self.ctx.yield_point([self.move.id], self.db)

    def check_room(self, size: int) -> None:
        try:
            free = _free(self.target)
        except OSError:
            self.check_target()
            raise
        if free < _alloc(size) + RESERVE:
            raise _Stop(DISK_FULL)

    def check_target(self) -> None:
        try:
            ok = _lkind(self.target) == "dir"
        except OSError:
            ok = False
        if not ok or not _owns(self.move):
            raise _Stop(TARGET_GONE)

    def check_source(self) -> None:
        """The library's folder is still the folder this move measured, and it can be listed; else the run stops
        before anything is decided from what it holds (``SOURCE_GONE``, ``SOURCE_OTHER``). A folder the user
        confirmed after such a stop becomes the measured one."""
        recorded = _recorded_root(self.move)
        if recorded is None:
            raise _Stop(LEGACY)
        try:
            now = root_identity(self.source, _nested_of(recorded))
        except OSError:
            raise _Stop(SOURCE_GONE) from None
        if now == recorded:
            return
        if _confirmed_identity(self.confirmed, now):
            self.move.source_json = json.dumps(now)
            self.db.commit()
            log.warning("Library move of %s: the library's folder is another one on disk than at the measurement; "
                        "the user confirmed it", self.move.source)
            return
        raise _GuardStop(SOURCE_OTHER, _identity_guard(now))


SHOW_EVERY = 1.0  # seconds between two progress updates while a file is copied

DISK_FULL = "Stopped: the new folder is full; free some space, then continue the move in Admin → Libraries"
TARGET_GONE = "Stopped: the new folder is gone; reconnect it, then continue the move in Admin → Libraries"
SOURCE_GONE = "Stopped: the library's folder cannot be read; continue the move in Admin → Libraries when it is back"
SOURCE_OTHER = ("Stopped: the library's folder is not the folder this move started with (another disk, or the empty "
                "folder a disk leaves when it is not mounted); nothing was changed. Mount the disk and try again; if "
                "the folder is right (the disk came back as another device), confirm it in Admin → Libraries")
LEGACY = ("Stopped: this move was started by an earlier version of the app that did not record the library's folder; "
          "cancel it (keep the partial copy) and start the move again into the same folder")
LEGACY_ROWS = ("Stopped: this move was left open by an earlier version of the app in a state this version cannot finish; "
               "cancel it (keep the partial copy) and start the move again into the same folder")


def _legacy_rows(db: Session, move_id: int) -> int:
    """Rows in a shape only an earlier build left (a "gone" row that still claims a copy in the new folder: that
    build dropped such a copy in its next pass, this one keeps it as "kept"). A run never settles them; a new move
    into the same folder takes the cancelled move up again and turns them into kept copies (``create``)."""
    f = LibraryMoveFile
    return db.scalar(select(func.count()).where(f.move_id == move_id, f.state == GONE,
                                                func.coalesce(f.created, False) == True)) or 0  # noqa: E712


class _GuardStop(_Stop):
    """A stop that asks the user to look at the library's folder; ``guard`` is what the page shows and what a
    confirmation covers (``confirm_gone``)."""

    def __init__(self, message: str, guard: dict):
        super().__init__(message)
        self.guard = guard


KEEP_CHANGING = "Stopped: files in the library keep changing; continue the move in Admin → Libraries later"


def _set(db: Session, row_id: int, **values) -> None:
    db.execute(update(LibraryMoveFile).where(LibraryMoveFile.id == row_id).values(**values))
    db.commit()


def _kind_of(st: os.stat_result) -> str:
    return "link" if stat.S_ISLNK(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "dir" \
        if stat.S_ISDIR(st.st_mode) else "other"


def _stamp(st: os.stat_result) -> tuple[int, int, int, int]:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _same_copy(final: Path, row) -> bool:
    """The entry at ``final`` is still exactly what this move recorded writing there: its kind, and for a file or a
    link the size and date read back from the target right after the write (``copy_size``/``copy_mtime_ns``, so a
    target with a coarse clock is compared with what it really stored). Exact, no slack. Says nothing about the
    source: whether the copy is still the source's content is ``_source_unchanged``."""
    kind = getattr(row, "copy_kind", None)
    if not row.created or kind is None:
        return False
    try:
        st = os.lstat(final)
    except OSError:
        return False
    if _kind_of(st) != kind:
        return False
    if kind == "dir":
        return True
    return row.copy_size is not None and (st.st_size, st.st_mtime_ns) == (row.copy_size, row.copy_mtime_ns)


BASIS = ("size", "mtime_ns", "ctime_ns", "ino")  # the source as last seen ...
HASH_BASIS = ("hash_size", "hash_mtime_ns", "hash_ctime_ns", "hash_ino")  # ... and when its hash was taken


def _basis(st: os.stat_result) -> dict:
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns, "ino": _i64(st.st_ino)}


def _source_unchanged(row) -> bool:
    """The source as last seen (size, date, status change time and inode, refreshed by ``lstat`` before this is
    asked) is exactly what it was when ``sha256`` was taken: only then may the copy's hash stand for the source's
    content. A row without the full basis (recorded by an earlier build) is never trusted."""
    seen = tuple(getattr(row, k, None) for k in BASIS)
    then = tuple(getattr(row, k, None) for k in HASH_BASIS)
    return bool(row.sha256) and None not in then and row.copy_kind == row.kind and seen == then


def _hash_of(path: Path, kind: str) -> str | None:
    """SHA-256 of a file's bytes read back from the disk, or of a link's text; None when it cannot be read or is
    not of that kind."""
    try:
        st = os.lstat(path)
        if kind == "link":
            if not stat.S_ISLNK(st.st_mode):
                return None
            return hashlib.sha256(os.readlink(path).encode("utf-8", "surrogateescape")).hexdigest()
        if not stat.S_ISREG(st.st_mode):
            return None
        return _sha_of(path)
    except OSError:
        return None


def _ours(final: Path, row) -> bool:
    """The entry at ``final`` is what this move wrote for ``row`` and may be replaced or removed: still exactly as
    recorded after the write (kind, size, date), or a file or link whose content still has the hash it was written
    with. Anything else may be the user's: never touched. Only ever asked about entries in the new folder."""
    if not row.created:
        return False
    kind = getattr(row, "copy_kind", None) or row.kind
    if kind == "dir":
        try:
            return _lkind(final) == "dir"
        except OSError:
            return False
    if _same_copy(final, row):
        return True
    return bool(row.sha256) and _hash_of(final, kind) == row.sha256


NOT_OURS = ("A file of this name in the new folder changed since this move wrote it: it is never replaced; remove or "
            "rename it, then continue")
FORGET_COPY = dict(created=False, copy_kind=None, copy_size=None, copy_mtime_ns=None, sha256=None, hash_size=None,
                   hash_mtime_ns=None, hash_ctime_ns=None, hash_ino=None, hashed_at_ns=None)


def _drop_own(final: Path, row) -> str | None:
    """Removes what this move put at ``final`` for ``row`` (its source left the library, or became another kind of
    entry): a file or link only while ``_ours`` holds, a folder only when it is empty (never a tree). Returns None
    when nothing of this move is left there, else why the entry stays. Only "no such entry" counts as nothing left:
    an entry that cannot be looked at stays recorded."""
    try:
        there = _lkind(final)
    except OSError as exc:
        return f"Cannot be looked at in the new folder: {exc.strerror or exc}"
    if there is None:
        return None
    kind = getattr(row, "copy_kind", None) or row.kind
    if kind == "dir":
        if there != "dir":
            return "A folder this move made is something else now: it stays"
        try:
            final.rmdir()
        except OSError:
            return "A folder this move made is not empty: it stays"
        return None
    if not _ours(final, row):
        return "Changed since this move wrote it: it stays"
    try:
        final.unlink()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"Cannot be removed: {exc.strerror or exc}"
    return None


KEPT_INSIDE = ("This folder is something else in the library's folder now, but its copy in the new folder holds copies "
               "of files that left the library (kept, never deleted by the move): move them out of the new folder, "
               "then continue")


def _kind_changed(run: _Run, row: LibraryMoveFile, final: Path) -> bool:
    """The source entry became another kind (a folder now a file, a file now a folder) since this move wrote its
    copy: the copy of the old kind is dropped first. False (row failed) when it cannot be. The kept copy of a file
    that left the library is never dropped this way (``KEPT_RETURNED``): the row waits until the user moved it away."""
    if row.error == KEPT_RETURNED and row.created and row.copy_kind != row.kind:
        try:
            there = _lkind(final)
        except OSError as exc:
            _cannot_look(run, row.id, "in the new folder", exc)
            return False
        if there is not None:
            _set(run.db, row.id, state=FAILED, error=KEPT_RETURNED)
            return False
        _set(run.db, row.id, error=None, **FORGET_COPY)  # the user moved the kept copy away: nothing of ours there
        run.db.refresh(row)
        return True
    if not row.created or not row.copy_kind or row.copy_kind == row.kind:
        return True
    why = _drop_own(final, row)
    if why:
        run.check_target()
        kept_inside = row.copy_kind == "dir" and run.db.scalar(select(LibraryMoveFile.id).where(
            LibraryMoveFile.move_id == run.move.id, LibraryMoveFile.state == KEPT,
            func.substr(LibraryMoveFile.rel, 1, len(row.rel) + 1) == row.rel + "/").limit(1)) is not None
        _set(run.db, row.id, state=FAILED, error=KEPT_INSIDE if kept_inside else
             f"Its old copy in the new folder (another kind of entry) cannot be removed: {why}")
        return False
    _set(run.db, row.id, **FORGET_COPY)
    run.db.refresh(row)
    return True


def _record_copy(db: Session, row_id: int, path: Path, **values) -> None:
    """Notes what the target holds at ``path`` for the row (read back with ``lstat``) together with ``values``."""
    st = os.lstat(path)
    _set(db, row_id, copy_kind=_kind_of(st), copy_size=st.st_size, copy_mtime_ns=st.st_mtime_ns, **values)


# what ``_record_copy`` writes for a fresh copy: given back as it was when the copy does not get its name
RECORD = ("created", "copy_kind", "copy_size", "copy_mtime_ns", "sha256", *BASIS, *HASH_BASIS, "hashed_at_ns")


def _cannot_look(run: _Run, row_id: int, where: str, exc: OSError) -> None:
    """An entry that cannot be looked at (no permission, an I/O error) is neither there nor gone: the row fails with
    the reason and keeps its record; a vanished target or source folder stops the run instead."""
    run.check_target()
    run.check_source()
    _set(run.db, row_id, state=FAILED, error=f"Cannot be looked at {where}: {exc.strerror or exc}")


VANISHED = "Not in the library's folder any more: the next comparison decides"


def _copy_row(run: _Run, row: LibraryMoveFile) -> None:
    """Copies one entry (or confirms an earlier copy). An entry that left the source is never worked on: its copy, if
    this move made one, stays in the new folder (``KEPT``)."""
    db, src, final = run.db, run.source / row.rel, run.target / row.rel
    if row.state in VANISHED_STATES:
        return
    if row.kind == "dir":
        if not _kind_changed(run, row, final):
            return
        try:
            there = _lkind(final)
        except OSError as exc:
            _cannot_look(run, row.id, "in the new folder", exc)
            return
        if there == "link":  # never followed: files would land wherever it points
            _set(db, row.id, state=FAILED, error="A link of this name is in the new folder and was not written by "
                                                 "this move: it is never replaced")
            return
        if there == "dir":
            _set(db, row.id, state=VERIFIED, error=None)
            return
        if there is not None:
            _set(db, row.id, state=FAILED, error="A file of this name is already in the new folder and was not "
                                                 "written by this move: it is never replaced")
            return
        try:
            final.mkdir()
        except OSError as exc:
            run.check_target()
            _set(db, row.id, state=FAILED, error=f"The folder cannot be created: {exc.strerror or exc}")
            return
        _set(db, row.id, state=VERIFIED, error=None, created=True, copy_kind="dir")
        return
    if row.kind == "other":
        _set(db, row.id, state=FAILED, error=row.error or "Not a file, folder or link (a device or a pipe)")
        return
    try:
        st = os.lstat(src)
    except (FileNotFoundError, NotADirectoryError):  # gone, or a folder on its way became a file
        # never decided here: a vanished disk looks exactly like this. The row waits for the next comparison
        # (``sync_rows``: the measured folder, whole, and the mass-vanish rule); its copy stays until then
        run.check_source()
        _set(db, row.id, state=PENDING, error=VANISHED)
        return
    except OSError as exc:
        run.check_source()
        _set(db, row.id, state=FAILED, error=f"Cannot be read: {exc.strerror or exc}")
        return
    kind = _kind_of(st)
    if kind != row.kind or any(getattr(row, k) != v for k, v in _basis(st).items()):
        # a folder now: pending (the next comparison lists what it holds, the next pass makes it); a device: failed
        _set(db, row.id, kind=kind, **_basis(st), mode=stat.S_IMODE(st.st_mode),
             state=FAILED if kind == "other" else PENDING,
             error="Not a file, folder or link (a device or a pipe)" if kind == "other" else None)
        db.refresh(row)
        if kind not in ("file", "link"):
            return
    if not _kind_changed(run, row, final):
        return
    try:
        exists = _lkind(final) is not None
    except OSError as exc:
        _cannot_look(run, row.id, "in the new folder", exc)
        return
    if exists and row.created and _own_placeholder(final, run.move, row):
        # a run cut off while the copy was renamed over its placeholder (a file system without RENAME_NOREPLACE and
        # hard links): the placeholder holds this move's token and row id, it is nobody else's
        try:
            final.unlink()
        except OSError as exc:
            _cannot_look(run, row.id, "in the new folder", exc)
            return
        exists = False
    if exists and not row.created:
        _set(db, row.id, state=FAILED, error="A file of this name is already in the new folder and was not "
                                             "written by this move: it is never replaced")
        return
    if exists and _source_unchanged(row):
        # copied before a stop, a restart or a cancel, from the source exactly as it is now: the copy there is read
        # back and must have the hash taken from that source (a link: the source's text is compared too)
        try:
            seen = os.lstat(final)
            good = _hash_of(final, row.kind) == row.sha256 and _stamp(os.lstat(final)) == _stamp(seen)
        except OSError:
            good = False
        if good and row.kind == "link":
            good = _hash_of(src, "link") == row.sha256
        if good:
            if row.kind == "file":
                iostats.record("full_hash", read=seen.st_size)
            # the date and size noted are those of the bytes just read (unchanged while they were read)
            _set(db, row.id, copy_kind=_kind_of(seen), copy_size=seen.st_size, copy_mtime_ns=seen.st_mtime_ns,
                 state=VERIFIED, error=None)
            run.done_bytes += row.size
            return
    if row.kind == "link":
        problem = _link_problem(src, run.source)
        if problem:
            _set(db, row.id, state=FAILED, error=problem)
            return
    if exists and not _ours(final, row):
        # a kept partial copy (a cancelled move taken up again, a stop) may have been changed by hand meanwhile
        _set(db, row.id, state=FAILED, error=PLACEHOLDER_LEFT.format(path=final)
             if _placeholder_left(final, run.move, row.id) else NOT_OURS)
        return
    try:
        folder_ok = _lkind(final.parent) == "dir"
    except OSError as exc:
        _cannot_look(run, row.id, "in the new folder", exc)
        return
    if not folder_ok:
        run.check_target()
        _set(db, row.id, state=FAILED, error="Its folder is missing in the new folder")
        return
    run.check_room(row.size if row.kind == "file" else 0)
    temp = _temp_for(final, row.id, run.move.token)
    bytes_before = run.done_bytes
    try:
        if _lkind(temp) is not None:
            temp.unlink()  # a temp of this row from a run that was cut off (a folder of that name: fails the row)
        hashed_at = time.time_ns()  # the read begins: a later write within the same clock tick is looked for
        if row.kind == "link":
            text_ = os.readlink(src)
            os.symlink(text_, temp)
            again = os.lstat(src)
            if not stat.S_ISLNK(again.st_mode) or os.readlink(src) != text_:
                temp.unlink()
                raise _Changed()
            sha, basis = hashlib.sha256(text_.encode("utf-8", "surrogateescape")).hexdigest(), _basis(again)
        else:
            sha, before = copy_file(src, temp, run.add_bytes)
            basis = _basis(before)
            # Source read, destination write and verification read. No extra stat on the disks.
            iostats.record("file_move", read=before.st_size * 2, written=before.st_size)
    except _Changed:
        db.rollback()
        run.done_bytes = bytes_before
        _set(db, row.id, state=PENDING, error="Changed while it was copied: copied again later")
        return
    except OSError as exc:
        run.done_bytes = bytes_before
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise _Stop(DISK_FULL) from None
        run.check_target()
        run.check_source()
        _set(db, row.id, state=FAILED, error=f"Cannot be copied: {exc.strerror or exc}")
        return
    # The order is what keeps a crash safe. The copy is recorded BEFORE it gets its real name: a run cut off right
    # after the rename finds a file this move wrote (recognised by the record, confirmed by its hash), never a
    # stranger that would block the move for good. When the rename does not happen (a file of that name appeared, an
    # error), the record written for the temp is taken back at once (``undo``): the previous record, or none when the
    # move's own outdated copy was removed for this one, so the row never claims a file at the final name that this
    # move did not put there. The one window left is a crash between the record and the rename: the row then
    # describes a temp that never got the name, and only a file someone puts at that name at that very moment, with
    # exactly the temp's size and nanosecond date, would be taken for the move's.
    undo = {k: getattr(row, k) for k in RECORD}
    try:
        if exists:  # this move's own outdated or damaged copy, before the new hash is noted
            if not _ours(final, row):  # asked again: the copy above may have taken hours
                temp.unlink(missing_ok=True)
                _set(db, row.id, state=FAILED, error=NOT_OURS)
                return
            final.unlink()
            undo.update(FORGET_COPY)  # nothing of this move is at the final name now
        _record_copy(db, row.id, temp, sha256=sha, **basis, hash_size=basis["size"], hash_mtime_ns=basis["mtime_ns"],
                     hash_ctime_ns=basis["ctime_ns"], hash_ino=basis["ino"], hashed_at_ns=hashed_at, created=True)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        run.check_target()
        _set(db, row.id, **undo, state=FAILED, error=f"Cannot be put in place: {exc.strerror or exc}")
        return
    def reserved(st: os.stat_result) -> None:
        # the placeholder was just created and nothing is written into it yet: its identity is recorded first, so
        # an empty or half-written placeholder left by a crash is provably this move's own (``_own_placeholder``)
        _set(db, row.id, placeholder_dev=st.st_dev, placeholder_ino=_i64(st.st_ino),
             placeholder_ctime_ns=st.st_ctime_ns)

    try:
        rename_noreplace(temp, final, placeholder=_placeholder(run.move, row.id), on_reserve=reserved)
    except FileExistsError:
        temp.unlink(missing_ok=True)
        _set(db, row.id, **undo, placeholder_dev=None, placeholder_ino=None, placeholder_ctime_ns=None,
             state=FAILED,
             error="A file of this name appeared in the new folder meanwhile (or "
                                                     "the new folder ignores upper/lower case): it is never replaced")
        return
    except OSError as exc:
        temp.unlink(missing_ok=True)
        _set(db, row.id, **undo, placeholder_dev=None, placeholder_ino=None, placeholder_ctime_ns=None,
             state=FAILED,
             error=f"Cannot be put in place: {exc.strerror or exc}")
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise _Stop(DISK_FULL) from None
        run.check_target()
        return
    fsync_dir(final.parent)
    if db.scalar(select(LibraryMoveFile.placeholder_ino).where(LibraryMoveFile.id == row.id)) is not None:
        _set(db, row.id, placeholder_dev=None, placeholder_ino=None, placeholder_ctime_ns=None)  # renamed over: nothing of it is left
    db.refresh(row)
    if not _same_copy(final, row):  # the target changed the entry on the rename: confirmed by its hash next pass
        _set(db, row.id, state=PENDING, error="The copy changed when it was put in place: checked again")
        return
    _set(db, row.id, state=VERIFIED, error=None)


def _todo(db: Session, move_id: int) -> list[int]:
    """Rows to work on: folders (parents before children), then files by path. Entries that left the source are not
    worked on (their copies stay)."""
    rows = list(db.execute(select(LibraryMoveFile.id, LibraryMoveFile.kind, LibraryMoveFile.rel)
                           .where(LibraryMoveFile.move_id == move_id, LibraryMoveFile.state.in_((PENDING, FAILED)))))
    return [r[0] for r in sorted(rows, key=lambda r: (r[1] != "dir", r[2]))]


def _unsettled(db: Session, move_id: int) -> int:
    """Rows that keep the library from switching: anything not verified (pending, failed; folders included), a
    "gone" row that still claims a copy (never left so: a copy of a vanished entry is "kept"), and a verified file or
    link whose record is incomplete or whose hash basis does not describe the source as last seen (never left so by
    the copy; counted to be sure). Kept copies of vanished entries do not block: they are in the new folder (a
    changed one, ``DAMAGED``, is refused by ``switch_problem`` until confirmed). Every
    clause is NULL-safe (a NULL never hides a row: ``IS DISTINCT FROM``, ``coalesce``). Zero means every entry still
    in the source is proved in the new folder."""
    f = LibraryMoveFile
    created = func.coalesce(f.created, False) == True  # SQL: a NULL counts as not created
    return db.scalar(select(func.count()).where(
        f.move_id == move_id,
        f.state.is_(None) | f.state.not_in((VERIFIED, GONE, KEPT, DAMAGED)) | ((f.state == GONE) & created)
        | ((f.state == VERIFIED) & f.kind.is_distinct_from("dir") & _unproved()),
    )) or 0


def _unproved():
    """SQL: a file or link row whose copy record or hash basis is incomplete or does not describe the source as
    last seen (NULL-safe: ``IS DISTINCT FROM``)."""
    f = LibraryMoveFile
    created = func.coalesce(f.created, False) == True  # SQL: a NULL counts as not created
    return (f.sha256.is_(None) | f.copy_size.is_(None) | f.copy_mtime_ns.is_(None)
            | f.hash_size.is_(None) | f.hash_mtime_ns.is_(None) | f.hash_ctime_ns.is_(None) | f.hash_ino.is_(None)
            | f.hash_size.is_distinct_from(f.size) | f.hash_mtime_ns.is_distinct_from(f.mtime_ns)
            | f.hash_ctime_ns.is_distinct_from(f.ctime_ns) | f.hash_ino.is_distinct_from(f.ino)
            | f.copy_kind.is_distinct_from(f.kind) | ~created)


def _demote_unproved(db: Session, move_id: int) -> int:
    """A verified file or link whose record does not prove it (a row recorded by an earlier build without the status
    change time and inode, or any other gap) goes back to pending with its hash basis cleared: the next pass copies
    it for real (the copy there is the move's own and is replaced), never confirms it. Returns how many."""
    f = LibraryMoveFile
    n = db.execute(update(f).where(f.move_id == move_id, f.state == VERIFIED, f.kind.is_distinct_from("dir"),
                                   _unproved())
                   .values(state=PENDING, hash_size=None, hash_mtime_ns=None, hash_ctime_ns=None, hash_ino=None,
                           error="Not proved by its record: copied again"),
                   execution_options={"synchronize_session": False}).rowcount
    db.commit()
    return n or 0


def _copy_pass(run: _Run, failed_too: bool = True) -> int:
    """Works through every row not verified yet; returns how many failed (rows left pending, e.g. files that
    changed while they were read, are counted by ``_unsettled``: the caller copies them again)."""
    run.check_source()
    for rid in _todo(run.db, run.move.id):
        row = run.db.get(LibraryMoveFile, rid, populate_existing=True)
        if row is None or (row.state == FAILED and not failed_too):
            continue
        run.current = row.rel
        run._show()
        was = row.state
        _copy_row(run, row)
        if row.kind != "dir":
            now = run.db.scalar(select(LibraryMoveFile.state).where(LibraryMoveFile.id == rid))
            run.done_files += (now == VERIFIED) - (was == VERIFIED)
        run.between()
    run.current = ""
    run._show()
    return run.db.scalar(select(func.count()).where(LibraryMoveFile.move_id == run.move.id,
                                                    LibraryMoveFile.state == FAILED)) or 0


def _check_copies(run: _Run) -> int:
    """Every verified copy is still in the new folder exactly as it was written (``lstat`` only: kind, size and the
    date read back after the write); anything else (also an entry that cannot be looked at) goes back to pending and
    is confirmed by its hash or copied again. Returns how many went back."""
    db = run.db
    back = []
    for row in db.execute(select(LibraryMoveFile.id, LibraryMoveFile.rel, LibraryMoveFile.kind,
                                 LibraryMoveFile.created, LibraryMoveFile.copy_kind, LibraryMoveFile.copy_size,
                                 LibraryMoveFile.copy_mtime_ns)
                          .where(LibraryMoveFile.move_id == run.move.id, LibraryMoveFile.state == VERIFIED)):
        final = run.target / row.rel
        if row.kind == "dir":
            try:
                ok = _lkind(final) == "dir"
            except OSError:
                ok = False
        else:
            ok = _same_copy(final, row)
        if not ok:
            back.append(row.id)
    for i in range(0, len(back), 500):
        db.execute(update(LibraryMoveFile).where(LibraryMoveFile.id.in_(back[i:i + 500]))
                   .values(state=PENDING, error="Missing or changed in the new folder: checked again"))
    db.commit()
    # the kept copies (their sources left the library) are looked at the same way (``_look_at_kept``)
    _look_at_kept(db, run.move)
    return len(back)


KEPT_UNREADABLE = ("Stopped: {n} copies kept in the new folder of files that left the library's folder could not be "
                   "read (first: {rel}); nothing was changed for them and nothing was deleted. Try again when the new "
                   "folder can be read (the app log names the reason for each)")


def _read_copy(final: Path, st: os.stat_result, kind: str) -> str | None:
    """The SHA-256 of the copy at ``final`` read back from the disk (a link: of its text), or None when it is not
    the entry ``st`` described (another kind, swapped, or changed while it was read: a mismatch). A read error is
    raised (it proves nothing either way)."""
    if _kind_of(st) != kind:
        return None
    if kind == "link":
        return hashlib.sha256(os.readlink(final).encode("utf-8", "surrogateescape")).hexdigest()
    fd = os.open(final, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if _stamp(os.fstat(fd)) != _stamp(st):
            return None
        iostats.record("full_hash")
        got = _sha_fd(fd)
        if _stamp(os.fstat(fd)) != _stamp(st):
            return None
        return got
    finally:
        os.close(fd)


def _look_at_kept(db: Session, move: LibraryMove, read_back: bool = False) -> list[str]:
    """Every kept copy (its source left the library, so nothing can copy it again) is looked at like a verified copy:
    it must still be in the new folder exactly as this move wrote it (kind, and for a file or link the size and date
    read back after the write); with ``read_back`` its bytes (a link: its text) are read back from the disk and
    compared with the recorded SHA-256 too, as "Check again" and a reopened move do for verified copies. A copy that
    is no longer there is not claimed (the row becomes "gone"); one that no longer matches becomes "damaged": never
    deleted, never taken as good, named in the log, and the switch waits for the user's confirmation
    (``_damaged_check``). "Damaged" is not for good: with ``read_back`` a damaged copy is read again too, and one
    whose bytes have the recorded SHA-256 again (repaired by the user, or hit by a passing fault) is kept again, its
    size and date as found now recorded, and a confirmation it had is dropped (no longer needed). A copy that cannot
    be looked at or read (an error, not a mismatch) proves nothing: its row stays as it is, and once the others are
    done the run stops (``KEPT_UNREADABLE``, every path and reason in the log). A folder holds no bytes of its own:
    one that is not a folder any more is simply not claimed. Only while the new folder carries this move's marker,
    before and after the look: an unmounted new disk (an empty folder at its place) proves nothing, so then no
    record changes. Returns the paths that are damaged after the look (with ``read_back``: also those that stayed
    damaged; without it: those found damaged now), committed."""
    f = LibraryMoveFile
    target = Path(move.target)
    damaged, gone, unreadable = [], [], []
    if not _owns(move):
        return damaged
    rows = db.execute(select(f.id, f.rel, f.kind, f.state, f.created, f.copy_kind, f.copy_size, f.copy_mtime_ns,
                             f.sha256, *(getattr(f, k) for k in BASIS + HASH_BASIS))
                      .where(f.move_id == move.id, f.state.in_((KEPT, DAMAGED)))).all()
    for row in rows:
        final = target / row.rel
        try:
            st = os.lstat(final)
        except (FileNotFoundError, NotADirectoryError):
            gone.append(row)
            continue
        except OSError as exc:  # proves nothing: the row stays as it is
            unreadable.append((row.rel, f"it cannot be looked at ({exc.strerror or exc})"))
            continue
        if row.copy_kind == "dir":
            if _kind_of(st) != "dir":
                gone.append(row)
            continue
        if row.state == DAMAGED:
            if not read_back:
                continue
            try:
                got = _read_copy(final, st, row.copy_kind) if row.created and row.sha256 else None
            except OSError as exc:
                unreadable.append((row.rel, f"it cannot be read ({exc.strerror or exc})"))
                continue
            if got is not None and got == row.sha256:
                db.execute(update(f).where(f.id == row.id).values(
                    state=KEPT, error=KEPT_NOTE if _source_unchanged(row) else KEPT_UNSURE, copy_size=st.st_size,
                    copy_mtime_ns=st.st_mtime_ns))
                log.warning("Library move of %s: the kept copy of %s in %s reads back as written again: kept",
                            move.source, row.rel, target)
            else:
                damaged.append(row.rel)
            continue
        why = None
        if not row.created or _kind_of(st) != row.copy_kind or row.copy_size is None \
                or (st.st_size, st.st_mtime_ns) != (row.copy_size, row.copy_mtime_ns):
            why = "its kind, size or date changed"
        elif read_back:
            try:
                got = _read_copy(final, st, row.copy_kind)
            except OSError as exc:
                unreadable.append((row.rel, f"it cannot be read ({exc.strerror or exc})"))
                continue
            if got != row.sha256:
                why = "its content differs from what was written"
        if why:
            db.execute(update(f).where(f.id == row.id).values(state=DAMAGED, error=DAMAGED_NOTE))
            damaged.append(row.rel)
            log.warning("Library move of %s: %s left the library, and its kept copy in %s no longer matches what the "
                        "move wrote: %s; it stays, and the switch waits for a confirmation", move.source, row.rel,
                        target, why)
    if not _owns(move):  # the new folder went away during the look: nothing seen in it counts
        db.rollback()
        return []
    for row in gone:
        db.execute(update(f).where(f.id == row.id).values(state=GONE, error=None, **FORGET_COPY))
        log.warning("Library move of %s: %s left the library and its copy is no longer in %s", move.source, row.rel,
                    target)
    db.commit()
    if unreadable:
        for rel, why in unreadable:
            log.warning("Library move of %s: the kept copy of %s in %s: %s; nothing was changed for it", move.source,
                        rel, target, why)
        raise _Stop(KEPT_UNREADABLE.format(n=len(unreadable), rel=unreadable[0][0]))
    return damaged


def _recheck_recent(run: _Run) -> int:
    """Verified files whose source date lies within ``RECENT_NS`` of the moment their hash was taken (or after it)
    could have been rewritten since within the same clock tick, with the same size, date and status change time:
    their source is read again and its hash compared. Every verified link's text is compared too (a readlink: cheap).
    A difference sends the row back to pending and clears its hash basis (copied again); a match moves the moment
    forward. Returns how many went back."""
    db, back = run.db, 0
    f = LibraryMoveFile
    rows = list(db.execute(select(f.id, f.rel, f.kind, f.sha256, f.size, f.mtime_ns, f.ctime_ns, f.ino)
                           .where(f.move_id == run.move.id, f.state == VERIFIED,
                                  (f.kind == "link")
                                  | ((f.kind == "file")
                                     & (f.hash_mtime_ns.is_(None) | f.hashed_at_ns.is_(None)
                                        | (f.hash_mtime_ns >= f.hashed_at_ns - RECENT_NS))))))
    for rid, rel, kind, sha, size, mtime, ctime, ino in rows:
        run.between()  # the user's Stop is heard here too (a few big files written just now take a while)
        src = run.source / rel
        at = time.time_ns()
        try:
            before = os.lstat(src)
            got = _hash_of(src, kind) if kind == "link" else _sha_of(src)
            after = os.lstat(src)
        except OSError:
            got = before = after = None
        if kind == "file":
            iostats.record("full_hash")
        seen = (size, mtime, ctime, ino)
        same = got == sha and before is not None and tuple(_basis(before).values()) == seen \
            and tuple(_basis(after).values()) == seen
        if same:
            _set(db, rid, hashed_at_ns=at)
        else:
            # the hash no longer describes the source: a real copy follows, never a confirmation of the old one
            _set(db, rid, state=PENDING, hash_size=None, hash_mtime_ns=None, hash_ctime_ns=None, hash_ino=None,
                 error="Changed in the library since it was copied: copied again")
            back += 1
    return back


UNLISTED = ("Stopped: the folder \"{rel}\" in the library cannot be read ({reason}); nothing was changed. Make it "
            "readable again, then continue the move in Admin → Libraries")


def _sync_source(run: _Run) -> int:
    """The source walked again and the rows brought in line (``sync_rows``), only from the measured folder: its
    identity is checked before and after the walk, a folder that cannot be listed stops the run (what it holds is
    unknown), and the mass-vanish rule stops it when too many files would go at once."""
    run.check_source()
    found = walk(run.source, _skip_roots(run.db, run.source))
    if found.root_error:
        raise _Stop(SOURCE_GONE)
    run.check_source()  # the folder did not change under the walk
    if found.unlisted:
        rel = min(found.unlisted)
        raise _Stop(UNLISTED.format(rel=rel, reason=found.unlisted[rel]))
    if found.problems:
        raise _Stop(f"Stopped: {len(found.problems)} files could not be copied; see Admin → Libraries")
    try:
        got = sync_rows(run.db, run.move, found, _target_problems(found.entries, run.target),
                        confirmed=_confirmed_token(run.confirmed, "vanish"))
    except _Vanish as v:
        raise _GuardStop(_vanish_message(v), v.guard()) from None
    if _confirmed_token(run.confirmed, "vanish"):
        run.confirmed = None  # a confirmation lets one comparison go: what vanishes later asks again
    return got["added"] + got["changed"] + got["gone"]


def _settle(run: _Run) -> int:
    """One final comparison: the source walked again (new, changed, vanished entries), every verified copy looked
    at in the target, recently written sources read again; plus every row still not settled. Zero: nothing to do."""
    return _sync_source(run) + _check_copies(run) + _demote_unproved(run.db, run.move.id) + _recheck_recent(run) \
        + _unsettled(run.db, run.move.id)


def _settle_dirs(run: _Run, undo: bool = False) -> None:
    """The folders the move made (``created``) get the source folders' dates and permissions (deepest first; best
    effort); a folder that was in the new folder before the move reached it keeps its own. Run only after the last
    check that can refuse the switch, right before it: nothing is written into them afterwards (a read-only source
    folder's mode would refuse a later write of the move into its copy). ``undo``: a switch refused after all gives
    them back the owner's read, write and search permission, so a later run can still write into them. Never through
    a link."""
    rows = run.db.execute(select(LibraryMoveFile.rel, LibraryMoveFile.mtime_ns, LibraryMoveFile.mode).where(
        LibraryMoveFile.move_id == run.move.id, LibraryMoveFile.kind == "dir", LibraryMoveFile.state == VERIFIED,
        LibraryMoveFile.created))
    real_target = _real(run.target)
    for rel, mtime, mode in sorted(rows, key=lambda r: -r[0].count("/")):
        folder = run.target / rel
        try:
            if _lkind(folder) != "dir" or _real(folder) != _real_child(real_target, rel):
                continue
            if undo:
                os.chmod(folder, stat.S_IMODE(os.lstat(folder).st_mode) | stat.S_IRWXU)
                continue
            os.utime(folder, ns=(mtime, mtime), follow_symlinks=False)
            if mode:
                os.chmod(folder, mode)
        except (OSError, NotImplementedError):
            pass


def _drop_temps(db: Session, move: LibraryMove) -> list[dict]:
    """Removes this move's temp files (``.rc-move-<row id>.part`` next to each entry's place, left by a run that was
    cut off) from the new folder, found by this move's own row ids, never by a pattern: a file or a link of that name
    goes, anything else (a folder, a name reached through a link) stays and is returned."""
    target = Path(move.target)
    real_target = _real(target)
    kept = []
    for rid, rel in db.execute(select(LibraryMoveFile.id, LibraryMoveFile.rel)
                               .where(LibraryMoveFile.move_id == move.id, LibraryMoveFile.kind != "dir")):
        temp = _temp_for(target / rel, rid, move.token)
        try:
            kind = _lkind(temp)
            if kind is None:
                continue
            if kind not in ("file", "link") or _real(temp.parent) != _real_child(real_target, rel).parent:
                kept.append({"rel": os.path.relpath(temp, target), "error": "Not a temp file of this move: kept"})
                continue
            temp.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            kept.append({"rel": os.path.relpath(temp, target), "error": exc.strerror or str(exc)})
    return kept


KNOWN_GONE = ("Stopped: {n} files the library lists are no longer in its folder (first: {rel}); the library was not "
              "switched. Check the disk and try again; if they were removed on purpose, confirm it in Admin → "
              "Libraries (they become missing files)")
KNOWN_NOT_COPIED = ("Stopped: {n} files the library lists are not in the new folder (first: {rel}); the library was "
                    "not switched. Continue the move to compare again")
KNOWN_UNREADABLE = "Stopped: a file the library lists cannot be looked at ({rel}: {reason}); the library was not switched"
DAMAGED_STOP = ("Stopped: {n} files left the library's folder during the move and the copies kept of them in the new "
                "folder changed since they were written (first: {rel}); the library was not switched and nothing was "
                "deleted. Look at them; to switch with these copies as they are, confirm it in Admin → Libraries "
                "(files the library lists among them become missing files)")


def _damaged_seen(target: Path, rels: list[str]) -> list:
    """Each damaged copy as it is now (path, size, date in nanoseconds; None for both when it cannot be looked at):
    what a confirmation of the damaged copies covers."""
    seen = []
    for rel in rels:
        try:
            st = os.lstat(target / rel)
            seen.append([rel, st.st_size, st.st_mtime_ns])
        except OSError:
            seen.append([rel, None, None])
    return seen


def drop_damaged_ok(db: Session, move: LibraryMove) -> None:
    """A move cancelled or taken up again: the confirmations given for its damaged copies are dropped (not
    committed here); a later switch asks again about every damaged copy as it is then."""
    db.execute(update(LibraryMoveFile).where(LibraryMoveFile.move_id == move.id, LibraryMoveFile.state == DAMAGED,
                                             LibraryMoveFile.error == DAMAGED_OK).values(error=DAMAGED_NOTE))


def _damaged_check(run: _Run) -> list[str]:
    """Right before the switch: kept copies that no longer match what this move wrote (``DAMAGED``) are the only
    copies left of files that left the library, so they are never deleted and never switched onto silently. The run
    stops naming every one (``DAMAGED_STOP``, each in the log) until the user confirms exactly that set, each copy
    as it is now: the token covers every path with its size and date (``_damaged_seen``), so a copy changed or
    swapped after the confirmation asks again. The confirmation is noted on the rows (``DAMAGED_OK``: a later stop of
    the same move asks only about others; a cancel or the move taken up again drops it, ``drop_damaged_ok``). Returns
    every damaged copy's path (all confirmed by then): those the library lists become missing files at the switch."""
    db, move = run.db, run.move
    f = LibraryMoveFile
    rows = db.execute(select(f.rel, f.error).where(f.move_id == move.id, f.state == DAMAGED).order_by(f.rel)).all()
    ask = [rel for rel, error in rows if error != DAMAGED_OK]
    if ask:
        token = _token("damaged", _damaged_seen(run.target, ask))
        if _confirmed_token(run.confirmed, "damaged") != token:
            _log_paths(move, ask, "left the library, and its kept copy in the new folder changed since it was "
                                  "written (the move stopped before the switch)")
            raise _GuardStop(DAMAGED_STOP.format(n=len(ask), rel=ask[0]), {**_list_guard("damaged", ask),
                                                                           "token": token})
        for i in range(0, len(ask), 500):
            db.execute(update(f).where(f.move_id == move.id, f.state == DAMAGED, f.rel.in_(ask[i:i + 500]))
                       .values(error=DAMAGED_OK))
        db.commit()
        log.warning("Library move of %s: the user confirmed the switch with %d changed kept copies", move.source,
                    len(ask))
    return [rel for rel, _error in rows]


def _known_check(run: _Run) -> list[str]:
    """Right before the switch: every file the database lists for the library is looked up in the source AND in the
    new folder (``lstat`` only). A file in the source must be in the new folder. A file missing from the source whose
    copy this move kept (``KEPT``) is in the new folder: the library keeps it from there. A file missing from the
    source that a walk of this move saw (it has a row) and that has no copy went away during the move: the library
    would switch to a place without it and nobody would be told, so the run stops (``KNOWN_GONE``) until the user
    confirms exactly those. A file the database lists that no walk ever saw was missing before the move began (the
    measurement named it, or stopped when there were many). Both become missing files at the switch (returned,
    relative). Anything that cannot be looked at stops the run."""
    db, move = run.db, run.move
    f = LibraryMoveFile
    rows = {r.rel: r for r in db.execute(
        select(f.id, f.rel, f.state, f.created, f.copy_kind, f.copy_size, f.copy_mtime_ns)
        .where(f.move_id == move.id, f.kind != "dir"))}
    gone, before, absent, changed = [], [], [], []
    for rel in sorted(known_files(db, move.library_id, run.source)):
        try:
            here = _lkind(run.source / rel)
            if here is None:
                row = rows.get(rel)
                if row is not None and row.state == DAMAGED:
                    continue  # asked about by ``_damaged_check``; a missing file at the switch
                if row is not None and row.state == KEPT:
                    if _same_copy(run.target / rel, row):
                        continue  # its copy is in the new folder exactly as written: the library keeps it
                    if _lkind(run.target / rel) is not None:
                        changed.append(row.id)  # there, but not as written: never taken as good
                        continue
                (gone if rel in rows else before).append(rel)
                continue
            if _lkind(run.target / rel) != here:
                absent.append(rel)
        except OSError as exc:
            raise _Stop(KNOWN_UNREADABLE.format(rel=rel, reason=exc.strerror or exc)) from None
    if changed:
        for rid in changed:
            db.execute(update(f).where(f.id == rid).values(state=DAMAGED, error=DAMAGED_NOTE))
        db.commit()
        _damaged_check(run)  # stops: these were not confirmed
    if absent:
        raise _Stop(KNOWN_NOT_COPIED.format(n=len(absent), rel=absent[0]))
    if gone and _confirmed_token(run.confirmed, "known") != _token("known", gone):
        for rel in gone:
            log.warning("Library move of %s: %s, listed by the library, is no longer in its folder and has no copy "
                        "(the move stopped)", move.source, rel)
        raise _GuardStop(KNOWN_GONE.format(n=len(gone), rel=gone[0]), _known_guard(gone))
    if gone:
        log.warning("Library move of %s: %d files the library lists went away during the move; the user confirmed "
                    "it, they become missing files", move.source, len(gone))
    return gone + before


def _failed_message(failed: int) -> str:
    return f"Stopped: {failed} files could not be copied; see Admin → Libraries"


def _run_copy(ctx, db: Session, move: LibraryMove, confirmed: dict | None = None) -> str:
    """Copy mode, step 2: copy, final passes, switch. Every stop leaves the library on its old folder. The switch
    happens only with every row verified (or gone from the source: its copy, if any, kept in the new folder, and
    named in the result): a file that changed while it was read is copied again in the same run, and a library whose
    files keep changing stops for a later "Continue"."""
    if _legacy_rows(db, move.id):
        return _stopped(db, move, LEGACY_ROWS)
    run = _Run(ctx, db, move, confirmed)
    run.check_source()
    run.check_target()
    _demote_unproved(db, move.id)
    failed = _copy_pass(run)
    if failed:
        return _stopped(db, move, _failed_message(failed))
    for round_ in range(FINAL_ROUNDS + 1):  # every copy pass is followed by a comparison
        run.current = ""
        ctx.update(message="Final check: comparing the library with the copy")
        if not _settle(run):
            break
        if round_ == FINAL_ROUNDS:
            return _stopped(db, move, KEEP_CHANGING)
        run = _Run(ctx, db, move, run.confirmed)
        failed = _copy_pass(run)
        if failed:
            return _stopped(db, move, _failed_message(failed))
    ctx.update(message="Switching the library to the new folder")
    with locks.background_hold():  # no Dump accept in flight while the last pass and the switch run
        for _attempt in range(HOLD_ROUNDS):
            if _settle(run):
                run = _Run(ctx, db, move, run.confirmed)
                failed = _copy_pass(run)
                if failed:
                    return _stopped(db, move, _failed_message(failed))
                continue
            run.check_target()
            library = db.get(Library, move.library_id)
            try:
                if library is None:
                    raise MoveError("The library no longer exists")
                check_target(db, library, move.target, MODE_COPY)  # nothing moved onto or around it meanwhile
                tracked = tracked_excluded(db, move)
                if tracked:
                    raise MoveError("files the library lists lie in folders a move leaves behind; measure again to "
                                "see them")
            except MoveError as exc:
                return _stopped(db, move, f"Stopped: {exc}")
            for item in _drop_temps(db, move):  # what a cut-off run left; never part of the library
                log.warning("Library move: %s in %s stays: %s", item["rel"], move.target, item["error"])
            # once more right before the switch: every copy still exactly as written, nothing left unsettled
            if _check_copies(run) or _unsettled(db, move.id):
                continue
            run.check_source()  # still the measured folder: else a missing file would only mean an unmounted disk
            damaged = _damaged_check(run)  # kept copies that changed: only with the user's confirmation
            gone = _known_check(run)  # every file the library lists: in the source and in the new folder
            run.check_source()  # the last look: still the measured folder
            known = known_files(db, move.library_id, run.source)
            missing = sorted(set(gone) | {rel for rel in damaged if rel in known})
            # every check that can refuse the switch BEFORE the folders get their final permissions: a refused
            # switch must leave the new folder writable for the next run
            problem = switch_problem(db, move)
            if problem:
                return _stopped(db, move, f"Stopped: {problem}")
            _settle_dirs(run)  # dates and permissions last: nothing is written into these folders any more
            files = counts(db, move.id).get(VERIFIED, {}).get("files", 0)
            vanished = _vanished(db, move.id)
            try:
                switch(db, move, missing=[Path(move.target) / rel for rel in missing], extra={"vanished": vanished})
            except MoveConflict as exc:
                _settle_dirs(run, undo=True)
                return _stopped(db, move, f"Stopped: {exc}")
            for rel in sorted(set(damaged) & set(known)):  # nothing remembers them: the log says what to do
                log.warning("Library move of %s: %s switched as a changed kept copy you confirmed and flagged missing; "
                            "a later library scan reads whatever file is there and shows it as a normal item again: "
                            "replace it with a good copy or delete it", move.source, Path(move.target) / rel)
            done = f"Copied {files} files; the library now uses {move.target}"
            if vanished["kept"]:
                done += (f"; {vanished['kept']} files were no longer in the old folder, their copies stay in the new "
                         f"one (first: {', '.join(vanished['kept_first'][:3])}; all in Admin → Libraries)")
            if vanished["unsure"]:
                done += (f"; {vanished['unsure']} files left the old folder before their copies were verified "
                         "against their last version: the new folder may hold an older version of them (first: "
                         f"{', '.join(vanished['unsure_first'][:3])}; all in Admin → Libraries)")
            if vanished["damaged"]:
                done += (f"; {vanished['damaged']} files left the old folder and the copies kept of them changed in "
                         f"the new folder, switched as you confirmed (first: "
                         f"{', '.join(vanished['damaged_first'][:3])}; all in Admin → Libraries)")
            if vanished["gone"]:
                done += (f"; {vanished['gone']} files were no longer in the old folder and are not in the new one "
                         f"(first: {', '.join(vanished['gone_first'][:3])}; all in Admin → Libraries)")
            return done
    return _stopped(db, move, KEEP_CHANGING)


def _vanished(db: Session, move_id: int) -> dict:
    """The files that left the source during the move, with the first few of each group (the page lists them all:
    ``file_list``, the log names each one): "kept" (the copy stays in the new folder and was verified against the
    last version of the file the move saw), "unsure" (the copy stays, but the file changed, or was not verified again,
    before it left: the new folder may hold an older version), "damaged" (the kept copy changed in the new folder;
    switched only with the user's confirmation) and "gone" (no copy in the new folder)."""
    f = LibraryMoveFile
    out = {}
    for key, where in (("kept", (f.state == KEPT) & f.error.is_distinct_from(KEPT_UNSURE)),
                       ("unsure", (f.state == KEPT) & (f.error == KEPT_UNSURE)),
                       ("damaged", f.state == DAMAGED), ("gone", f.state == GONE)):
        q = select(LibraryMoveFile.rel).where(LibraryMoveFile.move_id == move_id, LibraryMoveFile.kind != "dir",
                                              where)
        out[key] = db.scalar(select(func.count()).select_from(q.subquery())) or 0
        out[f"{key}_first"] = list(db.scalars(q.order_by(LibraryMoveFile.rel).limit(SAMPLE)))
    return out


def _stopped(db: Session, move: LibraryMove, message: str, guard: dict | None = None) -> str:
    db.rollback()
    move = db.get(LibraryMove, move.id)
    move.message, move.updated_at = message, utcnow()
    if guard is not None:  # the page offers the user's confirmation of exactly this
        move.guard_json = json.dumps({**guard, "confirmed": False}, ensure_ascii=False)
    db.commit()
    log.warning("Library move of %s to %s: %s", move.source, move.target, message)
    from ..jobs import StoppedResult

    return StoppedResult(message)


# --- check again, cancel, the old copy ------------------------------------------------------------------------------

SOURCE_CHANGED = "Changed in the library since it was copied"


def _run_verify(ctx, db: Session, move: LibraryMove) -> str:
    """"Check again": every verified copy in the new folder is read back and compared with its recorded SHA-256, and
    its source must still be exactly as it was when that hash was taken (size and date; a link: its text). A
    missing, changed or damaged copy, or a changed source, goes back to pending (copied again by "Continue"). Only
    ever demotes: a row that is not verified stays as it is ("Continue" confirms or copies it). Reads the new disk
    once; never changes a file."""
    if not _owns(move):
        return _stopped(db, move, TARGET_GONE)
    if _legacy_rows(db, move.id):
        return _stopped(db, move, LEGACY_ROWS)
    # the sources are compared too: only in the measured folder (an empty mount point would send every row back)
    recorded = _recorded_root(move)
    if recorded is None:
        return _stopped(db, move, LEGACY)
    try:
        now = root_identity(move.source, _nested_of(recorded))
    except OSError:
        return _stopped(db, move, SOURCE_GONE)
    if now != recorded:
        return _stopped(db, move, SOURCE_OTHER, _identity_guard(now))
    rows = list(db.execute(select(LibraryMoveFile.id, LibraryMoveFile.rel, LibraryMoveFile.kind, LibraryMoveFile.sha256,
                                  LibraryMoveFile.state, LibraryMoveFile.created, LibraryMoveFile.copy_kind,
                                  LibraryMoveFile.hash_size, LibraryMoveFile.hash_mtime_ns,
                                  LibraryMoveFile.hash_ctime_ns, LibraryMoveFile.hash_ino)
                           .where(LibraryMoveFile.move_id == move.id,
                                  LibraryMoveFile.state.not_in(VANISHED_STATES), LibraryMoveFile.kind != "dir")))
    target, source = Path(move.target), Path(move.source)
    ctx.update(total=len(rows))
    fine = again = 0
    for i, (rid, rel, kind, sha, state, created, copy_kind, *then) in enumerate(rows):
        ctx.update(progress=i, message=rel)
        if i % 200 == 0:
            ctx.yield_point([move.id], db)
        if state != VERIFIED:
            again += 1  # not verified: "Continue" confirms it by its hash or copies it
            continue
        reason = None
        try:
            st = os.lstat(source / rel)
            if _kind_of(st) != kind or None in then or tuple(_basis(st).values()) != tuple(then):
                reason = SOURCE_CHANGED
            elif kind == "link" and _hash_of(source / rel, "link") != sha:
                reason = SOURCE_CHANGED
        except OSError:
            reason = SOURCE_CHANGED
        final = target / rel
        if reason is None:
            if not created or not sha or copy_kind != kind:
                reason = "Not recorded as copied"
            elif _lkind_or(final, "?") is None:
                reason = "Missing in the new folder"
            else:
                try:
                    got = (hashlib.sha256(os.readlink(final).encode("utf-8", "surrogateescape")).hexdigest()
                           if kind == "link" else _sha_of(final))
                    iostats.record("full_hash")
                except OSError as exc:
                    got, reason = None, f"Cannot be read in the new folder: {exc.strerror or exc}"
                if reason is None and got != sha:
                    reason = "Damaged in the new folder (the content differs)"
        if reason == SOURCE_CHANGED:  # the hash no longer describes the source: copied for real, never confirmed
            _set(db, rid, state=PENDING, error=reason, hash_size=None, hash_mtime_ns=None, hash_ctime_ns=None,
                 hash_ino=None)
            again += 1
        elif reason:
            _set(db, rid, state=PENDING, error=reason)
            again += 1
        else:
            fine += 1
    # the copies kept of files that left the library are read back the same way (nothing could copy them again)
    damaged = _look_at_kept(db, move, read_back=True)
    move = db.get(LibraryMove, move.id)
    move.result_json = json.dumps({"checked": fine + again, "fine": fine, "again": again, "damaged": len(damaged),
                                   "at": utcnow().isoformat() + "Z"})
    move.message, move.updated_at = None, utcnow()
    db.commit()
    log.info("Library move: check of the copy in %s: %d fine, %d to copy again, %d kept copies changed", target, fine,
             again, len(damaged))
    if damaged:
        return (f"Checked {fine + again} copied files: {again} to copy again; {len(damaged)} kept copies changed in "
                "the new folder (see Admin → Libraries)")
    return f"Checked {fine + again} copied files: {again} to copy again"


def _target_problem(db: Session, move: LibraryMove) -> str | None:
    """Why nothing may be removed from the new folder: it is a link, it is gone or lost its marker, or it now
    overlaps the library's folder, a library or one of the app's own folders."""
    target = Path(move.target)
    if target.is_symlink():
        return "The new folder is a symbolic link now: nothing was removed"
    if not _owns(move):
        return "The new folder is gone or its marker changed: nothing was removed"
    if _overlap(target, move.source):
        return "The new folder and the library's folder are the same place on disk now: nothing was removed"
    for lib in db.scalars(select(Library)):
        if _overlap(target, lib.path):
            return f"The new folder overlaps library \"{lib.name}\" ({lib.path}) now: nothing was removed"
    for _name, folder in _app_folders(db):
        if _overlap(target, folder):
            return f"The new folder overlaps one of the app's own folders ({folder}) now: nothing was removed"
    return None


CANCEL_OTHER = ("The library's folder is not the folder this move measured (another disk, or the empty folder a disk "
                "leaves when it is not mounted): nothing was removed from the new folder, whose files may be the "
                "only copy left. Mount the library's disk and try again, or cancel the move keeping the partial copy")
CANCEL_UNREADABLE = ("The library's folder cannot be read ({reason}): nothing was removed from the new folder, whose "
                     "files may be the only copy left. Try again when it is back, or cancel the move keeping the "
                     "partial copy")
CANCEL_NO_RECORD = ("This move has no record of the library's folder: nothing was removed from the new folder. Cancel "
                    "the move keeping the partial copy and remove it yourself")
NO_ORIGINAL = "Its original is not in the library's folder (this copy may be the only one left): kept"
ORIGINAL_OTHER = "Its original is another kind of entry now (this copy may be the only one of its bytes): kept"
ORIGINAL_CHANGED = ("Its original is not provably what this copy was made from (it changed since, or the copy was never "
                    "verified against it; this copy may be the only one of its bytes): kept")
ORIGINAL_DIFFERS = ("Its original reads back different from this copy's checksum (this copy may be the only one of its "
                    "bytes): kept")


def _original_problem(source: Path, row, kind: str, read: bool = False, progress=None) -> str | None:
    """Why the original of a copy this move wrote cannot be proved to hold the copy's bytes now (None: it can). The
    cheap look (``read`` False, the early exit: a changed original is never read): the original is an entry of the
    copy's kind whose ``lstat`` (size, date, status change time, inode) is exactly the row's hash basis, the state of
    the source the copy's SHA-256 was taken from, and it can be opened for reading (a file, the same basis again by
    ``fstat``) or its text has that SHA-256 (a link). With ``read`` the file is also read in full from the disk
    (``progress`` gets the bytes) and must have that SHA-256, and be at the same basis after the read: a file whose
    reads fail (a bad sector) or whose bytes changed with its metadata restored keeps its copy. Anything else (no
    basis, another kind, a changed or truncated or replaced file, a read error, other bytes) keeps the copy: it may be
    the only one of those bytes."""
    path = source / row.rel
    then = tuple(getattr(row, k, None) for k in HASH_BASIS)
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return NO_ORIGINAL
    except OSError as exc:
        return f"Its original cannot be looked at ({exc.strerror or exc}): kept"
    if _kind_of(st) != kind:
        return ORIGINAL_OTHER
    if not row.sha256 or None in then or tuple(_basis(st).values()) != then:
        return ORIGINAL_CHANGED
    try:
        if kind == "link":
            if hashlib.sha256(os.readlink(path).encode("utf-8", "surrogateescape")).hexdigest() != row.sha256:
                return ORIGINAL_CHANGED
        else:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                if tuple(_basis(os.fstat(fd)).values()) != then:
                    return ORIGINAL_CHANGED
                if read:
                    iostats.record("full_hash")
                    if _sha_fd(fd, progress) != row.sha256:
                        return ORIGINAL_DIFFERS
                    if tuple(_basis(os.fstat(fd)).values()) != then:  # changed while it was read
                        return ORIGINAL_CHANGED
            finally:
                os.close(fd)
    except OSError as exc:
        return f"Its original cannot be read ({exc.strerror or exc}): kept"
    return None


def _source_problem(move: LibraryMove) -> str | None:
    """Why the library's folder cannot be trusted to hold the originals of this move's copies now (None: it is the
    folder the move measured, and it can be listed)."""
    recorded = _recorded_root(move)
    if recorded is None:
        return CANCEL_NO_RECORD
    try:
        now = root_identity(move.source, _nested_of(recorded))
    except OSError as exc:
        return CANCEL_UNREADABLE.format(reason=exc.strerror or exc)
    return None if now == recorded else CANCEL_OTHER


def cancel_problem(db: Session, move: LibraryMove) -> str | None:
    """Why "Cancel and remove the partial copy" must remove nothing now: this move wrote copies into the new folder
    and the library's folder is not the measured one or cannot be read (an unmounted or dying disk: the copies may be
    the only bytes left). None when it may go on, file by file."""
    wrote = db.scalar(select(LibraryMoveFile.id).where(LibraryMoveFile.move_id == move.id,
                                                       LibraryMoveFile.created).limit(1))
    return None if wrote is None else _source_problem(move)


def _run_cancel(ctx, db: Session, move: LibraryMove) -> str:
    """"Cancel the move" with "remove the partial copy": removes only what this move wrote into the new folder
    (files still as written or with the hash they were written with, temp files of this move, folders it made once
    empty, its marker), and a copy only while its original provably still holds the same bytes
    (``_original_problem``: the cheap look first, then the original read in full and compared with the copy's
    SHA-256, so this reads about as much as the copy did; a stoppable job with its progress on the page like the
    copy): the library's folder must be the one the move measured, checked before the first and
    before every removal (else nothing is removed and the move stays open, ``cancel_problem``; a change during the
    removal keeps every copy not removed yet), and a copy whose original is missing, unreadable, of another kind or
    changed stays and is listed with the reason. Anything else stays and is reported. The library never left its
    folder."""
    from ..jobs import StoppedResult

    problem = cancel_problem(db, move)
    if problem:
        move.message, move.updated_at = problem, utcnow()
        db.commit()
        log.warning("Library move of %s: the partial copy in %s was not removed: %s", move.source, move.target,
                    problem)
        return StoppedResult(problem)
    target, source = Path(move.target), Path(move.source)
    # what this move wrote: the kind of entry it put there (a source that changed kind since keeps the old copy's)
    rows = [(r.id, r.rel, r.copy_kind or r.kind, r) for r in db.scalars(
        select(LibraryMoveFile).where(LibraryMoveFile.move_id == move.id, LibraryMoveFile.created))]
    ctx.update(total=len(rows))
    removed, kept = 0, []
    # the page's progress, like the copy's: files looked at and bytes of originals read (a skipped file counts done)
    sizes = [(r[3].copy_size or 0) if r[2] == "file" else 0 for r in rows]
    shown = {"files": 0, "bytes": 0, "at": 0.0, "read": 0, "rel": ""}
    started = time.monotonic()

    def show(force: bool = False) -> None:
        if not force and time.monotonic() - shown["at"] < SHOW_EVERY:
            return
        shown["at"] = time.monotonic()
        speed = shown["read"] / max(0.001, shown["at"] - started)
        left = max(0, sum(sizes) - shown["bytes"])
        with _lock:
            _live[move.id] = {"step": "cancel", "files_done": shown["files"], "files_total": len(rows),
                              "bytes_done": shown["bytes"], "bytes_total": sum(sizes), "current": shown["rel"],
                              "speed": int(speed), "eta_s": int(left / speed) if speed > 0 else None,
                              "job_id": getattr(ctx, "job_id", None)}
        ctx.update(progress=shown["files"], message=shown["rel"] or None)

    def read_bytes(n: int) -> None:
        shown["bytes"] += n
        shown["read"] += n
        show()

    problem = _target_problem(db, move)
    if problem is None:
        real_target = _real(target)
        lost = None  # the library's folder stopped being the measured one while the copies were removed
        ordered = sorted(zip(rows, sizes), key=lambda r: (r[0][2] == "dir", r[0][1]))
        done_bytes = 0
        for i, ((rid, rel, kind, row), size) in enumerate(ordered):
            shown.update(files=i, bytes=done_bytes, rel=rel)
            done_bytes += size
            show(force=True)
            final = target / rel
            if kind == "dir":
                continue
            ctx.yield_point([move.id], db)  # the user's Stop between two files (each may be read whole)
            if lost is not None:
                kept.append({"rel": rel, "error": lost})
                continue
            try:
                if _lkind(final) is None:
                    continue
            except OSError as exc:  # cannot be looked at: never "nothing there"; kept and listed
                kept.append({"rel": rel, "error": exc.strerror or str(exc)})
                continue
            if _real(final.parent) != Path(os.path.normpath(real_target / rel)).parent:
                kept.append({"rel": rel, "error": "Reached through a link: kept"})
                continue
            why = _original_problem(source, row, kind)  # the cheap look: a changed original is never read
            if why:
                kept.append({"rel": rel, "error": why})
                continue
            if _ours(final, row):
                # the original read in full: its bytes must have the copy's SHA-256 (a read error keeps the copy)
                why = _original_problem(source, row, kind, read=True, progress=read_bytes)
                if why:
                    kept.append({"rel": rel, "error": why})
                    continue
                # the library's folder is still the measured one right before each removal (one look at the folder)
                lost = _source_problem(move)
                if lost is not None:
                    kept.append({"rel": rel, "error": lost})
                    continue
                try:
                    final.unlink()
                    removed += 1
                    iostats.record("file_delete")
                except OSError as exc:
                    kept.append({"rel": rel, "error": exc.strerror or str(exc)})
            else:
                kept.append({"rel": rel, "error": "Changed since this move wrote it"})
        # this move's temp files (a cut-off run's), by its own row ids: before the folders, so they can empty. Not
        # held back by a library folder that stopped being the measured one (``lost``) on purpose: a temp is this
        # move's own unfinished write in the new folder (at most the start of a file), never a verified copy
        kept.extend(_drop_temps(db, move))
        for rid, rel, kind, _row in sorted((r for r in rows if r[2] == "dir"), key=lambda r: -r[1].count("/")):
            folder = target / rel
            try:
                if _lkind(folder) != "dir" or _real(folder) != Path(os.path.normpath(real_target / rel)):
                    continue
                folder.rmdir()
            except FileNotFoundError:
                continue
            except OSError:
                kept.append({"rel": rel + "/", "error": "Not empty"})
        _drop_marker(move)
        if move.created_target:
            _remove_empty_tree(target)
    else:
        kept.append({"rel": "", "error": problem})
    move.status, move.finished_at, move.updated_at = CANCELLED, utcnow(), utcnow()
    move.result_json = json.dumps({"removed": removed, "kept": kept[:LIST_LIMIT], "kept_count": len(kept)},
                                  ensure_ascii=False)
    if problem is None:
        db.execute(update(LibraryMoveFile).where(LibraryMoveFile.move_id == move.id).values(**FORGET_COPY))
    drop_damaged_ok(db, move)
    db.commit()
    log.info("Library move of %s cancelled; %d files of the partial copy in %s removed, %d left", move.source,
             removed, target, len(kept))
    if kept:
        log.warning("Library move cancel: %d entries left in %s", len(kept), target)
    return f"Cancelled; removed {removed} files of the partial copy"


def remove_old_problem(db: Session, move: LibraryMove) -> str | None:
    """Why "Remove the old copy" must not delete anything at all (None when it may go file by file): the old folder
    must be a place of its own, apart from the new folder (a link, a bind mount or the new disk mounted at the old
    place would make "the old file" the new one), and no library, the Dump, the trash, the data folder or a cache
    folder may be at, inside or around it (it could be live data again)."""
    old, new = Path(move.source), Path(move.target)
    if move.mode != MODE_COPY:
        return "This move has no old copy to remove"
    if not new.is_dir():
        return "The new folder cannot be found: nothing was removed"
    if _overlap(old, new):
        return ("The old folder and the new folder are the same place on disk (a link, a bind mount or the new disk "
                "mounted at the old place): the old copy is not separate from the library, so nothing was removed")
    for lib in db.scalars(select(Library)):
        if _overlap(old, lib.path):
            return (f"Library \"{lib.name}\" uses a folder at, inside or around the old copy ({lib.path}): "
                    "nothing was removed")
    for name, folder in _app_folders(db):
        if _overlap(old, folder):
            return f"The old copy overlaps {name} ({folder}): nothing was removed"
    recorded = _switch_info(move).get("old_real")
    if not os.path.lexists(old):
        return ("The old folder cannot be found (removed already or not mounted): nothing to remove; choose "
                "\"Keep the old copy\" to close this")
    if recorded and str(_real(old)) != recorded:
        return (f"The old folder leads somewhere else than at the switch (now {_real(old)}, then {recorded}): "
                "nothing was removed")
    measured = _recorded_root(move)
    try:
        now = root_identity(old, _nested_of(measured))
    except OSError as exc:
        return f"The old folder cannot be read ({exc.strerror or exc}): nothing was removed"
    if measured is not None and now != measured:
        # another disk mounted at the old place, or the empty folder an unmounted disk leaves: its files are not the
        # old copy (a backup disk's files would be deleted), and files missing there were never removed
        return ("The old folder is not the folder the library was moved from (another disk, or the empty folder a "
                "disk leaves when it is not mounted): nothing was removed. Mount the old disk; if it came back as "
                "another device, choose \"Keep the old copy\" and remove its files yourself")
    return None


def _switch_info(move: LibraryMove) -> dict:
    """What the switch recorded (``old_real``), kept across later reports in ``result_json``."""
    try:
        value = json.loads(move.result_json or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


OLD_UNSURE = ("Not found in the old folder, and the old folder cannot be proved to be the one the library was moved "
              "from: kept on the list (remove again with the old disk mounted, or keep the old copy)")


def _old_root_ok(move: LibraryMove) -> bool:
    """The old folder is still the measured library folder (recorded at the measurement and checked right before
    the switch): only then does a missing old file mean "removed already". A move without that record (switched by
    an earlier build) never says so."""
    measured = _recorded_root(move)
    if measured is None:
        return False
    try:
        return root_identity(move.source, _nested_of(measured)) == measured
    except OSError:
        return False


OTHER_DISK = ("On another disk than the folder the library was moved from (a disk mounted inside the old copy): "
              "kept")


def _devices(move: LibraryMove, old_real: Path):
    """The device each old file must be on: that of the measured library folder, or of the mount point inside it the
    measurement recorded (the deepest one holding the file). A disk mounted at a sub-folder of the old copy after the
    measurement is another device: its files are not the old copy. A move without the record: the old folder's
    device now."""
    measured = _recorded_root(move) or {}
    base = measured.get("dev")
    if base is None:
        try:
            base = os.stat(old_real).st_dev
        except OSError:
            base = None
    nested = {rel: v[0] for rel, v in (measured.get("nested") or {}).items() if isinstance(v, list) and v}

    def device_of(rel: str) -> int | None:
        parts = rel.split("/")
        for i in range(len(parts) - 1, 0, -1):
            if "/".join(parts[:i]) in nested:
                return nested["/".join(parts[:i])]
        return base

    return device_of


def _real_child(root_real: Path, rel: str) -> Path:
    return Path(os.path.normpath(root_real / rel))


def _run_remove_old(ctx, db: Session, move: LibraryMove) -> str:
    """"Remove the old copy": deletes, from the old folder, only the files and links verified at the switch for
    which every one of these holds right before the delete: the row's hash describes the source exactly as recorded
    (size and date when the hash was taken), the old file is reached without any link on the way, is still exactly
    that size and date (a link: its text), is not the new file itself (device and inode differ), the new copy reads
    back with the recorded SHA-256, and the old file itself reads back with that SHA-256 too (both sides are read: a
    rewrite that kept size and date is caught), and the old file's ``lstat`` is unchanged after those reads. Then
    the folders of the move that are empty. Never the old folder itself (it may be a mount point). Anything that
    fails a check is kept and listed; while anything verified is kept, the old copy stays tracked (remove again, or
    keep it)."""
    problem = remove_old_problem(db, move)
    if problem:
        move.message, move.updated_at = problem, utcnow()
        db.commit()
        log.warning("Library move: the old copy %s was not removed: %s", move.source, problem)
        from ..jobs import StoppedResult

        return StoppedResult(problem)
    _drop_marker(move)  # left by a crash right after the switch (only with this move's token)
    old, new = Path(move.source), Path(move.target)
    switch_info = {k: v for k, v in _switch_info(move).items() if k in ("rewritten", "old_real", "vanished")}
    old_real, new_real = _real(old), _real(new)
    device_of = _devices(move, old_real)
    rows = list(db.execute(select(LibraryMoveFile.id, LibraryMoveFile.rel, LibraryMoveFile.kind, LibraryMoveFile.size,
                                  LibraryMoveFile.mtime_ns, LibraryMoveFile.sha256, LibraryMoveFile.hash_size,
                                  LibraryMoveFile.hash_mtime_ns)
                           .where(LibraryMoveFile.move_id == move.id, LibraryMoveFile.at_switch)))
    ctx.update(total=len(rows))
    removed = freed = 0
    kept: list[dict] = []
    done_ids: list[int] = []
    already: list[tuple[int, str]] = []  # not found: removed already, if the old folder is still the measured one
    for i, (rid, rel, kind, size, mtime, sha, hash_size, hash_mtime) in enumerate(
            sorted(rows, key=lambda r: (r[2] == "dir", r[1]))):
        if kind == "dir":
            continue
        ctx.update(progress=i, message=rel)
        if i % 50 == 0:
            ctx.yield_point([move.id], db)
        src, dst = old / rel, new / rel
        if not sha or (hash_size, hash_mtime) != (size, mtime):
            # never the case for a row verified at the switch; a row whose hash does not describe its source is
            # no proof that the new copy holds the old file's content
            kept.append({"rel": rel, "error": "Not verified against this content: kept"})
            continue
        try:
            st = os.lstat(src)
        except (FileNotFoundError, NotADirectoryError):
            already.append((rid, rel))  # gone already (an earlier run, or the user)? decided at the end
            continue
        except OSError as exc:
            kept.append({"rel": rel, "error": exc.strerror or str(exc)})
            continue
        if _real(src.parent) != _real_child(old_real, rel).parent:
            kept.append({"rel": rel, "error": "Reached through a link or a mounted folder: kept"})
            continue
        if st.st_dev != device_of(rel):
            kept.append({"rel": rel, "error": OTHER_DISK})
            continue
        if kind == "link":
            same = stat.S_ISLNK(st.st_mode) and _hash_of(src, "link") == sha
        else:
            same = stat.S_ISREG(st.st_mode) and st.st_size == size and st.st_mtime_ns == mtime
        if not same:
            kept.append({"rel": rel, "error": "Changed after the switch: kept"})
            continue
        try:
            dst_st = os.lstat(dst)
        except OSError:
            dst_st = None
        if dst_st is not None and (dst_st.st_dev, dst_st.st_ino) == (st.st_dev, st.st_ino):
            kept.append({"rel": rel, "error": "It is the same file as the new copy (the old folder leads to the new "
                                              "one): kept"})
            continue
        if dst_st is None or _real(dst.parent) != _real_child(new_real, rel).parent \
                or _hash_of(dst, kind) != sha:
            kept.append({"rel": rel, "error": "The copy in the new folder is missing or differs from the verified "
                                              "copy: kept"})
            continue
        if kind == "file":
            iostats.record("full_hash")
            # the old file read too: a rewrite that kept its size and date (a coarse clock, a tool that restores
            # dates) would hold content the new copy does not have
            if _hash_of(src, "file") != sha:
                kept.append({"rel": rel, "error": "Its content differs from the verified copy: kept"})
                continue
            iostats.record("full_hash")
        try:
            again = os.lstat(src)
            # unchanged while it was read: the status change time too (a write that restored the date)
            if (again.st_dev, again.st_ino, again.st_size, again.st_mtime_ns, again.st_ctime_ns) != \
                    (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns):
                kept.append({"rel": rel, "error": "Changed after the switch: kept"})
                continue
            src.unlink()
            removed += 1
            done_ids.append(rid)
            freed += size if kind == "file" else 0
            iostats.record("file_delete")
        except OSError as exc:
            kept.append({"rel": rel, "error": exc.strerror or str(exc)})
    for rid, rel, *_rest in sorted((r for r in rows if r[2] == "dir"), key=lambda r: -r[1].count("/")):
        folder, twin = old / rel, new / rel
        if _lkind_or(folder, "?") != "dir" or _real(folder) != _real_child(old_real, rel):
            continue  # never through a link (and nothing that cannot be looked at)
        if _ident(folder) is not None and _ident(folder) == _ident(twin):
            continue  # the new copy's own folder
        try:
            folder.rmdir()
        except OSError:
            pass
    left_files, left_bytes, sample = 0, 0, []
    for dirpath, dirs, files in os.walk(old):
        for name in files + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            full = os.path.join(dirpath, name)
            left_files += 1
            try:
                left_bytes += os.lstat(full).st_size
            except OSError:
                pass
            if len(sample) < LIST_LIMIT:
                sample.append(os.path.relpath(full, old))
    # an old file that was not found counts as removed only while the old folder is still provably the one the
    # library was moved from (an empty mount point would make every file "removed already")
    if already and _old_root_ok(move):
        done_ids.extend(rid for rid, _rel in already)
    else:
        kept.extend({"rel": rel, "error": OLD_UNSURE} for _rid, rel in already)
    for i in range(0, len(done_ids), 500):
        db.execute(update(LibraryMoveFile).where(LibraryMoveFile.id.in_(done_ids[i:i + 500])).values(at_switch=False))
    if kept:  # the old copy still holds verified files: it stays tracked (remove again, or keep it)
        move.message = f"{len(kept)} files of the old copy were kept (see the list): remove again, or keep the old copy"
    else:
        move.status, move.finished_at, move.message = DONE, utcnow(), None
    move.updated_at = utcnow()
    move.result_json = json.dumps({**switch_info, "removed": removed, "freed": freed, "kept": kept[:LIST_LIMIT],
                                   "kept_count": len(kept), "left_files": left_files, "left_bytes": left_bytes,
                                   "left": sample}, ensure_ascii=False)
    db.commit()
    log.info("Library move: old copy %s removed: %d files, %d bytes; %d entries left there", old, removed, freed,
             left_files)
    if kept:
        log.warning("Library move: %d files of the old copy %s were kept (changed, not copied or not provably "
                    "separate from the new copy)", len(kept), old)
        return f"Removed {removed} files of the old copy; {len(kept)} kept (see Admin → Libraries); {left_files} " \
               f"left in {old}"
    return f"Removed {removed} files of the old copy; {left_files} left in {old}"


# --- the manual mode --------------------------------------------------------------------------------------------

def known_files(db: Session, library_id: int, source: Path) -> dict[str, int | None]:
    """Every file the database knows in the library, by its path relative to the library folder -> its size (None:
    not known): comics, books and magazines, variant covers, audiobook tracks, video lessons with their subtitle
    files and attachments, podcast episodes (audio and video) and audio files extracted from them."""
    out: dict[str, int | None] = {}

    def put(path: str | Path, size) -> None:
        p = Path(os.path.normpath(path))
        if _under(p, source) and p != source:
            out[str(p.relative_to(source))] = int(size) if size is not None else None

    for path, size in db.execute(select(Comic.path, Comic.file_size).where(Comic.library_id == library_id,
                                                                           Comic.trashed.is_(False))):
        put(path, size)
    for path, size in db.execute(select(VariantCover.path, VariantCover.file_size).where(
            VariantCover.trashed.is_(False))):
        put(path, size)
    for a in db.scalars(select(Audiobook).where(Audiobook.library_id == library_id, Audiobook.trashed.is_(False))):
        tracks = db.execute(select(AudioTrack.rel_path, AudioTrack.size).where(AudioTrack.audiobook_id == a.id)).all()
        if a.is_folder:
            for rel, size in tracks:
                put(Path(a.path) / rel, size)
        else:
            put(a.path, tracks[0][1] if len(tracks) == 1 else None)
    for c in db.scalars(select(VideoCourse).where(VideoCourse.library_id == library_id, VideoCourse.trashed.is_(False))):
        # a folder course: names relative to its folder; a loose video: its own name, subtitles next to it
        base = Path(c.path) if c.is_folder else Path(c.path).parent
        for rel, size, subs in db.execute(select(VideoLesson.rel_path, VideoLesson.size, VideoLesson.subtitles_json)
                                          .where(VideoLesson.course_id == c.id)):
            put(base / rel, size)
            for sub in _json_list(subs):
                if isinstance(sub, dict) and sub.get("rel_path"):
                    put(base / sub["rel_path"], None)
        for att in _json_list(c.attachments_json):
            if isinstance(att, dict) and att.get("rel_path"):
                put(base / att["rel_path"], att.get("size"))
    for p in db.scalars(select(Podcast).where(Podcast.library_id == library_id, Podcast.trashed.is_(False))):
        for audio, a_size, video, v_size in db.execute(
                select(PodcastEpisode.audio_rel, PodcastEpisode.audio_size, PodcastEpisode.video_rel,
                       PodcastEpisode.video_size).where(PodcastEpisode.podcast_id == p.id)):
            if audio:
                put(Path(p.path) / audio, a_size)
            if video:
                put(Path(p.path) / video, v_size)
        for (audio,) in db.execute(select(PodcastExtract.audio_rel).where(PodcastExtract.podcast_id == p.id)):
            full = Path(os.path.normpath(Path(p.path) / audio))
            # once read, an extract is an episode's audio as well: the episode's row (with its size) wins
            if _under(full, source) and full != source and str(full.relative_to(source)) not in out:
                put(full, None)
    from ..models import Article
    from .articles import JSON_NAME, MD_NAME

    for art in db.scalars(select(Article).where(Article.library_id == library_id, Article.trashed.is_(False))):
        put(Path(art.path) / MD_NAME, None)  # an article's own text and record (its pictures go with the folder)
        put(Path(art.path) / JSON_NAME, None)
    from ..models import WatchVideo
    from .watch_later import JSON_NAME as WATCH_JSON

    for wv in db.scalars(select(WatchVideo).where(WatchVideo.library_id == library_id, WatchVideo.trashed.is_(False),
                                                  WatchVideo.path.is_not(None))):
        put(Path(wv.path) / WATCH_JSON, None)  # a Watch later video's record (its files go with the folder)
    return out


def _json_list(raw) -> list:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _flag_missing_items(db: Session, library_id: int) -> int:
    """A switch with missing files accepted (the manual mode, or files the user confirmed gone during a copy): an
    audiobook, a video course or a podcast whose own file or folder is not at its (new) path is marked missing, as a
    scan would. Only "no such entry" counts (one that cannot be looked at is left alone). A single missing track,
    lesson, subtitle, attachment or episode inside a folder that is there is left to the next scan of the library."""
    n = 0
    from ..models import Article, WatchVideo

    for model in (Audiobook, VideoCourse, Podcast, Article, WatchVideo):
        for item in db.scalars(select(model).where(model.library_id == library_id, model.trashed.is_(False),
                                                   model.missing.is_(False))):
            if item.path is None:  # a Watch later video not downloaded: no folder
                continue
            if _lkind_or(item.path, "?") is None:
                item.missing = True
                n += 1
    return n


EMPTY_FILE = "An empty file in the new folder, and the library knows no size for it: not taken as fine"


def _manual_state(st: os.stat_result, size: int | None) -> tuple[str, str | None]:
    """Manual mode: what a known file in the new folder is, by its ``stat`` and the size the library knows (None or
    0: unknown; a size never read is stored as 0). Only names and sizes are compared (``content_check`` compares the
    bytes): an empty file is never taken as fine without a known size, since an interrupted copy or a placeholder
    looks exactly like it, and a file of the right size full of zeros passes unless the contents are compared."""
    if not stat.S_ISREG(st.st_mode):
        return MISSING, "Not a file in the new folder"
    if size and st.st_size != size:
        return DIFFERENT, f"Another size: {st.st_size} bytes, the library knows {size}"
    if not size and st.st_size == 0:
        return DIFFERENT, EMPTY_FILE
    return OK, None


def _run_check_manual(ctx, db: Session, move: LibraryMove) -> str:
    """Manual mode: every file the database knows must be in the new folder under the same relative path with the
    same size; with ``content_check`` also the same bytes as in the old folder (when the old copy is still there).
    Reads only."""
    source, target = Path(move.source), Path(move.target)
    files = known_files(db, move.library_id, source)
    db.execute(delete(LibraryMoveFile).where(LibraryMoveFile.move_id == move.id))
    db.commit()
    ctx.update(total=len(files))
    batch, missing, different, compared, not_compared = [], 0, 0, 0, 0
    for i, (rel, size) in enumerate(sorted(files.items())):
        if i % 100 == 0:
            ctx.update(progress=i, message=rel)
            ctx.yield_point([move.id], db)
        new = target / rel
        state, error = OK, None
        try:
            state, error = _manual_state(os.stat(new), size)
        except FileNotFoundError:
            state, error = MISSING, "Not in the new folder"
        except OSError as exc:
            state, error = MISSING, f"Cannot be read in the new folder: {exc.strerror or exc}"
        if state == OK and move.content_check:
            old = source / rel
            if old.is_file():
                try:
                    if _sha_of(old) != _sha_of(new):
                        state, error = DIFFERENT, "The content differs from the old folder"
                    compared += 1
                    iostats.record("full_hash")
                except OSError as exc:
                    error = f"Not compared: {exc.strerror or exc}"
                    not_compared += 1
            else:
                error = "Not compared: the old folder no longer has it"
                not_compared += 1
        missing += state == MISSING
        different += state == DIFFERENT
        batch.append({"move_id": move.id, "rel": rel, "kind": "file", "size": size or 0, "state": state,
                      "error": error})
        if len(batch) >= 2000:
            db.execute(insert(LibraryMoveFile), batch)
            db.commit()
            batch.clear()
    if batch:
        db.execute(insert(LibraryMoveFile), batch)
    move.status, move.updated_at = CHECKED, utcnow()
    # "not_compared": files the user asked to compare that only had their name and size checked (the old copy is
    # gone or cannot be read): the page keeps the "names and sizes only" warning for them
    move.result_json = json.dumps({"checked": len(files), "missing": missing, "different": different,
                                   "compared": compared, "not_compared": not_compared,
                                   "content_check": move.content_check, "at": utcnow().isoformat() + "Z"})
    db.commit()
    log.info("Library move: %s checked for library %d: %d files, %d missing, %d different", target, move.library_id,
             len(files), missing, different)
    return f"Checked {len(files)} files: {missing} missing, {different} different"


def switch_manual(db: Session, move: LibraryMove, accept_missing: bool) -> dict:
    """Manual mode's switch, on the user's click. Missing or different files block it unless accepted: missing ones
    then become missing files (as when a file vanishes from the disk), different ones are read again by the next
    scan (their size changed)."""
    if move.mode != MODE_MANUAL or move.status != CHECKED:
        raise MoveConflict("This move is not waiting for the switch")
    result = json.loads(move.result_json or "{}")
    problems = int(result.get("missing") or 0) + int(result.get("different") or 0)
    if problems and not accept_missing:
        raise MoveError("Some files are missing or different in the new folder: accept them or move them first")
    if not Path(move.target).is_dir():
        raise MoveError("The new folder does not exist any more")
    library = db.get(Library, move.library_id)
    if library is None:
        raise MoveConflict("The library no longer exists")
    check_target(db, library, move.target, MODE_MANUAL)  # nothing moved onto or around it since the check
    # the check may be hours old: every file is looked up again (stat only) and the switch is refused when the new
    # folder lost or changed a file the check found fine, or the library gained a file the check never saw
    stored = dict(db.execute(select(LibraryMoveFile.rel, LibraryMoveFile.state)
                             .where(LibraryMoveFile.move_id == move.id)).all())
    changed = 0
    for rel, size in known_files(db, move.library_id, Path(move.source)).items():
        try:
            now = _manual_state(os.stat(Path(move.target) / rel), size)[0]  # the check's own rule
        except OSError:
            now = MISSING
        if now != OK and stored.get(rel) != now:
            changed += 1
    if changed:
        raise MoveError(f"The new folder changed since the check ({changed} files missing or different now): "
                        "check again first")
    missing = [Path(move.target) / rel for (rel,) in db.execute(
        select(LibraryMoveFile.rel).where(LibraryMoveFile.move_id == move.id, LibraryMoveFile.state == MISSING))
        if not (Path(move.target) / rel).is_file()]
    switch(db, move, missing=missing)
    return {"missing": len(missing)}


# --- the switch ---------------------------------------------------------------------------------------------------

# every column that stores an absolute path under a library folder (models.py): rewritten by prefix
PATH_COLUMNS = (("libraries", "path"), ("comics", "path"), ("comics", "unpack_note"), ("audiobooks", "path"),
                ("video_courses", "path"), ("podcasts", "path"), ("articles", "path"), ("watch_videos", "path"),
                ("variant_covers", "path"),
                ("own_places", "path"), ("trash_items", "original_path"), ("trash_items", "trash_path"), ("organize_items", "dest_path"))
# JSON columns that may hold such paths anywhere inside (a trashed lesson's folder, notes waiting to be joined, a
# stored Dump edit's file stamp, a job's paths: every job, as an interrupted, stopped or failed one may be resumed or
# retried with its parameters); the settings table is walked the same way
JSON_COLUMNS = (("own_places", "pending_json", None), ("own_places", "gone_json", None),
                ("trash_items", "snapshot_json", None), ("dump_actions", "payload_json", None),
                ("jobs", "params_json", None))


def _rewrite_value(value, old: str, new: str):
    if isinstance(value, str):
        if value == old or value.startswith(old + "/"):
            return new + value[len(old):]
        return value
    if isinstance(value, list):
        return [_rewrite_value(v, old, new) for v in value]
    if isinstance(value, dict):  # keys too: some settings are keyed by path (e.g. the depth of an unpacked ZIP)
        return {_rewrite_value(k, old, new): _rewrite_value(v, old, new) for k, v in value.items()}
    return value


def rewrite_root(db: Session, old: str, new: str) -> dict[str, int]:
    """Rewrites every stored path at or under ``old`` to the same place under ``new`` (database only; nothing on
    disk moves; not committed). Returns the changed rows per "table.column"."""
    old, new = old.rstrip("/"), new.rstrip("/")
    prefix = old + "/"
    out: dict[str, int] = {}
    for table, column in PATH_COLUMNS:
        n = db.execute(text(f"UPDATE {table} SET {column} = :new || substr({column}, :cut + 1) "
                            f"WHERE {column} = :old OR substr({column}, 1, :n) = :prefix"),
                       {"new": new, "old": old, "cut": len(old), "n": len(prefix), "prefix": prefix}).rowcount
        if n:
            out[f"{table}.{column}"] = n
    for table, column, where in JSON_COLUMNS:
        sql = f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL" + (f" AND {where}" if where else "")
        n = 0
        for rowid, raw in db.execute(text(sql)).all():
            try:
                value = json.loads(raw)
            except (TypeError, ValueError):
                continue
            changed = _rewrite_value(value, old, new)
            if changed != value:
                db.execute(text(f"UPDATE {table} SET {column} = :v WHERE rowid = :id"),
                           {"v": json.dumps(changed, ensure_ascii=False, sort_keys=table == "jobs"), "id": rowid})
                n += 1
        if n:
            out[f"{table}.{column}"] = n
    n = 0
    for key, raw in db.execute(text("SELECT key, value FROM settings")).all():
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            continue
        changed = _rewrite_value(value, old, new)
        if changed != value:
            db.execute(text("UPDATE settings SET value = :v WHERE key = :k"),
                       {"v": json.dumps(changed, ensure_ascii=False), "k": key})
            n += 1
    if n:
        out["settings"] = n
    return out


# columns of PATH_COLUMNS with a unique index: a row already at a path the switch would give another row
UNIQUE_PATHS = (("libraries", "path"), ("comics", "path"), ("variant_covers", "path"), ("audiobooks", "path"),
                ("video_courses", "path"), ("podcasts", "path"), ("articles", "path"), ("watch_videos", "path"))


def path_clash(db: Session, old: str, new: str) -> str | None:
    """Why the switch cannot rewrite the stored paths: a row under ``old`` would get the path of a row that is
    already stored under ``new`` (a stale entry left by something else; the unique index would refuse the whole
    switch). None when there is none."""
    old, new = old.rstrip("/"), new.rstrip("/")
    for table, column in UNIQUE_PATHS:
        taken = db.execute(text(
            f"SELECT b.{column} FROM {table} a JOIN {table} b ON b.{column} = :new || substr(a.{column}, :cut + 1) "
            f"WHERE (a.{column} = :old OR substr(a.{column}, 1, :n) = :prefix) AND b.rowid != a.rowid LIMIT 1"),
            {"new": new, "old": old, "cut": len(old), "n": len(old) + 1, "prefix": old + "/"}).scalar()
        if taken is not None:
            return (f"Another entry in the database already has the path {taken} ({table}), which the library would "
                    "get in the new folder: the library stays where it is. Remove that entry, or the library it "
                    "belongs to, first")
    return None


def switch_problem(db: Session, move: LibraryMove) -> str | None:
    """Why the switch must not happen now (None: it may): the library's folder changed, a row is not proved in the
    new folder (``_unsettled``), a changed kept copy was not confirmed (``_damaged_check``), or a stored path the
    library would get is taken (``path_clash``). Asked by the copy run before the folders get their final
    permissions, and by ``switch`` itself."""
    library = db.get(Library, move.library_id)
    if library is None or os.path.normpath(library.path) != os.path.normpath(move.source):
        return "The library's folder changed since the move began"
    if move.mode == MODE_COPY:
        left = _unsettled(db, move.id)
        if left:  # never with a file that is not proved in the new folder
            return f"{left} entries are not verified in the new folder yet: the library stays where it is"
        damaged = db.scalar(select(func.count()).where(
            LibraryMoveFile.move_id == move.id, LibraryMoveFile.state == DAMAGED,
            LibraryMoveFile.error.is_distinct_from(DAMAGED_OK))) or 0
        if damaged:
            return (f"{damaged} kept copies changed in the new folder and were not confirmed: the library stays where "
                    "it is")
    return path_clash(db, move.source, move.target)


def switch(db: Session, move: LibraryMove, *, missing: list[Path] | None = None,
           extra: dict | None = None) -> dict[str, int]:
    """Points the library at the new folder: every stored path in one transaction, then the marker goes, the
    caches forget the old paths and the watcher starts over. Reading progress, covers, metadata and lists keep their
    rows and ids; nothing is scanned again. ``extra``: kept in the move's report (``result_json``). Refused, before
    anything is written, when a stored path the library would get is taken by another row already
    (``path_clash``)."""
    problem = switch_problem(db, move)
    if problem:
        raise MoveConflict(problem)
    old_real = str(_real(move.source))
    changed = rewrite_root(db, move.source, move.target)
    db.expire_all()
    move = db.get(LibraryMove, move.id)
    if missing:
        for i in range(0, len(missing), 500):
            db.execute(update(Comic).where(Comic.path.in_([str(p) for p in missing[i:i + 500]]))
                       .values(missing=True))
    if move.mode == MODE_MANUAL or missing:  # copy mode: files the user confirmed gone during the move
        _flag_missing_items(db, move.library_id)
    if move.mode == MODE_COPY:
        # only rows whose hash describes the source as it is (``_unsettled`` refused anything else above): the
        # removal of the old copy relies on that
        f = LibraryMoveFile
        db.execute(update(f).where(f.move_id == move.id, f.state == VERIFIED,
                                   (f.kind == "dir") | (f.sha256.is_not(None) & (f.hash_size == f.size)
                                                        & (f.hash_mtime_ns == f.mtime_ns)
                                                        & (f.hash_ctime_ns == f.ctime_ns) & (f.hash_ino == f.ino)))
                   .values(at_switch=True))
        move.status = SWITCHED
    else:
        move.status, move.finished_at = DONE, utcnow()
    move.switched_at = move.updated_at = utcnow()
    move.message = None
    move.result_json = json.dumps({**json.loads(move.result_json or "{}"), **(extra or {}), "rewritten": changed,
                                   "old_real": old_real}, ensure_ascii=False)
    db.commit()
    # the switch is done and committed: nothing below may turn it into a failure (the files and the database agree;
    # a cache or the watcher left behind catches up by itself or at the next start)
    try:
        if move.mode == MODE_COPY:
            _drop_marker(move)  # else removed at the next start
        # inside the copy job the watcher starts over when the job ends (``_active_while``): once is enough
        _after_switch(restart_watcher=not library_busy(move.library_id))
    except Exception:  # noqa: BLE001 - see above
        log.exception("Library move: library %d switched to %s, but a cache or the folder watcher could not catch "
                      "up; restart the app if the library shows old files", move.library_id, move.target)
    log.info("Library move: library %d switched from %s to %s (%s)", move.library_id, move.source, move.target,
             ", ".join(f"{k} {v}" for k, v in sorted(changed.items())) or "no stored paths")
    return changed


def _drop_marker(move: LibraryMove) -> bool:
    """Removes the move's marker file from its new folder, only while it carries this move's token (a marker of
    another move or install is never touched)."""
    if not _owns(move):
        return False
    try:
        (Path(move.target) / MARKER).unlink()
    except OSError:
        return False
    return True


def drop_stale_markers(db: Session) -> int:
    """At start: the marker of a move that switched (or finished) is removed from its new folder, which is a library
    folder now; a crash right after the switch's commit can leave it there. Only a marker with that move's token."""
    n = 0
    for move in db.scalars(select(LibraryMove).where(LibraryMove.mode == MODE_COPY,
                                                     LibraryMove.status.in_((SWITCHED, DONE)))):
        if _owns(move):
            try:
                (Path(move.target) / MARKER).unlink()
                n += 1
            except OSError:
                continue
    if n:
        log.info("Library move: %d marker files left by a cut-off switch removed", n)
    return n


def _after_switch(restart_watcher: bool = True) -> None:
    from ..api.common import forget_dirs
    from .. import watcher
    from . import dump_cache, dump_extras, home_cache

    dump_cache.invalidate("library moved")
    home_cache.invalidate("library moved")
    forget_dirs()
    with dump_extras._counts_lock:
        dump_extras._counts.clear()
    if restart_watcher:
        watcher.restart()


# --- jobs -----------------------------------------------------------------------------------------------------------

class _active_while:
    """The library is read-only (and not watched) while the copy job runs."""

    def __init__(self, move: LibraryMove):
        self.library_id, self.root = move.library_id, move.source

    def __enter__(self):
        from .. import watcher

        with _lock:
            _active[self.library_id] = self.root
        watcher.restart()
        return self

    def __exit__(self, *exc):
        from .. import watcher

        with _lock:
            _active.pop(self.library_id, None)
        watcher.restart()
        return False


def run_job(ctx, params: dict) -> str:
    """The ``library_move`` job: step "copy" (copy, final passes, switch), "verify" (check again), "cancel" (remove
    the partial copy) or "remove_old" (remove the old copy)."""
    from .. import jobs
    from ..db import session_scope

    step = params.get("step")
    with session_scope() as db:
        move = db.get(LibraryMove, params.get("move_id"))
        if move is None:
            return MOVE_GONE
        # every step takes the stop and its confirmation off the move: only the copy uses a confirmation (the run
        # right after it), any other step (check again, cancel) leaves it unused
        confirmed = _take_confirmation(db, move)
        if step == "remove_old":
            if move.status != SWITCHED:
                return NOT_WAITING
            return _run_remove_old(ctx, db, move)
        if move.mode != MODE_COPY or move.status not in ((COPYING, PLANNED, MEASURING) if step == "cancel"
                                                         else (COPYING,)):
            return NOT_WAITING
        if step == "cancel":
            try:
                return _run_cancel(ctx, db, move)
            except jobs.JobStopped:
                _note(db, move.id, CANCEL_STOPPED)
                raise
            finally:
                with _lock:
                    _live.pop(move.id, None)
        try:
            if step == "verify":
                return _run_verify(ctx, db, move)
            with _active_while(move):
                return _run_copy(ctx, db, move, confirmed)
        except _Stop as stop:
            return _stopped(db, move, str(stop), getattr(stop, "guard", None))
        except jobs.JobStopped:
            _note(db, move.id, STOPPED_BY_USER)
            raise
        except jobs.JobYielded:
            _note(db, move.id, PAUSED_FOR_RESTART)
            raise
        finally:
            with _lock:
                _live.pop(move.id, None)


def run_scan(ctx, params: dict) -> str:
    """The ``library_move_scan`` job: step "measure" (copy mode) or "check" (manual mode). Reads only."""
    from ..db import session_scope

    with session_scope() as db:
        move = db.get(LibraryMove, params.get("move_id"))
        if move is None:
            return MOVE_GONE
        confirmed = _take_confirmation(db, move)  # used by the measurement only, and only by this run
        if params.get("step") == "check":
            if move.status != CHECKING:
                return NOT_WAITING
            return _run_check_manual(ctx, db, move)
        if move.status != MEASURING:
            return NOT_WAITING
        return _run_measure(ctx, db, move, confirmed)


MOVE_GONE = "The library move no longer exists"
INTERRUPTED = "Interrupted by an application restart"
STOPPED_BY_USER = "Stopped by you; the library stays in its folder until the copy is finished"
PAUSED_FOR_RESTART = "Paused for an application restart; the copy continues after it"
CANCEL_STOPPED = ("Stopped by you while the partial copy was being removed; the move stays open: cancel it again to "
                  "remove the rest")


def _note(db: Session, move_id: int, message: str) -> None:
    try:
        db.rollback()
        db.execute(update(LibraryMove).where(LibraryMove.id == move_id).values(message=message, updated_at=utcnow()))
        db.commit()
    except Exception:  # noqa: BLE001 - a note must never hide the stop itself
        log.exception("Library move %s: cannot note the stop", move_id)
NOT_WAITING = "The library move is not waiting for this step"


def enqueue(move: LibraryMove, step: str) -> int:
    from .. import jobs

    job_type = SCAN_JOB if step in ("measure", "check") else JOB
    job_id = jobs.enqueue(job_type, {"move_id": move.id, "step": step}, dedupe=False, by_owner=True)
    return job_id


def job_active(db: Session, move: LibraryMove) -> bool:
    if not move.job_id:
        return False
    status = db.scalar(select(Job.status).where(Job.id == move.job_id))
    return status in ("queued", "running")


# --- the page -------------------------------------------------------------------------------------------------------

def describe(db: Session, move: LibraryMove) -> dict:
    """What the Libraries page shows for a move: its state, the measured plan, the counts per state, the live
    progress of a running copy and what the user may do next."""
    library = db.get(Library, move.library_id)
    by_state = counts(db, move.id)
    busy = job_active(db, move)
    with _lock:
        live = dict(_live.get(move.id) or {})
    plan = json.loads(move.plan_json or "null")
    if plan is not None and move.status == PLANNED:
        need = needed_bytes(db, move.id)
        try:
            free = _free(Path(move.target))
        except OSError:
            free = 0
        plan.update(need=need, free=free, required=need + margin(need), fits=free >= need + margin(need))
    actions: list[str] = []
    if not busy:
        if move.status == PLANNED:
            actions = ["start", "measure", "cancel"] if not blocking_problems(db, move) else ["measure", "cancel"]
        elif move.status == COPYING:
            actions = ["continue", "verify", "cancel"]
        elif move.status in (MEASURING, CHECKING):  # the job was cut off by a restart
            actions = ["measure" if move.status == MEASURING else "check", "cancel"]
        elif move.status == CHECKED:
            actions = ["switch", "check", "cancel"]
        elif move.status == SWITCHED:
            actions = ["remove_old", "keep_old"]
    guard = _guard_of(move)
    if not busy and guard and not guard.get("confirmed") and move.status in (PLANNED, COPYING):
        actions.append("confirm_gone")  # the stop asks for the user's look at the library's folder
    old_size = old_problem = None
    if move.status == SWITCHED:
        old_size = db.scalar(select(func.coalesce(func.sum(LibraryMoveFile.size), 0)).where(
            LibraryMoveFile.move_id == move.id, LibraryMoveFile.at_switch, LibraryMoveFile.kind == "file"))
        old_problem = remove_old_problem(db, move)  # a few stat calls: why "Remove the old copy" is refused now
    return {
        "id": move.id, "library_id": move.library_id, "library": library.name if library else None,
        "is_dump": bool(library and library.is_dump), "mode": move.mode, "status": move.status,
        "source": move.source, "target": move.target, "busy": busy, "job_id": move.job_id,
        "message": move.message or (INTERRUPTED if move.status in (MEASURING, COPYING, CHECKING) and not busy
                                    and move.job_id and db.scalar(select(Job.status).where(Job.id == move.job_id))
                                    == "interrupted" else None),
        "plan": plan, "result": json.loads(move.result_json or "null"),
        "counts": by_state, "live": live or None, "actions": actions,
        # ``listed``: the stop carries its full list (the page offers the download only then; a stop written by an
        # earlier build has none)
        "guard": {**{k: guard.get(k) for k in ("kind", "count", "files", "first", "empty", "sample", "token")},
                  "listed": guard_list(move) is not None}
        if guard and "confirm_gone" in actions
        else None,
        "old_bytes": int(old_size) if old_size is not None else None, "old_copy_problem": old_problem,
        "created_at": move.created_at.isoformat() + "Z" if move.created_at else None,
        "switched_at": move.switched_at.isoformat() + "Z" if move.switched_at else None,
        "finished_at": move.finished_at.isoformat() + "Z" if move.finished_at else None,
    }


def file_list(db: Session, move: LibraryMove, states: tuple[str, ...], limit: int | None = LIST_LIMIT,
              files_only: bool = False) -> list[dict]:
    q = (select(LibraryMoveFile.rel, LibraryMoveFile.state, LibraryMoveFile.size, LibraryMoveFile.error)
         .where(LibraryMoveFile.move_id == move.id, LibraryMoveFile.state.in_(states))
         .order_by(LibraryMoveFile.rel))
    if files_only:
        q = q.where(LibraryMoveFile.kind != "dir")
    if limit:
        q = q.limit(limit)
    return [{"rel": rel, "state": state, "size": size, "error": error} for rel, state, size, error in db.execute(q)]
