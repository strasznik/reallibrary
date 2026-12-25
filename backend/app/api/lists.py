"""The read-later queue ("Kolejka") and the favourites ("Ulubione"), per user
(services/queue.py). Every endpoint works on the signed-in user's own lists only.

Items are sent as {kind, id, added_at, position?, comic|series|audiobook|video, next?}: the summary the matching card
already shows (``comic_summary``, a series card with ``next`` = the comic to read next, the audiobook / course
summaries), so the frontend draws them with the cards it has.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db
from ..models import (LIST_AUDIOBOOK, LIST_COMIC, LIST_KINDS, LIST_SERIES, LIST_VIDEO, Audiobook, Comic, Series, User,
                      VideoCourse, list_load)
from ..security import current_user
from ..services import audiobook_links, queue, video_links
from ..services.library import hidden_library_ids
from .common import DbId, IdList, PathId, comic_summary, next_to_read, progress_map, series_order

router = APIRouter(prefix="/api", tags=["lists"])

HOME_LIMIT = 12


def _kind(kind: str) -> str:
    if kind not in LIST_KINDS:
        raise HTTPException(400, "Unknown kind")
    return kind


def _error(exc: Exception):
    if isinstance(exc, LookupError):
        raise HTTPException(404, str(exc))
    raise HTTPException(400, str(exc))


# --- items as the cards show them -----------------------------------------------------------------------------------

def _payloads(db: Session, user: User, rows: list) -> list[dict]:
    """The rows whose target the user can see (not trashed or missing, not in the Dump or a switched-off library),
    in the order given, with their summaries."""
    from .audiobooks import _progress as audio_progress, summary as audio_summary
    from .library import _series_comics, _series_payload
    from .videos import _rows as video_rows, summaries as video_summaries

    ids: dict[str, list[int]] = {k: [] for k in LIST_KINDS}
    for r in rows:
        ids[r.kind].append(r.target_id)
    found: dict[tuple[str, int], dict] = {}

    if ids[LIST_COMIC]:
        comics = list(db.scalars(select(Comic).options(*list_load(), selectinload(Comic.series)).where(
            Comic.id.in_(ids[LIST_COMIC]), Comic.missing.is_(False), Comic.trashed.is_(False),
            Comic.book_id.is_(None), Comic.library_id.not_in(hidden_library_ids()))))
        progress = progress_map(db, user.id, [c.id for c in comics])
        for c in comics:
            found[(LIST_COMIC, c.id)] = {"comic": comic_summary(c, progress.get(c.id))}

    if ids[LIST_SERIES]:
        series = list(db.scalars(select(Series).where(Series.id.in_(ids[LIST_SERIES]),
                                                      Series.library_id.not_in(hidden_library_ids()))))
        by_series = _series_comics(db, [s.id for s in series])
        progress = progress_map(db, user.id, [c.id for cs in by_series.values() for c in cs])
        for card in _series_payload(db, user, series, by_series):
            ordered = series_order(by_series.get(card["id"], []))
            nxt = next_to_read(ordered, progress)
            again = nxt is None
            nxt = nxt or (ordered[0] if ordered else None)
            found[(LIST_SERIES, card["id"])] = {
                "series": card, "next": comic_summary(nxt, progress.get(nxt.id)) if nxt else None, "again": again}

    if ids[LIST_AUDIOBOOK]:
        books = list(db.scalars(audiobook_links.visible_audiobooks(db, admin=False)
                                .where(Audiobook.id.in_(ids[LIST_AUDIOBOOK]))))
        progress = audio_progress(db, user.id, [a.id for a in books])
        for a in books:
            found[(LIST_AUDIOBOOK, a.id)] = {"audiobook": audio_summary(a, progress.get(a.id))}

    if ids[LIST_VIDEO]:
        courses = list(db.scalars(video_links.visible_courses(db, admin=False)
                                  .where(VideoCourse.id.in_(ids[LIST_VIDEO]))))
        progress = video_rows(db, user.id, [c.id for c in courses])
        for c, s in zip(courses, video_summaries(db, courses, progress)):
            found[(LIST_VIDEO, c.id)] = {"video": s}

    out = []
    for r in rows:
        item = found.get((r.kind, r.target_id))
        if item is not None:
            out.append({"kind": r.kind, "id": r.target_id, "added_at": r.added_at.isoformat() + "Z"} | item)
    return out


def _queue_items(db: Session, user: User, limit: int | None = None) -> tuple[list[dict], int]:
    """The queue as the user sees it: hidden and finished items left out (a finished one a device sync finished
    waits for the next ``settle``). ``limit``: stop after that many (Home); the count is then of the rows looked at
    and the rest."""
    rows = queue.items(db, user.id)
    out: list[dict] = []
    step = max(limit or len(rows), 20)
    looked = 0
    for i in range(0, len(rows), step):
        part = rows[i:i + step]
        done = queue.finished(db, user.id, part)
        out += _payloads(db, user, [r for r in part if r.id not in done])
        looked = i + len(part)
        if limit is not None and len(out) >= limit:
            break
    for n, item in enumerate(out, start=1):
        item["position"] = n
    total = len(out) + (len(rows) - looked)
    return (out[:limit] if limit is not None else out), total


# --- the queue ------------------------------------------------------------------------------------------------------

@router.get("/queue")
def get_queue(db: Session = Depends(get_db), user: User = Depends(current_user)):
    items, total = _queue_items(db, user)
    return {"total": total, "items": items}


class TargetIn(BaseModel):
    kind: str
    id: DbId


@router.post("/queue")
def add_to_queue(body: TargetIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        row = queue.add(db, user.id, _kind(body.kind), body.id)
    except (queue.ListError, LookupError) as exc:
        db.rollback()
        _error(exc)
    db.commit()
    return queue.marks(db, user.id, body.kind, row.target_id)


@router.delete("/queue/{kind}/{target_id}")
def remove_from_queue(kind: str, target_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    queue.remove(db, user.id, _kind(kind), target_id)
    db.commit()
    return queue.marks(db, user.id, kind, target_id)


class MoveIn(BaseModel):
    to: Literal["up", "down", "top", "bottom"]


@router.post("/queue/{kind}/{target_id}/move")
def move_in_queue(kind: str, target_id: PathId, body: MoveIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    shown, _total = _queue_items(db, user)
    try:
        queue.move(db, user.id, _kind(kind), target_id, body.to, {(i["kind"], i["id"]) for i in shown})
    except (queue.ListError, LookupError) as exc:
        db.rollback()
        _error(exc)
    db.commit()
    return {"ok": True}


class ApplyIn(BaseModel):
    kind: str
    ids: IdList
    on: bool = True


def _apply(db: Session, user: User, body: ApplyIn, one) -> int:
    """The selection bar: the same change for many things; ones the user may not list are skipped."""
    _kind(body.kind)
    n = 0
    try:
        for target_id in body.ids:
            try:
                one(target_id)
                n += 1
            except LookupError:
                continue
    except queue.ListError as exc:
        db.rollback()
        _error(exc)
    db.commit()
    return n


@router.post("/queue/apply")
def apply_queue(body: ApplyIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    def one(target_id: int):
        if body.on:
            queue.add(db, user.id, body.kind, target_id)
        else:
            queue.remove(db, user.id, body.kind, target_id)
    return {"ok": True, "count": _apply(db, user, body, one)}


# --- favourites -----------------------------------------------------------------------------------------------------

@router.get("/favorites")
def get_favorites(kind: str | None = Query(None), db: Session = Depends(get_db), user: User = Depends(current_user)):
    shown = _payloads(db, user, queue.favorites(db, user.id))
    counts = {k: 0 for k in LIST_KINDS}
    for item in shown:
        counts[item["kind"]] += 1
    if kind:
        shown = [i for i in shown if i["kind"] == _kind(kind)]
    return {"total": len(shown), "counts": counts, "items": shown}


class FavoriteIn(BaseModel):
    on: bool


@router.put("/favorites/{kind}/{target_id}")
def put_favorite(kind: str, target_id: PathId, body: FavoriteIn, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    try:
        queue.set_favorite(db, user.id, _kind(kind), target_id, body.on)
    except (queue.ListError, LookupError) as exc:
        db.rollback()
        _error(exc)
    db.commit()
    return queue.marks(db, user.id, kind, target_id)


@router.post("/favorites/apply")
def apply_favorites(body: ApplyIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {"ok": True, "count": _apply(db, user, body,
                                        lambda target_id: queue.set_favorite(db, user.id, body.kind, target_id, body.on))}


# --- one thing, and Home ------------------------------------------------------------------------------------------

@router.get("/lists/marks/{kind}/{target_id}")
def get_marks(kind: str, target_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return queue.marks(db, user.id, _kind(kind), target_id)


@router.get("/lists/home")
def lists_home(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Home's two rows: the first items of the queue (the first one is next) and the newest favourites."""
    items, total = _queue_items(db, user, HOME_LIMIT)
    favs = queue.favorites(db, user.id)
    shown = _payloads(db, user, favs[:HOME_LIMIT * 2])[:HOME_LIMIT]
    return {"queue": items, "queue_total": total, "favorites": shown, "favorites_total": len(favs)}

