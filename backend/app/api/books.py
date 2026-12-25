"""0.56 (books part 1): authors of books as entities and book cycles (services/book_authors.py,
services/book_cycles.py, services/author_bio.py). The author page itself is ``GET /api/authors/works`` (api/library.py),
which carries the author entity when the name belongs to one."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .common import DbId, IdList, PathId
from ..db import get_db
from ..models import KIND_BOOK, Author, AuthorMerge, Series, User
from ..security import current_user, require_admin
from ..services import book_authors, book_cycles

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/books", tags=["books"])


def _author(db: Session, author_id: int) -> Author:
    author = db.get(Author, author_id)
    if author is None:
        raise HTTPException(404, book_authors.NOT_FOUND)
    return author


@router.get("/authors")
def list_authors(q: str | None = Query(None, max_length=100), db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    """Book authors with their number of books (the Books library's author filter), by name."""
    return book_authors.listing(db, q, everything=user.is_admin)


@router.get("/authors/{author_id}")
def get_author(author_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    author = _author(db, author_id)
    if not user.is_admin and not book_authors.has_open_book(db, author):
        raise HTTPException(404, book_authors.NOT_FOUND)
    return book_authors.view(db, author)


class AuthorEdit(BaseModel):
    name: str | None = None  # the display name (a rename, or one of the spellings): kept for good
    bio: str | None = None  # the user's own note ("" removes it)


@router.patch("/authors/{author_id}")
def edit_author(author_id: PathId, body: AuthorEdit, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    author = _author(db, author_id)
    data = body.model_dump(exclude_unset=True)
    if "name" in data:
        try:
            book_authors.rename(db, author, data["name"] or "")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    if "bio" in data:
        book_authors.set_bio(db, author, data["bio"])
    db.commit()
    return book_authors.view(db, author)


@router.post("/authors/{author_id}/bio")
def write_bio(author_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The user's "Write with AI": job ``author_bio`` for this author (the user's tier)."""
    from ..services import author_bio
    from ..services.ai_fill import providers_for

    author = _author(db, author_id)
    if not providers_for(db):
        raise HTTPException(409, "No AI configured or switched on (Admin -> Metadata and AI)")
    return {"job_id": author_bio.queue(db, [author.id])}


class SeparateIn(BaseModel):
    key: str


@router.post("/authors/{author_id}/separate")
def separate_spelling(author_id: PathId, body: SeparateIn, db: Session = Depends(get_db),
                      user: User = Depends(require_admin)):
    """"Separate this spelling": one spelling and its books become an author of their own (kept apart for good)."""
    author = _author(db, author_id)
    try:
        new = book_authors.separate(db, author, body.key)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    from .. import jobs

    jobs.link_book_authors()
    return {"id": new.id, "name": new.name}


@router.get("/author-merges")
def author_merge_proposals(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Admin -> Libraries -> Naming -> "Authors to merge": pairs that can be one person; nothing changes before a
    click."""
    return {"proposals": book_authors.merge_proposals(db)}


class MergeIn(BaseModel):
    target_id: DbId
    source_id: DbId


@router.post("/authors/merge")
def merge_authors(body: MergeIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    target, source = _author(db, body.target_id), _author(db, body.source_id)
    try:
        row = book_authors.merge(db, target, source, by=user.username)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {"merge_id": row.id, "target": book_authors.view(db, target)}


@router.post("/author-merges/{merge_id}/undo")
def undo_author_merge(merge_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    row = db.get(AuthorMerge, merge_id)
    if row is None:
        raise HTTPException(404, "Merge not found")
    try:
        author = book_authors.undo_merge(db, row)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    db.commit()
    from .. import jobs

    jobs.link_book_authors()
    return {"id": author.id, "name": author.name}


class DifferentIn(BaseModel):
    a_id: DbId
    b_id: DbId


@router.post("/authors/different")
def different_people(body: DifferentIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Different people": the pair leaves the list and the two are never linked together."""
    book_authors.mark_different(db, _author(db, body.a_id), _author(db, body.b_id))
    db.commit()
    return {"ok": True}


class TotalIn(BaseModel):
    total: int | None = None


@router.put("/cycles/{series_id}/total")
def set_cycle_total(series_id: PathId, body: TotalIn, db: Session = Depends(get_db),
                    user: User = Depends(require_admin)):
    """The user's number of volumes of a book cycle (locked; empty = unknown, the AI or a source may fill it)."""
    s = db.get(Series, series_id)
    if s is None or s.library is None or s.library.kind != KIND_BOOK:
        raise HTTPException(404, "Series not found")
    try:
        total = book_cycles.valid_total(body.total)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    book_cycles.set_total(s, total, book_cycles.OWNER)
    db.commit()
    return {"total": s.book_total, "total_source": s.book_total_source}


# --- 0.79: universes of books (services/book_universes.py) -------------------------------------------------

@router.get("/universes")
def list_universes(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The universes of the Books libraries with their number of series and books (the library's filter)."""
    from ..services import book_universes

    return book_universes.listing(db, everything=user.is_admin)


@router.get("/universes/proposals")
def universe_proposals(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The book AI's universe proposals of series without a universe (admins: the list the user approves)."""
    from ..services import book_universes

    return book_universes.proposals(db)


class UniverseSet(BaseModel):
    universe: str = Field("", max_length=200)  # "" removes the universe (series) / the user's value (Dump cards)
    series_ids: IdList = []
    item_ids: IdList = []  # Dump proposals (organize_items ids), each as the user's own edit of that card


@router.post("/universes/set")
def set_universe(body: UniverseSet, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """One universe for many series and Dump cards at once (the user's approved list). Series of any Books library
    get it as the user's (the AI's proposal is settled); a Dump card gets it as the user's edit of that card only, written to
    its series on accept. Ids that are not a book series, or a card already accepted or gone, are skipped."""
    from sqlalchemy import select

    from ..models import Library, OrganizeItem
    from ..services import book_universes, dump_actions

    if not body.series_ids and not body.item_ids:
        raise HTTPException(400, "Give series_ids or item_ids")
    name = book_universes.canonical(db, body.universe, but=body.series_ids, but_items=body.item_ids)
    series_ids = list(dict.fromkeys(body.series_ids))
    rows = list(db.scalars(select(Series).join(Library, Library.id == Series.library_id).where(
        Series.id.in_(series_ids), Library.kind == KIND_BOOK, Library.is_dump.is_(False)))) if series_ids else []
    changed_series = [s for s in rows if book_universes.set_for_series(db, s, name, but=series_ids)]
    changed = len(changed_series)
    db.flush()
    from ..services.library import save_sidecar, tag_series_universe

    tagged = [c for s in changed_series for c in tag_series_universe(db, s)]  # 1.3: the books' universe tag now
    db.commit()
    for c in tagged:
        save_sidecar(db, c)
    if tagged:
        db.commit()
    item_ids = list(dict.fromkeys(body.item_ids))
    items = list(db.scalars(select(OrganizeItem).where(OrganizeItem.id.in_(item_ids)))) if item_ids else []
    trashing = dump_actions.pending_trash(db)
    targets = [it for it in items if it.status not in ("queued", "applied", "trashed") and it.comic_id not in trashing]
    actions = [dump_actions.record(db, dump_actions.EDIT, it.comic_id, it.id,
                                   {"changes": {"universe": name}, "alone": True}) for it in targets]
    applied, errors = dump_actions.run_many_now_or_queue(db, actions) if actions else (True, {})
    failed = [str(e) for e in errors.values() if e is not None]
    return {"universe": name, "series": len(rows), "series_changed": changed,
            "series_skipped": len(series_ids) - len(rows), "items": len(targets) - len(failed),
            "items_skipped": len(item_ids) - len(targets), "items_applied": applied, "errors": failed}


class UniverseDismiss(BaseModel):
    series_ids: IdList


@router.post("/universes/proposals/dismiss")
def dismiss_universe_proposals(body: UniverseDismiss, db: Session = Depends(get_db),
                               user: User = Depends(require_admin)):
    """The user's "No" to the AI's universe proposal of these series."""
    from sqlalchemy import select

    rows = list(db.scalars(select(Series).where(Series.id.in_(body.series_ids), Series.universe_ai.is_not(None))))
    for s in rows:
        s.universe_ai = None
    db.commit()
    return {"dismissed": len(rows)}


# --- every book as one ZIP, streamed (services/book_export.py) --------------------------------------

@router.get("/export/summary")
def export_summary(lang: str = Query("en", max_length=8), db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    """What "Download all books" would send in each mode ("all": EPUB, else MOBI/AZW3; "epub": only EPUB): books,
    those left out, bytes and the ZIP's name (from the database: no disk access)."""
    from ..services import book_export

    out = {}
    for mode, only_epub in (("all", False), ("epub", True)):
        _, stats = book_export.plan(db, user, lang=lang, check_files=False, only_epub=only_epub)
        out[mode] = stats | {"file_name": book_export.zip_name(lang, only_epub=only_epub)}
    return out


@router.get("/export.zip")
def export_zip(only_epub: bool = False, lang: str = Query("en", max_length=8), db: Session = Depends(get_db),
               user: User = Depends(current_user)):
    """Every book of the Books libraries as one ZIP made while it is sent (nothing written to disk). Open to every
    signed-in user, like a single book's file (``GET /api/comics/{id}/file``); the Dump and switched-off libraries
    are never in it. Content-Length is exact (stored entries of known sizes)."""
    from fastapi.responses import StreamingResponse

    from ..services import book_export

    entries, stats = book_export.plan(db, user, lang=lang, only_epub=only_epub)
    stream = book_export.ZipStream(entries)
    name = book_export.zip_name(lang, only_epub=only_epub)
    log.info("Book export for %s: %d books, %d bytes, only EPUB %s (left out: %d without the format, %d missing files)",
             user.username, stats["books"], stats["bytes"], only_epub, stats["skipped_no_epub"],
             stats["skipped_missing_file"])
    return StreamingResponse(iter(stream), media_type="application/zip", headers={
        "Content-Length": str(stream.length),
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-store",
    })
