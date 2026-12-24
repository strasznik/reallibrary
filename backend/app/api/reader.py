"""0.56: send to reader (Kindle by e-mail, a KEPUB for Kobo) and highlights imported from KOReader and Kindle.

Admin: ``/api/admin/smtp`` (the SMTP server; the password is never sent back, ``password_set`` only) and
``/api/admin/smtp/test``. Every user: ``/api/me/reader`` (their Kindle address), the book's
``/api/comics/{id}/send-info``, ``/send/kindle``, ``/convert/kobo``, ``/converted/kobo``, ``/api/reader/jobs/{id}``
(their own send/convert job with its message: ``/jobs/{id}`` hides messages from other users) and
``/api/highlights`` (their own highlights only)."""

import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import jobs
from ..db import get_db
from ..models import Comic, Job, User
from ..security import current_user, require_admin
from ..services import highlight_parsers, highlights, send_reader
from .common import DbId, PathId, readable_by_all

router = APIRouter(prefix="/api", tags=["reader"])

READER_JOBS = ("send_to_kindle", "convert_book")


def _book(db: Session, comic_id: int, user: User) -> Comic:
    comic = db.get(Comic, comic_id)
    if comic is None or comic.trashed or (not user.is_admin and not readable_by_all(comic)):
        raise HTTPException(404, "Comic not found")
    if comic.library is None or comic.library.is_dump or not send_reader.is_book(comic):
        raise HTTPException(400, "Only books of a Books library can be sent to a reader")
    if comic.missing:
        raise HTTPException(404, "The file is missing from disk")
    return comic


# --- admin: SMTP ------------------------------------------------------------------------------------------------------

@router.get("/admin/smtp")
def get_smtp(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return send_reader.public_smtp(db)


@router.put("/admin/smtp")
def put_smtp(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    try:
        return send_reader.save_smtp(db, body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


class TestMail(BaseModel):
    to: str = Field(max_length=254)


@router.post("/admin/smtp/test")
def test_smtp(body: TestMail, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    try:
        send_reader.send_test(db, body.to)
    except send_reader.SendError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"ok": True}


# --- the user's own settings ------------------------------------------------------------------------------------------

def _me(db: Session, user: User) -> dict:
    cfg = send_reader.smtp_settings(db)
    return {"kindle_email": send_reader.kindle_address(db, user.id), "smtp_configured": send_reader.configured(cfg),
            "from_addr": cfg.get("from_addr") or "", "max_mb": cfg.get("max_mb"), "tools": send_reader.tools()}


@router.get("/me/reader")
def get_me_reader(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return _me(db, user)


class MeReader(BaseModel):
    kindle_email: str = Field(default="", max_length=254)


@router.put("/me/reader")
def put_me_reader(body: MeReader, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        send_reader.set_kindle_address(db, user.id, body.kindle_email)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return _me(db, user)


# --- a book -----------------------------------------------------------------------------------------------------------

@router.get("/comics/{comic_id}/send-info")
def send_info(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comic = _book(db, comic_id, user)
    return {"kindle": send_reader.kindle_check(db, comic, user), "kobo": send_reader.kobo_check(db, comic),
            "highlights": highlights.count_for(db, user.id, comic.book_id or comic.id)}


@router.post("/comics/{comic_id}/send/kindle")
def send_kindle(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comic = _book(db, comic_id, user)
    check = send_reader.kindle_check(db, comic, user)
    if not check["ok"]:
        raise HTTPException(413 if check.get("too_big") else 409, check["reason"])
    if jobs.many_waiting(db, "send_to_kindle", user.id):
        raise HTTPException(429, send_reader.MANY_WAITING)
    job_id = jobs.enqueue("send_to_kindle", {"comic_id": comic.id, "user_id": user.id, "by": user.username},
                          by_owner=True)
    return {"job_id": job_id}


@router.post("/comics/{comic_id}/convert/kobo")
def convert_kobo(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    comic = _book(db, comic_id, user)
    check = send_reader.kobo_check(db, comic)
    if not check["ok"]:
        raise HTTPException(409, check["reason"])
    if check["ready"]:
        return {"ready": True}
    job_id = jobs.enqueue("convert_book", {"comic_id": check["file_id"], "user_id": user.id}, by_owner=True)
    return {"job_id": job_id}


@router.get("/comics/{comic_id}/converted/kobo")
def converted_kobo(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The book for a Kobo: the cached KEPUB, or the file as it is when nothing needs converting."""
    comic = _book(db, comic_id, user)
    plan = send_reader.plan_kobo(db, comic)
    if "reason" in plan:
        raise HTTPException(409, plan["reason"])
    file: Comic = plan["file"]
    if plan["convert"]:
        path = send_reader.ready(file, plan["convert"])
        if path is None:
            raise HTTPException(404, "Not converted yet")
    else:
        path = Path(file.path)
        if not path.is_file():
            raise HTTPException(404, "The file is missing from disk")
        from .. import iostats

        iostats.record("file_read", read=file.file_size)
    return FileResponse(path, media_type="application/epub+zip" if plan["ext"].endswith("epub") else "application/pdf",
                        filename=send_reader.download_name(file, plan["ext"]))


@router.get("/reader/jobs/{job_id}")
def reader_job(job_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The user's own send/convert job, message included (it names only their book; no folder of the server)."""
    from ..services import own_jobs

    job = db.get(Job, job_id)
    params = json.loads(job.params_json or "{}") if job else {}
    if job is None or job.type not in READER_JOBS or (params.get("user_id") != user.id and not user.is_admin):
        raise HTTPException(404, "Job not found")
    live = jobs._live.get(job.id, {}) if job.status == "running" else {}
    message = job.message or live.get("message")
    return {"id": job.id, "type": job.type, "status": job.status,
            "message": message if user.is_admin else own_jobs.shown_message(job.status, message),
            "progress": live.get("progress"), "total": live.get("total")}


# --- highlights ---------------------------------------------------------------------------------------------------------

class HighlightImport(BaseModel):
    file_name: str = Field(default="", max_length=255)
    text: str = Field(max_length=highlights.MAX_UPLOAD_CHARS)
    comic_id: DbId | None = None


@router.post("/highlights/import")
def import_highlights(body: HighlightImport, db: Session = Depends(get_db), user: User = Depends(current_user)):
    target = None
    if body.comic_id is not None:
        target = _book(db, body.comic_id, user)
        target = target.book_id or target.id
    try:
        result = highlights.import_text(db, user.id, body.file_name, body.text, comic_id=target)
    except highlight_parsers.ParseError as exc:
        raise HTTPException(400, str(exc)) from None
    return result.as_dict()


@router.get("/highlights")
def list_highlights(comic_id: Annotated[int | None, Query(ge=1, le=2 ** 62)] = None,
                    q: Annotated[str, Query(max_length=200)] = "", unmatched: bool = False,
                    limit: Annotated[int, Query(ge=1, le=500)] = 200, offset: Annotated[int, Query(ge=0)] = 0,
                    db: Session = Depends(get_db), user: User = Depends(current_user)):
    if comic_id is not None:
        comic = _book(db, comic_id, user)
        comic_id = comic.book_id or comic.id
    return highlights.listing(db, user.id, comic_id=comic_id, q=q, unmatched=unmatched, limit=limit, offset=offset)


@router.get("/highlights/export")
def export_highlights(comic_id: Annotated[int | None, Query(ge=1, le=2 ** 62)] = None,
                      q: Annotated[str, Query(max_length=200)] = "",
                      db: Session = Depends(get_db), user: User = Depends(current_user)):
    name = "highlights.md"
    if comic_id is not None:
        comic = _book(db, comic_id, user)
        comic_id = comic.book_id or comic.id
        name = send_reader.download_name(comic, ".highlights.md")
    text = highlights.export_markdown(db, user.id, comic_id=comic_id, q=q)
    from urllib.parse import quote

    return Response(text, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@router.delete("/highlights/{highlight_id}")
def delete_highlight(highlight_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not highlights.delete(db, user.id, highlight_id):
        raise HTTPException(404, "Highlight not found")
    return {"ok": True}
