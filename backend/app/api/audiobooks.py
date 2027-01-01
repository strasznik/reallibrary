"""Audiobooks API: lists, detail, streaming with HTTP Range, M3U for external players (signed
addresses, no session needed), listening progress, Dump intake (accept / edit / trash), trash, and the links
between books and audiobooks. Domain logic: services/audiobooks.py, services/audiobook_links.py."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats, jobs
from ..db import get_db, saved_at_once
from ..locks import DumpBusy, FilesBusy
from ..models import KIND_AUDIOBOOK, Audiobook, AudioProgress, Comic, Library, User, utcnow
from ..security import current_user, require_admin
from ..services import audiobook_links as links
from ..services import audiobook_covers as covers
from ..services import audiobook_merge as merging
from ..services import audiobooks as svc
from ..services import reading_places
from ..services.audio_names import missing_numbers
from ..services.dump_search import fold
from ..services.library_caps import capabilities
from .common import DbId, PathId, cover_url as comic_cover_url

router = APIRouter(prefix="/api", tags=["audiobooks"])

IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}
NOT_FOUND = "Audiobook not found"


def _get(db: Session, audiobook_id: int, user: User, *, allow_trashed: bool = False) -> Audiobook:
    a = db.get(Audiobook, audiobook_id)
    if a is None or (a.trashed and not allow_trashed):
        raise HTTPException(404, NOT_FOUND)
    lib = a.library
    if not user.is_admin and (lib.is_dump or not lib.enabled or lib.kind != KIND_AUDIOBOOK):
        raise HTTPException(404, NOT_FOUND)
    return a


def _progress(db: Session, user_id: int, ids: list[int]) -> dict[int, AudioProgress]:
    if not ids:
        return {}
    return {p.audiobook_id: p for p in db.scalars(select(AudioProgress).where(
        AudioProgress.user_id == user_id, AudioProgress.audiobook_id.in_(ids)))}


def _progress_dict(p: AudioProgress | None, a: Audiobook) -> dict | None:
    if p is None:
        return None
    elapsed = sum(t.duration_s for t in a.tracks[:p.track]) + p.position if a.tracks else p.position
    return {"track": p.track, "position": p.position, "completed": p.completed, "elapsed": elapsed,
            "share": min(1.0, elapsed / a.duration_s) if a.duration_s else 0.0,
            "updated_at": reading_places.stamp(p.updated_at),
            "again": reading_places.read_again(p.completed, p.completed_at, p.updated_at)}


def summary(a: Audiobook, p: AudioProgress | None = None) -> dict:
    return {"id": a.id, "title": a.title, "author": a.author, "narrator": a.narrator, "year": a.year,
            "series": a.series, "series_index": a.series_index,  # services/audiobook_series.py
            "duration_s": a.duration_s, "track_count": a.track_count, "total_size": a.total_size,
            "cover_url": svc.cover_url(a), "library_id": a.library_id, "is_dump": a.library.is_dump,
            "added_at": a.added_at.isoformat() + "Z" if a.added_at else None, "missing": a.missing,
            "progress": _progress_dict(p, a)}


def _book_dict(db: Session, b: Comic) -> dict:
    names = links.book_authors(db, [b]).get(b.id, [])
    return {"id": b.id, "title": links.book_title(b), "author": names[0] if names else None, "year": b.year,
            "cover_url": comic_cover_url(b), "series_id": b.series_id, "file_ext": b.file_ext}


def detail(db: Session, a: Audiobook, user: User) -> dict:
    p = _progress(db, user.id, [a.id]).get(a.id)
    start = 0.0
    tracks = []
    for t in a.tracks:
        tracks.append({"idx": t.idx, "title": t.title, "duration_s": t.duration_s, "size": t.size,
                       "mime": svc.mime_of(t.rel_path), "start": start,
                       "url": f"/api/audiobooks/{a.id}/tracks/{t.idx}?v={_track_key(t)}"})
        start += t.duration_s
    skipped = json.loads(a.skipped_json or "[]")
    gaps = missing_numbers([*(t.rel_path for t in a.tracks), *skipped])
    out = summary(a, p) | {
        "description": a.description, "is_folder": a.is_folder, "error": a.error, "trashed": a.trashed,
        "library_name": a.library.name, "capabilities": capabilities(a.library), "locked": sorted(svc.locked(a)), "stamp": a.stamp,
        "skipped_tracks": skipped, "missing_numbers": [{"folder": f, "numbers": n} for f, n in gaps.items()],
        "tracks": tracks, "chapters": json.loads(a.chapters_json or "[]"), "progress": _progress_dict(p, a),
        "path": a.path if user.is_admin else None,
    }
    if user.is_admin or not a.library.is_dump:
        # readers get no suggestions, so no name matching; only books that are there (not trashed,
        # missing or in a switched-off library) are shown
        found = links.links_for_audiobook(db, a, suggest=user.is_admin)
        ids = found["linked"] + [s["book_id"] for s in found["suggested"]]
        books = {b.id: b for b in db.scalars(links.books_query().where(Comic.id.in_(ids)))} if ids else {}
        out["books"] = [_book_dict(db, books[i]) for i in found["linked"] if i in books]
        out["book_suggestions"] = [s | {"book": _book_dict(db, books[s["book_id"]])}
                                   for s in found["suggested"] if s["book_id"] in books]
    if a.library.is_dump and user.is_admin:
        dest = svc.destination(db, a)
        out["destination"] = str(dest) if dest else None
    if user.is_admin:  # a cover the app found online (or that it is not looked up automatically)
        out["cover_source"] = a.cover_source
        out["web_cover"] = covers.detail(a)
    return out


# --- lists ---------------------------------------------------------------------------------------------------

SORTS = ("title", "author", "added_desc", "recent")


@router.get("/audiobooks")
def list_audiobooks(library_id: int | None = None, q: str = "", sort: str = "title", offset: int = 0,
                    limit: int = 60, db: Session = Depends(get_db), user: User = Depends(current_user)):
    query = links.visible_audiobooks(db, admin=user.is_admin)
    if library_id:
        query = query.where(Audiobook.library_id == library_id)
    else:
        query = query.where(Audiobook.library.has(Library.is_dump.is_(False)))
    rows = list(db.scalars(query))
    if q.strip():
        words = fold(q).split()
        rows = [a for a in rows if all(w in fold(f"{a.title} {a.author or ''} {a.narrator or ''} {a.series or ''}")
                                       for w in words)]
    progress = _progress(db, user.id, [a.id for a in rows])
    if sort == "author":
        rows.sort(key=lambda a: (fold(a.author or "~"), fold(a.series or a.title),
                                 a.series_index if a.series and a.series_index is not None else 1e9, fold(a.title)))
    elif sort == "added_desc":
        rows.sort(key=lambda a: a.added_at or datetime.min, reverse=True)
    elif sort == "recent":
        rows.sort(key=lambda a: progress[a.id].updated_at if a.id in progress else datetime.min, reverse=True)
    else:
        rows.sort(key=lambda a: fold(a.title))
    limit = max(1, min(limit, 500))
    page = rows[max(0, offset): max(0, offset) + limit]
    return {"total": len(rows), "items": [summary(a, progress.get(a.id)) for a in page]}


@router.get("/audiobooks/home")
def audiobooks_home(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Home's two audiobook shelves: listening now (started, not finished) and recently added."""
    rows = list(db.scalars(links.visible_audiobooks(db, admin=False)))
    progress = _progress(db, user.id, [a.id for a in rows])
    started = sorted((a for a in rows if a.id in progress and not progress[a.id].completed),
                     key=lambda a: progress[a.id].updated_at, reverse=True)[:12]
    recent = sorted(rows, key=lambda a: a.added_at or datetime.min, reverse=True)[:12]
    return {"continue": [summary(a, progress.get(a.id)) for a in started],
            "recent": [summary(a, progress.get(a.id)) for a in recent]}


@router.get("/audiobooks/{audiobook_id}")
def get_audiobook(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return detail(db, _get(db, audiobook_id, user), user)


@router.get("/audiobooks/{audiobook_id}/cover")
def get_cover(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    a = _get(db, audiobook_id, user, allow_trashed=True)
    path = svc.cover_file(a.id)
    try:
        data = path.read_bytes()
    except OSError:
        raise HTTPException(404, "No cover") from None
    return Response(content=data, media_type="image/webp", headers=IMMUTABLE)


# --- streaming --------------------------------------------------------------------------------------------------

def _track_key(t) -> str:
    """Names one track's file as it is (path, size, date): a stream address made before a rescan finds the same file
    again, or nothing (never another track under the old index)."""
    import hashlib

    return hashlib.sha1(f"{t.rel_path}|{t.size}|{int(t.mtime)}".encode("utf-8", "surrogateescape")).hexdigest()[:12]


def _pick_track(a: Audiobook, idx: int, *, key: str | None = None, name: str | None = None):
    track = next((t for t in a.tracks if t.idx == idx), None)
    if key and key == (a.stamp or "")[:12]:
        pass  # an address of 0.73 (the audiobook's stamp): the index is right while the stamp is the same
    elif key and (track is None or _track_key(track) != key):
        track = next((t for t in a.tracks if _track_key(t) == key), None)
    elif name is not None and (track is None or Path(track.rel_path).name != name):
        same = [t for t in a.tracks if Path(t.rel_path).name == name]
        track = same[0] if len(same) == 1 else None
    if track is None:
        raise HTTPException(404, "No such track (the audiobook changed: reload it or download the playlist again)")
    return track


def _track_path(a: Audiobook, track) -> tuple[Path, str]:
    if a.missing:
        raise HTTPException(404, "No such track")
    base = Path(a.path)
    path = base if not a.is_folder else base / track.rel_path
    if a.is_folder and (".." in Path(track.rel_path).parts or Path(track.rel_path).is_absolute()):
        raise HTTPException(404, "No such track")
    if not path.is_file():
        raise HTTPException(404, "The file is missing from disk")
    return path, svc.mime_of(track.rel_path)


def _stream(request: Request, path: Path, mime: str) -> FileResponse:
    asked = request.headers.get("range", "")
    if request.method == "GET" and (not asked or asked.startswith("bytes=0-")):
        iostats.record("audio_stream")  # one per playback start, not per range a player asks for
    return FileResponse(path, media_type=mime, headers={"Accept-Ranges": "bytes", "Cache-Control": "private, no-cache"})


@router.api_route("/audiobooks/{audiobook_id}/tracks/{idx}", methods=["GET", "HEAD"])
def stream_track(audiobook_id: PathId, idx: int, request: Request, v: str | None = None, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    a = _get(db, audiobook_id, user)
    path, mime = _track_path(a, _pick_track(a, idx, key=v))
    db.close()
    return _stream(request, path, mime)


@router.api_route("/listen/{token}/{audiobook_id}/{idx}/{name}", methods=["GET", "HEAD"])
def stream_signed(token: str, audiobook_id: PathId, idx: int, name: str, request: Request,
                  db: Session = Depends(get_db)):
    """An external player's address (from the M3U): no session; the signed token names the user, the audiobook and
    the expiry. 403 when it does not check out, also when that user may no longer open the audiobook."""
    user = svc.verify(db, token, audiobook_id)
    if user is None:
        raise HTTPException(403, "This link is not valid (expired or reset): download the playlist again")
    a = _get(db, audiobook_id, user)
    path, mime = _track_path(a, _pick_track(a, idx, name=name))
    db.close()
    return _stream(request, path, mime)


def _origin(request: Request, origin: str | None) -> str:
    """The address the browser used (it knows the proxy's https name; the server may only see http://host:port).
    0.74 (security hardening): only for this very host. The playlist carries 30-day tokens, so an ``origin``
    naming another host (a crafted link: ``https://evil.example``, ``https://a@evil.example``, ...) is ignored and
    the request's own address is used; behind a trusted proxy the host is the forwarded one (client_ip)."""
    own = str(request.base_url).rstrip("/")
    if origin:
        from ..services.client_ip import same_host

        parts = urlsplit(origin.strip())
        if (parts.scheme in ("http", "https") and parts.path in ("", "/") and not parts.query and not parts.fragment
                and same_host(parts.scheme, parts.netloc, request.headers.get("host") or "")):
            return f"{parts.scheme}://{parts.netloc.lower()}"
    return own


@router.get("/audiobooks/{audiobook_id}/playlist.m3u")
def playlist(audiobook_id: PathId, request: Request, origin: str | None = None, db: Session = Depends(get_db),
             user: User = Depends(current_user)):
    """Extended M3U for VLC and phone players: one entry per track (an M4B keeps its chapters inside), addresses
    signed for this user and audiobook, valid ``LINK_DAYS`` days."""
    a = _get(db, audiobook_id, user)
    token = svc.sign(db, user.id, a.id)
    base = _origin(request, origin)
    name = svc.one_line(" - ".join(x for x in (a.author, a.title) if x)) or f"Audiobook {a.id}"
    lines = ["#EXTM3U", f"#PLAYLIST:{name}"]
    author = svc.one_line(a.author)
    for t in a.tracks:  # every text on one line: a tag with a line break never becomes an entry
        file_name = Path(t.rel_path).name
        lines.append(f"#EXTINF:{int(round(t.duration_s)) or -1},{author + ' - ' if author else ''}{svc.one_line(t.title)}")
        lines.append(f"{base}/api/listen/{token}/{a.id}/{t.idx}/{quote(file_name)}")
    body = "\r\n".join(lines) + "\r\n"
    safe = "".join(ch for ch in name if ch not in '\\/:*?"<>|')[:120] or "audiobook"
    disposition = f"attachment; filename=\"audiobook-{a.id}.m3u\"; filename*=UTF-8''{quote(safe)}.m3u"
    return Response(content=body.encode("utf-8"), media_type="audio/x-mpegurl",
                    headers={"Content-Disposition": disposition, "Cache-Control": "no-store"})


@router.post("/audiobooks/links/reset")
def reset_links(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Every external player address handed out so far stops working."""
    svc.reset_links(db)
    return {"ok": True}


# --- progress -------------------------------------------------------------------------------------------------

class ProgressIn(BaseModel):
    track: int = Field(ge=0, le=100000)
    position: float = Field(ge=0, le=10**7)
    completed: bool | None = None
    # a live save carries no time (the server's clock stamps it); a save sent later from
    # an offline queue says how many seconds ago it was listened to (the device's clock offset cancels out)
    age: float | None = Field(default=None, ge=0, le=10**9)
    at: datetime | None = None  # 0.73 clients: when it was listened to by the device's clock
    based_on: reading_places.StartedFrom = None  # the place this player started from (services/reading_places.py)


@router.post("/audiobooks/{audiobook_id}/progress")
@saved_at_once
def save_progress(audiobook_id: PathId, body: ProgressIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    a = _get(db, audiobook_id, user)
    track = min(body.track, max(a.track_count - 1, 0))
    p = db.get(AudioProgress, (user.id, a.id))
    at = None
    if body.age is not None:
        at = utcnow() - timedelta(seconds=body.age)
    elif body.at is not None:
        at = body.at.astimezone(UTC).replace(tzinfo=None) if body.at.tzinfo else body.at
        at = min(at, utcnow())  # a phone clock ahead must not hold every later position back
    if p is not None and at is not None and p.updated_at and p.updated_at > at:
        return _progress_dict(p, a) | {"kept": True}  # listened further elsewhere: the newer position stays
    if p is not None and at is None and reading_places.moved_elsewhere(p.updated_at, body.based_on):
        return _progress_dict(p, a) | reading_places.ELSEWHERE  # listened on another device since: the player asks
    if p is None:
        p = AudioProgress(user_id=user.id, audiobook_id=a.id)
        db.add(p)
    elapsed = sum(t.duration_s for t in a.tracks[:track]) + body.position
    # finished = the player says so, or it stopped within the book's last 30 s (2% of a very short one); listened to
    # again it stays finished, like a comic or a book read again
    tail = min(30.0, a.duration_s * 0.02)
    completed = body.completed if body.completed is not None \
        else bool(p.completed or (a.duration_s and elapsed >= a.duration_s - tail))
    newly_done = completed and not p.completed
    if newly_done:
        p.completed_at = utcnow()
    p.track, p.position, p.completed = track, body.position, completed
    p.updated_at = at or utcnow()
    if newly_done:
        from ..services import queue

        queue.settle(db, user.id)  # a finished audiobook leaves the read-later queue
    db.commit()
    return _progress_dict(p, a)


@router.delete("/audiobooks/{audiobook_id}/progress")
def clear_progress(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    a = _get(db, audiobook_id, user)
    p = db.get(AudioProgress, (user.id, a.id))
    if p is not None:
        db.delete(p)
        db.commit()
    return {"ok": True}


# --- editing, trash, Dump --------------------------------------------------------------------------------------

class EditIn(BaseModel):
    title: str | None = Field(default=None, max_length=512)
    author: str | None = Field(default=None, max_length=512)
    narrator: str | None = Field(default=None, max_length=512)
    year: int | None = Field(default=None, ge=0, le=9999)
    description: str | None = Field(default=None, max_length=20000)
    series: str | None = Field(default=None, max_length=512)  # "" or null = in no series
    series_index: float | None = Field(default=None, ge=0, le=9999)


@router.patch("/audiobooks/{audiobook_id}")
def edit_audiobook(audiobook_id: PathId, body: EditIn, db: Session = Depends(get_db),
                   user: User = Depends(require_admin)):
    a = _get(db, audiobook_id, user)
    sent = body.model_dump(exclude_unset=True)
    for name, value in sent.items():
        if isinstance(value, str):
            value = value.strip() or None
        if name == "title" and not value:
            raise HTTPException(400, "The title cannot be empty")
        if name == "year" and value == 0:
            value = None
        setattr(a, name, value)
    svc.lock(a, sent)
    a.updated_at = utcnow()
    db.commit()
    return detail(db, a, user)


def _locked_files(fn):
    from .. import locks

    with locks.files_for_request():
        if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
            raise DumpBusy(locks.DUMP_BUSY)
        try:
            return fn()
        finally:
            locks.DUMP_LOCK.release()


@router.post("/audiobooks/{audiobook_id}/trash")
def trash_audiobook(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    a = _get(db, audiobook_id, user)
    reason = "dump" if a.library.is_dump else "manual"
    db.commit()
    try:
        with audit.actor(user.username):
            item = _locked_files(lambda: svc.trash(db, a, reason))
    except (DumpBusy, FilesBusy, svc.Busy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    return {"ok": True, "trash_id": item.id}


@router.post("/audiobooks/{audiobook_id}/find-cover")
def find_cover(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Find a cover online": the job looks this audiobook up now (also after a miss or a cover
    the user removed); only while it shows the placeholder."""
    a = _get(db, audiobook_id, user)
    if a.cover_source != "placeholder":
        raise HTTPException(400, "This audiobook has a cover already")
    why = covers.wanted(a, manual=True)
    if why is not None:
        raise HTTPException(400, f"Not looked up: {why}")
    job_id = jobs.enqueue(covers.JOB, {"audiobook_ids": [a.id], "manual": True}, by_owner=True)
    return {"ok": True, "job_id": job_id}


@router.delete("/audiobooks/{audiobook_id}/web-cover")
def remove_web_cover(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A wrong cover found online goes: the picture the app wrote is deleted (only while it is
    unchanged), the placeholder shows, and the audiobook is not looked up automatically again."""
    a = _get(db, audiobook_id, user)
    db.commit()
    try:
        with audit.actor(user.username):
            _locked_files(lambda: covers.remove(db, a))
    except (DumpBusy, FilesBusy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    return detail(db, a, user)


@router.get("/audiobooks/{audiobook_id}/trash-preview")
def trash_preview(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """What "Move to trash" would take: the audiobook's own files only (other audiobooks in its folder stay)."""
    return svc.trash_preview(_get(db, audiobook_id, user))


@router.get("/dump/audiobooks")
def dump_audiobooks(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Audiobooks waiting in Dump/Audiobooks, with where an accept would put them."""
    rows = db.scalars(select(Audiobook).join(Library, Library.id == Audiobook.library_id)
                      .where(Library.is_dump.is_(True), Audiobook.trashed.is_(False), Audiobook.missing.is_(False))
                      .order_by(Audiobook.path))
    target = svc.audiobook_library(db)
    rows = list(rows)
    # "these look like parts of one audiobook" (database only) and the parts of a merged one
    hints = merging.suggestions(rows[0].library, rows) if rows else {}
    out = []
    for a in rows:
        dest = svc.destination(db, a)
        try:
            rel = str(Path(a.path).relative_to(a.library.path))
        except ValueError:
            rel = Path(a.path).name
        try:
            parts = json.loads(a.parts_json) if a.parts_json else None
        except ValueError:
            parts = None
        out.append(summary(a) | {"rel_path": rel, "is_folder": a.is_folder, "error": a.error,
                                 "destination": str(dest) if dest else None, "locked": sorted(svc.locked(a)),
                                 "parts": parts, "suggest": hints.get(a.id)})
    return {"items": out, "library": {"id": target.id, "name": target.name} if target else None,
            "folder": svc.DUMP_FOLDER_NAME}


@router.post("/dump/audiobooks/{audiobook_id}/accept")
def accept_audiobook(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    a = _get(db, audiobook_id, user)
    db.commit()
    try:
        with audit.actor(user.username):
            _locked_files(lambda: svc.accept(db, a))
    except (DumpBusy, FilesBusy, svc.Busy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    from .. import watcher
    from ..services.audiobook_series import propose_dump

    watcher.expect([a.path])
    propose_dump(db)  # the merged folder may sit in a series folder (database only)
    db.refresh(a)
    return detail(db, a, user)


class MergeIdsIn(BaseModel):
    ids: list[DbId] = Field(min_length=2, max_length=merging.MAX_PARTS)


class MergeIn(MergeIdsIn):
    title: str = Field(min_length=1, max_length=512)
    author: str | None = Field(default=None, max_length=512)
    # each part's chapter title, by audiobook id (as a string: JSON object keys)
    part_titles: dict[str, str] = Field(default_factory=dict, max_length=merging.MAX_PARTS)


@router.post("/dump/audiobooks/merge-preview")
def merge_preview(body: MergeIdsIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """What merging these Dump audiobooks into one would do: in place or moved into a new folder,
    the parts in the natural order of their paths, the proposed title/author (listings only, nothing changes)."""
    try:
        return merging.preview(db, list(body.ids))
    except merging.MergeError as exc:
        raise HTTPException(400, str(exc)) from None


@router.post("/dump/audiobooks/merge")
def merge_audiobooks(body: MergeIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Merges the Dump audiobooks ``ids`` (in this order) into one audiobook (services/audiobook_merge.py)."""
    titles = {}
    for key, value in body.part_titles.items():
        if key.isdecimal() and len(value) <= 512:
            titles[int(key)] = value
    db.commit()
    try:
        with audit.actor(user.username):
            a = _locked_files(lambda: merging.merge(db, list(body.ids), title=body.title, author=body.author,
                                                    part_titles=titles))
    except (DumpBusy, FilesBusy, svc.Busy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except (OSError, ValueError) as exc:  # MergeError is a ValueError
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    from .. import watcher

    watcher.expect([a.path])
    return detail(db, a, user)


@router.post("/dump/audiobooks/{audiobook_id}/split")
def split_audiobook(audiobook_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Undoes a merge while the audiobook waits in the Dump: its parts are audiobooks of their own again."""
    a = _get(db, audiobook_id, user)
    folder = a.path
    db.commit()
    try:
        with audit.actor(user.username):
            rows = _locked_files(lambda: merging.split(db, a))
    except (DumpBusy, FilesBusy, svc.Busy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    from .. import watcher

    watcher.expect([folder] + [r.path for r in rows])
    from ..services.audiobook_series import propose_dump

    propose_dump(db)  # the parts' series again (database only)
    return {"ok": True, "ids": [r.id for r in rows]}


# --- links between books and audiobooks ----------------------------------------------------------------------

class LinkIn(BaseModel):
    book_id: DbId
    audiobook_id: DbId
    # accepting a suggestion: who made it ("name" ones are computed, never stored); a plain link is the user's
    source: str = Field(default="owner", pattern="^(owner|name|ai)$")


def _pair(db: Session, body: LinkIn, user: User) -> tuple[Comic, Audiobook]:
    book = db.scalar(links.books_query().where(Comic.id == body.book_id))
    if book is None:
        raise HTTPException(404, "Book not found in a Books library")
    return book, _get(db, body.audiobook_id, user)


@router.post("/audiobook-links")
def link(body: LinkIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    book, a = _pair(db, body, user)
    links.set_status(db, book.id, a.id, links.LINKED, source=body.source)
    db.commit()
    covers.after_link(db, a)
    return {"ok": True}


@router.post("/audiobook-links/reject")
def unlink(body: LinkIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Unlink, or say no to a suggestion: the pair is never suggested again."""
    book, a = _pair(db, body, user)
    links.set_status(db, book.id, a.id, links.REJECTED)
    db.commit()
    return {"ok": True}


@router.get("/audiobook-links/suggestions")
def all_suggestions(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    found = links.all_suggestions(db)
    books = {b.id: b for b in db.scalars(links.books_query().where(Comic.id.in_({s["book_id"] for s in found})))} \
        if found else {}
    books_ab = {a.id: a for a in db.scalars(select(Audiobook).where(Audiobook.id.in_({s["audiobook_id"] for s in found})))} \
        if found else {}
    return [s | {"book": _book_dict(db, books[s["book_id"]]), "audiobook": summary(books_ab[s["audiobook_id"]])}
            for s in sorted(found, key=lambda s: -(s["confidence"] or 0))
            if s["book_id"] in books and s["audiobook_id"] in books_ab]


@router.get("/audiobooks/{audiobook_id}/book-candidates")
def book_candidates(audiobook_id: PathId, q: str = "", db: Session = Depends(get_db),
                    user: User = Depends(require_admin)):
    a = _get(db, audiobook_id, user)
    return [_book_dict(db, b) for b in links.book_candidates(db, a, q.strip() or None)]


@router.get("/comics/{comic_id}/audiobooks")
def book_audiobooks(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The audiobooks linked to a book (and, for admins, the suggested ones)."""
    book = db.scalar(links.books_query().where(Comic.id == comic_id))
    if book is None:
        return {"linked": [], "suggested": []}
    found = links.links_for_book(db, book, admin=user.is_admin)
    ids = found["linked"] + [s["audiobook_id"] for s in found["suggested"]]
    rows = {a.id: a for a in db.scalars(select(Audiobook).where(Audiobook.id.in_(ids)))} if ids else {}
    progress = _progress(db, user.id, list(rows))
    return {"linked": [summary(rows[i], progress.get(i)) for i in found["linked"] if i in rows],
            "suggested": [s | {"audiobook": summary(rows[s["audiobook_id"]])} for s in found["suggested"]
                          if s["audiobook_id"] in rows]}


@router.get("/comics/{comic_id}/audiobook-candidates")
def audiobook_candidates(comic_id: PathId, q: str = "", db: Session = Depends(get_db),
                         user: User = Depends(require_admin)):
    book = db.scalar(links.books_query().where(Comic.id == comic_id))
    if book is None:
        raise HTTPException(404, "Book not found in a Books library")
    return [summary(a) for a in links.audiobook_candidates(db, book, q.strip() or None)]


def _queue_ai(params: dict) -> dict:
    job_id = jobs.enqueue(links.JOB, params, by_owner=True)
    return {"ok": True, "job_id": job_id}


@router.post("/audiobooks/{audiobook_id}/link-ai")
def audiobook_link_ai(audiobook_id: PathId, provider: str | None = None, db: Session = Depends(get_db),
                      user: User = Depends(require_admin)):
    from ..services.ai_fill import ai_available

    a = _get(db, audiobook_id, user)
    if not ai_available(db):
        raise HTTPException(400, "No AI provider is switched on (Admin -> Metadata and AI)")
    return _queue_ai({"audiobook_id": a.id, "provider": provider})


@router.post("/comics/{comic_id}/audiobook-link-ai")
def book_link_ai(comic_id: PathId, provider: str | None = None, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    from ..services.ai_fill import ai_available

    book = db.scalar(links.books_query().where(Comic.id == comic_id))
    if book is None:
        raise HTTPException(404, "Book not found in a Books library")
    if not ai_available(db):
        raise HTTPException(400, "No AI provider is switched on (Admin -> Metadata and AI)")
    return _queue_ai({"book_id": book.id, "provider": provider})
