"""EXPERIMENTAL Watch later API: the list (thumbnail, title, address, the start of the description; newest first,
watched state per user), a video's detail, its file (streamed for the player, or downloaded), its subtitles (WebVTT
for the player, SRT to download), the player's position, watched / not yet, delete (the trash), saving an address
(an administrator: the download job), retry, the AI summary, and the administrator's switches (yt-dlp's version, the
cookies file). Domain logic: services/watch_later.py. The list and the detail read the database only."""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import audit, iostats, jobs
from ..db import get_db, saved_at_once
from ..locks import DumpBusy, FilesBusy
from ..models import KIND_WATCH, Library, User, WatchState, WatchVideo, utcnow
from ..security import current_user, require_admin
from ..services import audiobooks as audio_svc
from ..services import reading_places
from ..services import video_youtube as vy
from ..services import watch_later as svc
from .common import PathId

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["watch-later"])

SCOPE = "watch_later"
FILTERS = ("all", "unwatched", "watched")
VIDEO_MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
              ".mov": "video/quicktime"}
IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}


def _visible(q, user: User):
    q = q.join(Library, Library.id == WatchVideo.library_id).where(Library.kind == KIND_WATCH)
    return q.where(Library.enabled.is_(True)) if not user.is_admin else q


def _get(db: Session, watch_id: int, user: User) -> WatchVideo:
    v = db.get(WatchVideo, watch_id)
    if v is None or v.trashed:
        raise HTTPException(404, svc.NOT_FOUND)
    lib = v.library
    if lib is None or lib.kind != KIND_WATCH or (not lib.enabled and not user.is_admin):
        raise HTTPException(404, svc.NOT_FOUND)
    if svc.reconcile(db, v):  # a download stopped while it waited
        db.commit()
    return v


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _live(v: WatchVideo) -> dict | None:
    """A running download's progress from the jobs' memory (percent and the message)."""
    if v.status != "downloading" or not v.job_id:
        return None
    state = jobs._live.get(v.job_id) or {}
    total = state.get("total") or 0
    return {"percent": int(state.get("progress") or 0) if total == 100 else 0, "message": state.get("message")}


def _item(v: WatchVideo, st: WatchState | None) -> dict:
    return {"id": v.id, "video_id": v.video_id, "title": v.title or v.video_id, "channel": v.channel, "url": v.url,
            "short": svc.short_description(v.description), "duration_s": v.duration_s, "upload_date": v.upload_date,
            "saved_at": _iso(v.saved_at), "status": v.status, "error": v.error, "progress": _live(v),
            "height": v.height, "missing": v.missing,
            "thumb_url": f"/api/watch-later/{v.id}/thumb?v={svc.thumb_version(v)}" if v.thumb_name else None,
            "watched": bool(st and st.watched_at), "position": st.position if st else 0.0,
            "has_summary": bool(v.summary_md)}


def _page_info(db: Session, user: User) -> dict:
    library = svc.watch_library(db)
    allowed = svc.download_allowed(db)
    return {"library_id": library.id if library is not None else None, "download": allowed,
            "can_save": user.is_admin and allowed and library is not None, "quality": svc.quality_setting(db),
            "qualities": list(svc.QUALITIES), "style": svc.style_setting(db), "styles": list(svc.STYLES)}


@router.get("/watch-later")
def list_videos(q: str = Query("", max_length=300), filter: str = "all", offset: int = Query(0, ge=0, le=10**7),
                limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The saved videos, newest first; database only (the thumbnails come from the thumbnails cache)."""
    if filter not in FILTERS:
        raise HTTPException(400, "filter: all, unwatched or watched")
    base = _visible(select(WatchVideo), user).where(WatchVideo.trashed.is_(False), WatchVideo.missing.is_(False))
    if not user.is_admin:  # a download in progress or one that failed is the administrators' business
        base = base.where(WatchVideo.status == "ready")
    st = WatchState
    base = base.outerjoin(st, (st.watch_id == WatchVideo.id) & (st.user_id == user.id))
    if filter == "unwatched":
        base = base.where(st.watched_at.is_(None))
    elif filter == "watched":
        base = base.where(st.watched_at.is_not(None))
    for w in [w for w in q.split() if w][:8]:
        like = f"%{w[:100]}%"
        base = base.where(or_(WatchVideo.title.ilike(like), WatchVideo.channel.ilike(like),
                              WatchVideo.description.ilike(like), WatchVideo.video_id == w))
    total = db.scalar(select(func.count()).select_from(base.with_only_columns(WatchVideo.id).subquery()))
    rows = db.execute(base.with_only_columns(WatchVideo, st)
                      .order_by(WatchVideo.saved_at.desc(), WatchVideo.id.desc()).offset(offset).limit(limit)).all()
    if sum(svc.reconcile(db, v) for v, _s in rows):  # a download stopped while it waited
        db.commit()
    return {"items": [_item(v, s) for v, s in rows], "total": total or 0} | _page_info(db, user)


def _summary(v: WatchVideo) -> dict | None:
    if not v.summary_md:
        return None
    from ..services import article_html as ah

    return {"html": ah.render(v.summary_md, lambda name: ""), "markdown": v.summary_md, "prompt": v.summary_prompt,
            "language": v.summary_lang, "at": _iso(v.summary_at)}


@router.get("/watch-later/{watch_id}")
def get_video(watch_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    v = _get(db, watch_id, user)
    if v.status != "ready" and not user.is_admin:
        raise HTTPException(404, svc.NOT_FOUND)
    st = svc.state(db, user.id, v.id)
    ready = v.status == "ready" and not v.missing
    ext = ("." + v.file_name.rsplit(".", 1)[-1].lower()) if v.file_name and "." in v.file_name else ""
    subs = [{"n": n, "lang": s.get("lang") or "", "source": s.get("source"),
             "yt_auto": s.get("source") == vy.SOURCE_AUTO,
             "url": f"/api/watch-later/{v.id}/subtitles/{n}.vtt?v={svc.thumb_version(v)}",
             "srt_url": f"/api/watch-later/{v.id}/subtitles/{n}/download", "name": s.get("file")}
            for n, s in enumerate(svc.subtitles_of(v))] if ready else []
    return _item(v, st) | {
        "description": v.description, "language": v.language, "quality": v.quality, "width": v.width,
        "vcodec": v.vcodec, "acodec": v.acodec, "file_size": v.file_size, "ext": ext,
        "mime": VIDEO_MIME.get(ext, "video/mp4"), "video_url": f"/api/watch-later/{v.id}/video?v={svc.thumb_version(v)}"
        if ready else None, "download_url": f"/api/watch-later/{v.id}/download" if ready else None,
        "subtitles": subs, "summary": _summary(v), "summary_job": _summary_job(db, v.id),
        "updated_at": _iso(st.updated_at) if st else None, "can_change": user.is_admin,
        "library_id": v.library_id, "path": v.path if user.is_admin else None}


def _summary_job(db: Session, watch_id: int) -> int | None:
    """A summary of this video queued or running (the page waits for it)."""
    import json

    from ..models import Job

    for job in db.scalars(select(Job).where(Job.type == svc.SUMMARY_JOB, Job.status.in_(("queued", "running")))):
        try:
            if json.loads(job.params_json or "{}").get("watch_id") == watch_id:
                return job.id
        except (ValueError, AttributeError):
            continue
    return None


@router.get("/watch-later/{watch_id}/thumb")
def thumb(watch_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    v = _get(db, watch_id, user)
    path = svc.thumbnail(v)
    if path is None:
        raise HTTPException(404, "No thumbnail")
    return FileResponse(path, media_type="image/jpeg", headers=IMMUTABLE)


def _stream(request: Request, path, attachment: str | None = None) -> FileResponse:
    asked = request.headers.get("range", "")
    if request.method == "GET" and (not asked or asked.startswith("bytes=0-")):
        iostats.record("video_stream")
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-cache"}
    if attachment:
        ascii_name = attachment.encode("ascii", "replace").decode().replace('"', "'")
        headers["Content-Disposition"] = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(attachment)}"
    return FileResponse(path, media_type=VIDEO_MIME.get(path.suffix.lower(), "application/octet-stream"),
                        headers=headers)


def _file(v: WatchVideo):
    try:
        path = svc.video_file(v)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    if not path.is_file():
        raise HTTPException(404, "The file is missing from disk")
    return path


@router.api_route("/watch-later/{watch_id}/video", methods=["GET", "HEAD"])
def stream_video(watch_id: PathId, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    path = _file(_get(db, watch_id, user))
    db.close()
    return _stream(request, path)


def _download_name(v: WatchVideo, ext: str) -> str:
    from ..services.organizer import _safe_component

    return f"{_safe_component(v.title or v.video_id, reserve=24)} [{v.video_id}]{ext}"


@router.get("/watch-later/{watch_id}/download")
def download_video(watch_id: PathId, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    v = _get(db, watch_id, user)
    path = _file(v)
    name = _download_name(v, path.suffix)
    db.close()
    return _stream(request, path, attachment=name)


@router.api_route("/wlater/{token}/{watch_id}/video", methods=["GET", "HEAD"])
def stream_signed(token: str, watch_id: PathId, request: Request, db: Session = Depends(get_db)):
    """An external player's address (from the M3U): the signed token names the user, the video and the expiry."""
    user = audio_svc.verify(db, token, watch_id, scope=SCOPE)
    if user is None:
        raise HTTPException(403, "This link is not valid (expired or reset): download the playlist again")
    path = _file(_get(db, watch_id, user))
    db.close()
    return _stream(request, path)


@router.get("/watch-later/{watch_id}/playlist.m3u")
def playlist(watch_id: PathId, request: Request, origin: str | None = None, lesson: int | None = None,
             db: Session = Depends(get_db), user: User = Depends(current_user)):
    """"Open in VLC": a one-line M3U with an address signed for this user and video."""
    from .audiobooks import _origin

    v = _get(db, watch_id, user)
    _file(v)
    token = audio_svc.sign(db, user.id, v.id, scope=SCOPE)
    title = audio_svc.one_line(v.title) or v.video_id
    lines = ["#EXTM3U", f"#EXTINF:{int(round(v.duration_s or 0)) or -1},{title}",
             f"{_origin(request, origin)}/api/wlater/{token}/{v.id}/video"]
    safe = "".join(ch for ch in title if ch not in '\\/:*?"<>|')[:120] or "video"
    return Response(content=("\r\n".join(lines) + "\r\n").encode("utf-8"), media_type="audio/x-mpegurl",
                    headers={"Content-Disposition": f"attachment; filename=\"video-{v.id}.m3u\"; "
                                                    f"filename*=UTF-8''{quote(safe)}.m3u", "Cache-Control": "no-store"})


def _subtitle(db: Session, watch_id: int, n: int, user: User):
    v = _get(db, watch_id, user)
    try:
        path, sub = svc.subtitle_file(v, n)
        data = path.read_bytes()
    except (FileNotFoundError, OSError):
        raise HTTPException(404, "No such subtitles") from None
    iostats.record("file_read")
    return v, sub, path, data


@router.get("/watch-later/{watch_id}/subtitles/{n}.vtt")
def subtitles_vtt(watch_id: PathId, n: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from ..services.videos import to_vtt

    _v, _sub, path, data = _subtitle(db, watch_id, n, user)
    return Response(to_vtt(data, path.suffix.lower()).encode("utf-8"), media_type="text/vtt; charset=utf-8",
                    headers={"Cache-Control": "private, max-age=3600"})


@router.get("/watch-later/{watch_id}/subtitles/{n}/download")
def subtitles_download(watch_id: PathId, n: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    v, sub, path, data = _subtitle(db, watch_id, n, user)
    auto = ".auto" if sub.get("source") == vy.SOURCE_AUTO else ""
    name = _download_name(v, f".{sub.get('lang') or 'und'}{auto}{path.suffix}")
    ascii_name = name.encode("ascii", "replace").decode().replace('"', "'")
    return Response(data, media_type="application/x-subrip",
                    headers={"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; "
                                                    f"filename*=UTF-8''{quote(name)}", "Cache-Control": "no-store"})


# --- the player's position and the watched mark -----------------------------------------------------------------------

class ProgressIn(BaseModel):
    """The video player's body (components/VideoPlayer.tsx: one "lesson", index 0)."""
    lesson: int = Field(default=0, ge=0, le=0)
    key: str | None = Field(default=None, max_length=32)
    position: float = Field(ge=0, le=10**7)
    duration: float | None = Field(default=None, ge=0, le=10**7)
    completed: bool | None = None
    age: float | None = Field(default=None, ge=0, le=10**9)  # a save sent late: how many seconds ago
    based_on: reading_places.StartedFrom = None  # the place this player started from (services/reading_places.py)


def _saved(st: WatchState) -> dict:
    return {"position": st.position, "completed": bool(st.watched_at), "updated_at": _iso(st.updated_at)}


@router.post("/watch-later/{watch_id}/progress")
@saved_at_once
def save_progress(watch_id: PathId, body: ProgressIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Where the user is in the video; a watched one stays watched unless ``completed`` false is sent."""
    v = _get(db, watch_id, user)
    if not v.duration_s and body.duration and body.duration > 0:
        v.duration_s = round(body.duration, 3)
    at = utcnow() - timedelta(seconds=body.age) if body.age is not None else utcnow()
    row = svc.state(db, user.id, v.id)
    if row is not None and body.age is not None and row.updated_at and row.updated_at > at:
        return _saved(row) | {"kept": True}
    if row is not None and body.age is None and reading_places.moved_elsewhere(row.updated_at, body.based_on):
        return _saved(row) | reading_places.ELSEWHERE  # watched on another device since: the player asks
    row = svc.set_position(db, user.id, v, body.position, completed=body.completed, at=at)
    db.commit()
    return _saved(row)


class StateIn(BaseModel):
    watched: bool


@router.put("/watch-later/{watch_id}/state")
@saved_at_once
def put_state(watch_id: PathId, body: StateIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    v = _get(db, watch_id, user)
    svc.set_watched(db, user.id, v, body.watched)
    db.commit()
    return _item(v, svc.state(db, user.id, v.id))


@router.delete("/watch-later/{watch_id}")
def delete_video(watch_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A downloaded video into the trash (its folder with its notes); one never downloaded, or whose folder is gone from
    the disk, is simply removed."""
    from .audiobooks import _locked_files

    v = _get(db, watch_id, user)
    if v.status in ("queued", "downloading") and v.job_id:
        raise HTTPException(409, "The video is being downloaded: stop the download first")
    try:
        with audit.actor(user.username):
            if not v.path or not Path(v.path).is_dir():
                svc.forget(db, v)
                return {"ok": True, "trash_id": None}
            item = _locked_files(lambda: svc.trash(db, v))
    except (DumpBusy, FilesBusy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except OSError as exc:
        log.warning("YouTube video %s could not go to the trash: %s", v.id, exc)
        raise HTTPException(400, str(exc)) from None
    return {"ok": True, "trash_id": item.id}


# --- saving (administrators) ------------------------------------------------------------------------------------------

class SaveIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    quality: int | None = None  # one of QUALITIES; missing: the setting
    title: str | None = Field(default=None, max_length=1000)  # the page's title (the bookmarklet), until YouTube's
    again: bool = False  # saved already: save another copy anyway


def _check_can_save(db: Session) -> None:
    if svc.watch_library(db) is None:
        raise HTTPException(400, svc.NO_LIBRARY)
    if not svc.download_allowed(db):
        raise HTTPException(400, svc.DOWNLOAD_OFF)


@router.post("/watch-later")
def save_video(body: SaveIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Save one YouTube video: the row now (status queued), the download in the job ``watch_later_download``."""
    _check_can_save(db)
    try:
        video_id, note = svc.parse_url(body.url)
    except svc.WatchError as exc:
        raise HTTPException(400, str(exc)) from None
    quality = body.quality if body.quality is not None else svc.quality_setting(db)
    if quality not in svc.QUALITIES:
        raise HTTPException(400, "quality: " + ", ".join(str(q) for q in svc.QUALITIES))
    if not body.again and (old := svc.find_saved(db, video_id)) is not None:
        return JSONResponse({"detail": svc.DUPLICATE, "existing": old.id, "saved_at": _iso(old.saved_at),
                             "title": old.title}, status_code=409)
    v = svc.create(db, svc.watch_library(db), video_id, quality=quality, user=user, title=body.title)
    db.flush()
    job_id = svc.queue_download(db, v)
    log.info("YouTube section: %s saved by %s (%dp)", video_id, user.username, quality)
    return {"id": v.id, "job_id": job_id, "note": note}


@router.post("/watch-later/{watch_id}/retry")
def retry(watch_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A failed or stopped download again (the user's press)."""
    v = _get(db, watch_id, user)
    if v.status not in ("failed", "stopped"):
        raise HTTPException(400, "Only a failed or stopped download is tried again")
    _check_can_save(db)
    return {"id": v.id, "job_id": svc.queue_download(db, v)}


# --- the AI summary ---------------------------------------------------------------------------------------------------

@router.get("/watch-later-prompt")
def summary_prompt(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The prompt the summary dialog starts from (the one saved for this install, else the built-in one)."""
    from .. import settings_store

    saved = settings_store.get_setting(db, "watch_later_prompt") or ""
    return {"prompt": saved or svc.DEFAULT_PROMPT, "default": svc.DEFAULT_PROMPT, "saved": bool(saved),
            "languages": svc.LANGUAGES}


class SummaryIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=svc.MAX_PROMPT)
    language: str = Field(default="en", min_length=2, max_length=8, pattern=r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")
    save_default: bool = False  # the prompt becomes this install's default
    provider: str | None = Field(default=None, max_length=64)


@router.post("/watch-later/{watch_id}/summary")
def make_summary(watch_id: PathId, body: SummaryIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Summarise with AI": the job ``watch_later_summary`` with the prompt the user saw (and maybe edited)."""
    from .. import settings_store

    v = _get(db, watch_id, user)
    if v.status != "ready":
        raise HTTPException(400, svc.NOT_READY)
    if not svc.subtitles_of(v):
        raise HTTPException(400, svc.NO_TRANSCRIPT)
    if not settings_store.provider_chain(db, body.provider, "pl" if body.language == "pl" else "en"):
        raise HTTPException(400, "AI is not configured (Admin → Metadata and AI)")
    if body.save_default:
        settings_store.set_setting(db, "watch_later_prompt", svc.check_setting("watch_later_prompt", body.prompt))
        db.commit()
    params = {"watch_id": v.id, "prompt": body.prompt.strip(), "language": body.language, "user_id": user.id}
    if body.provider:
        params["provider"] = body.provider
    return {"job_id": jobs.enqueue(svc.SUMMARY_JOB, params, by_owner=True)}


@router.get("/watch-later/{watch_id}/summary.md")
def summary_markdown(watch_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    v = _get(db, watch_id, user)
    if not v.summary_md:
        raise HTTPException(404, "No summary yet")
    name = _download_name(v, ".summary.md")
    ascii_name = name.encode("ascii", "replace").decode().replace('"', "'")
    return Response(svc.summary_markdown(v).encode("utf-8"), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; "
                                                    f"filename*=UTF-8''{quote(name)}", "Cache-Control": "no-store"})


# --- the administrators' panel ------------------------------------------------------------------------------------------

@router.get("/watch-later-admin")
def admin_status(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """yt-dlp's version, whether a JavaScript runtime (deno) and ffmpeg are there, the cookies file's state."""
    return {"ytdlp": vy.version(), "deno": shutil.which("deno") is not None,
            "ffmpeg": shutil.which("ffmpeg") is not None, "cookies": svc.cookies_status(db),
            "library": svc.has_library(db), "download": svc.download_allowed(db)}


class CookiesIn(BaseModel):
    text: str = Field(min_length=1, max_length=svc.COOKIES_MAX)


@router.put("/watch-later-admin/cookies")
def put_cookies(body: CookiesIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The administrator's cookies.txt (only its YouTube / Google lines are kept; never returned, never logged)."""
    try:
        meta = svc.save_cookies(db, body.text)
    except svc.WatchError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {"ok": True, "cookies": svc.cookies_status(db) | meta}


@router.delete("/watch-later-admin/cookies")
def delete_cookies(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    svc.delete_cookies(db)
    db.commit()
    return {"ok": True, "cookies": svc.cookies_status(db)}
