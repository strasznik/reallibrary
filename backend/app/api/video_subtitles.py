"""Subtitles of video lessons from the local Whisper server (services/video_subtitles.py).

Admin: ``/api/admin/whisper`` (GET/PUT; the API key is never sent back, ``api_key_set`` + its last 4 characters) and
``/api/admin/whisper/test`` (the server's ``/health``); ``POST /api/videos/{id}/subtitles/generate`` queues the
background job (one lesson, some lessons or the whole course; the only place it is ever queued: never automatic), in
the language the dialog asked for (``language``: "auto" or a code; ``remember`` saves it as the course's); ``GET /api/videos/{id}/subtitles/job`` = the course's
running or last job (the course page's progress line). Every user who may watch the course: a lesson's subtitle file
as SRT (``.../subtitles/{n}.srt``; a VTT converted) and the course's subtitles as one ZIP (``/subtitles.zip``)."""

from __future__ import annotations

import json
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import iostats, jobs
from ..db import get_db
from ..models import Job, User, utcnow
from ..security import current_user, require_admin
from ..services import video_subtitles as svc
from ..services import videos as videos_svc
from .common import PathId
from .videos import _get, _inside_course, _pick

router = APIRouter(prefix="/api", tags=["videos"])
log = logging.getLogger(__name__)


# --- admin: the Whisper server --------------------------------------------------------------------------------------

@router.get("/admin/whisper")
def get_whisper(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return svc.public(db)


@router.put("/admin/whisper")
def put_whisper(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    try:
        return svc.save(db, body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


class WhisperTest(BaseModel):
    url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=500)


@router.post("/admin/whisper/test")
def test_whisper(body: WhisperTest | None = None, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Test connection": the stored settings, or the address typed but not saved yet (the same local-only rule)."""
    cfg = dict(svc.settings(db))
    if body is not None and body.url is not None and body.url.strip():
        cfg["url"] = body.url.strip()
    if body is not None and body.api_key:
        cfg["api_key"] = body.api_key.strip()
    try:
        return svc.health(cfg)
    except (svc.WhisperError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from None


# --- making subtitles -----------------------------------------------------------------------------------------------

class LessonPick(BaseModel):
    idx: int = Field(ge=0, le=100000)
    key: str | None = Field(default=None, max_length=32)


class GenerateIn(BaseModel):
    lessons: list[LessonPick] | None = Field(default=None, max_length=20000)  # None = the whole course
    overwrite: bool = False
    # "auto" = subtitles inside the file are extracted, Whisper for the rest; "extract" = only
    # extraction ("Extract subtitles from the files": no Whisper server needed)
    # 0.90: "best" = per lesson the cheapest source first: the file's own subtitles, the author's subtitles from
    # YouTube (a confirmed video), Whisper (services/video_subtitles.run)
    mode: str = Field(default="auto", pattern="^(auto|extract|best)$")
    # ask only for the language and use that value, or let the user choose automatic detection:
    # "auto" or an ISO 639-1 code for this run; None = the course's / the setting's language (an older client)
    language: str | None = Field(default=None, max_length=8)
    # "Remember for this course": the choice becomes the course's subtitle_language (locked, as the Edit dialog does)
    remember: bool = False


def _job_dict(job: Job | None) -> dict | None:
    if job is None:
        return None
    live = jobs.live_state(job.id) or {}
    try:
        params = json.loads(job.params_json or "{}")
    except ValueError:
        params = {}
    return {"id": job.id, "status": job.status, "progress": live.get("progress", job.progress or 0),
            "total": live.get("total", job.total or 0), "message": live.get("message") or job.message,
            "lessons": params.get("lessons"), "overwrite": bool(params.get("overwrite")),
            "mode": params.get("mode") or "auto", "language": params.get("language"), "type": job.type,
            "finished_at": job.finished_at.isoformat() + "Z" if job.finished_at else None,
            # 0.90: the user's "Stop" (``POST /api/jobs/{id}/stop``) was asked and the job finishes its step
            "stop_requested": jobs.stop_pending(job.id)}


# --- 0.90: "Stop" on a media-lane job (subtitles from Whisper or YouTube, video thumbnails) ----------------------

@router.post("/jobs/{job_id}/stop")
def stop_job(job_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A queued job ends now; a running one at its next check (it kills its ffmpeg or yt-dlp run, a Whisper request is
    abandoned). What it wrote stays; it ends as "stopped" and never comes back on its own after a restart. 400 for a
    job that cannot be stopped (``jobs.STOPPABLE``: the media lane, a library move, an EPUB copy of a PDF), 409 for one
    that is not queued or running."""
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if job.type not in jobs.STOPPABLE:
        raise HTTPException(400, "This job cannot be stopped")
    db.rollback()
    outcome = jobs.request_stop(job_id)
    if outcome is None:
        raise HTTPException(409, "The job has already finished")
    log.info("Job %s (%s) stop asked by %s: %s", job_id, job.type, user.username, outcome)
    return {"ok": True, "status": outcome}


@router.post("/videos/{course_id}/subtitles/generate")
def generate(course_id: PathId, body: GenerateIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Queues the subtitle job (the user's tier, the media lane). 400 while Whisper is not set up or ffmpeg is
    missing; 409 while a subtitle job of this course waits or runs."""
    c = _get(db, course_id, user)
    cfg = svc.settings(db)
    language = None
    if body.language is not None:
        try:
            language = svc.request_language(body.language)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    if body.mode == "auto" and not svc.configured(cfg):
        raise HTTPException(400, svc.NOT_SET_UP)
    if svc.ffmpeg_path() is None:
        raise HTTPException(400, svc.FFMPEG_MISSING)
    if c.missing:
        raise HTTPException(400, svc.COURSE_GONE)
    if svc.active_job(db, c.id) is not None:
        raise HTTPException(409, "Subtitles of this course are being made already: wait for that job to finish")
    lessons = None
    if body.lessons is not None:
        lessons = [_pick(c, x.idx, key=x.key).rel_path for x in body.lessons]
        if not lessons:
            raise HTTPException(400, "No lesson chosen")
    params = {"course_id": c.id, "lessons": lessons, "overwrite": body.overwrite, "mode": body.mode,
              "by": user.username}
    if language is not None:
        params["language"] = language
        if body.remember:  # "Remember for this course" (automatic = back to the default)
            c.subtitle_language = language or None
            videos_svc.lock(c, ["subtitle_language"])
            c.updated_at = utcnow()
            db.commit()
    job_id = jobs.enqueue(svc.JOB, params, by_owner=True)
    used = language if language is not None else svc.course_language(db, c, cfg)
    return {"ok": True, "job_id": job_id, "language": used or None}


@router.get("/videos/{course_id}/subtitles/job")
def subtitle_job(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    return {"active": _job_dict(svc.active_job(db, c.id)), "last": _job_dict(svc.last_job(db, c.id))}


# --- downloads ------------------------------------------------------------------------------------------------------

def _attachment(name: str) -> str:
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name) or "subtitles.srt"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


@router.get("/videos/{course_id}/lessons/{idx}/subtitles/{n}.srt")
def subtitle_srt(course_id: PathId, idx: int, n: int, v: str | None = None, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    """One subtitle file of a lesson as an SRT download (a VTT converted)."""
    c = _get(db, course_id, user)
    lesson = _pick(c, idx, key=v)
    subs = svc.videos_subs(lesson)
    if not 0 <= n < len(subs):
        raise HTTPException(404, "No such subtitles")
    rel = subs[n].get("rel_path") or ""
    _inside_course(c, rel)  # checks the relative path
    path = svc.sub_file(c, rel)
    try:
        if path.stat().st_size > videos_svc.SUBTITLE_MAX:
            raise HTTPException(400, "The subtitle file is too big")
        data = path.read_bytes()
    except OSError:
        raise HTTPException(404, "The file is missing from disk") from None
    iostats.record("file_read")
    return Response(svc.as_srt(data, videos_svc.ext_of(path)), media_type="application/x-subrip; charset=utf-8",
                    headers={"Content-Disposition": _attachment(svc.srt_name(rel)), "Cache-Control": "private, no-cache"})


@router.get("/videos/{course_id}/subtitles.zip")
def subtitles_zip(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """"Download course subtitles (ZIP)": every lesson's subtitle files as SRT, folders as in the course."""
    c = _get(db, course_id, user)
    if c.missing:
        raise HTTPException(404, "The files are missing from disk")
    try:
        data, count = svc.course_zip(c)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not count:
        raise HTTPException(404, "This course has no subtitles")
    iostats.record("file_read")
    name = "".join(ch for ch in (c.title or f"course-{c.id}") if ch not in '\\/:*?"<>|')[:120].strip() or "course"
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": _attachment(f"{name} - subtitles.zip"), "Cache-Control": "no-store"})

