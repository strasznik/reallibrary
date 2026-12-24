"""What the user is reading now, for a home display (Home Assistant, an e-paper screen, a small dashboard).

* ``GET /api/now-reading`` - the most recently read comic or book (``current``, also when just finished) and the
  ones in progress (``reading``), most recent first: title, page / page count, percent, last read time, series
  progress and cover addresses.
* ``GET /api/now-reading/cover`` - the cover of ``current`` (a fixed address for a camera/image entity);
  ``/cover/{comic_id}`` - any comic's cover. ``width`` (32-480), ``gray=1`` (e-paper), ``format=jpeg|png``.

Authenticated with a device key (Account -> reading apps, the same keys as OPDS): ``?key=``, the header
``X-Api-Key`` or ``Authorization: Bearer <key>`` (HTTP Basic with the key as the password and a logged-in browser
work too). Read only. Database and stored cover thumbnails only: polling every minute never wakes the library
disks.
"""

import io
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_config
from .common import PathId
from ..db import get_db
from ..models import Comic, ReadProgress, User
from ..security import current_user_optional
from ..services import pages
from ..services.library import disabled_library_ids, hidden_library_ids
from . import opds

router = APIRouter(prefix="/api/now-reading", tags=["now-reading"])

MAX_ITEMS = 20


def device_user(request: Request, key: str | None = None, db: Session = Depends(get_db),
                session_user: User | None = Depends(current_user_optional)) -> User:
    header = request.headers.get("authorization", "")
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else None
    # else HTTP Basic with the key, or a browser session; else 401
    return opds.device_user(request, db, session_user, [key, request.headers.get("x-api-key"), bearer])


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") + "Z" if value else None


def _visible(user: User):
    """No switched-off library, and the Dump only for an administrator, who reads there before accepting an item."""
    closed = disabled_library_ids() if user.is_admin else hidden_library_ids()
    return (Comic.missing.is_(False), Comic.trashed.is_(False), Comic.library_id.not_in(closed))


def _series_progress(db: Session, user: User, comic: Comic) -> dict | None:
    if not comic.series_id:
        return None
    ids = select(Comic.id).where(Comic.series_id == comic.series_id, Comic.book_id.is_(None), *_visible(user))
    total = db.scalar(select(func.count()).select_from(ids.subquery())) or 0
    read = db.scalar(select(func.count()).select_from(ReadProgress).where(
        ReadProgress.user_id == user.id, ReadProgress.completed.is_(True), ReadProgress.comic_id.in_(ids))) or 0
    return {"read": read, "total": total}


def _item(db: Session, request: Request, user: User, comic: Comic, p: ReadProgress, key: str | None) -> dict:
    # another format of a book (book_files.py) is shown as the book it belongs to
    shown = db.get(Comic, comic.book_id) if comic.book_id else comic
    shown = shown or comic
    pages_total = max(comic.page_count, 0)
    page = min(p.page + 1, pages_total) if pages_total else 0
    percent = 100 if p.completed else (round(100 * page / pages_total) if pages_total > 1 else 0)
    cover = f"{str(request.base_url).rstrip('/')}/api/now-reading/cover/{comic.id}"
    if key:  # only when the caller put the key in the address itself: a header key never ends up in a URL
        cover += f"?key={key}"
    return {
        "id": comic.id,
        "title": opds._comic_title(shown),
        "series": shown.series.name if shown.series else shown.series_name,
        "number": shown.number,
        "issue_title": shown.title,
        "format": comic.format,
        "file_type": comic.file_ext.lstrip(".").upper(),
        "library": comic.library.name if comic.library else None,
        "kind": comic.library.kind if comic.library else None,
        "page": page,
        "page_count": pages_total,
        "percent": percent,
        "completed": bool(p.completed),
        "last_read_at": _iso(p.updated_at),
        "series_progress": _series_progress(db, user, shown),
        "cover_url": cover,
        "web_url": f"{str(request.base_url).rstrip('/')}/comic/{shown.id}",
    }


def _recent(db: Session, user: User, limit: int, *, in_progress: bool) -> list[tuple[Comic, ReadProgress]]:
    q = (select(Comic, ReadProgress).join(ReadProgress, ReadProgress.comic_id == Comic.id)
         .where(ReadProgress.user_id == user.id, *_visible(user)))
    if in_progress:
        q = q.where(ReadProgress.completed.is_(False))
    return list(db.execute(q.order_by(ReadProgress.updated_at.desc(), Comic.id.desc()).limit(limit)).all())


@router.get("")
def now_reading(request: Request, limit: int = 5, key: str | None = None, db: Session = Depends(get_db),
                user: User = Depends(device_user)):
    """``current``: the comic or book read most recently (``completed`` tells whether it was finished);
    ``reading``: the ones still in progress, most recent first (``limit``, at most 20)."""
    limit = max(1, min(limit, MAX_ITEMS))
    latest = _recent(db, user, 1, in_progress=False)
    reading = _recent(db, user, limit, in_progress=True)
    return {
        "user": user.username,
        "current": _item(db, request, user, *latest[0], key) if latest else None,
        "reading": [_item(db, request, user, c, p, key) for c, p in reading],
    }


def _stored_cover(comic: Comic) -> bytes:
    """The stored cover thumbnail only: the library file is never opened (no disk wakes up for a display)."""
    path = pages.cover_path(comic)
    for candidate in (path, get_config().cache_dir / "covers" / path.name):
        if candidate.exists():
            return candidate.read_bytes()
    raise HTTPException(404, "No stored cover for this comic yet")


def _cover_response(comic: Comic, width: int | None, gray: bool, fmt: str) -> Response:
    fmt = fmt.lower()
    if fmt not in ("jpeg", "jpg", "png"):
        raise HTTPException(400, "format is jpeg or png")
    try:
        img = Image.open(io.BytesIO(_stored_cover(comic)))
        img.load()
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - a broken thumbnail: no cover, not a 500
        raise HTTPException(404, "No stored cover for this comic yet") from None
    img = img.convert("L" if gray else "RGB")
    if width:
        width = max(32, min(width, 480))  # the stored thumbnail is 480 px wide: no upscaling past it
        if img.width != width:
            img = img.resize((width, max(1, round(img.height * width / img.width))), Image.LANCZOS)
    buf = io.BytesIO()
    if fmt == "png":
        img.save(buf, "PNG", optimize=True)
        media = "image/png"
    else:
        img.save(buf, "JPEG", quality=85)
        media = "image/jpeg"
    return Response(buf.getvalue(), media_type=media, headers={"Cache-Control": "private, max-age=300"})


def _visible_comic(db: Session, comic_id: int, user: User) -> Comic:
    comic = db.scalar(select(Comic).where(Comic.id == comic_id, *_visible(user)))
    if comic is None:
        raise HTTPException(404, "Comic not found")
    return comic


@router.get("/cover")
def current_cover(width: int | None = None, gray: bool = False, format: str = "jpeg", key: str | None = None,
                  db: Session = Depends(get_db), user: User = Depends(device_user)):
    """The cover of what is read now: one fixed address for a camera or image entity."""
    latest = _recent(db, user, 1, in_progress=False)
    if not latest:
        raise HTTPException(404, "Nothing read yet")
    return _cover_response(latest[0][0], width, gray, format)


@router.get("/cover/{comic_id}")
def comic_cover(comic_id: PathId, width: int | None = None, gray: bool = False, format: str = "jpeg",
                key: str | None = None, db: Session = Depends(get_db), user: User = Depends(device_user)):
    return _cover_response(_visible_comic(db, comic_id, user), width, gray, format)
