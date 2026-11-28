"""Comics to the trash: one (``POST /comics/{id}/trash``) or many (0.43, ``POST /comics/trash``, the "Move to trash"
of the selection bar). One path for both, so a selection does exactly what the single button does per comic:

* a Dump file goes through the user's Dump queue (services/dump_actions.py: applied at once when the Dump is
  free, else stored and applied by the ``dump_actions`` job);
* a library comic: ``with_files`` takes a book's other formats and attachments along (each its own trash item),
  every file committed on its own (a failure halfway never leaves a moved file without its trash item),
  the book itself last; the trash folder is the checked one (settings_store.trash_dir) and every move is logged
  (audit FILE lines, actor = the user).

Many comics (more than ``INLINE_MAX``) run as the ``trash_comics`` job, like "Delete selected" on the Duplicates
page (0.45: on the fast lane, apart from the main lane's file-changing jobs through locks.FILES_LOCK).
"""

from sqlalchemy.orm import Session

from ..models import Comic

INLINE_MAX = 20  # like services/duplicates.INLINE_TRASH_MAX
GONE = "Not found (deleted meanwhile)"
ALREADY = "Already in the trash"
MISSING = "The file is missing from the disk"


class QueueInstead(Exception):
    """0.45: a request cannot move a library file now (FILES_LOCK taken by a main-lane job moving files, or the
    Dump held by a scan): the caller queues the ``trash_comics`` job for it instead (``queue_job``)."""


def queue_job(comic_ids: list[int], *, with_files: bool, by: str | None) -> int:
    """The ``trash_comics`` job for these comics (the fast lane; it waits for the main lane's file job)."""
    from .. import jobs

    return jobs.enqueue("trash_comics", {"comic_ids": list(comic_ids), "with_files": with_files, "by": by},
                        dedupe=False, by_owner=True)


class TrashRefused(Exception):
    """The comic was not trashed: ``status`` is the HTTP status the single route answers with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def trash_comic(db: Session, comic: Comic, *, with_files: bool, by: str | None, inline: bool = True) -> dict:
    """One comic to the trash (``with_files``: a book with its formats and attachments). Returns {"ok", "queued"
    (a Dump file waiting for the Dump), "trash_id", "with_files"}; TrashRefused when it cannot be done.
    0.45: a library comic's files move under trash.library_trash_guard (FILES_LOCK; inline, from a request, also
    DUMP_LOCK as the user): QueueInstead when they are busy (the caller queues the trash_comics job)."""
    from .. import audit, locks
    from ..locks import BeingMoved
    from . import book_files
    from .trash import library_trash_guard, move_to_trash

    extra = book_files.children(db, comic) if with_files and not comic.book_id else []
    if comic.library.is_dump or any(c.library.is_dump for c in extra):
        from . import dump_actions

        action = dump_actions.record(db, dump_actions.TRASH, comic.id,
                                     payload={"reason": "manual", "with_files": bool(with_files), "by": by})
        with audit.actor(by or "owner"):
            applied, error, trash_id = dump_actions.run_now_or_queue(db, action)
        if isinstance(error, BeingMoved):
            raise TrashRefused(409, str(error))
        if error is not None:
            raise TrashRefused(404 if isinstance(error, LookupError) else 400, str(error))
        return {"ok": True, "queued": not applied, "trash_id": trash_id if applied else None,
                "with_files": len(extra)}
    db.commit()  # reads only so far: no write may be open while the locks are waited for (locks.py)
    try:
        with library_trash_guard(db, comic, locks.OWNER_INLINE_WAIT, dump=inline), audit.actor(by or "owner"):
            extra = book_files.children(db, comic) if with_files and not comic.book_id else []  # as they are now
            for child in extra:
                try:
                    move_to_trash(db, child, reason="manual", commit=True)
                except OSError as exc:
                    raise TrashRefused(500, f"Cannot move {child.file_name} to the trash: {exc}") from None
            try:
                item = move_to_trash(db, comic, reason="manual", commit=True)
            except OSError as exc:
                raise TrashRefused(500, f"Cannot move the file to the trash: {exc}") from None
    except (locks.FilesBusy, locks.DumpBusy) as exc:
        db.rollback()
        if inline:
            raise QueueInstead(str(exc)) from None
        raise TrashRefused(503, str(exc)) from None
    return {"ok": True, "queued": False, "trash_id": item.id, "with_files": len(extra)}


def trash_many(db: Session, comic_ids: list[int], *, with_files: bool, by: str | None, ctx=None) -> dict:
    """The selection, comic by comic (each one as ``trash_comic``); gone or already trashed comics, and files of a
    book that went with their book earlier in the list, are skipped with the reason. {trashed, queued, skipped:
    [{comic_id, reason}], series_ids}."""
    ids = list(dict.fromkeys(int(i) for i in comic_ids))
    trashed = queued = 0
    skipped: list[dict] = []
    series_ids: set[int] = set()
    job_id = None
    if ctx is not None:
        ctx.update(total=len(ids))
    for n, cid in enumerate(ids):
        comic = db.get(Comic, cid)
        if comic is not None:
            db.refresh(comic)  # another request (or an earlier book of this list) may have trashed it meanwhile
        if comic is None:
            skipped.append({"comic_id": cid, "reason": GONE})
            continue
        if comic.trashed:
            skipped.append({"comic_id": cid, "reason": ALREADY})
            continue
        if comic.missing:
            skipped.append({"comic_id": cid, "reason": MISSING})
            continue
        if ctx is not None:
            ctx.update(progress=n, message=comic.file_name)
        series_id = comic.series_id
        try:
            out = trash_comic(db, comic, with_files=with_files, by=by, inline=ctx is None)
        except QueueInstead:  # 0.45: a request while files are being moved: the rest as a job
            job_id = queue_job(ids[n:], with_files=with_files, by=by)
            break
        except TrashRefused as exc:
            db.rollback()
            skipped.append({"comic_id": cid, "reason": str(exc)})
            if ctx is not None:
                ctx.fail_item(cid, str(exc))
            continue
        if out["queued"]:
            queued += 1
        else:
            trashed += 1
        if series_id:
            series_ids.add(series_id)
    if ctx is not None:
        ctx.update(progress=len(ids))
    out = {"trashed": trashed, "queued": queued, "skipped": skipped, "series_ids": sorted(series_ids)}
    if job_id is not None:
        out |= {"job_id": job_id, "queued_files": len(ids) - n}
    return out
