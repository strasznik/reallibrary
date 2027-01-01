"""EXPERIMENTAL "Watch later": YouTube videos the user saves, downloaded with yt-dlp (an optional library kind, rows of
``watch_videos``, never ``comics``). The UI calls it the "YouTube" section (1.4: "Watch later"); the code, the kind
``watch_later``, the setting keys and the API paths keep the old name.

This is a deliberate exception to the app's "no content downloads" rule (docs/DEVELOPMENT.md, Product rules): the
administrator switches it on (the setup wizard's experimental question, Admin -> Libraries / Settings), it is off by
default, and every download starts from one user action (the address field, the bookmarklet's Save, "Retry"). Never a
playlist, a channel, a feed or a periodic check: one video per address.

ONE FOLDER = ONE VIDEO, inside the Watch later library: ``<library>/<YYYY>/<YYYY-MM-DD> <title> [<id>]/`` holding

* ``video.mp4`` (or another container when the chosen quality has no MP4) - the best video up to the chosen
  resolution and the best audio, merged by ffmpeg; H.264 + AAC preferred (every browser plays it), higher
  resolutions than YouTube offers in H.264 come as VP9 / AV1;
* ``subtitles.<lang>.srt`` (the author's) or ``subtitles.<lang>.auto.srt`` (YouTube's automatic captions) in the
  video's own language, never a machine translation;
* ``thumbnail.jpg``; ``watch.json`` - the record a scan rebuilds the row from, written by the app from chosen fields
  (yt-dlp's own info JSON carries signed media addresses and is never kept); ``summary.md`` when the AI summarised it;
* ``My notes/`` - the users' note (services/own_files.py).

The row exists from the save on (status queued -> downloading -> ready, or failed / stopped with ``error``), so the
list shows a download in progress and offers "Retry" after a failure. The download is the job ``JOB`` (media lane, one
at a time, the user's tier, stoppable, never resumed by itself): metadata first (``-J`` with the format choice: the
size is checked against the cap and the free space), then the download into a hidden staging folder
(``.rc-watch-*``, skipped by the scanner and the watcher) renamed into place when complete; a stop, an error or a size
over the cap removes the staging folder. yt-dlp runs as a subprocess in its own process group (a stop kills ffmpeg
too); the metadata and subtitle calls share ``video_youtube``'s one-run-at-a-time lock, the long download does not.

Optional cookies (``cookies_file``): an administrator may upload a cookies.txt of their YouTube session for videos that
need one; it is filtered to YouTube / Google lines, kept with mode 0600 in the data folder, never logged, never
returned, and each run gets a temporary copy (yt-dlp writes its cookie jar back).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats, settings_store
from ..models import KIND_WATCH, LIBRARY_IN_PLACE, Library, TrashItem, User, WatchState, WatchVideo, utcnow
from . import library_disk, out_of_sight
from . import video_youtube as vy

log = logging.getLogger(__name__)

JOB = "watch_later_download"
SUMMARY_JOB = "watch_later_summary"
LIBRARY_FOLDERS = ("watch later", "watch-later", "watchlater", "do obejrzenia")  # folder names meaning this kind
DEFAULT_NAME = "YouTube"  # the library's name in the menu (migrations renames 1.4's default once)
DEFAULT_FOLDER = "YouTube"  # 1.4 called the section and its folder "Watch later"
JSON_NAME = "watch.json"
SUMMARY_NAME = "summary.md"
VIDEO_STEM = "video"
THUMB_NAME = "thumbnail.jpg"
SUB_PREFIX = "subtitles."
STAGING = ".rc-watch-"  # a video being downloaded: hidden (the scanner and the watcher skip it), renamed when done
JOURNAL = "watch_later"  # the move journal of a video's folder (services/audiobooks.move_folder)
TITLE_CHARS = 80  # of the title in the folder name
VIDEO_EXTS = (".mp4", ".webm", ".mkv", ".m4v", ".mov")
QUALITIES = (360, 480, 720, 1080, 1440, 2160)
STYLES = ("study", "video")  # the list's looks (frontend/src/watchStyles.ts holds the same registry)
STATUSES = ("queued", "downloading", "ready", "failed", "stopped")
SHORT_CHARS = 280  # of the description in the list
MAX_DESCRIPTION = 20000
MB = 1024 * 1024
FREE_MARGIN = 256 * MB  # left free on the library's disk after a download
MERGE_FACTOR = 2.2  # the parts and the merged file are on disk at the same time for a moment
STALL_S = 300.0  # no output from yt-dlp for this long: it hangs, the run is killed
# ... but while ffmpeg merges the parts (or fixes the container) yt-dlp prints nothing: a big file on a slow disk
MERGE_STALL_S = 3 * 3600.0
_POSTPROCESS = ("[Merger]", "[FixupM", "[FixupStretched", "[VideoConvertor]", "[VideoRemuxer]")
MAX_RUN_S = 6 * 3600.0  # one download at most
THUMB_WIDTH = 480  # the list's copy in the thumbnails cache
COOKIES_MAX = 1024 * 1024
COOKIE_DOMAINS = ("youtube.com", "google.com")  # the only lines of an uploaded cookies.txt that are kept

NOT_FOUND = "Video not found"
NO_LIBRARY = "There is no YouTube library: an administrator adds one in Admin → Libraries"
DOWNLOAD_OFF = "Downloading videos is switched off (Admin → Libraries → Articles and YouTube)"
IN_PLACE_REFUSED = "A YouTube library is always managed: the app writes every video it downloads into it"
ONE_LIBRARY = "There is a YouTube library already"
ADMIN_ONLY = "Only an administrator can download videos"
GONE = "The video is not on disk now (missing or in the trash)"
NOT_READY = "The video is not downloaded (yet)"
DUPLICATE = "This video is saved already"
BAD_LINK = "Only YouTube video addresses (youtube.com/watch?v=…, youtu.be/…, youtube.com/shorts/…)"
PLAYLIST_REFUSED = "Playlists are not downloaded: open one video of it and save its address"
CHANNEL_REFUSED = "Channels are not downloaded: open one video and save its address"
PLAYLIST_IGNORED = "Only this video is saved, not the playlist it was opened from"
LIVE_REFUSED = "Live streams and premieres that have not started cannot be saved"
TOO_BIG = "The video is bigger than the size cap ({size} MB, Admin → Technical settings → YouTube)"
NO_ROOM = "Not enough free space on the library's disk for this video (about {size} MB needed)"
NO_FILE = "yt-dlp finished without a video file"
INTERRUPTED = "The download was interrupted (the app stopped): press Retry"
BAD_COOKIES = "Not a cookies.txt file in the Netscape format (one cookie per line, seven fields separated by tabs)"
NO_COOKIES = "The file holds no YouTube or Google cookies"

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
SHORT_HOST = "youtu.be"
_PATH_ID = re.compile(r"^/(?:shorts|live|embed|v)/([A-Za-z0-9_-]{11})/?$")
_CHANNEL_PATH = re.compile(r"^/(?:@[^/]+|channel/|c/|user/)")


class WatchError(Exception):
    """A reason the user reads (English, translated in the UI)."""


# --- the library and the settings -------------------------------------------------------------------------------------

def watch_library(db: Session) -> Library | None:
    """The Watch later library new videos go to: the first switched-on one."""
    return db.scalar(select(Library).where(Library.kind == KIND_WATCH, Library.is_dump.is_(False),
                                           Library.mode != LIBRARY_IN_PLACE, Library.enabled.is_(True))
                     .order_by(Library.sort_order, Library.id))


def has_library(db: Session) -> bool:
    return db.scalar(select(Library.id).where(Library.kind == KIND_WATCH).limit(1)) is not None


def download_allowed(db: Session) -> bool:
    return settings_store.get_setting(db, "watch_later_download") is True


def quality_setting(db: Session) -> int:
    value = settings_store.get_setting(db, "watch_later_quality")
    return value if value in QUALITIES else 1080


def style_setting(db: Session) -> str:
    value = settings_store.get_setting(db, "watch_later_style")
    return value if value in STYLES else STYLES[0]


def size_cap(db: Session) -> int:
    """One video's cap in bytes (0: none)."""
    try:
        return max(0, int(settings_store.get_setting(db, "watch_later_max_mb") or 0)) * MB
    except (TypeError, ValueError):
        return 0


def check_setting(key: str, value):
    """The stored value of a ``watch_later_*`` setting from Admin -> Settings (ValueError with a reason)."""
    if key == "watch_later_download":
        if not isinstance(value, bool):
            raise ValueError("watch_later_download: true or false is required")
        return value
    if key == "watch_later_quality":
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError("watch_later_quality: 360, 480, 720, 1080, 1440 or 2160") from None
        if value not in QUALITIES:
            raise ValueError("watch_later_quality: 360, 480, 720, 1080, 1440 or 2160")
        return value
    if key == "watch_later_max_mb":
        try:
            return min(1024 * 1024, max(0, int(value)))
        except (TypeError, ValueError):
            raise ValueError("watch_later_max_mb: a number of MB (0 = no cap)") from None
    if key == "watch_later_style":
        if value not in STYLES:
            raise ValueError("watch_later_style: " + " or ".join(STYLES))
        return value
    if key == "watch_later_prompt":
        if not isinstance(value, str):
            raise ValueError("watch_later_prompt: text is required")
        value = value.strip()
        return "" if value == DEFAULT_PROMPT else value[:MAX_PROMPT]
    raise ValueError(f"Unknown setting: {key}")


# --- addresses ----------------------------------------------------------------------------------------------------------

def parse_url(text: str) -> tuple[str, str | None]:
    """(the video id, a note for the user) of a YouTube video address; WatchError for anything else. Only youtube.com
    (www., m.) and youtu.be, over http(s); a playlist address without a video, a channel and every other site are
    refused; a video opened from a playlist (``v=`` + ``list=``) gives the video alone, with a note."""
    raw = str(text or "").strip()
    try:
        parts = urlsplit(raw)
    except ValueError:
        raise WatchError(BAD_LINK) from None
    if parts.scheme not in ("http", "https") or parts.username or parts.password:
        raise WatchError(BAD_LINK)
    try:
        host = (parts.hostname or "").lower().rstrip(".")
        parts.port  # noqa: B018 - a bad port raises
    except ValueError:
        raise WatchError(BAD_LINK) from None
    query = parse_qs(parts.query)
    playlist = bool(query.get("list"))
    if host == SHORT_HOST:
        m = re.fullmatch(r"/([A-Za-z0-9_-]{11})/?", parts.path or "")
        if not m:
            raise WatchError(PLAYLIST_REFUSED if playlist else BAD_LINK)
        return m.group(1), PLAYLIST_IGNORED if playlist else None
    if host not in HOSTS:
        raise WatchError(BAD_LINK)
    path = parts.path or "/"
    vid = None
    if path.rstrip("/") == "/watch":
        values = query.get("v") or []
        vid = values[0] if values and vy.ID_RE.match(values[0]) else None
    else:
        m = _PATH_ID.match(path)
        vid = m.group(1) if m and m.group(1) not in vy.NO_VIDEO_IDS else None
    if vid is None:
        if path.rstrip("/") == "/playlist" or playlist:
            raise WatchError(PLAYLIST_REFUSED)
        if _CHANNEL_PATH.match(path):
            raise WatchError(CHANNEL_REFUSED)
        raise WatchError(BAD_LINK)
    return vid, PLAYLIST_IGNORED if playlist else None


def watch_url(video_id: str) -> str:
    return vy.watch_url(video_id)


# --- where videos live ----------------------------------------------------------------------------------------------

def in_area(library: Library | None, path: Path) -> bool:
    return library is not None and library.kind == KIND_WATCH and not library.is_dump


def watched_file(library: Library | None, path: Path) -> bool:
    """watcher filter: a video's record or a folder (no suffix); its big files are never a reason to look."""
    if not in_area(library, path):
        return False
    p = Path(path)
    return p.name == JSON_NAME or not p.suffix


def destination(library: Library, saved_at: datetime, title: str, video_id: str) -> Path:
    """``<library>/<YYYY>/<YYYY-MM-DD> <title> [<id>]`` (the title cut to ``TITLE_CHARS``, safe on every file system)."""
    from .organizer import _safe_component

    tail = f" [{video_id}]"
    name = _safe_component(f"{saved_at:%Y-%m-%d} {(title or '').strip()[:TITLE_CHARS]}".strip(),
                           reserve=8 + len(tail.encode()))
    return Path(library.path) / f"{saved_at:%Y}" / (name + tail)


def _taken(db: Session):
    def check(path: Path) -> bool:
        return db.scalar(select(WatchVideo.id).where(WatchVideo.path == str(path)).limit(1)) is not None
    return check


def _expect(*paths) -> None:
    from .. import watcher

    watcher.expect([str(p) for p in paths if p])


def short_description(text: str | None, limit: int = SHORT_CHARS) -> str:
    """The start of a description for the list: lines of links, hashtags and timestamps left out, cut at a word."""
    keep = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or re.match(r"^(https?://|#\w|\d{1,2}:\d{2})", s) or re.fullmatch(r"[-=_*~.\s]+", s):
            continue
        keep.append(s)
        if sum(len(x) for x in keep) > limit:
            break
    out = " ".join(keep)
    if len(out) <= limit:
        return out
    cut = out[:limit].rsplit(" ", 1)[0].rstrip(",.;:-")
    return cut + "…"


def own_name(name, prefix: str, suffixes) -> bool:
    """A file name of the video's own folder as the app writes it (``watch.json`` is on disk, so a name from it is
    checked: no path, no hidden file, the app's prefix and type)."""
    return (isinstance(name, str) and name.startswith(prefix) and "/" not in name and "\\" not in name
            and Path(name).suffix.lower() in suffixes and len(name) < 200)


def subtitles_of(v: WatchVideo) -> list[dict]:
    try:
        data = json.loads(v.subtitles_json or "[]")
    except ValueError:
        return []
    return [s for s in data if isinstance(s, dict) and own_name(s.get("file"), SUB_PREFIX, (".srt", ".vtt"))]


def video_file(v: WatchVideo) -> Path:
    if v.status != "ready" or not v.path or v.trashed:
        raise FileNotFoundError(NOT_READY)
    if not own_name(v.file_name, VIDEO_STEM + ".", VIDEO_EXTS):
        raise FileNotFoundError(GONE)
    return Path(v.path) / v.file_name


def subtitle_file(v: WatchVideo, n: int) -> tuple[Path, dict]:
    subs = subtitles_of(v)
    if not v.path or not 0 <= n < len(subs):
        raise FileNotFoundError("No such subtitles")
    return Path(v.path) / subs[n]["file"], subs[n]


# --- the record --------------------------------------------------------------------------------------------------------

def _iso(value: datetime | None) -> str | None:
    return value.replace(microsecond=0).isoformat() + "Z" if value else None


def record_of(v: WatchVideo) -> dict:
    """What ``watch.json`` holds: the row's own fields (a lost database is rebuilt from it). Chosen fields only: no
    media addresses, cookies or anything about the user."""
    from ..config import APP_VERSION

    return {"uid": v.uid, "video_id": v.video_id, "url": v.url, "title": v.title, "channel": v.channel,
            "description": v.description, "duration_s": v.duration_s, "upload_date": v.upload_date,
            "language": v.language, "quality": v.quality, "width": v.width, "height": v.height,
            "vcodec": v.vcodec, "acodec": v.acodec, "file": v.file_name, "subtitles": subtitles_of(v),
            "thumbnail": v.thumb_name, "saved_at": _iso(v.saved_at),
            "summary": ({"at": _iso(v.summary_at), "language": v.summary_lang, "prompt": v.summary_prompt}
                        if v.summary_at else None),
            "app": f"RealLibrary {APP_VERSION}"}


def read_record(folder: Path) -> dict | None:
    try:
        data = json.loads((folder / JSON_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_record(folder: Path, data: dict) -> None:
    from .atomic import write_bytes

    write_bytes(folder / JSON_NAME, (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))


def folder_stamp(folder: Path) -> str | None:
    """The record's size and date (a scan reads a folder again only when it changed); None: no video folder."""
    try:
        rec = (folder / JSON_NAME).stat()
    except OSError:
        return None
    return hashlib.sha256(f"{rec.st_size}:{rec.st_mtime_ns}".encode()).hexdigest()[:32]


def _parse_date(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.rstrip("Z")).replace(tzinfo=None)
    except ValueError:
        return None


def _str(value, size: int) -> str | None:
    return str(value)[:size] if isinstance(value, str) and value else None


def _int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def apply_record(v: WatchVideo, rec: dict, folder: Path) -> None:
    """The row from ``watch.json`` and the folder's listing (a scan of a new or changed folder)."""
    v.uid = str(rec.get("uid") or v.uid or uuid.uuid4())[:36]
    vid = rec.get("video_id")
    v.video_id = vid if isinstance(vid, str) and vy.ID_RE.match(vid) else (v.video_id or "")
    v.url = watch_url(v.video_id) if v.video_id else ""
    v.title = str(rec.get("title") or v.title or folder.name)[:512]
    v.channel = _str(rec.get("channel"), 255)
    v.description = _str(rec.get("description"), MAX_DESCRIPTION)
    try:
        v.duration_s = max(0.0, float(rec.get("duration_s") or 0))
    except (TypeError, ValueError):
        v.duration_s = 0.0
    v.upload_date = _str(rec.get("upload_date"), 10)
    v.language = _str(rec.get("language"), 16)
    quality = rec.get("quality")
    v.quality = quality if quality in QUALITIES else (v.quality or 1080)
    v.width, v.height = _int(rec.get("width")), _int(rec.get("height"))
    v.vcodec, v.acodec = _str(rec.get("vcodec"), 32), _str(rec.get("acodec"), 32)
    names = {e.name: e for e in os.scandir(folder) if e.is_file(follow_symlinks=False)}
    file = rec.get("file")
    if not (file in names and own_name(file, VIDEO_STEM + ".", VIDEO_EXTS)):
        file = next((n for n in sorted(names) if n.startswith(VIDEO_STEM + ".") and Path(n).suffix in VIDEO_EXTS), None)
    v.file_name = file
    v.file_size = names[file].stat().st_size if file else 0
    subs = rec.get("subtitles") if isinstance(rec.get("subtitles"), list) else []
    v.subtitles_json = json.dumps([s for s in subs if isinstance(s, dict) and s.get("file") in names
                                   and own_name(s.get("file"), SUB_PREFIX, (".srt", ".vtt"))], ensure_ascii=False)
    v.thumb_name = THUMB_NAME if THUMB_NAME in names else None
    v.saved_at = _parse_date(rec.get("saved_at")) or v.saved_at or utcnow()
    summary = rec.get("summary") if isinstance(rec.get("summary"), dict) else None
    if summary and SUMMARY_NAME in names:
        try:
            v.summary_md = (folder / SUMMARY_NAME).read_text(encoding="utf-8")[:200_000]
        except OSError:
            v.summary_md = None
        v.summary_at = _parse_date(summary.get("at"))
        v.summary_lang = _str(summary.get("language"), 8)
        v.summary_prompt = _str(summary.get("prompt"), MAX_PROMPT)
    total = 0
    for d, _ds, files in os.walk(folder):
        for n in files:
            try:
                total += os.lstat(os.path.join(d, n)).st_size
            except OSError:
                continue
    v.total_size = total
    v.status = "ready" if file else "failed"
    v.error = None if file else NO_FILE
    v.stamp = folder_stamp(folder) or ""


def write_back(v: WatchVideo) -> None:
    """``watch.json`` again after a change of the row (the summary); the stamp follows so a scan does not re-read it."""
    if not v.path:
        return
    folder = Path(v.path)
    write_record(folder, record_of(v))
    v.stamp = folder_stamp(folder) or v.stamp


# --- per user -------------------------------------------------------------------------------------------------------

def state(db: Session, user_id: int, watch_id: int, *, create: bool = False) -> WatchState | None:
    row = db.get(WatchState, (user_id, watch_id))
    if row is None and create:
        row = WatchState(user_id=user_id, watch_id=watch_id, position=0.0)
        db.add(row)
    return row


def set_watched(db: Session, user_id: int, v: WatchVideo, watched: bool) -> WatchState:
    """Watched (only on the user's answer) or not yet (from the start again)."""
    row = state(db, user_id, v.id, create=True)
    row.watched_at = (row.watched_at or utcnow()) if watched else None
    if not watched:
        row.position = 0.0
    row.updated_at = utcnow()
    return row


def set_position(db: Session, user_id: int, v: WatchVideo, position: float, *, completed: bool | None = None,
                 at: datetime | None = None) -> WatchState:
    row = state(db, user_id, v.id, create=True)
    row.position = max(0.0, float(position))
    if completed is True:
        row.watched_at = row.watched_at or utcnow()
    elif completed is False:
        row.watched_at = None
    row.updated_at = at or utcnow()
    return row


# --- saving -----------------------------------------------------------------------------------------------------------

def find_saved(db: Session, video_id: str) -> WatchVideo | None:
    return db.scalar(select(WatchVideo).where(WatchVideo.video_id == video_id, WatchVideo.trashed.is_(False),
                                              WatchVideo.missing.is_(False))
                     .order_by(WatchVideo.id.desc()).limit(1))


def create(db: Session, library: Library, video_id: str, *, quality: int, user: User, title: str | None = None) -> WatchVideo:
    """The row of a new save (status queued; the caller queues the job). No commit."""
    v = WatchVideo(library_id=library.id, uid=str(uuid.uuid4()), video_id=video_id, url=watch_url(video_id),
                   title=" ".join(str(title or "").split())[:512] or video_id, quality=quality, status="queued",
                   saved_at=utcnow(), saved_by=user.id, added_at=utcnow(), updated_at=utcnow())
    db.add(v)
    return v


def reconcile(db: Session, v: WatchVideo) -> bool:
    """A row still "queued" or "downloading" whose job is no longer queued or running (stopped while it waited, or a
    job that ended without reaching the download) takes the job's end: "stopped" or "failed" with its message. No
    commit; True when the row changed."""
    from ..models import Job

    if v.status not in ("queued", "downloading"):
        return False
    job = db.get(Job, v.job_id) if v.job_id else None
    if job is not None and job.status in ("queued", "running"):
        return False
    stopped = job is None or job.status in ("stopped", "interrupted")
    v.status = "stopped" if stopped else "failed"
    v.error = ((job.message if job is not None else None) or INTERRUPTED)[:500]
    v.updated_at = utcnow()
    return True


def queue_download(db: Session, v: WatchVideo) -> int | None:
    """The download job of ``v`` (the user's tier). Commits."""
    from .. import jobs

    v.status, v.error, v.updated_at = "queued", None, utcnow()
    db.commit()
    job_id = jobs.enqueue(JOB, {"watch_id": v.id}, by_owner=True)
    v.job_id = job_id
    db.commit()
    return job_id


# --- yt-dlp: metadata, format choice, the download ------------------------------------------------------------------

def cookies_file() -> Path:
    from ..config import get_config

    return get_config().data_dir / "watch_later" / "cookies.txt"


def has_cookies() -> bool:
    return cookies_file().is_file()


def format_args(quality: int) -> list[str]:
    """The best video up to ``quality`` (the smaller side, so a vertical video counts like a wide one) with the best
    audio, merged into MP4; H.264 and AAC first (every browser plays them), so a resolution YouTube offers only as VP9
    / AV1 (above 1080p) comes in one of those."""
    return ["-f", "bv*+ba/b", "-S", f"lang,res:{int(quality)},vcodec:h264,acodec:aac", "--merge-output-format", "mp4"]


def _cookie_copy(folder: Path) -> list[str]:
    """``--cookies`` with a private copy of the uploaded file (yt-dlp writes its jar back into the file it got)."""
    src = cookies_file()
    if not src.is_file():
        return []
    dest = folder / f".cookies-{secrets.token_hex(4)}.txt"
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(src.read_bytes())
    return ["--cookies", str(dest)]


def _drop_cookie_copies(folder: Path) -> None:
    for p in folder.glob(".cookies-*.txt"):
        p.unlink(missing_ok=True)


def fetch_info(video_id: str, quality: int, *, should_stop=None, work: Path | None = None) -> dict:
    """yt-dlp's metadata of the video with the format choice made (``requested_formats``: what would be downloaded
    and its size when YouTube says it)."""
    folder = work or vy.work_dir()
    folder.mkdir(parents=True, exist_ok=True)
    cookies = _cookie_copy(folder)
    try:
        data = vy._json(vy.run_ytdlp(["-J", "--no-playlist", "--write-auto-subs", *format_args(quality), *cookies,
                                      "--", watch_url(video_id)], should_stop=should_stop, wait=None))
    finally:
        _drop_cookie_copies(folder)
    if data.get("id") != video_id:
        raise vy.YoutubeError(vy.BAD_ANSWER, "answer")
    if (data.get("live_status") or "") in ("is_live", "is_upcoming", "post_live"):
        raise WatchError(LIVE_REFUSED)
    return data


def expected_size(info: dict) -> int:
    """The download's size as YouTube says it (exact or approximate; 0 when not known)."""
    parts = info.get("requested_formats") or [info]
    total = 0
    for f in parts:
        if not isinstance(f, dict):
            continue
        size = f.get("filesize") or f.get("filesize_approx") or 0
        try:
            total += int(size)
        except (TypeError, ValueError):
            continue
    return total


def check_room(library_path: Path, expected: int, cap: int) -> None:
    """WatchError when the expected size passes the cap or the free space (with room for the merge)."""
    if cap and expected > cap:
        raise WatchError(TOO_BIG.format(size=cap // MB))
    try:
        free = shutil.disk_usage(library_path).free
    except OSError:
        return
    need = int(expected * MERGE_FACTOR) + FREE_MARGIN
    if free < need:
        raise WatchError(NO_ROOM.format(size=max(1, need // MB)))


PROGRESS_TAG = "RLPROG"
PROGRESS_TEMPLATE = ("download:" + PROGRESS_TAG + " %(info.format_id)s %(progress.downloaded_bytes)s "
                     "%(progress.total_bytes)s %(progress.total_bytes_estimate)s %(progress.speed)s")


@dataclass
class Progress:
    """The download's progress over its parts (video, audio): bytes so far, the expected total, the speed."""
    sizes: dict[str, int] = field(default_factory=dict)  # format id -> its expected size
    done: dict[str, int] = field(default_factory=dict)  # format id -> bytes so far
    speed: float = 0.0

    def line(self, text: str) -> bool:
        """Takes one progress line of yt-dlp's (``PROGRESS_TEMPLATE``); False for any other line."""
        parts = text.strip().split()
        if len(parts) != 6 or parts[0] != PROGRESS_TAG:
            return False
        fid = parts[1]

        def num(x: str) -> float:
            try:
                return float(x)
            except ValueError:
                return 0.0

        got, total, estimate, speed = num(parts[2]), num(parts[3]), num(parts[4]), num(parts[5])
        self.done[fid] = int(got)
        if total or estimate:
            self.sizes[fid] = int(total or estimate)
        self.speed = speed
        return True

    @property
    def downloaded(self) -> int:
        return sum(self.done.values())

    @property
    def total(self) -> int:
        return sum(self.sizes.values())

    def percent(self) -> int:
        total = self.total
        return min(99, int(self.downloaded * 100 / total)) if total else 0


def _download_args(quality: int, info_json: Path, stage: Path, cap: int) -> list[str]:
    args = ["--ignore-config", "--no-cache-dir", "--no-warnings", "--newline", "--no-playlist", "--no-mtime",
            "--socket-timeout", str(vy.SOCKET_TIMEOUT_S), "--progress-template", PROGRESS_TEMPLATE,
            "--load-info-json", str(info_json), *format_args(quality),
            "--write-thumbnail", "--convert-thumbnails", "jpg",
            "-o", f"{VIDEO_STEM}.%(ext)s", "-o", "thumbnail:thumbnail.%(ext)s", "-P", str(stage)]
    if cap:
        args += ["--max-filesize", str(cap)]
    return args


# tests replace this: (args, on_line, should_stop) -> (returncode, stderr text). ``on_line`` gets every stdout line
_download_runner = None


class Killed(Exception):
    """The run was killed: ``reason`` "stop" (the user or the app), "stall" (no output), "long", "size"."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # yt-dlp and its ffmpeg (one process group)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _run_download(args: list[str], on_line, should_stop) -> tuple[int, str]:
    """yt-dlp as a subprocess in its own process group; stdout read line by line (progress), stderr kept for the
    reason. Killed (Killed) on a stop, after ``STALL_S`` without output (``MERGE_STALL_S`` once ffmpeg merges) or
    after ``MAX_RUN_S``."""
    return _run_download_cmd([sys.executable, "-m", "yt_dlp", *args], on_line, should_stop)


def _run_download_cmd(cmd: list[str], on_line, should_stop) -> tuple[int, str]:
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as exc:
        raise vy.YoutubeError(vy.FAILED.format(reason=exc.strerror or str(exc))) from None
    lines: queue.Queue = queue.Queue()
    err: list[bytes] = []

    def pump_out():
        for raw in iter(proc.stdout.readline, b""):
            lines.put(raw.decode("utf-8", "replace"))
        lines.put(None)

    def pump_err():
        data = proc.stderr.read()
        err.append(data[-20000:])

    threads = [threading.Thread(target=pump_out, daemon=True), threading.Thread(target=pump_err, daemon=True)]
    for t in threads:
        t.start()
    started = last = time.monotonic()
    stall = STALL_S
    try:
        while True:
            try:
                item = lines.get(timeout=1.0)
            except queue.Empty:
                item = ""
            now = time.monotonic()
            if item is None:
                break
            if item:
                last = now
                if item.lstrip().startswith(_POSTPROCESS):
                    stall = MERGE_STALL_S  # ffmpeg works on the parts now, silently
                on_line(item)
            if should_stop is not None and should_stop():
                raise Killed("stop")
            if now - last > stall:
                raise Killed("stall")
            if now - started > MAX_RUN_S:
                raise Killed("long")
        proc.wait(timeout=60)
    except BaseException:
        _kill(proc)
        raise
    for t in threads:
        t.join(timeout=5)
    return proc.returncode, b"".join(err).decode("utf-8", "replace")


def staging(library: Library) -> Path:
    from .write_guard import guard_write

    path = Path(library.path) / f"{STAGING}{secrets.token_hex(6)}"
    guard_write(path, "download a video")
    path.mkdir(parents=True)
    _expect(path)
    return path


def discard_staging(stage: Path) -> None:
    if stage.name.startswith(STAGING) and stage.is_dir():
        shutil.rmtree(stage, ignore_errors=True)


def _folder_size(folder: Path) -> int:
    total = 0
    for d, _ds, files in os.walk(folder):
        for n in files:
            try:
                total += os.lstat(os.path.join(d, n)).st_size
            except OSError:
                continue
    return total


def _thumb_jpeg(stage: Path) -> str | None:
    """``thumbnail.jpg`` in the staging folder (yt-dlp converts it; a WebP it could not convert: Pillow)."""
    if (stage / THUMB_NAME).is_file():
        return THUMB_NAME
    for other in sorted(stage.glob("thumbnail.*")):
        try:
            from PIL import Image

            with Image.open(other) as im:
                im.convert("RGB").save(stage / THUMB_NAME, "JPEG", quality=88)
            other.unlink(missing_ok=True)
            return THUMB_NAME
        except Exception:  # noqa: BLE001 - a picture Pillow cannot read: no thumbnail
            other.unlink(missing_ok=True)
    return None


def _metadata(v: WatchVideo, info: dict) -> None:
    v.title = " ".join(str(info.get("title") or v.title or v.video_id).split())[:512]
    v.channel = _str(" ".join(str(info.get("channel") or info.get("uploader") or "").split()), 255)
    v.description = _str(str(info.get("description") or "").strip(), MAX_DESCRIPTION)
    try:
        v.duration_s = max(0.0, float(info.get("duration") or 0))
    except (TypeError, ValueError):
        v.duration_s = 0.0
    up = str(info.get("upload_date") or "")
    v.upload_date = f"{up[:4]}-{up[4:6]}-{up[6:8]}" if re.fullmatch(r"\d{8}", up) else None
    v.language = vy.video_language(info) or None
    parts = [f for f in (info.get("requested_formats") or [info]) if isinstance(f, dict)]
    video = next((f for f in parts if (f.get("vcodec") or "none") != "none"), {})
    audio = next((f for f in parts if (f.get("acodec") or "none") != "none"), {})
    v.width, v.height = _int(video.get("width")), _int(video.get("height"))
    v.vcodec = _str(str(video.get("vcodec") or "").split(".")[0], 32)
    v.acodec = _str(str(audio.get("acodec") or "").split(".")[0], 32)


def download(db: Session, v: WatchVideo, ctx=None, *, should_stop=None) -> WatchVideo:
    """Downloads ``v`` (status queued) into its folder: metadata and the size checks, the video and its thumbnail
    into a staging folder, the subtitles in the video's own language, ``watch.json``, then the rename into place.
    Commits. WatchError / vy.YoutubeError with a reason; Killed on a stop; the staging folder goes on every failure."""
    from .audiobooks import _rename_dir, candidates
    from .. import jobs

    library = v.library
    if library is None or library.kind != KIND_WATCH or not library.enabled or library.in_place:
        raise WatchError(NO_LIBRARY)
    v.status, v.error, v.updated_at = "downloading", None, utcnow()
    db.commit()

    def report(message: str, pct: int | None = None):
        if ctx is not None:
            ctx.update(total=100, progress=pct if pct is not None else ctx.state.get("progress", 0), message=message)

    report(f"{v.title}: reading YouTube's details", 0)
    work = vy.work_dir() / f"watch-{secrets.token_hex(6)}"
    work.mkdir(parents=True, exist_ok=True)
    stage = None
    target = None
    try:
        library_disk.require(db, library)
        info = fetch_info(v.video_id, v.quality, should_stop=should_stop, work=work)
        _metadata(v, info)
        db.commit()
        cap = size_cap(db)
        expected = expected_size(info)
        check_room(Path(library.path), expected, cap)
        stage = staging(library)
        info_json = work / "info.json"
        info_json.write_text(json.dumps(info), encoding="utf-8")
        args = _download_args(v.quality, info_json, stage, cap) + _cookie_copy(work)
        prog = Progress()
        for f in info.get("requested_formats") or [info]:
            if isinstance(f, dict) and f.get("format_id"):
                size = f.get("filesize") or f.get("filesize_approx") or 0
                if size:
                    prog.sizes[str(f["format_id"])] = int(size)
        last_report = [0.0]

        def on_line(text: str) -> None:
            if not prog.line(text):
                return
            if cap and prog.downloaded > cap:
                raise Killed("size")
            now = time.monotonic()
            if now - last_report[0] >= 1.0:
                last_report[0] = now
                speed = f", {prog.speed / MB:.1f} MB/s" if prog.speed else ""
                report(f"{v.title}: {prog.downloaded // MB} of {max(prog.total, prog.downloaded) // MB} MB{speed}",
                       prog.percent())

        runner = _download_runner or _run_download
        code, err = runner(args, on_line, should_stop)
        _drop_cookie_copies(work)
        if code != 0:
            raise vy.classify(err)
        videos = [p for p in stage.iterdir() if p.is_file() and p.stem == VIDEO_STEM and p.suffix in VIDEO_EXTS]
        if not videos:
            raise WatchError(NO_FILE)
        file = max(videos, key=lambda p: p.stat().st_size)
        for p in list(stage.iterdir()):  # leftovers: parts of a merge, temporary files
            if p != file and p.is_file() and not p.name.startswith(("thumbnail.", SUB_PREFIX)):
                p.unlink(missing_ok=True)
        if cap and file.stat().st_size > cap:
            raise WatchError(TOO_BIG.format(size=cap // MB))
        report(f"{v.title}: downloading the subtitles", 99)
        thumb = _thumb_jpeg(stage)
        subs = _subtitles(info, stage, should_stop)
        v.file_name, v.file_size = file.name, file.stat().st_size
        v.thumb_name = thumb
        v.subtitles_json = json.dumps(subs, ensure_ascii=False)
        write_record(stage, record_of(v))
        dest = destination(library, v.saved_at or utcnow(), v.title, v.video_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        for cand in candidates(dest, db, _taken(db)):
            _expect(cand)
            try:
                _rename_dir(stage, cand)
            except FileExistsError:
                continue
            target = cand
            break
        if target is None:
            raise OSError(f"No free folder name for {dest}")
        v.path = str(target)
        v.total_size = _folder_size(target)
        v.stamp = folder_stamp(target) or ""
        v.status, v.error, v.missing, v.updated_at = "ready", None, False, utcnow()
        db.commit()
    except BaseException as exc:
        db.rollback()
        if target is not None and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        if stage is not None:
            discard_staging(stage)
        v = db.get(WatchVideo, v.id) or v
        if isinstance(exc, Killed) and exc.reason == "stop":
            v.status, v.error = "stopped", (jobs.STOPPED_BY_OWNER if jobs.stop_requested(ctx) else INTERRUPTED)
        elif isinstance(exc, Killed):
            v.status = "failed"
            v.error = (TOO_BIG.format(size=size_cap(db) // MB) if exc.reason == "size"
                       else vy.TIMED_OUT if exc.reason in ("stall", "long") else str(exc))
        elif isinstance(exc, vy.Stopped):
            v.status, v.error = "stopped", (jobs.STOPPED_BY_OWNER if jobs.stop_requested(ctx) else INTERRUPTED)
        else:
            told = isinstance(exc, (WatchError, vy.YoutubeError, library_disk.LibraryAway))
            v.status, v.error = "failed", str(exc)[:500] if told else "Download failed: see the log"
        v.updated_at = utcnow()
        db.commit()
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _thumb_cache(v)
    audit.record("download video", None, v.title, None, target, watch=v.id)
    return v


def _subtitles(info: dict, stage: Path, should_stop) -> list[dict]:
    """The subtitles in the video's own language: the author's, else YouTube's automatic captions in that language
    (never a translation). Written as SRT; a failure leaves the video without subtitles (logged)."""
    picks, why = vy.pick_tracks(info, "")
    if not picks:
        if why:
            log.info("YouTube video %s: no subtitles (%s)", info.get("id"), why)
        return []
    try:
        texts = vy.download(info, picks, should_stop=should_stop)
    except vy.YoutubeError as exc:
        log.warning("YouTube video %s: subtitles not downloaded: %s", info.get("id"), exc)
        return []
    out = []
    from .atomic import write_bytes

    for p in picks:
        text = texts.get(p.key)
        if not text or not text.strip():
            continue
        auto = p.source != vy.SOURCE_AUTHOR
        name = f"{SUB_PREFIX}{p.label}{'.auto' if auto else ''}.srt"
        write_bytes(stage / name, text.encode("utf-8"))
        out.append({"lang": p.label, "source": p.source, "file": name})
    return out


def run_download(db: Session, ctx, params: dict) -> str:
    """The job ``JOB`` (media lane, the user's request, stoppable; never resumed by itself)."""
    from .. import jobs

    v = db.get(WatchVideo, int(params.get("watch_id") or 0))
    if v is None or v.trashed:
        raise jobs.JobRefused(NOT_FOUND)
    if v.status == "ready":
        return f"Saved already: {v.title}"
    if not download_allowed(db):
        v.status, v.error = "failed", DOWNLOAD_OFF
        db.commit()
        raise jobs.JobRefused(DOWNLOAD_OFF)
    v.job_id = getattr(ctx, "job_id", v.job_id)

    def stopping() -> bool:
        return isinstance(ctx, jobs.JobContext) and (bool(jobs._stop.is_set()) or jobs.stop_requested(ctx))

    try:
        v = download(db, v, ctx, should_stop=stopping)
    except Killed as exc:
        if exc.reason == "stop":
            jobs.check_stop(ctx)  # the user's Stop: the job ends "stopped"
            raise jobs.JobStopped(INTERRUPTED) from None
        db.refresh(v)
        log.warning("YouTube video %s not downloaded: %s", v.video_id, v.error)
        raise jobs.JobRefused(v.error or str(exc)) from None
    except vy.Stopped:
        jobs.check_stop(ctx)
        raise jobs.JobStopped(INTERRUPTED) from None
    except (WatchError, vy.YoutubeError, library_disk.LibraryAway) as exc:
        log.warning("YouTube video %s not downloaded: %s", v.video_id, exc)
        raise jobs.JobRefused(str(exc)) from None
    log.info("YouTube section: downloaded %s (%s, %dp, %.1f MB)", v.video_id, v.title, v.height, v.file_size / MB)
    return f"Downloaded: {v.title}"


# --- thumbnails (a copy in the thumbnails cache: the list never reads the library's disk) ---------------------------

def thumb_dir() -> Path:
    from ..config import get_config

    return get_config().thumbs_root / "watch_later"


def thumb_version(v: WatchVideo) -> str:
    return (v.stamp or "0")[:10]


def thumb_cached(v: WatchVideo) -> Path:
    return thumb_dir() / f"{v.id}-{v.uid[:8]}.jpg"


def _thumb_cache(v: WatchVideo) -> Path | None:
    """The list's small JPEG of the video's thumbnail (made once from the folder's copy)."""
    if not v.path or not v.thumb_name:
        return None
    out = thumb_cached(v)
    if out.is_file():
        return out
    src = Path(v.path) / v.thumb_name
    try:
        from PIL import Image

        out.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            im = im.convert("RGB")
            if im.width > THUMB_WIDTH:
                im = im.resize((THUMB_WIDTH, max(1, round(im.height * THUMB_WIDTH / im.width))))
            tmp = out.with_name(out.name + ".tmp")
            im.save(tmp, "JPEG", quality=82)
            os.replace(tmp, out)
        iostats.record("file_read")
        return out
    except Exception as exc:  # noqa: BLE001 - no thumbnail in the list then
        log.info("YouTube video %s: no list thumbnail: %s", v.id, exc)
        return None


def thumbnail(v: WatchVideo) -> Path | None:
    out = thumb_cached(v)
    return out if out.is_file() else _thumb_cache(v)


def drop_thumb(v: WatchVideo) -> None:
    thumb_cached(v).unlink(missing_ok=True)


# --- scans (listings + stat; a folder's record is read only when it changed) ----------------------------------------

def scan_library(db: Session, library: Library, *, progress=None, force: bool = False) -> dict:
    """New, changed and gone video folders. Rows not downloaded (queued, failed) have no folder and are left alone."""
    stats = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    root = Path(library.path)
    if not root.is_dir():
        stats["skipped"] = True
        return stats
    known = {v.path: v for v in db.scalars(select(WatchVideo).where(WatchVideo.library_id == library.id,
                                                                     WatchVideo.trashed.is_(False),
                                                                     WatchVideo.path.is_not(None)))}
    unlisted: set[str] = set()
    folders = out_of_sight.record_folders(root, JSON_NAME, unlisted)
    live = [v for v in known.values() if not v.missing and v.status == "ready"]
    # an empty mount point must not mark every video missing
    if (not folders and len(live) > 3) or library_disk.away(db, library):
        log.warning("YouTube videos in %s look unmounted (nothing found, %d known): skipped", root, len(live))
        stats["skipped"] = True
        return stats
    if unlisted:
        stats["errors"] += len(unlisted)
        log.warning("YouTube videos in %s: %d folder(s) could not be read, the videos there stay as they are: %s", root,
                    len(unlisted), ", ".join(sorted(unlisted)[:5]))
    found = {str(f) for f in folders}
    for path, v in known.items():
        if path not in found and not v.missing and v.status == "ready" and not out_of_sight.hides(unlisted, path, ()):
            v.missing = True
            stats["missing"] += 1
    db.commit()
    for i, folder in enumerate(folders, 1):
        stats["seen"] += 1
        stamp = folder_stamp(folder)
        row = known.get(str(folder))
        if row is not None and row.stamp == stamp and not row.missing and not force:
            continue
        rec = read_record(folder)
        if rec is None:
            stats["errors"] += 1
            continue
        if progress:
            progress(f"{library.name}: {folder.name} ({i}/{len(folders)})")
        try:
            if row is None and rec.get("uid"):  # moved by hand: the same video under its old row keeps its id
                row = db.scalar(select(WatchVideo).where(WatchVideo.uid == str(rec["uid"]),
                                                         WatchVideo.missing.is_(True),
                                                         WatchVideo.trashed.is_(False)).limit(1))
                if row is not None:
                    log.info("YouTube video re-attached: %s -> %s", row.path, folder)
            if row is None:
                row = WatchVideo(library_id=library.id, path=str(folder), video_id="", added_at=utcnow())
                db.add(row)
            row.path, row.library_id, row.missing = str(folder), library.id, False
            apply_record(row, rec, folder)
            row.updated_at = utcnow()
            db.commit()
            _thumb_cache(row)  # the list's copy now, in the job (a page view never reads the library for it)
            stats["new_or_changed"] += 1
        except Exception as exc:  # noqa: BLE001 - one broken folder never stops the scan
            db.rollback()
            log.warning("YouTube folder %s skipped: %s", folder, exc)
            stats["errors"] += 1
    return stats


def scan_paths(db: Session, libraries: list[Library], paths) -> dict:
    """The watcher's paths in the Watch later library: the library is looked at once (only changed folders read)."""
    from .scanner import library_for_path

    roots: dict[int, Library] = {}
    for path in paths:
        library = library_for_path(libraries, Path(path))
        if library is not None and in_area(library, Path(path)) and library.enabled:
            roots[library.id] = library
    total = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    for library in roots.values():
        stats = scan_library(db, library)
        for k in total:
            total[k] += stats.get(k, 0)
    return total


def recover(db: Session) -> int:
    """At startup: a download the app's stop cut off (a row still queued or downloading without a live job) says so,
    and staging folders left by a crash go. Returns the rows changed."""
    from ..models import Job

    changed = 0
    for v in db.scalars(select(WatchVideo).where(WatchVideo.status.in_(("queued", "downloading")))):
        job = db.get(Job, v.job_id) if v.job_id else None
        if job is not None and job.status == "queued":  # it runs after the start (a running one was cut off)
            continue
        v.status, v.error = "stopped", INTERRUPTED
        changed += 1
    db.commit()
    for lib in db.scalars(select(Library).where(Library.kind == KIND_WATCH)):
        try:
            for e in os.scandir(lib.path):
                if e.name.startswith(STAGING) and e.is_dir(follow_symlinks=False):
                    shutil.rmtree(e.path, ignore_errors=True)
        except OSError:
            continue
    return changed


# --- trash ------------------------------------------------------------------------------------------------------------

def _trash_dest(db: Session, library: Library, src: Path) -> Path:
    from .organizer import _safe_component

    root = settings_store.trash_dir(db)
    try:
        return root / _safe_component(library.name) / src.relative_to(library.path)
    except ValueError:
        return root / src.name


def _files_of(folder: Path) -> list[str]:
    return sorted(Path(d, n).relative_to(folder).as_posix() for d, _ds, ns in os.walk(folder) for n in ns)


def forget(db: Session, v: WatchVideo) -> None:
    """A row without a folder is simply removed: one never downloaded (queued, failed, stopped), or one whose folder is
    no longer on disk (deleted outside the app). Refused while its library is not there either: then the disk is away
    (its mount point may hold something else), and the video with its states comes back with it. Commits."""
    if v.path and (not out_of_sight.really_gone(Path(v.path), Path(v.library.path)) or library_disk.away(db, v.library)):
        raise FileNotFoundError(GONE)
    db.delete(v)
    db.commit()


def trash(db: Session, v: WatchVideo, reason: str = "manual") -> TrashItem:
    """The video's folder into the trash (its notes inside go with it); the row stays hidden (id and states kept) for
    a restore. Commits; a failed commit moves the folder back."""
    from .audiobooks import move_folder

    if v.trashed:
        item = db.scalar(select(TrashItem).where(TrashItem.watch_id == v.id).order_by(TrashItem.id.desc()))
        if item is not None:
            return item
        raise FileNotFoundError("Already in the trash")
    if not v.path:
        raise FileNotFoundError(NOT_READY)
    src = Path(v.path)
    if not src.is_dir():
        raise FileNotFoundError(GONE)
    library = v.library
    files = _files_of(src)
    _expect(src)
    move = move_folder(src, _trash_dest(db, library, src), db=db, audiobook_id=v.id, kind=JOURNAL, taken=_taken(db))
    iostats.record("file_move")
    try:
        item = TrashItem(comic_id=None, watch_id=v.id, original_path=str(src), trash_path=str(move.target),
                         file_name=src.name, file_size=v.total_size, library_name=library.name, reason=reason,
                         trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": v.channel or "", "title": v.title, "format": "watch_later",
                                                   "watch_later": True, "files": files}, ensure_ascii=False))
        db.add(item)
        v.trashed, v.missing, v.path = True, True, str(move.target)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("trash", None, src.name, src, move.target, reason=reason, watch=v.id)
    from .folders import prune_empty

    prune_empty(src.parent, Path(library.path))
    return item


def _snapshot(item: TrashItem) -> dict:
    try:
        data = json.loads(item.snapshot_json or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _listed_files(item: TrashItem) -> list[Path]:
    root = Path(item.trash_path)
    rels = _snapshot(item).get("files")
    if not isinstance(rels, list):
        return [Path(d, n) for d, _ds, ns in os.walk(root) for n in ns]
    return [root / r for r in rels if isinstance(r, str) and ".." not in Path(r).parts and not r.startswith("/")]


def restore(db: Session, item: TrashItem) -> WatchVideo | None:
    """A video back where it was (the row comes back with its id and states; when the row is gone only the files,
    and a scan makes a new one). Commits."""
    from .audiobooks import _prune, move_folder
    from .trash import media_row, put_files_back

    v = media_row(db, item)
    if v is None:
        return put_files_back(db, item)
    src = Path(item.trash_path)
    if not src.is_dir():
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = Path(item.original_path)
    _expect(dest)
    move = move_folder(src, dest, db=db, audiobook_id=v.id, kind=JOURNAL, taken=_taken(db))
    iostats.record("file_move")
    try:
        v.trashed, v.missing, v.path = False, False, str(move.target)
        v.stamp = folder_stamp(move.target) or v.stamp
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    if src.is_dir():
        _prune(src)
    audit.record("restore", None, src.name, src, move.target, watch=v.id)
    return v


def delete_files(item: TrashItem) -> int:
    """A trashed video's files deleted for good (exactly those listed when it was trashed). Bytes freed."""
    from .audiobooks import _prune

    path = Path(item.trash_path)
    freed = 0
    if path.is_dir():
        for f in _listed_files(item):
            try:
                if f.is_file() or f.is_symlink():
                    freed += f.lstat().st_size
                    f.unlink()
            except FileNotFoundError:
                continue
        _prune(path)
    return freed


def recover_moves(db: Session) -> int:
    """At startup: a video's trip to the trash and back that a crash left half done is finished or undone."""
    from .audiobooks import recover_moves as recover_journal

    def done(data: dict) -> bool:
        vid = data.get(f"{JOURNAL}_id")
        row = db.get(WatchVideo, vid) if vid else None
        return row is not None and row.path == (data.get("target") or "")

    return recover_journal(db, done=done, kind=JOURNAL)


# --- cookies ----------------------------------------------------------------------------------------------------------

def clean_cookies(text: str) -> tuple[str, int]:
    """An uploaded cookies.txt kept to its YouTube / Google lines: (the file's text, the number of cookies).
    WatchError for anything else."""
    if not isinstance(text, str) or len(text.encode("utf-8", "replace")) > COOKIES_MAX:
        raise WatchError(BAD_COOKIES)
    kept, seen = [], 0
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line.strip() or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            raise WatchError(BAD_COOKIES)
        seen += 1
        domain = fields[0].removeprefix("#HttpOnly_").lstrip(".").lower()
        if any(domain == d or domain.endswith("." + d) for d in COOKIE_DOMAINS):
            kept.append(line)
    if not seen:
        raise WatchError(BAD_COOKIES)
    if not kept:
        raise WatchError(NO_COOKIES)
    return "# Netscape HTTP Cookie File\n" + "\n".join(kept) + "\n", len(kept)


def save_cookies(db: Session, text: str) -> dict:
    """Stores the filtered file with mode 0600 (written to a new file, then renamed). Never logged."""
    body, count = clean_cookies(text)
    path = cookies_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".cookies-{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    meta = {"uploaded_at": _iso(utcnow()), "lines": count}
    settings_store.set_setting(db, "_watch_later_cookies", meta)
    log.info("YouTube section: a cookies file was uploaded (%d cookies)", count)
    return meta


def delete_cookies(db: Session) -> None:
    cookies_file().unlink(missing_ok=True)
    settings_store.set_setting(db, "_watch_later_cookies", {})
    log.info("YouTube section: the cookies file was deleted")


def cookies_status(db: Session) -> dict:
    meta = settings_store.get_setting(db, "_watch_later_cookies") or {}
    present = has_cookies()
    return {"present": present, "uploaded_at": meta.get("uploaded_at") if present else None,
            "lines": meta.get("lines") if present else None}


# --- the AI summary (prompt, transcript, map-reduce) ------------------------------------------------------------------

MAX_PROMPT = 4000
DEFAULT_PROMPT = (
    "Summarise the WHOLE video from its transcript, from the beginning to the end (not only its start).\n"
    "Give, in Markdown:\n"
    "1. Overview: two or three sentences on what the video is about.\n"
    "2. Key points: the most important points in the order the video makes them, one short bullet each.\n"
    "3. Conclusions: what the speaker concludes or recommends.\n"
    "4. Details worth keeping: every concrete number, date, name, tool, link or step (steps as a numbered list).\n"
    "Be short and specific. Leave out greetings, sponsor messages and requests to subscribe."
)
SUMMARY_SYSTEM = (
    "You summarise video transcripts for a private library. The transcript comes from subtitles (possibly automatic "
    "captions with recognition errors: read past them). Follow the user's instructions. Use only what the transcript "
    "says; do not invent facts. Write in {language}. Answer with JSON matching the schema."
)
SUMMARY_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["summary"],
                  "properties": {"summary": {"type": "string", "description": "The summary in Markdown"}}}
NOTES_PROMPT = (
    "This is part {i} of {n} of a video's transcript. Write notes of EVERYTHING important in this part, in order: the "
    "points made, conclusions, and every concrete number, date, name, tool or step. Short bullets in Markdown; no "
    "introduction. These notes are later joined with the notes of the other parts into one summary."
)
NOTES_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["notes"],
                "properties": {"notes": {"type": "string", "description": "The notes of this part in Markdown"}}}
# characters of transcript per AI question: a local model's context is small (a few thousand tokens), a cloud
# model's is large; there is no per-provider context setting, so these are on the safe side
CHUNK_CHARS = {"local": 12000, "default": 48000}
MAX_REDUCE_ROUNDS = 4
LANGUAGES = {"en": "English", "pl": "Polish", "de": "German", "fr": "French", "es": "Spanish", "it": "Italian",
             "pt": "Portuguese", "nl": "Dutch", "cs": "Czech", "uk": "Ukrainian", "ru": "Russian", "ja": "Japanese"}
NO_TRANSCRIPT = "This video has no subtitles to summarise"

_CUE_TIME = re.compile(r"^(?:\d{1,3}:)?\d{1,2}:\d{2}[,.]\d{1,3}\s*-->")
_VTT_BLOCK = re.compile(r"^(?:NOTE|STYLE|REGION)(?:\s|$)")
_TAG = re.compile(r"<[^>]{1,40}>")


def transcript(text: str) -> str:
    """The plain text of an SRT / VTT file: cue numbers and names, timings, notes and tags out, and the rolling
    repeats of YouTube's automatic captions (each cue repeats the line before) collapsed. A spoken line is kept even
    when it is only a number."""
    lines = [_TAG.sub("", raw).strip() for raw in text.replace("\ufeff", "").replace("\r\n", "\n").split("\n")]
    vtt = bool(lines) and lines[0].startswith("WEBVTT")
    out: list[str] = []
    skipping = vtt  # the header of a VTT file, and its notes and styles, end with an empty line
    for i, line in enumerate(lines):
        if _CUE_TIME.match(line):
            skipping = False
            continue
        first = i == 0 or not lines[i - 1]
        if not line:
            skipping = False
            continue
        if vtt and first and _VTT_BLOCK.match(line):
            skipping = True
        if skipping or (i + 1 < len(lines) and _CUE_TIME.match(lines[i + 1]) and (first or line.isdecimal())):
            continue  # the second: a cue's number or name stands right above its timing
        line = " ".join(line.split())
        if out and (line == out[-1] or out[-1].endswith(" " + line)):
            continue
        if out and line.startswith(out[-1] + " "):  # a cue that grows the line before
            out[-1] = line
            continue
        out.append(line)
    return "\n".join(out)


def transcript_of(v: WatchVideo) -> tuple[str, dict | None]:
    """The transcript of the best subtitles (the author's first). Reads the file: only for a summary."""
    subs = subtitles_of(v)
    subs.sort(key=lambda s: s.get("source") != vy.SOURCE_AUTHOR)
    for s in subs:
        try:
            data = (Path(v.path) / s["file"]).read_text(encoding="utf-8", errors="replace")
        except (OSError, TypeError):
            continue
        iostats.record("file_read")
        text = transcript(data)
        if text.strip():
            return text, s
    return "", None


def chunks(text: str, size: int) -> list[str]:
    """The transcript in parts of at most ``size`` characters, cut at line ends."""
    parts, cur, n = [], [], 0
    for line in text.split("\n"):
        while len(line) > size:  # one huge line (captions without breaks)
            head, line = line[:size], line[size:]
            if cur:
                parts.append("\n".join(cur))
                cur, n = [], 0
            parts.append(head)
        if n + len(line) + 1 > size and cur:
            parts.append("\n".join(cur))
            cur, n = [], 0
        cur.append(line)
        n += len(line) + 1
    if cur:
        parts.append("\n".join(cur))
    return [p for p in parts if p.strip()]


def language_name(code: str | None) -> str:
    return LANGUAGES.get((code or "").lower(), (code or "English"))


def chunk_size(settings: dict) -> int:
    return CHUNK_CHARS["local"] if settings.get("ai_provider") == "local" else CHUNK_CHARS["default"]


def _ask(settings: dict, system: str, prompt: str, schema: dict, key: str) -> str:
    from .ai import AIError, _ask as ask

    answer = ask(settings, prompt, None, system, schema)
    text = answer.get(key) if isinstance(answer, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise AIError("The AI gave no text")
    return text.strip()


def summarise(settings: dict, v: WatchVideo, text: str, prompt: str, language: str, progress=None) -> str:
    """The summary of the whole transcript: in one question when it fits, else notes of each part (map) joined into
    the summary (reduce; notes too long for one question are joined in rounds). The user's prompt shapes the final
    answer; the notes' prompt is fixed so no part is left out."""
    system = SUMMARY_SYSTEM.format(language=language_name(language))
    head = f"Video: {v.title}\nChannel: {v.channel or '-'}\nLength: {round((v.duration_s or 0) / 60)} min\n\n"
    size = chunk_size(settings)
    parts = chunks(text, size)
    if len(parts) <= 1:
        if progress:
            progress(0, 1)
        out = _ask(settings, system, f"{prompt}\n\n{head}Transcript:\n{text}", SUMMARY_SCHEMA, "summary")
        if progress:
            progress(1, 1)
        return out
    notes = []
    total = len(parts) + 1
    for i, part in enumerate(parts, 1):
        if progress:
            progress(i - 1, total)
        notes.append(_ask(settings, system, NOTES_PROMPT.format(i=i, n=len(parts)) + f"\n\n{head}Transcript part {i}:\n"
                          + part, NOTES_SCHEMA, "notes"))
    for _round in range(MAX_REDUCE_ROUNDS):
        joined = "\n\n".join(f"Notes of part {i} of {len(notes)}:\n{n}" for i, n in enumerate(notes, 1))
        if len(joined) <= size:
            break
        groups = chunks(joined, size)  # too long for one question: the notes joined into fewer notes first
        notes = [_ask(settings, system, NOTES_PROMPT.format(i=i, n=len(groups)) + "\n\n" + g, NOTES_SCHEMA, "notes")
                 for i, g in enumerate(groups, 1)]
    joined = "\n\n".join(f"Notes of part {i} of {len(notes)}:\n{n}" for i, n in enumerate(notes, 1))
    if progress:
        progress(total - 1, total)
    out = _ask(settings, system, f"{prompt}\n\n{head}The transcript was too long for one question: these are notes of "
               f"all its {len(notes)} parts, in order. Summarise the whole video from them.\n\n{joined}",
               SUMMARY_SCHEMA, "summary")
    if progress:
        progress(total, total)
    return out


def store_summary(db: Session, v: WatchVideo, text: str, prompt: str, language: str) -> None:
    """The summary into the row and ``summary.md`` in the video's folder (with ``watch.json``). Commits: the row first,
    so an answer that was paid for is not lost with a folder that cannot be written to."""
    from .atomic import write_bytes

    v.summary_md, v.summary_prompt, v.summary_lang, v.summary_at = text, prompt, language[:8], utcnow()
    v.updated_at = utcnow()
    db.commit()
    if v.path and Path(v.path).is_dir():
        try:
            write_bytes(Path(v.path) / SUMMARY_NAME, text.encode("utf-8"))
            write_back(v)
        except OSError as exc:
            log.warning("YouTube video %s: its summary is kept, but not in the video's folder: %s", v.id, exc)
        db.commit()


def summary_markdown(v: WatchVideo) -> str:
    """The summary as a Markdown file to download: the title, the address, the date, the text."""
    at = v.summary_at.strftime("%Y-%m-%d") if v.summary_at else ""
    return f"# {v.title}\n\n{v.url}\n\n_{at}_\n\n{(v.summary_md or '').strip()}\n"


def run_summary(db: Session, ctx, params: dict) -> str:
    """The job ``SUMMARY_JOB`` (AI lane, the user's request): the summary of one video with the prompt the user saw."""
    from .. import jobs
    from .ai import AIError, with_fallback
    from ..settings_store import provider_chain

    v = db.get(WatchVideo, int(params.get("watch_id") or 0))
    if v is None or v.trashed or v.status != "ready":
        raise jobs.JobRefused(NOT_FOUND)
    prompt = str(params.get("prompt") or "").strip()[:MAX_PROMPT] or DEFAULT_PROMPT
    language = str(params.get("language") or "en")[:8]
    text, _sub = transcript_of(v)
    if not text and not Path(v.path or "").is_dir():
        raise jobs.JobRefused(library_disk.why_gone(db, v.library, GONE))
    if not text:
        raise jobs.JobRefused(NO_TRANSCRIPT)
    chain = provider_chain(db, params.get("provider"), "pl" if language == "pl" else "en")
    ctx.update(total=1, progress=0, message=v.title)

    def progress(done: int, total: int) -> None:
        ctx.update(total=total, progress=done, message=v.title)

    try:
        out, _settings = with_fallback(chain, lambda s: summarise(s, v, text, prompt, language, progress),
                                       job=f"manual:{SUMMARY_JOB}")
    except AIError as exc:
        raise jobs.JobRefused(str(exc)) from None
    store_summary(db, v, out, prompt, language)
    log.info("YouTube video %s: summary made (%d characters of transcript)", v.id, len(text))
    return f"Summary: {v.title}"
