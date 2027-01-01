"""The KOReader sync API (KOSync) for e-paper readers, e.g. CrossPoint on an Xteink X4, KOReader.

On the device: Sync Server URL ``http://<RealLibrary>/kosync``, username = the RealLibrary user name, password =
a device key (Account -> Reading apps), Document matching = Binary. The device sends the MD5 of the password; the
key's MD5 is stored when the key is made (ApiKey.sync_md5). Accounts are RealLibrary's: /users/create never makes
one. Progress from a device goes to ReadProgress as a percentage (the book shows in "Continue reading", the
browser's reader opens there); when the browser read further, a device gets the browser's percentage back.
"""

import logging
import re
from datetime import UTC, timedelta

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..library_access import bind_user
from ..db import get_db, saved_at_once
from ..models import ApiKey, Comic, KoSyncProgress, ReadProgress, User, utcnow
from ..security import accounts
from ..services.kosync import find_comic, queue_if_due
from .opds import TOO_MANY_WRONG, reading_app_key

log = logging.getLogger(__name__)

router = APIRouter(prefix="/kosync", tags=["kosync"])

KO_JSON = "application/vnd.koreader.v1+json"
DONE = 0.995  # read to here: the book counts as read


def _json(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, media_type=KO_JSON)


class KoError(Exception):
    """0.70: an error in the stock kosync shape ``{"code", "message"}`` (crosspoint-sync docs/API.md: 401/2001 bad
    auth, 403/2003 invalid body, 403/2004 bad document, 429/2001 rate limited); ``main`` answers it."""

    def __init__(self, status: int, code: int, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def ko_error_response(exc: KoError) -> JSONResponse:
    return JSONResponse({"code": exc.code, "message": exc.message}, status_code=exc.status)


UNAUTHORIZED = KoError(401, 2001, "Unauthorized")
DOCUMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def check_document(document: str | None) -> str:
    """The document id as stored: up to 64 of [A-Za-z0-9._-] (403/2004 otherwise), lowercase (KOReader's MD5s are;
    rows before 0.70 were stored lowercase)."""
    document = (document or "").strip()
    if not DOCUMENT_RE.match(document):
        raise KoError(403, 2004, "Missing or malformed document")
    return document.lower()


def _user_name(header: str) -> str:
    """A header arrives read as Latin-1; the reading apps send a name with accented letters as UTF-8."""
    try:
        return header.encode("latin-1").decode()
    except (UnicodeEncodeError, UnicodeDecodeError):
        return header


def sync_user(request: Request, db: Session = Depends(get_db)) -> User:
    """x-auth-user + x-auth-key (MD5 of the password: a device key, or 0.70 a LAN-only password from the home
    network). 0.70: repeated wrong passwords from one address answer 429 for a while (client_ip.throttle); a
    generated key, which nobody guesses, still counts then."""
    from ..services.client_ip import is_lan, throttle

    name = _user_name(request.headers.get("x-auth-user") or "").strip()
    key_md5 = (request.headers.get("x-auth-key") or "").strip().lower()
    blocked = throttle.blocked(request)
    if name and key_md5:
        rows = db.scalars(select(ApiKey).where(ApiKey.sync_md5 == key_md5,
                                               ApiKey.user_id.in_([u.id for u in accounts(db, name)]),
                                               reading_app_key()))  # 1.7: never an AI client's key (api/mcp.py)
        for row in rows:
            if row.lan_only and (blocked or not is_lan(request)):
                continue  # 0.70: a short password works only at home
            now = utcnow()
            if row.last_used_at is None or now - row.last_used_at > timedelta(minutes=15):
                row.last_used_at = now
                db.commit()
            queue_if_due(db)
            return bind_user(db, row.user)
    if blocked:
        raise KoError(429, 2001, TOO_MANY_WRONG)
    if name or key_md5:
        throttle.failed(request)
    raise UNAUTHORIZED


@router.get("/healthcheck")
def healthcheck():
    return _json({"state": "OK"})


@router.post("/users/create")
def create_user(db: Session = Depends(get_db)):
    """Accounts are RealLibrary's: "Sign Up" on a device never makes one (402 = the user exists, sign in)."""
    return _json({"code": 2002, "message": "Use your RealLibrary user name and a device key; then Authenticate"}, 402)


@router.get("/users/auth")
def auth(user: User = Depends(sync_user)):
    return _json({"authorized": "OK"})


@router.put("/syncs/progress")
@saved_at_once
def put_progress(body: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(sync_user)):
    """Stock KOSync, plus (0.70, crosspoint-sync) the optional ``position`` and ``metadata`` objects; one row per
    device (``SyncDeviceProgress``), the newest also as the stock row and the book's reading progress."""
    from ..services import crosspoint

    try:
        item = crosspoint.clean_progress(body, with_timestamp=False)
    except crosspoint.Invalid as exc:
        raise KoError(403, exc.code, str(exc)) from None
    out = crosspoint.store_progress(db, user, item)
    db.commit()
    return _json(out)


def _to_reading(db: Session, user: User, comic: Comic, pct: float, now) -> None:
    """The device's percentage as RealLibrary's reading progress (the browser's reader opens there)."""
    p = db.get(ReadProgress, (user.id, comic.id))
    if p is None:
        p = ReadProgress(user_id=user.id, comic_id=comic.id, page=0)
        db.add(p)
    from ..services import reading_log

    chapters = max(comic.page_count, 1)
    before_page, before_share = (None, None) if p in db.new else (p.page, p.percentage)
    if reading_log.page_based(comic):  # on page n of N the device says n / N: pages count from 0 here
        p.page = max(0, min(chapters, round(pct * chapters)) - 1)
    else:
        p.page = min(chapters - 1, int(pct * chapters)) if pct > 0 else 0
        if pct > 0 and p.page == 0 and chapters > 1:
            p.page = 1 if pct >= 1 / chapters else 0
    # 0.56: the reading log (stats); a page-based file (a PDF) counts pages, an e-book its share
    reading_log.note(db, user.id, comic, before_page=before_page, before_share=before_share, page=p.page, share=pct,
                     at=now)
    p.percentage = pct
    p.location = None  # the browser's position (a CFI) gives way to the percentage
    newly_done = pct >= DONE and not p.completed
    if newly_done:
        p.completed, p.completed_at = True, now
    elif pct < DONE:
        p.completed = False
    p.updated_at = now
    if pct >= DONE:
        reading_log.finish_book(db, user.id, comic, now)
    if newly_done:
        from ..services import queue

        queue.settle(db, user.id)  # a finished item leaves the read-later queue


def _epoch(at) -> int:
    """0.45: stored times are naive UTC; ``timestamp()`` on them would read them as the server's local time."""
    return int(at.replace(tzinfo=UTC).timestamp())


@router.get("/syncs/progress/{document}")
def get_progress(document: str, db: Session = Depends(get_db), user: User = Depends(sync_user)):
    """The newest progress across the user's devices; when the browser read further, the browser's place as a
    percentage. Nothing stored: 200 with ``{}`` (0.70, the stock server's answer; was 204)."""
    from ..services import crosspoint

    document = check_document(document)
    newest = crosspoint.newest_progress(db, user.id, document)
    comic = find_comic(db, document, user.id)
    browser = db.get(ReadProgress, (user.id, comic.id)) if comic is not None else None
    if comic is None:  # a saved article's EPUB: the app's reader's place, as a percentage
        from ..services import articles

        art = articles.find_by_ko_hash(db, document)
        st = articles.state(db, user.id, art.id) if art is not None else None
        if st is not None and (st.percentage is not None or st.read_at is not None) and (
                newest is None or _epoch(st.updated_at) > newest["timestamp"] + 2):
            db.commit()
            return _json({"document": document, "progress": "", "device": "RealLibrary", "device_id": "reallibrary",
                          "percentage": 1.0 if st.read_at else st.percentage, "timestamp": _epoch(st.updated_at)})
    db.commit()  # hashes taken while looking for the book
    # the browser read further than any device: the device gets the browser's place, as a percentage
    if browser is not None and browser.percentage is not None and (
            newest is None or _epoch(browser.updated_at) > newest["timestamp"] + 2):
        pct = 1.0 if browser.completed else browser.percentage
        return _json({"document": document, "progress": "", "percentage": pct, "device": "RealLibrary",
                      "device_id": "reallibrary", "timestamp": _epoch(browser.updated_at)})
    return _json(newest or {})


def devices_for(db: Session, user_id: int, comic_id: int) -> list[dict]:
    """Which device synced this book last (the comic page names it)."""
    rows = db.scalars(select(KoSyncProgress).where(KoSyncProgress.user_id == user_id,
                                                   KoSyncProgress.comic_id == comic_id)
                      .order_by(KoSyncProgress.updated_at.desc()))
    return [{"device": r.device or "e-reader", "percentage": r.percentage,
             "updated_at": r.updated_at.isoformat() + "Z"} for r in rows]

