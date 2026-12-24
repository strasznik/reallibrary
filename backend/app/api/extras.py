"""0.29: files dropped onto a series page (Specials, variant covers) or onto a book (another format, an attachment).

Every upload streams into a hidden ``.rc-upload-<hex>.part`` in the target folder (size and free-space checks,
``upload_guard.receive``), then takes its name atomically without ever replacing a file (" (n)" when taken), and
logs a FILE line. Admins only.
"""

import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import audit, locks
from .common import DbId, PathId, open_library
from ..db import get_db
from ..models import ROLE_ATTACHMENT, ROLE_FORMAT, Comic, Library, Series, User, VariantCover
from ..security import current_user, require_admin
from ..services import book_files, variants
from ..services.books import ATTACHMENT_EXTS, BOOK_ARCHIVE_EXTS, BOOK_EXTS, file_ext, file_stem
from ..services.upload_guard import clean_name, discard, publish_upload, receive

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["extras"])

KINDS = ("special", "comic", "variant")  # 0.48: "comic" = a comic archive the user files as regular by default
ATTACHABLE = ATTACHMENT_EXTS | {".pdf"}  # a PDF can be either a format or an attachment


def _series(db: Session, series_id: int) -> Series:
    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    if not variants.allowed(s):
        raise HTTPException(400, variants.NOT_FOR_KIND)
    return s


QueryYear = Annotated[int, Query(ge=1, le=9999)]


@router.put("/series/{series_id}/upload")
async def upload_to_series(series_id: PathId, request: Request, name: str, kind: str, comic_id: int | None = None,
                           label: str | None = None, mtime: float | None = None, format: str | None = None,
                           special: bool | None = None, number: str | None = None, year: QueryYear | None = None,
                           db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """One file dropped onto a series page: ``kind`` "special"/"comic" (a comic archive, into the series folder, in
    THIS series) or "variant" (an image, into the series' "Variant covers" folder, optionally linked to the comic
    ``comic_id`` of the series).

    0.48: a comic archive takes the user's choices from the drop dialog: ``format`` (one of
    ``variants.drop_choices`` for the library), ``special`` (only for a special), ``number`` and ``year``; the ones
    given are locked. Without them it is imported as before 0.48: a special (``kind`` "special") with what the
    file says."""
    if kind not in KINDS:
        raise HTTPException(400, "Choose Special or Variant cover")
    filename = clean_name(name)
    ext = file_ext(filename)
    archive = kind in ("special", "comic")
    if archive and ext not in variants.SPECIAL_EXTS:
        raise HTTPException(400, variants.NOT_A_COMIC)
    if kind == "variant" and ext not in variants.VARIANT_EXTS:
        raise HTTPException(400, variants.NOT_AN_IMAGE)
    if kind == "variant" and (format is not None or special is not None or number is not None or year is not None):
        raise HTTPException(400, "A variant cover takes no format, number or year")
    is_special = (kind == "special") if special is None else special
    choice: dict = {"special": is_special, "fmt": format, "number": number, "year": year,
                    "number_given": number is not None, "year_given": year is not None}

    def prepare() -> tuple[Series, Path, str]:  # 0.36: database steps in a worker thread, not on the event loop
        username = user.username  # read before the rollback below expires it
        s = _series(db, series_id)
        try:
            if kind == "variant":
                variants.check_comic(db, s, comic_id)
            else:
                choice["fmt"], choice["number"] = variants.check_drop(s.library, format, number)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        folder = variants.variant_folder(db, s) if kind == "variant" else variants.series_folder(db, s)
        db.rollback()  # nothing of ours open while the body streams in (and before DUMP_LOCK)
        return s, folder, username

    s, folder, username = await run_in_threadpool(prepare)
    part, size = await receive(db, request, folder, mtime)

    def finish():
        with audit.actor(username):
            if kind == "variant":
                v = variants.add_variant(db, s, part, filename, comic_id=comic_id, label=label)
                return {"ok": True, "kind": kind, "variant": variants.variant_dict(v, _comics_of(db, v)),
                        "size": size}
            comic = variants.add_comic(db, s, part, filename, **choice)
            return {"ok": True, "kind": kind, "comic_id": comic.id, "file_name": comic.file_name, "size": size,
                    "special": bool(comic.special), "format": comic.format, "number": comic.number,
                    "year": comic.year}

    try:
        return await run_in_threadpool(finish)
    except locks.DumpBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except OSError as exc:
        log.warning("Upload of %s to series %s failed: %s", filename, series_id, exc)
        raise HTTPException(400, "The file could not be saved next to the series") from None
    finally:
        await discard(part)  # published: gone already; refused: our own working file


class UploadGuessIn(BaseModel):
    names: list[Annotated[str, Field(max_length=1024)]] = Field(max_length=2000)


@router.post("/series/{series_id}/upload-guess")
def upload_guess(series_id: PathId, body: UploadGuessIn, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    """0.48: the drop dialog's defaults for the comic archives dropped onto a series, from their names only (no
    file is read): the formats the library offers (``choices``) and per file a format, special, number and year."""
    s = _series(db, series_id)
    return {"choices": list(variants.drop_choices(s.library)),
            "guesses": [variants.drop_guess(n, s.library, s.name) for n in body.names]}


def _comics_of(db: Session, v: VariantCover) -> dict[int, Comic]:
    c = db.get(Comic, v.comic_id) if v.comic_id else None
    return {c.id: c} if c is not None else {}


def _variant(db: Session, variant_id: int, user: User) -> VariantCover:
    v = db.get(VariantCover, variant_id)
    series = db.get(Series, v.series_id) if v is not None else None
    if v is None or v.trashed or (not user.is_admin and not (series and open_library(series.library))):
        raise HTTPException(404, "Variant cover not found")
    return v


@router.get("/variants/{variant_id}/thumb")
def variant_thumb(variant_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    v = _variant(db, variant_id, user)
    try:
        data = variants.thumb_bytes(v)
    except (OSError, ValueError):
        raise HTTPException(404, "No thumbnail") from None
    return Response(data, media_type="image/webp", headers={"Cache-Control": "private, max-age=86400"})


MEDIA = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".avif": "image/avif"}


@router.get("/variants/{variant_id}/image")
def variant_image(variant_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    v = _variant(db, variant_id, user)
    path = Path(v.path)
    if not path.is_file():
        raise HTTPException(404, "The file is missing from disk")
    return FileResponse(path, media_type=MEDIA.get(file_ext(path.name), "application/octet-stream"),
                        headers={"Cache-Control": "private, max-age=86400"})


class VariantEdit(BaseModel):
    comic_id: DbId | None = None
    label: str | None = None


@router.patch("/variants/{variant_id}")
def edit_variant(variant_id: PathId, body: VariantEdit, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    """Links a variant cover to an issue of its series (``comic_id`` 0 or null: the series) and names it."""
    v = _variant(db, variant_id, user)
    data = body.model_dump(exclude_unset=True)
    series = db.get(Series, v.series_id)
    if "comic_id" in data:
        try:
            comic = variants.check_comic(db, series, data["comic_id"]) if series is not None else None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        v.comic_id = comic.id if comic else None
    if "label" in data:
        v.label = (data["label"] or "").strip()[:200] or None
    db.commit()
    return variants.variant_dict(v, _comics_of(db, v))


@router.post("/variants/{variant_id}/trash")
def trash_variant(variant_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    v = _variant(db, variant_id, user)
    try:
        with audit.actor(user.username):
            item = variants.trash_variant(db, v)
    except OSError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    return {"ok": True, "trash_id": item.id}


class SpecialIn(BaseModel):
    special: bool
    format: str | None = None  # 0.48: back as a regular comic of this format (Issue, TPB, Omnibus, Manga volume)


@router.post("/comics/{comic_id}/special")
def mark_special(comic_id: PathId, body: SpecialIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The user marks a comic of a series as a special (or as a regular one again, 0.48: of ``format``)."""
    comic = db.get(Comic, comic_id)
    if comic is None or comic.trashed:
        raise HTTPException(404, "Comic not found")
    from ..services import magazines

    if magazines.switchable(db, comic):  # a magazine issue: special or regular, no formats (services/magazines.py)
        if body.format is not None:
            raise HTTPException(400, "A magazine issue takes no format here")
        magazines.set_special(db, comic, body.special)
        db.commit()
        return {"ok": True, "special": comic.special, "format": comic.format, "number": comic.number}
    try:
        variants.set_special(db, comic, body.special, body.format)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {"ok": True, "special": comic.special, "format": comic.format, "number": comic.number}


# --- a book: another format or an attachment -------------------------------------------------------------------

# 0.59: "version" = another quality version of a format the book has (services/book_versions.py): linked as a format
ROLES = {"attachment": ROLE_ATTACHMENT, "format": ROLE_FORMAT, "version": ROLE_FORMAT}
NOT_ATTACHABLE = "This file type cannot be attached to a book (ZIP, RAR, 7Z, PDF, images or audio)"
NOT_A_FORMAT = "Another format of a book is an e-book file (EPUB, MOBI, AZW3, PDF, FB2, ...)"
# 0.59: the limits and their messages live in services/book_versions.py (also the hand link and the Dump)
from ..services.book_versions import SAME_FORMAT, TOO_MANY_FORMATS  # noqa: E402,F401


def _book(db: Session, comic_id: int) -> Comic:
    comic = db.get(Comic, comic_id)
    if comic is None or comic.trashed or comic.missing:
        raise HTTPException(404, "Book not found")
    if not book_files.applies(comic.library):
        raise HTTPException(400, "Only books of a Books library take other formats and attachments")
    book = book_files.book_of(db, comic) or comic
    if book.file_role == ROLE_ATTACHMENT:
        raise HTTPException(400, "Pick a book, not an attachment")
    return book


def check_book_upload(db: Session, book: Comic, ext: str, role: str, *, version: bool = False) -> None:
    from ..services import book_versions

    if role == ROLE_ATTACHMENT and ext not in ATTACHABLE:
        raise HTTPException(400, NOT_ATTACHABLE)
    if role == ROLE_FORMAT:
        if ext not in BOOK_EXTS | BOOK_ARCHIVE_EXTS:  # 0.51: a CBZ/CBR/CB7/CBT can be one of a book's formats
            raise HTTPException(400, NOT_A_FORMAT)
        try:  # 0.59: up to 3 formats (families), and up to 3 quality versions of each
            book_versions.check_room(book_versions.files_of(db, book), ext, version=version)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None


@router.put("/comics/{comic_id}/book/upload")
async def upload_to_book(comic_id: PathId, request: Request, name: str, role: str, label: str | None = None,
                         mtime: float | None = None, db: Session = Depends(get_db),
                         user: User = Depends(require_admin)):
    """A file dropped onto a book: ``role`` "attachment" (keeps its own name), "format" (another format of this
    book: named like the book, "<book name>.<type>", so the names group it too) or 0.59 "version" (another quality
    version of a format the book has: keeps its own name, " (2)" when the book's file has it). Lands next to the book
    and is linked to it by hand (``book_files.link``: locked, in the sidecar), the way the book page links files."""
    if role not in ROLES:
        raise HTTPException(400, "Choose Attachment or Another format")
    the_role = ROLES[role]
    version = role == "version"
    filename = clean_name(name)
    ext = file_ext(filename)

    def prepare() -> tuple[int, Library, Path, str, str]:  # 0.36: database steps in a worker thread
        username = user.username  # read before the rollback below expires it
        book = _book(db, comic_id)
        if not filename or not ext:
            raise HTTPException(400, NOT_ATTACHABLE if the_role == ROLE_ATTACHMENT else NOT_A_FORMAT)
        check_book_upload(db, book, ext, the_role, version=version)
        folder = Path(book.path).parent
        stem = file_stem(book.file_name) if the_role == ROLE_FORMAT and not version else file_stem(filename)
        library = book.library
        book_id = book.id
        db.rollback()
        return book_id, library, folder, stem, username

    book_id, library, folder, stem, username = await run_in_threadpool(prepare)
    part, size = await receive(db, request, folder, mtime)

    def finish():
        from ..services.scanner import process_file

        with audit.actor(username):
            if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
                raise locks.DumpBusy(locks.DUMP_BUSY)
            try:
                current = db.get(Comic, book_id)
                check_book_upload(db, current, ext, the_role, version=version)  # again, under the lock: two drops at once
                target = publish_upload(part, folder, stem, ext, db)
                audit.record("upload " + role, book_id, target.name, None, target)
                try:
                    comic = process_file(db, library, target, target.stat(), regroup=False)
                    if the_role == ROLE_ATTACHMENT and book_files.is_attachment_type(target.name):
                        book_files.prepare_attachment(comic, target)
                    book_files.link(db, comic, current, the_role, label)
                    db.commit()
                    if version:  # 0.59: its quality label, and the other versions' (a job: it reads the files)
                        from ..services import book_versions

                        book_versions.queue_measure([c.id for c in book_versions.versions_of(db, comic)],
                                                    by_owner=True)
                except BaseException:
                    db.rollback()
                    log.error("%s saved next to the book but not linked; the next scan reads it", target)
                    raise
                return {"ok": True, "comic_id": comic.id, "file_name": comic.file_name, "role": role, "size": size}
            finally:
                locks.DUMP_LOCK.release()

    try:
        return await run_in_threadpool(finish)
    except locks.DumpBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except OSError as exc:
        log.warning("Upload of %s to book %s failed: %s", filename, book_id, exc)
        raise HTTPException(400, "The file could not be saved next to the book") from None
    finally:
        await discard(part)
