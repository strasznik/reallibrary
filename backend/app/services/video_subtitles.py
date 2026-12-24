"""SRT subtitles for training videos, made by a LOCAL Whisper server.

SRT subtitles for training videos, attached to the video and downloadable; they are only ever generated LOCALLY with a
Whisper model whose connection data is set in the admin panel.

* Setting ``whisper`` (Admin -> Libraries -> Subtitles (Whisper), ``/api/admin/whisper``): base URL, model (default
  "small"), optional API key (never sent back or logged: ``api_key_set`` + the last 4 characters), default language
  ("" = Whisper detects it). ``check_url`` refuses a server outside the user's network: an IP literal must be private
  (RFC 1918), loopback or link-local (IPv6: ::1, fe80::/10, fc00::/7); a name must be a single label or end in
  ".local" AND resolve only to such addresses. It runs when the setting is saved, on "Test connection" and before
  every request, so the audio never goes to a cloud service. httpx runs with ``trust_env=False`` (no proxy from the
  environment) and without following redirects.
* The server speaks the OpenAI-compatible API: ``POST {base}/v1/audio/transcriptions`` (multipart ``file``, ``model``,
  optional ``language``, ``response_format=verbose_json``: language, duration, segments) and ``GET {base}/health``.
  The app asks for ``verbose_json`` always and writes the SRT from the segments itself (one request tells the detected
  language too).
* Audio: ffmpeg (in the image) extracts mono 16 kHz Opus into ``<cache>/whisper/`` (``AUDIO_ARGS``); the file is deleted
  right after the request, also on failure; leftovers of a crash go at the next job's start. Nothing is written next
  to the video except the final SRT.
* Job ``video_subtitles`` (a lane of its own, ``jobs.MEDIA_LANE``: one transcription at a time, never behind or in
  front of the AI or the main lane; the user's tier). A 10-minute lesson takes about 10 minutes on a CPU, so the
  request timeout is ``3 x the lesson's length + 2 min`` (``request_timeout``). The request runs in a helper thread so
  an application stop is noticed at once: the job steps aside with the lessons left (the current one included) and
  continues after the restart. Not in ``jobs.AUTO_RESUME`` (it writes files): a crash leaves it "interrupted" for the
  user's retry (``services/retry.py``), which skips lessons that have subtitles by then.
* Only on the user's request, for a single file or the whole course, never automatic: the job is queued by ``POST /api/videos/{id}/subtitles/generate`` alone, never by a scan, an
  accept or the start (not in ``AUTO_RESUME``; ``tests/test_video_subtitles.py`` checks it).
* Which lessons: the language the dialog asked for this run (``params["language"]``: a code, or "" = automatic
  detection); a job queued without one (an older request, "Extract subtitles from the files") uses the course's
  ``subtitle_language``, else the setting's default (``job_language``); those two are only the dialog's preselection. Without "overwrite existing": a lesson that has subtitles in that language (automatic: any subtitles) is
  skipped. With it: the lesson is done again, but only a file the app wrote (``VideoSubtitleFile``: same path and
  SHA-1 as written) is ever replaced; a user's file (or a generated one the user edited) is kept, and the new file
  is then not written.
* The file: ``<lesson stem>.<lang>.srt`` next to the lesson (the language Whisper detected or the forced one), which
  the course reading already recognises (``video_sub_files.match``), so the player offers it. Written to a hidden
  ``.rc-sub-*`` name in the same folder and renamed into place (``safe_move.rename_noreplace``: never over a file;
  an own file is replaced by ``os.replace`` of the temp file), under ``locks.FILES_LOCK`` + ``DUMP_LOCK`` (an accept or
  a trash moves the course folder under the same locks), then the course is read again (its stamp and subtitle list).
  Dump courses too: the SRT lies in the course folder (or beside a loose video) and moves with it on accept.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, settings_store
from ..models import Job, VideoCourse, VideoSubtitleFile, utcnow

log = logging.getLogger(__name__)

SETTING = "whisper"
JOB = "video_subtitles"
LOCK = "subtitle_language"
DEFAULTS = {"url": "", "model": "small", "api_key": "", "language": ""}
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
LANG_RE = re.compile(r"^[a-z]{2,3}$")
UNKNOWN_LANG = "und"  # ISO 639-2 "undetermined": Whisper named a language the app does not know
CONNECT_TIMEOUT = 10.0
HEALTH_TIMEOUT = 10.0
UNKNOWN_LENGTH_TIMEOUT = 2 * 3600.0  # a lesson whose length is not known
MAX_TIMEOUT = 8 * 3600.0
FFMPEG_TIMEOUT_MIN = 600.0
MAX_FAILS_IN_A_ROW = 3
ZIP_MAX_BYTES = 64 * 1024 * 1024  # "Download course subtitles (ZIP)": SRT files are small; a cap all the same
AUDIO_EXT = ".ogg"
AUDIO_ARGS = ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k"]

LOCAL_ONLY = ("Only a Whisper server in your own network is allowed (a private, loopback or link-local address, or a "
              ".local or single-label name that resolves to one): the audio never goes to a cloud service")
BAD_URL = "Whisper server: an address like http://192.168.1.20:8000"
NOT_SET_UP = "Whisper is not set up (Admin -> Libraries -> Subtitles (Whisper))"
FFMPEG_MISSING = "ffmpeg is not installed: subtitles cannot be made"
COURSE_GONE = "The course is in the trash or missing from disk"
LESSON_GONE = "This lesson is not in the course any more"
NOT_CONVERTED = "The subtitles inside the file could not be converted to SRT"  # 0.90: extract mode, counted failed
TEMP_PREFIX = ".rc-sub-"  # the hidden working name of a subtitle file being written
STALE_TEMP_S = 3600.0  # 0.90: a working file this old was left by a crash (a write takes milliseconds)
NAME_TOO_LONG = "The lesson's file name is too long for a subtitle file next to it"

# private (RFC 1918), loopback and link-local networks, IPv6 loopback, link-local and unique local addresses
_LOCAL_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16",
    "::1/128", "fe80::/10", "fc00::/7"))

# Whisper's language names (verbose_json of some servers names the language, not its code) -> ISO 639-1
WHISPER_NAMES = {
    "english": "en", "chinese": "zh", "german": "de", "spanish": "es", "russian": "ru", "korean": "ko",
    "french": "fr", "japanese": "ja", "portuguese": "pt", "turkish": "tr", "polish": "pl", "catalan": "ca",
    "dutch": "nl", "arabic": "ar", "swedish": "sv", "italian": "it", "indonesian": "id", "hindi": "hi",
    "finnish": "fi", "vietnamese": "vi", "hebrew": "he", "ukrainian": "uk", "greek": "el", "malay": "ms",
    "czech": "cs", "romanian": "ro", "danish": "da", "hungarian": "hu", "tamil": "ta", "norwegian": "no",
    "thai": "th", "urdu": "ur", "croatian": "hr", "bulgarian": "bg", "lithuanian": "lt", "latin": "la",
    "slovak": "sk", "slovenian": "sl", "latvian": "lv", "serbian": "sr", "estonian": "et", "persian": "fa",
    "belarusian": "be", "bosnian": "bs", "icelandic": "is", "macedonian": "mk", "albanian": "sq",
}
# the user names the language or chooses automatic detection: the languages a "Generate subtitles" request may name (Whisper's own languages, ISO 639-1), besides "auto"
REQUEST_LANGUAGES = frozenset(WHISPER_NAMES.values())
AUTO = "auto"
BAD_REQUEST_LANGUAGE = "Language: automatic or a language Whisper knows (a code like en or pl)"
# ISO 639-2 codes a server may send for the common languages -> ISO 639-1 (the file name uses the short one)
ISO3 = {"eng": "en", "pol": "pl", "deu": "de", "ger": "de", "fra": "fr", "fre": "fr", "spa": "es", "ita": "it",
        "rus": "ru", "ukr": "uk", "jpn": "ja", "zho": "zh", "chi": "zh", "por": "pt", "nld": "nl", "dut": "nl",
        "ces": "cs", "cze": "cs", "slk": "sk", "slo": "sk", "swe": "sv", "nor": "no", "dan": "da", "fin": "fi",
        "hun": "hu", "tur": "tr", "kor": "ko", "ara": "ar", "heb": "he", "ell": "el", "gre": "el",
        "hrv": "hr", "srp": "sr", "bul": "bg", "ron": "ro", "rum": "ro", "lit": "lt", "lav": "lv", "est": "et",
        "slv": "sl", "cat": "ca", "vie": "vi", "tha": "th", "hin": "hi", "ind": "id", "msa": "ms", "may": "ms",
        "fas": "fa", "per": "fa", "bel": "be", "isl": "is", "ice": "is"}
# subtitles the video already contains are extracted instead of generated: subtitle streams inside the video (ffprobe). Text ones become SRT files (ffmpeg -c:s srt); picture ones would need OCR
TEXT_CODECS = frozenset({"mov_text", "subrip", "srt", "ass", "ssa", "webvtt", "text"})
BITMAP_CODECS = frozenset({"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub", "dvb_teletext"})
PROBE_TIMEOUT = 60.0

# tests replace these (an httpx.MockTransport; a fake resolver)
_transport = None
# of a helper thread (``_call``): its ``cancel`` event is set when the job gave up waiting for it (the user's "Stop", an
# app stop): its ffmpeg is killed and the Whisper request is not sent. One per call: the next job may start before the
# thread has looked
_helper = threading.local()


def _given_up() -> bool:
    cancel = getattr(_helper, "cancel", None)
    return cancel is not None and cancel.is_set()


def _resolve(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})


class WhisperError(Exception):
    """A reason shown to the user (English, translated in the UI)."""


class Unreachable(WhisperError):
    """The server did not answer at all (connection refused, a name that does not resolve): the job stops."""


class Stepping(Exception):
    """0.90: the application stops while a subtitle file waits for the file locks: the job steps aside with the
    lesson left (it is done again after the restart), never "failed"."""


# --- settings ---------------------------------------------------------------------------------------------------------

def settings(db: Session) -> dict:
    stored = settings_store.get_setting(db, SETTING)
    return DEFAULTS | (stored if isinstance(stored, dict) else {})


def configured(cfg: dict) -> bool:
    return bool(cfg.get("url"))


def key_hint(key: str) -> str:
    return f"…{key[-4:]}" if len(key) > 8 else ""


def public(db: Session) -> dict:
    """What the admin panel sees: never the API key (``api_key_set`` and its last 4 characters only)."""
    cfg = settings(db)
    key = cfg.get("api_key") or ""
    return {"url": cfg.get("url") or "", "model": cfg.get("model") or DEFAULTS["model"],
            "language": cfg.get("language") or "", "api_key_set": bool(key), "api_key_hint": key_hint(key),
            "configured": configured(cfg), "ffmpeg": ffmpeg_path() is not None}


def clean_language(value) -> str:
    """"" (automatic) or an ISO 639-1/639-2 code in lower case; ValueError for anything else."""
    text = str(value or "").strip().lower()
    if not text or text == "auto":
        return ""
    if not LANG_RE.match(text):
        raise ValueError("Language: a code like en or pl, or automatic")
    return ISO3.get(text, text)


def save(db: Session, body: dict) -> dict:
    """Stores the admin's Whisper settings. ``api_key`` empty or absent keeps the stored one; ``clear_api_key: true``
    removes it. ValueError with a reason (``LOCAL_ONLY`` for a server outside the user's network)."""
    new = dict(settings(db))
    if "url" in body:
        url = str(body.get("url") or "").strip()
        new["url"] = check_url(url) if url else ""
    if "model" in body:
        model = str(body.get("model") or "").strip() or DEFAULTS["model"]
        if not MODEL_RE.match(model):
            raise ValueError("Model: a name like small, medium or large-v3")
        new["model"] = model
    if "language" in body:
        new["language"] = clean_language(body.get("language"))
    if body.get("clear_api_key"):
        new["api_key"] = ""
    key = body.get("api_key")
    if isinstance(key, str) and key.strip():
        if len(key) > 500 or any(ch in key for ch in "\r\n"):
            raise ValueError("API key: one line of text")
        new["api_key"] = key.strip()
    settings_store.set_setting(db, SETTING, new)
    db.commit()
    return public(db)


def _local_ip(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])  # an IPv6 zone ("fe80::1%eth0") is no part of the address
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in net for net in _LOCAL_NETS)


def check_url(url: str, *, resolve=None) -> str:
    """The base URL as stored (no trailing slash), or ValueError: ``BAD_URL`` for a malformed one, ``LOCAL_ONLY`` for a
    server outside the user's network (see the module text). ``resolve``: host -> addresses (tests)."""
    raw = str(url or "").strip()
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower().rstrip(".")
        parts.port  # noqa: B018 - a bad port raises ValueError here
    except ValueError:
        raise ValueError(BAD_URL) from None
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password or parts.query \
            or parts.fragment or any(ch.isspace() for ch in raw):
        raise ValueError(BAD_URL)
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        literal = True
    except ValueError:
        literal = False
    if literal:
        if not _local_ip(host):
            raise ValueError(LOCAL_ONLY)
    else:
        if "." in host and not host.endswith(".local"):
            raise ValueError(LOCAL_ONLY)
        try:
            addrs = (resolve or _resolve)(host)
        except (OSError, UnicodeError):
            raise ValueError(f"Whisper server: the name {host} does not resolve") from None
        if not addrs or not all(_local_ip(a) for a in addrs):
            raise ValueError(LOCAL_ONLY)
    return raw.rstrip("/")


def _client(timeout: float):
    import httpx

    return httpx.Client(timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT), follow_redirects=False,
                        trust_env=False, transport=_transport)


def _headers(cfg: dict) -> dict:
    key = cfg.get("api_key") or ""
    return {"Authorization": f"Bearer {key}"} if key else {}


def _http_error(code: int) -> WhisperError:
    if code in (401, 403):
        return WhisperError(f"Whisper refused the API key (HTTP {code})")
    return WhisperError(f"Whisper answered HTTP {code}")


def health(cfg: dict) -> dict:
    """"Test connection": ``GET {base}/health`` -> {"ok", "model", "loaded"}. WhisperError / ValueError with a reason."""
    import httpx

    if not configured(cfg):
        raise WhisperError(NOT_SET_UP)
    base = check_url(cfg["url"])
    try:
        with _client(HEALTH_TIMEOUT) as client:
            res = client.get(f"{base}/health", headers=_headers(cfg))
    except httpx.HTTPError as exc:
        raise Unreachable(f"Whisper is not reachable: {type(exc).__name__}") from None
    if res.status_code >= 300:
        raise _http_error(res.status_code)
    try:
        data = res.json()
    except ValueError:
        raise WhisperError("Whisper's answer is not JSON") from None
    if not isinstance(data, dict):
        raise WhisperError("Whisper's answer is not JSON")
    return {"ok": bool(data.get("ok")), "model": str(data.get("model") or ""), "loaded": bool(data.get("loaded"))}


# --- audio and transcription ------------------------------------------------------------------------------------------

def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def audio_dir() -> Path:
    from ..config import get_config

    return get_config().cache_dir / "whisper"


def clear_audio_dir() -> int:
    """Leftover audio of a crashed run (one transcription at a time: at a job's start nothing there is in use)."""
    n = 0
    folder = audio_dir()
    try:
        entries = list(folder.iterdir())
    except OSError:
        return 0
    for p in entries:
        if p.is_file() and p.name.endswith((AUDIO_EXT, ".srt")):
            try:
                p.unlink()
                n += 1
            except OSError:
                pass
    return n


def _ffmpeg(cmd: list[str], timeout: float) -> tuple[int, bytes]:
    """(exit code, error output) of an ffmpeg run; killed at ``timeout`` or once the job gave up (WhisperError)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    deadline = time.monotonic() + timeout
    while True:
        try:
            _out, err = proc.communicate(timeout=1.0)
            return proc.returncode, err or b""
        except subprocess.TimeoutExpired:
            if _given_up() or time.monotonic() > deadline:
                proc.kill()
                proc.communicate()
                raise WhisperError("Stopped" if _given_up() else "ffmpeg took too long to read the audio") from None


def extract_audio(video: Path, out: Path, duration: float = 0.0) -> None:
    """Mono 16 kHz Opus of ``video`` into ``out`` (ffmpeg). WhisperError with a reason."""
    exe = ffmpeg_path()
    if exe is None:
        raise WhisperError(FFMPEG_MISSING)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), *AUDIO_ARGS, str(out)]
    try:
        code, err = _ffmpeg(cmd, max(FFMPEG_TIMEOUT_MIN, duration))
    except OSError as exc:
        raise WhisperError(f"ffmpeg could not be started: {exc.strerror or exc}") from None
    if code != 0 or not out.is_file() or out.stat().st_size == 0:
        tail = err.decode("utf-8", "replace").strip().splitlines()
        raise WhisperError("ffmpeg could not read the audio" + (f": {tail[-1][:200]}" if tail else ""))


def ffprobe_path() -> str | None:
    return shutil.which("ffprobe")


def stream_lang(tag) -> str:
    """A stream's language tag (ISO 639-2 "pol"/"eng" from ffprobe) as the file name's code: ISO 639-1 when known,
    another valid code as it is, "" for none / "und" / anything else."""
    text = str(tag or "").strip().lower()
    if not text or text in ("und", "unk", "mis", "mul", "zxx", "qaa"):
        return ""
    return norm_lang(text)


def probe_subs(video: Path) -> list[dict] | None:
    """The subtitle streams inside ``video`` ([{"index", "codec", "lang", "title"}]; ffprobe reads the header only).
    None when ffprobe is missing or cannot read the file."""
    exe = ffprobe_path()
    if exe is None:
        return None
    cmd = [exe, "-v", "error", "-select_streams", "s", "-show_entries", "stream=index,codec_name:stream_tags=language,title",
           "-of", "json", str(video)]
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=PROBE_TIMEOUT, check=False)
        data = json.loads(done.stdout or b"{}") if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    out = []
    for st in data.get("streams") or []:
        if not isinstance(st, dict) or not isinstance(st.get("index"), int):
            continue
        tags = st.get("tags") if isinstance(st.get("tags"), dict) else {}
        out.append({"index": st["index"], "codec": str(st.get("codec_name") or "").lower(),
                    "lang": stream_lang(tags.get("language")), "title": str(tags.get("title") or "")[:80]})
    return out


def note_embedded(db: Session, c: VideoCourse, rel: str, st, streams: list[dict]) -> None:
    """Remembers what the lesson's file holds (from the probe of a job: never probed on a page view or a scan), for
    the lesson list's mark; valid while the file's size and date are the same. Commits."""
    try:
        data = json.loads(c.embedded_subs_json or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data[rel] = {"size": st.st_size, "mtime": int(st.st_mtime),
                 "text": [x["lang"] for x in streams if x["codec"] in TEXT_CODECS],
                 "bitmap": sum(1 for x in streams if x["codec"] in BITMAP_CODECS)}
    c.embedded_subs_json = json.dumps(data, ensure_ascii=False)
    db.commit()


def embedded_map(c: VideoCourse) -> dict:
    """The course's stored probe results by rel_path (0.90: parsed once by a caller that asks for every lesson)."""
    try:
        data = json.loads(c.embedded_subs_json or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def embedded_of(c: VideoCourse, lesson, data: dict | None = None) -> dict | None:
    """The stored probe result of a lesson ({"text": [langs], "bitmap": n}) while its file is the one probed.
    ``data``: ``embedded_map(c)`` read once by the caller."""
    entry = (data if data is not None else embedded_map(c)).get(lesson.rel_path)
    if not isinstance(entry, dict) or entry.get("size") != lesson.size or entry.get("mtime") != int(lesson.mtime):
        return None
    return {"text": entry.get("text") or [], "bitmap": int(entry.get("bitmap") or 0)}


def extract_streams(video: Path, texts: list[dict], forced: str) -> list[tuple[str, str]]:
    """Every text subtitle stream of ``video`` as SRT text: [(label, text)]. The label is the stream's language
    (no tag: the course's forced language, else "und"); a second stream of one language gets ".2" (".3", ...). A
    stream ffmpeg cannot convert, or an empty one, is left out. WhisperError when ffmpeg is missing."""
    exe = ffmpeg_path()
    if exe is None:
        raise WhisperError(FFMPEG_MISSING)
    folder = audio_dir()
    folder.mkdir(parents=True, exist_ok=True)
    seen: dict[str, int] = {}
    out = []
    for x in texts:
        tmp = folder / "{}-{}.srt".format(x["index"], secrets.token_hex(4))
        cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-map", f"0:{x['index']}",
               "-c:s", "srt", str(tmp)]
        try:
            code, _err = _ffmpeg(cmd, FFMPEG_TIMEOUT_MIN)
            text = tmp.read_text(encoding="utf-8", errors="replace") if code == 0 and tmp.is_file() else ""
        except (OSError, WhisperError):
            text = ""
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        if _given_up():
            break
        if not text.strip():
            continue
        lang = x["lang"] or forced or UNKNOWN_LANG
        seen[lang] = seen.get(lang, 0) + 1
        out.append((lang if seen[lang] == 1 else f"{lang}.{seen[lang]}", text))
    return out


def clear_stale_temps(c: VideoCourse) -> int:
    """0.90: hidden working files (``TEMP_PREFIX``) a crash left in the course's folders, older than an hour (a job
    starting on the course; a scan does the same through ``videos._node``)."""
    from . import videos
    from .write_guard import writes_allowed

    base = Path(c.path)
    if not writes_allowed(base):  # an in-place course: its folder is never walked for leftovers of the app's
        return 0
    try:
        if c.is_folder:
            folders = [Path(d) for d, _ds, _ns in os.walk(base)]
        else:
            folders = [base.parent]
    except OSError:
        return 0
    n = 0
    for folder in folders:
        try:
            with os.scandir(folder) as it:
                n += sum(1 for e in it if e.name.startswith(TEMP_PREFIX) and videos._drop_stale_temp(e))
        except OSError:
            continue
    return n


def _audio_path(ctx) -> Path:
    """A fresh name for one lesson's audio in ``audio_dir`` (job id + random part)."""
    return audio_dir() / "{}-{}{}".format(getattr(ctx, "job_id", 0), secrets.token_hex(4), AUDIO_EXT)


def request_timeout(duration: float) -> float:
    """Seconds the transcription of a lesson may take: 3 x its length + 2 min (a CPU needs about its length)."""
    if not duration or duration <= 0:
        return UNKNOWN_LENGTH_TIMEOUT
    return min(MAX_TIMEOUT, 3 * duration + 120)


def norm_lang(value) -> str:
    """A language as an ISO 639-1 code ("en", from "en", "eng", "english" or "en-US"); "" when it names none."""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if text in WHISPER_NAMES:
        return WHISPER_NAMES[text]
    if LANG_RE.match(text):
        return ISO3.get(text, text)
    from .video_sub_files import language_of

    return language_of(text)


def _ts(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(segments, text: str = "", duration: float = 0.0) -> str:
    """SRT from Whisper's segments ([{"start", "end", "text"}]); without segments one cue of the whole text. "" when
    there is no speech."""
    cues = []
    for seg in segments if isinstance(segments, list) else []:
        if not isinstance(seg, dict):
            continue
        words = " ".join(str(seg.get("text") or "").split())
        if not words:
            continue
        try:
            start, end = float(seg.get("start") or 0), float(seg.get("end") or 0)
        except (TypeError, ValueError):
            continue
        cues.append((start, max(end, start + 0.5), words))
    if not cues and " ".join(str(text or "").split()):
        cues.append((0.0, max(float(duration or 0), 1.0), " ".join(str(text).split())))
    out = []
    for n, (start, end, words) in enumerate(cues, 1):
        out += [str(n), f"{_ts(start)} --> {_ts(end)}", words, ""]
    return "\n".join(out)


def transcribe(cfg: dict, audio: Path, language: str | None, timeout: float) -> tuple[str, str]:
    """(SRT text, the language Whisper names) for ``audio``. ``Unreachable`` when the server does not answer at all,
    WhisperError for another failure, ValueError(LOCAL_ONLY) when the address is not local (checked again now).
    A failed request goes to the admins' banner, an answer marks Whisper as working again
    (services/service_alerts.py)."""
    from . import service_alerts

    try:
        out = _transcribe(cfg, audio, language, timeout)
    except WhisperError as exc:
        service_alerts.record_failure(ALERT_ID, "Whisper", service_alerts.classify(str(exc)), str(exc))
        raise
    service_alerts.record_ok(ALERT_ID)
    return out


ALERT_ID = "whisper"


def _transcribe(cfg: dict, audio: Path, language: str | None, timeout: float) -> tuple[str, str]:
    import httpx

    base = check_url(cfg.get("url") or "")
    data = {"model": cfg.get("model") or DEFAULTS["model"], "response_format": "verbose_json"}
    if language:
        data["language"] = language
    try:
        with _client(timeout) as client, audio.open("rb") as fh:
            res = client.post(f"{base}/v1/audio/transcriptions", data=data, headers=_headers(cfg),
                              files={"file": (audio.name, fh, "audio/ogg")})
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise Unreachable(f"Whisper is not reachable: {type(exc).__name__}") from None
    except httpx.TimeoutException:
        raise WhisperError(f"Whisper did not finish within {int(timeout // 60)} min") from None
    except httpx.HTTPError as exc:
        raise WhisperError(f"Whisper request failed: {type(exc).__name__}") from None
    if res.status_code >= 300:
        raise _http_error(res.status_code)
    try:
        answer = res.json()
    except ValueError:
        raise WhisperError("Whisper's answer is not JSON") from None
    if not isinstance(answer, dict):
        raise WhisperError("Whisper's answer is not JSON")
    srt = to_srt(answer.get("segments"), answer.get("text") or "", answer.get("duration") or 0)
    return srt, str(answer.get("language") or "")


# --- which files are the app's own --------------------------------------------------------------------------------------

def _sha1(path: Path) -> str | None:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return None


def lesson_gone(db: Session, c: VideoCourse) -> str:
    """Why a lesson's file is not found: it left the course, or the disk of the library is not there."""
    from . import library_disk

    return library_disk.why_gone(db, c.library, LESSON_GONE)


def records(db: Session, course_id: int) -> dict[str, VideoSubtitleFile]:
    return {r.rel_path: r for r in db.scalars(select(VideoSubtitleFile).where(VideoSubtitleFile.course_id == course_id))}


def is_generated(rec: VideoSubtitleFile | None, path: Path, *, note: bool = False) -> bool:
    """The file at ``path`` is what the app wrote (the record's SHA-1): only then may "overwrite" replace it.
    ``note`` (a job, which commits): a record of an older version learns the file's mtime (``mtime_ns``)."""
    if rec is None or _sha1(path) != rec.sha1:
        return False
    if note and rec.mtime_ns is None:
        try:
            rec.mtime_ns = path.stat().st_mtime_ns
        except OSError:
            pass
    return True


def looks_generated(rec: VideoSubtitleFile | None, st: os.stat_result, path: Path) -> bool:
    """0.90: the course page's mark: size and mtime as written (the stat the caller made; no read). A record of an
    older version (no ``mtime_ns``) falls back to the SHA-1."""
    if rec is None or st.st_size != rec.size:
        return False
    if rec.mtime_ns is not None:
        return st.st_mtime_ns == rec.mtime_ns
    return is_generated(rec, path)


def generated_paths(db: Session, c: VideoCourse) -> dict[str, str]:
    """rel_path -> source ("whisper" / "embedded" / "youtube" / "youtube_auto") of the course's subtitle files that are
    still exactly what the app wrote (the course page's mark)."""
    recs = records(db, c.id)
    if not recs or c.missing:
        return {}
    out: dict[str, str] = {}
    for x in c.lessons:
        for s in videos_subs(x):
            rel = s.get("rel_path") or ""
            rec = recs.get(rel)
            if rec is not None:
                path = sub_file(c, rel)
                try:
                    st = path.stat()
                except OSError:
                    continue
                if looks_generated(rec, st, path):
                    out[rel] = rec.source or "whisper"
    return out


def auto_paths(db: Session, c: VideoCourse) -> dict[str, str]:
    """rel_path -> source of the course's YouTube automatic captions ("youtube_auto": "YT auto") and machine
    translations ("youtube_translated": "YT translation") the app wrote, for every viewer's track label: the record's
    source and the file's size now (a stat, no read: the label only)."""
    recs = [r for r in records(db, c.id).values() if r.source in ("youtube_auto", "youtube_translated")]
    if not recs or c.missing:
        return {}
    out = {}
    for r in recs:
        try:
            if sub_file(c, r.rel_path).stat().st_size == r.size:
                out[r.rel_path] = r.source
        except OSError:
            continue
    return out


def course_root(c: VideoCourse) -> Path:
    return Path(c.path) if c.is_folder else Path(c.path).parent


def extras_root(c: VideoCourse, reading: bool = False) -> Path | None:
    """Where the app keeps a course's subtitle files when its library is in place (the data folder, the same
    relative paths as beside the lessons); None for a managed library (the files go next to the lessons).
    ``reading``: also the data folder of a library switched back to managed, while it holds files."""
    lib = getattr(c, "library", None)
    if c.id is None or lib is None or not getattr(lib, "in_place", False):
        if reading and c.id is not None:  # written while the library was in place: still found after a switch
            from ..config import get_config

            kept = get_config().data_dir / "extras" / f"video-{c.id}"
            if kept.is_dir():
                return kept
        return None
    from ..config import get_config

    return get_config().data_dir / "extras" / f"video-{c.id}"


def sub_file(c: VideoCourse, rel: str) -> Path:
    """The file of a subtitle entry: the data folder's copy for an in-place course (written by the app), else the
    one beside the lesson."""
    extras = extras_root(c, reading=True)
    if extras is not None:
        candidate = extras / rel
        if candidate.is_file():  # the data folder (SSD), never the library disk
            return candidate
    return course_root(c) / rel


def videos_subs(lesson) -> list[dict]:
    try:
        subs = json.loads(lesson.subtitles_json or "[]")
    except ValueError:
        return []
    return [s for s in subs if isinstance(s, dict)]


def course_language(db: Session, c: VideoCourse, cfg: dict | None = None) -> str:
    """The course's own choice, else the setting's default; "" = detect. Since the user's correction
    only the dialog's preselection, and the language of a job queued without one (an older request, "Extract
    subtitles from the files")."""
    if c.subtitle_language:
        return c.subtitle_language
    return (cfg or settings(db)).get("language") or ""


def request_language(value) -> str:
    """The language a "Generate subtitles" request names: "auto" -> "" (Whisper detects it), else an ISO 639-1 code
    of ``REQUEST_LANGUAGES`` (an ISO 639-2 code of a known one is accepted and shortened). ValueError otherwise."""
    text = str(value if value is not None else "").strip().lower()
    if text == AUTO:
        return ""
    try:
        code = clean_language(text)
    except ValueError:
        raise ValueError(BAD_REQUEST_LANGUAGE) from None
    if code not in REQUEST_LANGUAGES:
        raise ValueError(BAD_REQUEST_LANGUAGE)
    return code


def job_language(db: Session, c: VideoCourse, cfg: dict, params: dict) -> str:
    """The language of one run ("" = detect): the request's choice when it carried one (``params["language"]``, ""
    for automatic), else the course's / the setting's language as before the user's correction."""
    if params.get("language") is not None:
        return str(params["language"])
    return course_language(db, c, cfg)


def _target_name(video_name: str, lang: str) -> str | None:
    from .safe_move import NAME_MAX_BYTES

    name = f"{PurePosixPath(video_name).stem}.{lang}.srt"
    return name if len(name.encode("utf-8", "surrogateescape")) <= NAME_MAX_BYTES else None


def decide(subs: list[tuple[str, str, bool]], forced: str, overwrite: bool, video_name: str) -> str | None:
    """Before transcribing: why a lesson is skipped, or None to do it. ``subs`` = (file name, language label, the
    app's own file) of the lesson's subtitles now; ``forced`` = the language ("" = detect)."""
    if not overwrite:
        if forced:
            if any(norm_lang(label.split(".", 1)[0]) == forced or label.lower() == forced for _n, label, _own in subs):
                return "have"
            return None
        return "have" if subs else None
    if forced:  # the target is known: a user's file there is kept, so nothing to transcribe
        target = (_target_name(video_name, forced) or "").lower()
        if any(name.lower() == target and not own for name, _label, own in subs):
            return "owner"
    return None


# --- writing the file ---------------------------------------------------------------------------------------------------

def write_srt(db: Session, c: VideoCourse, folder: Path, video_name: str, lang: str, text: str, *,
              overwrite: bool, model: str, source: str = "whisper") -> tuple[str, str]:
    """Writes ``<stem>.<lang>.srt`` beside the lesson (``folder`` = its folder now). The caller holds FILES_LOCK and
    DUMP_LOCK with no write open. Returns (outcome, rel_path): "written" (a new file), "replaced" (the app's own file,
    with ``overwrite``), "have" (the app's own file without ``overwrite``), "owner" (a file the app did not write:
    kept, nothing written). Commits the record."""
    from .safe_move import rename_noreplace

    name = _target_name(video_name, lang)
    if name is None:
        raise WhisperError(NAME_TOO_LONG)
    root = Path(c.path) if c.is_folder else Path(c.path).parent
    extras = extras_root(c)
    if extras is not None:  # an in-place library: the file goes into the data folder, never beside the lesson
        try:
            folder = extras / Path(folder).relative_to(root)
        except ValueError:
            folder = extras
        root = extras
        folder.mkdir(parents=True, exist_ok=True)
    try:
        existing = next((Path(folder, n) for n in os.listdir(folder) if n.lower() == name.lower()), None)
    except OSError as exc:
        raise WhisperError(f"The lesson's folder cannot be read: {exc.strerror or exc}") from None
    target = existing or folder / name
    rel = target.relative_to(root).as_posix() if c.is_folder or extras is not None else target.name
    recs = records(db, c.id)
    if existing is not None:
        if not is_generated(recs.get(rel), existing, note=True):
            return "owner", rel
        if not overwrite:
            return "have", rel
    data = text.encode("utf-8")
    tmp = folder / f"{TEMP_PREFIX}{secrets.token_hex(6)}.srt"
    try:
        with open(tmp, "xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if existing is not None:
            os.replace(tmp, existing)  # the app's own file (checked above, under the locks)
            outcome = "replaced"
        else:
            try:
                rename_noreplace(tmp, target)
            except FileExistsError:  # appeared meanwhile (not under our locks: the user copying files)
                return "owner", rel
            outcome = "written"
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("Subtitles: working file %s left behind", tmp)
    digest = hashlib.sha1(data).hexdigest()
    try:
        mtime_ns = target.stat().st_mtime_ns
    except OSError:
        mtime_ns = None

    def record() -> None:  # every value set again: a "database is locked" retry rolled the last try back
        rec = db.scalar(select(VideoSubtitleFile).where(VideoSubtitleFile.course_id == c.id,
                                                        VideoSubtitleFile.rel_path == rel))
        if rec is None:
            rec = VideoSubtitleFile(course_id=c.id, rel_path=rel)
            db.add(rec)
        rec.lang, rec.sha1, rec.size, rec.created_at, rec.mtime_ns = lang, digest, len(data), utcnow(), mtime_ns
        rec.model, rec.source = (model if source == "whisper" else None), source

    from .. import jobs

    try:
        jobs.write_retrying(db, record)
    except Exception as exc:  # 0.90: never an SRT without its record (it would count as the user's file for ever)
        db.rollback()
        try:
            target.unlink()
        except OSError:
            log.warning("Subtitles: %s written but not recorded, and it could not be removed", target)
        raise WhisperError(f"The subtitle file could not be recorded: {exc}") from None
    audit.record("subtitles", None, target.name, None, target, video=c.id, outcome=outcome, source=source)
    return outcome, rel


# --- the job ------------------------------------------------------------------------------------------------------------

# the subtitle jobs of a course, one at a time: Whisper / extraction and YouTube (services/video_youtube.py)
JOBS = (JOB, "video_youtube_subs")


def active_job(db: Session, course_id: int) -> Job | None:
    """The course's subtitle job (Whisper or YouTube) that is queued or running (the course page's progress line; one
    at a time)."""
    for job in db.scalars(select(Job).where(Job.type.in_(JOBS), Job.status.in_(["queued", "running"])).order_by(Job.id)):
        try:
            if json.loads(job.params_json or "{}").get("course_id") == course_id:
                return job
        except ValueError:
            continue
    return None


def last_job(db: Session, course_id: int) -> Job | None:
    for job in db.scalars(select(Job).where(Job.type.in_(JOBS), Job.status.notin_(["queued", "running"]))
                          .order_by(Job.id.desc()).limit(200)):
        try:
            if json.loads(job.params_json or "{}").get("course_id") == course_id:
                return job
        except ValueError:
            continue
    return None


def _call(fn, ctx, rest: list, done: dict):
    """Runs ``fn`` (a request that may take an hour) in a helper thread; an application stop or maintenance makes the
    job step aside at once with ``rest`` left (the lesson being done included: it is done again after the restart).
    0.90: the user's "Stop" ends the job (JobStopped); either way ``cancel`` kills its ffmpeg and keeps the request
    unsent (one that is sent already runs on at the server until it is answered)."""
    from .. import jobs

    box: dict = {}
    cancel = threading.Event()

    def work():
        _helper.cancel = cancel
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - handed to the job's thread
            box["error"] = exc

    t = threading.Thread(target=work, name="whisper-request", daemon=True)
    t.start()
    while t.is_alive():
        t.join(1.0)
        if isinstance(ctx, jobs.JobContext):
            ctx.state["moved_at"] = time.time()  # a live request: the lane is working, not stalled (lane_status)
        if t.is_alive() and jobs.ending(ctx):
            cancel.set()
            jobs.cut_off(ctx, rest, done)
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _summary(ctx, counts: dict) -> str:
    from .. import jobs

    n = jobs.tally(ctx, **counts)
    out = (f"Subtitles: {n['extracted']} extracted from the files, {n['written']} made by Whisper, {n['have']} skipped "
           f"(they have subtitles), {n['owner']} kept (your own files), {n['silent']} without speech, "
           f"{n['failed']} failed")
    if n.get("bitmap"):
        out += f"; {n['bitmap']} with picture subtitles only (no text to extract)"
    if n.get("none"):
        out += f"; {n['none']} without text subtitles in the file"
    if n.get("youtube"):
        out += f"; {n['youtube']} from YouTube (the author's subtitles)"
    return out


def run(db: Session, ctx, params: dict) -> str:
    """Job ``JOB``: see ``_run``; 0.90: a stop by the user ends it with the counts so far (``counts``, filled by
    ``_run``)."""
    from .. import jobs

    counts: dict = {}
    try:
        return _run(db, ctx, params, counts)
    except jobs.JobStopped:  # 0.90: the user's "Stop": the files written so far stay
        raise jobs.JobStopped(f"{jobs.STOPPED_BY_OWNER} ({_summary(ctx, counts)})") from None


def _run(db: Session, ctx, params: dict, counts: dict) -> str:
    """Job ``video_subtitles`` {course_id, lessons: [rel_path] | None (= every lesson), overwrite, mode, language}.
    ``language``: the dialog's choice for this run, "" = automatic detection; absent = the course's
    / the setting's language (``job_language``). It names the file, is sent to Whisper, decides which lessons are
    skipped and labels an untagged embedded stream (automatic: "und"). ``mode``
    "auto" (default, "Generate subtitles"): text subtitles inside the video are extracted first, Whisper only for a
    lesson without one in the wanted language; "extract" ("Extract subtitles from the files"): extraction only, no
    Whisper (needs no Whisper server); with a request language every text stream is extracted (tagged ones under their
    tag, untagged ones under the chosen language, automatic: "und") and the skip check follows that language.
    "best" (0.90, "use the best available source"): per lesson the cheapest source first: text subtitles inside
    the file, else the author's subtitles from YouTube when the user confirmed the lesson's YouTube video
    (``video_youtube.author_subtitles``), else Whisper (a lesson that needs it while Whisper is not set up fails, the
    others are done)."""
    from .. import jobs, locks
    from . import videos

    mode = params.get("mode") if params.get("mode") in ("extract", "best") else "auto"
    cfg = settings(db)
    if ffmpeg_path() is None:
        return f"Not run: {FFMPEG_MISSING}"
    whisper_why = None
    if mode != "extract":
        try:
            if not configured(cfg):
                raise ValueError(NOT_SET_UP)
            check_url(cfg["url"])
        except ValueError as exc:
            whisper_why = str(exc)
        if whisper_why and mode == "auto":
            return f"Not run: {whisper_why}"
    c = db.get(VideoCourse, params.get("course_id"))
    if c is None or c.trashed or c.missing:
        return f"Not run: {COURSE_GONE}"
    wanted = params.get("lessons")
    rels = [x.rel_path for x in c.lessons if wanted is None or x.rel_path in set(wanted)]
    rels = jobs.rest_only(params, rels)
    overwrite = bool(params.get("overwrite"))
    forced = job_language(db, c, cfg, params)
    model = cfg.get("model") or DEFAULTS["model"]
    counts.update({"extracted": 0, "written": 0, "have": 0, "owner": 0, "silent": 0, "failed": 0, "bitmap": 0,
                   "none": 0, "youtube": 0})
    clear_audio_dir()
    clear_stale_temps(c)
    total = len(rels)
    ctx.update(progress=0, total=total)
    fails = 0
    for i, rel in enumerate(rels):
        jobs.yield_point(ctx, rels[i:], db, done=counts)
        db.refresh(c)
        if c.trashed or c.missing:
            return f"Stopped: {COURSE_GONE} ({_summary(ctx, counts)})"
        course = videos.course_at(Path(c.path), c.is_folder)
        lesson = next((x for x in (course.lessons if course else []) if course.rel(x.path) == rel), None)
        row = next((x for x in c.lessons if x.rel_path == rel), None)
        title = row.title if row is not None else PurePosixPath(rel).stem
        ctx.update(progress=i, message=f"Lesson {i + 1} of {total}: {title}")
        if lesson is None:
            ctx.fail_item(rel, lesson_gone(db, c))
            counts["failed"] += 1
            continue
        recs = records(db, c.id)
        subs = [(p.name, label, is_generated(recs.get(course.rel(p)), p, note=True)) for p, label in lesson.subtitles]
        why = decide(subs, forced, overwrite, lesson.path.name)
        if why:
            counts[why] += 1
            continue
        db.commit()  # nothing open while ffprobe, ffmpeg and Whisper work
        # 1. subtitles inside the video file: extracted, no Whisper for this lesson
        streams = probe_subs(lesson.path) if ffprobe_path() else None
        if streams is not None:
            note_embedded(db, c, rel, lesson.stat, streams)
        texts = [x for x in streams or [] if x["codec"] in TEXT_CODECS]
        # "Extract subtitles from the files" with a chosen language: every text stream, tagged
        # ones under their own tag; otherwise only when a stream is in the wanted language (else Whisper listens)
        if (texts and mode == "extract" and params.get("language") is not None) \
                or any(not forced or x["lang"] in (forced, "") for x in texts):
            try:
                outcomes = _call(lambda path=lesson.path, texts=texts: extract_streams(path, texts, forced),
                                 ctx, rels[i:], counts)
            except WhisperError as exc:
                outcomes = None
                log.info("Subtitles of %s not extracted: %s", lesson.path, exc)
            if outcomes:
                try:
                    results = [_write_locked(db, c, rel, label, text, overwrite, model, locks, source="embedded",
                                             ctx=ctx) for label, text in outcomes]
                except Stepping:
                    raise jobs.JobYielded({jobs.REST_IDS: list(rels[i:]), jobs.DONE_BEFORE: jobs.tally(ctx, **counts)},
                                          jobs.PAUSED_STOP) from None
                except WhisperError as exc:  # 0.90: this lesson's folder (unwritable, a name too long): the others go on
                    ctx.fail_item(rel, str(exc))
                    counts["failed"] += 1
                    continue
                if any(r in ("written", "replaced") for r in results):
                    counts["extracted"] += 1
                elif "gone" in results:
                    ctx.fail_item(rel, lesson_gone(db, c))
                    counts["failed"] += 1
                else:
                    counts["owner" if "owner" in results else "have"] += 1
                continue
            if mode == "extract":  # 0.90: text streams ffmpeg could not convert were counted nowhere
                ctx.fail_item(rel, NOT_CONVERTED)
                counts["failed"] += 1
                continue
        if streams and not texts and any(x["codec"] in BITMAP_CODECS for x in streams):
            counts["bitmap"] += 1  # picture subtitles: no text without OCR; Whisper as usual
        if mode == "extract":
            counts["none"] += 1  # no text stream (0.90: or none in the wanted language: was counted nowhere)
            continue
        # 2. (0.90, "best") the author's subtitles from YouTube, for a lesson whose video the user confirmed
        if mode == "best":
            from . import video_youtube

            try:
                got = video_youtube.author_subtitles(db, c, ctx, rel, lesson, course, forced, overwrite)
            except video_youtube.Stopped:
                jobs.check_stop(ctx)
                raise jobs.JobYielded({jobs.REST_IDS: list(rels[i:]), jobs.DONE_BEFORE: jobs.tally(ctx, **counts)},
                                      jobs.PAUSED_STOP) from None
            except Stepping:
                raise jobs.JobYielded({jobs.REST_IDS: list(rels[i:]), jobs.DONE_BEFORE: jobs.tally(ctx, **counts)},
                                      jobs.PAUSED_STOP) from None
            except WhisperError as exc:  # the file could not be written: this lesson only
                ctx.fail_item(rel, str(exc))
                counts["failed"] += 1
                continue
            if got == "written":
                counts["youtube"] += 1
                continue
            if got in ("have", "owner"):
                counts[got] += 1
                continue
            if got == "gone":
                ctx.fail_item(rel, lesson_gone(db, c))
                counts["failed"] += 1
                continue
            if whisper_why:
                ctx.fail_item(rel, whisper_why)
                counts["failed"] += 1
                continue
        # 3. Whisper
        ctx.update(message=f"Transcribing lesson {i + 1} of {total}: {title}")
        duration = row.duration_s if row is not None else 0.0
        audio = _audio_path(ctx)
        try:
            def work(path=lesson.path, audio=audio, duration=duration):
                extract_audio(path, audio, duration)
                if _given_up():  # 0.90: the job gave up on this lesson meanwhile: no request
                    return "", ""
                return transcribe(cfg, audio, forced or None, request_timeout(duration))
            srt, detected = _call(work, ctx, rels[i:], counts)
        except Unreachable as exc:
            ctx.fail_item(rel, str(exc))
            counts["failed"] += 1
            return f"Stopped: {exc} ({_summary(ctx, counts)})"
        except (WhisperError, ValueError) as exc:
            ctx.fail_item(rel, str(exc))
            counts["failed"] += 1
            fails += 1
            if fails >= MAX_FAILS_IN_A_ROW:
                return f"Stopped: {exc} ({_summary(ctx, counts)})"
            continue
        finally:
            try:
                audio.unlink()
            except OSError:
                pass
        fails = 0
        if not srt.strip():
            counts["silent"] += 1
            continue
        lang = forced or norm_lang(detected) or UNKNOWN_LANG
        try:
            outcome = _write_locked(db, c, rel, lang, srt, overwrite, model, locks, ctx=ctx)
        except Stepping:
            raise jobs.JobYielded({jobs.REST_IDS: list(rels[i:]), jobs.DONE_BEFORE: jobs.tally(ctx, **counts)},
                                  jobs.PAUSED_STOP) from None
        except WhisperError as exc:  # 0.90: one unwritable folder fails that lesson, not the job
            ctx.fail_item(rel, str(exc))
            counts["failed"] += 1
            continue
        if outcome in ("written", "replaced"):
            counts["written"] += 1
        elif outcome == "gone":
            ctx.fail_item(rel, lesson_gone(db, c))
            counts["failed"] += 1
        else:
            counts[outcome] += 1
    ctx.update(progress=total)
    return _summary(ctx, counts)


def _write_locked(db: Session, c: VideoCourse, rel: str, lang: str, srt: str, overwrite: bool, model: str,
                  locks, source: str = "whisper", ctx=None) -> str:
    """The write under FILES_LOCK + DUMP_LOCK (an accept or a trash moves the course meanwhile: its path is read again
    under the locks), then the course read again. Returns write_srt's outcome or "gone"."""
    from .. import jobs
    from . import videos

    db.commit()
    while not locks.FILES_LOCK.acquire(timeout=1.0):
        jobs.check_stop(ctx)  # 0.90: the user's "Stop" while it waits: this file is not written
        if jobs._stop.is_set() or jobs.ending(ctx):
            raise Stepping("Stopped before the subtitles could be written")
    try:
        with locks.background_hold():
            db.refresh(c)
            if c.trashed or c.missing:
                return "gone"
            course = videos.course_at(Path(c.path), c.is_folder)
            lesson = next((x for x in (course.lessons if course else []) if course.rel(x.path) == rel), None)
            if lesson is None:
                return "gone"
            try:
                outcome, _rel = write_srt(db, c, lesson.path.parent, lesson.path.name, lang, srt,
                                          overwrite=overwrite, model=model, source=source)
            except OSError as exc:
                db.rollback()
                raise WhisperError(f"The subtitle file could not be written: {exc.strerror or exc}") from None
            if outcome in ("written", "replaced"):
                videos.refresh(db, c)
            return outcome
    finally:
        locks.FILES_LOCK.release()


# --- downloads ----------------------------------------------------------------------------------------------------------

_VTT_TIME = re.compile(r"((?:\d{1,2}:)?\d{1,2}:\d{2})\.(\d{1,3})")


def vtt_to_srt(text: str) -> str:
    """WebVTT -> SRT: the header, NOTE/STYLE/REGION blocks and cue settings go, cues are numbered, "." -> "," in
    the timings (an hour part added when missing)."""
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿"))
    out = []
    n = 0
    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip() != ""]
        if not lines:
            continue
        head = lines[0].strip()
        if head.startswith("WEBVTT") or head.startswith(("NOTE", "STYLE", "REGION")):
            continue
        at = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if at is None:
            continue
        start, _arrow, rest = lines[at].partition("-->")
        end = rest.strip().split()[0] if rest.strip() else ""

        def fix(t: str) -> str:
            t = t.strip()
            m = _VTT_TIME.fullmatch(t)
            if not m:
                return t.replace(".", ",")
            hms, ms = m.group(1), m.group(2).ljust(3, "0")
            if hms.count(":") == 1:
                hms = "00:" + hms
            h, mi, s = hms.split(":")
            return f"{int(h):02d}:{int(mi):02d}:{int(s):02d},{ms}"

        n += 1
        out += [str(n), f"{fix(start)} --> {fix(end)}", *lines[at + 1:], ""]
    return "\n".join(out)


def as_srt(data: bytes, ext: str) -> bytes:
    """A subtitle file's bytes as SRT (an SRT as it is, a VTT converted)."""
    if ext.lower() == ".vtt":
        return vtt_to_srt(data.decode("utf-8", "replace")).encode("utf-8")
    return data


def srt_name(rel_path: str) -> str:
    p = PurePosixPath(rel_path)
    return p.name if p.suffix.lower() == ".srt" else f"{p.stem}.srt"


def course_zip(c: VideoCourse) -> tuple[bytes, int]:
    """Every lesson's subtitle files as SRT in one ZIP (paths as in the course; a loose video's names alone).
    Returns (bytes, number of files). ValueError when the files are over ``ZIP_MAX_BYTES``."""
    import io
    import zipfile

    from . import videos

    root = Path(c.path) if c.is_folder else Path(c.path).parent
    buf = io.BytesIO()
    total = n = 0
    used: set[str] = set()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for x in c.lessons:
            for s in videos_subs(x):
                rel = s.get("rel_path") or ""
                if not rel or ".." in PurePosixPath(rel).parts:
                    continue
                path = sub_file(c, rel)
                try:
                    if path.stat().st_size > videos.SUBTITLE_MAX:
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                total += len(data)
                if total > ZIP_MAX_BYTES:
                    raise ValueError("The subtitle files of this course are too big for one ZIP")
                name = str(PurePosixPath(rel).parent / srt_name(rel)) if "/" in rel else srt_name(rel)
                if name in used:
                    continue
                used.add(name)
                zf.writestr(name, as_srt(data, videos.ext_of(path)))
                n += 1
    return buf.getvalue(), n
