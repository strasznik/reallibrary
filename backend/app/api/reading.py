"""0.56: shelves and reading statuses, the yearly goal and reading stats, and the search inside books.

Everything here is per user (``current_user``); a user sees and changes only their own shelves, goal and stats.
Services: ``shelves``, ``reading_stats``, ``reading_log`` (written by the progress endpoints), ``fulltext``.
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .. import jobs
from ..db import get_db, saved_at_once
from ..models import KIND_BOOK, Comic, Library, list_load, User
from ..security import current_user, require_admin
from ..services import fulltext, reading_stats, shelves
from ..services.library import hidden_library_ids
from .common import IdList, PathId, comic_summary, progress_map, readable_by_all

router = APIRouter(prefix="/api", tags=["reading"])


def _visible_ids(db: Session, kind: str | None = KIND_BOOK):
    """``ids`` -> the ones every list shows (not missing or trashed, not the Dump, a switched-on library; a book's own
    row), of libraries of ``kind`` (None: any), each with its library."""
    def visible(ids: list[int]) -> dict[int, int]:
        out: dict[int, int] = {}
        for i in range(0, len(ids), 500):
            q = (select(Comic.id, Comic.library_id).join(Library, Library.id == Comic.library_id)
                 .where(Comic.id.in_(ids[i:i + 500]), Comic.missing.is_(False), Comic.trashed.is_(False),
                        Comic.book_id.is_(None), Comic.library_id.not_in(hidden_library_ids())))
            if kind:
                q = q.where(Library.kind == kind)
            out.update(dict(db.execute(q).all()))
        return out
    return visible


def _comic(db: Session, comic_id: int, user: User) -> Comic:
    comic = db.get(Comic, comic_id)
    if comic is None or comic.trashed or (not user.is_admin and not readable_by_all(comic)):
        raise HTTPException(404, "Comic not found")
    return comic


def _comics(db: Session, ids: list[int], user: User) -> list[Comic]:
    comics = list(db.scalars(select(Comic).where(Comic.id.in_(ids), Comic.trashed.is_(False))))
    return [c for c in comics if user.is_admin or readable_by_all(c)]


# --- shelves ---------------------------------------------------------------------------------------------------------

@router.get("/shelves")
def list_shelves(kind: str = KIND_BOOK, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return shelves.counts(db, user.id, _visible_ids(db, None if kind == "all" else kind))


class ShelfIn(BaseModel):
    name: str = Field(max_length=500)


def _shelf_error(exc: Exception):
    if isinstance(exc, LookupError):
        raise HTTPException(404, str(exc))
    raise HTTPException(400, str(exc))


@router.post("/shelves")
def create_shelf(body: ShelfIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        shelf = shelves.create(db, user.id, body.name)
    except shelves.ShelfError as exc:
        _shelf_error(exc)
    db.commit()
    return {"id": shelf.id, "name": shelf.name, "count": 0}


@router.patch("/shelves/{shelf_id}")
def rename_shelf(shelf_id: PathId, body: ShelfIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        shelf = shelves.rename(db, user.id, shelf_id, body.name)
    except (shelves.ShelfError, LookupError) as exc:
        _shelf_error(exc)
    db.commit()
    return {"id": shelf.id, "name": shelf.name}


@router.delete("/shelves/{shelf_id}")
def delete_shelf(shelf_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        shelves.remove(db, user.id, shelf_id)
    except LookupError as exc:
        _shelf_error(exc)
    db.commit()
    return {"ok": True}


class ShelvesIn(BaseModel):
    # a reading status ("want", "reading", "read", "dropped"); "" takes the picked one away; None leaves it
    status: str | None = None
    add: IdList = []  # own shelves to put the books on
    remove: IdList = []  # own shelves to take them off


def _apply(db: Session, user: User, comics: list[Comic], body: ShelvesIn) -> int:
    try:
        if body.status is not None:
            shelves.set_status(db, user.id, comics, body.status)
        n = shelves.put_on(db, user.id, comics, list(body.add), list(body.remove))
    except (shelves.ShelfError, LookupError) as exc:
        db.rollback()
        _shelf_error(exc)
    db.commit()
    return n


@router.get("/comics/{comic_id}/shelves")
def book_shelves(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return shelves.of_book(db, user.id, _comic(db, comic_id, user))


@router.put("/comics/{comic_id}/shelves")
@saved_at_once
def put_book_shelves(comic_id: PathId, body: ShelvesIn, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    comic = _comic(db, comic_id, user)
    _apply(db, user, [comic], body)
    return shelves.of_book(db, user.id, comic)


class ApplyIn(ShelvesIn):
    comic_ids: IdList


@router.post("/shelves/apply")
@saved_at_once
def apply_shelves(body: ApplyIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The selection bar: a status and/or own shelves for many books at once."""
    comics = _comics(db, list(body.comic_ids), user)
    return {"ok": True, "count": _apply(db, user, comics, body)}


# --- goal and stats --------------------------------------------------------------------------------------------------

@router.get("/reading/stats")
def reading_stats_view(year: int | None = Query(None, ge=1900, le=9999), kind: str = KIND_BOOK,
                       db: Session = Depends(get_db), user: User = Depends(current_user)):
    if kind not in reading_stats.KINDS:
        raise HTTPException(400, "Unknown library kind")
    out = reading_stats.summary(db, user.id, year or date.today().year, kind)
    books = {c.id: c for c in db.scalars(select(Comic).options(*list_load(), selectinload(Comic.series)).where(
        Comic.id.in_([b["id"] for b in out["finished_books"]]), Comic.trashed.is_(False)))
             if user.is_admin or readable_by_all(c)}
    progress = progress_map(db, user.id, list(books))
    out["finished_books"] = [{**comic_summary(books[b["id"]], progress.get(b["id"])), "finished_on": b["at"]}
                             for b in out["finished_books"] if b["id"] in books][::-1]  # newest first
    return out


class GoalIn(BaseModel):
    year: int = Field(ge=1900, le=9999)
    books: int = Field(ge=0, le=10000)  # 0 = no goal


@router.put("/reading/goal")
def put_goal(body: GoalIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    reading_stats.set_goal(db, user.id, body.year, body.books)
    db.commit()
    return {"year": body.year, "goal": body.books or None}


# --- search inside books ---------------------------------------------------------------------------------------------

def _readable(db: Session, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    libs = select(Library.id).where(Library.kind == KIND_BOOK)
    return set(db.scalars(select(Comic.id).where(
        Comic.id.in_(ids), Comic.missing.is_(False), Comic.trashed.is_(False), Comic.library_id.in_(libs),
        Comic.library_id.not_in(hidden_library_ids()))))


@router.get("/fulltext")
def search_books(q: str = Query("", max_length=300), db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    found = fulltext.search(db, q, readable_ids=lambda ids: _readable(db, ids))
    files = {c.id: c for c in db.scalars(select(Comic).where(Comic.id.in_([b["comic_id"] for b in found["books"]])))}
    book_ids = {cid: (c.book_id or c.id) for cid, c in files.items()}
    books = {c.id: c for c in db.scalars(select(Comic).where(Comic.id.in_(set(book_ids.values()))))}
    progress = progress_map(db, user.id, list(books))
    out = []
    for b in found["books"]:
        f = files.get(b["comic_id"])
        book = books.get(book_ids.get(b["comic_id"], 0))
        if f is None or book is None:
            continue
        out.append({**b, "file_ext": f.file_ext, "book": comic_summary(book, progress.get(book.id))})
    return {**found, "books": out}


@router.get("/fulltext/status")
def search_status(db: Session = Depends(get_db), user: User = Depends(current_user)):
    todo, _gone = fulltext.pending(db)
    # an administrator sees the whole index (books on their way out of it too), a reader what the search looks at
    counts = fulltext.status(None if user.is_admin else lambda ids: _readable(db, ids))
    return {**counts, "pending": len(todo), "enabled": fulltext.enabled(db)}


@router.post("/fulltext/index")
def index_now(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Admins: read the books that are not in the index yet now (the user's tier), also with the setting off."""
    job_id = jobs.enqueue("fulltext_index", by_owner=True)
    return {"job_id": job_id}
