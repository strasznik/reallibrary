"""Subtitles of video lessons from YouTube ("Find on YouTube and download subtitles").

Videos downloaded from YouTube may carry the id in their name, or not: this finds them on YouTube and downloads
their subtitles. How:

* A lesson whose file name carries a YouTube id in one of yt-dlp's usual forms is matched directly (``name_id``):
  "Title [dQw4w9WgXcQ].mp4" (``bracket``), "Title-dQw4w9WgXcQ.mp4" (``dash``), "dQw4w9WgXcQ.mp4" (``stem``). An id is
  11 characters of [A-Za-z0-9_-]; the dash and whole-stem forms also need an id-like text (``id_like``: a digit, or
  upper and lower case mixed inside it), so "Programming.mp4" or "Intro-to-Programming.mp4" are no ids. The id is then
  confirmed by YouTube's metadata: the length must be close to the lesson's (``name_confirmed``).
* Without an id: YouTube is searched by the lesson's title (course title + lesson title, then the lesson title alone),
  up to ``SEARCH_RESULTS`` hits are shown (title, channel, length, thumbnail), the one whose length is within
  ``DURATION_MATCH_S`` of the file is preselected (``rank``). Nothing is downloaded until the user confirms.
* The confirmed (or id-derived) video is remembered per lesson: ``VideoYoutubeMatch`` (course id + the lesson's path in
  the course, like ``VideoSubtitleFile``), so it survives a rescan; the user can change it or clear it ("no YouTube
  video": ``video_id`` "").
* Subtitles: the author's (uploaded) subtitles first; with none in the chosen language, YouTube's automatic captions in
  that language (never a machine translation into it), marked "YT auto" (``VideoSubtitleFile.source`` "youtube_auto";
  the player and the lesson dialog label the track). Language: the Whisper dialog's select ("auto" = the video's own
  language as YouTube names it) plus ``ALL`` = every author language (automatic captions then only in the video's
  language). Also: for a chosen language only, as the last resort, YouTube's machine translation into it
  ("pl-en", source "youtube_translated", labelled "YT translation"). Files are ``<stem>.<lang>.srt`` beside the lesson, written by ``video_subtitles.write_srt`` (the app's own
  files only are replaced with "overwrite"; a user's file is never touched); when an author file and an automatic
  one would have one name, the author's is kept.
* Only on the user's request: the lesson dialog and the course dialog ("Find on YouTube" -> confirm -> "Download"). Job
  ``JOB`` on the media lane (``jobs.MEDIA_LANE``: one at a time), queued only by ``POST /api/videos/{id}/youtube/download``
  (``tests/test_video_youtube.py`` greps for it). Titles go to YouTube only when the user presses a button.
* YouTube is asked through yt-dlp (pinned in requirements.txt; it must be updated with every release, YouTube changes)
  as a SUBPROCESS (``python -m yt_dlp``, ``--ignore-config --no-cache-dir --skip-download``): the same command line can
  be tried by hand, a stuck request is killed by its timeout or an application stop, and nothing of yt-dlp lives in the
  app's process. Never a video or audio download: metadata (``-J``), search (``ytsearchN:`` with ``--flat-playlist``)
  and subtitle files (``--load-info-json`` of the metadata just read, ``--write-subs`` / ``--write-auto-subs``,
  ``--convert-subs srt``: ffmpeg in the image converts a VTT) into ``<cache>/youtube/<random>/``, deleted at once. One
  yt-dlp run at a time in the whole app, ``MIN_GAP_S`` apart (``_polite``).
* Errors per lesson (unavailable, private, age-restricted, no subtitles, rate limited) go into the job's failed items;
  ``MAX_NET_FAILS`` network / rate-limit errors in a row stop the job.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import VideoCourse, VideoYoutubeMatch, utcnow
from . import video_subtitles as vs

log = logging.getLogger(__name__)

JOB = "video_youtube_subs"
ALL = "all"  # "All available": every language the author uploaded
SOURCE_AUTHOR = "youtube"
SOURCE_AUTO = "youtube_auto"
# YouTube's machine translation into the chosen language ("pl-en"), labelled "YT translation": the
# last resort, only for a language the user chose (never with "auto" or "all")
SOURCE_TRANSLATED = "youtube_translated"
# within one language: author > automatic (spoken language) > translated; a better app-made file is never replaced by
# a worse one, a worse one by a better one only with "overwrite"
RANK = {SOURCE_AUTHOR: 3, SOURCE_AUTO: 2, SOURCE_TRANSLATED: 1}
MATCH_SOURCES = frozenset({"name", "search", "link"})
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_BRACKET = re.compile(r"\[([A-Za-z0-9_-]{11})\]$")
_DASH = re.compile(r"-([A-Za-z0-9_-]{11})$")
SEARCH_RESULTS = 5  # shown to the user
SEARCH_FETCH = 8  # asked of YouTube per query (ranked by length, the best SEARCH_RESULTS shown)
DURATION_MATCH_S = 2.0  # a search hit this close to the file's length is preselected
NAME_TOLERANCE_S = 3.0  # an id from the name: the video's length within 3 s (or 1 %) of the file's
MIN_GAP_S = 2.0  # between two yt-dlp runs (each is a few requests): polite to YouTube
TIMEOUT_S = 120.0  # one yt-dlp run
SOCKET_TIMEOUT_S = 20
BUSY_WAIT_S = 30.0  # a request waiting for another yt-dlp run (the job's): then "busy, try again"
MAX_NET_FAILS = 3  # network / rate-limit errors in a row stop the job
RATE_PAUSE_S = 30.0  # after a "rate limited" answer, before the next lesson
MAX_QUERY = 200
INFO_MAX_BYTES = 32 * 1024 * 1024
# yt-dlp's old codes -> ISO 639-1 (YouTube still names Hebrew "iw")
OLD_CODES = {"iw": "he", "in": "id", "ji": "yi", "jw": "jv"}

NOT_INSTALLED = "yt-dlp is not installed: subtitles cannot be read from YouTube"
NO_MATCH = "No YouTube video chosen for this lesson"
NO_SUBS = "No subtitles in this language on YouTube"
NO_LANGUAGE = "YouTube does not say the video's language: choose a language"
UNAVAILABLE = "The YouTube video is unavailable (removed or blocked)"
PRIVATE = "The YouTube video is private"
AGE = "The YouTube video is age-restricted: its subtitles cannot be read without signing in"
RATE = "YouTube is limiting requests (rate limited): try again later"
NETWORK = "YouTube is not reachable (network error)"
BUSY = "Another YouTube request is running: try again in a moment"
TIMED_OUT = "YouTube did not answer in time"
BAD_ANSWER = "yt-dlp gave an answer the app cannot read"
BAD_LINK = "A YouTube link or an 11-character video id"
BAD_LANGUAGE = "Language: automatic, all available or a language code like en or pl"
FAILED = "yt-dlp failed: {reason}"

# tests replace this: (args, timeout, should_stop) -> (returncode, stdout bytes, stderr text)
_runner = None
_lock = threading.Lock()  # one yt-dlp run at a time in the whole app
_last = [0.0]


class YoutubeError(Exception):
    """A reason shown to the user (English, translated in the UI). ``kind``: unavailable, private, age, rate,
    network, timeout, nosubs, answer, failed, busy, missing."""

    def __init__(self, message: str, kind: str = "failed"):
        super().__init__(message)
        self.kind = kind

    @property
    def network(self) -> bool:
        return self.kind in ("network", "rate", "timeout")


class Stopped(Exception):
    """The application is stopping: the yt-dlp run was killed."""


# --- ids --------------------------------------------------------------------------------------------------------------

def id_like(text: str) -> bool:
    """An 11-character text that looks like a YouTube id, not a word: a digit, or upper and lower case mixed inside
    it (not just a capital first letter). "Programming", "INTRODUCTIO", "o-the-cours" are not."""
    if not ID_RE.match(text):
        return False
    if any(ch.isdecimal() for ch in text):
        return True
    letters = [ch for ch in text if ch.isalpha()]
    upper_inside = any(ch.isupper() for ch in letters[1:])
    lower = any(ch.islower() for ch in letters)
    return upper_inside and lower


def name_id(file_name: str) -> tuple[str, str] | None:
    """(id, form) of a YouTube id in a lesson's file name, in yt-dlp's usual forms: "Title [ID].ext" ("bracket"),
    "Title-ID.ext" ("dash"), "ID.ext" ("stem"); None otherwise. The dash and stem forms need ``id_like``."""
    stem = PurePosixPath(file_name).stem.strip()
    m = _BRACKET.search(stem)
    if m:
        return m.group(1), "bracket"
    if ID_RE.match(stem) and id_like(stem):
        return stem, "stem"
    m = _DASH.search(stem)
    if m and len(stem) > 12 and id_like(m.group(1)):
        return m.group(1), "dash"
    return None


_LINK_PATTERNS = (
    re.compile(r"(?:^|//)(?:www\.|m\.|music\.)?youtube(?:-nocookie)?\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/|v/)"
               r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])"),
    re.compile(r"(?:^|//)youtu\.be/([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])"),
)


def parse_link(text: str) -> str | None:
    """The video id of a YouTube link (watch?v=, youtu.be/, shorts/, embed/, live/) or of a bare 11-character id."""
    raw = str(text or "").strip()
    if ID_RE.match(raw):
        return raw
    for pattern in _LINK_PATTERNS:
        m = pattern.search(raw)
        if m:
            return m.group(1)
    return None


def thumbnail(video_id: str) -> str:
    """A thumbnail address built from the id alone (never an address from yt-dlp's answer)."""
    return f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


# --- lengths and ranking ----------------------------------------------------------------------------------------------

def _num(value) -> float:
    try:
        out = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return out if out > 0 else 0.0


def diff_s(lesson_s: float, video_s: float) -> float | None:
    """How far the video's length is from the file's (None when one of them is not known)."""
    if not lesson_s or not video_s:
        return None
    return abs(float(lesson_s) - float(video_s))


def name_confirmed(lesson_s: float, video_s: float, form: str) -> bool | None:
    """An id from the file name, checked against YouTube's metadata: True = the lengths agree (within
    ``NAME_TOLERANCE_S`` or 1 %), False = they do not, None = the file's length is not known (the bracket form,
    yt-dlp's default, is then taken as it is: True)."""
    d = diff_s(lesson_s, video_s)
    if d is None:
        return True if form == "bracket" and video_s else None
    return d <= max(NAME_TOLERANCE_S, 0.01 * float(lesson_s))


def rank(results: list[dict], lesson_s: float) -> tuple[list[dict], str | None]:
    """Search hits ordered by how close their length is to the file's (hits of unknown length after them, in
    YouTube's order), the best ``SEARCH_RESULTS``; and the id to preselect: the closest hit within
    ``DURATION_MATCH_S`` (None when there is none or the file's length is not known)."""
    seen: set[str] = set()
    unique = []
    for r in results:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        unique.append(r | {"diff_s": diff_s(lesson_s, r.get("duration_s") or 0)})
    order = sorted(range(len(unique)), key=lambda i: (unique[i]["diff_s"] is None, unique[i]["diff_s"] or 0, i))
    top = [unique[i] for i in order][:SEARCH_RESULTS]
    pick = next((r["id"] for r in top if r["diff_s"] is not None and r["diff_s"] <= DURATION_MATCH_S), None)
    return top, pick


_LEAD_NUMBER = re.compile(r"^\s*(?:\d+[\s._)\-:]*)+")


def clean_title(text: str) -> str:
    """A lesson's title for a search: an id in brackets, the file type and a leading number ("01 - ") taken off."""
    t = re.sub(r"\[[A-Za-z0-9_-]{11}\]", " ", str(text or ""))
    t = _LEAD_NUMBER.sub("", t)
    t = t.replace("_", " ")
    return " ".join(t.split())[:MAX_QUERY]


def search_title(file_name: str) -> str:
    """A lesson's search words from its file name: the stem without a YouTube id in yt-dlp's forms, then
    ``clean_title``."""
    stem = PurePosixPath(file_name).stem
    found = name_id(file_name)
    if found is not None:
        vid, form = found
        stem = stem[: -len(vid) - (2 if form == "bracket" else 1)] if form != "stem" else ""
    return clean_title(stem)


def queries(course_title: str, lesson_title: str) -> list[str]:
    """The searches for a lesson: "course title + lesson title", then the lesson title alone (each once)."""
    lesson = clean_title(lesson_title)
    course = " ".join(str(course_title or "").split())[:MAX_QUERY]
    out = []
    for q in (f"{course} {lesson}".strip() if lesson else course, lesson):
        q = q[:MAX_QUERY].strip()
        if q and q not in out:
            out.append(q)
    return out


# --- running yt-dlp ---------------------------------------------------------------------------------------------------

def available() -> bool:
    import importlib.util

    return _runner is not None or importlib.util.find_spec("yt_dlp") is not None


def version() -> str | None:
    try:
        from yt_dlp.version import __version__
    except ImportError:
        return None
    return str(__version__)


def base_args() -> list[str]:
    return ["--ignore-config", "--no-cache-dir", "--skip-download", "--no-warnings", "--no-progress",
            "--socket-timeout", str(SOCKET_TIMEOUT_S)]


def _subprocess(args: list[str], timeout: float, should_stop) -> tuple[int, bytes, str]:
    cmd = [sys.executable, "-m", "yt_dlp", *args]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise YoutubeError(FAILED.format(reason=exc.strerror or str(exc))) from None
    deadline = time.monotonic() + timeout
    out = err = b""
    while True:
        try:
            out, err = proc.communicate(timeout=1.0)
            break
        except subprocess.TimeoutExpired:
            if should_stop is not None and should_stop():
                proc.kill()
                proc.communicate()
                raise Stopped() from None
            if time.monotonic() > deadline:
                proc.kill()
                proc.communicate()
                raise YoutubeError(TIMED_OUT, "timeout") from None
    return proc.returncode, out, err.decode("utf-8", "replace")


def classify(stderr: str) -> YoutubeError:
    """yt-dlp's error text -> a reason the user understands (the last ERROR line decides)."""
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln.startswith("ERROR")] or lines[-1:]
    text = " ".join(errors)
    low = text.lower()
    if "private video" in low:
        return YoutubeError(PRIVATE, "private")
    if "confirm your age" in low or "age-restricted" in low or "inappropriate for some users" in low:
        return YoutubeError(AGE, "age")
    if "429" in low or "too many requests" in low or "not a bot" in low or "rate-limit" in low or "rate limit" in low:
        return YoutubeError(RATE, "rate")
    if ("video unavailable" in low or "is unavailable" in low or "has been removed" in low or "is not available" in low
            or "account associated with this video has been terminated" in low or "does not exist" in low):
        return YoutubeError(UNAVAILABLE, "unavailable")
    if ("unable to download" in low or "urlopen error" in low or "timed out" in low or "name resolution" in low
            or "connection" in low or "network is unreachable" in low or "getaddrinfo" in low):
        return YoutubeError(NETWORK, "network")
    reason = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?", "", errors[-1] if errors else "").strip()[:200] or "no reason"
    return YoutubeError(FAILED.format(reason=reason))


def _polite(should_stop=None, wait: float | None = None) -> None:
    """Takes the one-run-at-a-time lock (``wait`` seconds at most: else BUSY) and keeps ``MIN_GAP_S`` after the last
    run. The caller releases ``_lock``."""
    deadline = None if wait is None else time.monotonic() + wait
    while not _lock.acquire(timeout=1.0):
        if should_stop is not None and should_stop():
            raise Stopped()
        if deadline is not None and time.monotonic() > deadline:
            raise YoutubeError(BUSY, "busy")
    gap = _last[0] + MIN_GAP_S - time.monotonic()
    while gap > 0:
        if should_stop is not None and should_stop():
            _lock.release()
            raise Stopped()
        time.sleep(min(gap, 0.5))
        gap = _last[0] + MIN_GAP_S - time.monotonic()


def run_ytdlp(args: list[str], *, should_stop=None, wait: float | None = None, timeout: float = TIMEOUT_S) -> bytes:
    """One yt-dlp run (``base_args`` + ``args``), politely spaced; its stdout. YoutubeError with a reason, Stopped on an
    application stop."""
    if not available():
        raise YoutubeError(NOT_INSTALLED, "missing")
    _polite(should_stop, wait)
    try:
        runner = _runner or _subprocess
        code, out, err = runner([*base_args(), *args], timeout, should_stop)
    finally:
        _last[0] = time.monotonic()
        _lock.release()
    if code != 0:
        raise classify(err)
    return out


def _json(out: bytes) -> dict:
    if len(out) > INFO_MAX_BYTES:
        raise YoutubeError(BAD_ANSWER, "answer")
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        raise YoutubeError(BAD_ANSWER, "answer") from None
    if not isinstance(data, dict):
        raise YoutubeError(BAD_ANSWER, "answer")
    return data


def _text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def hit(entry: dict) -> dict | None:
    """A search entry / a video's metadata as the dialog shows it (None without a valid id)."""
    vid = str(entry.get("id") or "")
    if not ID_RE.match(vid):
        return None
    return {"id": vid, "title": _text(entry.get("title"), 300), "channel": _text(entry.get("channel")
            or entry.get("uploader"), 200), "duration_s": _num(entry.get("duration")), "thumbnail": thumbnail(vid),
            "url": watch_url(vid)}


def search(query: str, *, wait: float | None = BUSY_WAIT_S) -> list[dict]:
    """YouTube's search hits for ``query`` (``SEARCH_FETCH`` of them; ``--flat-playlist``: one request, no page of
    each video)."""
    q = " ".join(str(query or "").split())[:MAX_QUERY]
    if not q:
        return []
    data = _json(run_ytdlp(["--flat-playlist", "-J", "--", f"ytsearch{SEARCH_FETCH}:{q}"], wait=wait))
    out = []
    for e in data.get("entries") or []:
        if isinstance(e, dict) and (e.get("live_status") or "") not in ("is_live", "is_upcoming"):
            h = hit(e)
            if h is not None:
                out.append(h)
    return out


def fetch_info(video_id: str, *, should_stop=None, wait: float | None = BUSY_WAIT_S) -> dict:
    """The video's metadata (yt-dlp's ``-J``: title, channel, length, language, subtitle and caption lists)."""
    if not ID_RE.match(video_id or ""):
        raise YoutubeError(BAD_LINK, "failed")
    # --write-auto-subs: yt-dlp lists YouTube's translated tracks ("pl-en") only when automatic subtitles are asked for
    # (checked live: a few automatic tracks without it, hundreds with it); -J only simulates, nothing is written
    data = _json(run_ytdlp(["-J", "--no-playlist", "--ignore-no-formats-error", "--write-auto-subs", "--",
                            watch_url(video_id)],
                           should_stop=should_stop, wait=wait))
    if data.get("id") != video_id:
        raise YoutubeError(BAD_ANSWER, "answer")
    return data


# --- which subtitles ------------------------------------------------------------------------------------------------

def base_lang(key: str) -> str:
    """A YouTube subtitle key ("en", "en-US", "pt-BR", "iw", "en-orig") as the file name's language ("en", "pt", "he")."""
    head = str(key or "").split("-", 1)[0].strip().lower()
    head = OLD_CODES.get(head, head)
    return vs.norm_lang(head) or head


# 0.90: a subtitle key yt-dlp's JSON names ("en", "en-US", "pt-BR", "zh-Hans", "en-orig", "pl-en"): it becomes part of
# a file name, so nothing else is taken ("live_chat", a path, odd characters)
TRACK_KEY = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


def _tracks(table) -> dict[str, list]:
    if not isinstance(table, dict):
        return {}
    return {str(k): v for k, v in table.items() if isinstance(v, list) and v and TRACK_KEY.fullmatch(str(k))}


def video_language(info: dict) -> str:
    """The video's own language as YouTube names it; else the only author language; else the original (``-orig``)
    automatic captions' language; "" when none of them says it."""
    lang = base_lang(info.get("language") or "") if info.get("language") else ""
    if lang and re.fullmatch(r"[a-z]{2,3}", lang):
        return lang
    author = {base_lang(k) for k in _tracks(info.get("subtitles"))}
    if len(author) == 1:
        return author.pop()
    orig = [k for k in _tracks(info.get("automatic_captions")) if k.endswith("-orig")]
    return base_lang(orig[0]) if len(orig) == 1 else ""


@dataclass
class Pick:
    label: str  # the file name's language part: "en", or "en-GB" for a second English variant
    key: str  # YouTube's key of the track
    source: str  # SOURCE_AUTHOR / SOURCE_AUTO / SOURCE_TRANSLATED


def pick_tracks(info: dict, language: str) -> tuple[list[Pick], str | None]:
    """Which tracks to download for the chosen ``language`` ("" = the video's own language, ``ALL`` = every author
    language, else an ISO 639-1 code): the author's first, the automatic captions only when the author has none in
    that language (spoken in that language: an "-orig" track or the plain code), and only for a chosen language, as
    the last resort, YouTube's machine translation into it ("pl-en"; never with automatic or "all").
    Returns (picks, reason when there are none)."""
    author = _tracks(info.get("subtitles"))
    auto = _tracks(info.get("automatic_captions"))
    if language == ALL:
        picks, used = [], set()
        for key in sorted(author, key=lambda k: (base_lang(k), k != base_lang(k), k)):
            b = base_lang(key)
            label = b if b not in used else key
            used.add(b)
            picks.append(Pick(label, key, SOURCE_AUTHOR))
        if picks:
            return picks, None
        lang = video_language(info)
        if not lang:
            return [], NO_SUBS
        return _auto_pick(auto, lang)
    lang = language or video_language(info)
    if not lang:
        return [], NO_LANGUAGE if (author or auto) else NO_SUBS
    same = sorted((k for k in author if base_lang(k) == lang), key=lambda k: (k.lower() != lang, k))
    if same:
        return [Pick(lang, same[0], SOURCE_AUTHOR)], None
    picks, why = _auto_pick(auto, lang)
    if picks or not language:
        return picks, why
    return _translated_pick(auto, lang, video_language(info), author)


_TRANSLATED_KEY = re.compile(r"^([A-Za-z]{2,3})-([A-Za-z]{2,3}(?:-[A-Za-z]{2,4})?)$")


def _translated_pick(auto: dict, lang: str, spoken: str, author: dict) -> tuple[list[Pick], str | None]:
    """YouTube's translation into ``lang`` ("<lang>-<from>", never an "-orig" track): the one from the video's spoken
    language first, else from a language the author uploaded (English first), else the first in name order."""
    keys = sorted(k for k in auto if (m := _TRANSLATED_KEY.match(k)) and base_lang(m.group(1)) == lang
                  and m.group(2).lower() != "orig" and base_lang(m.group(2)) != lang)
    if not keys:
        return [], NO_SUBS
    uploaded = {base_lang(k) for k in author}

    def order(k: str):
        src = base_lang(k.split("-", 1)[1])
        return (src != spoken if spoken else True, src not in uploaded, src != "en", k)

    return [Pick(lang, min(keys, key=order), SOURCE_TRANSLATED)], None


def _auto_pick(auto: dict, lang: str) -> tuple[list[Pick], str | None]:
    for key in (f"{lang}-orig", lang):
        if key in auto:
            return [Pick(lang, key, SOURCE_AUTO)], None
    return [], NO_SUBS


_VTT_TAG = re.compile(r"</?c(?:\.[\w.-]+)?>|<\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3}>")


def clean_srt(text: str) -> str:
    """An SRT from YouTube without the WebVTT word-timing tags automatic captions carry ("<00:00:01.200><c>word</c>")."""
    return _VTT_TAG.sub("", text.replace("\r\n", "\n").lstrip("﻿"))


def work_dir() -> Path:
    from ..config import get_config

    return get_config().cache_dir / "youtube"


def clear_work_dir() -> None:
    """Leftovers of a crashed run (one run at a time: at a job's start nothing there is in use)."""
    shutil.rmtree(work_dir(), ignore_errors=True)


def download(info: dict, picks: list[Pick], *, should_stop=None) -> dict[str, str]:
    """The picked tracks as SRT text {key: text}: yt-dlp reads the metadata just fetched (``--load-info-json``: no
    second page request) and writes the subtitle files into a fresh folder under ``work_dir`` (deleted at once);
    author and automatic tracks in separate runs so each file's source is known. A track YouTube does not deliver is
    left out."""
    vid = info.get("id") or ""
    if not ID_RE.match(vid):
        raise YoutubeError(BAD_ANSWER, "answer")
    folder = work_dir() / secrets.token_hex(6)
    folder.mkdir(parents=True, exist_ok=True)
    out: dict[str, str] = {}
    try:
        meta = folder / "info.json"
        meta.write_text(json.dumps(info), encoding="utf-8")
        for author, flag in ((True, "--write-subs"), (False, "--write-auto-subs")):  # translations are automatic tracks
            keys = [p.key for p in picks if (p.source == SOURCE_AUTHOR) == author]
            if not keys:
                continue
            run_ytdlp(["--load-info-json", str(meta), flag, "--sub-langs", ",".join(keys),
                       "--sub-format", "srt/vtt/best", "--convert-subs", "srt", "--ignore-no-formats-error",
                       "-o", "%(id)s.%(ext)s", "-P", str(folder)], should_stop=should_stop)
            for key in keys:
                srt, vtt = folder / f"{vid}.{key}.srt", folder / f"{vid}.{key}.vtt"
                try:
                    if srt.is_file():
                        out[key] = clean_srt(srt.read_text(encoding="utf-8", errors="replace"))
                    elif vtt.is_file():  # ffmpeg missing: the app's own converter
                        out[key] = clean_srt(vs.vtt_to_srt(vtt.read_text(encoding="utf-8", errors="replace")))
                except OSError:
                    continue
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return out


# --- remembered matches -----------------------------------------------------------------------------------------------

def matches(db: Session, course_id: int) -> dict[str, VideoYoutubeMatch]:
    return {m.rel_path: m for m in db.scalars(select(VideoYoutubeMatch).where(VideoYoutubeMatch.course_id == course_id))}


def match_dict(m: VideoYoutubeMatch | None) -> dict | None:
    if m is None:
        return None
    vid = m.video_id or ""
    return {"id": vid or None, "title": m.title or "", "channel": m.channel or "", "duration_s": m.duration_s or 0.0,
            "source": m.source, "thumbnail": thumbnail(vid) if vid else None, "url": watch_url(vid) if vid else None,
            "confirmed_at": m.confirmed_at.isoformat() + "Z" if m.confirmed_at else None}


def remember(db: Session, c: VideoCourse, rel: str, video_id: str, *, title: str = "", channel: str = "",
             duration_s: float = 0.0, source: str = "search", by: str = "") -> VideoYoutubeMatch:
    """The user's choice for one lesson ("" = no YouTube video for it). No commit."""
    if video_id and not ID_RE.match(video_id):
        raise ValueError(BAD_LINK)
    m = db.scalar(select(VideoYoutubeMatch).where(VideoYoutubeMatch.course_id == c.id, VideoYoutubeMatch.rel_path == rel))
    if m is None:
        m = VideoYoutubeMatch(course_id=c.id, rel_path=rel)
        db.add(m)
    m.video_id = video_id or ""
    m.title, m.channel = _text(title, 300), _text(channel, 200)
    m.duration_s = _num(duration_s)
    m.source = source if source in MATCH_SOURCES else "search"
    m.by, m.confirmed_at = (by or "")[:64], utcnow()
    return m


def forget(db: Session, c: VideoCourse, rel: str) -> bool:
    m = db.scalar(select(VideoYoutubeMatch).where(VideoYoutubeMatch.course_id == c.id, VideoYoutubeMatch.rel_path == rel))
    if m is None:
        return False
    db.delete(m)
    return True


def request_language(value) -> str:
    """The language a "Download from YouTube" request names: ``ALL``, "auto" -> "" or a code (as Whisper's)."""
    text = str(value if value is not None else "").strip().lower()
    if text == ALL:
        return ALL
    try:
        return vs.request_language(text)
    except ValueError:
        raise ValueError(BAD_LANGUAGE) from None


# --- the job ----------------------------------------------------------------------------------------------------------

def _summary(ctx, counts: dict) -> str:
    from .. import jobs

    n = jobs.tally(ctx, **counts)
    return (f"YouTube subtitles: {n['author']} from the author, {n['auto']} automatic (YT auto), {n['translated']} "
            f"translated (YT translation), {n['have']} skipped "
            f"(they have subtitles), {n['owner']} kept (your own files), {n['nosubs']} without subtitles in this "
            f"language, {n['nomatch']} without a chosen video, {n['failed']} failed")


def _has_label(subs: list[tuple[str, str, bool]], label: str) -> bool:
    want = label.lower()
    return any(lab.lower() == want or (base_lang(lab.split(".", 1)[0]) == want and "-" not in want)
               for _n, lab, _own in subs)


def plan(subs: list[tuple[str, str, bool, str | None]], picks: list[Pick], overwrite: bool,
         video_name: str) -> tuple[list[Pick], dict]:
    """Which picks to write, before downloading: ``subs`` = (file name, language label, the app's own file, its
    source) of the lesson's subtitles now. Without ``overwrite`` a language the lesson has is skipped ("have"); with
    it a user's file there is kept ("owner"), and a worse YouTube source never replaces a better app-made file of
    that name (author > automatic > translated, ``RANK``: "have"). Returns (picks to download, skipped counts)."""
    keep, skipped = [], {"have": 0, "owner": 0}
    for p in picks:
        target = (vs._target_name(video_name, p.label) or "").lower()
        same = next(((own, src) for name, _lab, own, src in subs if name.lower() == target), None)
        if not overwrite:
            if same is not None or _has_label([(n, lab, own) for n, lab, own, _s in subs], p.label):
                skipped["have"] += 1
                continue
        elif same is not None:
            own, src = same
            if not own:
                skipped["owner"] += 1
                continue
            if RANK.get(p.source, 0) < RANK.get(src or "", 0):
                skipped["have"] += 1
                continue
        keep.append(p)
    return keep, skipped


def run(db: Session, ctx, params: dict) -> str:
    """Job ``JOB``: see ``_run``; 0.90: a stop by the user ends it with the counts so far."""
    from .. import jobs

    counts: dict = {}
    try:
        return _run(db, ctx, params, counts)
    except jobs.JobStopped:  # 0.90: the user's "Stop": the files written so far stay
        raise jobs.JobStopped(f"{jobs.STOPPED_BY_OWNER} ({_summary(ctx, counts)})") from None


def _run(db: Session, ctx, params: dict, counts: dict) -> str:
    """Job ``JOB`` {course_id, lessons: [rel_path] | None (= every lesson with a chosen video), language ("" = the
    video's language, ``ALL``, or a code), overwrite}. Per lesson: the remembered video (``VideoYoutubeMatch``), its
    metadata, the tracks (``pick_tracks``), skip / overwrite (``plan``), the files (``download``), written by
    ``video_subtitles._write_locked`` with source ``youtube`` / ``youtube_auto``."""
    from .. import jobs, locks
    from . import videos

    if not available():
        return f"Not run: {NOT_INSTALLED}"
    c = db.get(VideoCourse, params.get("course_id"))
    if c is None or c.trashed or c.missing:
        return f"Not run: {vs.COURSE_GONE}"
    wanted = params.get("lessons")
    found = matches(db, c.id)
    if wanted is None:
        rels = [x.rel_path for x in c.lessons if found.get(x.rel_path) is not None and found[x.rel_path].video_id]
    else:
        rels = [x.rel_path for x in c.lessons if x.rel_path in set(wanted)]
    rels = jobs.rest_only(params, rels)
    overwrite = bool(params.get("overwrite"))
    language = str(params.get("language") or "")
    counts.update({"author": 0, "auto": 0, "translated": 0, "have": 0, "owner": 0, "nosubs": 0, "nomatch": 0,
                   "failed": 0})
    clear_work_dir()
    vs.clear_stale_temps(c)
    total = len(rels)
    ctx.update(progress=0, total=total)
    net_fails = 0

    def stopping() -> bool:  # an app stop, or (0.90) the user's "Stop"
        return isinstance(ctx, jobs.JobContext) and (bool(jobs._stop.is_set()) or jobs.stop_requested(ctx))

    def step_aside(rest):
        raise jobs.JobYielded({jobs.REST_IDS: list(rest), jobs.DONE_BEFORE: ctx.tally(**counts)}, jobs.PAUSED_STOP)

    for i, rel in enumerate(rels):
        jobs.yield_point(ctx, rels[i:], db, done=counts)
        db.refresh(c)
        if c.trashed or c.missing:
            return f"Stopped: {vs.COURSE_GONE} ({_summary(ctx, counts)})"
        course = videos.course_at(Path(c.path), c.is_folder)
        lesson = next((x for x in (course.lessons if course else []) if course.rel(x.path) == rel), None)
        row = next((x for x in c.lessons if x.rel_path == rel), None)
        title = row.title if row is not None else PurePosixPath(rel).stem
        ctx.update(progress=i, message=f"Lesson {i + 1} of {total}: {title}")
        if lesson is None:
            ctx.fail_item(rel, vs.LESSON_GONE)
            counts["failed"] += 1
            continue
        m = matches(db, c.id).get(rel)
        if m is None or not m.video_id:
            ctx.fail_item(rel, NO_MATCH)
            counts["nomatch"] += 1
            continue
        if language and language != ALL and not overwrite \
                and _has_label([(p.name, label, False) for p, label in lesson.subtitles], language):
            counts["have"] += 1  # 0.90: a re-run asks YouTube only about the lessons still without this language
            continue
        video_id = m.video_id
        db.commit()  # nothing open while YouTube answers
        try:
            info = fetch_info(video_id, should_stop=stopping, wait=None)
            picks, why = pick_tracks(info, language)
            if not picks:
                ctx.fail_item(rel, why or NO_SUBS)
                counts["nosubs"] += 1
                net_fails = 0
                continue
            recs = vs.records(db, c.id)
            subs = []
            for p, label in lesson.subtitles:
                rec = recs.get(course.rel(p))
                own = vs.is_generated(rec, p, note=True)
                subs.append((p.name, label, own, rec.source if own and rec is not None else None))
            todo, skipped = plan(subs, picks, overwrite, lesson.path.name)
            if not todo:
                counts["owner" if skipped["owner"] else "have"] += 1
                net_fails = 0
                continue
            texts = download(info, todo, should_stop=stopping)
        except Stopped:
            jobs.check_stop(ctx)  # the user's "Stop" (JobStopped), else an app stop
            step_aside(rels[i:])
        except YoutubeError as exc:
            ctx.fail_item(rel, str(exc))
            counts["failed"] += 1
            if exc.network:
                net_fails += 1
                if net_fails >= MAX_NET_FAILS:
                    return f"Stopped: {exc} ({_summary(ctx, counts)})"
                if exc.kind == "rate":
                    _pause(RATE_PAUSE_S, stopping)
            else:
                net_fails = 0
            continue
        net_fails = 0
        results = []
        try:
            for p in todo:
                text = texts.get(p.key) or ""
                if not text.strip():
                    continue
                outcome = vs._write_locked(db, c, rel, p.label, text, overwrite, "", locks, source=p.source, ctx=ctx)
                results.append((p.source, outcome))
        except vs.Stepping:
            step_aside(rels[i:])
        except vs.WhisperError as exc:  # 0.90: one unwritable folder fails that lesson, not the job
            ctx.fail_item(rel, str(exc))
            counts["failed"] += 1
            continue
        written = [src for src, out in results if out in ("written", "replaced")]
        if SOURCE_AUTHOR in written:
            counts["author"] += 1
        elif SOURCE_AUTO in written:
            counts["auto"] += 1
        elif SOURCE_TRANSLATED in written:
            counts["translated"] += 1
        elif any(out == "gone" for _s, out in results):
            ctx.fail_item(rel, vs.LESSON_GONE)
            counts["failed"] += 1
        elif any(out == "owner" for _s, out in results):
            counts["owner"] += 1
        elif results:
            counts["have"] += 1
        else:
            ctx.fail_item(rel, NO_SUBS)
            counts["nosubs"] += 1
    ctx.update(progress=total)
    return _summary(ctx, counts)


def author_subtitles(db: Session, c: VideoCourse, ctx, rel: str, lesson, course, language: str,
                     overwrite: bool) -> str | None:
    """0.90 ("use the best available source"): one lesson of a Whisper job in "best" mode: the AUTHOR's
    subtitles from YouTube when the user confirmed the lesson's video (``VideoYoutubeMatch``), in ``language`` ("" =
    the video's own). Returns "written", "have" / "owner" (nothing to do: the same rules as the YouTube job), "gone",
    or None (no confirmed video, no author track, YouTube failed: the caller goes on to Whisper). ``Stopped`` when
    the app stops or the user stopped the job while yt-dlp ran; writes raise ``video_subtitles.WhisperError`` /
    ``Stepping`` like the job's own."""
    from .. import jobs, locks

    if not available():
        return None
    m = matches(db, c.id).get(rel)
    if m is None or not m.video_id:
        return None

    def stopping() -> bool:
        return isinstance(ctx, jobs.JobContext) and (bool(jobs._stop.is_set()) or jobs.stop_requested(ctx))

    db.commit()  # nothing open while YouTube answers
    try:
        info = fetch_info(m.video_id, should_stop=stopping, wait=None)
        picks, _why = pick_tracks(info, language)
        picks = [p for p in picks if p.source == SOURCE_AUTHOR]
        if not picks:
            return None
        recs = vs.records(db, c.id)
        subs = []
        for p, label in lesson.subtitles:
            rec = recs.get(course.rel(p))
            own = vs.is_generated(rec, p, note=True)
            subs.append((p.name, label, own, rec.source if own and rec is not None else None))
        todo, skipped = plan(subs, picks, overwrite, lesson.path.name)
        if not todo:
            return "owner" if skipped["owner"] else "have"
        texts = download(info, todo, should_stop=stopping)
    except YoutubeError as exc:
        log.info("Subtitles of %s: nothing from YouTube (%s), Whisper listens", lesson.path, exc)
        return None
    results = [vs._write_locked(db, c, rel, p.label, texts[p.key], overwrite, "", locks, source=SOURCE_AUTHOR,
                                ctx=ctx) for p in todo if (texts.get(p.key) or "").strip()]
    if any(r in ("written", "replaced") for r in results):
        return "written"
    if "gone" in results:
        return "gone"
    if "owner" in results:
        return "owner"
    return "have" if results else None


def _pause(seconds: float, stopping) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not stopping():
        time.sleep(min(0.5, max(0.0, end - time.monotonic())))
