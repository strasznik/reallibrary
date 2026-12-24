"""The user's Dump edits and trash requests: applied in the order they were made, never refused only because a
background job is busy (there is a queue, the queue handles it).

A request stores its action first (``record``, a DumpAction row) and then asks for DUMP_LOCK as the user
(``locks.acquire_for_owner``, background work yields to it) for at most ``locks.OWNER_INLINE_WAIT``:

* got it: every waiting action is applied now, in id order (``apply_pending``), and the request answers with
  the result (200, or 409/404 for a real conflict: the file was accepted and is being moved, or is gone);
* not (a scan holds the Dump for the whole job): the ``dump_actions`` job on the fast lane applies them as soon
  as the Dump is free, and the request answers 202. Meanwhile the Dump list shows the edits (``overlay``,
  ``"pending": true``) and hides the files waiting for the trash.

Ids give the order, whoever applies them: an edit queued during a scan and a later one made inline both run in
the order they were made (the inline one applies the waiting ones first), so the last edit wins per field. An
accept (``dump_apply``) applies the waiting actions before it moves anything, so a file goes where the proposal
the user last saw says. The rows survive a restart (``jobs._recover`` and the scheduler queue the job again).
"""

from __future__ import annotations

import json
import logging

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import audit, locks
from ..models import Comic, DumpAction, OrganizeItem, utcnow
from . import dump_cache

log = logging.getLogger(__name__)

EDIT, TRASH = "edit", "trash"
EDIT_FIELDS = ("library_id", "publisher", "series", "number", "year", "format", "title", "run_year", "book_type",
               "author", "universe")  # 0.56, 0.79


class Gone(LookupError):
    """The proposal or the file no longer exists."""


class NotTheSameFile(LookupError):
    """The comic id of a stored action now names another file (SQLite reuses the ids of deleted rows, a restored
    backup brings other rows back): the action is dropped, never applied to the other file."""


def _identity(comic: Comic | None) -> dict | None:
    if comic is None:
        return None
    return {"path": comic.path, "size": comic.file_size, "mtime": comic.file_mtime}


def record(db: Session, kind: str, comic_id: int, item_id: int | None = None, payload: dict | None = None) -> int:
    """Stores an action and commits (nothing may stay open while the caller waits for DUMP_LOCK). The payload
    keeps which file it was meant for (path, size, mtime) and the proposal's id, checked when it is applied."""
    payload = dict(payload or {})
    payload["file"] = _identity(db.get(Comic, comic_id))
    payload["item_id"] = item_id
    action = DumpAction(kind=kind, comic_id=comic_id, item_id=item_id,
                        payload_json=json.dumps(payload, sort_keys=True, ensure_ascii=False))
    db.add(action)
    db.flush()
    action_id = action.id
    db.commit()
    return action_id


def _restore_cutoff(db: Session) -> datetime | None:
    from .. import settings_store

    stamp = settings_store.get_setting(db, RESTORED_AT)
    try:
        return datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return None


def has_pending(db: Session) -> bool:
    """Actions waiting to be applied; never the ones recorded before the last backup restore (the scheduler and
    a restart queue the job from this, so those are never re-queued)."""
    q = select(DumpAction.id)
    cutoff = _restore_cutoff(db)
    if cutoff is not None:
        q = q.where(DumpAction.created_at > cutoff)
    return db.scalar(q.limit(1)) is not None


def pending_edits(db: Session) -> dict[int, dict]:
    """item id -> the waiting changes merged in order (the last edit of a field wins)."""
    out: dict[int, dict] = {}
    for action in db.scalars(select(DumpAction).where(DumpAction.kind == EDIT).order_by(DumpAction.id)):
        out.setdefault(action.item_id, {}).update(json.loads(action.payload_json or "{}").get("changes") or {})
    return out


def pending_trash(db: Session) -> set[int]:
    """Comic ids waiting for the trash: no longer listed in the Dump."""
    return set(db.scalars(select(DumpAction.comic_id).where(DumpAction.kind == TRASH)))


def overlay(entry: dict, changes: dict | None) -> dict:
    """A Dump list entry as it will be once its waiting edits are applied."""
    if not changes:
        return entry
    shown = {k: v for k, v in changes.items() if k in EDIT_FIELDS}
    return entry | shown | {"pending": True, "edited": sorted(set(entry.get("edited") or []) | set(shown)),
                            "shown": None}  # (the stored proposal says something else until then: not compared)


def _check_same_file(action: DumpAction, payload: dict, comic: Comic | None) -> None:
    """Refuses an action whose comic id now names another file: the path, size and mtime the action was recorded
    for must be the row's. Actions stored by older versions (no ``file``) are checked by id only."""
    if comic is None:
        raise Gone("File not found in Dump")
    stored = payload.get("file")
    if not stored:
        return
    current = _identity(comic)
    for key in ("path", "size", "mtime"):
        if stored.get(key) is not None and current.get(key) is not None and stored[key] != current[key]:
            raise NotTheSameFile(f"Not applied, the file changed since the change was made: {comic.file_name}")
    if payload.get("item_id") is not None and payload["item_id"] != action.item_id:
        raise NotTheSameFile("Not applied: the change names another proposal")


def _apply(db: Session, action: DumpAction):
    payload = json.loads(action.payload_json or "{}")
    if action.kind == EDIT:
        from .organizer import restore_marks, update_item

        item = db.get(OrganizeItem, action.item_id, populate_existing=True)
        if item is None or item.comic is None:
            raise Gone("Proposal not found")
        if item.comic_id != action.comic_id:  # the proposal id was reused for another file
            raise NotTheSameFile("Not applied: the proposal now belongs to another file")
        _check_same_file(action, payload, db.get(Comic, action.comic_id, populate_existing=True))
        # "queued": accepted after this edit was stored (a request refuses edits of an accepted file), and the
        # accept applies stored edits before it moves anything: the file goes where the user's last edit says
        if item.status == "applied" or not item.comic.library.is_dump:
            raise locks.BeingMoved(locks.BEING_MOVED)
        update_item(db, item, payload.get("changes") or {}, propagate=not payload.get("alone"),
                    ai=frozenset(payload.get("ai") or ()))  # 0.64: values the AI gave (``organizer.YEAR_AI``)
        if isinstance(payload.get("edited"), list):  # 0.45: an undo puts the user's edit marks back as they were
            restore_marks(item, payload.get("changes") or {}, payload["edited"])
        db.flush()
        return item.id
    if action.kind == TRASH:
        from . import book_files
        from .trash import move_to_trash

        comic = db.get(Comic, action.comic_id, populate_existing=True)
        _check_same_file(action, payload, comic)
        extra = book_files.children(db, comic) if payload.get("with_files") and not comic.book_id else []

        def being_accepted(c: Comic) -> bool:
            return db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == c.id,
                                                           OrganizeItem.status == "queued")) is not None

        # every file is checked before the first one moves (a book's other format may be accepted on
        # its own); a library book's files need no check (an accept never moves them)
        if (comic.library.is_dump and being_accepted(comic)) or (not comic.library.is_dump and not extra) \
                or any(c.library.is_dump and being_accepted(c) for c in extra):
            raise locks.BeingMoved(locks.BEING_MOVED)
        reason = payload.get("reason") or "dump"
        with audit.actor(audit.current_actor() if payload.get("by") is None else payload["by"]):
            for child in extra:  # each committed on its own: a failure halfway never strands a file
                move_to_trash(db, child, reason=reason, commit=True)
            item = move_to_trash(db, comic, reason=reason, commit=True)
        return item.id
    raise ValueError(f"Unknown Dump action: {action.kind}")


RESTORED_AT = "_dump_actions_restored_at"


def drop_before_restore(db: Session) -> int:
    """Drops every stored action recorded before the last backup restore (they name rows of the database as it
    was, not as it is now) in one statement; the caller commits."""
    cutoff = _restore_cutoff(db)
    if cutoff is None:
        return 0
    old = db.execute(select(DumpAction.id, DumpAction.comic_id).where(DumpAction.created_at <= cutoff)).all()
    if not old:  # 0.42: nothing to drop, no statement (a bulk delete makes the Dump list group everything)
        return 0
    return db.execute(delete(DumpAction).where(DumpAction.id.in_([r[0] for r in old]))
                      .execution_options(**dump_cache.described(ids=[r[1] for r in old]))).rowcount or 0


def mark_restored(db: Session) -> None:
    """After a backup restore: every action stored so far is dropped, atomically with the mark that makes any
    straggler recorded before it (a request that read the old rows) be dropped too, never applied or re-queued."""
    from .. import settings_store

    settings_store.set_setting(db, RESTORED_AT, utcnow().isoformat())
    db.execute(delete(DumpAction))
    db.commit()


def apply_pending(db: Session, own: int | set[int] | None = None) -> dict[int, tuple[Exception | None, object]]:
    """Applies every waiting action in id order; the caller holds DUMP_LOCK. One commit per action (it is deleted
    in the same transaction). A failure drops the action; a queued edit that failed shows its reason on the Dump
    card (the action ``own``, the caller's, is answered by the request instead). Actions recorded before the last
    backup restore are dropped unapplied. Returns {id: (error, value)}."""
    results: dict[int, tuple[Exception | None, object]] = {}
    owned = own if isinstance(own, set) else ({own} if own is not None else set())
    dropped = drop_before_restore(db)
    if dropped:
        log.warning("Dropped %s Dump change(s) recorded before a backup restore", dropped)
    db.commit()
    for action_id in list(db.scalars(select(DumpAction.id).order_by(DumpAction.id))):
        action = db.get(DumpAction, action_id)
        if action is None:
            continue
        kind, item_id, comic_id = action.kind, action.item_id, action.comic_id
        try:
            value = _apply(db, action)
            db.delete(action)
            db.commit()
            results[action_id] = (None, value)
        except Exception as exc:  # noqa: BLE001 - one failed action must not keep the others waiting
            db.rollback()
            conflict = isinstance(exc, (locks.BeingMoved, Gone, NotTheSameFile))
            (log.info if conflict else log.exception)("Dump %s of comic %s not applied: %s", kind, comic_id, exc)
            db.execute(delete(DumpAction).where(DumpAction.id == action_id)
                       .execution_options(**dump_cache.described(ids=[comic_id])))
            if action_id not in owned and not conflict and kind == EDIT:
                item = db.get(OrganizeItem, item_id)
                if item is not None and item.status not in ("queued", "applied"):
                    item.status, item.message = "error", str(exc)[:500]
            db.commit()
            results[action_id] = (exc, None)
    return results


def run_now_or_queue(db: Session, action_id: int) -> tuple[bool, Exception | None, object]:
    """(applied now, error, value). Not applied now: the ``dump_actions`` job was queued and will apply it."""
    if locks.acquire_for_owner(locks.OWNER_INLINE_WAIT):
        try:
            results = apply_pending(db, own=action_id)
        finally:
            locks.DUMP_LOCK.release()
        error, value = results.get(action_id, (None, None))  # missing: the job applied it a moment earlier
        return True, error, value
    from .. import jobs

    jobs.enqueue("dump_actions")
    return False, None, None


def run_many_now_or_queue(db: Session, action_ids: list[int]) -> tuple[bool, dict[int, Exception | None]]:
    """``run_now_or_queue`` for several actions of one request (a frame edit): (applied now, {id: error})."""
    if locks.acquire_for_owner(locks.OWNER_INLINE_WAIT):
        try:
            results = apply_pending(db, own=set(action_ids))
        finally:
            locks.DUMP_LOCK.release()
        return True, {i: results.get(i, (None, None))[0] for i in action_ids}
    from .. import jobs

    jobs.enqueue("dump_actions")
    return False, {}
