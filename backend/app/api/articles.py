"""Saved articles API: the list (title, date, site; newest first, read state per user), an article's detail and its
text as safe HTML, its pictures, the saved original (an MHTML copy shown in a sandboxed tab through a signed address,
or downloaded), read / unread and reading progress, the title, delete (through the trash). Saving from an address and
from the bookmarklet, the EPUB, Send to Kindle: further below. Domain logic: services/articles.py."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..db import get_db, saved_at_once
from ..locks import DumpBusy, FilesBusy
from ..models import KIND_ARTICLE, Article, ArticleState, Library, User
from ..security import current_user
from ..services import article_html as ah
from ..services import articles as svc
from ..services import audiobooks as audio_svc
from ..services import reading_places, search_index
from ..services.item_search import id_in
from .common import PathId

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["articles"])

SCOPE = "article"
IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}
SORTS = ("saved", "published")
FILTERS = ("all", "unread", "read")
# the original page: an opaque origin without scripts (``sandbox`` without allow-scripts and allow-same-origin), so
# it never runs code in the app's origin or reads its cookies; its pictures and styles come from its own parts
ORIGINAL_CSP = ("sandbox allow-popups allow-popups-to-escape-sandbox; default-src 'none'; img-src 'self' data:; "
                "style-src 'self' 'unsafe-inline'; font-src 'self' data:; form-action 'none'; base-uri 'none'; "
                "frame-ancestors 'self'")
PICTURE_MIME = {".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
                ".avif": "image/avif", ".svg": "image/svg+xml"}


def _visible(q, user: User):
    q = q.join(Library, Library.id == Article.library_id).where(Library.kind == KIND_ARTICLE)
    return q.where(Library.enabled.is_(True)) if not user.is_admin else q


def _get(db: Session, article_id: int, user: User) -> Article:
    a = db.get(Article, article_id)
    if a is None or a.trashed:
        raise HTTPException(404, svc.NOT_FOUND)
    lib = a.library
    if lib is None or lib.kind != KIND_ARTICLE or (not lib.enabled and not user.is_admin):
        raise HTTPException(404, svc.NOT_FOUND)
    return a


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _item(a: Article, st: ArticleState | None) -> dict:
    return {"id": a.id, "title": a.title, "site": a.site, "url": a.url, "saved_at": _iso(a.saved_at),
            "published_at": _iso(a.published_at), "read": bool(st and st.read_at), "read_at": _iso(st.read_at if st else None),
            "percentage": st.percentage if st else None, "place_at": _iso(st.updated_at if st else None),
            "again": bool(st and reading_places.read_again(bool(st.read_at), st.read_at, st.updated_at)),
            "words": a.word_count, "source": a.source,
            "missing": a.missing, "has_mhtml": a.has_mhtml}


@router.get("/articles")
def list_articles(q: str = Query("", max_length=300), filter: str = "all", sort: str = "saved",
                  offset: int = Query(0, ge=0, le=10**7), limit: int = Query(50, ge=1, le=200),
                  similar: bool = False,
                  db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """The articles, newest first (by the saved date, or the publication date falling back to it); database only.
    ``q``: words of the title, the author or the site (``services/search_index.py``); ``similar``: when nothing has
    them, the ones that resemble it, and the answer says ``"similar": true``."""
    if filter not in FILTERS or sort not in SORTS:
        raise HTTPException(400, "filter: all, unread or read; sort: saved or published")
    base = _visible(select(Article), user).where(Article.trashed.is_(False), Article.missing.is_(False))
    state = ArticleState
    base = base.outerjoin(state, (state.article_id == Article.id) & (state.user_id == user.id))
    if filter == "unread":
        base = base.where(state.read_at.is_(None))
    elif filter == "read":
        base = base.where(state.read_at.is_not(None))
    hits = None
    if q.strip():
        rows = db.execute(base.with_only_columns(Article.id, Article.title, Article.byline, Article.site))
        hits = search_index.among((search_index.Item(id=i, library_id=0, title=title or "", people=(byline or "",),
                                                     other=(site or "",)) for i, title, byline, site in rows),
                                  q, similar=similar)
        base = base.where(id_in(Article.id, hits.items))
    total = db.scalar(select(func.count()).select_from(base.with_only_columns(Article.id).subquery()))
    when = func.coalesce(Article.published_at, Article.saved_at) if sort == "published" else Article.saved_at
    rows = db.execute(base.with_only_columns(Article, state).order_by(when.desc(), Article.id.desc())
                      .offset(offset).limit(limit)).all()
    library = svc.article_library(db)
    return {"items": [_item(a, st) for a, st in rows], "total": total or 0,
            "library_id": library.id if library is not None else None, "fetch": svc.fetch_allowed(db),
            **({"similar": True} if hits is not None and hits.similar and total else {})}


@router.get("/articles/{article_id}")
def get_article(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    a = _get(db, article_id, user)
    st = svc.state(db, user.id, a.id)
    return _item(a, st) | {
        "byline": a.byline, "excerpt": a.excerpt, "language": a.language, "images": a.image_count,
        "images_skipped": a.images_skipped, "original_name": Path(a.original_name).name if a.original_name else None,
        "library_id": a.library_id, "can_change": svc.can_change(user, a), "stamp": a.content_stamp[:16],
        "remote_images": a.remote_images or 0,
        "path": a.path if user.is_admin else None}


@router.get("/articles/{article_id}/content")
def article_content(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The text as safe HTML (reads ``article.md``: only when the article is opened)."""
    a = _get(db, article_id, user)
    try:
        body = svc.body_of(a)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    v = a.content_stamp[:12]
    html = ah.render(body, lambda name: f"/api/articles/{a.id}/images/{quote(name)}?v={v}")
    return {"html": html, "stamp": a.content_stamp[:16]}


@router.get("/articles/{article_id}/images/{name}")
def article_image(article_id: PathId, name: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    a = _get(db, article_id, user)
    try:
        path = svc.image_file(a, name)
    except FileNotFoundError:
        raise HTTPException(404, "Picture not found") from None
    iostats.record("file_read")
    headers = dict(IMMUTABLE) | {"Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'"}
    return FileResponse(path, media_type=PICTURE_MIME.get(path.suffix.lower(), "application/octet-stream"),
                        headers=headers)


class StateIn(BaseModel):
    read: bool | None = None
    percentage: float | None = Field(default=None, ge=0, le=1)
    based_on: reading_places.StartedFrom = None  # the place this page started from (services/reading_places.py)


@router.put("/articles/{article_id}/state")
@saved_at_once
def put_state(article_id: PathId, body: StateIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    a = _get(db, article_id, user)
    st = svc.state(db, user.id, a.id)
    if body.percentage is not None and st is not None and reading_places.moved_elsewhere(st.updated_at, body.based_on):
        return _item(a, st) | reading_places.ELSEWHERE  # read on another device since: the page asks
    if body.percentage is not None:
        svc.set_progress(db, user.id, a, body.percentage)
    if body.read is not None:
        svc.set_read(db, user.id, a, body.read)
    db.commit()
    return _item(a, svc.state(db, user.id, a.id))


class EditIn(BaseModel):
    title: str = Field(min_length=1, max_length=512)


@router.patch("/articles/{article_id}")
def edit_article(article_id: PathId, body: EditIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    a = _get(db, article_id, user)
    if not svc.can_change(user, a):
        raise HTTPException(403, svc.NOT_YOURS)
    try:
        svc.set_title(db, a, body.title)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {"ok": True, "title": a.title}


@router.delete("/articles/{article_id}")
def delete_article(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Into the trash (the folder with its notes; an administrator restores it or deletes it for good); one whose folder
    is gone from the disk is simply removed."""
    from .audiobooks import _locked_files

    a = _get(db, article_id, user)
    if not svc.can_change(user, a):
        raise HTTPException(403, svc.NOT_YOURS)
    try:
        with audit.actor(user.username):
            if not Path(a.path).is_dir():
                svc.forget(db, a)
                return {"ok": True, "trash_id": None}
            item = _locked_files(lambda: svc.trash(db, a))
    except (DumpBusy, FilesBusy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except OSError as exc:
        log.warning("Article %s could not go to the trash: %s", a.id, exc)
        raise HTTPException(400, str(exc)) from None
    return {"ok": True, "trash_id": item.id}


# --- the original ---------------------------------------------------------------------------------------------------

def _disposition(kind: str, name: str) -> str:
    ascii_name = name.encode("ascii", "replace").decode().replace('"', "'")
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


@router.get("/articles/{article_id}/original/download")
def download_original(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    a = _get(db, article_id, user)
    path = svc.original_file(a)
    if path is None:
        raise HTTPException(404, "No saved original")
    iostats.record("file_read")
    name = path.name if path.name != svc.MHTML_NAME else f"{Path(a.path).name}.mhtml"
    return FileResponse(path, media_type="application/octet-stream",
                        headers={"Content-Disposition": _disposition("attachment", name),
                                 "Cache-Control": "private, no-cache"})


@router.post("/articles/{article_id}/original/link")
def original_link(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """A signed address of the saved page (the sandboxed tab sends no cookie)."""
    a = _get(db, article_id, user)
    if not a.has_mhtml or svc.original_file(a) is None:
        raise HTTPException(404, "No saved page")
    token = audio_svc.sign(db, user.id, a.id, days=1, scope=SCOPE)
    return {"url": f"/api/aorig/{token}/{a.id}/page"}


def _signed(db: Session, token: str, article_id: int) -> Article:
    user = audio_svc.verify(db, token, article_id, scope=SCOPE)
    if user is None:
        raise HTTPException(403, "This address has expired; open the original again")
    return _get(db, article_id, user)


@router.get("/aorig/{token}/{article_id}/page")
def original_page(token: str, article_id: PathId, db: Session = Depends(get_db)):
    a = _signed(db, token, article_id)
    try:
        html, _order = svc.original_page(a)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from None
    return Response(html, media_type="text/html; charset=utf-8",
                    headers={"Content-Security-Policy": ORIGINAL_CSP, "Cache-Control": "private, no-cache",
                             "Referrer-Policy": "no-referrer"})


@router.get("/aorig/{token}/{article_id}/part/{n}")
def original_part(token: str, article_id: PathId, n: PathId, db: Session = Depends(get_db)):
    a = _signed(db, token, article_id)
    try:
        _html, order = svc.original_page(a)
        n -= 1  # PathId starts at 1
        if n >= len(order):
            raise FileNotFoundError("No such part")
        ctype, data = svc.original_part(a, order[n])
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from None
    if not (ctype.startswith("image/") or ctype == "text/css" or ctype.startswith("font/")):
        ctype = "application/octet-stream"
    return Response(data, media_type=ctype, headers={"Content-Security-Policy": ORIGINAL_CSP,
                                                     "Cache-Control": "private, max-age=3600"})


# --- saving a page --------------------------------------------------------------------------------------------------

DUPLICATE = "This page is saved already"
MANY_WAITING = "20 of your pages are still waiting to be saved. Try again when some of them are done."
MIN_FREE = 1024 ** 3  # the data folder holds the database too
NO_SPACE = "Not enough free space in the app's data folder to save a page (1 GB always stays free)"
MAX_CAPTURE_CHARS = ah.MAX_HTML_CHARS


class SaveIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    again: bool = False  # saved already: save another copy anyway


class CaptureIn(SaveIn):
    """What the bookmarklet's popup sends: the page as the browser shows it (pages behind a login work too)."""
    title: str | None = Field(default=None, max_length=1000)
    html: str | None = Field(default=None, max_length=MAX_CAPTURE_CHARS)


def _queue_save(db: Session, user: User, body: SaveIn, html: str | None, title: str | None) -> dict:
    from .. import jobs
    from ..config import get_config
    from ..services import net_fetch, upload_guard

    if svc.article_library(db) is None:
        raise HTTPException(400, svc.NO_LIBRARY)
    try:
        net_fetch.check_url(body.url)
    except net_fetch.Refused as exc:
        raise HTTPException(400, str(exc)) from None
    if html is None and not svc.fetch_allowed(db):
        raise HTTPException(400, svc.FETCH_OFF)
    if not body.again and (old := svc.find_by_url(db, body.url)) is not None:
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": DUPLICATE, "existing": old.id, "saved_at": _iso(old.saved_at),
                             "title": old.title}, status_code=409)
    if html is not None and jobs.many_waiting(db, "article_fetch", user.id, having="incoming"):
        raise HTTPException(429, MANY_WAITING)
    if upload_guard.free_bytes(get_config().data_dir) < MIN_FREE:
        raise HTTPException(507, NO_SPACE)
    params: dict = {"url": body.url.strip(), "user_id": user.id}
    if html is not None:
        params |= {"incoming": svc.keep_incoming(html), "bookmarklet": True}
    if title:
        params["title"] = " ".join(title.split())[:500]
    job_id = jobs.enqueue("article_fetch", params, by_owner=True, dedupe=html is None)
    log.info("Article save queued by %s: %s (%s)", user.username, ah.site_of(body.url) or "-",
             "page from the browser" if html is not None else "fetched by the server")
    return {"job_id": job_id}


@router.post("/articles")
def save_article(body: SaveIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Save the page at an address: the server fetches it (and its pictures) in the job ``article_fetch``."""
    return _queue_save(db, user, body, None, None)


@router.post("/articles/capture")
def capture_article(body: CaptureIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The bookmarklet's popup, after the user pressed Save there: the page the browser shows (without it the server
    fetches the address)."""
    html = body.html if body.html and body.html.strip() else None
    return _queue_save(db, user, body, html, body.title)


@router.post("/articles/{article_id}/pictures")
def store_pictures(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """"Store the pictures": the pictures still linked by a web address are fetched into the article."""
    from .. import jobs

    a = _get(db, article_id, user)
    if not svc.can_change(user, a):
        raise HTTPException(403, svc.NOT_YOURS)
    if not svc.fetch_allowed(db):
        raise HTTPException(400, svc.FETCH_OFF)
    return {"job_id": jobs.enqueue("article_fetch", {"article_id": a.id, "user_id": user.id}, by_owner=True)}


# --- e-readers ------------------------------------------------------------------------------------------------------

@router.get("/articles/{article_id}/epub")
def article_epub(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The article as an EPUB (made once per text in the data folder; the same file for OPDS and KOSync)."""
    a = _get(db, article_id, user)
    try:
        path = svc.epub_for(db, a)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    return FileResponse(path, media_type="application/epub+zip",
                        headers={"Content-Disposition": _disposition("attachment", a.epub_name or path.name),
                                 "Cache-Control": "private, no-cache"})


@router.get("/articles/{article_id}/kindle")
def article_kindle_check(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from ..services import send_reader

    a = _get(db, article_id, user)
    return send_reader.article_kindle_check(db, a, user)


@router.post("/articles/{article_id}/kindle")
def article_send_kindle(article_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Send to Kindle: the article's EPUB by e-mail to the user's Kindle address (the job ``send_to_kindle``)."""
    from .. import jobs
    from ..services import send_reader

    a = _get(db, article_id, user)
    check = send_reader.article_kindle_check(db, a, user)
    if not check["ok"]:
        raise HTTPException(400, check["reason"])
    if jobs.many_waiting(db, "send_to_kindle", user.id):
        raise HTTPException(429, send_reader.MANY_WAITING)
    job_id = jobs.enqueue("send_to_kindle", {"article_id": a.id, "user_id": user.id}, by_owner=True, dedupe=False)
    return {"job_id": job_id}
