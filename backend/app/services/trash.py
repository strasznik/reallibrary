"""Trash: removed files wait here before they are deleted for good.

``move_to_trash`` moves the file (with its sidecar) into the trash folder and hides
the comic (``trashed``); its row, reading progress and id stay, so a restore brings
it back under the same links. Items are deleted permanently — file and row —
after ``trash_retention_days`` (scheduler -> ``trash_purge`` job) or when the
user empties the trash. Files placed in the trash folder by hand are never
touched — only items recorded here. While the trash folder itself is away (``is_away``)
nothing is forgotten. A comic's move into the trash and back is written down before it is
made: one the app was stopped in is undone at the next start (``recover``).
"""

import json
import logging
import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .. import audit, iostats, locks, settings_store
from ..config import get_config
from ..models import (KIND_ARTICLE, KIND_AUDIOBOOK, KIND_PODCAST, KIND_VIDEO, KIND_WATCH, Article, Audiobook, Comic, Library,
                      OrganizeItem, Podcast, ReadProgress, TrashItem, User, VideoCourse, WatchVideo, utcnow)
from . import dump_cache, library_disk, pages, safe_move, sidecar
from .library import cleanup_empty_series

log = logging.getLogger(__name__)


def _safe_component(text: str) -> str:
    from .organizer import _safe_component as safe

    return safe(text)


def _unique_path(dest: Path, db: Session | None = None) -> Path:
    from .organizer import _unique_path as unique

    return unique(dest, db)




def cover_file(item_id: int) -> Path:
    return get_config().cache_dir / "trash" / f"{item_id}.webp"


def cover_version(item: TrashItem) -> str:
    """0.49: ``trash_items.id`` comes back after the trash is emptied (SQLite reuses the highest free id), so the
    trash page's cover address names the item itself: when it was trashed (ms) and its comic or variant cover."""
    stamp = int(item.trashed_at.replace(tzinfo=timezone.utc).timestamp() * 1000) if item.trashed_at else 0
    return f"{stamp}-{item.comic_id or 0}-{item.variant_id or 0}" + (f"-a{item.audiobook_id}" if item.audiobook_id else "") \
        + (f"-v{item.video_id}" if item.video_id else "") + (f"-p{item.podcast_id}" if item.podcast_id else "") \
        + (f"-a{item.article_id}" if item.article_id else "") + (f"-w{item.watch_id}" if item.watch_id else "")


def retention_days(db: Session) -> int:
    return max(0, int(settings_store.get_setting(db, "trash_retention_days") or 0))


def expires_at(item: TrashItem, days: int) -> datetime | None:
    return item.trashed_at + timedelta(days=days) if days > 0 else None


@contextmanager
def dump_trash_guard(db: Session, comic: Comic, wait: float | None = locks.DUMP_LOCK_WAIT, *,
                     inline: bool = True) -> Iterator[None]:
    """Trashing a Dump comic from a request: decided under DUMP_LOCK with the row re-read, so an accept on the fast
    lane cannot move the very file meanwhile (the trash item would then own no file and the comic row would point
    at the trash while the file sits in the library, to be re-imported by the next scan without its id and
    progress). Raises BeingMoved when the file was accepted or already left the Dump, DumpBusy when a long job
    holds the Dump for more than DUMP_LOCK_WAIT. Commit inside the block.
    0.45: a library comic too: FILES_LOCK without waiting (a main-lane job moving files, e.g. a
    tidy-up between its move and its commit: the trash item would point at a file that is not there; FilesBusy, the
    caller queues a job), then, from a request (``inline``), DUMP_LOCK as a user request for ``wait`` seconds (a replace
    swaps a library file under it; DumpBusy), the row re-read inside (``library_trash_guard``)."""
    if not comic.library.is_dump:
        with library_trash_guard(db, comic, wait, dump=inline):
            yield
        return
    if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):  # the user first: background work yields
        raise locks.DumpBusy(locks.DUMP_BUSY)
    try:
        db.refresh(comic)
        accepted = db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == comic.id,
                                                            OrganizeItem.status == "queued"))
        if not comic.library.is_dump or accepted is not None:
            raise locks.BeingMoved(locks.BEING_MOVED)
        yield
    finally:
        locks.DUMP_LOCK.release()


@contextmanager
def library_trash_guard(db: Session, comic: Comic, wait: float | None = locks.DUMP_LOCK_WAIT, *,
                        dump: bool = True) -> Iterator[None]:
    """0.45: FILES_LOCK (never waited for: FilesBusy) and, for a request (``dump``), DUMP_LOCK as a user request (``wait``
    seconds, None: as long as it takes; DumpBusy) around the claim and the move of a library comic's file, the row
    re-read inside. A trash job holds FILES_LOCK for the whole job (re-entrant: taken again at once) and does not
    take DUMP_LOCK for library files (0.45: they go to the trash at once, also during a full scan; a
    conversion or a ComicInfo write is a main-lane FILES job, so it cannot run beside it). No write may be open."""
    if not locks.FILES_LOCK.acquire(blocking=False):
        raise locks.FilesBusy(locks.FILES_BUSY)
    try:
        if dump and not locks.acquire_for_owner(wait):
            raise locks.DumpBusy(locks.DUMP_BUSY)
        try:
            db.refresh(comic)
            yield
        finally:
            if dump:
                locks.DUMP_LOCK.release()
    finally:
        locks.FILES_LOCK.release()


TRASHED, RESTORED = "trash", "trash-restore"  # the kinds of the journals of comics on their way (audiobooks.Move)


def _move(db: Session, row_id: int | None, src: Path, dest: Path, kind: str, commit: bool):
    """Where the file went, and its move, to ``finish`` after the commit. Written down (``recover``) only when the
    commit is ours (``commit``)."""
    from .audiobooks import Move
    from .organizer import move_written_down

    if commit:
        return move_written_down(db, row_id, src, dest, kind)
    return safe_move.move_file(src, dest, db=db), Move(dest, [])


def recover(db: Session) -> int:
    """At startup: a comic's file whose way into the trash or back was cut off before the database had it goes back where
    the database says it is. Where both places hold a file neither is touched (``audiobooks.HANDS_OFF``); where none does
    (a disk is away) the journal waits."""
    from .audiobooks import recover_moves

    def trashed(data: dict) -> bool | None:
        known = db.scalar(select(TrashItem.id).where(TrashItem.trash_path == data.get("target")).limit(1))
        return False if known is None else None

    def restored(data: dict) -> bool | None:
        (trash_path, target), item = data["plan"][0], db.get(TrashItem, data.get(f"{RESTORED}_id") or 0)
        if item is None or item.trash_path != trash_path:
            return None
        if os.path.lexists(target) and (is_away(db, item, empty_too=True) or db.scalar(select(Comic.id).where(
                Comic.path == target, Comic.trashed.is_(False)).limit(1))):
            log.warning("A restore was cut off and its file stays in the library (the trash folder is not there, or a "
                        "scan has read the file as a new one): %s", target)
            return None
        return False

    return recover_moves(db, kind=TRASHED, done=trashed) + recover_moves(db, kind=RESTORED, done=restored)


def move_to_trash(db: Session, comic: Comic, reason: str = "manual", *, commit: bool = False) -> TrashItem:
    """Moves the comic's file (with its sidecar) into the trash and records a TrashItem. The comic is claimed
    first in one statement (trashed 0 -> 1), so a second call for the same comic (a double tap, two requests at
    once, the same file in two duplicate groups) moves nothing and returns the existing item. commit: commits here, and a failed commit moves the file back (verified, never over another file), so a
    file is never left in the trash without its item; without it the caller commits soon after."""
    claimed = db.execute(update(Comic).where(Comic.id == comic.id, Comic.trashed.is_(False))
                         .values(trashed=True).execution_options(
                             synchronize_session=False,
                             **dump_cache.described(ids=[comic.id], series=[comic.series_id]))).rowcount
    if not claimed:  # already in the trash: nothing more to move
        db.refresh(comic)
        existing = db.scalar(select(TrashItem).where(TrashItem.comic_id == comic.id).order_by(TrashItem.id.desc()))
        if existing is not None:
            return existing
        raise FileNotFoundError(f"Already in the trash: {comic.file_name}")
    db.refresh(comic)  # where the file is now: another session may have moved it before this claim
    src = Path(comic.path)
    library = comic.library
    from .write_guard import writes_allowed

    if not writes_allowed(src):  # an in-place library: the item is only hidden, the file stays where it is
        return _hide(db, comic, reason, src, commit=commit)
    trash_root = settings_store.trash_dir(db)
    try:
        rel = src.relative_to(library.path)
        dest = trash_root / _safe_component(library.name) / rel
    except ValueError:
        dest = trash_root / src.name
    moved = src.exists()
    before = safe_move.stamp(src) if moved else None
    try:
        if moved:  # the name is claimed by the move itself, never over a file already there
            dest, step = _move(db, comic.id, src, dest, TRASHED, commit)
            iostats.record("file_move")
        else:  # a slot another trash item or comic row already holds is taken too, even with no file there
            dest = _unique_path(dest, db)
    except BaseException:
        if commit:
            db.rollback()
        raise
    try:
        if moved:
            safe_move.move_sidecar(src, dest)
        item = _record_trash(db, comic, reason, src, dest, file_missing=not moved)
        item_id = item.id
        if commit:
            db.commit()
    except BaseException:
        if commit:
            db.rollback()
        if moved and safe_move.move_back(src, dest, before):  # the database still points at the original place
            step.finish()
            audit.record("trash undone", comic.id, src.name, dest, src)
        raise
    if moved:
        step.finish()
    audit.record("trash", comic.id, src.name, src, dest, reason=reason, **({"file_missing": True} if not moved else {}))
    if moved and not library.is_dump:  # the series folder the file left behind, when it was the last one
        from .folders import prune_empty

        prune_empty(src.parent, Path(library.path))
    return item if not commit else db.get(TrashItem, item_id)


HIDDEN_KEPT = "Hidden items of an in-place library are not deleted: restore the item to show it again"


def _hide(db: Session, comic: Comic, reason: str, src: Path, *, commit: bool) -> TrashItem:
    """"Remove" in an in-place library: the comic is hidden in the app (a trash item that holds no file; its
    trash_path is the file's own place), nothing on the disk changes. Restored in the database only."""
    try:
        item = _record_trash(db, comic, reason, src, src, file_missing=True, hidden=True)
        item_id = item.id
        if commit:
            db.commit()
    except BaseException:
        if commit:
            db.rollback()
        raise
    audit.record("hide", comic.id, src.name, src, None, reason=reason)
    return item if not commit else db.get(TrashItem, item_id)


def is_hidden(item: TrashItem) -> bool:
    return bool(getattr(item, "hidden", False))


def _record_trash(db: Session, comic: Comic, reason: str, src: Path, dest: Path, *, file_missing: bool,
                  hidden: bool = False) -> TrashItem:
    """The trash item and the hidden comic row. file_missing: the file was already gone, so the item only holds
    the row; its trash_path is a reserved slot with no file of ours, never deleted or restored (``has_file``)."""
    library = comic.library

    progress = [
        {"user_id": p.user_id, "page": p.page, "completed": p.completed,
         "completed_at": p.completed_at.isoformat() if p.completed_at else None}
        for p in db.scalars(select(ReadProgress).where(ReadProgress.comic_id == comic.id))
    ]
    alone = series_row(db, comic)  # 0.46: the series this trash empties, kept for the restore
    item = TrashItem(
        comic_id=comic.id,
        original_path=str(src),
        trash_path=str(dest),
        file_name=src.name,
        file_size=comic.file_size,
        library_name=library.name,
        reason=reason,
        snapshot_json=json.dumps({
            "series": comic.series.name if comic.series else comic.series_name,
            "number": comic.number,
            "number_kind": comic.number_kind,
            "title": comic.title,
            "year": comic.year,
            "format": comic.format,
            "publisher": comic.publisher_name,
            # 0.29: a special goes back into the series the user had put it in; 0.45: every comic goes back into
            # its run (``_home_series``)
            "series_id": comic.series_id,
            **({SERIES_ROW: alone} if alone else {}),
            **({"special": True} if comic.special else {}),
            **({"file_missing": True} if file_missing else {}),
        }, ensure_ascii=False),
        progress_json=json.dumps(progress),
        trashed_at=utcnow(),
        hidden=hidden,
    )
    db.add(item)
    db.flush()
    # keep the cover thumbnail so the trash page can show it
    cover = pages.cover_path(comic)
    if cover.exists():
        cover_file(item.id).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cover, cover_file(item.id))
    else:  # 0.49: ids come back after the trash is emptied: never an older item's cover under this id
        cover_file(item.id).unlink(missing_ok=True)
    pages.drop_caches(comic.id)
    comic.preview_json = None  # previews were dropped with the caches
    from .book_files import release

    release(db, comic)  # a book with other formats: the next format takes its place in the lists
    # The row stays (hidden) so the comic comes back under the same id; its series link is
    # dropped so counts and "next to read" ignore it meanwhile.
    comic.trashed = True
    comic.missing = True
    comic.path = str(dest)  # where the file really is (or its reserved slot); frees the original path for new files
    comic.series_id = None
    if library.is_dump:  # its proposal ends here: an accept never pulls the file out of the trash
        db.execute(update(OrganizeItem).where(OrganizeItem.comic_id == comic.id,
                                              OrganizeItem.status.not_in(["applied"]))
                   .values(status="trashed", message=None).execution_options(
                       synchronize_session="fetch", **dump_cache.described(ids=[comic.id])))
    db.flush()
    cleanup_empty_series(db)
    return item


SERIES_ROW = "series_row"  # 0.46: in TrashItem.snapshot_json, the series the trash emptied (every column)


def series_row(db: Session, comic: Comic) -> dict | None:
    """0.46: the comic is its series' only comic (no other comic, trashed or not, no variant cover keeps the
    series): every column of the series but its id, so a restore brings the series back as it was (its id, name,
    pin, start-year lock, ComicVine link, description, ...) after ``cleanup_empty_series`` removed it. None
    otherwise. A library can have many series of one comic, often linked to ComicVine or with a description."""
    from ..models import Series, VariantCover

    if not comic.series_id:
        return None
    series = db.get(Series, comic.series_id)
    if series is None:
        return None
    with db.no_autoflush:
        other = db.scalar(select(Comic.id).where(Comic.series_id == series.id, Comic.id != comic.id).limit(1))
        variant = db.scalar(select(VariantCover.id).where(VariantCover.series_id == series.id).limit(1))
    if other is not None or variant is not None:
        return None
    from . import queue, series_row as rows

    places = queue.series_places(db, series.id)  # the favourites and read-later queues it is in go with its row
    return rows.values(series) | {"id": series.id} | ({queue.PLACES: places} if places else {})


def _snap(item: TrashItem) -> dict:
    try:
        snap = json.loads(item.snapshot_json or "{}")
    except ValueError:
        return {}
    return snap if isinstance(snap, dict) else {}


def held_series_row(db: Session, series_id: int, *, exclude: int | None = None) -> dict | None:
    """0.46: the stored row of a series the trash emptied, from whichever trash item holds it (the comic that left
    the series last), or None. The trash is small: one LIKE prefilter, the JSON decides."""
    for other in db.scalars(select(TrashItem).where(TrashItem.id != (exclude or 0),
                                                    TrashItem.snapshot_json.like(f'%"{SERIES_ROW}"%'))):
        row = _snap(other).get(SERIES_ROW)
        if isinstance(row, dict) and row.get("id") == series_id:
            return row
    return None


def hand_over_series_row(db: Session, item: TrashItem) -> None:
    """0.46: an item deleted for good gives the series row it holds to another trash item of a comic that was in
    that series (and holds no row), so a later restore of that comic still brings the series back as it was."""
    from ..models import Series

    row = _snap(item).get(SERIES_ROW)
    if not isinstance(row, dict) or not row.get("id") or db.get(Series, row["id"]) is not None:
        return
    for other in db.scalars(select(TrashItem).where(
            TrashItem.id != item.id, TrashItem.snapshot_json.like(f'%"series_id": {int(row["id"])}%'))
            .order_by(TrashItem.id)):
        snap = _snap(other)
        if snap.get("series_id") == row["id"] and SERIES_ROW not in snap:
            other.snapshot_json = json.dumps(snap | {SERIES_ROW: row}, ensure_ascii=False)
            log.info("Trash item %s keeps the row of series %s (id %s) for its restore", other.id, row.get("name"),
                     row["id"])
            return


def revive_series(db: Session, item: TrashItem, library: Library):
    """0.46: the series the trash of this item emptied, back under its old id (when free) with every field
    it had, when it is gone, belongs to the restore's library and no series took its key meanwhile (then that one
    is of the name, and the run rule decides as before). Returns the series (added, not flushed) and its places in the
    users' lists (``queue.give_places``, once the series is written), or (None, None).
    0.46: a series emptied by several trashes is revived from the row another item holds (``held_series_row``)."""
    from ..models import Series

    try:
        snap = json.loads(item.snapshot_json or "{}")
    except ValueError:
        return None, None
    row = snap.get(SERIES_ROW)
    if not isinstance(row, dict) and snap.get("series_id") and db.get(Series, snap["series_id"]) is None:
        # 0.46: the series was emptied by several trashes; the item of the comic that left it last holds its row,
        # whichever comic is restored first (else the run rule could split it: a 2019 run and a 1973 run)
        row = held_series_row(db, snap["series_id"], exclude=item.id)
    if not isinstance(row, dict) or not row.get("id") or row.get("library_id") != library.id:
        return None, None
    if db.scalar(select(Series.id).where(Series.library_id == library.id, Series.key == row.get("key"))):
        return None, None  # still there (a variant kept it), or a series of the key was made since
    from . import queue, series_row as rows

    series = rows.revive(db, library.id, row, row["id"])  # with its id: no flush needed (nothing written before
    db.add(series)  # process_file)
    log.info("Restore: series %s (id %s) is back with its comic", series.name, series.id)
    return series, row.get(queue.PLACES)


def _remove_empty_dirs(start: Path, root: Path) -> None:
    from .folders import prune_empty

    prune_empty(start, root)  # one listing, junk only, rmdir (a file trashed in meanwhile stays)


def has_file(item: TrashItem) -> bool:
    """False for an item recorded for a comic whose file was already gone (nothing of ours at trash_path)."""
    try:
        return not json.loads(item.snapshot_json or "{}").get("file_missing")
    except ValueError:
        return True


def owns_file(db: Session, item: TrashItem) -> bool:
    """Is the file at trash_path this item's own? Not when its file was already gone (``has_file``), and not when
    the slot was handed out again: items recorded before ``file_missing`` existed reserved nothing, so a later
    trash item (or a comic row outside the trash) may hold a different file at the same path. A slot is reused
    only while no file is there, so the newest item on a path is the one whose file it is."""
    if not has_file(item):
        return False
    with db.no_autoflush:
        newer = db.scalar(select(TrashItem.id).where(TrashItem.trash_path == item.trash_path,
                                                     TrashItem.id > item.id).limit(1))
        other_comic = db.scalar(select(Comic.id).where(Comic.path == item.trash_path, Comic.trashed.is_(False),
                                                       Comic.id != (item.comic_id or 0)).limit(1))
    return newer is None and other_comic is None


ITEM_GONE = "Item not found in the trash"


class HiddenKept(ValueError):
    """Delete forever / Empty trash / the retention purge met a hidden item of an in-place library."""


AWAY = "The trash folder is not there (is its disk connected?)"
EXPIRED = "trash expired"


class TrashAway(OSError):
    """An item whose file is not at its place because the whole trash is not there: it is kept. Deleting it would only
    forget it, and its file would come back with the disk as a file nobody knows."""

    def __str__(self) -> str:
        return AWAY


def is_away(db: Session, item: TrashItem | None = None, *, empty_too: bool = False) -> bool:
    """The trash folder (for an ``item`` the one it went to, when the setting changed since) is not there.
    ``empty_too``: or nothing is in it. The folder a disk is mounted on looks like that without the disk, a trash
    emptied by hand too: only the user can tell (Delete forever, Empty trash), the retention waits."""
    root = settings_store.trash_dir(db)
    if item is not None and root not in Path(item.trash_path).parents:  # <the trash folder then>/<library>/...
        name = _safe_component(item.library_name or "")
        root = next((p.parent for p in reversed(Path(item.trash_path).parents) if p.name == name), None)
        if root is None:
            return False
    try:
        with os.scandir(root) as entries:
            return empty_too and next(entries, None) is None
    except OSError:
        return True


def delete_item(db: Session, item: TrashItem, action: str = "delete forever",
                wait: float | None = locks.DUMP_LOCK_WAIT) -> int:
    """Deletes the file for good. Returns the number of bytes freed.
    0.45: under DUMP_LOCK as a user request, like a restore (``wait`` seconds, None: as long as it
    takes; DumpBusy), with the item and its comic read again inside: an item a restore took back meanwhile (gone)
    raises LookupError, and a comic that is no longer trashed is never deleted. No write may be open (locks.py);
    the caller commits.
    Also under FILES_LOCK (before DUMP_LOCK, the app's lock order), so a fast-lane trash
    job never moves a file into the folder this delete is removing; a request waits FILES_REQUEST_WAIT (FilesBusy),
    the trash_purge job (``wait`` None) already holds it as a file-changing job (an RLock)."""
    item_id = item.id
    if wait is None:
        files = locks.FILES_LOCK.acquire()
    else:
        files = locks.FILES_LOCK.acquire(timeout=locks.FILES_REQUEST_WAIT)
    if not files:
        raise locks.FilesBusy(locks.FILES_MOVING)
    try:
        if not locks.acquire_for_owner(wait):
            raise locks.DumpBusy(locks.DUMP_BUSY)
        try:
            fresh = db.get(TrashItem, item_id, populate_existing=True)
            if fresh is None:
                raise LookupError(ITEM_GONE)
            return _delete_item(db, fresh, action)
        finally:
            locks.DUMP_LOCK.release()
    finally:
        locks.FILES_LOCK.release()


def _delete_item(db: Session, item: TrashItem, action: str) -> int:
    if is_hidden(item):  # its file is in the library: deleting the row would only bring it back at the next scan
        raise HiddenKept(HIDDEN_KEPT)
    comic = db.get(Comic, item.comic_id, populate_existing=True) if item.comic_id else None
    if comic is not None and not comic.trashed:  # revived meanwhile: its file is in the library now
        log.info("Trash item %s: comic %s is no longer in the trash; nothing deleted", item.id, comic.id)
        raise LookupError(ITEM_GONE)
    freed = 0
    owned = owns_file(db, item)
    if owned and not os.path.lexists(item.trash_path) and is_away(db, item, empty_too=action == EXPIRED):
        raise TrashAway()
    from .own_files import delete_files as delete_own_file, is_own_item

    if is_own_item(item):  # one of the user's own files (services/own_files.py): only that file
        if owned:
            try:
                freed = delete_own_file(item)
            except OSError as exc:
                log.warning("Cannot delete %s: %s", item.trash_path, exc)
                raise
            _remove_empty_dirs(Path(item.trash_path).parent, settings_store.trash_dir(db))
        audit.record(action, None, item.file_name, item.trash_path, None, original=item.original_path, own_file=True)
        cover_file(item.id).unlink(missing_ok=True)
        db.delete(item)
        db.flush()
        return freed
    if item.article_id:  # a saved article (its folder) and its row
        from ..models import Article
        from .articles import delete_files as delete_article_files

        if owned:
            try:
                freed = delete_article_files(item)
            except OSError as exc:
                log.warning("Cannot delete %s: %s", item.trash_path, exc)
                raise
            _remove_empty_dirs(Path(item.trash_path).parent, settings_store.trash_dir(db))
        audit.record(action, None, item.file_name, item.trash_path, None, original=item.original_path,
                     article=item.article_id)
        cover_file(item.id).unlink(missing_ok=True)
        art = db.get(Article, item.article_id)
        if art is not None and art.trashed and art.path == item.trash_path:  # ids come back: only its own row
            db.delete(art)  # read states go with it
        db.delete(item)
        db.flush()
        return freed
    if item.watch_id:  # an EXPERIMENTAL Watch later video (its folder) and its row
        from ..models import WatchVideo
        from .watch_later import delete_files as delete_watch_files, drop_thumb

        if owned:
            try:
                freed = delete_watch_files(item)
            except OSError as exc:
                log.warning("Cannot delete %s: %s", item.trash_path, exc)
                raise
            _remove_empty_dirs(Path(item.trash_path).parent, settings_store.trash_dir(db))
        audit.record(action, None, item.file_name, item.trash_path, None, original=item.original_path,
                     watch=item.watch_id)
        cover_file(item.id).unlink(missing_ok=True)
        wv = db.get(WatchVideo, item.watch_id)
        if wv is not None and wv.trashed and wv.path == item.trash_path:  # ids come back: only its own row
            drop_thumb(wv)
            db.delete(wv)  # watched states go with it
        db.delete(item)
        db.flush()
        return freed
    if item.podcast_id:  # a podcast (its folder) and its row; or one episode's video
        from ..models import Podcast
        from .podcasts import delete_files as delete_podcast_files, forget_file, is_file_item

        if owned:
            try:
                freed = delete_podcast_files(item, db)
            except OSError as exc:
                log.warning("Cannot delete %s: %s", item.trash_path, exc)
                raise
            _remove_empty_dirs(Path(item.trash_path).parent, settings_store.trash_dir(db))
        audit.record(action, None, item.file_name, item.trash_path, None, original=item.original_path,
                     podcast=item.podcast_id)
        cover_file(item.id).unlink(missing_ok=True)
        if is_file_item(item):
            forget_file(db, item)
        else:
            pod = db.get(Podcast, item.podcast_id)
            if pod is not None and pod.trashed and pod.path == item.trash_path:  # ids come back: only its own row
                db.delete(pod)  # progress and extract rows go with it
        db.delete(item)
        db.flush()
        return freed
    if item.video_id:  # a video course (its folder, or a loose video) and its row; or one attachment
        from ..models import VideoCourse
        from .videos import delete_files as delete_video_files, forget_lesson_progress, is_attachment_item, is_lesson_item

        if owned:
            try:
                freed = delete_video_files(item, db)
            except OSError as exc:
                log.warning("Cannot delete %s: %s", item.trash_path, exc)
                raise
            _remove_empty_dirs(Path(item.trash_path).parent, settings_store.trash_dir(db))
        audit.record(action, None, item.file_name, item.trash_path, None, original=item.original_path,
                     video=item.video_id)
        cover_file(item.id).unlink(missing_ok=True)
        if is_lesson_item(item):  # a lesson deleted for good: its progress rows (kept for a restore) go
            forget_lesson_progress(db, item)
        if not is_attachment_item(item):
            course = db.get(VideoCourse, item.video_id)
            if course is not None and course.trashed and (course.path == item.trash_path
                                                          or str(Path(course.path).parent) == item.trash_path):
                db.delete(course)  # progress and links go with it
        db.delete(item)
        db.flush()
        return freed
    if item.audiobook_id:  # an audiobook (a whole folder of tracks, or one file) and its row
        from ..models import Audiobook
        from .audiobooks import delete_files

        if owned:
            try:
                freed = delete_files(item, db)
            except OSError as exc:
                log.warning("Cannot delete %s: %s", item.trash_path, exc)
                raise
            _remove_empty_dirs(Path(item.trash_path).parent, settings_store.trash_dir(db))
        audit.record(action, None, item.file_name, item.trash_path, None, original=item.original_path,
                     audiobook=item.audiobook_id)
        cover_file(item.id).unlink(missing_ok=True)
        book = db.get(Audiobook, item.audiobook_id)
        if book is not None and book.trashed and book.path == item.trash_path:  # ids come back: only its own row
            db.delete(book)  # progress and links go with it
        db.delete(item)
        db.flush()
        return freed
    if owned:  # an item whose file was already gone owns nothing at trash_path: never delete there
        path = Path(item.trash_path)
        try:
            if path.is_file():
                freed = path.stat().st_size
                path.unlink()
            sidecar.sidecar_path(path).unlink(missing_ok=True)
            from .story_arc import companion_txt

            if (listed := companion_txt(path)) is not None:  # a story arc's .txt list went to the trash with it
                listed.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("Cannot delete %s: %s", path, exc)
            raise
        _remove_empty_dirs(path.parent, settings_store.trash_dir(db))
    audit.record(action, item.comic_id, item.file_name, item.trash_path, None, original=item.original_path,
                 **({} if owned else {"file_kept": "not this item's file"}))
    cover_file(item.id).unlink(missing_ok=True)
    if item.variant_id:  # a variant cover (0.29): its row goes with the file
        from .variants import forget

        forget(db, item)
    if comic is not None and comic.trashed:
        from . import book_files, reading_stats

        book_files.before_purge(db, comic)
        reading_stats.keep(db, [comic.id])
        db.delete(comic)  # now the comic is really gone (progress goes with it)
    hand_over_series_row(db, item)  # 0.46: another comic of the emptied series still in the trash keeps it
    db.delete(item)
    db.flush()
    return freed


def _delete_each(db: Session, ids: list[int], action: str, wait: float | None) -> tuple[int, int]:
    """0.45: one item at a time, each committed on its own (a failure halfway keeps what was done); an item a
    restore took back meanwhile is skipped. DumpBusy (only with a ``wait``) stops at that item."""
    count = freed = 0
    db.commit()  # no write open while DUMP_LOCK is waited for
    for item_id in ids:
        item = db.get(TrashItem, item_id)
        if item is None:
            continue
        try:
            freed += delete_item(db, item, action, wait)
            db.commit()
            count += 1
        except (OSError, LookupError, HiddenKept):
            db.rollback()
            continue
    return count, freed


def purge_expired(db: Session) -> tuple[int, int]:
    days = retention_days(db)
    if days <= 0:
        return 0, 0
    cutoff = utcnow() - timedelta(days=days)
    ids = list(db.scalars(select(TrashItem.id).where(TrashItem.trashed_at <= cutoff, TrashItem.hidden.is_(False))
                          .order_by(TrashItem.id)))
    return _delete_each(db, ids, EXPIRED, None)  # the trash_purge job: waits for the Dump


def has_expired(db: Session) -> bool:
    days = retention_days(db)
    if days <= 0:
        return False
    cutoff = utcnow() - timedelta(days=days)
    return db.scalar(select(TrashItem.id).where(TrashItem.trashed_at <= cutoff, TrashItem.hidden.is_(False))
                     .limit(1)) is not None


def empty(db: Session) -> tuple[int, int]:
    """Every item, one at a time (DumpBusy when a long job holds the Dump before the first one, FilesBusy when a
    job moving files holds FILES_LOCK; TrashAway when the trash folder is not there)."""
    if is_away(db):
        raise TrashAway()
    ids = list(db.scalars(select(TrashItem.id).where(TrashItem.hidden.is_(False)).order_by(TrashItem.id)))
    return _delete_each(db, ids, "empty trash", locks.DUMP_LOCK_WAIT)


def restore_item(db: Session, item: TrashItem, *, commit: bool = False) -> Comic | None:
    """Moves the file back where it was. The comic's own row is revived when it still
    exists (same id, progress, metadata, cover — without reading the archive again);
    otherwise the file is re-imported and the progress snapshot replayed.
    Holds DUMP_LOCK as a user request (a restore into the Dump or next to an accept's target must not race it; the
    caller has no write open); DumpBusy when a long job keeps it. The name is claimed by the move itself (never
    over a file that took it meanwhile). commit: commits here; whatever fails after the move puts the file back
    into the trash (verified), so it never sits outside the trash while its item says it is inside."""
    with locks.files_for_request():  # 0.46: never beside a job moving files (FilesBusy)
        if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
            raise locks.DumpBusy(locks.DUMP_BUSY)
        try:
            return _restore_item(db, item, commit)
        finally:
            locks.DUMP_LOCK.release()


def _restore_item(db: Session, item: TrashItem, commit: bool) -> Comic | None:
    from .organizer import dump_library
    from .scanner import library_for_path

    db.refresh(item)
    if is_hidden(item):  # an in-place library's hidden item (any kind): shown again, nothing moves
        return _unhide(db, item, commit)
    from .own_files import is_own_item

    if is_own_item(item):  # one of the user's own files back into its own folder
        from .own_files import restore as restore_own

        restore_own(db, item)
        return None
    if item.variant_id:  # a variant cover (0.29): back into its series' variant folder
        from .variants import restore_variant

        restore_variant(db, item)
        return None
    if item.article_id:  # a saved article's folder back where it was
        from .articles import restore as restore_article

        restore_article(db, item)
        return None
    if item.watch_id:  # a Watch later video's folder back where it was
        from .watch_later import restore as restore_watch

        restore_watch(db, item)
        return None
    if item.podcast_id:  # a podcast's folder (or one episode's video) back where it was
        from .podcasts import restore as restore_podcast

        restore_podcast(db, item)
        return None
    if item.video_id:  # a video course's folder (or one of its attachments) back where it was
        from .videos import restore as restore_video

        restore_video(db, item)
        return None
    if item.audiobook_id:  # an audiobook's folder or file back where it was
        from .audiobooks import restore as restore_audiobook

        restore_audiobook(db, item)
        return None
    src = Path(item.trash_path)
    if not owns_file(db, item) or not src.is_file():
        raise FileNotFoundError(f"File is no longer in the trash: {src}")
    libraries = list(db.scalars(select(Library)))
    dest = Path(item.original_path)
    library = library_for_path(libraries, dest)
    if library is not None:
        library_disk.require(db, library)  # its disk is away: the file waits in the trash for its own place
    if library is None or not Path(library.path).is_dir():
        library = dump_library(db)
        if library is None:
            raise ValueError("No library to restore into")
        dest = Path(library.path) / item.file_name
    before = safe_move.stamp(src)
    dest, step = _move(db, item.id, src, dest, RESTORED, commit)  # a missing row may still hold the original path
    iostats.record("file_move")
    item_id, comic_id, file_name = item.id, item.comic_id, item.file_name
    try:
        safe_move.move_sidecar(src, dest)
        comic = _revive(db, item, library, dest, src)
        if commit:
            db.commit()
    except BaseException:
        if commit:
            db.rollback()
        if safe_move.move_back(src, dest, before):  # back into the trash, where the item still points
            step.finish()
            log.info("Restore of %s undone: the file is back in the trash", file_name)
        raise
    step.finish()
    audit.record("restore", comic.id if comic is not None else comic_id, file_name, src, dest,
                 item=item_id)
    _remove_empty_dirs(src.parent, settings_store.trash_dir(db))
    return comic


NO_LIBRARY_FOR_IT = ("The library it was in is no longer in the app, or its folder is not there: "
                     "add it again in Admin → Libraries, then restore this")


def media_row(db: Session, item: TrashItem):
    """The row of the audiobook, course, podcast, article or saved video in the trash; None when it is gone (its
    library was removed from the app). Ids come back: a row that does not say it lies in this trash place is another
    one's."""
    model, _kind, row_id = _media_of(item)
    row = db.get(model, row_id)
    if row is None or not row.trashed:
        return None
    at_home = row.path == item.trash_path or (item.video_id is not None and Path(row.path).parent == Path(item.trash_path))
    return row if at_home else None


def owner_gone(db: Session, item: TrashItem) -> bool:
    """The audiobook, course, ... the item names (or is a part of) is no longer in the app: nothing under that id, or
    one added after the item went to the trash."""
    if (of := _media_of(item)) is None:
        return False
    row = db.get(of[0], of[2])
    return row is None or bool(item.trashed_at and row.added_at > item.trashed_at)


def _media_of(item: TrashItem) -> tuple | None:
    """(model, kind of its library, row id) of an item that is an audiobook, a course, a podcast, ..."""
    for model, kind, row_id in ((Audiobook, KIND_AUDIOBOOK, item.audiobook_id), (VideoCourse, KIND_VIDEO, item.video_id),
                                (Podcast, KIND_PODCAST, item.podcast_id), (Article, KIND_ARTICLE, item.article_id),
                                (WatchVideo, KIND_WATCH, item.watch_id)):
        if row_id:
            return model, kind, row_id
    return None


def put_files_back(db: Session, item: TrashItem) -> None:
    """A trashed audiobook, course, podcast, article or saved video whose row is gone (``media_row``): its files go
    back where they were and a scan makes a new row of them. Only into a library of its kind that is there: anywhere
    else nobody would find them again. Commits."""
    from . import audiobooks
    from .scanner import library_for_path

    model, kind, _row_id = _media_of(item)
    src, dest = Path(item.trash_path), Path(item.original_path)
    if not src.exists():
        raise FileNotFoundError(f"No longer in the trash: {src}")
    library = library_for_path(list(db.scalars(select(Library))), dest)
    if library is None or not (library.is_dump or library.kind == kind) or not Path(library.path).is_dir():
        raise ValueError(NO_LIBRARY_FOR_IT)

    def taken(path: Path) -> bool:
        return db.scalar(select(model.id).where(model.path == str(path)).limit(1)) is not None

    whole = json.loads(item.snapshot_json or "{}").get("whole", True)
    others = [p for p in map(Path, db.scalars(select(TrashItem.trash_path).where(TrashItem.id != item.id)))
              if audiobooks._inside(p, src)]
    if src.is_file():
        move = audiobooks.move_single(src, dest, db=db)
    elif whole and not others:
        move = audiobooks.move_folder(src, dest, db=db, kind=kind, taken=taken)
    else:
        files = [f for f in audiobooks._listed_files(db, item)
                 if not any(f == o or audiobooks._inside(f, o) for o in others)]
        move = audiobooks.move_folder(src, dest, db=db, files=files, merge=True, kind=kind, taken=taken)
    iostats.record("file_move")
    move.finish()  # before the commit: no row will tell a start after a crash that this move was meant to stay
    try:
        cover_file(item.id).unlink(missing_ok=True)
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    if src.is_dir():
        audiobooks._prune(src)
    audit.record("restore", None, src.name, src, move.target)
    from ..jobs import enqueue

    enqueue("scan_paths", {"paths": [str(move.target)]})


HIDDEN_GONE = "The file is no longer in its folder (moved or deleted outside the app): nothing to show again"


def _unhide(db: Session, item: TrashItem, commit: bool) -> Comic | None:
    """A hidden item of an in-place library back in the lists: the database only (the file never left its
    place). An audiobook, course or podcast goes back through its own module; a comic keeps its id and progress."""
    from .scanner import library_for_path

    path = Path(item.trash_path)
    if item.audiobook_id or item.video_id or item.podcast_id:
        from . import hidden_media

        hidden_media.unhide(db, item)
        if commit:
            db.commit()
        return None
    if not path.is_file():
        raise FileNotFoundError(HIDDEN_GONE)
    library = library_for_path(list(db.scalars(select(Library))), path)
    if library is None:
        raise FileNotFoundError(HIDDEN_GONE)
    try:
        comic = _revive(db, item, library, path, path)
        if commit:
            db.commit()
    except BaseException:
        if commit:
            db.rollback()
        raise
    audit.record("unhide", comic.id, path.name, None, path)
    return comic


def _revive(db: Session, item: TrashItem, library: Library, dest: Path, src: Path) -> Comic:
    from . import book_files
    from .library import assign_series, note_rename
    from .organizer import propose
    from .scanner import process_file

    comic = db.get(Comic, item.comic_id) if item.comic_id else None
    revive = comic is not None and comic.trashed
    if revive:
        # 0.40: nothing written before process_file: a file it has to read (changed in the trash, a read that
        # failed because of the server) is read without SQLite's write lock; the row is passed on with its changes
        with db.no_autoflush:
            comic.trashed = False
            comic.missing = False
            comic.path, comic.file_name = str(dest), dest.name
            comic.library_id, comic.library = library.id, library
            book_files.returning(db, comic)
            kept_cover = cover_file(item.id)
            if kept_cover.exists():  # the cover thumbnail was kept for the trash page: reuse it
                target = pages.cover_path(comic)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(kept_cover, target)
            home = places = None
            if comic.series_id is None:  # back into the series (run) it left: assign_series keeps it there
                # 0.46: a series the trash emptied comes back as it was; else the 0.45 home series
                home, places = revive_series(db, item, library)
                home = home or _home_series(db, item, comic, library)
                if home is not None:
                    comic.series_id = home.id
        process_file(db, library, dest, dest.stat(), row=comic)  # unchanged file (size/mtime): no archive read
        db.flush()
        if places:
            from .queue import give_places

            give_places(db, {home.id: places})
        assign_series(db, comic, library, back=home is not None and comic.series_id == home.id)
        book_files.regroup(db, library, dest.parent)  # back next to its book's other files: linked again by name
    else:
        comic = process_file(db, library, dest, dest.stat())
    note_rename(comic, item.file_name, dest.name)
    # an account made since may have the id of one deleted meanwhile: that reading is not theirs
    user_ids = set(db.scalars(select(User.id).where(User.created_at <= item.trashed_at)))
    for p in json.loads(item.progress_json or "[]"):
        if p.get("user_id") not in user_ids or db.get(ReadProgress, (p["user_id"], comic.id)):
            continue
        db.add(ReadProgress(
            user_id=p["user_id"], comic_id=comic.id, page=p.get("page", 0), completed=bool(p.get("completed")),
            completed_at=datetime.fromisoformat(p["completed_at"]) if p.get("completed_at") else None,
            updated_at=utcnow(),
        ))
    if library.is_dump:
        propose(db, comic)  # its proposal (ended when it was trashed) is offered again
    cover_file(item.id).unlink(missing_ok=True)
    db.delete(item)
    db.flush()
    return comic


def _home_series(db: Session, item: TrashItem, comic: Comic, library: Library):
    """The series a restored comic goes back to, or None (``assign_series`` decides, as for a new file).
    0.29: a special goes back into the series the user put it in. 0.45: every comic goes back
    into its run when that series still exists in the restore's library and is still a series of the comic's
    name (its key, or a series a user pinned); a trash drops the series link, and the run rule alone could put
    a restored comic into another run (two TPB runs of one name, a 1991 run next to a 2019 one). Items
    trashed before the snapshot kept the series (``series_id`` missing): the run of the name that holds the
    other files of the original folder, else the one run whose years cover the comic's year."""
    from ..models import Series
    from .filename_parser import series_key

    try:
        snap = json.loads(item.snapshot_json or "{}")
    except ValueError:
        snap = {}
    if comic.special:  # 0.29: the user's series, whatever its name
        home = db.get(Series, snap["series_id"]) if snap.get("series_id") else None
        return home if home is not None and home.library_id == library.id else None
    key = series_key((comic.series_name or "").strip() or Path(comic.file_name).stem)

    def of_name(series) -> bool:
        return series.key == key or series.key.startswith(key + "@")

    if "series_id" in snap:
        home = db.get(Series, snap["series_id"]) if snap["series_id"] else None
        if home is None or home.library_id != library.id:
            return None
        from . import series_rules

        return home if series_rules.name_by(home) or of_name(home) else None
    runs = {s.id: s for s in db.scalars(select(Series).where(Series.library_id == library.id))
            if of_name(s)}
    if not runs:
        return None
    folder = str(Path(item.original_path).parent)
    with db.no_autoflush:
        here = {sid for path, sid in db.execute(
            select(Comic.path, Comic.series_id).where(Comic.path.like(folder.replace("%", "_") + "/%"),
                                                      Comic.trashed.is_(False), Comic.series_id.is_not(None)))
            if str(Path(path).parent) == folder}
        if len(here) == 1 and (sid := next(iter(here))) in runs:
            return runs[sid]
        if not comic.year:
            return None
        spans = {sid: (lo, hi) for sid, lo, hi in db.execute(
            select(Comic.series_id, func.min(Comic.year), func.max(Comic.year))
            .where(Comic.series_id.in_(list(runs)), Comic.trashed.is_(False)).group_by(Comic.series_id))}
    fits = [s for s in runs.values()
            if s.year == comic.year or (spans.get(s.id) and spans[s.id][0] is not None
                                        and spans[s.id][0] <= comic.year <= spans[s.id][1])]
    return fits[0] if len(fits) == 1 else None


def repair_double_items(db: Session) -> int:
    """Startup repair for 0.25 and older: two trashes of one comic at the same moment left
    a second TrashItem whose trash_path is a reserved slot with no file (the first one had moved the file), and
    the comic row pointing at that empty slot. Such an item (its comic has another item whose file is in the
    trash, its own path holds nothing) is removed, and the comic row points at the real item's file again, so the
    real item restores normally. Database only, plus the bogus item's cached cover; never touches a comic file.
    Idempotent. Returns how many items were removed."""
    from sqlalchemy import func

    removed = 0
    comic_ids = list(db.scalars(select(TrashItem.comic_id).where(TrashItem.comic_id.is_not(None))
                                .group_by(TrashItem.comic_id).having(func.count(TrashItem.id) > 1)))
    for comic_id in comic_ids:
        items = list(db.scalars(select(TrashItem).where(TrashItem.comic_id == comic_id).order_by(TrashItem.id)))
        real = [i for i in items if has_file(i) and Path(i.trash_path).is_file() and owns_file(db, i)]
        if len(real) != 1:
            continue  # nothing to point at, or several real files: left for the user to decide
        keep = real[0]
        comic = db.get(Comic, comic_id)
        for bogus in items:
            if bogus.id == keep.id or Path(bogus.trash_path).exists():
                continue
            log.warning("Trash repair: item %s of comic %s (%s) points at %s, which holds no file; the comic's "
                        "file is item %s at %s. Removing item %s.", bogus.id, comic_id, bogus.file_name,
                        bogus.trash_path, keep.id, keep.trash_path, bogus.id)
            if comic is not None and comic.trashed and comic.path == bogus.trash_path:
                comic.path = keep.trash_path
            cover_file(bogus.id).unlink(missing_ok=True)
            db.delete(bogus)
            removed += 1
    if removed:
        db.flush()
    return removed


UNTRACKED_LIMIT = 500  # paths listed; the count covers all


def untracked_files(db: Session, limit: int = UNTRACKED_LIMIT) -> dict:
    """0.46: files in the trash folder that no trash item records (put there by hand, or left by an older version
    or a crash). Read only: one walk of the folder, nothing is moved or deleted (the app never touches them).
    A tracked file's sidecar and story arc list belong to it; macOS/Windows junk and the app's own working files
    (listed by the disk cleanup) are not counted. Returns {root, count, size, items: [{path, size, mtime}]}."""
    from .disk_cleanup import is_app_temp
    from .folders import is_junk_file
    from .story_arc import companion_for

    root = settings_store.trash_dir(db)
    known: set[str] = set()
    folders: list[str] = []  # a trashed audiobook folder: every file inside is its own
    for path, audiobook_id, video_id, podcast_id, article_id, watch_id in db.execute(select(
            TrashItem.trash_path, TrashItem.audiobook_id, TrashItem.video_id, TrashItem.podcast_id,
            TrashItem.article_id, TrashItem.watch_id)):
        p = Path(path)
        known.update({str(p), str(sidecar.sidecar_path(p)), str(companion_for(p, Path("x.txt")))})
        if audiobook_id or video_id or podcast_id or article_id or watch_id:  # a video course's folder too (an attachment item is a file: in ``known``)
            folders.append(str(p).rstrip("/") + "/")
    items: list[dict] = []
    count = size = 0
    if root.is_dir():
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                path = Path(dirpath) / name
                if str(path) in known or is_app_temp(name) or is_junk_file(path) \
                        or any(str(path).startswith(f) for f in folders):
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                count += 1
                size += st.st_size
                if len(items) < limit:
                    items.append({"path": str(path.relative_to(root)), "size": st.st_size,
                                  "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
    items.sort(key=lambda i: i["path"])
    return {"root": str(root), "count": count, "size": size, "items": items}
