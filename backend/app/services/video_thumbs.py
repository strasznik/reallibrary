"""Frame covers and lesson thumbnails of video courses: "a thumbnail from the start of the video".

What the user sees:

* a COURSE cover from a frame of its first lesson (in the course's lesson order), drawn as a portrait cover (the whole
  frame over a blurred, darkened copy of itself, so a 16:9 frame is not cropped to a 2:3 card); a small THUMBNAIL next
  to every lesson in the course page's chapter list;
* the mode: Admin -> Libraries -> "Video course covers" (setting ``video_covers`` {"mode"}): "frame" (default) or
  "name" (the placeholder drawn from the title and author, as before); the course Edit dialog may override it
  (``VideoCourse.cover_mode``, lock "cover_mode", kept across rescans; None = as in the settings). A picture the user
  put in the course folder (``cover_source`` "folder") always wins over both. In "name" mode lessons show no frame
  thumbnails (the list keeps its plain layout); stored frames stay in the cache so switching back shows them at once;
* the frame: the first non-black frame of the first ``WINDOW_S`` seconds (``analyse``: ffmpeg decodes only that
  window at ``SAMPLE_FPS`` frames a second, scaled to a few dozen grey pixels, and is stopped at the first frame with
  more than ``BRIGHT_SHARE`` of its pixels at or above ``BLACK_LUMA``: a video starting with a picture costs one
  frame's read); none found = the frame at 10% of the length (the middle of a video shorter than the window). Seeking
  is ``-ss`` before ``-i`` (a keyframe seek, then decoding to the exact time), so a grab reads little of the file.

When: never inside a scan. ``note_read`` (called by ``videos.read_into`` for every new or changed course, and by
``refresh``) only compares what is stored with the lessons as read (by the lesson key: path + size + date, so a
changed file gets a new thumbnail and the old one is deleted); ``queue`` then puts ONE background job ``video_thumbs``
on the media lane (``jobs.MEDIA_LANE``, tier 3: the user's subtitle jobs go first, the job steps aside between two
courses for them, for the user's "Pause background work" and for an app stop). "Regenerate covers" (Admin, all
courses; a course page, that course) queues it with ``force`` at the user's tier. Missing ffmpeg: nothing is queued
(logged once), the placeholder stays. A file ffmpeg cannot decode: marked failed for that lesson key (logged once,
never tried again until the file changes or the user regenerates), the placeholder stays.

Files: ``<thumbnails>/video-thumbs/<course id>/<lesson key>.webp`` (``LESSON_W`` wide) and ``cover-<lesson key>.webp``
(``COVER_SIZE``), never next to the videos; the videos are only read (never written, never transcoded). The course's
folder goes when the course goes to the trash; the job's sweep removes folders of courses that are gone. Every ffmpeg
run has a timeout (``GRAB_TIMEOUT``) and is killed when the app stops.
"""

from __future__ import annotations

import io
import json
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from .. import iostats, settings_store
from ..models import VideoCourse

log = logging.getLogger(__name__)

SETTING = "video_covers"
JOB = "video_thumbs"
LOCK = "cover_mode"
FRAME, NAME = "frame", "name"
MODES = (FRAME, NAME)
DEFAULT_MODE = FRAME
WINDOW_S = 15.0  # the first seconds looked at for a non-black frame
SAMPLE_FPS = 2  # frames a second looked at inside the window
PROBE_W, PROBE_H = 32, 18  # the grey picture each looked-at frame is reduced to
BLACK_LUMA = 32  # a pixel darker than this is black (ffmpeg's blackframe default)
BRIGHT_SHARE = 0.02  # a frame is not black when more than this share of its pixels are not
FALLBACK_SHARE = 0.10  # no frame found: the frame at this share of the length
GRAB_TIMEOUT = 30.0  # one ffmpeg run at most (then killed)
GRAB_W = 640  # the grabbed frame's width at most (both thumbnails are made from it)
LESSON_W = 320
COVER_SIZE = (480, 720)
QUALITY = 80
FFMPEG_MISSING = "ffmpeg is not installed: frame covers cannot be made"
# 0.90: why a lesson has no thumbnail (``thumbs_json`` "reasons"): an audio-only lesson ("no video stream", the lesson
# list's audio mark), a file ffmpeg could not decode, or one that took longer than GRAB_TIMEOUT
NO_VIDEO = "no video stream"
UNREADABLE = "unreadable"
TIMED_OUT = "timed out"
FORCED = "forced_ids"  # 0.90: params of "Regenerate covers": the courses already reset (a resume does not reset them)

_warned_missing = False
_job_id: int | None = None  # 0.90: the running job (one at a time on the media lane), for the user's "Stop"
_procs: set[subprocess.Popen] = set()
_procs_lock = threading.Lock()


# --- mode ------------------------------------------------------------------------------------------------------------

def default_mode(db: Session | None) -> str:
    stored = settings_store.get_setting(db, SETTING) if db is not None else None
    mode = stored.get("mode") if isinstance(stored, dict) else None
    return mode if mode in MODES else DEFAULT_MODE


def save_default(db: Session, mode: str) -> dict:
    if mode not in MODES:
        raise ValueError("Video course covers: frame or name")
    settings_store.set_setting(db, SETTING, {"mode": mode})
    db.commit()
    return public(db)


def public(db: Session) -> dict:
    return {"mode": default_mode(db), "ffmpeg": ffmpeg_path() is not None}


def mode_of(c: VideoCourse, default: str | None = None) -> str:
    """The course's own choice, else the admin default (read through the row's session when not given)."""
    if c.cover_mode in MODES:
        return c.cover_mode
    return default if default in MODES else default_mode(object_session(c))


def frames_wanted(c: VideoCourse, default: str | None = None) -> bool:
    return mode_of(c, default) == FRAME


# --- files and state -------------------------------------------------------------------------------------------------

def lesson_key(x) -> str:
    """One lesson's file as it is (path, size, date): the stream addresses' key, and the thumbnail's name."""
    import hashlib

    return hashlib.sha1(f"{x.rel_path}|{x.size}|{int(x.mtime)}".encode("utf-8", "surrogateescape")).hexdigest()[:12]


def root() -> Path:
    from .pages import _cache_root

    return _cache_root("video-thumbs")


def folder(course_id: int) -> Path:
    return root() / str(int(course_id))


def lesson_file(course_id: int, key: str) -> Path:
    return folder(course_id) / f"{key}.webp"


def cover_frame_file(course_id: int, key: str) -> Path:
    return folder(course_id) / f"cover-{key}.webp"


def state(c: VideoCourse) -> dict:
    """{"lessons": {lesson key: "ok" | "failed"}, "cover": the lesson key of the stored frame cover or None,
    "reasons": {lesson key: why it failed} (0.90)}."""
    try:
        data = json.loads(c.thumbs_json or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    lessons, reasons = data.get("lessons"), data.get("reasons")
    return {"lessons": dict(lessons) if isinstance(lessons, dict) else {},
            "cover": data.get("cover") if isinstance(data.get("cover"), str) else None,
            "reasons": dict(reasons) if isinstance(reasons, dict) else {}}


def _save_state(c: VideoCourse, st: dict) -> None:
    out = {"lessons": st["lessons"], "cover": st["cover"]}
    reasons = {k: v for k, v in (st.get("reasons") or {}).items() if st["lessons"].get(k) == "failed"}
    if reasons:
        out["reasons"] = reasons
    c.thumbs_json = json.dumps(out, sort_keys=True)


def first_lesson(c: VideoCourse):
    return min(c.lessons, key=lambda x: x.idx) if c.lessons else None


def cover_key(c: VideoCourse, default: str | None = None) -> str | None:
    """The lesson key of the frame cover shown for this course now, or None (folder picture, "name" mode, not made
    yet or failed). 0.90: read from the stored state alone (no lesson load, no setting read with ``default``: the
    course lists call it per course): the stored cover is always the first lesson's, ``note_read`` drops it when the
    first lesson changes and the job's save (``_store``) when that happened while it ran."""
    if c.cover_source == "folder" or not frames_wanted(c, default):
        return None
    return state(c)["cover"]


def thumb_key(c: VideoCourse, lesson, default: str | None = None, st: dict | None = None) -> str | None:
    """The lesson's thumbnail key when one is stored and frames are wanted, else None. ``st``: the course's
    ``state`` read once by a caller that asks for every lesson."""
    if not frames_wanted(c, default):
        return None
    key = lesson_key(lesson)
    return key if (st or state(c))["lessons"].get(key) == "ok" else None


def audio_only(c: VideoCourse, lesson, st: dict | None = None) -> bool:
    """0.90: the thumbnail job found no video stream in the lesson's file (an audio lesson: the list's audio mark)."""
    key = lesson_key(lesson)
    st = st or state(c)
    return st["lessons"].get(key) == "failed" and st["reasons"].get(key) == NO_VIDEO


def note_read(c: VideoCourse) -> bool:
    """After a course was read (no commit): stored thumbnails of lesson files that are gone or changed are deleted
    and forgotten. True when frames are wanted and something is missing (the caller queues the job)."""
    st = state(c)
    keys = {lesson_key(x) for x in c.lessons}
    gone = [k for k in st["lessons"] if k not in keys]
    for k in gone:
        st["lessons"].pop(k, None)
        st["reasons"].pop(k, None)
        _unlink(lesson_file(c.id, k))
    first = first_lesson(c)
    first_key = lesson_key(first) if first is not None else None
    if st["cover"] and st["cover"] != first_key:
        _unlink(cover_frame_file(c.id, st["cover"]))
        st["cover"] = None
    if gone or c.thumbs_json is not None:
        _save_state(c, st)
    return needs_work(c)


def needs_work(c: VideoCourse, default: str | None = None) -> bool:
    if c.trashed or c.missing or not c.lessons or not frames_wanted(c, default):
        return False
    st = state(c)
    first = first_lesson(c)
    if c.cover_source != "folder" and st["cover"] != lesson_key(first) \
            and st["lessons"].get(lesson_key(first)) != "failed":
        return True
    return any(lesson_key(x) not in st["lessons"] for x in c.lessons)


def forget(c: VideoCourse) -> None:
    """The course went to the trash (or its thumbnails are made again): its folder and state go. No commit."""
    shutil.rmtree(folder(c.id), ignore_errors=True)
    c.thumbs_json = None


def _unlink(p: Path) -> None:
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass


# --- queueing --------------------------------------------------------------------------------------------------------

def available() -> bool:
    global _warned_missing
    if ffmpeg_path() is not None:
        return True
    if not _warned_missing:
        _warned_missing = True
        log.warning("%s (video courses keep their placeholder covers)", FFMPEG_MISSING)
    return False


def queue(course_ids: list[int] | None = None, *, force: bool = False, by_owner: bool = False) -> int | None:
    """The background job (one waiting row: a second request joins it); None when ffmpeg is missing."""
    if not available():
        return None
    from .. import jobs

    params: dict = {}
    if course_ids is not None:
        params["course_ids"] = sorted({int(i) for i in course_ids})
    if force:
        params["force"] = True
    return jobs.enqueue(JOB, params, by_owner=by_owner)


# --- ffmpeg ----------------------------------------------------------------------------------------------------------

def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def ffprobe_path() -> str | None:
    return shutil.which("ffprobe")


def _stopping() -> bool:
    """The app stops, maintenance begins, or (0.90) the user stopped the running job: a frame grab is killed at once."""
    from .. import jobs, maintenance_mode

    return jobs._stop.is_set() or maintenance_mode.paused() or (_job_id is not None and jobs.stop_pending(_job_id))


class _Watch:
    """Kills ``proc`` at its deadline or when the app stops (a frame grab never outlives either)."""

    def __init__(self, proc: subprocess.Popen, timeout: float):
        self.proc = proc
        self.deadline = time.monotonic() + timeout
        self.killed = False
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, name="video-thumb-watch", daemon=True)

    def __enter__(self):
        with _procs_lock:
            _procs.add(self.proc)
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._done.wait(0.2):
            if time.monotonic() > self.deadline or _stopping():
                self.killed = True
                _kill(self.proc)
                return

    def __exit__(self, *exc) -> None:
        self._done.set()
        _kill(self.proc)
        with _procs_lock:
            _procs.discard(self.proc)


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _base(exe: str) -> list[str]:
    return [exe, "-nostdin", "-hide_banner", "-loglevel", "error"]


def analyse(path: Path, window: float = WINDOW_S) -> tuple[float | None, int]:
    """(time of the first non-black frame in the first ``window`` seconds or None, frames looked at). ffmpeg stops
    as soon as one is found."""
    exe = ffmpeg_path()
    if exe is None:
        return None, 0
    size = PROBE_W * PROBE_H
    need = int(size * BRIGHT_SHARE)
    cmd = [*_base(exe), "-ss", "0", "-t", f"{window:.3f}", "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
           "-vf", f"fps={SAMPLE_FPS},scale={PROBE_W}:{PROBE_H}:flags=area,format=gray", "-f", "rawvideo", "-"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError:
        return None, 0
    seen = 0
    with _Watch(proc, GRAB_TIMEOUT):
        while True:
            data = _read_exact(proc.stdout, size)
            if len(data) < size:
                return None, seen
            if sum(1 for b in data if b >= BLACK_LUMA) > need:
                return seen / SAMPLE_FPS, seen + 1
            seen += 1


def _read_exact(fh, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = fh.read(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


def grab(path: Path, at: float) -> bytes | None:
    """One frame at ``at`` seconds as PNG (at most ``GRAB_W`` wide), or None."""
    return grab_why(path, at)[0]


def grab_why(path: Path, at: float) -> tuple[bytes | None, str]:
    """``grab`` and, when it failed, why: ``TIMED_OUT``, "stopping", or the last line of ffmpeg's error output
    (0.90: kept for the log and the lesson's reason)."""
    exe = ffmpeg_path()
    if exe is None:
        return None, FFMPEG_MISSING
    cmd = [*_base(exe), "-ss", f"{max(0.0, at):.3f}", "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
           "-frames:v", "1", "-vf", f"scale=w='min({GRAB_W},iw)':h=-2", "-f", "image2pipe", "-c:v", "png", "-"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    except OSError as exc:
        return None, f"ffmpeg could not be started: {exc.strerror or exc}"
    err = b""
    with _Watch(proc, GRAB_TIMEOUT) as watch:
        try:
            out, err = proc.communicate(timeout=GRAB_TIMEOUT + 5)
        except (subprocess.TimeoutExpired, ValueError):
            return None, TIMED_OUT
    if watch.killed:
        return None, "stopping" if _stopping() else TIMED_OUT
    if proc.returncode != 0 or not out:
        text = (err or b"").decode("utf-8", "replace").strip()
        if "matches no streams" in text:  # "-map 0:v:0" on a file without a video stream (an audio lesson)
            return None, NO_VIDEO
        lines = text.splitlines()
        return None, lines[-1][:300] if lines else f"ffmpeg exit code {proc.returncode}"
    return out, ""


def probe_duration(path: Path) -> float:
    exe = ffprobe_path()
    if exe is None:
        return 0.0
    cmd = [exe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError:
        return 0.0
    with _Watch(proc, GRAB_TIMEOUT):
        try:
            out, _ = proc.communicate(timeout=GRAB_TIMEOUT + 5)
        except (subprocess.TimeoutExpired, ValueError):
            return 0.0
    try:
        return max(0.0, float(out.decode().strip() or 0))
    except ValueError:
        return 0.0


def _dark(png: bytes) -> bool:
    from PIL import Image

    with Image.open(io.BytesIO(png)) as img:
        grey = img.convert("L").resize((PROBE_W, PROBE_H))
        data = grey.tobytes()
    return sum(1 for b in data if b >= BLACK_LUMA) <= int(len(data) * BRIGHT_SHARE)


def fallback_time(duration: float, looked: int, window: float = WINDOW_S) -> float:
    """No non-black frame in the window: 10% of the length, or the middle of a video the window covered whole."""
    if duration <= 0:
        return 0.0
    if duration <= window or looked < int(window * SAMPLE_FPS):
        return duration / 2
    return duration * FALLBACK_SHARE


def frame_of(path: Path, duration: float = 0.0) -> tuple[bytes | None, str]:
    """(PNG of the chosen frame or None, how it was chosen: "first" | "fallback" | the reason it failed)."""
    if ffmpeg_path() is None:
        return None, FFMPEG_MISSING
    if _stopping():
        return None, "stopping"
    at, looked = analyse(path)
    iostats.record("file_read")
    if at is not None:
        png = grab(path, at)
        if png is not None and _dark(png):  # the sample's time fell just before the picture: half a second on
            png = grab(path, at + 1.0 / SAMPLE_FPS) or png
        if png is not None:
            return png, "first"
    if _stopping():
        return None, "stopping"
    if not duration:
        duration = probe_duration(path)
    png, why = grab_why(path, fallback_time(duration, looked))
    if png is None and why == "stopping":
        return None, why
    if png is None and looked and duration:  # a fallback time past a broken end: the very start, black or not
        png, why = grab_why(path, 0.0)
    if png is None:
        if why == "stopping":
            return None, why
        return None, f"ffmpeg could not read a frame of this file: {why}"
    return png, "fallback"


def reason_of(how: str) -> str:
    """0.90: the stored reason of a failed lesson from ``frame_of``'s answer (an audio-only file: ``NO_VIDEO``)."""
    text = how.lower()
    if "matches no streams" in text or "does not contain any stream" in text or "no video stream" in text:
        return NO_VIDEO
    return TIMED_OUT if text.endswith(TIMED_OUT) else UNREADABLE


# --- pictures --------------------------------------------------------------------------------------------------------

def make_pictures(png: bytes, with_cover: bool) -> tuple[bytes, bytes | None]:
    """(the lesson thumbnail, the portrait course cover or None) from one frame."""
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    from . import images

    with Image.open(io.BytesIO(png)) as src:
        frame = src.convert("RGB")
    thumb = frame
    if frame.width > LESSON_W:
        thumb = frame.resize((LESSON_W, max(1, round(frame.height * LESSON_W / frame.width))),
                             Image.Resampling.LANCZOS)
    lesson = images.webp_bytes(thumb, QUALITY)
    if not with_cover:
        return lesson, None
    w, h = COVER_SIZE
    bg = ImageOps.fit(frame, COVER_SIZE, Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(28))
    bg = ImageEnhance.Brightness(bg).enhance(0.45)
    fg = ImageOps.contain(frame, (w, h), Image.Resampling.LANCZOS)
    if fg.width < w and fg.height < h:  # a small frame: as wide as the cover
        fg = frame.resize((w, max(1, round(frame.height * w / frame.width))), Image.Resampling.LANCZOS)
        if fg.height > h:
            fg = ImageOps.contain(frame, (w, h), Image.Resampling.LANCZOS)
    bg.paste(fg, ((w - fg.width) // 2, (h - fg.height) // 2))
    return lesson, images.webp_bytes(bg, QUALITY)


# --- the job ---------------------------------------------------------------------------------------------------------

def lesson_path(c: VideoCourse, lesson) -> Path | None:
    rel = Path(lesson.rel_path)
    if ".." in rel.parts or rel.is_absolute():
        return None
    base = Path(c.path) if c.is_folder else Path(c.path).parent
    return base / rel


def sweep(db: Session) -> int:
    """Folders of courses that are gone or in the trash."""
    keep = {str(i) for i in db.scalars(select(VideoCourse.id).where(VideoCourse.trashed.is_(False)))}
    n = 0
    try:
        entries = list(root().iterdir())
    except OSError:
        return 0
    for p in entries:
        if p.is_dir() and p.name not in keep:
            shutil.rmtree(p, ignore_errors=True)
            n += 1
    return n


def _store(db: Session, c: VideoCourse, st: dict) -> bool:
    """0.90: the job's state of one course written back, under DUMP_LOCK (a trash, an accept and a restore hold it):
    the row read again first; a course trashed, missing or gone meanwhile keeps what the trash left (nothing written,
    its folder of thumbnails removed: a restore makes them again). Keys of lessons a rescan dropped meanwhile go,
    and the cover when the first lesson changed meanwhile. Returns False when nothing was written."""
    from .. import jobs, locks

    db.commit()
    with locks.background_hold():
        if not jobs._fresh(db, c) or c.trashed or c.missing:
            db.rollback()
            if c not in db or c.trashed:
                shutil.rmtree(folder(c.id), ignore_errors=True)
            return False
        keys = {lesson_key(x) for x in c.lessons}
        st["lessons"] = {k: v for k, v in st["lessons"].items() if k in keys}
        first = first_lesson(c)
        if st["cover"] and (first is None or st["cover"] != lesson_key(first)):
            _unlink(cover_frame_file(c.id, st["cover"]))
            st["cover"] = None
        _save_state(c, st)
        db.commit()
    return True


def _remember_forced(db: Session, ctx, params: dict, forced: set[int]) -> None:
    """0.90: "Regenerate covers" notes the courses it reset in its own params (the job row), so a resume after a
    restart or a step aside goes on from there instead of resetting every course again. No commit."""
    from .. import jobs
    from ..models import Job

    params[FORCED] = sorted(forced)
    if isinstance(ctx, jobs.JobContext):
        from sqlalchemy import update

        db.execute(update(Job).where(Job.id == ctx.job_id).values(params_json=json.dumps(params, sort_keys=True)))


def _summary(ctx, made: int, failed: int, courses: int) -> str:
    from .. import jobs

    counts = jobs.tally(ctx, made=made, failed=failed, courses=courses)
    return (f"Video thumbnails: {counts['made']} made, {counts['failed']} failed (placeholder kept), "
            f"{counts['courses']} course(s)")


def run(db: Session, ctx, params: dict) -> str:
    from .. import jobs

    global _job_id
    _job_id = ctx.job_id if isinstance(ctx, jobs.JobContext) else None
    try:
        return _run(db, ctx, params)
    finally:
        _job_id = None


def _run(db: Session, ctx, params: dict) -> str:
    from .. import jobs
    from . import atomic

    if ffmpeg_path() is None:
        available()
        return FFMPEG_MISSING
    ids = params.get("course_ids")
    force = bool(params.get("force"))
    forced = {int(i) for i in params.get(FORCED) or []}
    if ids is None:
        sweep(db)
    query = select(VideoCourse).where(VideoCourse.trashed.is_(False), VideoCourse.missing.is_(False))
    if ids is not None:
        query = query.where(VideoCourse.id.in_([int(i) for i in ids]))
    default = default_mode(db)
    courses = [c for c in db.scalars(query.order_by(VideoCourse.id))
               if (force and c.id not in forced and frames_wanted(c, default)) or needs_work(c, default)]
    courses = jobs.rest_only(params, courses, key=lambda c: c.id)
    made = failed = done_courses = 0
    total = sum(len(c.lessons) for c in courses)
    step = 0
    ctx.update(progress=0, total=total)

    def done() -> dict:
        return {"made": made, "failed": failed, "courses": done_courses}

    try:
        for i, c in enumerate(courses):
            rest = [x.id for x in courses[i:]]
            jobs.yield_point(ctx, rest, db, done=done())
            if not jobs._fresh(db, c) or c.trashed or c.missing:
                continue
            if force and c.id not in forced:
                forget(c)
                forced.add(c.id)
                _remember_forced(db, ctx, params, forced)
                db.commit()
            st = state(c)
            first = first_lesson(c)
            want_cover = c.cover_source != "folder"
            cut = gone = False
            for lesson in list(c.lessons):
                step += 1
                key = lesson_key(lesson)
                is_first = first is not None and lesson.id == first.id
                need_cover = is_first and want_cover and st["cover"] != key
                if key in st["lessons"] and not (need_cover and st["lessons"][key] == "ok"):
                    continue
                # 0.90: a subtitle job queued meanwhile goes first (any tier), the work of this course so far is kept
                jobs.yield_point(ctx, rest, db, before=lambda c=c, st=st: _store(db, c, st), done=done())
                if _stopping():
                    cut = True
                    break
                ctx.update(progress=step, message=f"{c.title}: {lesson.title}")
                path = lesson_path(c, lesson)
                png, how = (None, "outside the course") if path is None else frame_of(path, lesson.duration_s or 0.0)
                if png is None and how != "stopping":
                    # 0.90: an accept or a trash may have moved the course while ffmpeg read the old path
                    db.commit()
                    if not jobs._fresh(db, c) or c.trashed or c.missing:
                        gone = True
                        break
                    now = lesson_path(c, lesson)
                    if now is not None and now != path:
                        path = now
                        png, how = frame_of(path, lesson.duration_s or 0.0)
                if png is None:
                    if how == "stopping":
                        cut = True
                        break
                    if path is None or not path.is_file():  # moved or gone meanwhile: the next run (rescan) tries it
                        log.info("Video thumbnail of %s / %s not made: the file is not there now", c.path,
                                 lesson.rel_path)
                        continue
                    st["lessons"][key] = "failed"
                    st["reasons"][key] = reason_of(how)
                    failed += 1
                    log.info("Video thumbnail of %s / %s not made: %s (the placeholder stays)", c.path, lesson.rel_path,
                             how)
                    continue
                try:
                    small, cover = make_pictures(png, need_cover)
                except Exception as exc:  # noqa: BLE001 - one odd picture never stops the job
                    st["lessons"][key] = "failed"
                    st["reasons"][key] = UNREADABLE
                    failed += 1
                    log.info("Video thumbnail of %s / %s not made: %s", c.path, lesson.rel_path, exc)
                    continue
                try:
                    folder(c.id).mkdir(parents=True, exist_ok=True)
                    atomic.write_bytes(lesson_file(c.id, key), small)
                    if cover is not None:
                        if st["cover"]:
                            _unlink(cover_frame_file(c.id, st["cover"]))
                            st["cover"] = None
                        atomic.write_bytes(cover_frame_file(c.id, key), cover)
                        st["cover"] = key
                except OSError as exc:  # the disk of the thumbnails (full, gone) says nothing about the lessons
                    log.warning("Video thumbnails cannot be stored: %s", exc)
                    _store(db, c, st)
                    return f"Stopped: {exc.strerror or exc} ({_summary(ctx, made, failed, done_courses)})"
                st["lessons"][key] = "ok"
                st["reasons"].pop(key, None)
                made += 1
            if gone:
                _store(db, c, st)  # writes nothing for a course in the trash; removes what the job made meanwhile
                continue
            if not _store(db, c, st):
                continue
            if not cut:
                done_courses += 1
            if _stopping():
                rest = [x.id for x in courses[i if cut else i + 1:]]
                jobs.yield_point(ctx, rest, db, done=done())
    except jobs.JobStopped:  # 0.90: the user's "Stop": what was made stays
        raise jobs.JobStopped(f"{jobs.STOPPED_BY_OWNER} ({_summary(ctx, made, failed, done_courses)})") from None
    return _summary(ctx, made, failed, done_courses)
