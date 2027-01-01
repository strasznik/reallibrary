import json
import logging
from datetime import UTC, datetime, timedelta

import os
import uuid
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import audit, iostats, jobs, locks
from ..db import get_db, saved_at_once
from ..models import (COLLECTED_FORMATS, EDITABLE_FORMATS, ROLE_ATTACHMENT, VOLUME_FORMATS, Comic, Library, ReadProgress,
                      Series, User, utcnow)
from ..security import current_user, require_admin
from ..services import (book_files, images, item_search, magazines, number_range, pages, reading_log, reading_places,
                        series_cover, series_rules, variants)
from ..services.archive import MIME, ArchiveError, DamagedPages
from ..services.books import BookError, is_page_archive, read_book
from ..services.collected import ranges_to_json
from ..services.collected_text import ranges_in
from ..services.comicvine import ComicVine, ComicVineError, metadata_from_issue, metadata_from_volume
from ..services.filename_parser import clean_cv_series, number_value
from ..services.library import (
    apply_cv,
    assign_series,
    cleanup_empty_series,
    detect_dump_manga,
    front_line,
    lock,
    save_sidecar,
    set_tags,
    settle_collected,
)
from ..services.organizer import propose, restore_original_name
from ..services import safe_move
from ..settings_store import get_setting
from .common import (
    comic_detail, comic_summary, cover_url, file_version, readable_by_all, DbId, IdList, PathId, progress_dict, progress_map,
    series_order, Year,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/comics", tags=["comics"])

IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}
DAY = {"Cache-Control": "private, max-age=86400"}
# a file: stored by the browser, always asked about again (it may be replaced under the same address)
ASK_AGAIN = {"Cache-Control": "private, no-cache"}


def _get(db: Session, comic_id: int, user: User | None = None) -> Comic:
    """user: the reader asking (endpoints open to every user). 0.46: the Dump and switched-off libraries are
    the admin's: other users get 404 for their comics, as if they did not exist."""
    comic = db.get(Comic, comic_id)
    if comic is None or comic.trashed:  # in the trash: the id is reserved for a restore, nothing else
        raise HTTPException(404, "Comic not found")
    if user is not None and not user.is_admin and not readable_by_all(comic):
        raise HTTPException(404, "Comic not found")
    return comic


@router.get("/{comic_id}")
def get_comic(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comic = _get(db, comic_id, user)
    prev_id = next_id = None
    ordered: list[Comic] = []
    if comic.series_id:
        ordered = series_order(list(db.scalars(
            select(Comic).where(Comic.series_id == comic.series_id, Comic.missing.is_(False)))))
        ids = [c.id for c in ordered]
        if comic.id in ids:
            i = ids.index(comic.id)
            prev_id = ids[i - 1] if i > 0 else None
            next_id = ids[i + 1] if i + 1 < len(ids) else None
    progress = db.get(ReadProgress, (user.id, comic.id))
    series = db.get(Series, comic.series_id) if comic.series_id else None
    from ..services import series_brief

    # 0.45: the series link names "Name (start year) · #id · N comics" and its main author (no extra query)
    brief = series_brief.from_comics(series, [c for c in ordered if not c.trashed and c.book_id is None]) \
        if series is not None else None
    detail = comic_detail(comic, progress, prev_id, next_id, admin=user.is_admin)  # 0.46: no path for other users
    from ..services import own_files

    # 0.90: the user's own notes exist (database only; a book's formats share the book's)
    noted = user.is_admin and own_files.has_notes(db, own_files.KIND_ITEM, comic.book_id or comic.id)
    return detail | {"has_notes": noted, "series_brief": brief, "front_line": front_line(
        db, series, [comic], series_name=series.name if series else comic.series_name or "",
        publisher=comic.publisher_name, kind=comic.library.kind), "book_files": _book_files(db, comic, user),
        "move_targets": move_targets(db, comic),
        # 0.29: variant covers linked to this issue, and whether it may be marked a special
        "variants": [variants.variant_dict(v, {comic.id: comic}) for v in variants.of_comic(db, comic.id)],
        "extras": bool(comic.library and not comic.library.is_dump and comic.library.kind in variants.EXTRAS_KINDS
                       and comic.series_id),
        # a magazine issue may be switched between special and regular by hand (services/magazines.py)
        "special_switch": bool(user.is_admin and comic.library and magazines.switchable(db, comic)),
        "reader_stats": _reader_stats(db, comic, user),
        # 0.76: may this item be its series' cover ("Set as series cover"), and is it now (None: not an item of one)
        "series_cover": series_cover.state(series, comic, items=sum(
            1 for c in ordered if c.book_id is None and c.format != "attachment" and not c.trashed))
        if user.is_admin else None}


def _reader_stats(db: Session, comic: Comic, user: User) -> dict | None:
    """0.70: reading time CrossPoint Sync readers reported for this book (all its files), or None."""
    from ..services import crosspoint

    if not book_files.applies(comic.library):
        return None
    main = book_files.book_of(db, comic) or comic
    return crosspoint.book_stats(db, user.id, [main.id, *(c.id for c in book_files.children(db, main))])


def move_targets(db: Session, comic: Comic) -> list[int]:
    """Libraries the edit dialog may offer: the comic's own one and every other library that can hold its file
    type (the same check ``organizer.move_to_library`` makes; by name only, no disk access)."""
    from ..services.scanner import is_library_file

    if comic.library is None or comic.library.is_dump or comic.library.in_place:
        # an in-place library's files never move (and nothing moves into one): only its own library
        return [comic.library_id] if comic.library_id else []
    return [lib.id for lib in db.scalars(select(Library).order_by(Library.sort_order, Library.id))
            if lib.id == comic.library_id
            or (not lib.is_dump and not lib.in_place and is_library_file(lib, Path(lib.path) / comic.file_name))]


def _file_item(c: Comic, sizes: dict[int, str] | None = None) -> dict:
    """``sizes``: the size labels of the book's versions (``book_versions.size_labels_of``)."""
    from ..services import book_pages, book_versions

    return {"id": c.id, "file_name": c.file_name, "file_ext": c.file_ext, "file_size": c.file_size,
            "file_version": file_version(c),
            "role": c.file_role or "book", "label": c.attachment_label, "page_count": c.page_count,
            **book_pages.facts(c),
            # 0.59: the format family (quality versions share one) and the quality label with its basis
            "family": book_versions.family(c), "quality": book_versions.quality_dict(c, (sizes or {}).get(c.id)),
            "version_default": bool(c.version_default)}


def _book_files(db: Session, comic: Comic, user: User | None = None) -> dict | None:
    """The files of the book this comic is part of (Books library): the book first, then its other formats and
    attachments; suggestions wait for a yes. None outside the Books library. 0.59: ``versions`` = the quality
    versions per format family (services/book_versions.view) and ``read_id`` = the file the reader opens. ``place``:
    the newest place when it is in another file of this book (services/book_places.py)."""
    from ..services import book_places, book_versions

    if not book_files.applies(comic.library):
        return None
    main = book_files.book_of(db, comic) or comic
    suggested_for = db.get(Comic, comic.suggested_book_id) if comic.suggested_book_id and not comic.book_id else None
    versions = book_versions.view(db, main, user.id if user else None) \
        if main.file_role != ROLE_ATTACHMENT else {"families": {}, "read_id": main.id, "place": None}
    file, progress = versions["place"] or (None, None)
    # versions of one format by their size: High / Medium / Low (never stored: from the files the book has now)
    sizes = book_versions.size_labels_of(book_versions.files_of(db, main)) if main.file_role != ROLE_ATTACHMENT else {}
    return {
        "versions": versions["families"],
        "read_id": versions["read_id"],
        "place": {"id": file.id, "progress": progress_dict(progress), **book_places.counted_in(file)}
        if file is not None and main is comic and file.id != comic.id else None,
        "book_id": main.id,
        "book_title": main.title or main.series_name or main.file_name,
        "role": comic.file_role or "book",
        "files": [_file_item(main, sizes), *(_file_item(c, sizes) for c in book_files.children(db, main))] if not
        (main is comic and comic.file_role == ROLE_ATTACHMENT) else [_file_item(comic)],
        "suggested": [_file_item(c) for c in book_files.suggestions(db, main)] if main is comic else [],
        "suggested_for": {"id": suggested_for.id, "title": suggested_for.title or suggested_for.file_name}
        if suggested_for is not None and not suggested_for.trashed else None,
    }


def _book_comic(db: Session, comic_id: int) -> Comic:
    comic = _get(db, comic_id)
    if not book_files.applies(comic.library):
        raise HTTPException(400, "Only files in a Books library can be linked")
    return comic


CANDIDATE_LIMIT = 400  # rows read per query (the same folder, then the rest of the library)
CANDIDATE_SHOWN = 60


@router.get("/{comic_id}/book/candidates")
def book_candidates(comic_id: PathId, want: str = "files", q: str = "", db: Session = Depends(get_db),
                    user: User = Depends(require_admin)):
    """want=files: loose files that could join this book; want=books: books this file could join."""
    comic = _book_comic(db, comic_id)
    main = book_files.book_of(db, comic) or comic
    has_children = select(Comic.book_id).where(Comic.book_id.is_not(None))
    query = select(Comic).where(Comic.library_id == comic.library_id, Comic.missing.is_(False),
                                Comic.trashed.is_(False), Comic.book_id.is_(None), Comic.id != main.id)
    if want == "books":
        query = query.where(Comic.file_role != ROLE_ATTACHMENT, Comic.id != comic.id)
    else:
        query = query.where(Comic.id.not_in(has_children))
    if q.strip():
        query = query.where(item_search.id_in(Comic.id, item_search.find(db, q, {comic.library_id}).items))
    # the same folder first, with its own limit: in a large library the siblings must not be cut off
    folder = Path(comic.path).parent
    prefix = str(folder).rstrip("/") + "/"
    near = list(db.scalars(query.where(Comic.path.startswith(prefix, autoescape=True)).limit(CANDIDATE_LIMIT)))
    far = list(db.scalars(query.where(~Comic.path.startswith(prefix, autoescape=True)).limit(CANDIDATE_LIMIT)))
    rows = sorted(near + far, key=lambda c: (Path(c.path).parent != folder, (c.title or c.file_name).casefold()))
    return [_file_item(c) | {"title": c.title or c.series_name, "folder": str(Path(c.path).parent.name)}
            for c in rows[:CANDIDATE_SHOWN]]


class BookLinkIn(BaseModel):
    book_id: DbId
    role: str
    label: str | None = None


@router.post("/{comic_id}/book")
def link_to_book(comic_id: PathId, body: BookLinkIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    comic = _book_comic(db, comic_id)
    book = _get(db, body.book_id)
    try:
        book_files.link(db, comic, book, body.role, (body.label or "").strip()[:120] or None)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    db.commit()
    _measure_if_version(db, comic)
    return {"ok": True, "book_id": comic.book_id}


def _measure_if_version(db: Session, comic: Comic) -> None:
    """0.59: a file that joined a book as another version of a format: its label and the others' (a job)."""
    from ..services import book_versions

    if comic.book_id is None:
        return
    wanted = [c.id for c in book_versions.versions_of(db, comic) if book_versions.needs_measure(c)]
    db.commit()  # the job is queued with no write open
    if len(book_versions.versions_of(db, comic)) > 1 and wanted:
        book_versions.queue_measure(wanted, by_owner=True)


@router.delete("/{comic_id}/book")
def unlink_from_book(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    comic = _book_comic(db, comic_id)
    book_files.unlink(db, comic)
    db.commit()
    return {"ok": True}


class BookLabelIn(BaseModel):
    label: str | None = None


@router.put("/{comic_id}/book/label")
def set_book_label(comic_id: PathId, body: BookLabelIn, db: Session = Depends(get_db),
                   user: User = Depends(require_admin)):
    comic = _book_comic(db, comic_id)
    book_files.set_label(db, comic, body.label)
    db.commit()
    return {"ok": True, "label": comic.attachment_label}


@router.post("/{comic_id}/book/main")
def make_main_file(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    comic = _book_comic(db, comic_id)
    try:
        book_files.make_main(db, comic)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    db.commit()
    return {"ok": True, "book_id": comic.id}


# --- 0.59: quality versions of a book's format (services/book_versions.py) ---------------------------------------

class VersionDefaultIn(BaseModel):
    on: bool = True


@router.post("/{comic_id}/version/default")
def set_version_default(comic_id: PathId, body: VersionDefaultIn, db: Session = Depends(get_db),
                        user: User = Depends(require_admin)):
    """The user's default version of this file's format ("Set as default"); ``on`` False: the best one again."""
    from ..services import book_versions

    comic = _book_comic(db, comic_id)
    try:
        book_versions.set_default(db, comic, body.on)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {"ok": True}


class VersionQualityIn(BaseModel):
    label: str | None = None


@router.put("/{comic_id}/version/quality")
def set_version_quality(comic_id: PathId, body: VersionQualityIn, db: Session = Depends(get_db),
                        user: User = Depends(require_admin)):
    """The user's quality label of a file (low / medium / high or an automatic name; null = automatic again)."""
    from ..services import book_versions

    comic = _book_comic(db, comic_id)
    try:
        book_versions.set_quality(db, comic, body.label)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    size = book_versions.size_labels(book_versions.versions_of(db, comic)).get(comic.id)
    return {"ok": True, "quality": book_versions.quality_dict(comic, size)}


@router.post("/{comic_id}/version/choose")
def choose_version(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """A user's "Read this version": the reader opens it for this user next time (any user who may read it)."""
    from ..services import book_versions

    comic = _get(db, comic_id, user)
    if not book_files.applies(comic.library) or comic.file_role == ROLE_ATTACHMENT:
        raise HTTPException(400, book_versions.NOT_A_VERSION)
    if book_versions.is_version(db, comic):
        book_versions.choose(db, user.id, comic)
        db.commit()
    return {"ok": True}


@router.post("/{comic_id}/version/measure")
def measure_versions(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Measure the quality of this file's versions again (a job: it reads the files)."""
    from ..services import book_versions

    comic = _book_comic(db, comic_id)
    versions = book_versions.versions_of(db, comic)
    if len(versions) < 2:
        raise HTTPException(400, book_versions.NOT_A_VERSION)
    ids = [c.id for c in versions]
    for c in versions:
        c.quality_stamp = None  # measured again even when the file did not change
    db.commit()
    return {"job_id": book_versions.queue_measure(ids, by_owner=True)}


# --- 1.4: an EPUB copy of a book's PDF (services/pdf_epub.py) -------------------------------------------------------

@router.get("/{comic_id}/epub-copy")
def epub_copy_state(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """What "Make an EPUB copy" would do for this PDF (database only), the job making one and the last one's result."""
    from ..services import pdf_epub

    return pdf_epub.state(db, _get(db, comic_id))


class EpubCopyIn(BaseModel):
    ai: bool = False  # "Improve the structure with AI" (a second job on the AI lane)
    provider: str | None = Field(default=None, max_length=64)
    as_version: bool = False  # the book has an EPUB: the user agreed to another quality version


@router.post("/{comic_id}/epub-copy")
def make_epub_copy(comic_id: PathId, body: EpubCopyIn, db: Session = Depends(get_db),
                   user: User = Depends(require_admin)):
    """Queues the EPUB copy (the user's tier). 400 with the reason when this PDF cannot get one (not a book's PDF, an
    in-place library, a known scan, no room for another format or version, an EPUB exists and ``as_version`` is not
    set, AI asked but not configured); 409 while one is being made."""
    from ..services import pdf_epub

    comic = _get(db, comic_id)
    try:
        job_id = pdf_epub.start(db, comic, ai=body.ai, provider=body.provider, as_version=body.as_version,
                                by=user.username)
    except pdf_epub.PdfEpubError as exc:
        raise HTTPException(409 if str(exc) == pdf_epub.RUNNING else 400, str(exc)) from None
    return {"job_id": job_id}


class SuggestionIn(BaseModel):
    accept: bool


@router.post("/{comic_id}/book/suggestion")
def answer_suggestion(comic_id: PathId, body: SuggestionIn, db: Session = Depends(get_db),
                      user: User = Depends(require_admin)):
    comic = _book_comic(db, comic_id)
    if not comic.suggested_book_id:
        raise HTTPException(400, "Nothing is suggested for this file")
    try:
        if body.accept:
            book_files.accept_suggestion(db, comic)
        else:
            book_files.dismiss_suggestion(db, comic)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    db.commit()
    return {"ok": True, "book_id": comic.book_id}


def _image_response(data: bytes, ext: str, headers: dict) -> Response:
    data, ext = images.to_browser_format(data, ext)
    return Response(content=data, media_type=MIME.get(ext, "application/octet-stream"), headers=headers)


@router.get("/{comic_id}/cover")
def get_cover(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comic = _get(db, comic_id, user)
    try:
        data = pages.cover_bytes(comic)
    except (ArchiveError, OSError, IndexError, ValueError):
        raise HTTPException(404, "No cover")
    return Response(content=data, media_type="image/webp", headers=IMMUTABLE)


@router.get("/{comic_id}/preview/{n}")
def get_preview(comic_id: PathId, n: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """One of the page previews ("Allow spoilers"), as stored by the page_previews job. Never built here."""
    from ..services import previews

    comic = _get(db, comic_id, user)
    path = previews.file_for(comic, n) if previews.enabled(db) else None
    if path is None:
        raise HTTPException(404, "No preview")
    return Response(content=path.read_bytes(), media_type="image/webp", headers=IMMUTABLE)


@router.get("/{comic_id}/cover/full")
def get_cover_full(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The cover page at full resolution, to read its small print (Dump preview). Reads that one page —
    from the reader cache when the comic is there, otherwise straight from the file — never the whole comic."""
    comic = _get(db, comic_id, user)
    if comic.missing:
        raise HTTPException(404, "No cover")
    if comic.format in ("book", "attachment") and comic.file_ext != ".pdf" and not is_page_archive(comic):
        # an e-book has no page to render: its cover image comes out of the file itself (one small member,
        # full size); an attachment (or a book without one) shows the stored placeholder
        data = None
        if comic.format == "book":
            try:
                data = read_book(Path(comic.path)).cover
                iostats.record("file_read")
            except (BookError, OSError, ValueError):
                data = None
        if data:
            return _image_response(data, ".png" if data.startswith(b"\x89PNG") else ".jpg", DAY)
        try:
            return Response(content=pages.cover_bytes(comic), media_type="image/webp", headers=DAY)
        except (OSError, ValueError):
            raise HTTPException(404, "No cover")
    if not comic.page_count:
        raise HTTPException(404, "No cover")
    try:
        if pages.is_cached(comic):
            data, ext = pages.read_page(comic, comic.cover_page)
        else:
            data, ext = pages.read_page_direct(comic, comic.cover_page, pdf_width=1800)
    except (ArchiveError, OSError, IndexError, ValueError):
        raise HTTPException(404, "No cover")
    return Response(content=data, media_type=MIME.get(ext.lower(), "image/jpeg"), headers=DAY)


@router.get("/{comic_id}/offline")
def offline_manifest(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """"Download to browser": where each page starts in the file the browser will store (see services/offline)."""
    from ..services import offline

    comic = _get(db, comic_id, user)
    kind = offline.mode(comic)
    if kind is None:
        raise HTTPException(400, "This format cannot be read in the browser")
    if comic.missing or (kind == "pages" and not comic.page_count):
        raise HTTPException(404, "The file is missing from disk")
    try:
        return offline.info(comic)
    except FileNotFoundError:
        raise HTTPException(404, "The file is missing from disk") from None


@router.get("/{comic_id}/offline/file")
def offline_file(comic_id: PathId, source: str = "original", db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    from ..services import offline

    comic = _get(db, comic_id, user)
    path = offline.file_for(comic, source)
    if not path.exists():
        raise HTTPException(404, "Prepare the download first")
    if source == "original":
        iostats.record("file_read", read=comic.file_size)  # the whole library file; a bundle comes from the reader cache
    if source == "original" and offline.mode(comic) == "file":  # an EPUB book: the file as it is
        from .opds import MIME_BY_EXT

        return FileResponse(path, media_type=MIME_BY_EXT.get(comic.file_ext, "application/octet-stream"),
                            filename=comic.file_name, headers=ASK_AGAIN)
    return FileResponse(path, media_type="application/zip", filename=f"{Path(comic.file_name).stem}.zip", headers=ASK_AGAIN)


@router.get("/{comic_id}/prepare")
def prepare_for_reading(comic_id: PathId, preload: bool = False, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    """Reader opening a comic: extract it to the cache in the background and report progress. ``preload`` (0.36):
    the reader is near the end of the comic before it; this one is extracted ahead, giving way to any other."""
    comic = _get(db, comic_id, user)
    if pages.has_no_page_images(comic):  # an e-book has no pages to extract; the reader says why
        return {"state": "error", "error": pages.NOT_PAGES, "done": 0, "total": comic.page_count, "unit": "pages"}
    return pages.prepare(comic, preload=preload)


PAGE_DAMAGED = "This page is damaged"


@router.get("/{comic_id}/pages/{index}")
def get_page(comic_id: PathId, index: int, w: int = 1800, db: Session = Depends(get_db),
             user: User = Depends(current_user)):
    comic = _get(db, comic_id, user)
    if pages.has_no_page_images(comic):  # an EPUB's "page" is XHTML, never an image
        raise HTTPException(415, pages.NOT_PAGES)
    try:
        data, ext = pages.read_page(comic, index, pdf_width=max(600, min(w, 3200)))
    except IndexError:
        raise HTTPException(404, "Page not found")
    except DamagedPages:  # this page only: the reader says so in its place
        raise HTTPException(422, PAGE_DAMAGED)
    except (ArchiveError, OSError) as exc:
        raise HTTPException(500, f"Cannot read page: {pages.shown_error(comic, exc)}")
    return _image_response(data, ext, DAY)


@router.get("/{comic_id}/cover-choices")
def cover_choices(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """What "Change cover" offers: a comic's (or a PDF's) pages, or the pictures inside an EPUB, which has no page
    images (services/book_cover_images.py); "none" for an e-book without readable pictures (MOBI, FB2). Reads an
    EPUB's package only for that answer (the user opened the dialog)."""
    from ..services import book_cover_images

    comic = _get(db, comic_id)
    if not pages.has_no_page_images(comic):
        return {"mode": "pages", "count": comic.page_count, "current": comic.cover_page}
    if book_cover_images.is_epub(comic):
        count = len(book_cover_images.epub_images(comic.path))
        if count:
            return {"mode": "images", "count": count, "current": book_cover_images.chosen(comic) or 0}
    return {"mode": "none", "count": 0, "current": 0}


@router.get("/{comic_id}/cover-images/{index}")
def cover_image(comic_id: PathId, index: int, w: int = 300, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    """One picture of an EPUB, scaled for the cover dialog (``cover_choices`` mode "images")."""
    from ..services import book_cover_images

    comic = _get(db, comic_id)
    if not book_cover_images.is_epub(comic):
        raise HTTPException(404, "Picture not found")
    try:
        data = images.thumbnail(book_cover_images.epub_image(comic.path, index), max(100, min(w, 600)), quality=80)
    except IndexError:
        raise HTTPException(404, "Picture not found")
    except Exception as exc:  # noqa: BLE001 - an unreadable file or picture
        raise HTTPException(500, f"Cannot read the picture: {exc}")
    return Response(content=data, media_type="image/webp", headers=DAY)


@router.get("/{comic_id}/thumbs/{index}")
def get_thumb(comic_id: PathId, index: int, w: int = 300, db: Session = Depends(get_db),
              user: User = Depends(current_user)):
    comic = _get(db, comic_id, user)
    if pages.has_no_page_images(comic):
        raise HTTPException(415, pages.NOT_PAGES)
    if index < 0 or index >= comic.page_count:
        raise HTTPException(404, "Page not found")
    try:
        data = pages.page_thumbnail(comic, index, max(100, min(w, 600)))
    except DamagedPages:
        raise HTTPException(422, PAGE_DAMAGED)
    except (ArchiveError, OSError) as exc:
        raise HTTPException(500, f"Cannot read page: {pages.shown_error(comic, exc)}")
    return Response(content=data, media_type="image/webp", headers=DAY)


# --- reading progress -----------------------------------------------------------

class ProgressIn(BaseModel):
    page: int
    completed: bool | None = None
    # a live save carries no time (the server's clock stamps it); one sent later from the offline queue says how many
    # seconds ago the page was read (the device's clock offset cancels out). Below 0: that clock was moved meanwhile
    age: float | None = Field(default=None, ge=-10**9, le=10**9)
    at: datetime | None = None  # clients before `age`: when the page was read, by the device's clock
    # e-books: the position inside the chapter (EPUB CFI); `page` is the chapter (spine) index
    location: str | None = None
    # e-books: how far through the whole book (0..1), shared with e-paper readers (KOSync)
    percentage: float | None = None
    based_on: reading_places.StartedFrom = None  # the place this reader started from (services/reading_places.py)


def _read_at(body: ProgressIn, now: datetime) -> datetime | None:
    """When the page of a save sent later was read (naive UTC); None for a live save."""
    if body.age is not None:
        return now - timedelta(seconds=body.age)
    if body.at is None or body.at.tzinfo is None:
        return body.at
    return body.at.astimezone(UTC).replace(tzinfo=None)


def _older(p: ReadProgress, body: ProgressIn, page: int, at: datetime, now: datetime) -> bool:
    """Whether a save sent later is older than the stored progress. A time in the future comes from a wrong clock and
    says nothing about the order: such a save counts only when it is further on (or finishes the item)."""
    if at <= now:
        return bool(p.updated_at and p.updated_at > at)
    if body.completed and not p.completed:
        return False
    if page != p.page:
        return page < p.page
    return (body.percentage or 0) <= (p.percentage or 0)


@router.post("/{comic_id}/progress")
@saved_at_once
def save_progress(comic_id: PathId, body: ProgressIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comic = _get(db, comic_id, user)
    page = max(0, min(body.page, max(comic.page_count - 1, 0)))
    p = db.get(ReadProgress, (user.id, comic.id))
    now = utcnow()
    at = _read_at(body, now)
    if p is not None and at is not None and _older(p, body, page, at, now):
        return progress_dict(p)  # read further elsewhere: keep the newer state
    if p is not None and at is None and reading_places.moved_elsewhere(p.updated_at, body.based_on):
        return progress_dict(p) | reading_places.ELSEWHERE  # left open here, read on another device since: the reader asks
    # the progress is as old as the reading, not as its arrival: another device's save sent later still compares right
    when = now if at is None else min(at, now)
    if p is None:
        p = ReadProgress(user_id=user.id, comic_id=comic.id)
        db.add(p)
    if body.completed is not None:
        completed = body.completed
    elif body.location:
        # 0.73: an e-book position (chapter + CFI) without `completed` keeps the finished state as
        # it is: opening a finished book must not make it unread, and reaching its last chapter is not its end (the
        # reader sends completed=true at the end)
        completed = bool(p.completed)
    else:
        completed = page >= comic.page_count - 1 or bool(p.completed)
    location = (body.location or "")[:2000] or None
    if body.percentage is not None:
        percentage = max(0.0, min(1.0, body.percentage))
    elif page != p.page or location != p.location:
        percentage = reading_log.share_of(comic, p, page, completed)
    else:
        percentage = p.percentage
    if p.page == page and p.completed == completed and p.location == location and p in db and not db.new \
            and percentage == p.percentage:
        return progress_dict(p)  # nothing changed: no write
    fresh = p in db.new  # 0.56: the reading log (stats) counts what this save adds
    newly_done = completed and not p.completed  # the read-later queue looks only then
    reading_log.note(db, user.id, comic, before_page=None if fresh else p.page,
                     before_share=None if fresh else p.percentage, page=page, share=percentage, at=when)
    p.page = page
    p.location = location
    p.percentage = percentage
    if completed and not p.completed:
        p.completed_at = when
    p.completed = completed
    p.updated_at = when
    if completed:
        reading_log.finish_book(db, user.id, comic, when)
    if newly_done:
        from ..services import queue

        queue.settle(db, user.id)  # a finished item leaves the read-later queue
    db.commit()
    return progress_dict(p)


class ReadIn(BaseModel):
    completed: bool
    comic_ids: IdList | None = None


def mark_read(db: Session, user: User, comics: list[Comic], completed: bool) -> None:
    """A book read in one of its files is read, so "unread" takes the reading of all its files back."""
    if completed:
        for comic in comics:
            p = db.get(ReadProgress, (user.id, comic.id))
            if p is None:
                p = ReadProgress(user_id=user.id, comic_id=comic.id, page=0)
                db.add(p)
            p.completed, p.completed_at, p.updated_at = True, utcnow(), utcnow()
        from ..services import queue

        queue.settle(db, user.id)  # finished items leave the read-later queue
    else:
        books = sorted({comic.book_id or comic.id for comic in comics})
        for i in range(0, len(books), 500):
            part = books[i:i + 500]
            files = select(Comic.id).where(Comic.id.in_(part) | Comic.book_id.in_(part))
            db.execute(delete(ReadProgress).where(ReadProgress.user_id == user.id, ReadProgress.comic_id.in_(files)))
    db.commit()


@router.post("/read")
@saved_at_once
def mark_many(body: ReadIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comics = [c for c in db.scalars(select(Comic).where(Comic.id.in_(body.comic_ids or [])))
              if user.is_admin or readable_by_all(c)]
    mark_read(db, user, comics, body.completed)
    return {"ok": True, "count": len(comics)}


@router.post("/{comic_id}/read")
@saved_at_once
def mark_one(comic_id: PathId, body: ReadIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    mark_read(db, user, [_get(db, comic_id, user)], body.completed)
    return {"ok": True}


@router.post("/series/{series_id}/read")
@saved_at_once
def mark_series(series_id: PathId, body: ReadIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comics = [c for c in db.scalars(select(Comic).where(Comic.series_id == series_id))
              if user.is_admin or readable_by_all(c)]
    mark_read(db, user, comics, body.completed)
    return {"ok": True, "count": len(comics)}


class SeriesReadIn(BaseModel):
    series_ids: IdList
    completed: bool
    format: str | None = None  # 0.61: only the comics of that format ("omnibus", "tpb,omnibus", ...)
    tag: str | None = None  # only what the cards count with the page's tag and language filters on
    language: str | None = None


@router.post("/series-read")
@saved_at_once
def mark_many_series(body: SeriesReadIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """0.61: the series ticked in the library's series view marked as read (or unread) at once; with the
    view's format, tag or language filter on, only the comics it shows."""
    from ..services.browse_filter import narrowed

    q = narrowed(select(Comic).where(Comic.series_id.in_(body.series_ids), Comic.trashed.is_(False)), body.tag, body.language)
    if body.format:
        q = q.where(Comic.format.in_(body.format.split(",")))
    comics = [c for c in db.scalars(q) if user.is_admin or readable_by_all(c)]
    mark_read(db, user, comics, body.completed)
    return {"ok": True, "count": len(comics)}


@router.get("/{comic_id}/next")
def next_in_series(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comic = _get(db, comic_id, user)
    if not comic.series_id:
        return None
    ordered = series_order(list(db.scalars(select(Comic).where(Comic.series_id == comic.series_id,
                                                              Comic.missing.is_(False)))))
    progress = progress_map(db, user.id, [c.id for c in ordered])
    ids = [c.id for c in ordered]
    if comic.id not in ids:
        return None
    after = ordered[ids.index(comic.id) + 1:]
    # the next item you have not finished yet; if all are read, simply the next one
    nxt = next((c for c in after if not (progress.get(c.id) and progress[c.id].completed)), after[0] if after else None)
    return comic_summary(nxt, progress.get(nxt.id)) if nxt else None


# --- editing (admin) -------------------------------------------------------------

class ComicEdit(BaseModel):
    series_name: str | None = None
    # the series picked from the run picker (same-name runs are told apart by id): the comic goes into that run
    series_id: DbId | None = None
    edition_line: str | None = None  # the edition line's name shown on the card ("" = none)
    number: str | None = None
    volume: int | None = None
    year: Year | None = None
    month: int | None = None
    title: str | None = None
    publisher_name: str | None = None
    format: str | None = None
    summary: str | None = None
    reading_direction: str | None = None
    tags: list[str] | None = None  # the user's tags as a whole (the editor's field)
    add_tags: list[str] | None = None  # one tag typed or taken away on the page: the others stay as they are now
    remove_tags: list[str] | None = None
    genres: list[str] | None = None  # 1.3: replaces the item's genres (kind "genre"), locked as the user's
    collected: list[str] | None = None  # free-text labels, e.g. "Saga #1-6"
    library_id: DbId | None = None  # move the file (and its sidecar) into another regular library
    confirm_not_book: bool | None = None  # 0.28: the user confirmed a book going to a library other than Books
    language: str | None = None  # ISO 639-1 (en, pl, ja, …); null = unknown
    creators: dict[str, list[str]] | None = None  # {"writer": [...], "artist": [...]}: replaces all roles
    isbn: str | None = None  # 0.31: ISBN-10 or -13 (check digit verified, stored as ISBN-13); empty = none
    isbn_source: str | None = None  # "ai": the value was the AI's pick among the file's ISBNs (else manual)
    issn: str | None = None  # 0.90: a magazine issue's ISSN; empty = none (locked either way)
    book_type: str | None = None  # 0.53: a book's type from the admin's list; empty = none (locked either way)
    edition: str | None = None  # 0.77: a book's edition ("II", "Edycja polska"); empty = none, locked


def _share_with_one_comic_series(db: Session, comic: Comic) -> None:
    """A series of a single comic without its own text takes the comic's description."""
    if not comic.series_id or not (comic.summary or "").strip():
        return
    series = db.get(Series, comic.series_id)
    others = db.scalar(select(Comic.id).where(Comic.series_id == comic.series_id, Comic.id != comic.id,
                                              Comic.missing.is_(False)).limit(1))
    if series is not None and series_rules.wants_description(series) and others is None:
        series.description = comic.summary


CREATOR_ROLES = ("author", "writer", "penciller", "artist", "inker", "colorist", "letterer", "cover", "editor")


@router.patch("/{comic_id}")
def edit_comic(comic_id: PathId, body: ComicEdit, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A library change moves the file: DUMP_LOCK with user priority first, before any write (locks.py), so an accept
    or a restore never races it for a name."""
    sent = body.model_dump(exclude_unset=True)
    if sent.get("library_id") or sent.get("format") == "book":  # "book" in Comics/Manga moves it to Books
        with _files_or_409():  # 0.46: never beside a job moving files (FILES_LOCK before DUMP_LOCK)
            if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
                raise HTTPException(409, locks.DUMP_BUSY)
            moves: list = []
            try:
                with audit.actor(user.username):
                    return _edit_comic(comic_id, body, db, user, moves)
            except BaseException:
                db.rollback()  # whatever failed after the file moved (the commit too): it goes back, verified
                for original, moved_to, before in reversed(moves):
                    safe_move.move_back(original, moved_to, before)
                raise
            finally:
                locks.DUMP_LOCK.release()
    return _edit_comic(comic_id, body, db, user, [])


@contextmanager
def _files_or_409():
    """0.46: ``locks.files_for_request`` for a request: 409 with ``locks.FILES_MOVING`` when a job moving
    files holds FILES_LOCK (a tidy-up, a publisher merge, a trash job)."""
    if not locks.FILES_LOCK.acquire(timeout=locks.FILES_REQUEST_WAIT):
        raise HTTPException(409, locks.FILES_MOVING)
    try:
        yield
    finally:
        locks.FILES_LOCK.release()


def _placed(comics: list[Comic]) -> dict[int, tuple]:
    """What says where the notes and covers of these items and of their series belong: the files and the series. An edit
    that leaves it as it was has nothing to take along (``variants.follow_all``)."""
    return {c.id: (c.path, c.series_id) for c in comics}


def _edit_comic(comic_id: int, body: ComicEdit, db: Session, user: User, moves: list):
    from ..services.organizer import (BOOK_NEEDS_CONFIRM, books_library, check_format_for_library, evident_book,
                                      move_book_to_books)

    applied: list[dict] = []  # 0.38: merged tag names the user typed, added as the kept tag
    comic = _get(db, comic_id)
    placed = _placed([comic])
    data = body.model_dump(exclude_unset=True)
    confirmed = bool(data.pop("confirm_not_book", False))
    isbn_source = data.pop("isbn_source", None)
    if "isbn" in data:
        from ..services import isbn as isbn_svc
        from ..services.books import normalize_isbn

        raw = (data["isbn"] or "").strip()
        value = normalize_isbn(raw) if raw else None
        if raw and value is None:
            raise HTTPException(400, "Not a valid ISBN (ISBN-10 or ISBN-13 with a correct check digit)")
        # the AI's value counts as "ai" only when it is one the app found in the file; anything else is the user's
        source = "ai" if isbn_source == "ai" and value and isbn_svc.accept_ai(comic, value) else "manual"
        isbn_svc.set_by_owner(comic, value, source)  # another ISBN is looked up online again
        lock(comic, "isbn")  # scans, the backfill and the AI never change it again
        del data["isbn"]
    if "issn" in data:
        # 0.90: the user corrects a magazine issue's ISSN (or clears a wrong one): kept against the file's
        # reading (lock "issn", services/issn.apply) and looked up again in the National Library
        from ..services.issn import normalize_issn

        raw = (data.pop("issn") or "").strip()
        value = normalize_issn(raw) if raw else None
        if raw and value is None:
            raise HTTPException(400, "Not a valid ISSN (8 characters with a correct check digit)")
        if value != comic.issn:
            comic.issn = value
            comic.isbn_lookup = None
        comic.issn_checked = True
        lock(comic, "issn")
    if "book_type" in data:  # 0.53: the book's own row carries it (a format or an attachment edits its book)
        from ..services import book_types

        try:
            book = book_types.set_by_owner(db, comic, data.pop("book_type"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        if book is not comic:
            save_sidecar(db, book)
    if "format" in data and data["format"] not in EDITABLE_FORMATS:
        raise HTTPException(400, "Unknown format")
    target = db.get(Library, data["library_id"]) if data.get("library_id") else comic.library
    if target is None:
        raise HTTPException(400, "Invalid library")
    # 0.28: "book" set on a comic in Comics or Manga (no other library chosen) files it in Books with its other
    # formats and attachments; every other format must be one the library holds
    to_books = (data.get("format") == "book" and not data.get("library_id") and not comic.library.is_dump
                and target.kind in ("comic", "manga") and data["format"] != comic.format)
    if to_books and books_library(db) is None:
        raise HTTPException(400, "There is no Books library switched on")
    if not to_books:
        try:
            check_format_for_library(target, data.get("format"), comic.format)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    if (data.get("library_id") and data["library_id"] != comic.library_id and not target.is_dump
            and target.kind != "book" and not confirmed and books_library(db) is not None
            and evident_book(db, comic, data.get("format") or comic.format)):
        raise HTTPException(428, BOOK_NEEDS_CONFIRM)  # every book lives in Books unless the user confirms
    if "reading_direction" in data and data["reading_direction"] not in ("ltr", "rtl"):
        raise HTTPException(400, "Direction must be ltr or rtl")
    if "edition_line" in data:
        comic.edition_line = (data["edition_line"] or "").strip()[:512] or None
    # "1-10" typed in Comics or Manga: a file that holds a range (services/number_range.py)
    typed = number_range.parse(data.get("number")) if comic.library.kind in ("comic", "manga") else None
    if typed:
        data["number"] = typed[0]
    for field in ("series_name", "number", "volume", "year", "month", "title", "publisher_name", "format",
                  "summary", "reading_direction", "edition"):
        if field in data:
            value = data[field]
            if isinstance(value, str):
                value = value.strip() or None
            if field == "edition" and value:
                value = value[:64]  # the column's size
            if field == "series_name" and not value:
                raise HTTPException(400, "Series cannot be empty")
            setattr(comic, field, value)
            lock(comic, field)
    if "language" in data:
        from ..services.language import normalize

        comic.language = normalize(data["language"])
        comic.language_source = "manual" if comic.language else None
        lock(comic, "language")
    if "creators" in data:
        creators = {}
        for role, names in (data["creators"] or {}).items():
            if role not in CREATOR_ROLES:
                raise HTTPException(400, f"Unknown creator role: {role}")
            names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
            if role in ("author", "writer") and comic.format == "book":  # "A; B" or "Family, Given" typed
                from ..services.book_authors import split_names

                names = split_names("; ".join(names))
            if names:
                creators[role] = names
        comic.creators_json = json.dumps(creators, ensure_ascii=False)
        lock(comic, "creators")  # ComicVine and ComicInfo.xml no longer add or replace names
    if "number" in data:
        comic.number_value = number_value(comic.number)
        comic.number_last = typed[1] if typed else None
        if not comic.number:
            comic.number_kind = "none"
        elif comic.number_kind != "chapter" and not (comic.number_kind == "vol" and comic.format in VOLUME_FORMATS):
            comic.number_kind = "issue"  # another number of a chapter or a volume is still one
    if "tags" in data:
        # user tags (kind "tag") are replaced; ComicVine characters/teams/arcs stay
        comic.tags = [t for t in comic.tags if t.kind != "tag"]
        set_tags(db, comic, {"tag": [t for t in data["tags"] or [] if t.strip()]}, manual=True, applied=applied)
        lock(comic, "default_tags")  # the user reviewed their tags: a removed default tag is not added back
    if gone := {t.strip().lower() for t in data.get("remove_tags") or [] if t.strip()}:
        comic.tags = [t for t in comic.tags if not (t.kind == "tag" and t.name.lower() in gone)]
        lock(comic, "default_tags")
    if added := [t.strip() for t in data.get("add_tags") or [] if t.strip()]:
        from ..services.tag_merge import add_tag

        for name in added:
            add_tag(db, comic, "tag", name, applied=applied, same_kind=True)
    if "genres" in data:
        # 1.3: the genres (kind "genre": a book's subjects, ComicInfo.xml's and ComicVine's genres) are the user's
        # from now on: ComicVine, ComicInfo.xml, the AI and the catalogues add none to this comic again
        comic.tags = [t for t in comic.tags if t.kind != "genre"]
        set_tags(db, comic, {"genre": [g for g in data["genres"] or [] if isinstance(g, str) and g.strip()][:50]},
                 manual=True)
        lock(comic, "genres")
    if "collected" in data:
        labels = [x.strip() for x in data["collected"] or [] if x.strip()]
        entries = []
        for label in labels:  # "Saga #1-6" -> structured range, so the coverage map understands it
            ranges = ranges_in(label, typed=True)
            entries.extend(ranges_to_json(ranges) if ranges else [{"label": label}])
        comic.collected_json = json.dumps(entries, ensure_ascii=False)
        comic.collected_status = "manual" if labels else ("pending" if comic.format in COLLECTED_FORMATS else "na")
        comic.collected_source = "manual" if labels else None
        lock(comic, "collected")
    settle_collected(comic, comic.library)
    if data.get("library_id") and data["library_id"] != comic.library_id:
        from ..services.organizer import move_to_library

        target = db.get(Library, data["library_id"])
        if target is None or target.is_dump or comic.library.is_dump:
            raise HTTPException(400, "Invalid library")
        # The scanner trusts folders, so a comic can only change library together with its file.
        src, before = Path(comic.path), safe_move.stamp(comic.path)
        if target.kind == "book" and comic.format not in ("book", "attachment"):
            comic.format = "book"  # into Books: a book at once (a format typed with it is kept only if a book one)
        try:
            if target.kind == "book":  # one book: its other formats and attachments go with it (0.28)
                moves.extend(move_book_to_books(db, comic, target))
            else:
                moves.append((src, move_to_library(db, comic, target), before))
        except ValueError as exc:  # the target library cannot hold this file type
            db.rollback()
            raise HTTPException(400, str(exc))
        except OSError as exc:
            db.rollback()
            raise HTTPException(400, f"Cannot move the file: {exc}")
    if to_books:
        try:
            moves.extend(move_book_to_books(db, comic))
        except ValueError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from None
        except OSError as exc:
            db.rollback()
            raise HTTPException(400, f"Cannot move the file: {exc}") from None
    from ..services.organizer import fit_comic_format

    fit_comic_format(comic, comic.library)  # a format the library holds ("book" in Books and Artbooks only)
    detect_dump_manga(db, comic, comic.library)  # e.g. a manga publisher typed in
    # the user's own series name moves the comic even out of a series they pinned (renamed)
    _assign_picked(db, comic, data)
    db.flush()
    cleanup_empty_series(db)
    _share_with_one_comic_series(db, comic)
    save_sidecar(db, comic)
    if comic.library.is_dump:
        propose(db, comic)
    db.commit()
    moves.clear()  # committed: a failure in the follow-ups below never moves the files back
    if not comic.library.is_dump:
        from ..services.variants import follow_all

        # 0.29: variant covers follow their series when its folder changed (another library)
        follow_all(db, moved=_placed([comic]) != placed)
    jobs.queue_comicinfo([comic.id])
    jobs.link_book_authors()  # 0.56: a book's new authors are linked before the page reloads
    out = get_comic(comic.id, db, user)
    if applied:  # 0.38: merged tag names typed by the user were added as the kept tag: the UI says so
        out["tag_aliases"] = applied
    return out


def _assign_picked(db: Session, comic: Comic, data: dict) -> None:
    """The comic's series after an edit: the run the user picked from the list (``series_id``: same-name runs are
    different series), else the series its name resolves to."""
    picked = db.get(Series, data["series_id"]) if data.get("series_id") else None
    if picked is not None and picked.library_id == comic.library_id and not comic.library.is_dump:
        from ..services.run_match import base_key
        from ..services.filename_parser import series_key

        if series_key(comic.series_name or "") != base_key(picked.key) and "series_name" not in data:
            comic.edition_line = comic.edition_line or comic.series_name
        comic.series_name = picked.name
        assign_series(db, comic, comic.library, target=("series", picked.id))
        return
    assign_series(db, comic, comic.library, manual="series_name" in data)


class BulkEdit(BaseModel):
    """Only the fields that are sent are changed (the UI sends what the user filled in)."""

    comic_ids: IdList
    series_name: str | None = None
    series_id: DbId | None = None  # the run picked from the list (the comics go into that series)
    publisher_name: str | None = None
    year: Year | None = None
    format: str | None = None
    language: str | None = None
    reading_direction: str | None = None
    add_tags: list[str] | None = None
    remove_tags: list[str] | None = None
    book_type: str | None = None  # 0.53: books only (their own rows); "" = none


class PreviewIn(BaseModel):
    comic_ids: IdList
    action: str
    format: str | None = None
    book_type: str | None = None


@router.post("/bulk-preview")
def preview_selection(body: PreviewIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Read only catalog rows, including the other files that would follow a selected book."""
    if body.action not in ("edit", "trash", "dump"):
        raise HTTPException(400, "Unknown action")
    from ..models import LIBRARY_IN_PLACE

    def rows(condition):
        return db.execute(select(Comic.id, Comic.path, Comic.file_size, Comic.book_id, Comic.format,
                                 Comic.missing, Library.kind, Library.mode)
                          .join(Library, Comic.library_id == Library.id)
                          .where(condition, Comic.trashed.is_(False), Library.is_dump.is_(False))).all()

    selected = rows(Comic.id.in_(body.comic_ids))
    files = {r.id: r for r in selected}
    parents, groups, moving = set(), set(), set()
    for r in selected:
        main = r.book_id or r.id
        if body.action == "trash" and not r.book_id:
            groups.add(r.id)
        elif body.action == "dump" and r.kind in ("book", "magazine"):
            groups.add(main)
        elif body.action == "edit":
            if body.book_type is not None and r.kind == "book":
                parents.add(main)
            if body.format == "book" and r.kind in ("comic", "manga") and r.format != "book":
                moving.add(main)
                groups.add(main)
    if parents or groups:
        for r in rows(Comic.id.in_(parents | groups) | (Comic.book_id.in_(groups) & Comic.missing.is_(False))):
            files[r.id] = r

    def effect(r):
        if r.missing:
            return "missing"
        if r.mode == LIBRARY_IN_PLACE:
            return {"trash": "hide", "edit": "database", "dump": "skip"}[body.action]
        return "books" if (r.book_id or r.id) in moving else body.action

    return {"files": [{"id": r.id, "path": r.path, "size": r.file_size, "effect": effect(r)}
                      for r in sorted(files.values(), key=lambda row: row.path.casefold())],
            "unavailable": len(set(body.comic_ids)) - len(selected)}


@router.post("/bulk")
def bulk_edit(body: BulkEdit, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Edits several comics at once with the same rules as the single editor: edited fields are locked. The
    format "book" files comics of Comics and Manga in the Books library (0.28; files move: DUMP_LOCK with user
    priority first, like the editor's library change)."""
    if body.format != "book":
        return _bulk_edit(body, db, user, [])
    with _files_or_409():  # 0.46
        if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
            raise HTTPException(409, locks.DUMP_BUSY)
        moves: list = []
        try:
            with audit.actor(getattr(user, "username", None) or "system"):
                return _bulk_edit(body, db, user, moves)
        except BaseException:
            db.rollback()
            for original, moved_to, before in reversed(moves):
                safe_move.move_back(original, moved_to, before)
            raise
        finally:
            locks.DUMP_LOCK.release()


def _bulk_edit(body: BulkEdit, db: Session, user: User, moves: list):
    from ..services.language import normalize
    from ..services.organizer import books_library, check_format_for_library, fit_comic_format, move_book_to_books
    from ..services.tag_merge import add_tag, aliases

    table, applied = aliases(db), []
    data = body.model_dump(exclude_unset=True)
    ids = data.pop("comic_ids")
    if "format" in data and data["format"] not in EDITABLE_FORMATS:
        raise HTTPException(400, "Unknown format")
    if "reading_direction" in data and data["reading_direction"] not in ("ltr", "rtl"):
        raise HTTPException(400, "Direction must be ltr or rtl")
    if "series_name" in data and not (data["series_name"] or "").strip():
        raise HTTPException(400, "Series cannot be empty")
    if "book_type" in data:
        from ..services import book_types

        if data["book_type"] and book_types.pick(book_types.type_list(db), data["book_type"]) is None:
            raise HTTPException(400, "Not a book type of the list (Admin → Libraries → Book types)")
    add = [t.strip() for t in data.get("add_tags") or [] if t.strip()]
    remove = {t.strip().lower() for t in data.get("remove_tags") or [] if t.strip()}
    comics = [c for c in db.scalars(select(Comic).where(Comic.id.in_(ids))) if not c.trashed and not c.library.is_dump]
    placed = _placed(comics)
    to_books = [c for c in comics if data.get("format") == "book" and c.library.kind in ("comic", "manga")
                and c.format != "book"]
    if to_books and books_library(db) is None:
        raise HTTPException(400, "There is no Books library switched on")
    for comic in comics:  # every comic's library must hold the format, before anything changes
        if comic not in to_books:
            try:
                check_format_for_library(comic.library, data.get("format"), comic.format)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
    for comic in comics:
        for field in ("series_name", "publisher_name", "year", "format", "reading_direction"):
            if field in data:
                value = data[field]
                if isinstance(value, str):
                    value = value.strip() or None
                setattr(comic, field, value)
                lock(comic, field)
        if "language" in data:
            comic.language = normalize(data["language"])
            comic.language_source = "manual" if comic.language else None
            lock(comic, "language")
        if remove:
            comic.tags = [t for t in comic.tags if not (t.kind == "tag" and t.name.lower() in remove)]
            lock(comic, "default_tags")
        for name in add:  # 0.38: a merged name adds the kept tag; 1.3: a tag also next to a character of that name
            add_tag(db, comic, "tag", name, table=table, applied=applied, same_kind=True)
        if "book_type" in data and comic.library.kind == "book":  # 0.53: other kinds have no type
            from ..services import book_types

            book = book_types.set_by_owner(db, comic, data["book_type"])
            if book is not comic and book not in comics:
                comics.append(book)
        if comic not in to_books:  # those go to Books below, as books
            fit_comic_format(comic, comic.library)  # a format the library holds
        settle_collected(comic, comic.library)
        _assign_picked(db, comic, data)
    moved: set[int] = set()
    for comic in to_books:  # "book" in Comics/Manga: the whole book (formats, attachments) goes to Books
        if comic.id in moved or comic.library.kind == "book":
            continue
        try:
            moves.extend(move_book_to_books(db, comic))
        except ValueError as exc:
            raise HTTPException(400, f"{comic.file_name}: {exc}") from None
        except OSError as exc:
            raise HTTPException(400, f"Cannot move the file: {exc}") from None
        moved.update(c.id for c in comics if c.library.kind == "book")
    db.flush()
    cleanup_empty_series(db)
    moved_to_books = len(moves)
    if moves:  # files moved: the rows and the sidecars go with them or not at all
        for comic in comics:
            save_sidecar(db, comic)
        db.commit()  # a failure up to here: the caller moves the files back
        moves.clear()  # committed: a failure in the follow-ups below never does
    else:
        # 0.32: committed first, the sidecars written after: a sidecar per comic on a sleeping HDD inside the
        # transaction kept the database locked for every other writer while hundreds of comics were edited
        db.commit()
        for comic in comics:
            try:
                save_sidecar(db, comic)
            except OSError as exc:  # the database has the edit; the next write of this comic makes the sidecar
                log.warning("Sidecar of %s not written: %s", comic.path, exc)
    from ..services.variants import follow_all

    follow_all(db, moved=_placed(comics) != placed)  # 0.29: variant covers follow their series
    jobs.queue_comicinfo([c.id for c in comics])
    jobs.link_book_authors()  # 0.56
    return {"updated": len(comics), **({"moved_to_books": moved_to_books} if moved_to_books else {}),
            **({"tag_aliases": applied} if applied else {})}


@router.get("/{comic_id}/file")
def download_file(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The comic file itself (the OPDS catalog offers the same)."""
    from .opds import MIME_BY_EXT

    comic = _get(db, comic_id, user)
    if comic.missing or not Path(comic.path).exists():
        raise HTTPException(404, "The file is missing from disk")
    return FileResponse(comic.path, media_type=MIME_BY_EXT.get(comic.file_ext, "application/octet-stream"),
                        filename=comic.file_name, headers=ASK_AGAIN)


@router.post("/{comic_id}/restore-name")
def restore_name(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Undoes a rename made by the app (template, "(2)" suffix): the file gets back the name it
    arrived with. A rename is never for good."""
    comic = _get(db, comic_id)
    if not comic.original_name:
        raise HTTPException(400, "The file still has the name it arrived with")
    # before the first write (locks.py): an accept or a restore never takes the same name at the same moment;
    # 0.46: nor a job moving files (FILES_LOCK first)
    with _files_or_409():
        return _restore_name(comic_id, comic, db, user)


def _restore_name(comic_id: int, comic, db: Session, user: User):
    if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
        raise HTTPException(409, locks.DUMP_BUSY)
    try:
        db.refresh(comic)
        before = Path(comic.path)
        stamp = safe_move.stamp(before)
        try:
            with audit.actor(user.username):
                after = restore_original_name(db, comic)
        except FileNotFoundError:
            db.rollback()
            raise HTTPException(404, "The file is missing from disk") from None
        except FileExistsError as exc:
            db.rollback()
            raise HTTPException(409, str(exc)) from None
        safe_move.commit_or_move_back(db, [(before, after, stamp)] if after != before else [])
    finally:
        locks.DUMP_LOCK.release()
    return get_comic(comic_id, db, user)


class CoverIn(BaseModel):
    page: int


@router.put("/{comic_id}/cover")
def set_cover(comic_id: PathId, body: CoverIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    comic = _get(db, comic_id)
    if pages.has_no_page_images(comic):
        return _set_ebook_cover(db, comic, body.page)
    if not 0 <= body.page < comic.page_count:
        raise HTTPException(400, "Page not found")
    comic.cover_page = body.page
    lock(comic, "cover_page")
    if comic.cover_source in ("openlibrary", "google"):  # 0.56: the user's page replaces a catalogue's cover
        from ..services.isbn_lookup import drop_online_cover

        drop_online_cover(comic.id)
    comic.cover_source = "file" if comic.cover_source is not None else None
    data, _ext = pages.read_page_direct(comic, body.page, pdf_width=900)
    pages.store_cover(comic, data)
    comic.cover_hash = images.dhash(data)
    try:
        comic.cover_width, comic.cover_height = images.open_image(data).size
    except Exception:  # noqa: BLE001
        pass
    save_sidecar(db, comic)
    db.commit()
    return {"cover_page": comic.cover_page, "cover_url": cover_url(comic)}


def _set_ebook_cover(db: Session, comic: Comic, index: int) -> dict:
    """The user picks one of an EPUB's pictures as its cover (``book_cover_images``): kept as ``cover_page`` = that
    picture's index, locked, so a rescan and a cover rebuild take the same picture."""
    from ..services import book_cover_images

    if not book_cover_images.is_epub(comic):
        raise HTTPException(400, "This e-book has no pictures to choose a cover from")
    try:
        data = book_cover_images.epub_image(comic.path, index)
        size = images.open_image(data).size
    except IndexError:
        raise HTTPException(400, "Picture not found")
    except Exception as exc:  # noqa: BLE001 - not an image, or an unreadable file
        raise HTTPException(400, f"Cannot use this picture: {exc}")
    comic.cover_page = index
    lock(comic, "cover_page")
    if comic.cover_source in ("openlibrary", "google"):  # the user's picture replaces a catalogue's cover
        from ..services.isbn_lookup import drop_online_cover

        drop_online_cover(comic.id)
    comic.cover_source = "file"
    pages.store_cover(comic, data)
    comic.cover_hash = images.dhash(data)
    comic.cover_width, comic.cover_height = size
    save_sidecar(db, comic)
    db.commit()
    return {"cover_page": comic.cover_page, "cover_url": cover_url(comic)}


def _isbn_book(db: Session, comic_id: int) -> Comic:
    comic = _get(db, comic_id)
    in_books = comic.library is not None and (comic.library.kind == "book"
                                              or (comic.library.is_dump and comic.format == "book"))
    if not in_books or comic.book_id is not None or comic.format == "attachment":
        raise HTTPException(400, "Only a book (its own row in Books or the Dump) is looked up by ISBN")
    return comic


@router.post("/{comic_id}/isbn-lookup")
def isbn_lookup_now(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.56: the user's "Fetch by ISBN": one ``isbn_lookup`` job for this book (tier 2), asking the catalogues
    again (``fresh``); fills only empty, unlocked fields like the background pass. Also a library comic
    or manga volume with an ISBN, and a magazine issue with an ISSN (the National Library)."""
    from ..services.isbn_lookup import item_kind

    comic = _get(db, comic_id)
    kind = item_kind(comic) if comic.library is not None and not comic.library.is_dump else None
    if kind == "magazine":
        if not comic.issn:
            raise HTTPException(400, "No ISSN was found in this magazine's file")
    elif kind == "comic":
        if not comic.isbn or comic.file_role == "attachment":
            raise HTTPException(400, "The comic needs an ISBN first (Edit -> ISBN)")
    else:
        comic = _isbn_book(db, comic_id)
        if not comic.isbn:  # a Dump book too (its proposal is refreshed after the fill)
            raise HTTPException(400, "The book needs an ISBN first (Edit -> ISBN)")
    job_id = jobs.enqueue("isbn_lookup", {"comic_ids": [comic.id], "fresh": True}, by_owner=True, dedupe=False)
    return {"job_id": job_id}


@router.post("/{comic_id}/cover/file")
def cover_from_file(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.56: "Use the file's cover": a catalogue's cover goes, the file's own (or the placeholder) comes back and the
    choice is the user's ("cover_page" locked: no lookup replaces it again)."""
    from ..services.books import is_page_archive, placeholder_cover, read_book
    from ..services.isbn_lookup import drop_online_cover

    comic = _isbn_book(db, comic_id)
    if comic.cover_source not in ("openlibrary", "google"):
        raise HTTPException(400, "The cover is the file's own already")
    try:
        if comic.file_ext == ".pdf" or is_page_archive(comic):
            data, _ext = pages.read_page_direct(comic, comic.cover_page, pdf_width=900)
        else:
            from ..services.book_cover_images import file_cover

            data = file_cover(comic)  # the picture the user chose from the EPUB, else its own cover
    except Exception as exc:  # noqa: BLE001 - an unreadable file: the placeholder
        log.warning("Cover from the file %s: %s", comic.path, exc)
        data = None
    authors = json.loads(comic.creators_json or "{}").get("author") or []
    drop_online_cover(comic.id)
    comic.cover_source = "file" if data else "placeholder"
    pages.store_cover(comic, data or placeholder_cover(comic.title or comic.file_name, ", ".join(authors) or None))
    lock(comic, "cover_page")
    meta = json.loads(comic.isbn_meta_json or "{}")
    if isinstance(meta.get("fields"), dict) and meta["fields"].pop("cover", None):
        comic.isbn_meta_json = json.dumps(meta, ensure_ascii=False)
    save_sidecar(db, comic)
    db.commit()
    return {"cover_url": cover_url(comic), "cover_source": comic.cover_source}


def _refuse_book_on_comicvine(comic: Comic) -> None:
    """Books never go to ComicVine (0.28): a clear 400 instead of a search."""
    from ..services.library import NO_COMICVINE, comicvine_applies

    if not comicvine_applies(comic):
        raise HTTPException(400, NO_COMICVINE)


@router.post("/{comic_id}/refresh")
def refresh(comic_id: PathId, rematch: bool = False, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    comic = _get(db, comic_id)
    if rematch:
        _refuse_book_on_comicvine(comic)
    job_id = jobs.enqueue("refresh_comic", {"comic_id": comic_id, "rematch": rematch}, by_owner=True)
    return {"job_id": job_id}


@router.post("/{comic_id}/collected")
def detect_collected(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    comic = _get(db, comic_id)
    if comic.format not in COLLECTED_FORMATS:
        raise HTTPException(400, "This is not a TPB or omnibus")
    job_id = jobs.enqueue("collected", {"comic_ids": [comic_id]}, by_owner=True)
    return {"job_id": job_id}


@router.post("/{comic_id}/collected/suggest")
def suggest_collected(comic_id: PathId, source: str = "comicvine", lang: str = "en", provider: str | None = None,
                            db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A proposal of the issues a TPB/omnibus collects (the series coverage editor), read from the ComicVine
    text of its issue (or volume) or asked from the AI. Nothing is saved: the user edits and saves the list."""
    comic = _get(db, comic_id)
    if comic.format not in COLLECTED_FORMATS:
        raise HTTPException(400, "This is not a TPB or omnibus")
    if source == "ai":
        from ..services.ai import AIError, suggest, with_fallback
        from ..settings_store import provider_chain

        try:
            data, _ = with_fallback(provider_chain(db, provider, lang),
                                    lambda s: suggest(s, comic), job="manual:collected", comic_id=comic.id)
            labels = data.get("collected") or []
        except AIError as exc:
            raise HTTPException(400, str(exc))
    else:
        from ..services.collected import from_comicvine

        if not comic.cv_issue_id and not comic.cv_volume_id:
            raise HTTPException(400, "Match this comic on ComicVine first")
        cv = _cv(db)
        try:
            ranges, _ = from_comicvine(cv, comic)  # cached in cv_cache: asking again costs no API call
        except ComicVineError as exc:
            raise HTTPException(400, str(exc))
        labels = [r.label() for r in ranges]
    labels = [str(x).strip() for x in labels if str(x).strip()]
    if not labels:
        raise HTTPException(404, "No collected issues found")
    return {"labels": labels, "source": source}


REPLACE_WAIT = 30.0  # seconds: a file that took minutes to upload is not refused for another job's short work


@router.put("/{comic_id}/replace")
async def replace_upload(comic_id: PathId, name: str, request: Request, mtime: float | None = None,
                         db: Session = Depends(get_db),
                         user: User = Depends(require_admin)):
    """Upload a better version of this comic's file; progress and metadata are kept. Never beside a job moving files
    (``locks.FILES_LOCK``): refused before the upload when one runs, and the swap itself holds the lock, or the new file
    could land in a folder the comic has just left."""
    from ..services.books import BookError
    from ..services.library_disk import LibraryAway
    from ..services.replace import file_state, replace_file
    from ..services.scanner import library_file_ext
    from ..services.upload_guard import UploadGuard, discard, keep_original_date, stream_to_file
    from ..services.write_guard import WriteBlocked

    started = {}

    def start() -> tuple[Comic, Path, UploadGuard]:  # 0.36: database and disk steps in a worker thread
        comic = _get(db, comic_id)
        with locks.files_for_request():
            pass  # free now: the upload itself holds nothing
        started["state"] = file_state(comic)  # 0.45: the swap only if this is still the file after the upload
        ext = library_file_ext(comic.library, os.path.basename(name))  # "x.fb2.zip" stays an FB2 in a Books library
        folder = Path(comic.path).parent
        from ..services.write_guard import guard_write

        guard_write(folder, "replace a file")  # an in-place library: its files are never replaced (WriteBlocked)
        folder.mkdir(parents=True, exist_ok=True)
        # 0.46: one name per request: two uploads to one comic never write into (or discard) each other's file
        temp = folder / f".rc-replace-{comic.id}-{uuid.uuid4().hex[:12]}{ext}"
        return comic, temp, UploadGuard(db, request, folder)  # too big or no room: refused before anything is written

    def finish() -> None:
        db.commit()  # nothing stays open while the lock is waited for
        with locks.files_for_request(REPLACE_WAIT):
            os.replace(part, temp)
            keep_original_date(temp, mtime)  # the new file's own date: the comic's original date from now on
            replace_file(db, comic, temp, expected=started["state"])
            db.commit()

    try:
        comic, temp, guard = await run_in_threadpool(start)
        part = temp.with_name(temp.name + ".part")
        try:
            await stream_to_file(request, part, guard)
            await run_in_threadpool(finish)
        finally:
            await discard(part, temp)
    except (ArchiveError, BookError) as exc:
        await run_in_threadpool(db.rollback)
        raise HTTPException(400, str(exc))
    except locks.FilesBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except (LibraryAway, WriteBlocked):
        raise  # their own plain reason (main.py)
    except OSError as exc:  # a folder that cannot be written to, a full disk: the comic has its old file
        await run_in_threadpool(db.rollback)
        log.warning("Comic %s: the uploaded file could not replace its file: %s", comic_id, exc)
        raise HTTPException(400, f"Cannot replace the file: {exc.strerror or exc}") from None
    return await run_in_threadpool(get_comic, comic.id, db, user)


@router.post("/{comic_id}/comicinfo")
def write_comicinfo(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services.comicinfo_writer import WRITABLE, is_comic_archive

    comic = _get(db, comic_id)
    if not is_comic_archive(comic):
        raise HTTPException(400, "ComicInfo.xml is written into comic archives only, not e-books or their files")
    if comic.file_ext not in WRITABLE:
        raise HTTPException(400, "ComicInfo.xml can only be written into CBZ files (CBR/CB7 are converted)")
    return {"job_id": jobs.enqueue("write_comicinfo", {"comic_ids": [comic.id], "convert": True}, dedupe=False,
                                   by_owner=True)}


def _suggested_format(comic: Comic, fmt: str | None, library: Library | None = None) -> str | None:
    """An AI's format only when the comic's library holds it (0.28: only "book" in Books and Artbooks), never a
    story arc (only the file name or the user makes one), and never over a story arc."""
    from ..models import FMT_STORY_ARC, formats_for_kind

    if not fmt or fmt == FMT_STORY_ARC or comic.format == FMT_STORY_ARC:
        return None
    library = library if library is not None else comic.library
    if library is not None and not library.is_dump and fmt not in formats_for_kind(library.kind):
        return None
    return fmt


@router.post("/{comic_id}/ai-suggest")
def ai_suggest(comic_id: PathId, lang: str = "en", db: Session = Depends(get_db),
                     user: User = Depends(require_admin), provider: str | None = None):
    """Asks an AI provider (?provider=<id>; left out or "auto": the priority order, the next provider when one
    is unavailable) for missing metadata. Nothing is saved — the UI shows a field-by-field comparison and the
    user picks what to apply."""
    from ..services.ai import AIError, DEFAULT_MODELS, suggest, with_fallback
    from ..settings_store import provider_chain

    comic = _get(db, comic_id)
    try:
        from ..services.description_language import for_comic

        suggestion, settings = with_fallback(provider_chain(db, provider, lang),
                                             lambda s: suggest(for_comic(db, s, comic), comic), job="manual:suggest",
                                             comic_id=comic.id)
    except AIError as exc:
        raise HTTPException(400, str(exc))
    if isinstance(suggestion, dict) and isinstance(suggestion.get("tags"), list):
        from ..services.tags import ignored_keys, is_ignored

        ignored = ignored_keys(db)  # tags deleted on the Tags page are not proposed again
        suggestion["tags"] = [t for t in suggestion["tags"] if not (isinstance(t, str) and is_ignored(t, ignored))]
        from ..services.tag_merge import alias_of, aliases

        table = aliases(db)  # 0.38: a merged name is proposed as the kept tag
        suggestion["tags"] = list(dict.fromkeys(alias_of(table, t) or t if isinstance(t, str) else t
                                                for t in suggestion["tags"]))
    if isinstance(suggestion, dict) and "book_type" in suggestion:  # 0.53: only a name of the admin's list
        from ..services.book_types import pick, type_list

        suggestion["book_type"] = pick(type_list(db), suggestion.get("book_type"))
    if isinstance(suggestion, dict) and "isbn" in suggestion:
        from ..services.isbn import accept_ai

        # 0.31: an ISBN only when it is one the app found in the file (checksum + evidence), never a made-up one
        suggestion["isbn"] = accept_ai(comic, suggestion["isbn"])
    if isinstance(suggestion, dict) and suggestion.get("format"):
        target = comic.library
        if target is not None and target.is_dump:  # a Dump file: the library its proposal goes to
            from ..models import OrganizeItem

            item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
            target = db.get(Library, item.library_id) if item is not None and item.library_id else None
        suggestion["format"] = _suggested_format(comic, suggestion["format"], target)
    kind = settings["ai_provider"]
    return {"suggestion": suggestion, "provider": kind, "label": settings["_provider_label"],
            "model": settings.get("ai_model") or DEFAULT_MODELS.get(kind)}


@router.post("/{comic_id}/describe")
def describe_comic(comic_id: PathId, source: str = "comicvine", lang: str = "en", db: Session = Depends(get_db),
                         user: User = Depends(require_admin), provider: str | None = None):
    """A description proposal for this comic from ComicVine or the AI. Nothing is saved: the UI shows it
    for approval and saves it as an ordinary edit."""
    comic = _get(db, comic_id)
    if source != "ai":
        _refuse_book_on_comicvine(comic)
    if source == "ai":
        from ..services.ai import AIError, comic_cover, comic_describe_context, describe, last_web, with_fallback
        from ..settings_store import provider_chain

        try:
            context = comic_describe_context(comic)
            last_web()
            from ..services.description_language import for_comic

            text, _ = with_fallback(provider_chain(db, provider, lang),
                                    lambda s: describe(for_comic(db, s, comic), context,
                                                       "this comic (one issue or one collected edition)", comic_cover(s, comic)),
                                    job="manual:describe", comic_id=comic.id)
            web = last_web()
        except AIError as exc:
            raise HTTPException(400, str(exc))
        if not text:
            raise HTTPException(404, "The AI does not know this comic well enough to describe it")
        return {"text": text, "source": "ai"} | ({"web": web} if web else {})
    if source != "comicvine":
        raise HTTPException(400, "Unknown source")
    if not comic.cv_issue_id and not comic.cv_volume_id:
        raise HTTPException(400, "This comic is not linked to ComicVine yet: match it first")
    cv = _cv(db)

    def fetch():
        if comic.cv_issue_id:
            issue = cv.issue(comic.cv_issue_id)
            text = metadata_from_issue(issue, None).summary
            if text:
                return text, "comicvine"
        from ..services.comicvine import series_summary
        return series_summary(cv.volume(comic.cv_volume_id)) if comic.cv_volume_id else None, "comicvine-series"

    try:
        text, origin = fetch()
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))
    if not text:
        raise HTTPException(404, "ComicVine has no description for this comic")
    return {"text": text, "source": origin}


class BulkTrashIn(BaseModel):
    comic_ids: IdList
    with_files: bool = True  # a book goes with its other formats and attachments, like the single button


@router.post("/trash")
def trash_selected(body: BulkTrashIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.43: "Move to trash" of the selection bar: each comic exactly as ``POST /comics/{id}/trash`` does it
    (services/bulk_trash.py); gone or already trashed ones are skipped with the reason. A few at once
    ({trashed, queued, skipped, series_ids}); more than bulk_trash.INLINE_MAX run as the ``trash_comics`` job
    ({job_id, queued_files}: a file-changing job, first in the queue)."""
    from ..services import bulk_trash

    ids = list(dict.fromkeys(int(i) for i in body.comic_ids))
    if not ids:
        raise HTTPException(400, "Nothing selected")
    if len(ids) > bulk_trash.INLINE_MAX:
        # 0.46: ids the database does not know never reach a job (the list is capped by IdList); a few at
        # once still report each unknown one as skipped
        known = set(db.scalars(select(Comic.id).where(Comic.id.in_(ids))))
        if not known:
            raise HTTPException(404, "Comic not found")
        ids = [i for i in ids if i in known]
    if len(ids) > bulk_trash.INLINE_MAX:
        job_id = jobs.enqueue("trash_comics", {"comic_ids": ids, "with_files": body.with_files, "by": user.username},
                              dedupe=False, by_owner=True)
        return {"job_id": job_id, "queued_files": len(ids)}
    return bulk_trash.trash_many(db, ids, with_files=body.with_files, by=user.username)


class BackToDumpIn(BaseModel):
    comic_ids: IdList


@router.post("/back-to-dump", status_code=202)
def back_to_dump(body: BackToDumpIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Back to the Dump" of the item page and of the selection bar (services/back_to_dump.py): each item (a book
    with its formats, versions and attachments) is checked now and the ``back_to_dump`` job moves the ones that may
    go ({job_id, queued, skipped: [{comic_id, reason}]}). Nothing may go: the reason (one item) or 400 with the
    reasons."""
    from ..services import back_to_dump as btd

    ids = list(dict.fromkeys(int(i) for i in body.comic_ids))
    if not ids:
        raise HTTPException(400, "Nothing selected")
    ok: list[int] = []
    skipped: list[dict] = []
    seen: set[int] = set()
    named = btd.job_named(db)
    for cid in ids:
        comic = db.get(Comic, cid)
        # the disk only for one item (its message at once); a selection answers from the database, the job checks
        why = btd.refusal(db, comic, named=named, disk=len(ids) == 1)
        if why is not None:
            skipped.append({"comic_id": cid, "reason": why[1], "status": why[0]})
            continue
        main = btd.group(db, comic)[0]
        if main.id in seen:
            continue  # a book picked twice (its file and one of its formats): it goes once
        seen.add(main.id)
        ok.append(main.id)
    db.commit()
    if not ok:
        if len(skipped) == 1:
            raise HTTPException(skipped[0]["status"], skipped[0]["reason"])
        raise HTTPException(400, "; ".join(sorted({s["reason"] for s in skipped})))
    job_id = btd.queue(ok, by=user.username)
    return {"job_id": job_id, "queued": len(ok), "skipped": [{k: s[k] for k in ("comic_id", "reason")}
                                                              for s in skipped]}


@router.post("/{comic_id}/trash")
def trash(comic_id: PathId, with_files: bool = False, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """with_files: a book goes to the trash with its other formats and attachments (each its own trash item).
    A Dump file goes through the user's Dump queue (services/dump_actions.py): 202 while a job holds the Dump.
    One path with the selection's "Move to trash" (services/bulk_trash.trash_comic)."""
    from ..services.bulk_trash import QueueInstead, TrashRefused, queue_job, trash_comic

    comic = _get(db, comic_id)
    series_id = comic.series_id
    try:
        out = trash_comic(db, comic, with_files=with_files, by=user.username)
    except QueueInstead:  # 0.45: a job is moving files (a tidy-up): the trash runs as a job right after it
        job_id = queue_job([comic_id], with_files=with_files, by=user.username)
        return JSONResponse({"ok": True, "queued": True, "job_id": job_id, "with_files": 0}, status_code=202)
    except TrashRefused as exc:
        raise HTTPException(exc.status, str(exc)) from None
    if out["queued"]:
        return JSONResponse({"ok": True, "queued": True, "with_files": out["with_files"]}, status_code=202)
    # 0.46: the comic was its series' last one (the series is gone): the page goes to the library, not to a 404
    gone = bool(series_id) and db.get(Series, series_id) is None
    return {"ok": True, "trash_id": out["trash_id"], "with_files": out["with_files"], "series_gone": gone}


# --- ComicVine manual matching --------------------------------------------------------

class MatchIn(BaseModel):
    issue_id: DbId | None = None
    volume_id: DbId | None = None


def _cv(db: Session) -> ComicVine:
    """The user's own ComicVine action (match dialog, editor fields, describe, coverage proposal): a manual client,
    not stopped by "Use ComicVine automatically" off (0.46)."""
    try:
        return ComicVine(get_setting(db, "comicvine_api_key"), manual=True)
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))


@router.get("/{comic_id}/comicvine-fields")
def comicvine_fields(comic_id: PathId, issue_id: int | None = None, volume_id: int | None = None,
                           db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """ComicVine values for single fields of the editor, applied nothing: the user copies the ones they
    want into the form and saves. Defaults to the issue / volume the comic is linked to."""
    comic = _get(db, comic_id)
    _refuse_book_on_comicvine(comic)
    issue_id = issue_id or (None if volume_id else comic.cv_issue_id)
    volume_id = volume_id or comic.cv_volume_id
    if not issue_id and not volume_id:
        raise HTTPException(400, "This comic is not linked to ComicVine yet")
    cv = _cv(db)

    def fetch():
        if issue_id:
            issue = cv.issue(issue_id)
            vol_id = (issue.get("volume") or {}).get("id")
            return metadata_from_issue(issue, cv.volume(vol_id) if vol_id else None)
        return metadata_from_volume(cv.volume(volume_id))

    try:
        meta = fetch()  # cached in cv_cache: repeated looks cost no API calls
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))
    return {
        "issue_id": meta.cv_issue_id, "volume_id": meta.cv_volume_id, "url": meta.cv_url,
        "series_name": clean_cv_series(meta.series), "number": meta.number, "title": meta.title, "year": meta.year,
        "month": meta.month, "publisher_name": meta.publisher, "summary": meta.summary,
        "description": meta.description,
    }


@router.post("/{comic_id}/match")
def match(comic_id: PathId, body: MatchIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    comic = _get(db, comic_id)
    _refuse_book_on_comicvine(comic)
    cv = _cv(db)
    placed = _placed([comic])

    def fetch():
        if body.issue_id:
            issue = cv.issue(body.issue_id)
            vol_id = (issue.get("volume") or {}).get("id")
            return metadata_from_issue(issue, cv.volume(vol_id) if vol_id else None)
        if body.volume_id:
            return metadata_from_volume(cv.volume(body.volume_id))
        raise ComicVineError("Provide issue_id or volume_id")

    try:
        meta = fetch()
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))
    db.commit()  # never wait for the lock with a write open (locks.py)
    in_dump = comic.library.is_dump
    if in_dump and not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):  # an accept may be moving it
        raise HTTPException(409, locks.DUMP_BUSY)
    try:
        if not jobs._fresh(db, comic) or comic.trashed:  # ComicVine takes a while: what was saved meanwhile counts
            raise HTTPException(404, "Comic not found")
        _apply_match(db, comic, meta)
    finally:
        if in_dump:
            locks.DUMP_LOCK.release()
    if not comic.library.is_dump:
        from ..services.variants import follow_all

        # 0.29: variant covers follow their series when its folder changed (another library)
        follow_all(db, moved=_placed([comic]) != placed)
    jobs.queue_comicinfo([comic.id])
    return get_comic(comic.id, db, user)


def _apply_match(db: Session, comic: Comic, meta) -> None:
    """A manual match is the user's choice: it applies in full (no "cv_overwrite" consent needed) and wins over earlier
    manual edits of the matched fields, those typed on its Dump card too."""
    comic.locked_fields_json = json.dumps(
        [f for f in json.loads(comic.locked_fields_json or "[]")
         if f not in ("series_name", "number", "title", "year", "month", "publisher_name", "summary")]
    )
    apply_cv(db, comic, meta, comic.library)
    comic.meta_checked_at = utcnow()
    db.flush()
    cleanup_empty_series(db)
    save_sidecar(db, comic)
    if comic.library.is_dump:
        from ..services.organizer import follow_match

        follow_match(db, comic, meta)
        propose(db, comic)
    db.commit()
