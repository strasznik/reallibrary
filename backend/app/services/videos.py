"""Training videos: video courses as a library kind of their own, modelled on audiobooks
(services/audiobooks.py, whose safe move machinery, move journal and signed addresses they share).

A COURSE is one row of ``video_courses`` (never ``comics``):

* a FOLDER ``<library>/<Author or platform>/<Course>/``: its CHAPTERS are the subfolders holding videos ("01 -
  Introduction"; videos lying directly in the course folder form one implicit chapter first), its LESSONS the video
  files (MP4, M4V, WebM, MKV, AVI, MOV, FLV, MPG/MPEG, VOB, WMV, TS/M2TS/MTS, 3GP) in natural order. Subtitles next to a lesson (``<lesson>.srt``/``.vtt``, also
  ``<lesson>.<lang>.srt``) belong to that lesson. Every other file is an ATTACHMENT: of the chapter it lies in (also in
  the chapter's ``Attachments``/``Resources``/``Materials``/``Materiały``/``Extras`` folder), else of the course. A
  picture called cover/poster/folder in the course folder is its cover;
* ONE loose video at the top of the library or of Dump/Videos (or next to course folders): a one-lesson course.

Which folder is the course (``_walk``): a folder with videos of its own is a course, its video subfolders its
chapters; a folder whose video subfolders all hold videos directly (no deeper course structure) is a course of
chapters when it lies two levels down (Author/Course), when its subfolders are named like chapters ("01 - ...",
"Section 2", "Moduł 3") or when it has an attachments folder; else (``Videos/<Author>/``) every subfolder is a course
of its own. In Dump/Videos there is no guessing: every top-level folder is exactly one course (its
video subfolders its chapters, "Example Academy/{Docker, Kubernetes}" included: the accepted trade-off), a loose
video at its top a one-lesson course; the author comes from the folder name ("[Platform] Course", "Course - Author",
"Author - Course", ``dump_name_hints``) or stays empty for the user. Every video ends up in exactly one course, and a folder course owns everything below it (the whole folder
moves on accept / trash), so a course never shares its folder with another one.

Intake: ``Dump/Videos`` (any case, also "Video", "Filmy"); nothing moves until the user accepts, which moves the
whole course folder to ``Videos/<Author>/<Course>`` (``audiobooks.move_folder``: name claimed by the move itself, a
journal until the commit, " (n)" when taken).

Disk budget: scans are directory listings + ``stat`` only; a lesson's length is read from its container header
(``media_duration``: the MP4/MOV ``mvhd`` box found by seeking from box header to box header, the WebM/MKV Segment
Info within the first 256 KB, the AVI main header, the FLV ``onMetaData`` duration, the WMV/ASF File Properties; for
MPEG program and transport streams, which have none, ``ffprobe``) only when the file is new or changed; never a whole
file. Covers:
a picture of the course folder (always wins), else a frame of the first lesson or the placeholder
drawn from the title, as the admin default or the course's Edit dialog says; lessons get frame thumbnails too. The
frames are never grabbed by a scan: ``read_into`` only notes what is missing (``video_thumbs.note_read``) and the scan
queues ONE background job on the media lane (services/video_thumbs.py, ffmpeg reading a few seconds per lesson).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import struct
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats, settings_store
from ..models import KIND_VIDEO, Library, TrashItem, VideoCourse, VideoLesson, VideoProgress, utcnow, LIBRARY_IN_PLACE
from . import audiobooks

log = logging.getLogger(__name__)

VIDEO_MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
              ".avi": "video/x-msvideo", ".mov": "video/quicktime",
              ".flv": "video/x-flv",  # no browser plays FLV, the page offers "Open in VLC"
              # MPG and WMV lessons too: more lesson types, played through "Open in VLC"
              # like FLV (no conversion); a 3GP may play in a phone's browser (the frontend asks canPlayType)
              ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".vob": "video/mpeg", ".wmv": "video/x-ms-wmv",
              ".ts": "video/mp2t", ".m2ts": "video/mp2t", ".mts": "video/mp2t", ".3gp": "video/3gpp"}
# containers without a length in a cheap header (MPEG program and transport streams): ffprobe reads it (new or changed
# lessons only, like every length)
FFPROBE_LENGTH = frozenset({".mpg", ".mpeg", ".vob", ".ts", ".m2ts", ".mts"})
FFPROBE_TIMEOUT = 30
VIDEO_EXTS = frozenset(VIDEO_MIME)
# an MP3 can be a video course lesson too, played as sound without a picture: audio files of a video
# course are LESSONS (played without a picture: the course cover in the player), never attachments, except inside an
# attachments folder. Types and MIME from the audiobooks' map (services/audiobooks.py AUDIO_MIME)
AUDIO_LESSON_MIME = {ext: audiobooks.AUDIO_MIME[ext]
                     for ext in (".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav")}
AUDIO_LESSON_EXTS = frozenset(AUDIO_LESSON_MIME)
LESSON_MIME = VIDEO_MIME | AUDIO_LESSON_MIME
LESSON_EXTS = frozenset(LESSON_MIME)
SUB_EXTS = frozenset({".srt", ".vtt"})
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
COVER_STEMS = ("cover", "poster", "folder", "thumbnail", "okladka", "okładka")
# a course's or a chapter's attachments folder (any case)
ATTACH_DIRS = frozenset({"attachments", "attachment", "resources", "materials", "materiały", "materialy", "extras",
                         "załączniki", "zalaczniki"})
ATTACH_DIR_NAME = "Attachments"  # made for an upload when the course or chapter has none
DUMP_FOLDERS = frozenset({"videos", "video", "filmy", "wideo"})  # Dump/Videos (any case)
DUMP_FOLDER_NAME = "Videos"
UNKNOWN_AUTHOR = "Unknown Author"
LOCKABLE = ("title", "author", "description")
MAX_DEPTH = 12  # folder levels below a root that are looked at (a loop of bind mounts must not run forever)
MAX_ATTACHMENTS = 2000  # per course (a code folder of 50,000 files is listed as its first 2,000)
JUNK = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})
# a subfolder named like a chapter: "01 - Intro", "1. Intro", "Section 2", "Moduł 3", "Week 4", "Part 5", ...
CHAPTER_NAME = re.compile(
    r"^\s*(?:\d{1,3}(?:\D|$)|(?:section|chapter|module|part|week|day|lesson|unit|lecture|rozdzia[łl]|modu[łl]|"
    r"lekcja|cz[eę][sś][cć]|sekcja|tydzie[ńn]|dzie[ńn])\s*[-_.]?\s*\d)", re.I)

# attachments a browser shows in a new tab (everything else downloads); HTML and SVG under a sandbox policy
VIEW_MIME = {".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
             ".markdown": "text/plain; charset=utf-8", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
             ".html": "text/html", ".htm": "text/html", ".xhtml": "application/xhtml+xml"}
SANDBOXED = frozenset({".html", ".htm", ".xhtml", ".svg"})
# HTML of a course (or an SVG) opened in a tab: an opaque origin without scripts (``sandbox`` without allow-scripts
# and allow-same-origin), so it can never run code in the app's origin or read its cookies; it may show pictures and
# styles of its own folder (relative addresses resolve to the signed folder address), links open in a new tab
SANDBOX_CSP = ("sandbox allow-popups allow-popups-to-escape-sandbox allow-downloads; default-src 'none'; "
               "img-src 'self' data:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; media-src 'self'; "
               "form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
ZIP_MAX_MEMBERS = 5000  # a ZIP's list on the course page shows at most this many entries
ZIP_MEMBER_MAX = 4 * 1024 ** 3  # one member downloaded (streamed, never held in memory) at most this big (declared)
SUBTITLE_MAX = 8 * 1024 * 1024
FILE_LINK_DAYS = 2  # the course page's signed folder address (attachments, HTML with its pictures)


def _skip(name: str) -> bool:
    from .scanner import walk_skip_dirs

    return name.startswith((".", "._")) or name in walk_skip_dirs() or name.lower() in JUNK


def ext_of(name: str | Path) -> str:
    return Path(str(name)).suffix.lower()


def is_video(name: str | Path) -> bool:
    """A lesson file: a video, or an audio recording."""
    return ext_of(name) in LESSON_EXTS and not Path(str(name)).name.startswith((".", "._"))


def is_audio(name: str | Path) -> bool:
    """An audio lesson (no picture)."""
    return ext_of(name) in AUDIO_LESSON_EXTS


def mime_of(name: str | Path) -> str:
    return LESSON_MIME.get(ext_of(name), "application/octet-stream")


def is_attach_dir(name: str) -> bool:
    return name.strip().lower() in ATTACH_DIRS


# --- where courses live ----------------------------------------------------------------------------------------

def dump_folder(dump: Library) -> Path | None:
    from .library import existing_folder

    return existing_folder(Path(dump.path), *DUMP_FOLDERS)


def dump_folders(dump: Library) -> list[Path]:
    try:
        return sorted(e for e in Path(dump.path).iterdir() if e.name.lower() in DUMP_FOLDERS and e.is_dir()
                      and not e.is_symlink())
    except OSError:
        return []


def in_area(library: Library | None, path: Path) -> bool:
    """A path a video scan owns: anything in a video library, or in the Dump's Videos folder."""
    if library is None:
        return False
    if library.kind == KIND_VIDEO and not library.is_dump:
        return True
    if not library.is_dump:
        return False
    try:
        parts = Path(path).relative_to(library.path).parts
    except ValueError:
        return False
    return bool(parts) and parts[0].lower() in DUMP_FOLDERS


def watched_file(library: Library | None, path: Path) -> bool:
    """watcher filter: in a video area every file matters (lessons, subtitles, attachments, covers)."""
    return in_area(library, path) and not Path(path).name.startswith(".")


def video_library(db: Session) -> Library | None:
    return db.scalar(select(Library).where(Library.kind == KIND_VIDEO, Library.is_dump.is_(False),
                                           Library.mode != LIBRARY_IN_PLACE,  # nothing is added to it
                                           Library.enabled.is_(True)).order_by(Library.sort_order, Library.id))


# --- finding courses on disk (listings + stat only) ------------------------------------------------------------

Stat = tuple[Path, os.stat_result]


@dataclass
class Node:
    path: Path
    videos: list[Stat] = field(default_factory=list)
    files: list[Stat] = field(default_factory=list)  # every other file directly in it
    dirs: list[Node] = field(default_factory=list)  # content subfolders
    attach: list[Node] = field(default_factory=list)  # attachments folders


def _node(folder: Path, depth: int = 0, *, attach: bool = False) -> Node:
    node = Node(folder)
    try:
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError as exc:
        log.warning("Cannot list %s: %s", folder, exc)
        return node
    for entry in entries:
        if _skip(entry.name):
            if entry.name.startswith(SUB_TEMP_PREFIX):
                _drop_stale_temp(entry)
            continue
        try:
            if entry.is_dir(follow_symlinks=False):
                if depth >= MAX_DEPTH:
                    continue
                child = _node(Path(entry.path), depth + 1, attach=attach or is_attach_dir(entry.name))
                (node.attach if (attach or is_attach_dir(entry.name)) else node.dirs).append(child)
            elif entry.is_file(follow_symlinks=False):
                item = (Path(entry.path), entry.stat())
                (node.videos if (not attach and ext_of(entry.name) in LESSON_EXTS) else node.files).append(item)
        except OSError:
            continue
    return node


# 0.90: the hidden working name of a subtitle file the subtitle jobs write (services/video_subtitles.py); one older than
# an hour was left by a crash (a write takes milliseconds) and goes when the folder is read
SUB_TEMP_PREFIX = ".rc-sub-"
SUB_TEMP_STALE_S = 3600.0


def _drop_stale_temp(entry: os.DirEntry) -> bool:
    from .write_guard import writes_allowed

    if not writes_allowed(entry.path):  # an in-place library: never touched (the app writes nothing there either)
        return False
    try:
        if entry.name.endswith(".srt") and entry.is_file(follow_symlinks=False) \
                and time.time() - entry.stat(follow_symlinks=False).st_mtime > SUB_TEMP_STALE_S:
            os.unlink(entry.path)
            log.info("Removed a subtitle working file left by a crash: %s", entry.path)
            return True
    except OSError:
        pass
    return False


def _any_video(node: Node) -> bool:
    return bool(node.videos) or any(_any_video(d) for d in node.dirs)


def _flat(node: Node) -> bool:
    """Videos directly in it and no subfolder holding more: a chapter folder."""
    return bool(node.videos) and not any(_any_video(d) for d in node.dirs)


def _natural(text: str) -> list:
    from .filename_parser import natural_key

    return natural_key(text)


@dataclass
class Lesson:
    path: Path
    stat: os.stat_result
    chapter: int
    subtitles: list[tuple[Path, str]] = field(default_factory=list)  # (file, language label or "")


@dataclass
class Course:
    """One course on disk: lessons in order, chapters, attachments (with their chapter or None) and the cover."""
    path: Path
    is_folder: bool
    lessons: list[Lesson] = field(default_factory=list)
    chapters: list[dict] = field(default_factory=list)
    attachments: list[tuple[Path, os.stat_result, int | None]] = field(default_factory=list)
    cover: Stat | None = None
    truncated: bool = False  # more attachments than MAX_ATTACHMENTS

    def rel(self, p: Path) -> str:
        return p.name if not self.is_folder else p.relative_to(self.path).as_posix()

    @property
    def exclusive(self) -> bool:  # a folder course owns all below it; a loose video only itself and its subtitles
        return self.is_folder


def _all_files(node: Node) -> list[Stat]:
    out = list(node.videos) + list(node.files)
    for d in node.dirs + node.attach:
        out += _all_files(d)
    return out


def _videos_below(node: Node) -> list[Stat]:
    out = list(node.videos)
    for d in node.dirs:
        out += _videos_below(d)
    return out


def _subtitles_for(video: Path, files: Iterable[Stat]) -> list[tuple[Path, str]]:
    """``<stem>.srt``/``.vtt`` and ``<stem>.<lang>.srt``/``.vtt`` in the video's folder."""
    stem = video.stem.lower()
    out = []
    for p, _st in files:
        if p.parent != video.parent or ext_of(p) not in SUB_EXTS:
            continue
        name = p.name[: -len(p.suffix)]
        if name.lower() == stem:
            out.append((p, ""))
        elif name.lower().startswith(stem + ".") and 0 < len(name) - len(stem) - 1 <= 16:
            out.append((p, name[len(stem) + 1:]))
    return sorted(out, key=lambda s: (s[1] != "", s[1].lower(), s[0].name))


def _cover_of(node: Node) -> Stat | None:
    pics = [(p, st) for p, st in node.files if ext_of(p) in IMAGE_EXTS]
    for stem in COVER_STEMS:
        for p, st in pics:
            if p.stem.lower() == stem or p.stem.lower().startswith(stem + " "):
                return p, st
    return None


def _single(video: Stat, siblings: list[Stat]) -> Course:
    p, st = video
    course = Course(p, False, chapters=[{"title": "", "folder": ""}])
    course.lessons.append(Lesson(p, st, 0, _subtitles_for(p, siblings)))
    return course


def _folder_course(node: Node) -> Course:
    course = Course(node.path, True)
    every = _all_files(node)
    used: set[Path] = set()
    chapter_dirs = sorted((d for d in node.dirs if _any_video(d)), key=lambda d: _natural(d.path.name))
    groups: list[tuple[str, str, list[Stat], Node | None]] = []
    if node.videos:
        groups.append(("", "", list(node.videos), None))
    for d in chapter_dirs:
        groups.append((d.path.name, d.path.relative_to(node.path).as_posix(), _videos_below(d), d))
    for ci, (title, folder, videos, _d) in enumerate(groups):
        course.chapters.append({"title": " ".join(title.replace("_", " ").split()), "folder": folder})
        for p, st in sorted(videos, key=lambda v: _natural(v[0].relative_to(node.path).as_posix())):
            subs = _subtitles_for(p, every)
            used.add(p)
            used.update(s for s, _ in subs)
            course.lessons.append(Lesson(p, st, ci, subs))
    course.cover = _cover_of(node)
    if course.cover is not None:
        used.add(course.cover[0])
    owner: dict[Path, int] = {}
    for ci, (_t, _f, _v, d) in enumerate(groups):
        if d is not None:
            for p, _st in _all_files(d):
                owner[p] = ci
    attachments = []
    for p, st in every:
        if p in used:
            continue
        attachments.append((p, st, owner.get(p)))
    attachments.sort(key=lambda a: (a[2] if a[2] is not None else -1, _natural(a[0].relative_to(node.path).as_posix())))
    if len(attachments) > MAX_ATTACHMENTS:
        attachments, course.truncated = attachments[:MAX_ATTACHMENTS], True
    course.attachments = attachments
    return course


def _walk(node: Node, depth: int, out: list[Course], dump: bool = False) -> None:
    if depth == 0:
        for v in node.videos:
            out.append(_single(v, node.files))
        for d in node.dirs:
            _walk(d, 1, out, dump)
        return
    if dump:  # in Dump/Videos every top-level folder is exactly one course (no author guessing)
        if _any_video(node):
            out.append(_folder_course(node))
        return
    video_dirs = [d for d in node.dirs if _any_video(d)]
    if not node.videos and not video_dirs:
        return  # no video: not a course (an author folder of pictures, an attachments-only leftover)
    nested = [d for d in video_dirs if not _flat(d)]
    if node.videos:
        if nested:  # a folder of courses with stray videos: each stray video is a course of its own
            for v in node.videos:
                out.append(_single(v, node.files))
            for d in node.dirs:
                _walk(d, depth + 1, out)
            return
        out.append(_folder_course(node))
        return
    if nested:
        for d in node.dirs:
            _walk(d, depth + 1, out)
        return
    numbered = sum(1 for d in video_dirs if CHAPTER_NAME.match(d.path.name))
    if depth >= 2 or numbered * 2 >= len(video_dirs) or node.attach:
        out.append(_folder_course(node))
        return
    for d in node.dirs:  # Videos/<Author>/: every subfolder is a course of its own
        _walk(d, depth + 1, out)


def discover(root: Path, *, dump: bool = False) -> list[Course]:
    """Every course under ``root`` (a video library or, ``dump``, a Dump/Videos folder: each top-level folder one
    course, its video subfolders its chapters), path order."""
    out: list[Course] = []
    if root.is_dir():
        _walk(_node(root), 0, out, dump)
    out.sort(key=lambda c: str(c.path))
    return out


def course_at(path: Path, is_folder: bool) -> Course | None:
    """The course at ``path`` as it is on disk now (listings + stat only), None when it is not there."""
    path = Path(path)
    if not is_folder:
        try:
            st = path.stat()
        except OSError:
            return None
        if not path.is_file():
            return None
        siblings = []
        try:
            with os.scandir(path.parent) as it:
                siblings = [(Path(e.path), e.stat()) for e in it if e.is_file() and not _skip(e.name)]
        except OSError:
            pass
        return _single((path, st), siblings)
    if not path.is_dir():
        return None
    node = _node(path)
    if not _any_video(node):
        return None
    return _folder_course(node)


def own_files(course: Course) -> list[Path]:
    """What belongs to the course: every file of a folder course (hidden ones too), a loose video and its subtitles."""
    if course.is_folder:
        return sorted(Path(d, n) for d, _ds, ns in os.walk(course.path) for n in ns)
    lesson = course.lessons[0]
    return [lesson.path] + [s for s, _ in lesson.subtitles]


def course_stamp(course: Course) -> str:
    """What the files are now: names, sizes and dates of lessons, subtitles, attachments and the cover."""
    h = hashlib.sha1()

    def add(kind: str, p: Path, st: os.stat_result | None = None, extra: object = "") -> None:
        size, mtime = (st.st_size, int(st.st_mtime)) if st is not None else (0, 0)
        h.update(f"{kind}|{course.rel(p)}|{size}|{mtime}|{extra}\n".encode("utf-8", "surrogateescape"))

    for c in course.chapters:
        h.update(f"chapter|{c['folder']}\n".encode("utf-8", "surrogateescape"))
    for lesson in course.lessons:
        add("lesson", lesson.path, lesson.stat, lesson.chapter)
        for s, lang in lesson.subtitles:
            add("sub", s, None, lang)
    for p, st, ch in course.attachments:
        add("att", p, st, ch)
    if course.cover is not None:
        add("cover", *course.cover)
    return h.hexdigest()[:40]


# --- lesson lengths from container headers (never a whole file) -------------------------------------------------

def _mp4_duration(fh, size: int) -> float:
    """The ``mvhd`` box of an MP4/M4V/MOV: top-level boxes are skipped by their headers (a ``moov`` at the end of a
    file that is not "fast start" costs a few seeks), the first child boxes of ``moov`` likewise."""

    def boxes(start: int, end: int, limit: int):
        pos, seen = start, 0
        while pos + 8 <= end and seen < limit:
            fh.seek(pos)
            head = fh.read(16)
            if len(head) < 8:
                return
            box_size, kind = struct.unpack(">I4s", head[:8])
            header = 8
            if box_size == 1:
                if len(head) < 16:
                    return
                box_size, header = struct.unpack(">Q", head[8:16])[0], 16
            elif box_size == 0:
                box_size = end - pos
            if box_size < header:
                return
            yield kind, pos + header, pos + box_size
            pos += box_size
            seen += 1

    for kind, body, end in boxes(0, size, 64):
        if kind != b"moov":
            continue
        for child, cbody, _cend in boxes(body, end, 64):
            if child != b"mvhd":
                continue
            fh.seek(cbody)
            data = fh.read(32)
            if not data:
                return 0.0
            if data[0] == 1 and len(data) >= 32:
                timescale, duration = struct.unpack(">IQ", data[20:32])
            elif len(data) >= 20:
                timescale, duration = struct.unpack(">II", data[12:20])
            else:
                return 0.0
            return duration / timescale if timescale and duration not in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF) else 0.0
        return 0.0
    return 0.0


def _vint(data: bytes, pos: int, keep_marker: bool) -> tuple[int, int]:
    first = data[pos]
    length = 1
    mask = 0x80
    while length <= 8 and not first & mask:
        mask >>= 1
        length += 1
    if length > 8 or pos + length > len(data):
        raise ValueError("bad EBML number")
    value = first if keep_marker else first & (mask - 1)
    for b in data[pos + 1: pos + length]:
        value = (value << 8) | b
    if not keep_marker and value == (1 << (7 * length)) - 1:
        value = -1  # unknown size
    return value, pos + length


def _ebml_duration(data: bytes) -> float:
    """Segment -> Info -> Duration x TimecodeScale of a WebM/MKV, from its first bytes."""

    def children(start: int, end: int):
        pos = start
        while pos < end and pos < len(data):
            eid, p = _vint(data, pos, True)
            size, p = _vint(data, p, False)
            stop = end if size < 0 else min(p + size, end)
            yield eid, p, stop, size < 0
            if size < 0:
                return
            pos = p + size

    try:
        for eid, body, end, _unknown in children(0, len(data)):
            if eid != 0x18538067:  # Segment
                continue
            for cid, cbody, cend, _u in children(body, end):
                if cid == 0x1F43B675:  # Cluster: Info comes before the media
                    return 0.0
                if cid != 0x1549A966:  # Info
                    continue
                scale, duration = 1_000_000, 0.0
                for iid, ibody, iend, _u2 in children(cbody, cend):
                    raw = data[ibody:iend]
                    if iid == 0x2AD7B1 and raw:
                        scale = int.from_bytes(raw, "big")
                    elif iid == 0x4489 and len(raw) in (4, 8):
                        duration = struct.unpack(">f" if len(raw) == 4 else ">d", raw)[0]
                return max(0.0, duration * scale / 1e9)
    except (ValueError, IndexError, struct.error):
        return 0.0
    return 0.0


def _avi_duration(data: bytes) -> float:
    i = data.find(b"avih")
    if i < 0 or i + 8 + 20 > len(data):
        return 0.0
    us_per_frame = struct.unpack("<I", data[i + 8:i + 12])[0]
    frames = struct.unpack("<I", data[i + 24:i + 28])[0]
    return us_per_frame * frames / 1e6


_FLV_DURATION = b"\x00\x08duration\x00"  # the onMetaData key "duration" followed by an AMF0 number marker


def _flv_duration(data: bytes) -> float:
    """An FLV's length from its ``onMetaData`` script tag (an AMF0 double after the key "duration"), which encoders
    write at the start of the file."""
    if not data.startswith(b"FLV"):
        return 0.0
    i = data.find(_FLV_DURATION)
    if i < 0 or i + len(_FLV_DURATION) + 8 > len(data):
        return 0.0
    seconds = struct.unpack(">d", data[i + len(_FLV_DURATION):i + len(_FLV_DURATION) + 8])[0]
    return seconds if seconds == seconds else 0.0  # NaN: not known


_ASF_HEADER = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
_ASF_FILE_PROPERTIES = bytes.fromhex("a1dcab8c47a9cf118ee400c00c205365")


def _asf_duration(data: bytes) -> float:
    """A WMV/ASF length from its File Properties Object (play duration in 100 ns units minus the preroll in ms), in
    the header at the file's start."""
    if not data.startswith(_ASF_HEADER):
        return 0.0
    i = data.find(_ASF_FILE_PROPERTIES)
    # GUID + size (24), file id (16), file size, creation date, packets (8 each), then play / send duration, preroll
    start = i + 24 + 16 + 24
    if i < 0 or start + 24 > len(data):
        return 0.0
    play, _send, preroll = struct.unpack("<QQQ", data[start:start + 24])
    return max(0.0, play / 10_000_000 - preroll / 1000)


def _ffprobe_duration(path: Path) -> float:
    """The length ffprobe gives (MPEG streams have no header to read it from); 0.0 without ffprobe or on any error."""
    import shutil
    import subprocess

    exe = shutil.which("ffprobe")
    if exe is None:
        return 0.0
    try:
        out = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=noprint_wrappers=1:nokey=1", str(path)],
                             capture_output=True, text=True, timeout=FFPROBE_TIMEOUT, check=False)
        return float(out.stdout.strip().splitlines()[0]) if out.returncode == 0 and out.stdout.strip() else 0.0
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return 0.0


def media_duration(path: Path) -> float:
    """Seconds of a video by its container header; 0.0 when it is not known (never an error). An audio lesson: the
    audiobooks' tag reader (mutagen)."""
    ext = ext_of(path)
    if ext in AUDIO_LESSON_EXTS:
        seconds = audiobooks.read_track(path).duration
        return round(seconds, 3) if 0 < seconds < 100 * 3600 else 0.0
    try:
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            iostats.record("file_read")
            if ext in (".mp4", ".m4v", ".mov", ".3gp"):
                seconds = _mp4_duration(fh, size)
            elif ext in (".webm", ".mkv"):
                seconds = _ebml_duration(fh.read(256 * 1024))
            elif ext == ".avi":
                seconds = _avi_duration(fh.read(8192))
            elif ext == ".flv":
                seconds = _flv_duration(fh.read(8192))
            elif ext == ".wmv":
                seconds = _asf_duration(fh.read(64 * 1024))
            elif ext in FFPROBE_LENGTH:
                seconds = -1.0  # below, with the file closed
            else:
                seconds = 0.0
    except (OSError, struct.error, ValueError) as exc:
        log.info("Cannot read the length of %s: %s", path, exc)
        return 0.0
    if seconds < 0:
        seconds = _ffprobe_duration(path)
    return round(seconds, 3) if 0 < seconds < 100 * 3600 else 0.0


# --- names -------------------------------------------------------------------------------------------------------

_TAGS = re.compile(r"\[[^\]]*\]|\{[^}]*\}")


def clean_name(text: str) -> str:
    """A folder or file name as a title: no "[FreeCourseSite.com]" tags, underscores; dots as spaces when the name
    has no spaces ("Container.Mastery.2024"). Never empty when the name was not."""
    raw = text.replace("_", " ")
    if " " not in raw.strip() and raw.count(".") >= 2:
        raw = raw.replace(".", " ")
    out = re.sub(r"\s+", " ", _TAGS.sub(" ", raw)).strip(" -–.")
    return out or re.sub(r"\s+", " ", raw).strip(" -–.") or text


_PLATFORM = re.compile(r"^\s*\[([^\[\].]{2,40})\]\s*(.+)$")  # "[Platform] Course" (a "[site.com]" tag is noise)
# words that make a side of "X - Y" a course title, never a person ("Container Mastery - Jan Example")
_COURSE_WORDS = frozenset("""course courses tutorial tutorials bootcamp masterclass mastery complete guide training crash
essentials fundamentals beginners beginner advanced zero hero edition part version introduction intro kurs kursu
szkolenie podstawy od zera dla poradnik""".split())
_NAME_WORD = re.compile(r"^[A-ZĄĆĘŁŃÓŚŹŻ][\w'.-]*$")


def _person(text: str) -> bool:
    """A side of a name that can be a person or a platform: 1-4 capitalised words, no digits, no course words."""
    words = text.split()
    return (1 <= len(words) <= 4 and len(text) <= 40 and not re.search(r"\d", text)
            and all(_NAME_WORD.match(w) for w in words) and not {w.lower() for w in words} & _COURSE_WORDS)


def dump_name_hints(name: str) -> tuple[str, str]:
    """(author, title) of a Dump course from its folder name: "[Platform] Course", "Course Name - Author",
    "Author - Course"; no author ("") when the name carries none (the user fills it on the Dump card)."""
    m = _PLATFORM.match(name)
    if m and _person(clean_name(m.group(1))):
        return clean_name(m.group(1)), clean_name(m.group(2))
    title = clean_name(name)
    if " - " in title:
        left, right = (x.strip() for x in title.split(" - ", 1))
        # a person here has at least two words ("Terraform - Complete Guide" names no author; a platform alone is
        # "[Platform] Course")
        lp, rp = _person(left) and " " in left, _person(right) and " " in right
        if rp and (not lp or len(right.split()) <= len(left.split())):
            return right, left  # "Course Name - Author" (a tie: the author is named last)
        if lp:
            return left, right
    return "", title


def _hints(root: Path, course: Course, *, dump: bool = False) -> tuple[str, str]:
    """(author, title) from the layout: ``<Author>/<Course>``; a loose video: its name (and its folder's). ``dump``:
    a Dump course is its top-level folder, author and title from that name (``dump_name_hints``)."""
    try:
        parts = list(course.path.relative_to(root).parts)
    except ValueError:
        parts = [course.path.name]
    if parts and parts[0].lower() in DUMP_FOLDERS and root.name.lower() not in DUMP_FOLDERS:
        parts = parts[1:]
    if not course.is_folder and parts:
        parts[-1] = Path(parts[-1]).stem
    if not parts:
        return "", ""
    if dump:
        return dump_name_hints(parts[0] if course.is_folder else parts[-1])
    title = clean_name(parts[-1])
    author = clean_name(parts[0]) if len(parts) >= 2 else ""
    if author == UNKNOWN_AUTHOR:
        author = ""
    return author, title


def lesson_title(p: Path) -> str:
    return " ".join(p.stem.replace("_", " ").split()) or p.name


# --- reading a course into its row ------------------------------------------------------------------------------

def locked(c: VideoCourse) -> set[str]:
    try:
        return set(json.loads(c.locked_fields_json or "[]"))
    except ValueError:
        return set()


def lock(c: VideoCourse, fields: Iterable[str]) -> None:
    c.locked_fields_json = json.dumps(sorted(locked(c) | set(fields)))


def unlock(c: VideoCourse, fields: Iterable[str]) -> None:
    c.locked_fields_json = json.dumps(sorted(locked(c) - set(fields)))


# --- lesson order ------------------------------------------------------------------------------------
# Lessons whose names carry no lesson number ("xqwzrtbn - 1280x720 240K.mp4": random tokens from a downloader) are in
# no meaningful order by name; the files' dates are the best evidence then. Per chapter: when NO lesson name of the
# chapter carries a number (technical tokens such as 1280x720, 240K, 720p, x264, 60fps, a year 19xx/20xx do not
# count), its lessons go by file date, oldest first, ties by name; else by name (natural order). The user may choose
# "name", "date" or "manual" per course (the Edit dialog; kept across rescans); "manual" follows the stored list of
# lesson paths, a lesson not in it goes to the end of its chapter in the automatic order.

ORDER_MODES = ("name", "date", "manual")
_TECH_TOKENS = re.compile(r"(?i)\b\d{2,5}\s*[x×]\s*\d{2,5}\b|\b\d+(?:[.,]\d+)?\s*(?:k|kb|kbps|m|mb|mbps|gb|fps|hz|khz|bit)\b"
                          r"|\b\d{3,4}[pi]\b|\b[xh]\.?26[45]\b|\b(?:mp4|mp3|m4v|h264|h265|aac|ac3|5\.1|7\.1)\b"
                          r"|\b(?:19|20)\d{2}\b|\b[48]k\b")


def has_lesson_number(name: str) -> bool:
    """A lesson name (without its extension) carries an ordering number: any digit left once technical tokens
    (resolution, bitrate, frame rate, codec, a year) are taken out."""
    stem = Path(name).stem if Path(name).suffix.lower() in LESSON_EXTS else name
    return bool(re.search(r"\d", _TECH_TOKENS.sub(" ", stem)))


def chapter_by_date(names: Iterable[str]) -> bool:
    """True when no lesson name of a chapter carries a number (then its lessons go by file date)."""
    names = list(names)
    return len(names) > 1 and not any(has_lesson_number(n) for n in names)


def manual_order(c: VideoCourse) -> list[str]:
    try:
        rows = json.loads(c.lesson_order_json or "[]")
    except ValueError:
        return []
    return [r for r in rows if isinstance(r, str)] if isinstance(rows, list) else []


def order_lessons(course: Course, mode: str | None = None, manual: list[str] | None = None) -> str:
    """Sorts ``course.lessons`` in place (chapters stay in their order) and returns the mode used per the rule above
    ("name", "date", "manual"; automatic: "date" when any chapter went by date, else "name")."""
    chapters: dict[int, list[Lesson]] = {}
    for lesson in course.lessons:
        chapters.setdefault(lesson.chapter, []).append(lesson)
    by_name = lambda x: _natural(course.rel(x.path))  # noqa: E731
    by_date = lambda x: (x.stat.st_mtime, _natural(course.rel(x.path)))  # noqa: E731
    rank = {rel: i for i, rel in enumerate(manual or [])}
    any_dated = False
    out: list[Lesson] = []
    for ch in sorted(chapters):
        lessons = chapters[ch]
        dated = chapter_by_date(x.path.name for x in lessons)
        any_dated = any_dated or dated
        # "manual": the stored list first, the rest after it in the automatic order
        auto = sorted(lessons, key=by_date if mode == "date" or (mode != "name" and dated) else by_name)
        if mode == "manual":
            pos = {id(x): i for i, x in enumerate(auto)}
            auto.sort(key=lambda x: (0, rank[course.rel(x.path)]) if course.rel(x.path) in rank else (1, pos[id(x)]))
        out += auto
    course.lessons[:] = out
    return mode if mode in ORDER_MODES else ("date" if any_dated else "name")


def auto_order(c: VideoCourse) -> str:
    """What the automatic rule gives this course now ("date" when any chapter's names carry no number)."""
    chapters: dict[int, list[str]] = {}
    for x in c.lessons:
        chapters.setdefault(x.chapter, []).append(Path(x.rel_path).name)
    return "date" if any(chapter_by_date(names) for names in chapters.values()) else "name"


def set_order(db: Session, c: VideoCourse, mode: str | None, paths: list[str] | None = None) -> None:
    """The user's lesson order: None / "auto" = the automatic rule again, "name" / "date", or "manual" with
    ``paths`` (lesson rel_paths in order; omitted = the order shown now). Kept across rescans; reads the course again
    (listings + stat) to apply it. Commits."""
    if mode in (None, "auto"):
        c.lesson_order = None
        c.locked_fields_json = json.dumps(sorted(locked(c) - {"lesson_order"}))
    elif mode in ORDER_MODES:
        c.lesson_order = mode
        if mode == "manual":
            known = {x.rel_path for x in c.lessons}
            chosen = [p for p in (paths if paths is not None else [x.rel_path for x in c.lessons]) if isinstance(p, str)]
            if paths is not None and (len(set(chosen)) != len(chosen) or not set(chosen) <= known):
                raise ValueError("The order must name lessons of this course once each (reload the page)")
            # lessons left out keep their place after the named ones (a list of one chapter keeps the others)
            rest = [x.rel_path for x in c.lessons if x.rel_path not in set(chosen)]
            keep = [p for p in manual_order(c) if p not in known]  # a trashed lesson keeps its place for a restore
            c.lesson_order_json = json.dumps(chosen + rest + keep, ensure_ascii=False)
        lock(c, ["lesson_order"])
    else:
        raise ValueError("Unknown lesson order")
    refresh(db, c)


def read_lessons(course: Course, old: dict[str, VideoLesson], extras: Path | None = None) -> list[dict]:
    """Lessons in order with lengths: a file whose size and date match ``old`` (by relative path) is not opened.
    ``extras``: an in-place course's subtitle folder in the data folder (``video_subtitles.extras_root``): the
    app's subtitle files there count as the lesson's too."""
    out = []
    for i, lesson in enumerate(course.lessons):
        rel = course.rel(lesson.path)
        prev = old.get(rel)
        st = lesson.stat
        if prev is not None and prev.size == st.st_size and abs(prev.mtime - st.st_mtime) < 1 and prev.duration_s:
            duration = prev.duration_s
        else:
            duration = media_duration(lesson.path)
        subs = [{"rel_path": course.rel(s), "lang": lang} for s, lang in lesson.subtitles]
        if extras is not None:
            here = extras / rel
            try:
                files = [(p, None) for p in here.parent.iterdir() if p.is_file()]
            except OSError:
                files = []
            seen = {s["rel_path"] for s in subs}
            for s, lang in _subtitles_for(here, files):
                r = s.relative_to(extras).as_posix()
                if r not in seen:
                    subs.append({"rel_path": r, "lang": lang})
        out.append({"idx": i, "chapter": lesson.chapter, "rel_path": rel, "title": lesson_title(lesson.path),
                    "duration_s": duration, "size": st.st_size, "mtime": st.st_mtime,
                    "subtitles_json": json.dumps(subs, ensure_ascii=False)})
    return out


def apply_read(c: VideoCourse, course: Course, root: Path, lessons: list[dict], *, dump: bool = False) -> None:
    keep = locked(c)
    author, title = _hints(root, course, dump=dump)
    values = {"title": title or course.path.stem, "author": author or None}
    for name, value in values.items():
        if name not in keep:
            setattr(c, name, value)
    c.lessons[:] = [VideoLesson(**x) for x in lessons]
    c.lesson_count = len(lessons)
    c.duration_s = sum(x["duration_s"] for x in lessons)
    c.total_size = sum(x["size"] for x in lessons) + sum(st.st_size for _p, st, _c in course.attachments)
    c.chapters_json = json.dumps(course.chapters, ensure_ascii=False)
    c.attachments_json = json.dumps([{"rel_path": course.rel(p), "size": st.st_size, "mtime": st.st_mtime,
                                      "chapter": ch} for p, st, ch in course.attachments]
                                    + ([{"truncated": True}] if course.truncated else []), ensure_ascii=False)
    c.is_folder = course.is_folder
    c.cover_source = "folder" if course.cover is not None else "placeholder"
    c.error = None if lessons else "No video found"
    c.updated_at = utcnow()


def attachments_of(c: VideoCourse) -> tuple[list[dict], bool]:
    try:
        rows = json.loads(c.attachments_json or "[]")
    except ValueError:
        return [], False
    truncated = any(r.get("truncated") for r in rows)
    return [r for r in rows if "rel_path" in r], truncated


def chapters_of(c: VideoCourse) -> list[dict]:
    try:
        return json.loads(c.chapters_json or "[]")
    except ValueError:
        return []


# --- covers (thumbnails folder) ----------------------------------------------------------------------------------

def cover_file(course_id: int) -> Path:
    from .pages import _cache_root

    return _cache_root("video-covers") / f"{course_id}.webp"


def cover_url(c: VideoCourse, default: str | None = None) -> str:
    """``default``: the admin's cover mode, read once by a caller listing many courses (0.90: else one settings read
    per course). The version names what the picture is drawn from: the files (stamp), the frame cover's lesson, and
    for the placeholder (drawn from the title and author) the last edit (0.90: a renamed course showed the old
    placeholder under an address cached for a year)."""
    from . import video_thumbs

    frame = video_thumbs.cover_key(c, default)  # a frame cover once the background job made it
    version = (c.stamp or "0")[:12]
    if frame:
        version += f"-f{frame[:8]}"
    elif c.cover_source != "folder" and c.updated_at:
        version += f"-u{int(c.updated_at.timestamp() * 1_000_000):x}"
    return f"/api/videos/{c.id}/cover?v={version}"


def shown_cover(c: VideoCourse) -> Path:
    """The picture the course shows now: its frame cover (when wanted and made), else the stored folder picture or
    placeholder."""
    from . import video_thumbs

    frame = video_thumbs.cover_key(c)
    if frame:
        path = video_thumbs.cover_frame_file(c.id, frame)
        if path.is_file():
            return path
    return cover_file(c.id)


def store_cover(c: VideoCourse, data: bytes | None) -> None:
    from . import atomic, images
    from .books import placeholder_cover

    thumb = None
    if data:
        try:
            thumb = images.thumbnail(data, 480, quality=82)
        except Exception as exc:  # noqa: BLE001 - a broken picture: the placeholder instead
            log.info("Course %s: cover picture unreadable (%s)", c.path, exc)
            c.cover_source = "placeholder"
    if thumb is None:
        thumb = images.thumbnail(placeholder_cover(c.title or "?", c.author), 480, quality=82)
    try:
        atomic.write_bytes(cover_file(c.id), thumb)
    except OSError as exc:
        log.warning("Course %s: cover not stored: %s", c.id, exc)


# --- scanning ----------------------------------------------------------------------------------------------------

def _rows_of(db: Session, library: Library) -> dict[str, VideoCourse]:
    rows = db.scalars(select(VideoCourse).where(VideoCourse.library_id == library.id, VideoCourse.trashed.is_(False)))
    return {c.path: c for c in rows}


def _busy(st: os.stat_result, now: float) -> bool:
    from . import scanner

    quiet = scanner.COPY_QUIET_SECONDS
    return now - st.st_mtime < quiet or (st.st_size == 0 and now - max(st.st_mtime, st.st_ctime) < quiet)


def read_into(db: Session, row: VideoCourse, course: Course, root: Path, *, dump: bool = False) -> bool:
    """Reads ``course`` into ``row`` (lengths of new or changed lessons only) and stores its cover. No commit.
    True when frame thumbnails are missing (the caller queues ``video_thumbs.queue``; never grabbed here)."""
    from . import video_thumbs

    old = {x.rel_path: x for x in row.lessons}
    row.stamp = course_stamp(course)  # of the files as found (in name order): the order below never changes it
    from .hidden_media import hidden_course_rels

    hidden = hidden_course_rels(db, row.id) if row.id is not None else set()
    if hidden:  # an in-place course's lessons and attachments the user hid: not part of the course in the app
        course.lessons = [x for x in course.lessons if course.rel(x.path) not in hidden]
        course.attachments = [a for a in course.attachments if course.rel(a[0]) not in hidden]
    order_lessons(course, row.lesson_order, manual_order(row))
    from .video_subtitles import extras_root

    lessons = read_lessons(course, old, extras_root(row, reading=True))
    apply_read(row, course, root, lessons, dump=dump)
    db.flush()
    cover = None
    if course.cover is not None:
        try:
            cover = course.cover[0].read_bytes()
            iostats.record("file_read")
        except OSError:
            cover = None
    store_cover(row, cover)
    return video_thumbs.note_read(row)



def scan_root(db: Session, library: Library, *args, **kwargs) -> dict:
    """``_scan_root`` under the folder rules of the library (an in-place library's own "My notes" folders are
    content: ``scanner.walk_rules``)."""
    from .scanner import walk_rules

    with walk_rules(library):
        return _scan_root(db, library, *args, **kwargs)

def _scan_root(db: Session, library: Library, root: Path, *, progress: Callable[[str], None] | None = None,
              force: bool = False, roots: list[Path] | None = None) -> dict:
    """New, changed and gone courses under ``root`` (a video library, or Dump/Videos; ``roots``: every video folder
    of the Dump). One commit per course; files still being copied wait for ``scanner.copies_done``."""
    from .scanner import note_copying

    roots = list(roots or [root])
    stats = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    if not any(r.is_dir() for r in roots):
        stats["skipped"] = True
        return stats
    known = _rows_of(db, library)
    from .hidden_media import hidden_paths

    hidden = hidden_paths(db, VideoCourse, library.id)  # in-place libraries: hidden courses stay hidden
    found_courses = sorted((c for r in roots if r.is_dir() for c in discover(r, dump=library.is_dump)
                            if str(c.path) not in hidden), key=lambda c: str(c.path))
    root_of = {str(c.path): r for r in roots for c in found_courses if audiobooks._inside(c.path, r) or c.path == r}
    live = [c for c in known.values() if not c.missing]
    if not found_courses and len(live) > 3:  # an empty mount point must not mark every course missing
        log.warning("Video courses in %s look unmounted (nothing found, %d known): skipped", root, len(live))
        stats["skipped"] = True
        return stats
    found = {str(c.path) for c in found_courses}
    for path, row in known.items():
        if path not in found and not row.missing:
            row.missing = True
            stats["missing"] += 1
    db.commit()
    changed: list[int] = []
    thumbs = False  # frame thumbnails missing somewhere: one background job after the scan
    now = time.time()
    for i, course in enumerate(found_courses, 1):
        stats["seen"] += 1
        busy = [(x.path, x.stat) for x in course.lessons if _busy(x.stat, now)]
        if busy:
            for p, st in busy:
                note_copying(p, st)
            stats["copying_units"] = stats.get("copying_units", 0) + 1  # named in the scan's result
            continue
        stamp = course_stamp(course)
        row = known.get(str(course.path))
        if row is not None and row.stamp == stamp and not row.missing and not force:
            continue
        if row is None:  # moved or renamed outside the app: the same files under a missing row keep its id
            row = db.scalar(select(VideoCourse).where(VideoCourse.missing.is_(True), VideoCourse.trashed.is_(False),
                                                      VideoCourse.stamp == stamp).limit(1))
            if row is not None:
                log.info("Video course re-attached: %s -> %s", row.path, course.path)
                row.path, row.library_id, row.missing, row.is_folder = str(course.path), library.id, False, course.is_folder
                db.commit()
                if not force:
                    changed.append(row.id)
                    continue
        if progress:
            progress(f"{library.name}: {course.path.name} ({i}/{len(found_courses)})")
        try:
            if row is None:
                row = VideoCourse(path=str(course.path), library_id=library.id, added_at=utcnow())
                db.add(row)
                db.flush()
            row.library_id, row.missing = library.id, False
            db.commit()  # nothing open while the files are read
            thumbs = read_into(db, row, course, root_of.get(str(course.path), root), dump=library.is_dump) or thumbs
            db.commit()
            changed.append(row.id)
            stats["new_or_changed"] += 1
            if row.error:
                stats["errors"] += 1
        except Exception as exc:  # noqa: BLE001 - one broken course never stops the scan
            db.rollback()
            log.warning("Video course %s skipped: %s", course.path, exc)
            stats["errors"] += 1
    stats["changed_ids"] = changed
    if thumbs:
        from . import video_thumbs

        video_thumbs.queue()
    if library.is_dump and changed:
        # a new Dump course gets the AI's category proposal in the background
        from . import video_category_ai

        try:
            video_category_ai.queue_new(db, changed)
        except Exception as exc:  # noqa: BLE001 - a proposal never fails the scan
            db.rollback()
            log.warning("Video categories: AI proposals not queued: %s", exc)
    return stats


def scan_library(db: Session, library: Library, *, progress=None, force: bool = False) -> dict:
    return scan_root(db, library, Path(library.path), progress=progress, force=force)


def scan_dump(db: Session, dump: Library, *, progress=None) -> dict:
    folders = dump_folders(dump)
    if not folders:
        for c in _rows_of(db, dump).values():
            c.missing = True
        db.commit()
        return {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    return scan_root(db, dump, folders[0], progress=progress, roots=folders)


def scan_paths(db: Session, libraries: list[Library], paths: Iterable[Path]) -> dict:
    from .scanner import library_for_path

    roots: dict[int, Library] = {}
    for path in paths:
        library = library_for_path(libraries, Path(path))
        if library is None or not in_area(library, Path(path)) or not library.enabled:
            continue
        roots[library.id] = library
    total = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    for library in roots.values():
        stats = scan_dump(db, library) if library.is_dump else scan_library(db, library)
        for k in total:
            total[k] += stats.get(k, 0)
    return total


def _root_for(db: Session, c: VideoCourse) -> Path:
    lib = c.library
    if lib.is_dump:
        return next((f for f in dump_folders(lib) if audiobooks._inside(Path(c.path), f)), Path(lib.path))
    return Path(lib.path)



def refresh(db: Session, c: VideoCourse) -> VideoCourse:
    from .scanner import walk_rules

    with walk_rules(c.library):
        return _refresh(db, c)

def _refresh(db: Session, c: VideoCourse) -> VideoCourse:
    """Reads one course again right away (after an upload, a move or a trash of one of its attachments). Commits."""
    course = course_at(Path(c.path), c.is_folder)
    if course is None:
        return c
    db.commit()
    thumbs = read_into(db, c, course, _root_for(db, c), dump=c.library.is_dump)
    db.commit()
    if thumbs:
        from . import video_thumbs

        video_thumbs.queue([c.id])
    return c


# --- moving a course (the audiobooks' machinery: journal, " (n)", never over anything) ---------------------------

class Busy(audiobooks.Busy):
    """The course's files are being copied, uploaded or changed since the scan (API: 409)."""


def _taken(db: Session):
    def check(path: Path) -> bool:
        return db.scalar(select(VideoCourse.id).where(VideoCourse.path == str(path)).limit(1)) is not None
    return check


SUBTITLES_BEING_MADE = "Subtitles of this course are being made: try again when the subtitle job has finished"


def _busy_why(c: VideoCourse, copying: str = "Files of this course are still being copied: try again in a minute") -> str:
    """0.90: a file changed moments ago because a subtitle job of the course writes into it says so (it was "still
    being copied")."""
    from sqlalchemy.orm import object_session

    from . import video_subtitles

    db = object_session(c)
    try:
        if db is not None and video_subtitles.active_job(db, c.id) is not None:
            return SUBTITLES_BEING_MADE
    except Exception:  # noqa: BLE001 - the message only
        pass
    return copying


def check_ready(c: VideoCourse, course: Course, *, stamp: bool) -> None:
    """Before a move: nothing of the course changed within the copy quiet period (mtime and ctime; an upload's hidden
    part file counts), and (``stamp``) the files are what the last scan read."""
    from . import scanner

    quiet = scanner.COPY_QUIET_SECONDS
    now = time.time()
    for f in own_files(course):
        try:
            st = f.stat()
        except OSError:
            continue
        if now - max(st.st_mtime, st.st_ctime) < quiet:
            raise Busy(_busy_why(c))
    if stamp and course_stamp(course) != c.stamp:
        raise Busy("The files of this course changed since the last scan: wait for the scan and try again")


def _move_course(db: Session, c: VideoCourse, course: Course, dest: Path) -> audiobooks.Move:
    """The course to the folder ``dest`` (claimed: " (n)" when taken): the whole folder, or a loose video with its
    subtitles INTO ``dest``."""
    src = Path(c.path)
    if course.is_folder:
        return audiobooks.move_folder(src, dest, db=db, audiobook_id=c.id, kind="video", taken=_taken(db))
    return audiobooks.move_folder(src.parent, dest, db=db, files=own_files(course), audiobook_id=c.id, kind="video",
                                  taken=_taken(db))


def recover_moves(db: Session) -> int:
    """At startup: a course move a crash left half done is finished (the database names its target) or undone."""
    def done(data: dict) -> bool:
        cid = data.get("video_id")
        row = db.get(VideoCourse, cid) if cid else None
        if row is None:
            return False
        target = data.get("target") or ""
        return row.path == target or (not row.is_folder and str(Path(row.path).parent) == target)

    def lesson_trashed(data: dict) -> bool:  # the trash item names the folder: the commit happened
        target = data.get("target") or ""
        return db.scalar(select(TrashItem.id).where(TrashItem.trash_path == target).limit(1)) is not None

    def lesson_restored(data: dict) -> bool:  # the trash item is gone: the commit happened
        sources = {str(Path(a).parent) for a, _b in data.get("plan") or []}
        return not any(db.scalar(select(TrashItem.id).where(TrashItem.trash_path == s).limit(1)) for s in sources)

    return (audiobooks.recover_moves(db, done=done, kind="video")
            + audiobooks.recover_moves(db, done=lesson_trashed, kind=LESSON_KIND)
            + audiobooks.recover_moves(db, done=lesson_restored, kind=LESSON_RESTORE_KIND))


def destination(db: Session, c: VideoCourse, author: str | None = None, title: str | None = None) -> Path | None:
    from .organizer import _safe_component

    lib = video_library(db)
    if lib is None:
        return None
    return Path(lib.path) / _safe_component(author or c.author or UNKNOWN_AUTHOR) / _safe_component(
        title or c.title or Path(c.path).stem or "Untitled")


def _target_path(move: audiobooks.Move, course: Course) -> Path:
    return move.target if course.is_folder else move.target / course.lessons[0].path.name


def accept(db: Session, c: VideoCourse) -> VideoCourse:
    """Moves a Dump course into the video library (Author/Course). The caller holds FILES_LOCK and DUMP_LOCK with no
    write open; commits. A failed commit moves the files back. A loose video lands in its own Author/Title folder
    with its subtitles, and the course is that folder from then on."""
    lib = video_library(db)
    if lib is None:
        raise ValueError("There is no video library switched on")
    if not c.library.is_dump or c.trashed or c.missing:
        raise ValueError("This course is not waiting in the Dump")
    src = Path(c.path)
    course = course_at(src, c.is_folder)
    if course is None:
        raise FileNotFoundError(f"Not on disk any more: {src}")
    check_ready(c, course, stamp=True)
    intake = next((f for f in dump_folders(c.library) if audiobooks._inside(src, f)), Path(c.library.path))
    dest = destination(db, c)
    move = _move_course(db, c, course, dest)
    try:
        c.path, c.library_id, c.is_folder = str(move.target), lib.id, True
        lock(c, ["title", "author"])  # what the user accepted stays (folder names lose ":" and the like)
        from . import video_category_ai

        video_category_ai.on_dump_accept(db, c)  # the AI's proposal unless the user picked one
        db.commit()
        db.refresh(c)
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("accept", None, src.name, src, move.target, video=c.id)
    from .folders import prune_empty

    prune_empty(src.parent, intake)
    return c


# --- trash (a whole course, or one attachment) -------------------------------------------------------------------

def _trash_dest(db: Session, library: Library, src: Path) -> Path:
    from .organizer import _safe_component

    root = settings_store.trash_dir(db)
    try:
        return root / _safe_component(library.name) / src.relative_to(library.path)
    except ValueError:
        return root / src.name


def trash_preview(c: VideoCourse) -> dict:
    course = course_at(Path(c.path), c.is_folder)
    if course is None:
        return {"files": [], "whole_folder": False, "kept": [], "missing": True}
    if course.is_folder:
        return {"files": [f.relative_to(course.path).as_posix() for f in own_files(course)], "whole_folder": True,
                "kept": [], "missing": False}
    return {"files": [f.name for f in own_files(course)], "whole_folder": False, "kept": [], "missing": False}


def trash(db: Session, c: VideoCourse, reason: str = "manual") -> TrashItem:
    """The course into the trash folder (the whole folder; a loose video with its subtitles); the row stays hidden
    (id, progress and links kept) for a restore. Commits; a failed commit moves it back."""
    if c.trashed:
        item = db.scalar(select(TrashItem).where(TrashItem.video_id == c.id, TrashItem.snapshot_json.not_like(
            '%"attachment": true%')).order_by(TrashItem.id.desc()))
        if item is not None:
            return item
        raise FileNotFoundError("Already in the trash")
    from .write_guard import writes_allowed

    if not writes_allowed(c.path):  # an in-place library: hidden in the app, the files stay where they are
        from .hidden_media import hide

        return hide(db, c, reason)
    src = Path(c.path)
    course = course_at(src, c.is_folder)
    if course is None:
        raise FileNotFoundError(f"Not on disk any more: {src}")
    check_ready(c, course, stamp=False)
    library = c.library
    dest = _trash_dest(db, library, src if course.is_folder else src.parent / src.stem)
    move = _move_course(db, c, course, dest)
    iostats.record("file_move")
    try:
        item = TrashItem(comic_id=None, video_id=c.id, original_path=str(src if course.is_folder else src.parent),
                         trash_path=str(move.target), file_name=src.name, file_size=c.total_size,
                         library_name=library.name, reason=reason, trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": c.author or "", "title": c.title, "format": "video",
                                                   "video": True, "whole": course.is_folder, "files": move.files},
                                                  ensure_ascii=False))
        db.add(item)
        c.trashed, c.missing, c.path = True, True, str(_target_path(move, course))
        db.flush()
        from . import video_thumbs
        from .trash import cover_file as trash_cover

        shown = shown_cover(c)  # the trash list shows the cover the course showed (a frame cover too)
        if shown.exists():
            trash_cover(item.id).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(shown, trash_cover(item.id))
        else:
            trash_cover(item.id).unlink(missing_ok=True)
        video_thumbs.forget(c)  # its frame thumbnails go; a restore makes them again
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("trash", None, src.name, src, move.target, reason=reason, video=c.id)
    if not library.is_dump:
        from .folders import prune_empty

        prune_empty(src.parent, Path(library.path))
    return item


def _snapshot(item: TrashItem) -> dict:
    try:
        return json.loads(item.snapshot_json or "{}")
    except ValueError:
        return {}


def is_attachment_item(item: TrashItem) -> bool:
    return bool(_snapshot(item).get("attachment"))


def _listed_files(db: Session, item: TrashItem) -> list[Path]:
    root = Path(item.trash_path)
    snap = _snapshot(item)
    if isinstance(snap.get("files"), list):
        files = [root / rel for rel in snap["files"] if isinstance(rel, str) and ".." not in Path(rel).parts]
    else:
        files = [Path(d, n) for d, _ds, ns in os.walk(root) for n in ns]
    others = [Path(p) for p in db.scalars(select(TrashItem.trash_path).where(TrashItem.id != item.id))]
    others = [p for p in others if audiobooks._inside(p, root)]
    return [f for f in files if (f.is_file() or f.is_symlink()) and not any(f == o or audiobooks._inside(f, o)
                                                                            for o in others)]


def restore(db: Session, item: TrashItem) -> VideoCourse | None:
    """A course back where it was (the row comes back with its id, progress and links), or one attachment back into
    its course folder (" (n)" when the name was taken meanwhile)."""
    if is_lesson_item(item):
        return restore_lesson(db, item)
    if is_attachment_item(item):
        return restore_attachment(db, item)
    c = db.get(VideoCourse, item.video_id) if item.video_id else None
    src = Path(item.trash_path)
    if c is None or not c.trashed or not (c.path == item.trash_path or Path(c.path).parent == src):
        raise ValueError("The course's record is gone")
    if not src.exists():
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = Path(item.original_path)
    snap = _snapshot(item)
    others = [Path(p) for p in db.scalars(select(TrashItem.trash_path).where(TrashItem.id != item.id))]
    if c.is_folder and snap.get("whole", True) and not any(audiobooks._inside(p, src) for p in others):
        move = audiobooks.move_folder(src, dest, db=db, audiobook_id=c.id, kind="video", taken=_taken(db))
        target = move.target
    else:
        move = audiobooks.move_folder(src, dest, db=db, files=_listed_files(db, item), merge=True, audiobook_id=c.id,
                                      kind="video", taken=_taken(db))
        target = move.target if c.is_folder else move.target / Path(c.path).name
    iostats.record("file_move")
    try:
        c.trashed, c.missing, c.path = False, False, str(target)
        from . import video_thumbs
        from .trash import cover_file as trash_cover

        # 0.90: thumbnails start over (the trash removed them; a job that ran meanwhile may have written its state
        # back, which left "made" lessons with no files and a frame cover address that answered the placeholder)
        video_thumbs.forget(c)

        trash_cover(item.id).unlink(missing_ok=True)
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    if src.is_dir():
        audiobooks._prune(src)
    audit.record("restore", None, src.name, src, target, video=c.id)
    if video_thumbs.needs_work(c):
        video_thumbs.queue([c.id])
    return c


def delete_files(item: TrashItem, db: Session | None = None) -> int:
    """Deletes a trashed course's (or attachment's) files for good: exactly its own, never another trash item's.
    Bytes freed."""
    path = Path(item.trash_path)
    if path.is_file() or path.is_symlink():
        freed = path.lstat().st_size
        path.unlink()
        return freed
    if not path.is_dir():
        return 0
    if db is None:
        from ..db import session_scope

        with session_scope() as own:
            files = _listed_files(own, item)
    else:
        files = _listed_files(db, item)
    freed = 0
    for f in files:
        try:
            freed += f.lstat().st_size
            f.unlink()
        except FileNotFoundError:
            continue
    audiobooks._prune(path)
    return freed


# --- attachments: where they are, upload target, trash, move ----------------------------------------------------

def _safe_rel(rel: str) -> str | None:
    rel = (rel or "").replace("\\", "/")
    p = PurePosixPath(rel)
    if not rel or p.is_absolute() or ".." in p.parts or any(part.startswith(".") for part in p.parts):
        return None
    return p.as_posix()


def attachment_entry(c: VideoCourse, rel: str) -> dict | None:
    rel = _safe_rel(rel)
    if rel is None:
        return None
    rows, _ = attachments_of(c)
    return next((r for r in rows if r["rel_path"] == rel), None)


def attachment_path(c: VideoCourse, rel: str) -> Path | None:
    """The file of an attachment the last read listed, when it is still a regular file inside the course folder."""
    if not c.is_folder or c.missing or attachment_entry(c, rel) is None:
        return None
    base = Path(c.path)
    path = base / _safe_rel(rel)
    try:
        st = path.lstat()
    except OSError:
        return None
    import stat as stat_mod

    if not stat_mod.S_ISREG(st.st_mode):
        return None
    try:
        if base.resolve() not in path.resolve().parents:
            return None
    except (OSError, RuntimeError):
        return None
    return path


def _existing_attach_dir(folder: Path) -> Path | None:
    try:
        for entry in sorted(os.scandir(folder), key=lambda e: e.name):
            if entry.is_dir(follow_symlinks=False) and is_attach_dir(entry.name):
                return Path(entry.path)
    except OSError:
        return None
    return None


def attach_folder(c: VideoCourse, chapter: int | None) -> Path:
    """Where an upload to the course (``chapter`` None) or to a chapter goes: its attachments folder (an existing
    "Attachments"/"Resources"/... of any case, else "Attachments", made on the first upload)."""
    if not c.is_folder:
        raise ValueError("A single video file has no folder for attachments: put it into a course folder first")
    base = Path(c.path)
    chapters = chapters_of(c)
    if chapter is not None:
        if not 0 <= chapter < len(chapters):
            raise ValueError("No such chapter")
        folder = chapters[chapter].get("folder") or ""
        if folder and _safe_rel(folder) is None:
            raise ValueError("No such chapter")
        base = base / folder if folder else base
    if not base.is_dir():
        raise FileNotFoundError(f"Not on disk any more: {base}")
    return _existing_attach_dir(base) or base / ATTACH_DIR_NAME


def trash_attachment(db: Session, c: VideoCourse, rel: str) -> TrashItem:
    """One attachment into the trash (restorable into its course). The caller holds the file locks; commits."""
    src = attachment_path(c, rel)
    if src is None:
        raise FileNotFoundError("No such attachment (reload the page)")
    from .write_guard import writes_allowed

    if not writes_allowed(src):  # an in-place course: the attachment is hidden in the app, the file stays
        from .hidden_media import hide_part

        return hide_part(db, c, _safe_rel(rel) or rel, src.name, lesson=False)
    library = c.library
    move = audiobooks.move_single(src, _trash_dest(db, library, src), db=None)
    iostats.record("file_move")
    try:
        entry = attachment_entry(c, rel) or {}
        item = TrashItem(comic_id=None, video_id=c.id, original_path=str(src), trash_path=str(move.target),
                         file_name=src.name, file_size=int(entry.get("size") or 0), library_name=library.name,
                         reason="manual", trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": c.title, "title": src.name, "format": "attachment",
                                                   "video": True, "attachment": True, "course_id": c.id,
                                                   "rel_path": _safe_rel(rel)}, ensure_ascii=False))
        db.add(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    audit.record("trash", None, src.name, src, move.target, reason="manual", video=c.id, attachment=True)
    audiobooks._prune(src.parent) if is_attach_dir(src.parent.name) else None
    refresh(db, c)
    return item


def restore_attachment(db: Session, item: TrashItem) -> VideoCourse | None:
    c = db.get(VideoCourse, item.video_id) if item.video_id else None
    if c is not None and c.trashed:
        raise ValueError("Its course is in the trash: restore the course first")
    src = Path(item.trash_path)
    if not src.is_file():
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = Path(item.original_path)
    move = audiobooks.move_single(src, dest, db=None)
    try:
        from .trash import cover_file as trash_cover

        trash_cover(item.id).unlink(missing_ok=True)
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    audit.record("restore", None, src.name, src, move.target, video=item.video_id, attachment=True)
    if c is not None and not c.missing:
        refresh(db, c)
    return c


# --- one lesson into the trash -----------------------------------------------------------------------
# "From the course page an admin can move a SINGLE file of the course to the trash - never delete it": the lesson's
# video with its own subtitle files go into a folder of their own in the trash (the attachments' item shape: snapshot
# "attachment" + "lesson", so the course-trash guards and Diagnostics treat it as a part of the course, never as the
# course). Restore puts the files back into the folder they came from (made again when the trash emptied it); a name
# taken there meanwhile refuses the restore (two lessons of one name would be ambiguous). The user's progress rows
# (by the lesson's path) stay, so a restore brings them back; a delete for good drops them. The course's last lesson
# is refused: that is the course itself ("Move to trash" on the course). Moves are journalled ("video-lesson" and
# "video-lesson-restore" journals, ``recover_moves``).

LESSON_KIND = "video-lesson"
LESSON_RESTORE_KIND = "video-lesson-restore"
LAST_LESSON = "This is the course's only lesson: move the whole course to the trash instead"


def is_lesson_item(item: TrashItem) -> bool:
    return bool(_snapshot(item).get("lesson"))


def lesson_files(c: VideoCourse, rel: str) -> list[Path]:
    """The lesson's video and its own subtitles as they are on disk now (the course read again: listings only)."""
    if c.missing or not c.is_folder:
        return []
    course = course_at(Path(c.path), True)
    if course is None:
        return []
    for lesson in course.lessons:
        if course.rel(lesson.path) == rel:
            return [lesson.path] + [p for p, _lang in lesson.subtitles]
    return []


def trash_lesson(db: Session, c: VideoCourse, lesson: VideoLesson) -> TrashItem:
    """One lesson (its video + its subtitles) into the trash, restorable into its course. The caller holds the file
    locks; commits, then reads the course again. A failed commit moves the files back."""
    if c.lesson_count <= 1 or len(c.lessons) <= 1 or not c.is_folder:
        raise ValueError(LAST_LESSON)
    from .write_guard import writes_allowed

    if not writes_allowed(c.path):  # an in-place course: the lesson is hidden in the app, its files stay
        from .hidden_media import hide_part

        return hide_part(db, c, lesson.rel_path, lesson.title or Path(lesson.rel_path).name, lesson=True)
    rel = lesson.rel_path
    files = lesson_files(c, rel)
    if not files:
        raise FileNotFoundError("The lesson's file is missing from disk (reload the page)")
    video = files[0]
    folder = video.parent
    now = time.time()
    from . import scanner

    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        if now - max(st.st_mtime, st.st_ctime) < scanner.COPY_QUIET_SECONDS:
            raise Busy(_busy_why(c, "This lesson's file is still being copied: try again in a minute"))
    library = c.library
    move = audiobooks.move_folder(folder, _trash_dest(db, library, folder / video.stem), files=files,
                                  audiobook_id=c.id, kind=LESSON_KIND)
    iostats.record("file_move")
    try:
        size = sum(Path(move.target, f).stat().st_size for f in move.files if Path(move.target, f).is_file())
        item = TrashItem(comic_id=None, video_id=c.id, original_path=str(video), trash_path=str(move.target),
                         file_name=video.name, file_size=size, library_name=library.name, reason="manual",
                         trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": c.title, "title": lesson.title, "format": "lesson",
                                                   "video": True, "attachment": True, "lesson": True,
                                                   "course_id": c.id, "rel_path": rel, "folder": str(folder),
                                                   "files": move.files}, ensure_ascii=False))
        db.add(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    for f in files:
        audit.record("trash", None, f.name, f, Path(move.target, f.name), reason="manual", video=c.id, lesson=True)
    if folder != Path(c.path):
        audiobooks._prune(folder)  # a chapter folder the lesson leaves empty goes (a restore makes it again)
    refresh(db, c)
    return item


def restore_lesson(db: Session, item: TrashItem) -> VideoCourse | None:
    """A trashed lesson back into the folder it came from (its course must be out of the trash). Commits."""
    c = db.get(VideoCourse, item.video_id) if item.video_id else None
    if c is not None and c.trashed:
        raise ValueError("Its course is in the trash: restore the course first")
    snap = _snapshot(item)
    src = Path(item.trash_path)
    files = _listed_files(db, item)
    if not files:
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = Path(snap.get("folder") or Path(item.original_path).parent)
    taken = [f.name for f in files if (dest / f.relative_to(src)).exists()]
    if taken:
        raise ValueError(f"A file of this name is in the course folder already: {taken[0]}")
    move = audiobooks.move_folder(src, dest, files=files, merge=True, audiobook_id=item.video_id,
                                  kind=LESSON_RESTORE_KIND)
    try:
        from .trash import cover_file as trash_cover

        trash_cover(item.id).unlink(missing_ok=True)
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audiobooks._prune(src)
    for f in files:
        audit.record("restore", None, f.name, f, dest / f.relative_to(src), video=item.video_id, lesson=True)
    if c is not None and not c.missing:
        refresh(db, c)
    return c


def forget_lesson_progress(db: Session, item: TrashItem) -> None:
    """A trashed lesson deleted for good: its progress rows go too (they stayed for a restore)."""
    snap = _snapshot(item)
    rel = snap.get("rel_path")
    if not item.video_id or not isinstance(rel, str):
        return
    for p in db.scalars(select(VideoProgress).where(VideoProgress.course_id == item.video_id,
                                                    VideoProgress.rel_path == rel)):
        db.delete(p)


def move_attachment(db: Session, c: VideoCourse, rel: str, chapter: int | None) -> Path:
    """One attachment into the course's or a chapter's attachments folder (dragged on the course page); " (n)" when
    the name is taken there. The caller holds the file locks."""
    from . import safe_move

    src = attachment_path(c, rel)
    if src is None:
        raise FileNotFoundError("No such attachment (reload the page)")
    folder = attach_folder(c, chapter)
    if src.parent == folder:
        return src
    from .write_guard import guard_write

    guard_write(src, "move an attachment")  # an in-place course: refused before any folder is made
    guard_write(folder, "move an attachment")
    folder.mkdir(parents=True, exist_ok=True)
    target = safe_move.move_file(src, folder / src.name)
    iostats.record("file_move")
    audit.record("move attachment", None, src.name, src, target, video=c.id)
    if is_attach_dir(src.parent.name):
        audiobooks._prune(src.parent)
    refresh(db, c)
    return target


# --- what an attachment is in the browser ----------------------------------------------------------------------

def view_kind(name: str) -> str:
    """How the course page offers a file: "pdf", "text", "image", "html" (new tab), "zip" (its list), "download"."""
    ext = ext_of(name)
    if ext == ".pdf":
        return "pdf"
    if ext in (".txt", ".md", ".markdown"):
        return "text"
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"):
        return "image"
    if ext in (".html", ".htm", ".xhtml"):
        return "html"
    if ext == ".zip":
        return "zip"
    return "download"


def zip_listing(path: Path) -> dict:
    """The members of a ZIP (names, sizes), at most ZIP_MAX_MEMBERS; never extracted."""
    import zipfile

    from .archive import _is_safe_member

    out, total = [], 0
    try:
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                total += 1
                if len(out) >= ZIP_MAX_MEMBERS:
                    continue
                name = info.filename
                out.append({"name": name, "size": info.file_size, "dir": info.is_dir(),
                            "kind": view_kind(name) if not info.is_dir() else "dir",
                            "encrypted": bool(info.flag_bits & 0x1), "safe": _is_safe_member(name)})
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return {"members": [], "total": 0, "truncated": False, "error": f"Not a readable ZIP: {exc}"}
    iostats.record("file_read")
    return {"members": out, "total": total, "truncated": total > len(out), "error": None}


# --- subtitles -----------------------------------------------------------------------------------------------------

_SRT_TIME = re.compile(r"(\d{1,2}:\d{2}:\d{2})[,.](\d{1,3})")


def to_vtt(data: bytes, ext: str) -> str:
    """A subtitle file as WebVTT text (an SRT converted on the fly: commas in the timings, the header)."""
    text = None
    for enc in ("utf-8-sig", "cp1250", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if ext == ".vtt":
        return text if text.lstrip().startswith("WEBVTT") else "WEBVTT\n\n" + text
    lines = []
    for line in text.split("\n"):
        if "-->" in line:
            line = _SRT_TIME.sub(lambda m: f"{m.group(1)}.{m.group(2).ljust(3, '0')}", line)
        lines.append(line)
    return "WEBVTT\n\n" + "\n".join(lines).strip() + "\n"
