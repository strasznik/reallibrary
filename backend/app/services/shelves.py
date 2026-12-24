"""0.56 ("shelves"): a user's reading statuses and own shelves (per user; every user has their own).

Statuses ("Chcę przeczytać", "Czytam", "Przeczytane", "Porzucone") build on what the app already knows:

- "read" is ``ReadProgress.completed`` (the reader at the end, "Mark as read", a KOReader device at 99 %): never stored
  twice. Picking "Read" marks the book read, as the button always did.
- "reading" comes from progress by itself (a page past the first, a percentage, an EPUB position, not finished).
  It can also be picked by hand (a paper copy): stored in ``reading_statuses``.
- "want" and "dropped" exist only when picked: stored in ``reading_statuses``.

When both exist, the newer one decides (``effective``): a book on "Want to read" that the user opens and reads moves to
"Reading" by itself; a dropped book read again moves back to "Reading"; "Want to read" picked for a finished book (to
read it again) shows as such until it is read again. Nothing is ever derived from a time limit.

A book's other formats count for the book (``Comic.book_id``): reading the PDF of a book whose main file is the EPUB
makes the book "Reading". Statuses and shelves always name the book's own row.

Own shelves (``shelves`` / ``shelf_items``) are plain lists of books per user; a book may be on several. Statuses are
not shelves in the database (no row per book on "Read"), so the counts are computed (``counts``).

Where it applies: the data is per comic, so the API takes comics and manga too; the UI offers it in the Books
libraries (the book page, the bulk bar, the filter) - comics are read by series and have their own read filter.

"Want to read" and the read-later queue are one thing (services/queue.py): ``set_status`` tells
the queue (``queue.on_status``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..models import (SHELF_DROPPED, SHELF_READ, SHELF_READING, SHELF_STATUSES, SHELF_WANT, Comic, ReadingStatus,
                      ReadProgress, Shelf, ShelfItem, utcnow)

STORED = (SHELF_WANT, SHELF_READING, SHELF_DROPPED)
MAX_NAME = 100
MAX_SHELVES = 200


class ShelfError(ValueError):
    pass


@dataclass
class Progress:
    """The progress of a book over its files: the newest change, read when any file is finished."""

    completed: bool = False
    started: bool = False
    updated_at: datetime | None = None


def started(p: ReadProgress) -> bool:
    """The same test as Admin -> Statistics (``services/stats.py``): a page past the first, a percentage or an
    EPUB position."""
    return bool(p.page and p.page > 0) or bool(p.percentage and p.percentage > 0) or p.location is not None


def effective(explicit: ReadingStatus | None, progress: Progress | None) -> str | None:
    derived = None
    if progress is not None:
        derived = SHELF_READ if progress.completed else SHELF_READING if progress.started else None
    if explicit is not None and (derived is None or progress is None or progress.updated_at is None
                                 or explicit.set_at >= progress.updated_at):
        return explicit.status
    return derived


def target_id(comic: Comic) -> int:
    return comic.book_id or comic.id


def _progress_by_book(db: Session, user_id: int, ids: list[int] | None = None) -> dict[int, Progress]:
    q = (select(ReadProgress, Comic.book_id).join(Comic, Comic.id == ReadProgress.comic_id)
         .where(ReadProgress.user_id == user_id))
    out: dict[int, Progress] = {}
    rows = []
    if ids is None:
        rows = db.execute(q).all()
    else:
        for i in range(0, len(ids), 500):  # the book's own rows and its formats' rows
            part = ids[i:i + 500]
            rows += db.execute(q.where((Comic.id.in_(part)) | (Comic.book_id.in_(part)))).all()
    for p, book_id in rows:
        key = book_id or p.comic_id
        acc = out.setdefault(key, Progress())
        acc.completed = acc.completed or bool(p.completed)
        acc.started = acc.started or started(p)
        if p.updated_at is not None and (acc.updated_at is None or p.updated_at > acc.updated_at):
            acc.updated_at = p.updated_at
    return out


def _explicit(db: Session, user_id: int, ids: list[int] | None = None) -> dict[int, ReadingStatus]:
    q = select(ReadingStatus).where(ReadingStatus.user_id == user_id)
    if ids is None:
        return {r.comic_id: r for r in db.scalars(q)}
    out: dict[int, ReadingStatus] = {}
    for i in range(0, len(ids), 500):
        out.update({r.comic_id: r for r in db.scalars(q.where(ReadingStatus.comic_id.in_(ids[i:i + 500])))})
    return out


def status_map(db: Session, user_id: int, ids: list[int] | None = None) -> dict[int, str]:
    """{book id: status} for the user's books with a status (``ids``: only those books)."""
    progress = _progress_by_book(db, user_id, ids)
    explicit = _explicit(db, user_id, ids)
    out: dict[int, str] = {}
    wanted = set(ids) if ids is not None else None
    for key in set(progress) | set(explicit):
        if wanted is not None and key not in wanted:
            continue
        s = effective(explicit.get(key), progress.get(key))
        if s:
            out[key] = s
    return out


def ids_on(db: Session, user_id: int, shelf: str) -> set[int] | None:
    """The book ids on ``shelf`` (a status, or an own shelf's id as text); None = no such shelf for this user."""
    if shelf in SHELF_STATUSES:
        return {k for k, s in status_map(db, user_id).items() if s == shelf}
    if shelf.isdecimal():
        own = db.get(Shelf, int(shelf))
        if own is None or own.user_id != user_id:
            return None
        return set(db.scalars(select(ShelfItem.comic_id).where(ShelfItem.shelf_id == own.id)))
    return None


def of_book(db: Session, user_id: int, comic: Comic) -> dict:
    """What the book page shows: the status, whether it was picked (``explicit``) or comes from progress, and the
    user's own shelves holding it."""
    key = target_id(comic)
    explicit = _explicit(db, user_id, [key]).get(key)
    progress = _progress_by_book(db, user_id, [key]).get(key)
    status = effective(explicit, progress)
    picked = explicit is not None and status == explicit.status
    on = set(db.scalars(select(ShelfItem.shelf_id).join(Shelf, Shelf.id == ShelfItem.shelf_id)
                        .where(Shelf.user_id == user_id, ShelfItem.comic_id == key)))
    return {"comic_id": key, "status": status, "picked": picked, "shelf_ids": sorted(on)}


def set_status(db: Session, user_id: int, comics: list[Comic], status: str) -> int:
    """Put books on a status ("" = take the picked status away; progress keeps its own). The caller commits."""
    if status not in (*SHELF_STATUSES, ""):
        raise ShelfError("Unknown reading status")
    keys = sorted({target_id(c) for c in comics})
    now = utcnow()
    before = {k: r.status for k, r in _explicit(db, user_id, keys).items()}
    if status in ("", SHELF_READ):
        if keys:
            db.execute(delete(ReadingStatus).where(ReadingStatus.user_id == user_id, ReadingStatus.comic_id.in_(keys)))
    if status == SHELF_READ:
        for key in keys:  # the same as "Mark as read" (api.comics.mark_read)
            p = db.get(ReadProgress, (user_id, key))
            if p is None:
                p = ReadProgress(user_id=user_id, comic_id=key, page=0)
                db.add(p)
            if not p.completed:
                p.completed, p.completed_at = True, now
            p.updated_at = now
    elif status:
        for key in keys:
            row = db.get(ReadingStatus, (user_id, key))
            if row is None:
                db.add(ReadingStatus(user_id=user_id, comic_id=key, status=status, set_at=now))
            else:
                row.status, row.set_at = status, now
    from . import queue  # "Want to read" IS the read-later queue for books

    queue.on_status(db, user_id, keys, status, before)
    return len(keys)


# --- own shelves -----------------------------------------------------------------------------------------------------

def _name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise ShelfError("A shelf needs a name")
    if len(name) > MAX_NAME:
        raise ShelfError("The shelf name is too long")
    return name


def _taken(db: Session, user_id: int, name: str, but: int | None = None) -> bool:
    q = select(Shelf.id).where(Shelf.user_id == user_id, func.lower(Shelf.name) == name.lower())
    if but is not None:
        q = q.where(Shelf.id != but)
    return db.scalar(q) is not None


def create(db: Session, user_id: int, name: str) -> Shelf:
    name = _name(name)
    if _taken(db, user_id, name):
        raise ShelfError("You already have a shelf of that name")
    if (db.scalar(select(func.count()).select_from(Shelf).where(Shelf.user_id == user_id)) or 0) >= MAX_SHELVES:
        raise ShelfError("Too many shelves")
    shelf = Shelf(user_id=user_id, name=name)
    db.add(shelf)
    db.flush()
    return shelf


def own(db: Session, user_id: int, shelf_id: int) -> Shelf:
    shelf = db.get(Shelf, shelf_id)
    if shelf is None or shelf.user_id != user_id:
        raise LookupError("Shelf not found")
    return shelf


def rename(db: Session, user_id: int, shelf_id: int, name: str) -> Shelf:
    shelf = own(db, user_id, shelf_id)
    name = _name(name)
    if _taken(db, user_id, name, but=shelf.id):
        raise ShelfError("You already have a shelf of that name")
    shelf.name = name
    return shelf


def remove(db: Session, user_id: int, shelf_id: int) -> None:
    """The shelf and its list go; the books stay as they are."""
    shelf = own(db, user_id, shelf_id)
    db.execute(delete(ShelfItem).where(ShelfItem.shelf_id == shelf.id))
    db.delete(shelf)


def put_on(db: Session, user_id: int, comics: list[Comic], add: list[int], take_off: list[int]) -> int:
    keys = sorted({target_id(c) for c in comics})
    for sid in add:
        shelf = own(db, user_id, sid)
        have = set(db.scalars(select(ShelfItem.comic_id).where(ShelfItem.shelf_id == shelf.id)))
        for key in keys:
            if key not in have:
                db.add(ShelfItem(shelf_id=shelf.id, comic_id=key))
    for sid in take_off:
        shelf = own(db, user_id, sid)
        if keys:
            db.execute(delete(ShelfItem).where(ShelfItem.shelf_id == shelf.id, ShelfItem.comic_id.in_(keys)))
    return len(keys)


def counts(db: Session, user_id: int, visible) -> dict:
    """The user's shelves with how many books each holds, in all and per library (``libraries``: a list shows one library);
    ``visible(ids)`` keeps the books the lists show (not missing, not trashed, a switched-on library) and names the
    library of each."""
    def counted(ids) -> dict:
        found = Counter(homes[i] for i in ids if i in homes)
        return {"count": found.total(), "libraries": {str(library_id): n for library_id, n in found.most_common()}}

    by_status: dict[str, list[int]] = {}
    for key, s in status_map(db, user_id).items():
        by_status.setdefault(s, []).append(key)
    shelves = list(db.scalars(select(Shelf).where(Shelf.user_id == user_id).order_by(func.lower(Shelf.name))))
    items: dict[int, list[int]] = {}
    if shelves:
        for sid, cid in db.execute(select(ShelfItem.shelf_id, ShelfItem.comic_id)
                                   .where(ShelfItem.shelf_id.in_([s.id for s in shelves]))):
            items.setdefault(sid, []).append(cid)
    homes = visible(sorted({c for ids in (*items.values(), *by_status.values()) for c in ids}))
    return {
        "statuses": [{"key": s, **counted(by_status.get(s, []))} for s in SHELF_STATUSES],
        "shelves": [{"id": s.id, "name": s.name, **counted(items.get(s.id, []))} for s in shelves],
    }
