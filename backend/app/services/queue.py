"""Favourites ("Ulubione") and the ordered read-later queue ("Kolejka"), per user.

Both lists take the same four kinds of things (``models.LIST_KINDS``): a series (comics, manga, a book cycle), one
``comics`` row (a comic or manga issue/volume, or a book: always the book's own row, ``shelves.target_id``), an
audiobook and a video course. Rows: ``QueueItem`` / ``Favorite`` (one target column set, each a foreign key with ON
DELETE CASCADE: an id handed out again never inherits a place in a list). A target that is trashed, missing or in the
Dump / a switched-off library stays in the list but is not shown (it comes back with a restore).

The queue is ordered (``position``, lowest = next): add puts an item at the end; ``move`` takes it up, down, to the
top or the bottom among the items the user can see. Items leave by themselves when they are finished (``settle``,
called by the progress paths: the reader, "Mark as read", the reading status, the audiobook player, the video
player and "Mark the course as watched"; the lists also hide a finished item that a device sync finished, until the
next ``settle`` removes it):

- a comic row: its reading status turns "read" (``shelves.effective``: the progress, the newer of the picked status
  and the progress decides, a book's formats count for the book);
- an audiobook: its progress says finished, finished after it was queued;
- a video course: every lesson finished, the last one after it was queued;
- a series: nothing the user has in it is left to read (``next_to_read`` finds nothing; a copy in another language
  of a read volume counts as read) and the last thing read in it was read after it was queued.

"Finished after it was queued" lets a finished thing go back in the queue to be read again.

Books: the queue IS the "Want to read" status (0.56, ``reading_statuses``); there is no second list of books to read.
Putting a comic row in the queue picks "want" for it, picking "want" puts it at the end of the queue
(``shelves.set_status`` -> ``on_status``), taking it out of the queue takes a picked "want" away; picking "read" or
"dropped" takes it out of the queue, picking "reading" by hand (a paper copy) keeps it there. A book whose "want" the
user set before the queue existed is put in the queue at start (``migrations._want_to_queue``, by ``set_at``).

Database only: no file access.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..models import (KIND_AUDIOBOOK, KIND_VIDEO, LIST_AUDIOBOOK, LIST_COLUMNS, LIST_COMIC, LIST_KINDS, LIST_SERIES,
                      LIST_VIDEO, SHELF_DROPPED, SHELF_READ, SHELF_WANT, Audiobook, AudioProgress, Comic, Favorite,
                      QueueItem, ReadingStatus, Series, SeriesFix, SeriesMerge, User, VideoCourse, VideoLesson,
                      VideoProgress, utcnow)

MAX_ITEMS = 2000  # per user and list: a list longer than this is no list any more
MOVES = ("up", "down", "top", "bottom")


class ListError(ValueError):
    pass


def check_kind(kind: str) -> str:
    if kind not in LIST_KINDS:
        raise ListError("Unknown kind")
    return kind


def _col(model, kind: str):
    return getattr(model, LIST_COLUMNS[kind])


# --- what can go into a list ---------------------------------------------------------------------------------------

def target(db: Session, kind: str, target_id: int):
    """The thing a list item names, if a user may put it there: not trashed, not in the Dump or a switched-off
    library. A comic row resolves to its book's own row. Raises LookupError."""
    check_kind(kind)
    if kind == LIST_SERIES:
        s = db.get(Series, target_id)
        if s is None or s.library is None or s.library.is_dump or not s.library.enabled:
            raise LookupError("Series not found")
        return s
    if kind == LIST_COMIC:
        c = db.get(Comic, target_id)
        if c is not None and c.book_id:
            c = db.get(Comic, c.book_id)
        if c is None or c.trashed or c.library is None or c.library.is_dump or not c.library.enabled:
            raise LookupError("Comic not found")
        return c
    if kind == LIST_AUDIOBOOK:
        a = db.get(Audiobook, target_id)
        lib = a.library if a is not None else None
        if a is None or a.trashed or lib is None or lib.is_dump or not lib.enabled or lib.kind != KIND_AUDIOBOOK:
            raise LookupError("Audiobook not found")
        return a
    v = db.get(VideoCourse, target_id)
    lib = v.library if v is not None else None
    if v is None or v.trashed or lib is None or lib.is_dump or not lib.enabled or lib.kind != KIND_VIDEO:
        raise LookupError("Course not found")
    return v


def _find(db: Session, model, user_id: int, kind: str, target_id: int):
    return db.scalar(select(model).where(model.user_id == user_id, model.kind == kind,
                                         _col(model, kind) == target_id))


def _new(model, user_id: int, kind: str, target_id: int, **kw):
    row = model(user_id=user_id, kind=kind, added_at=utcnow(), **kw)
    setattr(row, LIST_COLUMNS[kind], target_id)
    return row


def _count(db: Session, model, user_id: int) -> int:
    return db.scalar(select(func.count()).select_from(model).where(model.user_id == user_id)) or 0


# --- the queue -----------------------------------------------------------------------------------------------------

def items(db: Session, user_id: int) -> list[QueueItem]:
    return list(db.scalars(select(QueueItem).where(QueueItem.user_id == user_id)
                           .order_by(QueueItem.position, QueueItem.id)))


def _append(db: Session, user_id: int, kind: str, target_id: int) -> QueueItem:
    row = _find(db, QueueItem, user_id, kind, target_id)
    if row is not None:
        return row
    if _count(db, QueueItem, user_id) >= MAX_ITEMS:
        raise ListError("The queue is full")
    last = db.scalar(select(func.max(QueueItem.position)).where(QueueItem.user_id == user_id))
    row = _new(QueueItem, user_id, kind, target_id, position=(last + 1) if last is not None else 0)
    db.add(row)
    db.flush()
    return row


def _pick_want(db: Session, user_id: int, comic_id: int) -> None:
    row = db.get(ReadingStatus, (user_id, comic_id))
    if row is None:
        db.add(ReadingStatus(user_id=user_id, comic_id=comic_id, status=SHELF_WANT, set_at=utcnow()))
    else:
        row.status, row.set_at = SHELF_WANT, utcnow()


def _drop_want(db: Session, user_id: int, comic_ids: Iterable[int]) -> None:
    ids = sorted(set(comic_ids))
    if ids:
        db.execute(delete(ReadingStatus).where(ReadingStatus.user_id == user_id, ReadingStatus.comic_id.in_(ids),
                                               ReadingStatus.status == SHELF_WANT))


def add(db: Session, user_id: int, kind: str, target_id: int) -> QueueItem:
    """At the end of the queue (where it is, when it is there already). A comic row also gets "Want to read".
    The caller commits."""
    obj = target(db, kind, target_id)
    if kind == LIST_COMIC:
        _pick_want(db, user_id, obj.id)
    return _append(db, user_id, kind, obj.id)


def remove(db: Session, user_id: int, kind: str, target_id: int) -> bool:
    """Out of the queue; a comic row's picked "Want to read" goes with it (a status that came from reading stays)."""
    check_kind(kind)
    row = _find(db, QueueItem, user_id, kind, target_id)
    if kind == LIST_COMIC:
        _drop_want(db, user_id, [target_id])
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True


def move(db: Session, user_id: int, kind: str, target_id: int, to: str, visible: set[tuple[str, int]] | None = None
         ) -> None:
    """Up / down / top / bottom among the items the user sees (``visible``: (kind, id) pairs; None = all). The
    positions are numbered again from 0, hidden items keep their slots."""
    check_kind(kind)
    if to not in MOVES:
        raise ListError("Unknown move")
    rows = items(db, user_id)
    me = next((r for r in rows if r.kind == kind and r.target_id == target_id), None)
    if me is None:
        raise LookupError("Not in the queue")
    slots = [i for i, r in enumerate(rows) if visible is None or (r.kind, r.target_id) in visible or r is me]
    seen = [rows[i] for i in slots]
    at = seen.index(me)
    seen.pop(at)
    if to == "top":
        at = 0
    elif to == "bottom":
        at = len(seen)
    elif to == "up":
        at = max(0, at - 1)
    else:
        at = min(len(seen), at + 1)
    seen.insert(at, me)
    for slot, row in zip(slots, seen):
        rows[slot] = row
    for pos, row in enumerate(rows):
        row.position = pos
    db.flush()


def on_status(db: Session, user_id: int, keys: list[int], status: str, before: dict[int, str]) -> None:
    """``shelves.set_status`` picked ``status`` for these books (``before``: the picked status each had): "want"
    puts them at the end of the queue, "read" and "dropped" take them out, clearing a picked "want" takes it out;
    "reading" picked by hand keeps them in."""
    if status == SHELF_WANT:
        for key in keys:
            if _find(db, QueueItem, user_id, LIST_COMIC, key) is None:
                _append(db, user_id, LIST_COMIC, key)
        return
    if status in (SHELF_READ, SHELF_DROPPED):
        gone = keys
    elif status == "":
        gone = [k for k in keys if before.get(k) == SHELF_WANT]
    else:
        return
    if gone:
        db.execute(delete(QueueItem).where(QueueItem.user_id == user_id, QueueItem.kind == LIST_COMIC,
                                           QueueItem.comic_id.in_(gone)))


# --- finished items leave the queue --------------------------------------------------------------------------------

def finished(db: Session, user_id: int, rows: list[QueueItem]) -> set[int]:
    """The ids of ``rows`` whose target the user has finished (see the module docstring). Database only."""
    from . import shelves

    done: set[int] = set()
    by_kind: dict[str, list[QueueItem]] = {}
    for r in rows:
        by_kind.setdefault(r.kind, []).append(r)

    comics = by_kind.get(LIST_COMIC, [])
    if comics:
        keys = [r.comic_id for r in comics]
        explicit = shelves._explicit(db, user_id, keys)
        progress = shelves._progress_by_book(db, user_id, keys)
        done |= {r.id for r in comics
                 if shelves.effective(explicit.get(r.comic_id), progress.get(r.comic_id)) == SHELF_READ}

    audio = by_kind.get(LIST_AUDIOBOOK, [])
    if audio:
        rows_by = {p.audiobook_id: p for p in db.scalars(select(AudioProgress).where(
            AudioProgress.user_id == user_id, AudioProgress.audiobook_id.in_([r.audiobook_id for r in audio])))}
        for r in audio:
            p = rows_by.get(r.audiobook_id)
            if p is not None and p.completed and (p.completed_at or p.updated_at) >= r.added_at:
                done.add(r.id)

    videos = by_kind.get(LIST_VIDEO, [])
    if videos:
        ids = [r.course_id for r in videos]
        lessons: dict[int, set[str]] = {}
        for cid, rel in db.execute(select(VideoLesson.course_id, VideoLesson.rel_path)
                                   .where(VideoLesson.course_id.in_(ids))):
            lessons.setdefault(cid, set()).add(rel)
        prog: dict[int, list[VideoProgress]] = {}
        for p in db.scalars(select(VideoProgress).where(VideoProgress.user_id == user_id,
                                                        VideoProgress.course_id.in_(ids))):
            prog.setdefault(p.course_id, []).append(p)
        for r in videos:
            rels = lessons.get(r.course_id, set())
            mine = [p for p in prog.get(r.course_id, []) if p.rel_path in rels]
            if rels and len({p.rel_path for p in mine if p.completed}) >= len(rels) \
                    and max(p.updated_at for p in mine) >= r.added_at:
                done.add(r.id)

    series = by_kind.get(LIST_SERIES, [])
    if series:
        from ..api.common import next_to_read, progress_map, series_order
        from ..api.library import _series_comics

        by_series = _series_comics(db, [r.series_id for r in series])
        progress = progress_map(db, user_id, [c.id for cs in by_series.values() for c in cs])
        for r in series:
            ordered = series_order(by_series.get(r.series_id, []))
            if not ordered or next_to_read(ordered, progress) is not None:
                continue
            last = max((progress[c.id].updated_at for c in ordered
                        if c.id in progress and progress[c.id].completed), default=None)
            if last is not None and last >= r.added_at:
                done.add(r.id)
    return done


def settle(db: Session, user_id: int) -> int:
    """Takes the user's finished items out of the queue (a book's picked "want" goes with it). Called by the progress
    paths before they commit; cheap when the queue is empty. Returns how many left."""
    rows = items(db, user_id)
    if not rows:
        return 0
    db.flush()  # the caller's progress change must be visible to the queries below
    gone = finished(db, user_id, rows)
    if not gone:
        return 0
    leaving = [r for r in rows if r.id in gone]
    _drop_want(db, user_id, [r.comic_id for r in leaving if r.kind == LIST_COMIC])
    db.execute(delete(QueueItem).where(QueueItem.id.in_(sorted(gone))))
    return len(gone)


# --- favourites ----------------------------------------------------------------------------------------------------

def favorites(db: Session, user_id: int, kind: str | None = None) -> list[Favorite]:
    q = select(Favorite).where(Favorite.user_id == user_id)
    if kind:
        q = q.where(Favorite.kind == check_kind(kind))
    return list(db.scalars(q.order_by(Favorite.added_at.desc(), Favorite.id.desc())))


def set_favorite(db: Session, user_id: int, kind: str, target_id: int, on: bool) -> bool:
    """Heart on / off. The caller commits."""
    check_kind(kind)
    row = _find(db, Favorite, user_id, kind, target_id)
    if not on:
        if row is not None:
            db.delete(row)
            db.flush()
        return False
    obj = target(db, kind, target_id)
    if _find(db, Favorite, user_id, kind, obj.id) is None:
        if _count(db, Favorite, user_id) >= MAX_ITEMS:
            raise ListError("Too many favourites")
        db.add(_new(Favorite, user_id, kind, obj.id))
        db.flush()
    return True


# --- one thing's marks (its page's buttons) -------------------------------------------------------------------------

def marks(db: Session, user_id: int, kind: str, target_id: int) -> dict:
    """{queued, position (1 = next; among all the user's items), favorite, allowed (it may be put in a list: not in
    the Dump, not trashed)} for one thing (a comic row: its book)."""
    check_kind(kind)
    try:
        target_id = target(db, kind, target_id).id
        allowed = True
    except LookupError:
        allowed = False
    position = None
    for i, r in enumerate(items(db, user_id), start=1):
        if r.kind == kind and r.target_id == target_id:
            position = i
            break
    fav = _find(db, Favorite, user_id, kind, target_id) is not None
    return {"kind": kind, "id": target_id, "queued": position is not None, "position": position, "favorite": fav,
            "allowed": allowed}


def many_marks(db: Session, user_id: int, kind: str, ids: list[int]) -> dict[int, dict]:
    """{id: {queued, favorite}} for a list of things of one kind (cards, the bulk bar)."""
    check_kind(kind)
    col_q, col_f = _col(QueueItem, kind), _col(Favorite, kind)
    queued: set[int] = set()
    fav: set[int] = set()
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        queued |= set(db.scalars(select(col_q).where(QueueItem.user_id == user_id, col_q.in_(part))))
        fav |= set(db.scalars(select(col_f).where(Favorite.user_id == user_id, col_f.in_(part))))
    return {i: {"queued": i in queued, "favorite": i in fav} for i in ids}


# --- a series merged into another -----------------------------------------------------------------------------------

PLACES = "_places"  # in the stored row of a series that went (services/series_row.py): ``series_places``
_LISTS = {"queue": QueueItem, "favorites": Favorite}


def _brought(db: Session, target_id: int, undone=None) -> list[dict]:
    """The places other merges and accepted groups of the series report (not taken back yet, nor ``undone``) brought
    into the series."""
    out = []
    for model, stored in ((SeriesMerge, SeriesMerge.source_json), (SeriesFix, SeriesFix.series_json)):
        for row_id, text in db.execute(select(model.id, stored).where(
                model.target_id == target_id, model.undone_at.is_(None), stored.contains(PLACES, autoescape=True))):
            if isinstance(undone, model) and row_id == undone.id:
                continue
            data = json.loads(text)
            for row in [data] if model is SeriesMerge else data.values():
                out += row.get(PLACES) or []
    return out


def series_places(db: Session, series_id: int, target_id: int | None = None) -> list[dict]:
    """The users' queue places and favourites of a series about to go, for the undo. ``target_id``: the series they go
    along to (``rehome_series``); ``had`` tells the users who have that one in the list themselves (it did not only
    come there with another merge)."""
    given = {(p["list"], p["user"]) for p in (_brought(db, target_id) if target_id else ()) if not p.get("had")}
    out = []
    with db.no_autoflush:
        for name, model in _LISTS.items():
            for row in db.scalars(select(model).where(model.kind == LIST_SERIES, model.series_id == series_id)):
                had = target_id is not None and (name, row.user_id) not in given \
                    and _find(db, model, row.user_id, LIST_SERIES, target_id) is not None
                out.append({"list": name, "user": row.user_id, "at": row.added_at.isoformat() if row.added_at else None,
                            **({"position": row.position} if model is QueueItem else {}), "had": had})
    return out


def give_places(db: Session, places: dict[int, list[dict] | None], target_id: int | None = None, *,
                undone=None) -> None:
    """Series are back (an undo, a restore): each into the lists it was in (``places``: series id -> its
    ``series_places``), its old place in the queue included. ``target_id``: the series they went along to. A user who
    took that one out of the list since, or finished it, does not get them back; it leaves the list when it only came
    there with the merge that is ``undone``. An account made since may have the id of a deleted one: not its places."""
    places = {sid: found for sid, found in places.items() if found}
    if not places:
        return
    users = dict(db.execute(select(User.id, User.created_at)).all())
    others = {(p["list"], p["user"]) for p in (_brought(db, target_id, undone) if target_id else ())}
    leaves = []
    for series_id, place in ((sid, p) for sid, found in places.items() for p in found):
        model, user_id = _LISTS.get(place.get("list")), place.get("user")
        at = datetime.fromisoformat(place["at"]) if place.get("at") else None
        if model is None or user_id not in users or (at and users[user_id] > at):
            continue
        there = _find(db, model, user_id, LIST_SERIES, target_id) if target_id is not None else None
        if target_id is not None and there is None:
            continue
        if _find(db, model, user_id, LIST_SERIES, series_id) is None:
            row = _new(model, user_id, LIST_SERIES, series_id)
            if at:
                row.added_at = at
            if model is QueueItem:
                row.position = place.get("position") or 0
                for other in items(db, user_id):
                    if other.position >= row.position:
                        other.position += 1
            db.add(row)
            db.flush()
        if there is not None and not place.get("had") and (place["list"], user_id) not in others:
            leaves.append(there)
    for row in {id(r): r for r in leaves}.values():
        db.delete(row)
    db.flush()


def rehome_series(db: Session, source_id: int, target_id: int) -> int:
    """A series merged into another (services/series_merge.merge) takes its users' queue places
    and favourites along, before the source row goes (its CASCADE would drop them). A user who has the target in the
    list already keeps one row: in the queue the better (lower) place of the two, the queue then numbered again.
    An undo of the merge gives them back (``series_places``, ``give_places``). Returns how many rows were moved or
    folded."""
    changed = 0
    for model in (QueueItem, Favorite):
        rows = list(db.scalars(select(model).where(model.kind == LIST_SERIES, model.series_id == source_id)))
        for row in rows:
            other = _find(db, model, row.user_id, LIST_SERIES, target_id)
            if other is None:
                row.series_id = target_id
            else:
                if model is QueueItem and row.position < other.position:
                    other.position = row.position
                if row.added_at and other.added_at and row.added_at < other.added_at:
                    other.added_at = row.added_at  # queued / loved since the earlier of the two
                db.delete(row)
                db.flush()
                if model is QueueItem:
                    for pos, r in enumerate(items(db, row.user_id)):
                        r.position = pos
            changed += 1
    db.flush()
    return changed

