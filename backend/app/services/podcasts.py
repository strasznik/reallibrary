"""Podcasts: an optional library kind (rows of ``podcasts``, never ``comics``), modelled on audiobooks
(services/audiobooks.py, whose safe move machinery, move journal and signed addresses they share) and video courses
(services/videos.py: lesson lengths from container headers).

ONE FOLDER = ONE PODCAST. The audio files (the audiobooks' types) and video files (the video courses' types) lying
directly in a folder are its EPISODES; an audio and a video file of the same name ("Episode 12.mp4" and
"Episode 12.m4a") are ONE episode that has both. Subfolders are visited on their own (a folder of podcasts, one
podcast per subfolder); files lying loose at the top of the library or of ``Dump/Podcasts`` belong to no podcast and
are left alone. The app downloads nothing: the user puts the files in (a folder, the Dump, an upload on the podcast's
page).

Episode dates, numbers and order come from the names and tags (services/podcast_names.py): by date, else by episode
number, else by name, else by the files' dates; an episode without a date or number (a trailer, a bonus) finds its
place among the others. ``idx`` 0 is the oldest; each user picks newest or oldest first per podcast. A season or year
folder inside a show ("Season 1", "2023") is a podcast of its own, named after the show too (``folder_title``).

"Extract the audio" (``run_extract``, the media lane, the user's request only): ffmpeg writes the video's first audio
stream into a hidden temp file next to the video - copied as it is when the codec lives in a plain audio file
(``COPY_CODECS``), else encoded to AAC (``ENCODE``) - ffprobe checks the result (an audio stream, no picture, as long
as the video within ``LENGTH_TOLERANCE_S`` / ``LENGTH_TOLERANCE_SHARE``), and only then it gets its name with a
rename that never replaces a file. A ``PodcastExtract`` row remembers the pair. "Delete the video, keep the audio"
(``trash_video``) is offered only while that row is verified and the audio file is still the one written; the video
goes to the trash like every removal.

Disk budget: scans are directory listings + ``stat``; tags (mutagen) and lengths (container headers) are read only for
a new or changed file; covers are stored once in the thumbnails folder.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats, settings_store
from ..models import (
    LIBRARY_IN_PLACE,
    KIND_PODCAST,
    Job,
    Library,
    Podcast,
    PodcastEpisode,
    PodcastExtract,
    TrashItem,
    utcnow,
)
from . import audio_names, audiobooks, code_pages, library_disk, moved_rows, out_of_sight, podcast_names, scan_area, videos
from .podcast_names import date_in, number_in, order_episodes, title_from_name

log = logging.getLogger(__name__)

AUDIO_EXTS = audiobooks.AUDIO_EXTS
VIDEO_EXTS = videos.VIDEO_EXTS
EPISODE_EXTS = AUDIO_EXTS | VIDEO_EXTS
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
COVER_STEMS = ("cover", "folder", "poster", "front", "artwork", "okladka", "okładka")
DUMP_FOLDERS = frozenset({"podcasts", "podcast", "podcasty"})  # Dump/Podcasts (any case)
DUMP_FOLDER_NAME = "Podcasts"
LIBRARY_FOLDERS = ("podcasts", "podcast", "podcasty")  # folder names that already mean a podcast library
UNKNOWN_HOST = "Unknown Host"
LOCKABLE = ("title", "author", "description")
MAX_DEPTH = 12
JUNK = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})
FILE_KIND = "podcast-file"  # the move journal of one episode file into the trash
FILE_RESTORE_KIND = "podcast-file-restore"
BUSY_EXTRACTING = "The audio of this podcast is being extracted: try again when that job has finished"


def _skip(name: str) -> bool:
    from .scanner import walk_skip_dirs

    return name.startswith((".", "._")) or name in walk_skip_dirs() or name.lower() in JUNK


def ext_of(name: str | Path) -> str:
    return Path(str(name)).suffix.lower()


def is_episode(name: str | Path) -> bool:
    return ext_of(name) in EPISODE_EXTS and not Path(str(name)).name.startswith((".", "._"))


def is_video(name: str | Path) -> bool:
    return ext_of(name) in VIDEO_EXTS


def mime_of(name: str | Path) -> str:
    ext = ext_of(name)
    return videos.VIDEO_MIME.get(ext) or audiobooks.AUDIO_MIME.get(ext) or "application/octet-stream"


# --- where podcasts live ---------------------------------------------------------------------------------------

def dump_folders(dump: Library) -> list[Path]:
    """Every podcast folder of the Dump (Podcasts, podcasty, ...: any of ``DUMP_FOLDERS``, any case)."""
    try:
        return sorted(e for e in Path(dump.path).iterdir() if e.name.lower() in DUMP_FOLDERS and e.is_dir()
                      and not e.is_symlink())
    except OSError:
        return []


def dump_folder(dump: Library) -> Path | None:
    folders = dump_folders(dump)
    return folders[0] if folders else None


def in_area(library: Library | None, path: Path) -> bool:
    """A path a podcast scan owns: anything in a podcast library, or in the Dump's Podcasts folder."""
    if library is None:
        return False
    if library.kind == KIND_PODCAST and not library.is_dump:
        return True
    if not library.is_dump:
        return False
    try:
        parts = Path(path).relative_to(library.path).parts
    except ValueError:
        return False
    return bool(parts) and parts[0].lower() in DUMP_FOLDERS


def watched_file(library: Library | None, path: Path) -> bool:
    """watcher filter: an episode, a picture (or a folder: no suffix) of a podcast."""
    if not in_area(library, path):
        return False
    ext = ext_of(path)
    return ext in EPISODE_EXTS or ext in IMAGE_EXTS or not ext


def podcast_library(db: Session) -> Library | None:
    """Where an accepted podcast goes: the first switched-on podcast library."""
    return db.scalar(select(Library).where(Library.kind == KIND_PODCAST, Library.is_dump.is_(False),
                                           Library.mode != LIBRARY_IN_PLACE,  # nothing is added to it
                                           Library.enabled.is_(True)).order_by(Library.sort_order, Library.id))


def has_library(db: Session) -> bool:
    return db.scalar(select(Library.id).where(Library.kind == KIND_PODCAST).limit(1)) is not None


# --- finding podcasts on disk (listings + stat only) -----------------------------------------------------------

Stat = tuple[Path, os.stat_result]


@dataclass
class EpisodeFiles:
    """One episode on disk: its key (the file name without its extension) and its audio and/or video file."""
    key: str
    audio: Stat | None = None
    video: Stat | None = None

    @property
    def files(self) -> list[Stat]:
        return [f for f in (self.audio, self.video) if f is not None]


@dataclass
class Unit:
    """One podcast on disk: a folder, its episodes and pictures. ``exclusive``: no other podcast lies anywhere below
    it, so the folder moves as a whole; otherwise only its own files (those directly in it) move."""
    path: Path
    episodes: list[EpisodeFiles] = field(default_factory=list)
    images: list[Stat] = field(default_factory=list)
    exclusive: bool = True


def _list(folder: Path, unlisted: set[str] | None = None) -> tuple[list[Stat], list[Stat], list[Path]]:
    """Episode files, pictures and subfolders of one folder; ``unlisted`` gets what could not be looked at
    (``out_of_sight``)."""
    files, images, dirs = [], [], []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if _skip(entry.name):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        dirs.append(Path(entry.path))
                    elif entry.is_file():
                        ext = ext_of(entry.name)
                        if ext in EPISODE_EXTS:
                            files.append((Path(entry.path), entry.stat()))
                        elif ext in IMAGE_EXTS:
                            images.append((Path(entry.path), entry.stat()))
                except OSError as exc:
                    out_of_sight.note(exc, entry.path, unlisted)
    except OSError as exc:
        log.warning("Cannot list %s: %s", folder, exc)
        out_of_sight.note(exc, str(folder), unlisted)
    return files, images, sorted(dirs)


def pair_files(files: list[Stat]) -> list[EpisodeFiles]:
    """Episodes of one folder: an audio and a video file of the same name (any case) are one episode; a second file
    of the same kind and name is an episode of its own (keyed by its whole name)."""
    from .filename_parser import natural_key

    groups: dict[str, list[Stat]] = {}
    for f in sorted(files, key=lambda f: natural_key(f[0].name)):
        groups.setdefault(f[0].stem.casefold(), []).append(f)
    out: list[EpisodeFiles] = []
    for items in groups.values():
        first = EpisodeFiles(items[0][0].stem)
        for f in items:
            slot = "video" if is_video(f[0]) else "audio"
            if getattr(first, slot) is None:
                setattr(first, slot, f)
            else:
                out.append(EpisodeFiles(f[0].name, **{slot: f}))
        out.append(first)
    return out


def _walk(folder: Path, depth: int, top: bool, out: list[Unit], unlisted: set[str] | None = None,
          only: set[str] | None = None) -> bool:
    files, images, dirs = _list(folder, unlisted)
    if only is not None:
        dirs = [d for d in dirs if d.name in only]
    below = False
    if depth < MAX_DEPTH:
        for d in dirs:
            below = _walk(d, depth + 1, False, out, unlisted) or below
    if files and not top:  # loose files at a root belong to no podcast
        out.append(Unit(folder, pair_files(files), images, exclusive=not below))
        return True
    return below


def discover(root: Path, unlisted: set[str] | None = None, only: set[str] | None = None) -> list[Unit]:
    """Every podcast under ``root`` (a podcast library, or Dump/Podcasts), path order. ``unlisted``: see ``_list``;
    ``only``: the top folders to look at (``scan_area``)."""
    units: list[Unit] = []
    if root.is_dir():
        _walk(root, 0, True, units, unlisted, only)
    units.sort(key=lambda u: str(u.path))
    return units


def unit_at(path: Path) -> Unit | None:
    """The podcast at ``path`` as it is on disk now, None when it is not there (or holds no episode)."""
    path = Path(path)
    if not path.is_dir():
        return None
    files, images, dirs = _list(path)
    if not files:
        return None
    below: list[Unit] = []
    for d in dirs:
        _walk(d, 1, False, below)
    return Unit(path, pair_files(files), images, exclusive=not below)


def own_files(unit: Unit) -> list[Path]:
    """What belongs to the podcast: every file directly in its folder (episodes, pictures, notes), never a file of a
    subfolder that is another podcast."""
    out: list[Path] = []
    try:
        with os.scandir(unit.path) as it:
            for entry in it:
                if entry.is_file(follow_symlinks=False):
                    out.append(Path(entry.path))
    except OSError as exc:
        log.warning("Cannot list %s: %s", unit.path, exc)
    return sorted(out)


def _cover_image(unit: Unit) -> Stat | None:
    keys = {e.key.casefold() for e in unit.episodes}
    pictures = [i for i in unit.images if i[0].stem.casefold() not in keys]  # an episode's own picture is no cover
    if not pictures:
        return None
    return min(pictures, key=lambda i: audio_names.cover_rank(i, COVER_STEMS, unit.path.name))


def unit_stamp(unit: Unit) -> str:
    import hashlib

    h = hashlib.sha1()
    for e in sorted(unit.episodes, key=lambda e: e.key):
        for p, st in e.files:
            h.update(f"{p.name}|{st.st_size}|{int(st.st_mtime)}\n".encode("utf-8", "surrogateescape"))
    if (cover := _cover_image(unit)) is not None:
        h.update(f"cover|{cover[0].name}|{cover[1].st_size}|{int(cover[1].st_mtime)}".encode("utf-8", "surrogateescape"))
    return h.hexdigest()[:40]


# --- reading the episodes ------------------------------------------------------------------------------------------

def _tag_number(value: str) -> int | None:
    m = re.match(r"\s*(\d{1,5})", value or "")
    return int(m.group(1)) if m else None


def _tag_date(value: str) -> str | None:
    m = re.match(r"\s*((?:19|20)\d\d)-(\d\d)-(\d\d)", value or "")
    return podcast_names.valid_date(*m.groups()) if m else None


@dataclass
class Read:
    """What one episode's files say (tags only from its audio file)."""
    title: str = ""
    number: int | None = None
    date: str | None = None
    audio_duration: float = 0.0
    video_duration: float = 0.0
    artist: str = ""
    picture: bytes | None = None


def _easy_tags(path: Path) -> tuple[str | None, int | None]:
    """(date, track number) of an audio file's tags (mutagen's easy keys)."""
    import mutagen

    try:
        f = mutagen.File(str(path), easy=True)
    except Exception:  # noqa: BLE001 - a damaged or unknown file: no tags
        return None, None
    tags = getattr(f, "tags", None)
    if not tags:
        return None, None

    def first(key: str) -> str:
        try:
            v = tags.get(key)
        except (KeyError, ValueError, TypeError):
            v = None
        return str(v[0]) if isinstance(v, list) and v else str(v or "")

    return _tag_date(first("date")), _tag_number(first("tracknumber"))


def read_episode(e: EpisodeFiles, style: podcast_names.Style = podcast_names.PLAIN, *,
                 want_picture: bool = False) -> Read:
    out = Read()
    out.date = date_in(e.key, style)[0]
    out.number = number_in(e.key, style)
    out.title = title_from_name(Path(e.key).stem if is_episode(e.key) else e.key, style)
    if e.audio is not None:
        info = audiobooks.read_track(e.audio[0], want_picture=want_picture)
        out.audio_duration = info.duration
        out.artist = next((x for x in (info.album_artist, info.artist) if audiobooks.plausible_author(x)), "")
        out.picture = info.picture
        if info.title:
            out.title = audiobooks.one_line(info.title)
        tag_date, tag_number = _easy_tags(e.audio[0])
        out.date = out.date or tag_date
        out.number = out.number if out.number is not None else tag_number
    if e.video is not None:
        out.video_duration = videos.media_duration(e.video[0])
        iostats.record("file_read")
    return out


def _as_read_before(e: EpisodeFiles, prev: PodcastEpisode, style: podcast_names.Style) -> Read:
    """An unchanged episode without opening its files: its date and number from the name by today's rules, else as
    stored (from its tags). A stored number that stands in the name was read from there by an earlier rule."""
    number = number_in(e.key, style)
    if number is None and prev.number is not None and str(prev.number) not in re.findall(r"[1-9]\d*", e.key):
        number = prev.number
    return Read(prev.title, number, date_in(e.key, style)[0] or prev.date, prev.audio_duration, prev.video_duration)


def clean_title(text: str) -> str:
    return videos.clean_name(text)


def folder_title(p: Podcast, folder: Path) -> str:
    """The title a podcast gets from its folder: a season or year folder inside a show carries the show's name
    ("The Ferry Show - 2023", "The Ferry Show - Season 1")."""
    plain = audiobooks.one_line(clean_title(folder.name)) or folder.name
    if p.title == plain or p.library is None:
        return plain  # a podcast the library knows by that name keeps it
    try:
        above = len(folder.relative_to(p.library.path).parts) - (2 if p.library.is_dump else 1)
    except ValueError:
        return plain
    seasons: list[str] = []
    while above > 0 and podcast_names.is_season(folder.name):
        seasons.insert(0, audiobooks.one_line(folder.name.replace("_", " ")))
        folder, above = folder.parent, above - 1
    show = audiobooks.one_line(clean_title(folder.name)) or folder.name
    return " - ".join([show, *seasons]) if seasons else plain


# --- reading a podcast into its row ------------------------------------------------------------------------------

def locked(p: Podcast) -> set[str]:
    try:
        return set(json.loads(p.locked_fields_json or "[]"))
    except ValueError:
        return set()


def lock(p: Podcast, fields: Iterable[str]) -> None:
    p.locked_fields_json = json.dumps(sorted(locked(p) | set(fields)))


def _date_of(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=UTC).date().isoformat()


def read_unit(unit: Unit, old: dict[str, PodcastEpisode]) -> tuple[list[dict], dict]:
    """Episode rows in time order; a file whose size and date match ``old`` (by episode key) is not opened again.
    Returns (rows, {"artist", "picture", "rule"}): the host from the first audio episode's tags, its picture when the
    folder has none."""
    want_picture = _cover_image(unit) is None
    picture, artist = None, ""
    style = podcast_names.style_of([e.key for e in unit.episodes])
    rows: list[dict] = []
    fresh: list[dict] = []  # the rows of files opened now
    stored: list[str] = []
    for e in unit.episodes:
        prev = old.get(e.key)
        same = prev is not None and all(
            (f is None and rel is None) or (f is not None and rel == f[0].name and size == f[1].st_size
                                            and abs(mtime - f[1].st_mtime) < 1)
            for f, rel, size, mtime in ((e.audio, prev.audio_rel, prev.audio_size, prev.audio_mtime),
                                        (e.video, prev.video_rel, prev.video_size, prev.video_mtime)))
        if same and not (want_picture and picture is None and e.audio is not None):
            r = _as_read_before(e, prev, style)
            stored.append(prev.title)
        else:
            r, same = read_episode(e, style, want_picture=want_picture and picture is None), False
            if r.picture and picture is None:
                picture = r.picture
            if r.artist and not artist:
                artist = r.artist
        newest = max((f[1].st_mtime for f in e.files), default=0.0)
        rows.append({
            "key": e.key, "title": r.title or e.key, "number": r.number, "date": r.date,
            "file_date": None if r.date else _date_of(newest), "mtime": newest,
            "duration_s": max(r.audio_duration, r.video_duration),
            "audio_rel": e.audio[0].name if e.audio else None, "audio_size": e.audio[1].st_size if e.audio else 0,
            "audio_mtime": e.audio[1].st_mtime if e.audio else 0.0, "audio_duration": r.audio_duration,
            "video_rel": e.video[0].name if e.video else None, "video_size": e.video[1].st_size if e.video else 0,
            "video_mtime": e.video[1].st_mtime if e.video else 0.0, "video_duration": r.video_duration,
        })
        if not same:
            fresh.append(rows[-1])
    # one tagger wrote them all: the stored titles are evidence for the new ones, and stay as they are
    artist, *good = code_pages.repair([artist, *(r["title"] for r in fresh), *stored])
    for r, title in zip(fresh, good):
        r["title"] = title
    rows, rule = order_episodes(rows)
    return rows, {"artist": artist, "picture": picture, "rule": rule}


def apply_read(p: Podcast, unit: Unit, rows: list[dict], extra: dict) -> None:
    keep = locked(p)
    if "title" not in keep:
        p.title = folder_title(p, unit.path)
    if "author" not in keep and extra.get("artist"):
        p.author = audiobooks.one_line(extra["artist"]) or None
    p.episodes[:] = []
    for i, r in enumerate(rows):
        fields = {k: v for k, v in r.items() if k != "mtime"}
        p.episodes.append(PodcastEpisode(idx=i, **fields))
    p.episode_count = len(rows)
    p.duration_s = sum(r["duration_s"] for r in rows)
    p.total_size = sum(r["audio_size"] + r["video_size"] for r in rows)
    p.order_rule = extra.get("rule") or "name"
    p.error = None if rows else "No episodes found"
    p.updated_at = utcnow()


# --- covers ------------------------------------------------------------------------------------------------------

def cover_file(podcast_id: int) -> Path:
    from .pages import _cache_root

    return _cache_root("podcast-covers") / f"{podcast_id}.webp"


def cover_url(p: Podcast) -> str:
    """The address names the stored picture's state (files and the last read or edit): cached for good."""
    at = int(p.updated_at.timestamp()) if p.updated_at else 0
    return f"/api/podcasts/{p.id}/cover?v={(p.stamp or '0')[:10]}-{at}"


def store_cover(p: Podcast, data: bytes | None) -> None:
    from . import atomic, images
    from .books import placeholder_cover

    thumb = None
    if data:
        try:
            thumb = images.thumbnail(data, 480, quality=82)
        except Exception as exc:  # noqa: BLE001 - a broken picture: the placeholder instead
            log.info("Podcast %s: cover picture unreadable (%s)", p.path, exc)
            p.cover_source = "placeholder"
    if thumb is None:
        thumb = images.thumbnail(placeholder_cover(p.title or "?", p.author), 480, quality=82)
    try:
        atomic.write_bytes(cover_file(p.id), thumb)
    except OSError as exc:
        log.warning("Podcast %s: cover not stored: %s", p.id, exc)


def _cover_data(unit: Unit, picture: bytes | None) -> tuple[bytes | None, str]:
    if (pic := _cover_image(unit)) is not None:
        try:
            data = pic[0].read_bytes()
            iostats.record("file_read")
            return data, "folder"
        except OSError:
            pass
    if picture:
        return picture, "embedded"
    return None, "placeholder"


# --- scanning ----------------------------------------------------------------------------------------------------

def _rows_of(db: Session, library: Library) -> dict[str, Podcast]:
    rows = db.scalars(select(Podcast).where(Podcast.library_id == library.id, Podcast.trashed.is_(False)))
    return {p.path: p for p in rows}


def extras_dir(p: Podcast, reading: bool = False) -> Path | None:
    """Where the audio the app extracts from an in-place podcast's videos is kept (the data folder); None for a
    managed library (the audio is written next to its video). ``reading``: also that folder of a library switched
    back to managed, while it holds files."""
    if p.id is None:
        return None
    from ..config import get_config

    folder = get_config().data_dir / "extras" / f"podcast-{p.id}"
    lib = getattr(p, "library", None)
    if lib is not None and getattr(lib, "in_place", False):
        return folder
    return folder if reading and folder.is_dir() else None


def with_extras(p: Podcast, unit: Unit) -> Unit:
    """``unit`` with the app's extracted audio of an in-place podcast (``extras_dir``) paired to its episodes, as if
    the files lay in the folder. The unit itself (and its stamp) stays as the folder is."""
    folder = extras_dir(p, reading=True)
    if folder is None or not folder.is_dir():
        return unit
    extra, _images, _dirs = _list(folder)
    if not extra:
        return unit
    files = [f for e in unit.episodes for f in e.files] + extra
    return Unit(unit.path, pair_files(files), unit.images, unit.exclusive)


def episode_file(p: Podcast, rel: str) -> Path:
    """The file of an episode's ``audio_rel`` / ``video_rel``: in the podcast's folder, else (an in-place podcast's
    extracted audio) in the data folder."""
    path = Path(p.path) / rel
    folder = extras_dir(p, reading=True)
    if folder is not None and not path.exists() and (folder / rel).is_file():
        return folder / rel
    return path


def read_into(db: Session, row: Podcast, unit: Unit) -> None:
    """Reads ``unit`` into ``row`` (one write at the end) and stores its cover. The caller commits."""
    old = {e.key: e for e in row.episodes}
    db.commit()  # nothing open while the files are read
    unit = with_extras(row, unit)
    from .hidden_media import hidden_episode_keys

    hidden = hidden_episode_keys(db, row.id) if row.id is not None else set()
    if hidden:  # an in-place podcast's episodes the user hid: not part of it in the app
        unit = Unit(unit.path, [e for e in unit.episodes if e.key not in hidden], unit.images, unit.exclusive)
    rows, extra = read_unit(unit, old)
    apply_read(row, unit, rows, extra)
    row.stamp = unit_stamp(unit)
    data, source = _cover_data(unit, extra.get("picture"))
    row.cover_source = source
    db.flush()
    store_cover(row, data)



def scan_root(db: Session, library: Library, *args, **kwargs) -> dict:
    """``_scan_root`` under the folder rules of the library (an in-place library's own "My notes" folders are
    content: ``scanner.walk_rules``)."""
    from .scanner import walk_rules

    with walk_rules(library):
        return _scan_root(db, library, *args, **kwargs)


def _stamp_and_files(unit: Unit) -> tuple[str, set[moved_rows.File]]:
    return unit_stamp(unit), {(p.name, st.st_size, int(st.st_mtime)) for e in unit.episodes for p, st in e.files
                              if st.st_size}


def _files_of_rows(db: Session, podcast_ids: Collection[int]) -> dict[int, set[moved_rows.File]]:
    out: dict[int, set[moved_rows.File]] = {}
    for e in db.scalars(select(PodcastEpisode).join(Podcast, Podcast.id == PodcastEpisode.podcast_id)
                        .where(Podcast.missing.is_(True))):
        if e.podcast_id in podcast_ids:
            out.setdefault(e.podcast_id, set()).update(
                (rel, size, int(mtime)) for rel, size, mtime in ((e.audio_rel, e.audio_size, e.audio_mtime),
                                                                 (e.video_rel, e.video_size, e.video_mtime)) if size)
    return out


def _scan_root(db: Session, library: Library, roots: list[Path], *, progress: Callable[[str], None] | None = None,
              force: bool = False, only: set[str] | None = None) -> dict:
    """New, changed and gone podcasts under ``roots`` (a podcast library, or every podcast folder of the Dump;
    ``only``: just these top folders of a library, ``scan_area``). One commit per podcast; files still being copied wait
    for ``scanner.copies_done``."""
    from .scanner import note_copying, still_being_written

    stats = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    if not any(r.is_dir() for r in roots):
        stats["skipped"] = True
        return stats
    known = _rows_of(db, library)
    from .hidden_media import hidden_paths

    hidden = hidden_paths(db, Podcast, library.id)  # in-place libraries: hidden podcasts stay hidden
    unlisted: set[str] = set()
    units = sorted((u for r in roots if r.is_dir() for u in discover(r, unlisted, only)
                    if str(u.path) not in hidden), key=lambda u: str(u.path))
    live = [p for p in known.values() if not p.missing]
    away = library_disk.away(db, library)
    if away or (not units and len(live) > 3):  # an empty mount point must not mark every podcast missing
        if only is not None and not away:
            return _scan_root(db, library, roots, progress=progress, force=force)
        log.warning("Podcasts in %s look unmounted (nothing found, %d known): skipped", roots[0], len(live))
        stats["skipped"] = True
        return stats
    known = scan_area.rows_in(known, roots[0], only, {str(u.path) for u in units})
    unseen = {path for path, p in known.items()
              if out_of_sight.hides(unlisted, path, (f for e in p.episodes for f in (e.audio_rel, e.video_rel) if f))} \
        if unlisted else set()
    if unlisted:
        stats["errors"] += len(unlisted)
        log.warning("Podcasts in %s: %d folder(s) or file(s) could not be read, the podcasts there stay as they are: "
                    "%s", roots[0], len(unlisted), ", ".join(sorted(unlisted)[:5]))
    found = {str(u.path) for u in units}
    for path, p in known.items():
        if path not in found and not p.missing and path not in unseen:
            p.missing = True
            stats["missing"] += 1
    db.commit()
    changed: list[int] = []
    now = time.time()
    # moved or renamed outside the app: the row goes along
    again = moved_rows.rows_at(db, Podcast, library, (
        u for u in units if str(u.path) not in known and not out_of_sight.beside(str(u.path), unseen)
        and not any(still_being_written(f[1], now, empty=False) for e in u.episodes for f in e.files)),
        _stamp_and_files, _files_of_rows)
    for i, unit in enumerate(units, 1):
        stats["seen"] += 1
        busy = [f for e in unit.episodes for f in e.files if still_being_written(f[1], now, empty=False)]
        if busy:
            for path, st in busy:
                note_copying(path, st)
            stats["copying_units"] = stats.get("copying_units", 0) + 1  # named in the scan's result
            continue
        row = known.get(str(unit.path))
        if row is not None and str(unit.path) in unseen:
            if row.missing:  # back, but for the part that cannot be read
                row.missing = False
                db.commit()
            continue
        if row is None and out_of_sight.beside(str(unit.path), unseen):
            continue
        try:
            stamp = unit_stamp(unit)
        except Exception as exc:  # noqa: BLE001 - one name that cannot be ordered never stops the scan
            log.warning("Podcast %s skipped: %s", unit.path, exc)
            stats["errors"] += 1
            continue
        if row is not None and row.stamp == stamp and not row.missing and not force:
            continue
        if row is None:
            row = again.get(str(unit.path))
            if row is not None:
                log.info("Podcast re-attached: %s -> %s", row.path, unit.path)
                row.path, row.library_id, row.missing = str(unit.path), library.id, False
                db.commit()
                if row.stamp == stamp and not force:
                    changed.append(row.id)
                    continue
        if progress:
            progress(f"{library.name}: {unit.path.name} ({i}/{len(units)})")
        try:
            if row is None:
                row = Podcast(path=str(unit.path), library_id=library.id, added_at=utcnow())
                db.add(row)
                db.flush()
            row.library_id, row.missing = library.id, False
            read_into(db, row, unit)
            db.commit()
            changed.append(row.id)
            stats["new_or_changed"] += 1
        except Exception as exc:  # noqa: BLE001 - one broken podcast never stops the scan
            db.rollback()
            log.warning("Podcast %s skipped: %s", unit.path, exc)
            stats["errors"] += 1
    stats["changed_ids"] = changed
    return stats


def scan_library(db: Session, library: Library, *, progress=None, force: bool = False,
                 only: set[str] | None = None) -> dict:
    return scan_root(db, library, [Path(library.path)], progress=progress, force=force, only=only)


def scan_dump(db: Session, dump: Library, *, progress=None) -> dict:
    folders = dump_folders(dump)
    if not folders:
        if library_disk.away(db, dump):
            return {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0, "skipped": True}
        for p in _rows_of(db, dump).values():
            p.missing = True
        db.commit()
        return {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    return scan_root(db, dump, folders, progress=progress)


def scan_paths(db: Session, libraries: list[Library], paths: Iterable[Path]) -> dict:
    """The watcher's paths inside podcast areas."""
    return scan_area.scan_changed(db, libraries, paths, Podcast, in_area=in_area, scan_dump=scan_dump,
                                  scan_library=scan_library)


def refresh(db: Session, p: Podcast) -> Podcast:
    from .scanner import walk_rules

    with walk_rules(p.library):
        return _refresh(db, p)

def _refresh(db: Session, p: Podcast) -> Podcast:
    """The podcast read again now (after an upload, an extract, a trashed or restored file). Commits."""
    unit = unit_at(Path(p.path))
    if unit is None:
        library_disk.require(db, p.library)  # its disk is away: nothing is known about the podcast
        p.missing = True
        db.commit()
        return p
    p.missing = False
    read_into(db, p, unit)
    db.commit()
    return p


# --- moves (Dump accept, trash) ----------------------------------------------------------------------------------

class Busy(audiobooks.Busy):
    """The podcast's files are being copied, extracted or changed since the scan (API: 409)."""


def active_extract(db: Session, podcast_id: int) -> Job | None:
    """The podcast's extract job that is queued or running."""
    for job in db.scalars(select(Job).where(Job.type == JOB, Job.status.in_(["queued", "running"])).order_by(Job.id)):
        try:
            if json.loads(job.params_json or "{}").get("podcast_id") == podcast_id:
                return job
        except ValueError:
            continue
    return None


def _taken(db: Session):
    def check(path: Path) -> bool:
        return db.scalar(select(Podcast.id).where(Podcast.path == str(path)).limit(1)) is not None
    return check


def check_ready(db: Session, p: Podcast, unit: Unit, *, stamp: bool) -> None:
    """Before a move: no extract job of the podcast waits or runs, nothing of it changed within the copy quiet
    period (mtime and ctime: an upload's or an extract's hidden file counts), and (``stamp``) the files are what the
    last scan read."""
    from .scanner import changed_lately

    if active_extract(db, p.id) is not None:
        raise Busy(BUSY_EXTRACTING)
    now = time.time()
    for f in own_files(unit):
        try:
            st = f.stat()
        except OSError:
            continue
        if changed_lately(st, now, touched=True):
            raise Busy("Files of this podcast are still being copied: try again in a minute")
    if stamp and unit_stamp(unit) != p.stamp:
        raise Busy("The files of this podcast changed since the last scan: wait for the scan and try again")


def _move(db: Session, p: Podcast, unit: Unit, dest: Path) -> audiobooks.Move:
    src = Path(p.path)
    if unit.exclusive:
        return audiobooks.move_folder(src, dest, db=db, audiobook_id=p.id, kind="podcast", taken=_taken(db))
    return audiobooks.move_folder(src, dest, db=db, files=own_files(unit), audiobook_id=p.id, kind="podcast",
                                  taken=_taken(db))


def recover_moves(db: Session) -> int:
    """At startup: a podcast move (or an episode file's trip to the trash and back) a crash left half done is
    finished (the database shows the commit happened) or undone."""
    def done(data: dict) -> bool:
        pid = data.get("podcast_id")
        row = db.get(Podcast, pid) if pid else None
        return row is not None and row.path == (data.get("target") or "")

    def file_trashed(data: dict) -> bool:
        target = data.get("target") or ""
        return db.scalar(select(TrashItem.id).where(TrashItem.trash_path == target).limit(1)) is not None

    def file_restored(data: dict) -> bool:
        sources = {str(Path(a).parent) for a, _b in data.get("plan") or []}
        return not any(db.scalar(select(TrashItem.id).where(TrashItem.trash_path == s).limit(1)) for s in sources)

    return (audiobooks.recover_moves(db, done=done, kind="podcast")
            + audiobooks.recover_moves(db, done=file_trashed, kind=FILE_KIND)
            + audiobooks.recover_moves(db, done=file_restored, kind=FILE_RESTORE_KIND))


def destination(db: Session, p: Podcast, title: str | None = None) -> Path | None:
    """Where an accept puts a Dump podcast: ``<podcast library>/<Title>`` (one folder per podcast)."""
    from .organizer import _safe_component

    lib = podcast_library(db)
    if lib is None:
        return None
    return Path(lib.path) / _safe_component(title or p.title or Path(p.path).name or "Untitled")


def accept(db: Session, p: Podcast) -> Podcast:
    """Moves a Dump podcast into the podcast library. The caller holds FILES_LOCK and DUMP_LOCK with no write open;
    commits. A failed commit moves the files back."""
    lib = podcast_library(db)
    if lib is None:
        raise ValueError("There is no podcast library switched on")
    if not p.library.is_dump or p.trashed or p.missing:
        raise ValueError("This podcast is not waiting in the Dump")
    src = Path(p.path)
    unit = unit_at(src)
    if unit is None:
        raise FileNotFoundError(f"Not on disk any more: {src}")
    check_ready(db, p, unit, stamp=True)
    intake = next((f for f in dump_folders(p.library) if audiobooks._inside(src, f)), Path(p.library.path))
    move = _move(db, p, unit, destination(db, p))
    try:
        p.path, p.library_id = str(move.target), lib.id
        lock(p, ["title"] + (["author"] if p.author else []))  # what the user accepted stays
        db.commit()
        db.refresh(p)
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("accept", None, src.name, src, move.target, podcast=p.id)
    from .folders import prune_empty

    prune_empty(src.parent if unit.exclusive else src, intake)
    return p


# --- trash: a whole podcast ---------------------------------------------------------------------------------------

def _trash_dest(db: Session, library: Library, src: Path) -> Path:
    from .organizer import _safe_component

    root = settings_store.trash_dir(db)
    try:
        return root / _safe_component(library.name) / src.relative_to(library.path)
    except ValueError:
        return root / src.name


def _snapshot(item: TrashItem) -> dict:
    try:
        data = json.loads(item.snapshot_json or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def is_file_item(item: TrashItem) -> bool:
    return bool(_snapshot(item).get("episode_file"))


def trash_preview(p: Podcast) -> dict:
    unit = unit_at(Path(p.path))
    if unit is None:
        return {"files": [], "whole_folder": False, "kept": [], "missing": True}
    if unit.exclusive:
        files = sorted(Path(d, n).relative_to(unit.path).as_posix() for d, _ds, ns in os.walk(unit.path) for n in ns)
        return {"files": files, "whole_folder": True, "kept": [], "missing": False}
    kept = []
    try:
        kept = sorted(e.name for e in os.scandir(unit.path) if e.is_dir(follow_symlinks=False) and not _skip(e.name))
    except OSError:
        pass
    return {"files": [f.name for f in own_files(unit)], "whole_folder": False, "kept": kept, "missing": False}


def trash(db: Session, p: Podcast, reason: str = "manual") -> TrashItem:
    """The podcast's folder into the trash (only its own files when another podcast lies below it); the row stays
    hidden (id and progress kept) for a restore. Commits; a failed commit moves it back."""
    if p.trashed:
        item = db.scalar(select(TrashItem).where(TrashItem.podcast_id == p.id).order_by(TrashItem.id.desc()))
        if item is not None and not is_file_item(item):
            return item
        raise FileNotFoundError("Already in the trash")
    from .write_guard import writes_allowed

    if not writes_allowed(p.path):  # an in-place library: hidden in the app, the files stay where they are
        from .hidden_media import hide

        return hide(db, p, reason)
    src = Path(p.path)
    unit = unit_at(src)
    if unit is None:
        raise FileNotFoundError(f"Not on disk any more: {src}")
    check_ready(db, p, unit, stamp=False)
    library = p.library
    move = _move(db, p, unit, _trash_dest(db, library, src))
    iostats.record("file_move")
    try:
        item = TrashItem(comic_id=None, podcast_id=p.id, original_path=str(src), trash_path=str(move.target),
                         file_name=src.name, file_size=p.total_size, library_name=library.name, reason=reason,
                         trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": p.author or "", "title": p.title, "format": "podcast",
                                                   "podcast": True, "whole": unit.exclusive, "files": move.files},
                                                  ensure_ascii=False))
        db.add(item)
        p.trashed, p.missing, p.path = True, True, str(move.target)
        db.flush()
        from .trash import cover_file as trash_cover

        if cover_file(p.id).exists():
            trash_cover(item.id).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cover_file(p.id), trash_cover(item.id))
        else:
            trash_cover(item.id).unlink(missing_ok=True)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("trash", None, src.name, src, move.target, reason=reason, podcast=p.id)
    if not library.is_dump:
        from .folders import prune_empty

        prune_empty(src.parent if unit.exclusive else src, Path(library.path))
    return item


def _other_trash_paths(db: Session, item_id: int | None) -> list[Path]:
    q = select(TrashItem.trash_path)
    if item_id is not None:
        q = q.where(TrashItem.id != item_id)
    return [Path(x) for x in db.scalars(q)]


def _listed_files(db: Session, item: TrashItem) -> list[Path]:
    """The files a trashed folder holds that are this item's (the list made at trash time), never a file inside
    another trash item."""
    root = Path(item.trash_path)
    snap = _snapshot(item)
    if isinstance(snap.get("files"), list):
        files = [root / rel for rel in snap["files"] if isinstance(rel, str) and ".." not in Path(rel).parts]
    else:
        files = [Path(d, n) for d, _ds, ns in os.walk(root) for n in ns]
    others = [x for x in _other_trash_paths(db, item.id) if audiobooks._inside(x, root) or x == root]
    return [f for f in files if (f.is_file() or f.is_symlink())
            and not any(f == o or audiobooks._inside(f, o) for o in others)]


def restore(db: Session, item: TrashItem) -> Podcast | None:
    """A podcast back where it was (the row comes back with its id and progress; when the row is gone only the files,
    and a scan makes a new one), or one episode file back into its podcast folder. Commits."""
    from .trash import media_row, put_files_back

    if is_file_item(item):
        return restore_file(db, item)
    p = media_row(db, item)
    if p is None:
        return put_files_back(db, item)
    src = Path(item.trash_path)
    if not src.exists():
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = Path(item.original_path)
    snap = _snapshot(item)
    if snap.get("whole", True) and not any(audiobooks._inside(x, src) for x in _other_trash_paths(db, item.id)):
        move = audiobooks.move_folder(src, dest, db=db, audiobook_id=p.id, kind="podcast", taken=_taken(db))
    else:
        move = audiobooks.move_folder(src, dest, db=db, files=_listed_files(db, item), merge=True, audiobook_id=p.id,
                                      kind="podcast", taken=_taken(db))
    iostats.record("file_move")
    try:
        p.trashed, p.missing, p.path = False, False, str(move.target)
        from .trash import cover_file as trash_cover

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
    audit.record("restore", None, src.name, src, move.target, podcast=p.id)
    return p


def delete_files(item: TrashItem, db: Session | None = None) -> int:
    """Deletes a trashed podcast's (or episode file's) files for good: exactly its own. Bytes freed."""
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


def forget_file(db: Session, item: TrashItem) -> None:
    """An episode's trashed video deleted for good: the extract row of that pair goes (the audio stays)."""
    snap = _snapshot(item)
    if not item.podcast_id or not isinstance(snap.get("video_rel"), str):
        return
    for x in db.scalars(select(PodcastExtract).where(PodcastExtract.podcast_id == item.podcast_id,
                                                     PodcastExtract.video_rel == snap["video_rel"])):
        db.delete(x)


# --- extracted audio: the record, "Delete the video, keep the audio" --------------------------------------------

def extract_of(db: Session, p: Podcast, e: PodcastEpisode, records: dict[str, PodcastExtract] | None = None,
               *, check_disk: bool = False) -> PodcastExtract | None:
    """The episode's extract row when its audio file is the app's verified extract of its video: the row is verified,
    it names this audio and this video, and (``check_disk``) the audio file on disk still has the size and date it
    was written with. ``records``: the podcast's rows by audio name, read once for a list."""
    if not e.audio_rel or not e.video_rel:
        return None
    if records is None:
        rec = db.scalar(select(PodcastExtract).where(PodcastExtract.podcast_id == p.id,
                                                     PodcastExtract.audio_rel == e.audio_rel))
    else:
        rec = records.get(e.audio_rel)
    if rec is None or not rec.verified or rec.video_rel != e.video_rel:
        return None
    if int(e.audio_size) != int(rec.audio_size):
        return None
    if check_disk:
        try:
            st = episode_file(p, e.audio_rel).stat()
        except OSError:
            return None
        if st.st_size != rec.audio_size or st.st_mtime_ns != rec.audio_mtime_ns:
            return None
    return rec


def records_of(db: Session, p: Podcast) -> dict[str, PodcastExtract]:
    return {x.audio_rel: x for x in db.scalars(select(PodcastExtract).where(PodcastExtract.podcast_id == p.id))}


NOT_VERIFIED = ("Only a video whose sound the app extracted and checked can be deleted this way (extract the audio "
                "first)")


def trash_video(db: Session, p: Podcast, e: PodcastEpisode) -> TrashItem:
    """"Delete the video, keep the audio": the episode's video file into the trash (restorable), offered only while
    ``extract_of`` finds the verified audio on disk. The caller holds the file locks; commits, then reads the podcast
    again."""
    if p.trashed or p.missing:
        raise ValueError("The podcast is not in the library")
    rec = extract_of(db, p, e, check_disk=True)
    if rec is None:
        raise ValueError(NOT_VERIFIED)
    if active_extract(db, p.id) is not None:
        raise Busy(BUSY_EXTRACTING)
    folder = Path(p.path)
    video = folder / e.video_rel
    try:
        st = video.stat()
    except OSError:
        raise FileNotFoundError("The video file is missing from disk (reload the page)") from None
    from .scanner import changed_lately

    if changed_lately(st, touched=True):
        raise Busy("This video is still being copied: try again in a minute")
    library = p.library
    move = audiobooks.move_folder(folder, _trash_dest(db, library, folder / video.stem), files=[video],
                                  audiobook_id=p.id, kind=FILE_KIND)
    iostats.record("file_move")
    try:
        item = TrashItem(comic_id=None, podcast_id=p.id, original_path=str(video), trash_path=str(move.target),
                         file_name=video.name, file_size=st.st_size, library_name=library.name, reason="manual",
                         trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": p.title, "title": e.title, "format": "podcast-video",
                                                   "podcast": True, "episode_file": True, "key": e.key,
                                                   "video_rel": e.video_rel, "audio_rel": e.audio_rel,
                                                   "folder": str(folder), "files": move.files}, ensure_ascii=False))
        db.add(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("trash", None, video.name, video, Path(move.target, video.name), reason="manual", podcast=p.id,
                 kept_audio=e.audio_rel)
    refresh(db, p)
    return item


def restore_file(db: Session, item: TrashItem) -> Podcast | None:
    """An episode's video back into its podcast folder (the podcast must be out of the trash). Commits."""
    p = db.get(Podcast, item.podcast_id) if item.podcast_id else None
    if p is not None and item.trashed_at and p.added_at > item.trashed_at:
        p = None  # ids come back: a podcast added after the file went to the trash is another one
    if p is not None and p.trashed:
        raise ValueError("Its podcast is in the trash: restore the podcast first")
    snap = _snapshot(item)
    src = Path(item.trash_path)
    files = _listed_files(db, item)
    if not files:
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = Path(p.path) if p is not None and not p.missing else Path(snap.get("folder") or Path(item.original_path).parent)
    taken = [f.name for f in files if (dest / f.relative_to(src)).exists()]
    if taken:
        raise ValueError(f"A file of this name is in the podcast folder already: {taken[0]}")
    move = audiobooks.move_folder(src, dest, files=files, merge=True, audiobook_id=item.podcast_id,
                                  kind=FILE_RESTORE_KIND)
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
        audit.record("restore", None, f.name, f, dest / f.relative_to(src), podcast=item.podcast_id)
    if p is not None and not p.missing:
        refresh(db, p)
    return p


# --- "Extract the audio" ------------------------------------------------------------------------------------------

JOB = "podcast_extract"
FFMPEG_MISSING = "ffmpeg is not installed: the audio cannot be extracted"
# an audio codec that can live in a plain audio file as it is: (extension, ffmpeg muxer)
COPY_CODECS = {"aac": (".m4a", "ipod"), "mp3": (".mp3", "mp3"), "opus": (".opus", "opus"),
               "vorbis": (".ogg", "ogg"), "flac": (".flac", "flac")}
# every other codec (AC-3, E-AC-3, DTS, MP2, PCM, WMA, ALAC, ...): encoded to AAC, stereo at most
ENCODE = (".m4a", "ipod", ["-c:a", "aac", "-b:a", "160k"])
LENGTH_TOLERANCE_S = 2.0  # the audio may differ from the video's length by this much...
LENGTH_TOLERANCE_SHARE = 0.01  # ...or by this share of it, whichever is more
PROBE_TIMEOUT = 60
TEMP_PREFIX = ".rc-extract-"


@dataclass
class ExtractPlan:
    ext: str
    muxer: str
    copy: bool
    args: list[str]


def plan_extract(codec: str | None, channels: int | None = None) -> ExtractPlan:
    """How the audio of a video with this audio ``codec`` becomes an audio file: the stream copied as it is when
    the codec has a plain audio container (``COPY_CODECS``), else encoded (``ENCODE``; more than two channels are
    mixed down to stereo)."""
    codec = (codec or "").lower()
    if codec in COPY_CODECS:
        ext, muxer = COPY_CODECS[codec]
        return ExtractPlan(ext, muxer, True, ["-c:a", "copy"])
    ext, muxer, args = ENCODE
    return ExtractPlan(ext, muxer, False, list(args) + (["-ac", "2"] if (channels or 0) > 2 else []))


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def ffprobe_path() -> str | None:
    return shutil.which("ffprobe")


def probe(path: Path) -> dict:
    """ffprobe's streams and format of a file: {"audio": [{codec, channels, duration}], "video": n, "duration"}."""
    exe = ffprobe_path()
    if exe is None:
        raise RuntimeError(FFMPEG_MISSING)
    entries = "stream=codec_type,codec_name,channels,duration,disposition:format=duration"
    cmd = [exe, "-v", "error", "-show_entries", entries, "-of", "json", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=PROBE_TIMEOUT, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"ffprobe could not read the file: {exc}") from None
    iostats.record("file_read")
    try:
        data = json.loads(out.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        data = {}

    def num(v) -> float:
        try:
            return max(0.0, float(v))
        except (TypeError, ValueError):
            return 0.0

    audio, pictures = [], 0
    for s in data.get("streams") or []:
        if s.get("codec_type") == "audio":
            audio.append({"codec": s.get("codec_name") or "", "channels": int(s.get("channels") or 0),
                          "duration": num(s.get("duration"))})
        elif s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic"):
            pictures += 1
    return {"audio": audio, "video": pictures, "duration": num((data.get("format") or {}).get("duration"))}


def length_ok(video_seconds: float, audio_seconds: float) -> bool:
    if video_seconds <= 0 or audio_seconds <= 0:
        return False
    return abs(video_seconds - audio_seconds) <= max(LENGTH_TOLERANCE_S, video_seconds * LENGTH_TOLERANCE_SHARE)


class ExtractError(Exception):
    """One episode's audio could not be made (the message is shown on the job's failed item)."""


class _Stopped(Exception):
    pass


def _run_ffmpeg(cmd: list[str], *, timeout: float, should_stop: Callable[[], bool],
                on_seconds: Callable[[float], None]) -> None:
    """Runs ffmpeg with ``-progress pipe:1``: ``on_seconds`` gets how far it is; killed at ``timeout`` or when
    ``should_stop`` says so (raises ``_Stopped``)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    state = {"killed": None}
    done = threading.Event()
    deadline = time.monotonic() + timeout

    def watch() -> None:
        while not done.wait(0.3):
            why = "stop" if should_stop() else "timeout" if time.monotonic() > deadline else None
            if why and proc.poll() is None:
                state["killed"] = why
                try:
                    proc.kill()
                except OSError:
                    pass
                return

    watcher = threading.Thread(target=watch, name="podcast-extract-watch", daemon=True)
    watcher.start()
    err = b""
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("ascii", "replace").strip()
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    on_seconds(int(line.split("=", 1)[1]) / 1_000_000)
                except ValueError:
                    pass
        err = proc.stderr.read() if proc.stderr is not None else b""
        proc.wait(timeout=30)
    finally:
        done.set()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    if state["killed"] == "stop":
        raise _Stopped()
    if state["killed"] == "timeout":
        raise ExtractError("ffmpeg took too long")
    if proc.returncode != 0:
        last = (err.decode("utf-8", "replace").strip().splitlines() or ["ffmpeg failed"])[-1]
        raise ExtractError(f"ffmpeg failed: {last[:200]}")


def extract_episode(video: Path, *, should_stop: Callable[[], bool] = lambda: False,
                    on_seconds: Callable[[float], None] = lambda s: None, dest_dir: Path | None = None) -> dict:
    """Makes ``<video name>.<ext>`` next to ``video`` holding only its sound, never over a file: ffmpeg into a hidden
    temp, ffprobe checks it, then a rename that never replaces anything. Nothing is left behind on a failure.
    Returns {"audio": Path, "codec", "copied", "video_duration", "audio_duration", "size", "mtime_ns"}."""
    from . import safe_move

    exe = ffmpeg_path()
    if exe is None or ffprobe_path() is None:
        raise ExtractError(FFMPEG_MISSING)
    info = probe(video)
    if not info["audio"]:
        raise ExtractError("The video has no sound")
    stream = info["audio"][0]
    video_len = stream["duration"] or info["duration"]
    if video_len <= 0:
        raise ExtractError("The length of the video cannot be read, so the result could not be checked")
    plan = plan_extract(stream["codec"], stream["channels"])
    final = video.with_suffix(plan.ext)
    if final == video:  # a video named like its audio would be (an .mp4 never is)
        raise ExtractError("The audio file would have the video's own name")
    if final.exists() or final.is_symlink():
        raise ExtractError(f"A file named {final.name} is there already: nothing was written")
    if dest_dir is not None:  # an in-place podcast: the audio goes into the data folder (``extras_dir``)
        dest_dir.mkdir(parents=True, exist_ok=True)
        final = dest_dir / final.name
        if final.exists() or final.is_symlink():
            raise ExtractError(f"A file named {final.name} is there already: nothing was written")
    from .write_guard import guard_write

    guard_write(final, "extract a podcast's audio")
    temp = final.parent / f"{TEMP_PREFIX}{secrets.token_hex(6)}{plan.ext}"
    cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-n", "-i", str(video), "-map", "0:a:0",
           "-vn", "-sn", "-dn", *plan.args, "-f", plan.muxer, "-progress", "pipe:1", "-nostats", str(temp)]
    try:
        _run_ffmpeg(cmd, timeout=max(600.0, video_len * 2), should_stop=should_stop, on_seconds=on_seconds)
        iostats.record("file_read")
        got = probe(temp)
        if got["video"] or not got["audio"]:
            raise ExtractError("The result holds no sound: it was not kept")
        audio_len = got["audio"][0]["duration"] or got["duration"]
        if not length_ok(video_len, audio_len):
            raise ExtractError(f"The result is {audio_len:.1f} s long, the video {video_len:.1f} s: it was not kept")
        safe_move.rename_noreplace(temp, final)
    except FileExistsError:
        temp.unlink(missing_ok=True)
        raise ExtractError(f"A file named {final.name} appeared meanwhile: nothing was replaced") from None
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    st = final.stat()
    return {"audio": final, "codec": stream["codec"], "copied": plan.copy, "video_duration": video_len,
            "audio_duration": audio_len, "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def extractable(p: Podcast) -> list[PodcastEpisode]:
    """Episodes with a video and no audio file yet."""
    return [e for e in p.episodes if e.video_rel and not e.audio_rel]


def queue_extract(db: Session, p: Podcast, keys: list[str] | None = None) -> int:
    """The user's "Extract the audio" (one episode, some, or every video episode of the podcast without audio)."""
    from .. import jobs

    if ffmpeg_path() is None or ffprobe_path() is None:
        raise RuntimeError(FFMPEG_MISSING)
    wanted = [e for e in extractable(p) if keys is None or e.key in keys]
    if not wanted:
        raise ValueError("No episode here has a video without its audio")
    if active_extract(db, p.id) is not None:
        raise Busy(BUSY_EXTRACTING)
    params = {"podcast_id": p.id, "keys": [e.key for e in wanted]}
    return jobs.enqueue(JOB, params, by_owner=True, dedupe=False)


def run_extract(db: Session, ctx, params: dict) -> str:
    """The extract job: one episode after another, each verified before it gets its name; the user's Stop ends it
    between two episodes or kills ffmpeg (the temp file goes). An application stop kills ffmpeg too, and the job goes
    on with that episode after the restart. Per-episode failures are recorded on the job."""
    from .. import jobs
    from . import library_disk, library_move

    p = db.get(Podcast, int(params.get("podcast_id") or 0))
    if p is None or p.trashed or p.missing:
        return "The podcast is not in the library any more"
    keys = [k for k in params.get("keys") or [] if isinstance(k, str)]
    keys = jobs.rest_only(params, keys)
    by_key = {e.key: e for e in p.episodes}
    todo = [by_key[k] for k in keys if k in by_key and by_key[k].video_rel and not by_key[k].audio_rel]
    total = int(sum(e.video_duration or e.duration_s or 1 for e in todo)) or 1
    ctx.update(progress=0, total=total)
    made = failed = 0
    base = 0.0
    for i, e in enumerate(todo):
        jobs.yield_point(ctx, [x.key for x in todo[i:]], db, done={"made": made, "failed": failed})
        db.refresh(p)
        if p.trashed or p.missing:
            break
        if library_move.moving_root(p.path) is not None:
            ctx.fail_item(e.id, library_move.LOCKED)
            failed += 1
            continue
        video = Path(p.path) / (e.video_rel or "")
        ctx.update(progress=int(base), message=f"{p.title}: {e.title}")
        length = e.video_duration or e.duration_s or 1
        if not video.is_file():
            ctx.fail_item(e.id, library_disk.why_gone(db, p.library, jobs.FILE_NOT_THERE))
            failed += 1
            base += length
            continue

        def seconds(s: float, base=base, length=length) -> None:
            ctx.update(progress=int(base + min(s, length)))

        try:
            got = extract_episode(video, should_stop=lambda: jobs.ending(ctx), on_seconds=seconds,
                                  dest_dir=extras_dir(p))
        except _Stopped:
            jobs.check_stop(ctx, f"{jobs.STOPPED_BY_OWNER} ({_extracted(ctx, made, failed)})")
            jobs.cut_off(ctx, [x.key for x in todo[i:]], {"made": made, "failed": failed})
        except (ExtractError, RuntimeError, OSError) as exc:
            log.info("Podcast %s: audio of %s not extracted: %s", p.path, e.video_rel, exc)
            ctx.fail_item(e.id, str(exc))
            failed += 1
            base += length
            continue
        db.refresh(p)
        audio_rel = got["audio"].name
        db.add(PodcastExtract(podcast_id=p.id, key=e.key, video_rel=e.video_rel, video_size=e.video_size,
                              video_duration=got["video_duration"], audio_rel=audio_rel, audio_size=got["size"],
                              audio_mtime_ns=got["mtime_ns"], audio_duration=got["audio_duration"],
                              codec=got["codec"], copied=got["copied"], verified=True))
        db.commit()
        audit.record("extract audio", None, audio_rel, video, got["audio"], podcast=p.id,
                     copied=got["copied"], codec=got["codec"])
        made += 1
        base += length
        ctx.update(progress=int(base))
        if not p.trashed and not p.missing:
            refresh(db, p)
            by_key = {x.key: x for x in p.episodes}
    return _extracted(ctx, made, failed)


def _extracted(ctx, made: int, failed: int) -> str:
    from .. import jobs

    counts = jobs.tally(ctx, made=made, failed=failed)
    return f"Extracted the audio of {counts['made']} episode(s), {counts['failed']} failed"
