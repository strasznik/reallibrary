"""Database housekeeping: forgetting vanished files and removing leftovers."""

import logging
import os
import re
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, select

from ..config import get_config
from ..db import get_engine
from ..models import Comic, CvCache, Library, OrganizeItem, Publisher, Series, Tag, TrashItem, comic_tags, utcnow
from . import atomic
from .archive import rmtree_quiet
from .library import cleanup_empty_series

log = logging.getLogger(__name__)


FORGET_BATCH = 200  # missing files per transaction
FORGET_PAUSE = 0.12  # seconds between two: SQLite looks at most every 0.1 s whether a waiting writer may go


def forget_missing(db, comic_ids: list[int] | None = None, older_than_days: int | None = None) -> int:
    """Removes comics whose files are gone (with their reading progress; the sums stay: ``reading_stats.keep``).
    ``FORGET_BATCH`` at a time, each with its sums in one commit: whoever saves something meanwhile waits for one
    portion, and a run that stops has forgotten whole ones."""
    gone = [Comic.missing.is_(True), Comic.trashed.is_(False)]  # trashed rows belong to the trash
    if older_than_days:
        gone.append(Comic.updated_at <= utcnow() - timedelta(days=older_than_days))
    ids = db.scalars(select(Comic.id).where(*gone)).all() if comic_ids is None else list(comic_ids)
    removed = 0
    for at in range(0, len(ids), FORGET_BATCH):
        if at:
            time.sleep(FORGET_PAUSE)
        rows = db.scalars(select(Comic).where(Comic.id.in_(ids[at:at + FORGET_BATCH]), *gone)).all()
        _forget(db, {c.id: c for c in rows})
        db.commit()
        removed += len(rows)
    cleanup_empty_series(db)
    db.commit()
    return removed


def _forget(db, rows: dict[int, Comic]) -> None:
    """These rows go. First, one by one, those with other files of their book, which may be among them (the next one takes
    the book over, ``book_files.before_purge``), then the rest at once."""
    from .book_files import before_purge
    from .reading_stats import keep

    while rows:
        book_id = db.scalar(select(Comic.book_id).where(Comic.book_id.in_(list(rows))).limit(1))
        going = [rows.pop(book_id)] if book_id is not None else [rows.pop(i) for i in list(rows)]
        if book_id is not None:
            before_purge(db, going[0])
        keep(db, [c.id for c in going])
        for comic in going:
            db.delete(comic)
        db.flush()


# the automatic purge refuses a library where this many expired missing rows are also
# more than this share of its rows: a vanished share, not files deleted one by one (the manual action still works)
MASS_MISSING_MIN = 50
MASS_MISSING_SHARE = 0.2


def forget_missing_auto(db, days: int) -> tuple[int, list[str]]:
    """The automatic ``forget_missing`` job: rows missing for more than ``days`` days (0 or less: off, nothing is
    forgotten), library by library; a library with an implausible share of missing rows is left alone and named
    in the second value. Returns (removed, refused library names)."""
    from sqlalchemy import func

    from ..models import Library

    if not days or days <= 0:
        return 0, []
    cutoff = utcnow() - timedelta(days=days)
    expired = select(Comic.library_id, func.count(Comic.id)).where(
        Comic.missing.is_(True), Comic.trashed.is_(False), Comic.updated_at <= cutoff).group_by(Comic.library_id)
    counts = dict(db.execute(expired).all())
    allowed: list[int] = []
    refused: list[str] = []
    for lib_id, count in counts.items():
        total = db.scalar(select(func.count(Comic.id)).where(Comic.library_id == lib_id,
                                                              Comic.trashed.is_(False))) or 0
        if count >= MASS_MISSING_MIN and count > total * MASS_MISSING_SHARE:
            library = db.get(Library, lib_id) if lib_id is not None else None
            name = library.name if library is not None else str(lib_id)
            log.warning("Forget missing: %d of %d files of %s are missing - left alone (a vanished share?); "
                        "'Forget missing files' removes them by hand", count, total, name)
            refused.append(name)
        else:
            allowed.append(lib_id)
    ids = list(db.scalars(select(Comic.id).where(
        Comic.missing.is_(True), Comic.trashed.is_(False), Comic.updated_at <= cutoff,
        Comic.library_id.in_(allowed))))
    removed = forget_missing(db, comic_ids=ids) if ids else 0
    return removed, refused


def has_expired_missing(db, days: int) -> bool:
    if days <= 0:
        return False
    cutoff = utcnow() - timedelta(days=days)
    return db.scalar(
        select(Comic.id).where(Comic.missing.is_(True), Comic.trashed.is_(False), Comic.updated_at <= cutoff).limit(1)
    ) is not None


def _fresh_temp(path: Path) -> bool:
    """A temp file of an atomic write that may still be in flight (younger than an hour)."""
    if not path.name.startswith(atomic.TEMP_PREFIX):
        return False
    try:
        return time.time() - path.stat().st_mtime < 3600
    except OSError:
        return True


def _cache_cleanup(valid: dict[int, int], trash_ids: set[int]) -> int:
    """Deletes cache entries of comics that no longer exist (or changed)."""
    root = get_config().cache_dir
    removed = 0
    for name in ("covers", "previews"):  # same naming: <comic id>_<page>_<file mtime>.webp
        folder = get_config().thumbs_root / name
        if not folder.is_dir():
            continue
        for f in folder.iterdir():
            if _fresh_temp(f):  # an atomic write in flight (services/atomic.py)
                continue
            m = re.match(r"^(\d+)_\d+_(\d+)\.webp$", f.name)
            if not m or valid.get(int(m.group(1))) != int(m.group(2)):
                f.unlink(missing_ok=True)
                removed += 1
    for name in ("extract", "thumbs"):
        folder = get_config().reader_root / name
        if not folder.is_dir():
            continue
        for d in folder.iterdir():
            m = re.match(r"^(\d+)-(\d+)$", d.name)
            if not m or valid.get(int(m.group(1))) != int(m.group(2)):
                rmtree_quiet(d)
                removed += 1
    trash_covers = root / "trash"
    if trash_covers.is_dir():
        for f in trash_covers.iterdir():
            if not f.stem.isdecimal() or int(f.stem) not in trash_ids:
                f.unlink(missing_ok=True)
                removed += 1
    return removed


CV_CACHE_DAYS = 30  # ComicVine answers older than this are dropped (cleanup and the daily scheduler)
CV_CACHE_BATCH = 500  # rows per short write


def prune_cv_cache(db, days: int = CV_CACHE_DAYS) -> int:
    """ComicVine cache rows older than ``days`` go, in short writes of CV_CACHE_BATCH rows
    (a job or a request never waits long for the write lock). Was only in the manual "Clean up database" job
    (the ComicVine cache can grow to a large part of the database). Returns how many rows went. Commits ``db``."""
    cutoff = utcnow() - timedelta(days=days)
    removed = 0
    while True:
        batch = select(CvCache.key).where(CvCache.fetched_at < cutoff).limit(CV_CACHE_BATCH)
        n = db.execute(delete(CvCache).where(CvCache.key.in_(batch))).rowcount
        db.commit()
        removed += n
        if n < CV_CACHE_BATCH:
            return removed


def cleanup(db) -> dict:
    db_path = get_config().db_path
    size_before = db_path.stat().st_size if db_path.exists() else 0
    stats = {}
    cleanup_empty_series(db)
    used_tags = select(comic_tags.c.tag_id).distinct()
    stats["tags"] = db.execute(delete(Tag).where(Tag.id.not_in(used_tags))).rowcount
    used_publishers = select(Series.publisher_id).where(Series.publisher_id.is_not(None)).distinct()
    stats["publishers"] = db.execute(delete(Publisher).where(Publisher.id.not_in(used_publishers))).rowcount
    db.commit()
    stats["cv_cache"] = prune_cv_cache(db)
    stats["organize_items"] = db.execute(delete(OrganizeItem).where(OrganizeItem.status == "applied")).rowcount
    db.commit()

    valid = {cid: int(mtime) for cid, mtime in db.execute(select(Comic.id, Comic.file_mtime))}
    trash_ids = set(db.scalars(select(TrashItem.id)))
    stats["cache_entries"] = _cache_cleanup(valid, trash_ids)

    db.close()
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("VACUUM")
    stats["db_size_before"] = size_before
    stats["db_size_after"] = db_path.stat().st_size if db_path.exists() else 0
    return stats


def _moved_root(lib_path: Path, library_dir: Path) -> tuple[Path, Path] | None:
    """(old root, new root) when `lib_path` is gone but exists again under an ancestor of `library_dir`:
    /comics/Comics with RC_LIBRARY_DIR=/library -> (/comics, /library)."""
    old_candidates = [a for a in reversed(lib_path.parents) if a != Path(a.anchor)]  # shortest first, never /
    new_candidates = [b for b in reversed([library_dir, *library_dir.parents]) if b != Path(b.anchor)]
    for old in old_candidates:
        if old.is_dir():
            continue  # this part of the old path still exists: the mount did not move here
        rel = lib_path.relative_to(old)
        for new in new_candidates:
            if new != old and (new / rel).is_dir():
                return old, new
    return None


MOUNT_SAMPLE = 50  # files of a library looked for under the new root


def _files_there(db, lib: Library, root: Path) -> bool | None:
    """Whether the library's files are under ``root`` now: at least half of a sample. None: it has none to look for."""
    from .library_move import known_files

    rels = sorted(known_files(db, lib.id, Path(lib.path)))
    sample = rels[::max(1, len(rels) // MOUNT_SAMPLE)][:MOUNT_SAMPLE]
    return sum(os.path.lexists(root / rel) for rel in sample) * 2 >= len(sample) if sample else None


def fix_moved_mount(db, library_dir: Path) -> int:
    """The collection is mounted under another name now (compose: /comics -> /library). Library paths whose
    root is gone, but which exist under the root the configuration points at, are rewritten — libraries,
    comics, trash items, Dump proposals and the folder settings — in the database only; nothing on disk moves.
    Returns how many rows changed. Safe to run on every start: a root that still exists is left alone, and so is one
    that is only away (a disk not connected) while a folder of the same name lies under the configured root: the
    libraries' own files must be there (``_files_there``), and no other library may have that folder."""
    from .library_move import path_clash, rewrite_root

    moved: dict[tuple[str, str], list[bool | None]] = {}
    for lib in db.scalars(select(Library)).all():
        if Path(lib.path).is_dir():
            continue
        pair = _moved_root(Path(lib.path), Path(library_dir))
        if pair:
            there = _files_there(db, lib, pair[1] / Path(lib.path).relative_to(pair[0]))
            moved.setdefault((str(pair[0]), str(pair[1])), []).append(there)
    changed = 0
    for (old_root, root), there in moved.items():
        if (False in there and True not in there) or path_clash(db, old_root, root):
            log.warning("The folder %s is not there (a disk that is not connected?); %s holds folders of the same "
                        "name but not its files: nothing is changed", old_root, root)
            continue
        # every stored path (the same list a library move rewrites: services/library_move.PATH_COLUMNS, the JSON
        # columns and the settings); before, audiobooks, videos, notes and variant covers kept the old root
        changed += sum(rewrite_root(db, old_root, root).values())
        log.info("Collection mount moved %s -> %s: %d stored paths rewritten", old_root, root, changed)
    if changed:
        db.commit()
        db.expire_all()
    return changed
