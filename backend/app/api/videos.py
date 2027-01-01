"""Training videos API: course lists, detail, lesson streaming with HTTP Range, subtitles as
WebVTT, M3U for external players (signed addresses like audiobooks', scope "video"), per-lesson progress, attachments
(signed folder address: viewed in a tab under a sandbox policy or downloaded; ZIP lists and single members; upload by
drag and drop; trash; move between chapters), Dump intake, trash, links to books. Domain logic: services/videos.py,
services/video_links.py."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats, jobs, locks
from ..db import get_db, saved_at_once
from ..locks import DumpBusy, FilesBusy
from ..models import KIND_VIDEO, Comic, Library, User, VideoCourse, VideoProgress, utcnow
from ..security import current_user, require_admin
from ..services import audiobooks as audio_svc
from ..services import reading_places
from ..services import video_categories as categories
from ..services import video_links as links
from ..services import videos as svc
from ..services.dump_search import fold
from ..services.upload_guard import clean_name, discard, publish_upload, receive
from ..services.library_caps import capabilities
from .audiobooks import _locked_files, _origin
from .common import DbId, PathId, cover_url as comic_cover_url

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["videos"])

IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}
NOT_FOUND = "Course not found"
SCOPE = "video"


def _get(db: Session, course_id: int, user: User, *, allow_trashed: bool = False) -> VideoCourse:
    c = db.get(VideoCourse, course_id)
    if c is None or (c.trashed and not allow_trashed):
        raise HTTPException(404, NOT_FOUND)
    lib = c.library
    if not user.is_admin and (lib.is_dump or not lib.enabled or lib.kind != KIND_VIDEO):
        raise HTTPException(404, NOT_FOUND)
    return c


def _rows(db: Session, user_id: int, ids: list[int]) -> dict[int, list[VideoProgress]]:
    out: dict[int, list[VideoProgress]] = {}
    if not ids:
        return out
    for p in db.scalars(select(VideoProgress).where(VideoProgress.user_id == user_id,
                                                    VideoProgress.course_id.in_(ids))):
        out.setdefault(p.course_id, []).append(p)
    return out


def _progress_summary(c: VideoCourse, rows: list[VideoProgress] | None,
                      rels: dict[str, int] | None = None) -> dict | None:
    """``rels``: the course's lesson paths -> idx when the caller read them for a whole list (0.90: no lesson load
    per course)."""
    if not rows:
        return None
    if rels is None:
        rels = {x.rel_path: x.idx for x in c.lessons}
    mine = [p for p in rows if p.rel_path in rels]
    if not mine:
        return None
    done = sum(1 for p in mine if p.completed)
    last = max(mine, key=lambda p: p.updated_at)
    total = c.lesson_count or len(rels)
    return {"done": done, "total": total, "share": min(1.0, done / total) if total else 0.0,
            "completed": total > 0 and done >= total, "last_lesson": rels[last.rel_path],
            "last_position": last.position, "updated_at": last.updated_at.isoformat() + "Z"}


def summary(c: VideoCourse, rows: list[VideoProgress] | None = None, *, cover_default: str | None = None,
            rels: dict[str, int] | None = None) -> dict:
    """``cover_default`` (the admin's cover mode) and ``rels`` (``lesson_paths``): read once for a whole list."""
    return {"id": c.id, "title": c.title, "author": c.author, "lesson_count": c.lesson_count,
            "chapter_count": len(svc.chapters_of(c)), "duration_s": c.duration_s, "total_size": c.total_size,
            "cover_url": svc.cover_url(c, cover_default), "library_id": c.library_id, "is_dump": c.library.is_dump,
            "added_at": c.added_at.isoformat() + "Z" if c.added_at else None, "missing": c.missing,
            "category": c.category, "progress": _progress_summary(c, rows, rels)}


def lesson_paths(db: Session, course_ids) -> dict[int, dict[str, int]]:
    """0.90: course id -> {lesson rel_path: idx} in one query (a list's progress summaries; was a lesson load per
    course)."""
    from ..models import VideoLesson

    out: dict[int, dict[str, int]] = {}
    ids = sorted(set(course_ids))
    for i in range(0, len(ids), 500):
        for cid, rel, idx in db.execute(select(VideoLesson.course_id, VideoLesson.rel_path, VideoLesson.idx)
                                        .where(VideoLesson.course_id.in_(ids[i:i + 500]))):
            out.setdefault(cid, {})[rel] = idx
    return out


def summaries(db: Session, courses: list[VideoCourse], progress: dict[int, list[VideoProgress]]) -> list[dict]:
    """0.90: ``summary`` of a list: the cover setting read once, the lessons of courses with progress in one query."""
    from ..services import video_thumbs

    default = video_thumbs.default_mode(db)
    rels = lesson_paths(db, [c.id for c in courses if progress.get(c.id)])
    return [summary(c, progress.get(c.id), cover_default=default, rels=rels.get(c.id, {})) for c in courses]


def _lesson_key(x) -> str:
    """One lesson's file as it is (path, size, date): an address made before a rescan finds the same file again."""
    from ..services.video_thumbs import lesson_key

    return lesson_key(x)


def _book_dict(db: Session, b: Comic) -> dict:
    names = links.book_authors(db, [b]).get(b.id, [])
    return {"id": b.id, "title": links.book_title(b), "author": names[0] if names else None, "year": b.year,
            "cover_url": comic_cover_url(b), "series_id": b.series_id, "file_ext": b.file_ext}


def files_base(db: Session, c: VideoCourse, user: User) -> str:
    token = audio_svc.sign(db, user.id, c.id, days=svc.FILE_LINK_DAYS, scope=SCOPE)
    return f"/api/vfile/{token}/{c.id}/"


def detail(db: Session, c: VideoCourse, user: User) -> dict:
    import json

    from ..services import video_sub_files, video_subtitles, video_thumbs

    rows = _rows(db, user.id, [c.id]).get(c.id, [])
    cover_default = video_thumbs.default_mode(db)
    by_rel = {p.rel_path: p for p in rows}
    generated = video_subtitles.generated_paths(db, c) if user.is_admin else {}
    yt_auto = video_subtitles.auto_paths(db, c)  # "YT auto" / "YT translation" tracks, for every viewer
    thumbs = video_thumbs.state(c)  # 0.90: parsed once, not once per lesson
    embedded = video_subtitles.embedded_map(c)
    own_titles = svc.own_titles(c)
    lessons = []
    for x in c.lessons:
        key = _lesson_key(x)
        try:
            subs = json.loads(x.subtitles_json or "[]")
        except ValueError:
            subs = []
        p = by_rel.get(x.rel_path)
        lessons.append({
            "idx": x.idx, "chapter": x.chapter, "title": x.title, "duration_s": x.duration_s, "size": x.size,
            "ext": svc.ext_of(x.rel_path), "mime": svc.mime_of(x.rel_path), "key": key,
            "name": Path(x.rel_path).name, "rel_path": x.rel_path,
            "title_own": x.rel_path in own_titles,  # the user's title, else the one from the file's name
            "url": f"/api/videos/{c.id}/lessons/{x.idx}?v={key}",
            # the frame thumbnail (null: "name" mode, not made yet, or the file could not be read)
            "thumb_url": f"/api/videos/{c.id}/lessons/{x.idx}/thumb?v={key}"
            if video_thumbs.thumb_key(c, x, cover_default, thumbs) else None,
            # 0.90: the thumbnail job found no video stream in the file (an audio lesson)
            "audio_only": svc.is_audio(x.rel_path) or video_thumbs.audio_only(c, x, thumbs),
            "subtitles": [{"n": i, "lang": s.get("lang") or "", "name": Path(s.get("rel_path") or "").name,
                           # the language the label names ("en" for "en-US", "English" or "en.2"), "" when none
                           "code": video_sub_files.language_of(s.get("lang") or ""),
                           "url": f"/api/videos/{c.id}/lessons/{x.idx}/subtitles/{i}.vtt?v={key}",
                           "srt_url": f"/api/videos/{c.id}/lessons/{x.idx}/subtitles/{i}.srt?v={key}",
                           "generated": (s.get("rel_path") or "") in generated,
                           "source": generated.get(s.get("rel_path") or ""),
                           "yt_auto": yt_auto.get(s.get("rel_path") or "") == "youtube_auto",
                           "yt_translated": yt_auto.get(s.get("rel_path") or "") == "youtube_translated"}
                          for i, s in enumerate(subs)],
            # subtitle streams inside the file, as the last subtitle job's probe found them (else null)
            "embedded": video_subtitles.embedded_of(c, x, embedded),
            "progress": {"position": p.position, "completed": p.completed,
                         "updated_at": p.updated_at.isoformat() + "Z"} if p else None,
        })
    base = files_base(db, c, user) if c.is_folder else None
    attachments, truncated = svc.attachments_of(c)
    atts = []
    for a in attachments:
        rel = a["rel_path"]
        name = Path(rel).name
        url = f"{base}{quote(rel)}" if base else None
        atts.append({"path": rel, "name": name, "folder": str(Path(rel).parent) if "/" in rel else "",
                     "size": a.get("size") or 0, "ext": svc.ext_of(name), "kind": svc.view_kind(name),
                     "chapter": a.get("chapter"), "url": url, "download_url": f"{url}?download=1" if url else None})
    from ..services import own_files

    out = summary(c, rows) | {
        "has_notes": user.is_admin and own_files.has_notes(db, own_files.KIND_VIDEO, c.id),  # 0.90 (database only)
        "description": c.description, "is_folder": c.is_folder, "error": c.error, "trashed": c.trashed,
        "library_name": c.library.name, "capabilities": capabilities(c.library), "locked": sorted(svc.locked(c)), "stamp": c.stamp,
        "lesson_order": c.lesson_order, "lesson_order_auto": svc.auto_order(c),
        # subtitles from the local Whisper server (services/video_subtitles.py)
        "subtitle_language": c.subtitle_language,
        # the course cover: the course's choice (null = as in the settings), the settings' default, and
        # where the picture comes from ("folder" wins over both)
        "cover_mode": c.cover_mode, "cover_mode_default": cover_default, "cover_source": c.cover_source,
        "subtitles_zip_url": f"/api/videos/{c.id}/subtitles.zip",
        "chapters": [{"idx": i, "title": ch.get("title") or "", "folder": ch.get("folder") or ""}
                     for i, ch in enumerate(svc.chapters_of(c))],
        "lessons": lessons, "attachments": atts, "attachments_truncated": truncated, "files_base": base,
        "path": c.path if user.is_admin else None,
    }
    if user.is_admin or not c.library.is_dump:
        found = links.links_for_course(db, c, suggest=user.is_admin)
        ids = found["linked"] + [s["book_id"] for s in found["suggested"]]
        books = {b.id: b for b in db.scalars(links.books_query().where(Comic.id.in_(ids)))} if ids else {}
        out["books"] = [_book_dict(db, books[i]) for i in found["linked"] if i in books]
        out["book_suggestions"] = [s | {"book": _book_dict(db, books[s["book_id"]])}
                                   for s in found["suggested"] if s["book_id"] in books]
    if user.is_admin:
        cfg = video_subtitles.settings(db)
        out["whisper"] = {"configured": video_subtitles.configured(cfg), "ffmpeg": video_subtitles.ffmpeg_path() is not None,
                          "default_language": cfg.get("language") or ""}
        from ..services import video_youtube  # "Find on YouTube and download subtitles"

        out["youtube"] = {"available": video_youtube.available()}
        out["thumbs"] = {"ffmpeg": video_thumbs.ffmpeg_path() is not None,
                         "pending": video_thumbs.needs_work(c, cover_default)}
    if c.library.is_dump and user.is_admin:
        dest = svc.destination(db, c)
        out["destination"] = str(dest) if dest else None
    if user.is_admin:  # the AI's category proposal waiting for the user (null: none)
        from ..services import video_category_ai

        out["category_ai"] = video_category_ai.shown(c, categories.category_list(db))
    return out


# --- lists ---------------------------------------------------------------------------------------------------

@router.get("/videos")
def list_videos(library_id: int | None = None, q: str = "", sort: str = "title", offset: int = 0, limit: int = 60,
                category: str | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """``category``: a name of the user's list (case and diacritics ignored), "none" = courses without one."""
    query = links.visible_courses(db, admin=user.is_admin)
    if library_id:
        query = query.where(VideoCourse.library_id == library_id)
    else:
        query = query.where(VideoCourse.library.has(Library.is_dump.is_(False)))
    items = list(db.scalars(query))
    if category:
        if category == "none":
            items = [c for c in items if not c.category]
        else:
            key = categories.fold(category)
            items = [c for c in items if c.category and categories.fold(c.category) == key]
    if q.strip():
        words = fold(q).split()
        items = [c for c in items if all(w in fold(f"{c.title} {c.author or ''}") for w in words)]
    progress = _rows(db, user.id, [c.id for c in items])

    def last(c):
        rows = progress.get(c.id)
        return max(p.updated_at for p in rows) if rows else datetime.min

    if sort == "author":
        items.sort(key=lambda c: (fold(c.author or "~"), fold(c.title)))
    elif sort == "added_desc":
        items.sort(key=lambda c: c.added_at or datetime.min, reverse=True)
    elif sort == "recent":
        items.sort(key=last, reverse=True)
    else:
        items.sort(key=lambda c: fold(c.title))
    limit = max(1, min(limit, 500))
    page = items[max(0, offset): max(0, offset) + limit]
    from ..services import own_files  # 0.90: the user's notes marker (database only)

    noted = own_files.noted_ids(db, own_files.KIND_VIDEO, [c.id for c in page]) if user.is_admin else set()
    return {"total": len(items), "items": [s | {"has_notes": c.id in noted}
                                           for c, s in zip(page, summaries(db, page, progress))]}


@router.get("/videos/home")
def videos_home(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Home's shelves: watching now (started, not every lesson finished) and recently added."""
    items = list(db.scalars(links.visible_courses(db, admin=False)))
    progress = _rows(db, user.id, [c.id for c in items])
    rels = lesson_paths(db, [c.id for c in items if progress.get(c.id)])
    started = []
    for c in items:
        s = _progress_summary(c, progress.get(c.id), rels.get(c.id, {}))
        if s and not s["completed"]:
            started.append((s["updated_at"], c))
    started.sort(key=lambda t: t[0], reverse=True)
    recent = sorted(items, key=lambda c: c.added_at or datetime.min, reverse=True)[:12]
    return {"continue": summaries(db, [c for _u, c in started[:12]], progress),
            "recent": summaries(db, recent, progress)}


@router.get("/videos/{course_id}")
def get_course(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return detail(db, _get(db, course_id, user), user)


@router.get("/videos/{course_id}/cover")
def get_cover(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from ..services import video_thumbs

    c = _get(db, course_id, user, allow_trashed=True)
    shown = svc.shown_cover(c)  # the frame cover when wanted and made
    try:
        data = shown.read_bytes()
    except OSError:
        raise HTTPException(404, "No cover") from None
    frame = video_thumbs.cover_key(c)
    if frame and shown != video_thumbs.cover_frame_file(c.id, frame):  # 0.90: a frame cover's address, its file gone:
        return Response(content=data, media_type="image/webp",  # the placeholder is never cached under it
                        headers={"Cache-Control": "private, no-cache"})
    return Response(content=data, media_type="image/webp", headers=IMMUTABLE)


@router.get("/videos/{course_id}/lessons/{idx}/thumb")
def get_lesson_thumb(course_id: PathId, idx: int, v: str | None = None, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    """A lesson's frame thumbnail (``v`` = the lesson key: a changed file gets a new address)."""
    from ..services import video_thumbs

    c = _get(db, course_id, user)
    lesson = _pick(c, idx, key=v)
    key = video_thumbs.thumb_key(c, lesson)
    if key is None:
        raise HTTPException(404, "No thumbnail")
    try:
        data = video_thumbs.lesson_file(c.id, key).read_bytes()
    except OSError:
        raise HTTPException(404, "No thumbnail") from None
    return Response(content=data, media_type="image/webp", headers=IMMUTABLE)


@router.post("/videos/{course_id}/covers/regenerate")
def regenerate_covers(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Regenerate covers" on a course: its frame cover and lesson thumbnails again (the media
    lane, the user's tier). 409 without ffmpeg."""
    from ..services import video_thumbs

    c = _get(db, course_id, user)
    job_id = video_thumbs.queue([c.id], force=True, by_owner=True)
    if job_id is None:
        raise HTTPException(409, video_thumbs.FFMPEG_MISSING)
    return {"ok": True, "job_id": job_id}


# --- streaming ------------------------------------------------------------------------------------------------

def _pick(c: VideoCourse, idx: int, *, key: str | None = None, name: str | None = None):
    lesson = next((x for x in c.lessons if x.idx == idx), None)
    if key and (lesson is None or _lesson_key(lesson) != key):
        lesson = next((x for x in c.lessons if _lesson_key(x) == key), None)
    elif name is not None and (lesson is None or Path(lesson.rel_path).name != name):
        same = [x for x in c.lessons if Path(x.rel_path).name == name]
        lesson = same[0] if len(same) == 1 else None
    if lesson is None:
        raise HTTPException(404, "No such lesson (the course changed: reload it or download the playlist again)")
    return lesson


def _inside_course(c: VideoCourse, rel: str) -> Path:
    if c.missing:
        raise HTTPException(404, "No such file")
    root = Path(c.path) if c.is_folder else Path(c.path).parent  # a loose video: its subtitles lie next to it
    if ".." in Path(rel).parts or Path(rel).is_absolute():
        raise HTTPException(404, "No such file")
    return root / rel


def _lesson_path(c: VideoCourse, lesson) -> Path:
    path = _inside_course(c, lesson.rel_path)
    if not path.is_file():
        raise HTTPException(404, "The file is missing from disk")
    return path


def _stream(request: Request, path: Path, mime: str) -> FileResponse:
    asked = request.headers.get("range", "")
    if request.method == "GET" and (not asked or asked.startswith("bytes=0-")):
        iostats.record("video_stream")  # one per playback start, not per range a player asks for
    return FileResponse(path, media_type=mime, headers={"Accept-Ranges": "bytes", "Cache-Control": "private, no-cache"})


@router.api_route("/videos/{course_id}/lessons/{idx}", methods=["GET", "HEAD"])
def stream_lesson(course_id: PathId, idx: int, request: Request, v: str | None = None, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    c = _get(db, course_id, user)
    lesson = _pick(c, idx, key=v)
    path, mime = _lesson_path(c, lesson), svc.mime_of(lesson.rel_path)
    db.close()
    return _stream(request, path, mime)


@router.api_route("/watch/{token}/{course_id}/{idx}/{name}", methods=["GET", "HEAD"])
def stream_signed(token: str, course_id: PathId, idx: int, name: str, request: Request, db: Session = Depends(get_db)):
    """An external player's address (from the M3U): the signed token names the user, the course and the expiry."""
    user = audio_svc.verify(db, token, course_id, scope=SCOPE)
    if user is None:
        raise HTTPException(403, "This link is not valid (expired or reset): download the playlist again")
    c = _get(db, course_id, user)
    lesson = _pick(c, idx, name=name)
    path, mime = _lesson_path(c, lesson), svc.mime_of(lesson.rel_path)
    db.close()
    return _stream(request, path, mime)


@router.get("/videos/{course_id}/lessons/{idx}/subtitles/{n}.vtt")
def subtitles(course_id: PathId, idx: int, n: int, v: str | None = None, db: Session = Depends(get_db),
              user: User = Depends(current_user)):
    """A lesson's subtitles as WebVTT (an SRT converted on the fly)."""
    import json

    c = _get(db, course_id, user)
    lesson = _pick(c, idx, key=v)
    try:
        subs = json.loads(lesson.subtitles_json or "[]")
    except ValueError:
        subs = []
    if not 0 <= n < len(subs):
        raise HTTPException(404, "No such subtitles")
    _inside_course(c, subs[n]["rel_path"])  # checks the relative path
    from ..services.video_subtitles import sub_file

    path = sub_file(c, subs[n]["rel_path"])
    try:
        if path.stat().st_size > svc.SUBTITLE_MAX:
            raise HTTPException(400, "The subtitle file is too big")
        data = path.read_bytes()
    except OSError:
        raise HTTPException(404, "The file is missing from disk") from None
    iostats.record("file_read")
    return Response(svc.to_vtt(data, svc.ext_of(path)).encode("utf-8"), media_type="text/vtt; charset=utf-8",
                    headers={"Cache-Control": "private, no-cache"})


@router.get("/videos/{course_id}/playlist.m3u")
def playlist(course_id: PathId, request: Request, origin: str | None = None, chapter: int | None = None,
             lesson: int | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Extended M3U for VLC: the whole course, one chapter or one lesson ("Open in VLC" of a lesson the browser
    cannot play), addresses signed for this user and course, valid ``audiobooks.LINK_DAYS`` days."""
    c = _get(db, course_id, user)
    token = audio_svc.sign(db, user.id, c.id, scope=SCOPE)
    base = _origin(request, origin)
    chosen = [x for x in c.lessons if (chapter is None or x.chapter == chapter) and (lesson is None or x.idx == lesson)]
    if not chosen:
        raise HTTPException(404, "No such lesson")
    name = audio_svc.one_line(c.title) or f"Course {c.id}"
    lines = ["#EXTM3U", f"#PLAYLIST:{name}"]
    for x in chosen:
        lines.append(f"#EXTINF:{int(round(x.duration_s)) or -1},{audio_svc.one_line(x.title)}")
        lines.append(f"{base}/api/watch/{token}/{c.id}/{x.idx}/{quote(Path(x.rel_path).name)}")
    body = "\r\n".join(lines) + "\r\n"
    label = name if lesson is None else f"{name} - {audio_svc.one_line(chosen[0].title)}"
    safe = "".join(ch for ch in label if ch not in '\\/:*?"<>|')[:120] or "course"
    disposition = f"attachment; filename=\"course-{c.id}.m3u\"; filename*=UTF-8''{quote(safe)}.m3u"
    return Response(content=body.encode("utf-8"), media_type="audio/x-mpegurl",
                    headers={"Content-Disposition": disposition, "Cache-Control": "no-store"})


# --- progress ---------------------------------------------------------------------------------------------------

class ProgressIn(BaseModel):
    lesson: int = Field(ge=0, le=100000)
    key: str | None = Field(default=None, max_length=32)
    position: float = Field(ge=0, le=10**7)
    duration: float | None = Field(default=None, ge=0, le=10**7)  # what the browser learned (an unknown length)
    completed: bool | None = None
    age: float | None = Field(default=None, ge=0, le=10**9)  # a save sent late: how many seconds ago
    based_on: reading_places.StartedFrom = None  # the place this player started from (services/reading_places.py)


def _saved(p: VideoProgress) -> dict:
    return {"position": p.position, "completed": p.completed, "updated_at": reading_places.stamp(p.updated_at)}


@router.post("/videos/{course_id}/progress")
@saved_at_once
def save_progress(course_id: PathId, body: ProgressIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Where the user is in one lesson. The server's clock stamps it (``age``: a save sent later); a finished lesson
    stays finished unless ``completed`` false is sent (the tick on the course page). A lesson is
    finished ONLY when ``completed`` true is sent (the end-of-lesson card's "Yes", the tick, "Mark the course as
    watched"); a lesson played to its end without that stays in progress at its end position."""
    c = _get(db, course_id, user)
    lesson = _pick(c, body.lesson, key=body.key)
    duration = lesson.duration_s
    if not duration and body.duration and body.duration > 0:
        lesson.duration_s = round(body.duration, 3)  # the browser knows it now: the list and the M3U show it
        c.duration_s = sum(x.duration_s for x in c.lessons)
        duration = lesson.duration_s
    at = utcnow() - timedelta(seconds=body.age) if body.age is not None else utcnow()
    p = db.scalar(select(VideoProgress).where(VideoProgress.user_id == user.id, VideoProgress.course_id == c.id,
                                              VideoProgress.rel_path == lesson.rel_path))
    if p is not None and body.age is not None and p.updated_at and p.updated_at > at:
        return _saved(p) | {"kept": True}
    if p is not None and body.age is None and reading_places.moved_elsewhere(p.updated_at, body.based_on):
        return _saved(p) | reading_places.ELSEWHERE  # this lesson was watched on another device since: the player asks
    if p is None:
        p = VideoProgress(user_id=user.id, course_id=c.id, rel_path=lesson.rel_path)
        db.add(p)
    completed = body.completed if body.completed is not None else bool(p.completed)
    newly_done = completed and not p.completed
    p.position, p.completed, p.updated_at = body.position, completed, at
    if newly_done:
        from ..services import queue

        queue.settle(db, user.id)  # a course with every lesson finished leaves the read-later queue
    db.commit()
    return _saved(p) | {"progress": _progress_summary(c, _rows(db, user.id, [c.id]).get(c.id))}


class WatchedIn(BaseModel):
    watched: bool


@router.post("/videos/{course_id}/watched")
@saved_at_once
def set_watched(course_id: PathId, body: WatchedIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """"Mark the course as watched" / "Mark as not watched" for the current user. Watched: every
    lesson finished (positions kept: a lesson reopened at its end starts from 0 in the player). Not watched: the
    user's rows of the course go (every lesson from 0, the course leaves "Watching now")."""
    c = _get(db, course_id, user)
    rows = {p.rel_path: p for p in db.scalars(select(VideoProgress).where(
        VideoProgress.user_id == user.id, VideoProgress.course_id == c.id))}
    now = utcnow()
    if body.watched:
        for x in c.lessons:
            p = rows.get(x.rel_path)
            if p is None:
                p = VideoProgress(user_id=user.id, course_id=c.id, rel_path=x.rel_path, position=0.0)
                db.add(p)
            p.completed, p.updated_at = True, now
    else:
        for p in rows.values():
            db.delete(p)
    if body.watched:
        from ..services import queue

        queue.settle(db, user.id)  # a watched course leaves the read-later queue
    db.commit()
    return {"ok": True, "progress": _progress_summary(c, _rows(db, user.id, [c.id]).get(c.id))}


@router.delete("/videos/{course_id}/progress")
def clear_progress(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    c = _get(db, course_id, user)
    for p in db.scalars(select(VideoProgress).where(VideoProgress.user_id == user.id, VideoProgress.course_id == c.id)):
        db.delete(p)
    db.commit()
    return {"ok": True}


# --- editing, trash, Dump -----------------------------------------------------------------------------------------

class EditIn(BaseModel):
    title: str | None = Field(default=None, max_length=512)
    author: str | None = Field(default=None, max_length=512)
    description: str | None = Field(default=None, max_length=20000)
    # a name of the user's list ("" = none); the choice locks "category" against the AI
    category: str | None = Field(default=None, max_length=200)
    # "auto" | "name" | "date" | "manual" (+ ``lesson_order_paths``: lesson paths in order)
    lesson_order: str | None = Field(default=None, max_length=16)
    lesson_order_paths: list[str] | None = Field(default=None, max_length=20000)
    # a category not on the list is added to it on Save (the AI's "new category" proposal, kept)
    create_category: bool = False
    # the language subtitles of this course are made in ("" = the default: automatic or the
    # setting's language); the choice locks "subtitle_language"
    subtitle_language: str | None = Field(default=None, max_length=8)
    # the course cover: "frame" | "name", "" or null = as in the settings (unlocks "cover_mode")
    cover_mode: str | None = Field(default=None, max_length=16)


@router.patch("/videos/{course_id}")
def edit_course(course_id: PathId, body: EditIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    sent = body.model_dump(exclude_unset=True)
    order = sent.pop("lesson_order", None) if "lesson_order" in sent else False
    paths = sent.pop("lesson_order_paths", None)
    create = bool(sent.pop("create_category", False))
    if "category" in sent:
        try:
            sent["category"] = categories.owner_value(db, sent["category"], create=create)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from None
    if "subtitle_language" in sent:
        from ..services import video_subtitles

        try:
            sent["subtitle_language"] = video_subtitles.clean_language(sent["subtitle_language"]) or None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    cover_mode = sent.pop("cover_mode", False) if "cover_mode" in sent else False
    if cover_mode is not False:
        from ..services import video_thumbs

        cover_mode = (cover_mode or "").strip() or None
        if cover_mode is not None and cover_mode not in video_thumbs.MODES:
            raise HTTPException(400, "Cover: a frame of the first lesson, from the name, or as in the settings")
    if "category" in sent:  # the user's pick decides a waiting AI proposal
        from ..services import video_category_ai

        video_category_ai.on_owner_choice(c, sent["category"])
    for name, value in sent.items():
        if isinstance(value, str):
            value = value.strip() or None
        if name == "title" and not value:
            raise HTTPException(400, "The title cannot be empty")
        setattr(c, name, value)
    svc.lock(c, sent)
    if cover_mode is not False:
        c.cover_mode = cover_mode
        if cover_mode is None:
            svc.unlock(c, ["cover_mode"])
        else:
            svc.lock(c, ["cover_mode"])
    c.updated_at = utcnow()
    db.commit()
    if ("title" in sent or "author" in sent) and c.cover_source != "folder":
        svc.store_cover(c, None)  # 0.90: the placeholder is drawn from the title and author: drawn again
    if cover_mode is not False:
        from ..services import video_thumbs

        if video_thumbs.needs_work(c):
            video_thumbs.queue([c.id], by_owner=True)
    if order is not False:
        try:
            svc.set_order(db, c, order, paths)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from None
    return detail(db, c, user)


class LessonIn(BaseModel):
    key: str | None = Field(default=None, max_length=32)
    title: str = Field(default="", max_length=512)  # "" = the title from the file's name again


@router.patch("/videos/{course_id}/lessons/{idx}")
def edit_lesson(course_id: PathId, idx: int, body: LessonIn, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    """The user's title of one lesson (kept across rescans); the file on disk keeps its name."""
    c = _get(db, course_id, user)
    lesson = _pick(c, idx, key=body.key)
    svc.rename_lesson(c, lesson.rel_path, body.title)
    db.commit()
    return detail(db, c, user)


@router.post("/videos/{course_id}/describe-ai")
def describe_ai(course_id: PathId, lang: str = "en", provider: str | None = None, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    """"AI description" in the Edit dialog: a description from the course's names and a category
    of the user's list. Nothing is saved: the dialog shows both and the user's Save writes them."""
    from ..services import video_describe
    from ..services.ai import AIError
    from ..settings_store import provider_chain

    c = _get(db, course_id, user)
    try:
        chain = provider_chain(db, provider, "pl" if lang == "pl" else "en")
        out = video_describe.propose(db, c, chain)
    except AIError as exc:
        raise HTTPException(400, str(exc)) from None
    if not out["description"] and not out["category"]:
        raise HTTPException(404, "The AI could not describe this course from its names")
    return out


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


@router.post("/videos/{course_id}/trash")
def trash_course(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    reason = "dump" if c.library.is_dump else "manual"
    item = _file_op(db, user, lambda: svc.trash(db, c, reason))
    return {"ok": True, "trash_id": item.id}


class LessonTrashIn(BaseModel):
    key: str | None = Field(default=None, max_length=32)


@router.post("/videos/{course_id}/lessons/{idx}/trash")
def trash_lesson(course_id: PathId, idx: int, body: LessonTrashIn, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    """One lesson (its video and its own subtitles) into the trash; restorable into its course.
    The course's only lesson is refused (400): trash the course instead."""
    c = _get(db, course_id, user)
    lesson = _pick(c, idx, key=body.key)
    item = _file_op(db, user, lambda: svc.trash_lesson(db, c, lesson))
    return {"ok": True, "trash_id": item.id, "course": detail(db, c, user)}


@router.get("/videos/{course_id}/trash-preview")
def trash_preview(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return svc.trash_preview(_get(db, course_id, user))


@router.get("/dump/videos")
def dump_videos(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Courses waiting in Dump/Videos, with where an accept would put them."""
    rows = db.scalars(select(VideoCourse).join(Library, Library.id == VideoCourse.library_id)
                      .where(Library.is_dump.is_(True), VideoCourse.trashed.is_(False), VideoCourse.missing.is_(False))
                      .order_by(VideoCourse.path))
    from ..services import video_thumbs

    from ..services import video_category_ai

    target = svc.video_library(db)
    default = video_thumbs.default_mode(db)  # 0.90: once, not per course
    names = categories.category_list(db)
    out = []
    for c in rows:
        dest = svc.destination(db, c)
        try:
            rel = str(Path(c.path).relative_to(c.library.path))
        except ValueError:
            rel = Path(c.path).name
        out.append(summary(c, cover_default=default) | {"rel_path": rel, "is_folder": c.is_folder, "error": c.error,
                                 "attachment_count": len(svc.attachments_of(c)[0]),
                                 "destination": str(dest) if dest else None, "locked": sorted(svc.locked(c)),
                                 # the AI's category proposal (the card's select shows it)
                                 "category_ai": video_category_ai.shown(c, names)})
    return {"items": out, "library": {"id": target.id, "name": target.name} if target else None,
            "folder": svc.DUMP_FOLDER_NAME}


@router.post("/dump/videos/{course_id}/accept")
def accept_course(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    _file_op(db, user, lambda: svc.accept(db, c))
    from .. import watcher

    watcher.expect([c.path])
    return detail(db, c, user)


# --- attachments --------------------------------------------------------------------------------------------------

def _disposition(kind: str, name: str) -> str:
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name) or "file"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


def _view_headers(name: str, download: bool) -> tuple[str, dict]:
    ext = svc.ext_of(name)
    mime = svc.VIEW_MIME.get(ext)
    headers = {"Cache-Control": "private, no-cache"}
    if download or mime is None:
        headers["Content-Disposition"] = _disposition("attachment", name)
        return "application/octet-stream", headers
    headers["Content-Disposition"] = _disposition("inline", name)
    if ext in svc.SANDBOXED:
        headers["Content-Security-Policy"] = svc.SANDBOX_CSP  # the security headers middleware keeps a policy that is there
    return mime, headers


@router.api_route("/vfile/{token}/{course_id}/{rel:path}", methods=["GET", "HEAD"])
def attachment_file(token: str, course_id: PathId, rel: str, request: Request, download: bool = False,
                    member: str | None = None, db: Session = Depends(get_db)):
    """An attachment through the course page's signed folder address (no cookie needed: an HTML page opened from it,
    which has no origin of its own under the sandbox, still shows the pictures next to it). ``member``: one file of a
    ZIP attachment, streamed (never extracted to disk)."""
    user = audio_svc.verify(db, token, course_id, scope=SCOPE)
    if user is None:
        raise HTTPException(403, "This link is not valid (expired): reload the course page")
    c = _get(db, course_id, user)
    path = svc.attachment_path(c, rel)
    if path is None:
        raise HTTPException(404, "No such attachment")
    db.close()
    iostats.record("file_read")
    if member is not None:
        return _zip_member(path, member, download)
    mime, headers = _view_headers(path.name, download)
    return FileResponse(path, media_type=mime, headers={**headers, "Accept-Ranges": "bytes"})


def _zip_member(path: Path, member: str, download: bool):
    import zipfile

    from ..services.archive import ArchiveError, _is_safe_member, check_member_size

    if svc.ext_of(path) != ".zip":
        raise HTTPException(400, "Not a ZIP")
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise HTTPException(400, "Not a readable ZIP") from None
    try:
        info = zf.getinfo(member)
    except KeyError:
        zf.close()
        raise HTTPException(404, "No such file in the ZIP") from None
    try:
        if info.is_dir() or not _is_safe_member(member) or info.flag_bits & 0x1:
            raise HTTPException(400, "This entry cannot be opened")
        check_member_size(member, info.file_size, svc.ZIP_MEMBER_MAX)
    except ArchiveError as exc:
        zf.close()
        raise HTTPException(400, str(exc)) from None
    except HTTPException:
        zf.close()
        raise
    name = Path(member).name or "file"
    mime, headers = _view_headers(name, download)

    def chunks():
        sent = 0
        try:
            with zf.open(info) as fh:
                while chunk := fh.read(256 * 1024):
                    sent += len(chunk)
                    if sent > info.file_size:
                        return  # never more than the archive says (zipfile checks the CRC too)
                    yield chunk
        except (zipfile.BadZipFile, OSError) as exc:
            log.info("ZIP member %s of %s unreadable: %s", member, path, exc)
        finally:
            zf.close()

    return StreamingResponse(chunks(), media_type=mime, headers={**headers, "Content-Length": str(info.file_size)})


@router.get("/videos/{course_id}/zip")
def zip_members(course_id: PathId, path: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The file list of a ZIP attachment (names, sizes, how each opens), never extracted."""
    c = _get(db, course_id, user)
    file = svc.attachment_path(c, path)
    if file is None or svc.ext_of(file) != ".zip":
        raise HTTPException(404, "No such attachment")
    db.close()
    return svc.zip_listing(file)


@router.put("/videos/{course_id}/attachments/upload")
async def upload_attachment(course_id: PathId, request: Request, name: str, chapter: int | None = None,
                            mtime: float | None = None, db: Session = Depends(get_db),
                            user: User = Depends(require_admin)):
    """A file dropped onto the course (``chapter`` absent) or onto a chapter: streamed into its attachments folder
    (made when missing), never over a file ("name (2).ext"), with the upload size and free-space checks."""
    filename = clean_name(name)
    if not filename:
        raise HTTPException(400, "The file has no name")
    stem, ext = (Path(filename).stem, Path(filename).suffix) if Path(filename).suffix else (filename, "")
    if len(ext) > 16:
        stem, ext = filename, ""

    def prepare() -> tuple[Path, str]:
        c = _get(db, course_id, user)
        try:
            folder = svc.attach_folder(c, chapter)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(400, str(exc)) from None
        username = user.username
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
                    c = db.get(VideoCourse, course_id, populate_existing=True)
                    if c is None or c.trashed or c.missing or not svc.audiobooks._inside(folder, Path(c.path)):
                        raise ValueError("The course moved or went to the trash meanwhile")
                    target = publish_upload(part, folder, stem, ext)
                    audit.record("upload attachment", None, target.name, None, target, video=course_id)
                    svc.refresh(db, c)
                    return {"ok": True, "name": target.name, "path": target.relative_to(c.path).as_posix(),
                            "size": size}
                finally:
                    locks.DUMP_LOCK.release()

    try:
        return await run_in_threadpool(finish)
    except (DumpBusy, FilesBusy) as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except OSError as exc:
        log.warning("Upload of %s to course %s failed: %s", filename, course_id, exc)
        raise HTTPException(400, "The file could not be saved into the course") from None
    finally:
        await discard(part)


class AttachmentIn(BaseModel):
    path: str = Field(min_length=1, max_length=2048)
    chapter: int | None = Field(default=None, ge=0, le=100000)


@router.post("/videos/{course_id}/attachments/trash")
def trash_attachment(course_id: PathId, body: AttachmentIn, db: Session = Depends(get_db),
                     user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    item = _file_op(db, user, lambda: svc.trash_attachment(db, c, body.path))
    return {"ok": True, "trash_id": item.id}


@router.post("/videos/{course_id}/attachments/move")
def move_attachment(course_id: PathId, body: AttachmentIn, db: Session = Depends(get_db),
                    user: User = Depends(require_admin)):
    """An attachment dragged onto another chapter (or the course): into that one's attachments folder."""
    c = _get(db, course_id, user)
    target = _file_op(db, user, lambda: svc.move_attachment(db, c, body.path, body.chapter))
    return {"ok": True, "path": Path(target).relative_to(c.path).as_posix()}


# --- links between books and courses --------------------------------------------------------------------------

class LinkIn(BaseModel):
    book_id: DbId
    course_id: DbId
    source: str = Field(default="owner", pattern="^(owner|name|ai)$")


def _pair(db: Session, body: LinkIn, user: User) -> tuple[Comic, VideoCourse]:
    book = db.scalar(links.books_query().where(Comic.id == body.book_id))
    if book is None:
        raise HTTPException(404, "Book not found in a Books library")
    return book, _get(db, body.course_id, user)


@router.post("/video-links")
def link(body: LinkIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    book, c = _pair(db, body, user)
    links.set_status(db, book.id, c.id, links.LINKED, source=body.source)
    db.commit()
    return {"ok": True}


@router.post("/video-links/reject")
def unlink(body: LinkIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    book, c = _pair(db, body, user)
    links.set_status(db, book.id, c.id, links.REJECTED)
    db.commit()
    return {"ok": True}


@router.get("/video-links/suggestions")
def all_suggestions(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    found = links.all_suggestions(db)
    if not found:
        return []
    books = {b.id: b for b in db.scalars(links.books_query().where(Comic.id.in_({s["book_id"] for s in found})))}
    courses = {c.id: c for c in db.scalars(select(VideoCourse).where(VideoCourse.id.in_({s["course_id"] for s in found})))}
    return [s | {"book": _book_dict(db, books[s["book_id"]]), "course": summary(courses[s["course_id"]])}
            for s in sorted(found, key=lambda s: -(s["confidence"] or 0))
            if s["book_id"] in books and s["course_id"] in courses]


@router.get("/videos/{course_id}/book-candidates")
def book_candidates(course_id: PathId, q: str = "", db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    return [_book_dict(db, b) for b in links.book_candidates(db, c, q.strip() or None)]


@router.get("/comics/{comic_id}/videos")
def book_courses(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The video courses linked to a book (and, for admins, the suggested ones)."""
    book = db.scalar(links.books_query().where(Comic.id == comic_id))
    if book is None:
        return {"linked": [], "suggested": []}
    found = links.links_for_book(db, book, admin=user.is_admin)
    ids = found["linked"] + [s["course_id"] for s in found["suggested"]]
    rows = {c.id: c for c in db.scalars(select(VideoCourse).where(VideoCourse.id.in_(ids)))} if ids else {}
    progress = _rows(db, user.id, list(rows))
    return {"linked": [summary(rows[i], progress.get(i)) for i in found["linked"] if i in rows],
            "suggested": [s | {"course": summary(rows[s["course_id"]])} for s in found["suggested"]
                          if s["course_id"] in rows]}


@router.get("/comics/{comic_id}/video-candidates")
def course_candidates(comic_id: PathId, q: str = "", db: Session = Depends(get_db), user: User = Depends(require_admin)):
    book = db.scalar(links.books_query().where(Comic.id == comic_id))
    if book is None:
        raise HTTPException(404, "Book not found in a Books library")
    return [summary(c) for c in links.course_candidates(db, book, q.strip() or None)]


def _queue_ai(db: Session, params: dict) -> dict:
    from ..services.ai_fill import ai_available

    if not ai_available(db):
        raise HTTPException(400, "No AI provider is switched on (Admin -> Metadata and AI)")
    return {"ok": True, "job_id": jobs.enqueue(links.JOB, params, by_owner=True)}


@router.post("/videos/{course_id}/link-ai")
def course_link_ai(course_id: PathId, provider: str | None = None, db: Session = Depends(get_db),
                   user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    return _queue_ai(db, {"course_id": c.id, "provider": provider})


@router.post("/comics/{comic_id}/video-link-ai")
def book_link_ai(comic_id: PathId, provider: str | None = None, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    book = db.scalar(links.books_query().where(Comic.id == comic_id))
    if book is None:
        raise HTTPException(404, "Book not found in a Books library")
    return _queue_ai(db, {"book_id": book.id, "provider": provider})


# --- categories of video courses (services/video_categories.py) ------------------------------

@router.get("/video-categories")
def get_categories(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The user's categories in their order with the number of courses each (the library filter, the editors)."""
    return categories.listing(db)


class CategoryIn(BaseModel):
    name: str = Field(max_length=200)


class CategoryRename(BaseModel):
    old: str = Field(max_length=200)
    new: str = Field(max_length=200)


class CategoryDelete(BaseModel):
    name: str = Field(max_length=200)
    move_to: str | None = Field(default=None, max_length=200)
    clear: bool = False


class CategoryOrder(BaseModel):
    names: list[str]


def _category_write(db: Session, work):
    try:
        changed = work(db)
    except categories.CategoryInUse as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except LookupError as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return {**categories.listing(db), "courses_changed": len(changed or [])}


@router.post("/admin/video-categories")
def add_category(body: CategoryIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return _category_write(db, lambda s: categories.add_category(s, body.name) and [])


@router.post("/admin/video-categories/rename")
def rename_category(body: CategoryRename, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Renames the category on the list and on every course carrying it."""
    return _category_write(db, lambda s: categories.rename_category(s, body.old, body.new))


@router.post("/admin/video-categories/delete")
def delete_category(body: CategoryDelete, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """409 with the number of courses when courses carry it and neither ``move_to`` nor ``clear`` is given."""
    return _category_write(db, lambda s: categories.delete_category(s, body.name, move_to=body.move_to,
                                                                      clear=body.clear))


@router.put("/admin/video-categories/order")
def order_categories(body: CategoryOrder, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return _category_write(db, lambda s: categories.reorder(s, body.names) and [])


# --- the AI's category proposals (services/video_category_ai.py) --------------------------------

class CategoryAiQueueIn(BaseModel):
    again: bool = False  # also the courses the AI had nothing for and the ones the user rejected


class CategoryAiAcceptIn(BaseModel):
    category: str | None = Field(default=None, max_length=200)  # another name of the list ("change"); null = as proposed


@router.get("/admin/video-categories/ai")
def category_ai_review(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The proposals waiting for the user, the number of courses a batch would ask, the job's status."""
    from ..services import video_category_ai

    return video_category_ai.review(db)


@router.post("/admin/video-categories/ai")
def category_ai_queue(body: CategoryAiQueueIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Propose categories with AI for N courses without one": the user's run (AI lane, tier 2), proposals only."""
    from ..services import video_category_ai
    from ..services.ai_fill import providers_for

    if not providers_for(db):
        raise HTTPException(400, "No AI provider is switched on (Admin -> Metadata and AI)")
    if not categories.category_list(db):
        raise HTTPException(400, "Add categories to the list first")
    job_id, n = video_category_ai.queue_batch(db, again=body.again)
    return {**video_category_ai.review(db), "job_id": job_id, "queued": n}


@router.post("/admin/video-categories/ai/accept-all")
def category_ai_accept_all(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import video_category_ai

    n = video_category_ai.accept_all(db)
    db.commit()
    return {**video_category_ai.review(db), "accepted": n}


@router.post("/videos/{course_id}/category-ai/accept")
def category_ai_accept(course_id: PathId, body: CategoryAiAcceptIn, db: Session = Depends(get_db),
                       user: User = Depends(require_admin)):
    """Accept the AI's proposal, or pick another category of the list instead: the user's choice (locked)."""
    from ..services import video_category_ai

    c = _get(db, course_id, user)
    try:
        video_category_ai.accept(db, c, body.category)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return detail(db, c, user)


@router.post("/videos/{course_id}/category-ai/reject")
def category_ai_reject(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """No: the course is not proposed again unless the user asks for the rejected ones too."""
    from ..services import video_category_ai

    c = _get(db, course_id, user)
    try:
        video_category_ai.reject(c)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return detail(db, c, user)


# --- frame covers -------------------------------------------------------------------------------------

class CoversIn(BaseModel):
    mode: str = Field(max_length=16)


@router.get("/admin/video-covers")
def get_video_covers(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Admin -> Libraries -> "Video course covers": the default for every course ("frame" | "name")."""
    from ..services import video_thumbs

    return video_thumbs.public(db)


@router.put("/admin/video-covers")
def put_video_covers(body: CoversIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import video_thumbs

    try:
        out = video_thumbs.save_default(db, body.mode)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if out["mode"] == video_thumbs.FRAME:
        video_thumbs.queue()  # what is missing now, in the background
    return out


@router.post("/admin/video-covers/regenerate")
def regenerate_all_covers(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Regenerate covers": every course's frame cover and lesson thumbnails again (courses in "name" mode are left
    alone). 409 without ffmpeg."""
    from ..services import video_thumbs

    job_id = video_thumbs.queue(force=True, by_owner=True)
    if job_id is None:
        raise HTTPException(409, video_thumbs.FFMPEG_MISSING)
    return {"ok": True, "job_id": job_id}
