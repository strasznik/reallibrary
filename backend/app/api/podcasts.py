"""Podcasts API: lists, Home shelves, detail with the episodes (newest or oldest first per user), streaming of an
episode's audio or video with HTTP Range, M3U for external players (signed addresses like audiobooks', scope
"podcast"), per-episode progress shared by an episode's audio and video, "Extract the audio" (a media-lane job),
"Delete the video, keep the audio" (through the trash), episodes uploaded into a podcast's folder, Dump intake, trash.
Domain logic: services/podcasts.py."""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats, locks
from ..db import get_db, saved_at_once
from ..locks import DumpBusy, FilesBusy
from ..models import (
    KIND_PODCAST,
    Library,
    Podcast,
    PodcastEpisode,
    PodcastProgress,
    PodcastView,
    User,
    utcnow,
)
from ..security import current_user, require_admin
from ..services import audiobooks as audio_svc
from ..services import podcasts as svc
from ..services import reading_places
from ..services.dump_search import fold
from ..services.upload_guard import clean_name, discard, publish_upload, receive
from ..services.library_caps import capabilities
from .audiobooks import _locked_files, _origin
from .common import PathId

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["podcasts"])

IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}
NOT_FOUND = "Podcast not found"
SCOPE = "podcast"
MEDIA = ("audio", "video")


def _get(db: Session, podcast_id: int, user: User, *, allow_trashed: bool = False) -> Podcast:
    p = db.get(Podcast, podcast_id)
    if p is None or (p.trashed and not allow_trashed):
        raise HTTPException(404, NOT_FOUND)
    lib = p.library
    if not user.is_admin and (lib.is_dump or not lib.enabled or lib.kind != KIND_PODCAST):
        raise HTTPException(404, NOT_FOUND)
    return p


def visible(db: Session, *, admin: bool):
    """Podcasts a user may see: in a switched-on podcast library (admins: the Dump's too), not missing or trashed."""
    q = (select(Podcast).join(Library, Library.id == Podcast.library_id)
         .where(Podcast.trashed.is_(False), Podcast.missing.is_(False), Library.enabled.is_(True)))
    if admin:
        return q.where((Library.kind == KIND_PODCAST) | Library.is_dump.is_(True))
    return q.where(Library.kind == KIND_PODCAST, Library.is_dump.is_(False))


def episode_key(e: PodcastEpisode) -> str:
    """A short, stable name of an episode for addresses (its key can hold any character)."""
    return hashlib.sha1(e.key.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _rows(db: Session, user_id: int, ids: list[int]) -> dict[int, list[PodcastProgress]]:
    out: dict[int, list[PodcastProgress]] = {}
    if not ids:
        return out
    for i in range(0, len(ids), 500):
        for p in db.scalars(select(PodcastProgress).where(PodcastProgress.user_id == user_id,
                                                          PodcastProgress.podcast_id.in_(ids[i:i + 500]))):
            out.setdefault(p.podcast_id, []).append(p)
    return out


def _keys(db: Session, ids: list[int]) -> dict[int, dict[str, int]]:
    """podcast id -> {episode key: idx} in one query (a list's progress summaries)."""
    out: dict[int, dict[str, int]] = {}
    ids = sorted(set(ids))
    for i in range(0, len(ids), 500):
        for pid, key, idx in db.execute(select(PodcastEpisode.podcast_id, PodcastEpisode.key, PodcastEpisode.idx)
                                        .where(PodcastEpisode.podcast_id.in_(ids[i:i + 500]))):
            out.setdefault(pid, {})[key] = idx
    return out


def _progress_summary(p: Podcast, rows: list[PodcastProgress] | None, keys: dict[str, int] | None = None) -> dict | None:
    if not rows:
        return None
    if keys is None:
        keys = {e.key: e.idx for e in p.episodes}
    mine = [r for r in rows if r.key in keys]
    if not mine:
        return None
    last = max(mine, key=lambda r: r.updated_at)
    done = sum(1 for r in mine if r.completed)
    total = p.episode_count or len(keys)
    return {"done": done, "total": total, "last_episode": keys[last.key], "last_position": last.position,
            # "Continue" on Home: the episode heard last is not finished
            "in_progress": not last.completed and last.position > 0,
            "updated_at": last.updated_at.isoformat() + "Z"}


def summary(p: Podcast, rows: list[PodcastProgress] | None = None, keys: dict[str, int] | None = None) -> dict:
    return {"id": p.id, "title": p.title, "author": p.author, "episode_count": p.episode_count,
            "duration_s": p.duration_s, "total_size": p.total_size, "cover_url": svc.cover_url(p),
            "library_id": p.library_id, "is_dump": p.library.is_dump,
            "added_at": p.added_at.isoformat() + "Z" if p.added_at else None, "missing": p.missing,
            "progress": _progress_summary(p, rows, keys)}


def summaries(db: Session, items: list[Podcast], progress: dict[int, list[PodcastProgress]]) -> list[dict]:
    keys = _keys(db, [p.id for p in items if progress.get(p.id)])
    return [summary(p, progress.get(p.id), keys.get(p.id, {})) for p in items]


def _media(p: Podcast, e: PodcastEpisode, kind: str) -> dict | None:
    rel = e.audio_rel if kind == "audio" else e.video_rel
    if not rel:
        return None
    key = episode_key(e)
    return {"name": rel, "ext": svc.ext_of(rel), "mime": svc.mime_of(rel),
            "size": e.audio_size if kind == "audio" else e.video_size,
            "duration_s": (e.audio_duration if kind == "audio" else e.video_duration) or e.duration_s,
            "url": f"/api/podcasts/{p.id}/episodes/{e.idx}/{kind}?v={key}"}


def _oldest_first(db: Session, user_id: int, podcast_id: int) -> bool:
    row = db.scalar(select(PodcastView).where(PodcastView.user_id == user_id, PodcastView.podcast_id == podcast_id))
    return bool(row and row.oldest_first)


def detail(db: Session, p: Podcast, user: User) -> dict:
    rows = _rows(db, user.id, [p.id]).get(p.id, [])
    by_key = {r.key: r for r in rows}
    records = svc.records_of(db, p)
    busy = svc.active_extract(db, p.id)
    episodes = []
    for e in p.episodes:
        r = by_key.get(e.key)
        rec = svc.extract_of(db, p, e, records)
        episodes.append({
            "idx": e.idx, "key": episode_key(e), "title": e.title, "number": e.number,
            "date": e.date or e.file_date, "date_from_file": not e.date, "duration_s": e.duration_s,
            "audio": _media(p, e, "audio"), "video": _media(p, e, "video"),
            # the audio is the app's verified extract of this video: "Delete the video, keep the audio" is offered
            "extracted": rec is not None, "extract_copied": rec.copied if rec is not None else None,
            "progress": {"position": r.position, "completed": r.completed,
                         "updated_at": r.updated_at.isoformat() + "Z"} if r else None,
        })
    out = summary(p, rows) | {
        "description": p.description, "error": p.error, "trashed": p.trashed, "library_name": p.library.name,
        "capabilities": capabilities(p.library),
        "locked": sorted(svc.locked(p)), "order_rule": p.order_rule,
        "oldest_first": _oldest_first(db, user.id, p.id), "episodes": episodes,
        "path": p.path if user.is_admin else None,
    }
    if user.is_admin:
        out["cover_source"] = p.cover_source
        out["ffmpeg"] = svc.ffmpeg_path() is not None and svc.ffprobe_path() is not None
        out["extract_job"] = {"id": busy.id, "status": busy.status} if busy is not None else None
    if p.library.is_dump and user.is_admin:
        dest = svc.destination(db, p)
        out["destination"] = str(dest) if dest else None
    return out


# --- lists ---------------------------------------------------------------------------------------------------

@router.get("/podcasts")
def list_podcasts(library_id: int | None = None, q: str = "", sort: str = "title", offset: int = 0, limit: int = 60,
                  db: Session = Depends(get_db), user: User = Depends(current_user)):
    query = visible(db, admin=user.is_admin)
    if library_id:
        query = query.where(Podcast.library_id == library_id)
    else:
        query = query.where(Library.is_dump.is_(False))
    items = list(db.scalars(query))
    if q.strip():
        words = fold(q).split()
        items = [p for p in items if all(w in fold(f"{p.title} {p.author or ''}") for w in words)]
    progress = _rows(db, user.id, [p.id for p in items])

    def last(p):
        rows = progress.get(p.id)
        return max(r.updated_at for r in rows) if rows else datetime.min

    if sort == "author":
        items.sort(key=lambda p: (fold(p.author or "~"), fold(p.title)))
    elif sort == "added_desc":
        items.sort(key=lambda p: p.added_at or datetime.min, reverse=True)
    elif sort == "recent":
        items.sort(key=last, reverse=True)
    else:
        items.sort(key=lambda p: fold(p.title))
    limit = max(1, min(limit, 500))
    page = items[max(0, offset): max(0, offset) + limit]
    return {"total": len(items), "items": summaries(db, page, progress)}


@router.get("/podcasts/home")
def podcasts_home(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Home's shelves: an episode in progress (the episode heard last is not finished) and recently added."""
    items = list(db.scalars(visible(db, admin=False)))
    progress = _rows(db, user.id, [p.id for p in items])
    keys = _keys(db, [p.id for p in items if progress.get(p.id)])
    started = []
    for p in items:
        s = _progress_summary(p, progress.get(p.id), keys.get(p.id, {}))
        if s and s["in_progress"]:
            started.append((s["updated_at"], p))
    started.sort(key=lambda t: t[0], reverse=True)
    recent = sorted(items, key=lambda p: p.added_at or datetime.min, reverse=True)[:12]
    return {"continue": summaries(db, [p for _u, p in started[:12]], progress),
            "recent": summaries(db, recent, progress)}


@router.get("/podcasts/{podcast_id}")
def get_podcast(podcast_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return detail(db, _get(db, podcast_id, user), user)


@router.get("/podcasts/{podcast_id}/cover")
def get_cover(podcast_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = _get(db, podcast_id, user, allow_trashed=True)
    try:
        data = svc.cover_file(p.id).read_bytes()
    except OSError:
        raise HTTPException(404, "No cover") from None
    return Response(content=data, media_type="image/webp", headers=IMMUTABLE)


# --- streaming ------------------------------------------------------------------------------------------------

def _pick(p: Podcast, idx: int, *, key: str | None = None) -> PodcastEpisode:
    e = next((x for x in p.episodes if x.idx == idx), None)
    if key and (e is None or episode_key(e) != key):
        e = next((x for x in p.episodes if episode_key(x) == key), None)
    if e is None:
        raise HTTPException(404, "No such episode (the podcast changed: reload it or download the playlist again)")
    return e


def _file(p: Podcast, e: PodcastEpisode, media: str) -> Path:
    if media not in MEDIA:
        raise HTTPException(404, "No such file")
    rel = e.audio_rel if media == "audio" else e.video_rel
    if p.missing or not rel or "/" in rel or "\\" in rel or rel in (".", ".."):
        raise HTTPException(404, "No such file")
    path = svc.episode_file(p, rel)
    if not path.is_file():
        raise HTTPException(404, "The file is missing from disk")
    return path


def _stream(request: Request, path: Path) -> FileResponse:
    asked = request.headers.get("range", "")
    if request.method == "GET" and (not asked or asked.startswith("bytes=0-")):
        iostats.record("video_stream" if svc.is_video(path) else "audio_stream")
    return FileResponse(path, media_type=svc.mime_of(path),
                        headers={"Accept-Ranges": "bytes", "Cache-Control": "private, no-cache"})


@router.api_route("/podcasts/{podcast_id}/episodes/{idx}/{media}", methods=["GET", "HEAD"])
def stream_episode(podcast_id: PathId, idx: int, media: str, request: Request, v: str | None = None,
                   db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = _get(db, podcast_id, user)
    path = _file(p, _pick(p, idx, key=v), media)
    db.close()
    return _stream(request, path)


@router.api_route("/pcast/{token}/{podcast_id}/{idx}/{media}/{name}", methods=["GET", "HEAD"])
def stream_signed(token: str, podcast_id: PathId, idx: int, media: str, name: str, request: Request,
                  db: Session = Depends(get_db)):
    """An external player's address (from the M3U): the signed token names the user, the podcast and the expiry."""
    user = audio_svc.verify(db, token, podcast_id, scope=SCOPE)
    if user is None:
        raise HTTPException(403, "This link is not valid (expired or reset): download the playlist again")
    p = _get(db, podcast_id, user)
    e = next((x for x in p.episodes if x.idx == idx and name in (x.audio_rel, x.video_rel)), None)
    if e is None:
        e = next((x for x in p.episodes if name in (x.audio_rel, x.video_rel)), None)
    if e is None:
        raise HTTPException(404, "No such episode (the podcast changed: download the playlist again)")
    path = _file(p, e, media)
    db.close()
    return _stream(request, path)


@router.get("/podcasts/{podcast_id}/playlist.m3u")
def playlist(podcast_id: PathId, request: Request, origin: str | None = None, lesson: int | None = None,
             media: str | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Extended M3U for VLC and phone players: every episode in the user's order (``lesson``: one episode, the
    player's "Open in VLC"), its audio unless ``media`` "video" (an episode without audio: its video); addresses
    signed for this user and podcast, valid ``audiobooks.LINK_DAYS`` days."""
    p = _get(db, podcast_id, user)
    token = audio_svc.sign(db, user.id, p.id, scope=SCOPE)
    base = _origin(request, origin)
    chosen = [e for e in p.episodes if lesson is None or e.idx == lesson]
    if lesson is None and not _oldest_first(db, user.id, p.id):
        chosen.reverse()
    if not chosen:
        raise HTTPException(404, "No such episode")
    name = audio_svc.one_line(p.title) or f"Podcast {p.id}"
    lines = ["#EXTM3U", f"#PLAYLIST:{name}"]
    for e in chosen:
        kind = "video" if (media == "video" and e.video_rel) or not e.audio_rel else "audio"
        rel = e.video_rel if kind == "video" else e.audio_rel
        lines.append(f"#EXTINF:{int(round(e.duration_s)) or -1},{audio_svc.one_line(e.title)}")
        lines.append(f"{base}/api/pcast/{token}/{p.id}/{e.idx}/{kind}/{quote(rel or '')}")
    label = name if lesson is None else f"{name} - {audio_svc.one_line(chosen[0].title)}"
    safe = "".join(ch for ch in label if ch not in '\\/:*?"<>|')[:120] or "podcast"
    disposition = f"attachment; filename=\"podcast-{p.id}.m3u\"; filename*=UTF-8''{quote(safe)}.m3u"
    return Response(content=("\r\n".join(lines) + "\r\n").encode("utf-8"), media_type="audio/x-mpegurl",
                    headers={"Content-Disposition": disposition, "Cache-Control": "no-store"})


# --- progress, listened marks, order -------------------------------------------------------------------------

class ProgressIn(BaseModel):
    """The video player's body (components/VideoPlayer.tsx), also sent for an audio episode."""
    lesson: int = Field(ge=0, le=100000)
    key: str | None = Field(default=None, max_length=32)
    position: float = Field(ge=0, le=10**7)
    duration: float | None = Field(default=None, ge=0, le=10**7)
    completed: bool | None = None
    age: float | None = Field(default=None, ge=0, le=10**9)  # a save sent late: how many seconds ago
    based_on: reading_places.StartedFrom = None  # the place this player started from (services/reading_places.py)


def _progress_answer(db: Session, p: Podcast, user: User, r: PodcastProgress) -> dict:
    return {"position": r.position, "completed": r.completed, "updated_at": reading_places.stamp(r.updated_at),
            "progress": _progress_summary(p, _rows(db, user.id, [p.id]).get(p.id))}


@router.post("/podcasts/{podcast_id}/progress")
@saved_at_once
def save_progress(podcast_id: PathId, body: ProgressIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Where the user is in one episode (its audio and its video share it). The server's clock stamps it (``age``:
    a save sent later); a finished episode stays finished unless ``completed`` false is sent."""
    p = _get(db, podcast_id, user)
    e = _pick(p, body.lesson, key=body.key)
    if not e.duration_s and body.duration and body.duration > 0:
        e.duration_s = round(body.duration, 3)  # the browser knows it now
        p.duration_s = sum(x.duration_s for x in p.episodes)
    at = utcnow() - timedelta(seconds=body.age) if body.age is not None else utcnow()
    r = db.scalar(select(PodcastProgress).where(PodcastProgress.user_id == user.id,
                                                PodcastProgress.podcast_id == p.id, PodcastProgress.key == e.key))
    if r is not None and body.age is not None and r.updated_at and r.updated_at > at:
        return {"kept": True, "position": r.position, "completed": r.completed}
    if r is not None and body.age is None and reading_places.moved_elsewhere(r.updated_at, body.based_on):
        return _progress_answer(db, p, user, r) | reading_places.ELSEWHERE  # heard on another device since
    if r is None:
        r = PodcastProgress(user_id=user.id, podcast_id=p.id, key=e.key)
        db.add(r)
    r.position = body.position
    r.completed = body.completed if body.completed is not None else bool(r.completed)
    r.updated_at = at
    db.commit()
    return _progress_answer(db, p, user, r)


class ListenedIn(BaseModel):
    listened: bool
    key: str | None = Field(default=None, max_length=32)


@router.post("/podcasts/{podcast_id}/episodes/{idx}/listened")
@saved_at_once
def set_listened(podcast_id: PathId, idx: int, body: ListenedIn, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    """The tick on an episode: listened (or watched) / not yet. Not yet: from its start again."""
    p = _get(db, podcast_id, user)
    e = _pick(p, idx, key=body.key)
    r = db.scalar(select(PodcastProgress).where(PodcastProgress.user_id == user.id,
                                                PodcastProgress.podcast_id == p.id, PodcastProgress.key == e.key))
    if r is None:
        r = PodcastProgress(user_id=user.id, podcast_id=p.id, key=e.key, position=0.0)
        db.add(r)
    r.completed, r.updated_at = body.listened, utcnow()
    if not body.listened:
        r.position = 0.0
    db.commit()
    return _progress_answer(db, p, user, r)


class ViewIn(BaseModel):
    oldest_first: bool


@router.put("/podcasts/{podcast_id}/view")
def set_view(podcast_id: PathId, body: ViewIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The user's episode order of this podcast: newest first (the default) or oldest first."""
    p = _get(db, podcast_id, user)
    row = db.scalar(select(PodcastView).where(PodcastView.user_id == user.id, PodcastView.podcast_id == p.id))
    if row is None:
        row = PodcastView(user_id=user.id, podcast_id=p.id)
        db.add(row)
    row.oldest_first = body.oldest_first
    db.commit()
    return {"ok": True, "oldest_first": row.oldest_first}


# --- editing, extract, delete video, trash, Dump -----------------------------------------------------------------

class EditIn(BaseModel):
    title: str | None = Field(default=None, max_length=512)
    author: str | None = Field(default=None, max_length=512)
    description: str | None = Field(default=None, max_length=20000)


@router.patch("/podcasts/{podcast_id}")
def edit_podcast(podcast_id: PathId, body: EditIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Title, host and description as the user typed them: kept across rescans (locked)."""
    p = _get(db, podcast_id, user)
    changed = []
    if body.title is not None:
        title = audio_svc.one_line(body.title)
        if not title:
            raise HTTPException(400, "The title cannot be empty")
        p.title = title
        changed.append("title")
    if body.author is not None:
        p.author = audio_svc.one_line(body.author) or None
        changed.append("author")
    if body.description is not None:
        p.description = body.description.strip() or None
        changed.append("description")
    svc.lock(p, changed)
    p.updated_at = utcnow()
    if ("title" in changed or "author" in changed) and p.cover_source == "placeholder":
        svc.store_cover(p, None)  # the drawn cover shows the title (its address names updated_at)
    db.commit()
    return detail(db, p, user)


def _file_op(db: Session, user: User, fn):
    db.commit()
    try:
        with audit.actor(user.username):
            return _locked_files(fn)
    except (DumpBusy, FilesBusy, svc.Busy, audio_svc.Busy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None


class ExtractIn(BaseModel):
    keys: list[str] | None = Field(default=None, max_length=5000)  # episode keys (``episode_key``); None = every


@router.post("/podcasts/{podcast_id}/extract")
def extract(podcast_id: PathId, body: ExtractIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Extract the audio" of one episode, some, or every video episode without audio (a job on the media lane)."""
    p = _get(db, podcast_id, user)
    if p.library.is_dump:
        raise HTTPException(400, "Accept the podcast into the library first")
    keys = None
    if body.keys is not None:
        by = {episode_key(e): e.key for e in p.episodes}
        keys = [by[k] for k in body.keys if k in by]
    try:
        job_id = svc.queue_extract(db, p, keys)
    except svc.Busy as exc:
        raise HTTPException(409, str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    with audit.actor(user.username):
        audit.record("extract audio queued", None, p.title, p.path, None, podcast=p.id,
                     episodes=len(keys) if keys is not None else "all")
    return {"ok": True, "job_id": job_id}


class EpisodeIn(BaseModel):
    key: str | None = Field(default=None, max_length=32)


@router.post("/podcasts/{podcast_id}/episodes/{idx}/delete-video")
def delete_video(podcast_id: PathId, idx: int, body: EpisodeIn, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    """"Delete the video, keep the audio": the episode's video into the trash, only while the app's verified extract
    of it is on disk (400 otherwise). Restorable from the trash."""
    p = _get(db, podcast_id, user)
    e = _pick(p, idx, key=body.key)
    item = _file_op(db, user, lambda: svc.trash_video(db, p, e))
    return {"ok": True, "trash_id": item.id, "podcast": detail(db, p, user)}


@router.post("/podcasts/{podcast_id}/episodes/{idx}/hide")
def hide_episode(podcast_id: PathId, idx: int, body: EpisodeIn, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    """An in-place podcast's episode hidden in the app (database only; shown again from the trash page)."""
    from ..services.hidden_media import hide_episode as hide
    from ..services.write_guard import InPlaceRefused

    p = _get(db, podcast_id, user)
    if not p.library.in_place:
        raise InPlaceRefused("Only an in-place library hides single episodes")
    e = _pick(p, idx, key=body.key)
    with audit.actor(user.username):
        item = hide(db, p, e.key, e.title or e.key)
    return {"ok": True, "trash_id": item.id, "podcast": detail(db, p, user)}


@router.post("/podcasts/{podcast_id}/trash")
def trash_podcast(podcast_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    p = _get(db, podcast_id, user)
    reason = "dump" if p.library.is_dump else "manual"
    item = _file_op(db, user, lambda: svc.trash(db, p, reason))
    return {"ok": True, "trash_id": item.id}


@router.get("/podcasts/{podcast_id}/trash-preview")
def trash_preview(podcast_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return svc.trash_preview(_get(db, podcast_id, user))


@router.put("/podcasts/{podcast_id}/upload")
async def upload_episode(podcast_id: PathId, request: Request, name: str, mtime: float | None = None,
                         db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """An episode file dropped onto the podcast: streamed into its folder, never over a file ("name (2).ext"), with
    the upload size and free-space checks; the podcast is read again."""
    filename = clean_name(name)
    if not filename or not svc.is_episode(filename):
        raise HTTPException(400, "Only audio and video files can be added as episodes")
    stem, ext = Path(filename).stem, Path(filename).suffix

    def prepare() -> tuple[Path, str]:
        p = _get(db, podcast_id, user)
        if p.missing:
            raise HTTPException(400, "The podcast's folder is missing")
        folder, username = Path(p.path), user.username
        db.rollback()
        return folder, username

    folder, username = await run_in_threadpool(prepare)
    part, size = await receive(db, request, folder, mtime)

    def finish():
        with audit.actor(username):
            with locks.files_for_request():
                if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
                    raise DumpBusy(locks.DUMP_BUSY)
                try:
                    p = db.get(Podcast, podcast_id, populate_existing=True)
                    if p is None or p.trashed or p.missing or Path(p.path) != folder:
                        raise ValueError("The podcast moved or went to the trash meanwhile")
                    target = publish_upload(part, folder, stem, ext)
                    audit.record("upload episode", None, target.name, None, target, podcast=podcast_id)
                    svc.refresh(db, p)
                    return {"ok": True, "name": target.name, "size": size}
                finally:
                    locks.DUMP_LOCK.release()

    try:
        return await run_in_threadpool(finish)
    except (DumpBusy, FilesBusy) as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except OSError as exc:
        log.warning("Upload of %s to podcast %s failed: %s", filename, podcast_id, exc)
        raise HTTPException(400, "The file could not be saved into the podcast") from None
    finally:
        await discard(part)


@router.get("/dump/podcasts")
def dump_podcasts(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Podcasts waiting in Dump/Podcasts, with where an accept would put them."""
    rows = db.scalars(select(Podcast).join(Library, Library.id == Podcast.library_id)
                      .where(Library.is_dump.is_(True), Podcast.trashed.is_(False), Podcast.missing.is_(False))
                      .order_by(Podcast.path))
    target = svc.podcast_library(db)
    out = []
    for p in rows:
        dest = svc.destination(db, p)
        try:
            rel = str(Path(p.path).relative_to(p.library.path))
        except ValueError:
            rel = Path(p.path).name
        videos = sum(1 for e in p.episodes if e.video_rel)
        out.append(summary(p) | {"rel_path": rel, "error": p.error, "video_count": videos,
                                 "destination": str(dest) if dest else None, "locked": sorted(svc.locked(p))})
    return {"items": out, "library": {"id": target.id, "name": target.name} if target else None,
            "folder": svc.DUMP_FOLDER_NAME}


@router.post("/dump/podcasts/{podcast_id}/accept")
def accept_podcast(podcast_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    p = _get(db, podcast_id, user)
    _file_op(db, user, lambda: svc.accept(db, p))
    from .. import watcher

    watcher.expect([p.path])
    return detail(db, p, user)
