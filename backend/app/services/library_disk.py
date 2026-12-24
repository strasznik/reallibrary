"""Is the disk of a library there?

A library whose disk is not mounted (a USB disk after a power cut, a share that is late, a container started before its
disk) leaves an empty folder at its place, or none. Two things must not happen then: a file written there lies under
the mount, out of sight as soon as the disk is back, and a scan of the empty folder takes every item for missing.

``away`` decides by what is really there, not by whether a folder exists:

* one of the files the database knows in the library is there: the disk is there. The folder's inode is kept then
  (``Library.folder_ino``, ``remember``: at the start of the app and after every scan);
* none of them is there: the folder itself decides. It is gone, or it is another folder than the one that held the
  files (another inode: what a mount point is without its disk): away. It is the same folder: the user emptied it or
  renamed everything in it, which a scan may write down - except when it is quite empty and knew more than
  ``FEW_KNOWN`` files (disks mounted inside the library's folder). A folder never seen with its files has only this
  last rule;
* a library without known files is never away: a new library, the first start.

Nobody needs to act on "away": writes are refused (``refuse``, called by ``write_guard``: every write of the app under
a library goes through it), scans leave the library alone, Diagnostics and Admin -> Libraries name it, and all of it
ends when the files are back. Only a folder that was emptied or replaced on purpose needs the admin's word
(``accept_folder``). Looking costs one or two ``stat``s while the disk is there; there is no check of its own
running."""

from __future__ import annotations

import errno
import logging
import os
from collections.abc import Iterable, Iterator
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (KIND_ARTICLE, KIND_AUDIOBOOK, KIND_PODCAST, KIND_VIDEO, KIND_WATCH, Article, Audiobook, Comic,
                     Library, Podcast, VideoCourse, WatchVideo)

log = logging.getLogger(__name__)

ITEMS = (Comic, Audiobook, VideoCourse, Podcast, Article, WatchVideo)  # every kind of row with a path in a library
_KIND = {KIND_AUDIOBOOK: Audiobook, KIND_VIDEO: VideoCourse, KIND_PODCAST: Podcast, KIND_ARTICLE: Article,
         KIND_WATCH: WatchVideo}
FEW_KNOWN = 10  # up to so many files a user may well have deleted all at once
SAMPLE = 20  # the oldest and the newest rows looked for first
# library id -> its file that was there at the last look: one ``stat`` answers most questions
_seen: dict[int, str] = {}

HERE, AWAY, NO_FILES = "here", "away", "no_files"  # ``state``
REASON = ("The disk of this library is not there: its folder is missing, or holds none of the library's files. "
          "Nothing is written to it until the disk is back.")
# Diagnostics; the way out is a button in Admin -> Libraries
AWAY_NOTE = ("The folder is missing, or it is another one without any of the library's files. Nothing is written to it "
             "and no file is taken for missing until the disk is back. If you emptied or replaced the folder yourself, "
             "confirm it in Admin → Libraries.")
NO_FILES_NOTE = ("None of the files known in this library is in its folder, so scans leave it alone. If you emptied "
                 "the folder yourself, confirm it in Admin → Libraries.")


class LibraryAway(OSError):
    """A write into a library whose disk is not there was refused, before anything was written."""

    def __init__(self, path: str | Path):
        super().__init__(errno.ENODEV, REASON, str(path))

    def __str__(self) -> str:  # shown to the user: the plain reason (translated in the UI), no errno or path
        return REASON


def folder_ino(path: str | Path) -> str | None:
    """The folder's inode, as text (it may not fit SQLite's integer); None when there is no such folder. The device
    number would not survive a restart."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return str(st.st_ino)


def _of(library: Library) -> list:
    """The kinds of rows, the library's own first (the Dump holds several)."""
    own = _KIND.get(library.kind, Comic) if not library.is_dump else Comic
    return [own, *(m for m in ITEMS if m is not own)]


def _paths(library: Library, model):
    return select(model.path).where(model.library_id == library.id, model.trashed.is_(False), model.path.is_not(None))


def _rows(db: Session, library: Library) -> Iterator[str]:
    """The paths of the library's items outside the trash, the newest and the oldest first: usually the first is there,
    and nothing more is read."""
    for model in _of(library):
        for order in (model.id.desc(), model.id):
            yield from db.scalars(_paths(library, model).order_by(order).limit(SAMPLE)).all()
    for model in _of(library):
        yield from db.scalars(_paths(library, model).execution_options(yield_per=2000))


def has_items(db: Session, library: Library) -> bool:
    return any(db.scalar(_paths(library, model).limit(1)) is not None for model in _of(library))


def _live(db: Session, library: Library) -> int:
    return sum(db.scalar(select(func.count(m.id)).where(m.library_id == library.id, m.missing.is_(False),
                                                        m.trashed.is_(False), m.path.is_not(None))) or 0 for m in ITEMS)


def _known_there(library_id: int, root: str, paths: Iterable[str]) -> bool:
    """One of the files is there; it is the first one looked for next time. Folders already found gone are not asked
    again: a library of 100,000 files on a disk that is away costs a few lookups."""
    if _seen_there(library_id, root):
        return True
    prefix, gone = root.rstrip("/") + "/", set()
    for path in paths:
        if not path.startswith(prefix):
            continue  # stored under another folder (its library was pointed elsewhere): says nothing about this one
        folder = path[:path.find("/", len(prefix))] if "/" in path[len(prefix):] else None  # the first folder below
        if folder in gone:
            continue
        if os.path.lexists(path):
            _seen[library_id] = path
            return True
        if folder is not None and not os.path.lexists(folder):
            gone.add(folder)
    return False


def _seen_there(library_id: int, root: str) -> bool:
    path = _seen.get(library_id)
    return path is not None and path.startswith(root.rstrip("/") + "/") and os.path.lexists(path)


def away(db: Session, library: Library) -> bool:
    """The library's disk is not there (module docstring)."""
    return _look(db, library)[0]


def _look(db: Session, library: Library) -> tuple[bool, bool]:
    """(away, one of the known files is there)."""
    ino = folder_ino(library.path)
    if ino is None:
        return bool(library.folder_ino) or has_items(db, library), False
    if _known_there(library.id, library.path, _rows(db, library)):
        return False, True
    if library.folder_ino and library.folder_ino != ino:
        return has_items(db, library), False
    return _nothing_in(library.path) and _live(db, library) > FEW_KNOWN, False


def _nothing_in(folder: str) -> bool:
    try:
        with os.scandir(folder) as entries:
            return next(entries, None) is None
    except OSError:
        return True


def state(db: Session, library: Library) -> str:
    """What the admin is told: ``HERE``, ``AWAY``, or ``NO_FILES`` (the folder is the same and holds something, yet
    none of the many files known in it: disks mounted inside it, or everything was deleted; a scan that finds no file
    at all stops then, ``scanner._scan_files``)."""
    gone, seen = _look(db, library)
    if gone:
        return AWAY
    return NO_FILES if not seen and _live(db, library) > FEW_KNOWN else HERE


def remember(db: Session, library: Library) -> None:
    """Keeps which folder holds the library, when its files are there. The caller commits."""
    if _look(db, library)[1] and library.folder_ino != (ino := folder_ino(library.path)):
        library.folder_ino = ino


def require(db: Session, library: Library) -> None:
    """LibraryAway when the library's disk is not there: for a step that must not even begin (an accept, a restore)."""
    if away(db, library):
        raise LibraryAway(library.path)


def why_gone(db: Session, library: Library, error: str) -> str:
    """What to say about a file of the library that is not there: the disk, or ``error`` when the disk is there."""
    return REASON if away(db, library) else error


def refuse(path: str | Path) -> None:
    """LibraryAway when ``path`` is in a library whose disk is not there (asked before every write, see
    ``write_guard``). In a session of its own: the caller may hold unwritten changes."""
    from ..db import SessionLocal
    from .write_guard import managed_library

    root, library_id = managed_library(path)
    if library_id is None or _seen_there(library_id, root):
        return
    with SessionLocal() as db:
        library = db.get(Library, library_id)
        if library is not None and away(db, library):
            log.warning("Not written, the disk of the library %s is not there: %s", library.name, path)
            raise LibraryAway(path)


def accept_folder(db: Session, library: Library) -> int:
    """The admin says the folder is right as it is (emptied or replaced on purpose): the files that are not in it are
    missing files from now on. Returns how many. Commits."""
    if folder_ino(library.path) is None and not library.in_place:
        Path(library.path).mkdir(parents=True, exist_ok=True)
    library.folder_ino = folder_ino(library.path)
    gone = 0
    for model in ITEMS:
        rows = db.execute(select(model.id, model.path).where(
            model.library_id == library.id, model.missing.is_(False), model.trashed.is_(False),
            model.path.is_not(None))).all()
        ids = [row.id for row in rows if not os.path.lexists(row.path)]
        for i in range(0, len(ids), 200):
            for item in db.scalars(select(model).where(model.id.in_(ids[i:i + 200]))):
                item.missing = True
            db.commit()
        gone += len(ids)
    db.commit()
    log.info("Library %s: its folder is taken as it is, %d known file(s) are not in it", library.name, gone)
    return gone
