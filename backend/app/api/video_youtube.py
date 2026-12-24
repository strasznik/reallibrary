""""Find on YouTube and download subtitles" for video lessons (services/video_youtube.py). Admins only.

* ``GET /api/videos/{id}/youtube`` - every lesson with the id in its file name (if any) and the remembered video; no
  request to YouTube.
* ``POST /api/videos/{id}/youtube/lookup`` {idx, key, query?} - the user pressed "Find on YouTube" (the only way a
  title reaches YouTube): the id from the file name checked by its metadata, else up to 5 search hits ranked by length
  with the one within 2 s preselected; ``query`` = the user's own words or a pasted link. Nothing is stored.
* ``PUT /api/videos/{id}/youtube/match`` {idx, key, video_id | link, ...} - remember a lesson's video ("" / null = "no
  YouTube video"); ``DELETE .../youtube/match?idx=&key=`` - forget it.
* ``POST /api/videos/{id}/youtube/download`` {lessons: [{idx, key, video_id?, ...}], language, overwrite, remember} -
  the confirmed rows are remembered and the job ``video_youtube_subs`` is queued (the only place it is ever queued)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import jobs
from ..db import get_db
from ..models import User, utcnow
from ..security import require_admin
from ..services import video_names
from ..services import video_subtitles as subs_svc
from ..services import video_youtube as svc
from ..services import videos as videos_svc
from .common import PathId
from .videos import _get, _lesson_key, _pick

router = APIRouter(prefix="/api", tags=["videos"])


def _lesson_dict(x, found) -> dict:
    nid = svc.name_id(x.rel_path.rsplit("/", 1)[-1])
    return {"idx": x.idx, "key": _lesson_key(x), "title": x.title, "duration_s": x.duration_s,
            "name": x.rel_path.rsplit("/", 1)[-1],
            "name_id": {"id": nid[0], "form": nid[1], "thumbnail": svc.thumbnail(nid[0]), "url": svc.watch_url(nid[0])}
            if nid else None,
            "match": svc.match_dict(found.get(x.rel_path))}


@router.get("/videos/{course_id}/youtube")
def youtube_state(course_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    found = svc.matches(db, c.id)
    return {"available": svc.available(), "version": svc.version(),
            "lessons": [_lesson_dict(x, found) for x in c.lessons],
            "busy": subs_svc.active_job(db, c.id) is not None}


class LookupIn(BaseModel):
    idx: int = Field(ge=0, le=100000)
    key: str | None = Field(default=None, max_length=32)
    # the user's own search words or a pasted YouTube link (None = the id in the file name, else the lesson's title)
    query: str | None = Field(default=None, max_length=svc.MAX_QUERY + 100)


def _youtube_error(exc: svc.YoutubeError) -> HTTPException:
    return HTTPException(409 if exc.kind == "busy" else 400 if exc.kind == "missing" else 502, str(exc))


@router.post("/videos/{course_id}/youtube/lookup")
def lookup(course_id: PathId, body: LookupIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    x = _pick(c, body.idx, key=body.key)
    lesson_s = x.duration_s or 0.0
    name = x.rel_path.rsplit("/", 1)[-1]
    course_title, lesson_title = video_names.course_title(c.title or ""), svc.clean_title(x.title)
    db.commit()  # nothing open while YouTube answers (seconds)
    if not svc.available():
        raise HTTPException(400, svc.NOT_INSTALLED)
    out: dict = {"results": [], "preselect": None, "name_id": None, "name_error": None, "queries": []}
    try:
        query = (body.query or "").strip()
        if query:
            vid = svc.parse_link(query)
            if vid:  # a pasted link: that video, shown for confirmation
                h = svc.hit(svc.fetch_info(vid))
                results, _pick_id = svc.rank([h] if h else [], lesson_s)
                out["results"], out["preselect"] = results, (h["id"] if h else None)
                return out
            out["queries"] = [query]
            out["results"], out["preselect"] = svc.rank(svc.search(query), lesson_s)
            return out
        nid = svc.name_id(name)
        if nid is not None:
            vid, form = nid
            try:
                h = svc.hit(svc.fetch_info(vid))
            except svc.YoutubeError as exc:
                if exc.kind in ("busy", "rate", "network", "timeout", "missing"):
                    raise
                h, out["name_error"] = None, str(exc)
            if h is not None:
                ok = svc.name_confirmed(lesson_s, h["duration_s"], form)
                out["name_id"] = {"id": vid, "form": form, "confirmed": ok}
                results, _p = svc.rank([h], lesson_s)
                out["results"] = [r | {"from_name": True} for r in results]
                if ok:
                    out["preselect"] = vid
                    return out
        hits: list[dict] = []
        for q in svc.queries(course_title, lesson_title):
            out["queries"].append(q)
            hits += svc.search(q)
            ranked, best = svc.rank(hits, lesson_s)
            if best:
                break
        ranked, best = svc.rank(hits, lesson_s)
        named = [r for r in out["results"] if r.get("from_name")]
        out["results"] = (named + [r for r in ranked if not named or r["id"] != named[0]["id"]])[:svc.SEARCH_RESULTS]
        out["preselect"] = best
        return out
    except svc.YoutubeError as exc:
        raise _youtube_error(exc) from None


class MatchIn(BaseModel):
    idx: int = Field(ge=0, le=100000)
    key: str | None = Field(default=None, max_length=32)
    video_id: str | None = Field(default=None, max_length=16)  # "" / None with no link = "no YouTube video"
    link: str | None = Field(default=None, max_length=500)  # a pasted YouTube link (instead of video_id)
    title: str | None = Field(default=None, max_length=1000)
    channel: str | None = Field(default=None, max_length=500)
    duration_s: float | None = Field(default=None, ge=0, le=10 ** 6)
    source: str = Field(default="search", pattern="^(name|search|link)$")


def _video_id(body: MatchIn) -> tuple[str, str]:
    if body.link:
        vid = svc.parse_link(body.link)
        if not vid:
            raise HTTPException(400, svc.BAD_LINK)
        return vid, "link"
    vid = (body.video_id or "").strip()
    if vid and not svc.ID_RE.match(vid):
        raise HTTPException(400, svc.BAD_LINK)
    return vid, body.source


@router.put("/videos/{course_id}/youtube/match")
def put_match(course_id: PathId, body: MatchIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    x = _pick(c, body.idx, key=body.key)
    vid, source = _video_id(body)
    m = svc.remember(db, c, x.rel_path, vid, title=body.title or "", channel=body.channel or "",
                     duration_s=body.duration_s or 0.0, source=source, by=user.username)
    db.commit()
    return {"ok": True, "match": svc.match_dict(m)}


@router.delete("/videos/{course_id}/youtube/match")
def delete_match(course_id: PathId, idx: int, key: str | None = None, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    c = _get(db, course_id, user)
    x = _pick(c, idx, key=key)
    gone = svc.forget(db, c, x.rel_path)
    db.commit()
    return {"ok": True, "forgotten": gone}


class DownloadIn(BaseModel):
    lessons: list[MatchIn] = Field(min_length=1, max_length=20000)
    language: str = Field(default="auto", max_length=8)  # "auto", "all" or a code
    overwrite: bool = False
    remember: bool = False  # "Remember for this course" (not for "all")


@router.post("/videos/{course_id}/youtube/download")
def download(course_id: PathId, body: DownloadIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Remembers the confirmed rows and queues the job (the media lane). 400 without yt-dlp or a chosen video; 409
    while a subtitle job of this course waits or runs."""
    c = _get(db, course_id, user)
    try:
        language = svc.request_language(body.language)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not svc.available():
        raise HTTPException(400, svc.NOT_INSTALLED)
    if c.missing:
        raise HTTPException(400, subs_svc.COURSE_GONE)
    if subs_svc.active_job(db, c.id) is not None:
        raise HTTPException(409, "Subtitles of this course are being made already: wait for that job to finish")
    found = svc.matches(db, c.id)
    rels: list[str] = []
    for row in body.lessons:
        x = _pick(c, row.idx, key=row.key)
        if row.video_id or row.link:
            vid, source = _video_id(row)
            svc.remember(db, c, x.rel_path, vid, title=row.title or "", channel=row.channel or "",
                         duration_s=row.duration_s or 0.0, source=source, by=user.username)
        elif found.get(x.rel_path) is None or not found[x.rel_path].video_id:
            db.rollback()
            raise HTTPException(400, svc.NO_MATCH)
        if x.rel_path not in rels:
            rels.append(x.rel_path)
    if body.remember and language != svc.ALL:
        c.subtitle_language = language or None
        videos_svc.lock(c, ["subtitle_language"])
        c.updated_at = utcnow()
    db.commit()
    job_id = jobs.enqueue(svc.JOB, {"course_id": c.id, "lessons": rels, "language": language,
                                    "overwrite": body.overwrite, "by": user.username}, by_owner=True)
    return {"ok": True, "job_id": job_id, "lessons": len(rels), "language": language or None}
