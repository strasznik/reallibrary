"""Audiobooks: a library kind of its own, an intake folder in the Dump, a web player, external
players (M3U of signed stream addresses) and the browser's offline copy.

An audiobook is one row of ``audiobooks`` (never ``comics``: the comic scanner, its ~40 job types, Dump frames,
duplicate hashing and the folder tidy-up never see a folder of tracks):

* a FOLDER of tracks (MP3/M4A/M4B/OGG/Opus/FLAC/...). Disc folders ("CD1", "Disc 2 of 3", "cz. II", "<Title> CD1")
  join their parent, in the order of their numbers. Playing order (``ordered_tracks``) = an M3U/M3U8 playlist inside,
  unless it leaves tracks out that count themselves; else the names: numbers, roman numbers, a prologue first and an
  epilogue last; names that mostly carry no number follow the tags' track numbers when every track has its own. The
  cover is the picture that reads as the front (``audio_names.cover_rank``), else the first track's embedded picture;
* a SINGLE FILE: an M4B (chapters read from the file, else from a ``.cue`` sheet next to it), or any audio file lying
  loose at the top of the library or of Dump/Audiobooks, or each file of a folder of M4B files that are not the
  chapters or parts of one book.

What the names of files and folders say is read in ``audio_names``. An audiobook that has a row is never joined to
another or taken apart by those rules, wherever its folder is moved (``audiobook_known``): its id, the listeners'
positions, the links and the edits stay. Title and author come from the layout, the names and the tags together
(``_names_from``); a row whose first file did not change keeps the names an earlier version read.

Layout like Books: ``<library>/<Author>/<Title>/`` (a single file keeps its name inside that folder). The Dump's
``Audiobooks`` folder is intake: nothing moves until the user accepts (``accept``), which moves the whole folder
(``move_dir``: the name claimed by the move itself, never over anything) or the file.

Disk budget: scans are directory listings + ``stat`` only (``discover``); tags and durations are read (mutagen) only
for a track whose size or date changed (``stamp`` per audiobook, size/mtime per track); covers are stored once in the
thumbnails folder. Streaming reads only the track asked for (HTTP Range).

External players cannot sign in: ``sign`` gives an address that carries the user, the audiobook and an expiry,
checked with an HMAC (key: setting ``_audio_url_secret``, made once). It opens only that audiobook's tracks, only for
a user who could open the audiobook in the app, and only until it expires (``LINK_DAYS``).
"""

from __future__ import annotations

import base64
import errno
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import stat as stat_mod
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from .. import audit, iostats, settings_store
from ..models import KIND_AUDIOBOOK, Audiobook, AudioTrack, Library, TrashItem, User, utcnow, LIBRARY_IN_PLACE
from . import audio_names, code_pages, library_disk, out_of_sight, scan_area
from .audiobook_known import Known, moved, rel_of

log = logging.getLogger(__name__)

AUDIO_MIME = {
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".m4b": "audio/mp4", ".mp4": "audio/mp4", ".aac": "audio/aac",
    ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".wav": "audio/wav",
    ".wma": "audio/x-ms-wma",
}
AUDIO_EXTS = frozenset(AUDIO_MIME) - {".mp4"}  # an .mp4 in a folder is more often a video than a track
SINGLE_FILE_EXTS = frozenset({".m4b"})  # a folder of these holds one book per file
PLAYLIST_EXTS = frozenset({".m3u", ".m3u8"})
CUE_EXTS = frozenset({".cue"})  # the chapters of a book in one file
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
COVER_STEMS = ("cover", "folder", "front", "okladka", "okładka", "albumart", "albumartlarge")
DUMP_FOLDERS = frozenset({"audiobooks", "audiobook", "audiobooki"})  # Dump/Audiobooks (any case)
DUMP_FOLDER_NAME = "Audiobooks"
# a disc of the book in its parent folder: the name is ONLY a marker and a number ("CD1", "Disc 2", "Część 3",
# "Part 4"); "Tom 1 - <title>" or "Part 1 - <title>" is a book of its own. Such a folder always joins; the wider names
# of ``audio_names.disc_number`` only where no row says otherwise (``_disc_folders``)
DISC_DIR = re.compile(r"^\s*(?:cd|disc|disk|dysk|p[łl]yta|part|cz[eę][sś][cć])[\s._-]*0*\d{1,3}\s*$", re.I)
UNKNOWN_AUTHOR = "Unknown Author"
LINK_DAYS = 30  # how long an external player's address works
LOCKABLE = ("title", "author", "narrator", "year", "description")
# "these subfolders are the parts of ONE audiobook, in this order" (services/audiobook_merge.py
# writes it when the user merges Dump audiobooks). Only a folder holding this file is read that way, so no existing
# audiobook is regrouped; it is hidden from listings and moves with the folder (accept, trash, restore).
PARTS_FILE = ".audiobook-parts.json"


def _skip(name: str) -> bool:
    from .scanner import walk_skip_dirs

    return name.startswith((".", "._")) or name in walk_skip_dirs()


def ext_of(name: str | Path) -> str:
    return Path(str(name)).suffix.lower()


def is_audio(name: str | Path) -> bool:
    return ext_of(name) in AUDIO_EXTS and not Path(str(name)).name.startswith((".", "._"))


def mime_of(name: str | Path) -> str:
    return AUDIO_MIME.get(ext_of(name), "application/octet-stream")


# --- where audiobooks live ---------------------------------------------------------------------------------------

def dump_folder(dump: Library) -> Path | None:
    """The Dump's Audiobooks folder as it is on disk (any case), None when there is none."""
    from .library import existing_folder

    return existing_folder(Path(dump.path), *DUMP_FOLDERS)


def in_area(library: Library | None, path: Path) -> bool:
    """A path an audiobook scan owns: anything in an audiobook library, or in the Dump's Audiobooks folder."""
    if library is None:
        return False
    if library.kind == KIND_AUDIOBOOK and not library.is_dump:
        return True
    if not library.is_dump:
        return False
    try:
        parts = Path(path).relative_to(library.path).parts
    except ValueError:
        return False
    return bool(parts) and parts[0].lower() in DUMP_FOLDERS


def watched_file(library: Library | None, path: Path) -> bool:
    """watcher filter: a track, a picture, a playlist or a cue sheet of an audiobook (or a folder: no suffix)."""
    if not in_area(library, path):
        return False
    ext = ext_of(path)
    return ext in AUDIO_EXTS or ext in IMAGE_EXTS or ext in PLAYLIST_EXTS or ext in CUE_EXTS or not ext


def audiobook_library(db: Session) -> Library | None:
    """Where an accepted audiobook goes: the first switched-on audiobook library."""
    return db.scalar(select(Library).where(Library.kind == KIND_AUDIOBOOK, Library.is_dump.is_(False),
                                           Library.mode != LIBRARY_IN_PLACE,  # nothing is added to it
                                           Library.enabled.is_(True)).order_by(Library.sort_order, Library.id))


# --- finding audiobooks on disk (listings + stat only) ------------------------------------------------------------

@dataclass
class Unit:
    """One audiobook on disk. A FOLDER unit owns the files directly in its folder and in its disc folders, never a
    subfolder that is (or holds) another audiobook: ``exclusive`` says no other audiobook lies anywhere below it, so
    the folder can move as a whole; otherwise only ``own_files`` move."""
    path: Path
    is_folder: bool
    tracks: list[tuple[Path, os.stat_result]] = field(default_factory=list)
    images: list[tuple[Path, os.stat_result]] = field(default_factory=list)
    playlists: list[Path] = field(default_factory=list)
    discs: list[Path] = field(default_factory=list)
    exclusive: bool = True
    # a merged audiobook (``PARTS_FILE``): its part folders in playing order (also listed in ``discs``: they are its
    # own), each part's chapter title, and the marker's own title/author
    parts: list[Path] = field(default_factory=list)
    part_titles: dict[str, str] = field(default_factory=dict)
    merged: dict = field(default_factory=dict)
    disc_numbers: dict[str, int | None] = field(default_factory=dict)  # disc folder name -> its number
    others: list[tuple[Path, os.stat_result]] = field(default_factory=list)  # the same tracks in another format
    cue: tuple[Path, os.stat_result] | None = None  # the cue sheet of a book in one file

    def rel(self, track: Path) -> str:
        return track.name if not self.is_folder else rel_of(self.path, track)


def _list(folder: Path, marker: list[Path] | None = None, cues: list[tuple[Path, os.stat_result]] | None = None,
          unlisted: set[str] | None = None) \
        -> tuple[list[tuple[Path, os.stat_result]], list[tuple[Path, os.stat_result]], list[Path], list[Path]]:
    """Tracks, pictures, playlists and subfolders of one folder (one listing). ``marker``: gets the folder's
    ``PARTS_FILE`` when there is one, ``cues`` its cue sheets (seen in the same listing, never a second look),
    ``unlisted`` the folder or the files that could not be looked at (``out_of_sight``)."""
    audio, images, playlists, dirs = [], [], [], []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if marker is not None and entry.name == PARTS_FILE:
                    marker.append(Path(entry.path))
                    continue
                if _skip(entry.name):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        dirs.append(Path(entry.path))
                    elif entry.is_file():
                        ext = ext_of(entry.name)
                        if ext in AUDIO_EXTS:
                            audio.append((Path(entry.path), entry.stat()))
                        elif ext in IMAGE_EXTS:
                            images.append((Path(entry.path), entry.stat()))
                        elif ext in PLAYLIST_EXTS:
                            playlists.append(Path(entry.path))
                        elif cues is not None and ext in CUE_EXTS:
                            cues.append((Path(entry.path), entry.stat()))
                except OSError as exc:
                    out_of_sight.note(exc, entry.path, unlisted)
                    continue
    except OSError as exc:
        log.warning("Cannot list %s: %s", folder, exc)
        out_of_sight.note(exc, str(folder), unlisted)
    return audio, images, playlists, sorted(dirs)


def read_parts(marker: Path) -> dict | None:
    """The ``PARTS_FILE`` of a merged audiobook: {"parts": [{"dir": name, "title": ...}, ...], "title", "author",
    ...}; None when it cannot be read or names no part (the folder is then read as before)."""
    try:
        data = json.loads(marker.read_bytes()[:1_000_000].decode("utf-8"))
        iostats.record("file_read")
    except (OSError, ValueError) as exc:
        log.warning("Audiobook parts file %s unreadable: %s", marker, exc)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("parts"), list):
        return None
    parts, seen = [], set()
    for p in data["parts"]:
        name = p.get("dir") if isinstance(p, dict) else None
        if not isinstance(name, str) or not name or "/" in name or "\\" in name or name in (".", "..") \
                or name in seen:
            continue
        seen.add(name)
        discs = p.get("discs")
        parts.append(p | {"discs": [x for x in discs if isinstance(x, str)] if isinstance(discs, list) else []})
    if not parts:
        return None
    return data | {"parts": parts}


def _disc_folders(folder: Path, dirs: list[Path], known: Known | None) -> dict[str, int | None]:
    """The subfolders that are discs of this folder's own audiobook, by name with their number. A bare marker ("CD1")
    always is one. With ``known`` also those the folder's row holds already, and the wider names ("Disc 1 of 2",
    "Teil 2", "<Title> CD1") when none of them is an audiobook of its own."""
    out = {d.name: audio_names.disc_number(d.name) for d in dirs if DISC_DIR.match(d.name)}
    if known is None:
        return out
    rest = [d for d in dirs if d.name not in out]
    held = [d for d in rest if known.joined(folder, d)]
    title = clean_name(folder.name)
    # the folder's name, its title ("Author - Title") and what its discs are called when it was renamed since
    titles = [title, title.split(" - ", 1)[-1], *(audio_names.without_disc(d.name) for d in held)]
    wide = {d: n for d in rest if (n := audio_names.disc_number(d.name, titles)) is not None}
    separate = {d for d in wide if known.separate(folder, d)}
    if held or not separate:
        out.update({d.name: n for d, n in wide.items() if d not in separate})
    for d in held:
        out[d.name] = out.get(d.name) or audio_names.tail_disc(d.name)
    return out


def _book_each(folder: Path, audio: list[tuple[Path, os.stat_result]], below: bool, known: Known | None) -> bool:
    """Whether the audio files directly in a folder (no root, no discs, no parts) are one audiobook EACH. ``below``: a
    subfolder is an audiobook."""
    several = len(audio) >= 2 and all(ext_of(p) in SINGLE_FILE_EXTS for p, _ in audio)
    if known is not None:
        if any(known.separate(folder, p) for p, _ in audio):
            return True
        held = sum(known.joined(folder, p) for p, _ in audio)
        if held >= 2 or (held and len(audio) == 1):
            return False
        if several:
            return not audio_names.pieces_of_one([p.stem for p, _ in audio])
        if not known.own(folder) and " - " not in folder.name and audio_names.whole_books(audio):
            return True
    return several or (below and len(audio) == 1)


def _one_format(book: Path, audio: list[tuple[Path, os.stat_result]], known: Known | None) -> list:
    """``audio_names.one_format`` of files of the audiobook at ``book``, unless a file it leaves out has a row or is a
    track of the book's row."""
    if known is None:
        return audio
    kept = audio_names.one_format(audio)
    if len(kept) < len(audio):
        keep = {p for p, _ in kept}
        if any(known.own(p) or known.plays(book, p) for p, _ in audio if p not in keep):
            return audio
    return kept


def _left_out(audio: list[tuple[Path, os.stat_result]], played: list[tuple[Path, os.stat_result]]) -> list:
    """The files of ``audio`` that are not played (another format of the same tracks)."""
    if len(played) == len(audio):
        return []
    paths = {p for p, _st in played}
    return [f for f in audio if f[0] not in paths]


def _walk(folder: Path, top: bool, units: list[Unit], known: Known | None = None,
          unlisted: set[str] | None = None, only: set[str] | None = None) -> bool:
    """Adds the audiobooks in and below ``folder`` to ``units``; True when there is at least one. Every audio file
    ends up in exactly one unit:

    * at the top of a root (library, Dump/Audiobooks) every loose file is a book of its own;
    * a folder with tracks (or disc folders) is a folder unit, also with ONE audio file (an M4B with its cover.jpg,
      an MP3 accepted from the Dump into Author/Title: the same rule in the Dump and in the library);
    * a folder of several M4B files holds one book per file; so does a folder with one loose file next to
      subfolders that are books (an author folder with a stray file);
    * disc folders ("CD1") join their parent; any other subfolder (also below a disc folder) is visited on its own;
    * a folder with a ``PARTS_FILE`` (the user merged its subfolders, never at a root): the subfolders it names are
      the parts of this one audiobook, in its order (with their own disc folders).

    ``known`` (the app's rows, ``audiobook_known.Known``) adds what the names say, for files no row has yet: more disc
    names (``_disc_folders``), M4B files that are the chapters or parts of one book and an author's folder of whole
    books (``_book_each``), one format of tracks kept in two (``_one_format``: the rest are ``Unit.others``). An
    audiobook with a row is never taken apart or joined by those. Without ``known`` only the rules above apply.
    ``unlisted``: see ``_list``; ``only``: the subfolders of ``folder`` to look at, by name (``scan_area``).
    """
    marker: list[Path] = []
    cues: list[tuple[Path, os.stat_result]] = []
    audio, images, playlists, dirs = _list(folder, marker, cues, unlisted)
    if only is not None:
        dirs = [d for d in dirs if d.name in only]
    spec = read_parts(marker[0]) if marker and not top else None
    order = {p["dir"]: i for i, p in enumerate(spec["parts"])} if spec else {}
    part_discs = {p["dir"]: p["discs"] for p in spec["parts"]} if spec else {}
    numbers = {} if top else _disc_folders(folder, [d for d in dirs if d.name not in order], known)
    discs: list[tuple[Path, list, list]] = []
    parts: list[tuple[Path, list, list, list[Path]]] = []
    visit: list[Path] = []
    for d in dirs:
        if d.name in order:
            sub_audio, sub_images, _pl, sub_dirs = _list(d, unlisted=unlisted)
            inner: list[Path] = []
            for sd in sub_dirs:  # a part's own disc folders belong to it ("CD1", or named by the merge)
                if DISC_DIR.match(sd.name) or sd.name in part_discs[d.name]:
                    s_audio, s_images, _spl, s_dirs = _list(sd, unlisted=unlisted)
                    if s_audio:
                        inner.append(sd)
                        sub_audio, sub_images = sub_audio + s_audio, sub_images + s_images
                        visit += s_dirs
                        continue
                visit.append(sd)
            if sub_audio:
                parts.append((d, sub_audio, sub_images, inner))
            continue
        if d.name in numbers:
            sub_audio, sub_images, _pl, sub_dirs = _list(d, unlisted=unlisted)
            if sub_audio:
                discs.append((d, sub_audio, sub_images))
                visit += sub_dirs  # a subfolder of a disc folder is never left out
                continue
        visit.append(d)
    below = False
    for d in visit:
        below = _walk(d, False, units, known, unlisted) or below
    if not audio and not discs and not parts:
        return below
    played = audio if top or parts else _one_format(folder, audio, known)
    if top or (not discs and not parts and _book_each(folder, played, below, known)):
        for p, st in audio:
            units.append(Unit(p, False, [(p, st)], _sidecars(p, images), exclusive=False, cue=_cue_of(p, cues)))
        return True
    unit = Unit(folder, True, list(played), list(images), list(playlists), exclusive=not below)
    unit.others = _left_out(audio, played)
    for d, sub_audio, sub_images in discs:
        played = _one_format(folder, sub_audio, known)
        unit.discs.append(d)
        unit.disc_numbers[d.name] = numbers[d.name]
        unit.tracks += played
        unit.others += _left_out(sub_audio, played)
        unit.images += sub_images
    if parts:
        parts.sort(key=lambda p: order[p[0].name])
        for d, sub_audio, sub_images, inner in parts:
            played = _one_format(folder, sub_audio, known)
            unit.parts.append(d)
            unit.discs += [d, *inner]
            unit.tracks += played
            unit.others += _left_out(sub_audio, played)
            unit.images += sub_images
        unit.part_titles = {p["dir"]: one_line(str(p.get("title") or "")) for p in spec["parts"]}
        unit.merged = {k: one_line(str(spec.get(k) or "")) for k in ("title", "author")}
    if len(unit.tracks) == 1:
        unit.cue = _cue_of(unit.tracks[0][0], cues) or (cues[0] if len(cues) == 1 else None)
    units.append(unit)
    return True


def _sidecars(track: Path, images: list[tuple[Path, os.stat_result]]) -> list[tuple[Path, os.stat_result]]:
    """The picture of a single-file audiobook is ``<file stem>.jpg``
    (any of ``IMAGE_EXTS``, any case) next to it, as Audiobookshelf and other players read it."""
    stem = track.stem.casefold()
    return [(p, st) for p, st in images if p.stem.casefold() == stem]


def _cue_of(track: Path, cues: list[tuple[Path, os.stat_result]]) -> tuple[Path, os.stat_result] | None:
    """"<track>.cue" or "<track>.mp3.cue" of a file."""
    names = {track.stem.casefold(), track.name.casefold()}
    return next((c for c in cues if c[0].stem.casefold() in names), None)


def discover(root: Path, known: Known | None = None, unlisted: set[str] | None = None,
             only: set[str] | None = None) -> list[Unit]:
    """Every audiobook under ``root``, path order. Loose audio files at the top are one book each. ``unlisted``: see
    ``_list``; ``only``: the top folders to look at (``scan_area``)."""
    units: list[Unit] = []
    if root.is_dir():
        _walk(root, True, units, known, unlisted, only)
    units.sort(key=lambda u: str(u.path))
    return units


def unit_at(path: Path, is_folder: bool, known: Known | None = None) -> Unit | None:
    """The audiobook at ``path`` as it is on disk now (listings + stat only), None when it is not there. The files of
    a row: ``unit_of``."""
    path = Path(path)
    if not is_folder:
        try:
            st = path.stat()
        except OSError:
            return None
        if not path.is_file():
            return None
        cues: list[tuple[Path, os.stat_result]] = []
        _audio, images, _playlists, _dirs = _list(path.parent, None, cues)
        return Unit(path, False, [(path, st)], _sidecars(path, images), exclusive=False, cue=_cue_of(path, cues))
    if not path.is_dir():
        return None
    units: list[Unit] = []
    _walk(path, False, units, known)
    return next((u for u in units if u.path == path and u.is_folder), None)


def unit_of(a: Audiobook) -> Unit | None:
    """The files of a row as they are on disk now, grouped as its scan groups them (with the app's rows: a move or a
    trash never takes the files of another audiobook, nor leaves a disc behind)."""
    db = object_session(a)
    return unit_at(Path(a.path), a.is_folder, Known(db) if db is not None else None)


def own_files(unit: Unit) -> list[Path]:
    """What belongs to the audiobook and nothing else: a single file; a folder unit's files directly in its folder
    and in its disc folders (cover, playlist, booklet, NFO included), never another audiobook's."""
    if not unit.is_folder:
        return [unit.path] + [p for p, _st in unit.images] + ([unit.cue[0]] if unit.cue else [])  # they go with it
    out: list[Path] = []
    for folder in [unit.path, *unit.discs]:
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    if entry.is_file(follow_symlinks=False):
                        out.append(Path(entry.path))
        except OSError as exc:
            log.warning("Cannot list %s: %s", folder, exc)
    return sorted(out)


def _playlist_texts(playlist: Path) -> list[str]:
    """The playlist read as UTF-8, or in each code page old players wrote."""
    try:
        raw = playlist.read_bytes()[:1_000_000]
    except OSError:
        return []
    out = []
    for page in ("utf-8-sig", "cp1250", "iso8859-2", "cp852", "latin-1"):
        try:
            out.append(raw.decode(page))
        except UnicodeDecodeError:
            continue
        if page == "utf-8-sig":
            break
    return out


def _playlist_rank(unit: Unit) -> dict[Path, int]:
    """Where the folder's own M3U puts each track (one playlist only: with several, nobody knows which). An entry is
    a path relative to the folder, or a full path of another computer whose file name only one track has."""
    if len(unit.playlists) != 1:
        return {}

    def norm(text: str) -> str:
        return unicodedata.normalize("NFC", text).lower()

    by_rel = {norm(unit.rel(p)): p for p, _ in unit.tracks}
    by_name: dict[str, list[Path]] = {}
    for p, _ in unit.tracks:
        by_name.setdefault(norm(p.name), []).append(p)
    best: dict[Path, int] = {}
    for text in _playlist_texts(unit.playlists[0]):
        rank: dict[Path, int] = {}
        for i, line in enumerate(text.splitlines()):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            for form in dict.fromkeys((line, unquote(line))):
                entry = re.sub(r"^(?:\./)+", "", norm(form.replace("\\", "/")))
                same_name = by_name.get(entry.rsplit("/", 1)[-1], [])
                track = by_rel.get(entry) or (same_name[0] if len(same_name) == 1 else None)
                if track is not None:
                    rank.setdefault(track, i)
                    break
        if len(rank) > len(best):  # the code page that names the most tracks
            best = rank
    return best


def _name_key(unit: Unit) -> Callable[[tuple[Path, os.stat_result]], tuple]:
    """The order the names give: disc by disc (by number, "CD 1" before "Disk 2"), in a disc the prologue first and
    the credits last, roman numbers as numbers, else the natural order. A file next to the discs goes before them, an
    epilogue after them."""
    from .filename_parser import natural_key

    stems = [p.stem for p, _ in unit.tracks]
    romans = dict(zip((p for p, _ in unit.tracks), audio_names.roman_numbers(stems) or ()))

    def key(track):
        path = track[0]
        rel = unit.rel(path)
        disc = rel.split("/", 1)[0] if "/" in rel else None
        side = audio_names.place(path.stem)
        number = unit.disc_numbers.get(disc) if disc else None
        order = (side, romans.get(path, 0))
        if disc in unit.disc_numbers:
            return (number is None, number or 0, *order, natural_key(path.name), natural_key(rel))
        after = side > 0 and bool(unit.disc_numbers)
        return (after, 0, *order, natural_key(rel), [])

    return key


def ordered_tracks(unit: Unit) -> list[tuple[Path, os.stat_result]]:
    from .filename_parser import natural_key

    if unit.parts:  # a merged audiobook: part by part in the user's order (its own playlist is not asked)
        rank = {d.name: i for i, d in enumerate(unit.parts)}

        def part_key(t):
            rel = unit.rel(t[0])
            head = rel.split("/", 1)[0] if "/" in rel else None
            return (rank.get(head, -1) if head is not None else -1, natural_key(rel))

        return sorted(unit.tracks, key=part_key)
    tracks = sorted(unit.tracks, key=_name_key(unit))
    rank = _playlist_rank(unit)
    # a playlist that leaves tracks out is an old one when the names count themselves, or when it knows under half
    if len(rank) < len(tracks) and (audio_names.numbered([p.stem for p, _ in tracks]) or 2 * len(rank) < len(tracks)):
        return tracks
    # stable: tracks the playlist does not name keep their order at the end
    return sorted(tracks, key=lambda t: (0, rank[t[0]]) if t[0] in rank else (1, 0))


def _cover_image(unit: Unit) -> tuple[Path, os.stat_result] | None:
    if not unit.images:
        return None
    name = clean_name(unit.path.name if unit.is_folder else unit.path.stem)
    return min(unit.images, key=lambda i: audio_names.cover_rank(i, COVER_STEMS, name))


def unit_stamp(unit: Unit) -> str:
    """What the files are now: names, sizes and dates of the tracks in order, the cover picture and the cue sheet (no
    file opened)."""
    h = hashlib.sha1()
    for p, st in ordered_tracks(unit):
        h.update(f"{unit.rel(p)}|{st.st_size}|{int(st.st_mtime)}\n".encode("utf-8", "surrogateescape"))
    if (cover := _cover_image(unit)) is not None:
        h.update(f"cover|{cover[0].name}|{cover[1].st_size}|{int(cover[1].st_mtime)}".encode("utf-8", "surrogateescape"))
    if unit.playlists:
        h.update(f"m3u|{len(unit.playlists)}".encode())
    if unit.cue is not None:
        path, st = unit.cue
        h.update(f"cue|{path.name}|{st.st_size}|{int(st.st_mtime)}".encode("utf-8", "surrogateescape"))
    return h.hexdigest()[:40]


# --- reading tags, durations, chapters, covers (only new or changed files) --------------------------------------

@dataclass
class TrackInfo:
    duration: float = 0.0
    title: str = ""
    album: str = ""
    artist: str = ""
    album_artist: str = ""
    narrator: str = ""
    year: int | None = None
    comment: str = ""
    picture: bytes | None = None
    chapters: list[tuple[float, str]] = field(default_factory=list)
    disc: int | None = None
    number: int | None = None  # the track number


_CONTROL = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]+")


def one_line(text: str | None) -> str:
    """Text on one line: control characters (CR, LF, tab, ...) become a space (tags, names, playlist lines). A run of
    any blanks (no-break, ideographic, ...) becomes one too: the patterns that read a name are slow on a long one."""
    return re.sub(r"\s{2,}", " ", _CONTROL.sub(" ", text or "")).strip()


def _first(tags, *keys) -> str:
    if tags is None:
        return ""
    for key in keys:
        try:
            value = tags.get(key)
        except (KeyError, ValueError, TypeError):
            value = None
        if value is None:
            continue
        if hasattr(value, "text"):  # an ID3 frame
            value = value.text
        if isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        text = str(value).strip() if key in ("COMM::eng", "COMM::pol", "COMM::XXX", "desc", "\xa9cmt", "description",
                                             "comment") else one_line(str(value))
        if text:
            return text
    return ""


def _count(text: str) -> int | None:
    """The number of a "3" or "3/12" tag."""
    m = re.match(r"\s*0*(\d{1,4})(?!\d)", text)
    return int(m[1]) or None if m else None


def _pair(tags, key: str) -> int | None:
    """The number of an MP4 "(3, 12)" tag."""
    value = tags.get(key) if tags is not None else None
    try:
        return int(value[0][0]) or None if value else None
    except (TypeError, ValueError, IndexError):
        return None


def read_track(path: Path, *, want_picture: bool = False) -> TrackInfo:
    """Tags and duration of one audio file (mutagen, pure Python). An unreadable file gives an empty TrackInfo."""
    import mutagen

    info = TrackInfo()
    try:
        audio = mutagen.File(str(path))
    except Exception as exc:  # noqa: BLE001 - a damaged or unknown file: no tags, no duration
        log.info("Cannot read the tags of %s: %s", path, exc)
        return info
    iostats.record("file_read")
    if audio is None:
        return info
    info.duration = float(getattr(getattr(audio, "info", None), "length", 0.0) or 0.0)
    tags = audio.tags
    kind = type(audio).__name__
    if kind in ("MP3", "EasyMP3") or ext_of(path) == ".mp3" or hasattr(tags, "getall"):
        info.title = _first(tags, "TIT2")
        info.album = _first(tags, "TALB")
        info.artist = _first(tags, "TPE1")
        info.album_artist = _first(tags, "TPE2")
        info.narrator = _first(tags, "TXXX:NARRATOR", "TXXX:Narrator", "TXXX:narrator", "TCOM")
        info.comment = _first(tags, "COMM::eng", "COMM::pol", "COMM::XXX")
        info.disc, info.number = _count(_first(tags, "TPOS")), _count(_first(tags, "TRCK"))
        year = _first(tags, "TDRC", "TYER")
        if want_picture and hasattr(tags, "getall"):
            pics = tags.getall("APIC")
            if pics:
                front = [p for p in pics if getattr(p, "type", 0) == 3]
                info.picture = (front or pics)[0].data
    elif kind in ("MP4", "EasyMP4"):
        info.title = _first(tags, "\xa9nam")
        info.album = _first(tags, "\xa9alb")
        info.artist = _first(tags, "\xa9ART")
        info.album_artist = _first(tags, "aART")
        info.narrator = _first(tags, "\xa9nrt", "----:com.apple.iTunes:NARRATOR", "\xa9wrt")
        info.comment = _first(tags, "desc", "\xa9cmt")
        info.disc, info.number = _pair(tags, "disk"), _pair(tags, "trkn")
        year = _first(tags, "\xa9day")
        if want_picture and tags is not None and tags.get("covr"):
            info.picture = bytes(tags["covr"][0])
        try:
            info.chapters = [(float(c.start), str(c.title or "")) for c in (audio.chapters or [])]
        except Exception:  # noqa: BLE001 - chapters are a bonus
            info.chapters = []
    else:  # Vorbis comments (OGG, Opus, FLAC)
        info.title = _first(tags, "title")
        info.album = _first(tags, "album")
        info.artist = _first(tags, "artist")
        info.album_artist = _first(tags, "albumartist", "album artist")
        info.narrator = _first(tags, "narrator", "performer", "composer")
        info.comment = _first(tags, "description", "comment")
        info.disc, info.number = _count(_first(tags, "discnumber")), _count(_first(tags, "tracknumber"))
        year = _first(tags, "date", "year")
        if want_picture:
            pictures = list(getattr(audio, "pictures", None) or [])
            if not pictures and tags is not None:
                for b64 in tags.get("metadata_block_picture", []) or []:
                    try:
                        from mutagen.flac import Picture

                        pictures.append(Picture(base64.b64decode(b64)))
                    except Exception:  # noqa: BLE001
                        continue
            if pictures:
                info.picture = pictures[0].data
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", year or "")
    info.year = int(m.group(1)) if m else None
    return info


clean_name = audio_names.clean  # a folder or file name as a title
plausible_author = audio_names.is_person  # a tag that can name a person
_YEAR = r"(?:1[5-9]|20)\d\d"
_UP = "A-ZĄĆĘŁŃÓŚŹŻ"
# "Title ({Author}) [2023]"; "Title (Author Name) [2023]" (a person's name followed by a year)
_BRACE_AUTHOR = re.compile(r"\(\s*\{([^{}()]+)\}\s*\)")
_PAREN_AUTHOR = re.compile(rf"\(\s*([{_UP}][\w'.-]+(?:\s+[{_UP}][\w'.-]+){{1,3}})\s*\)(?=\s*\[{_YEAR}\])")
# "Title {Name}": the reader, as other audiobook servers write it (the author when nothing else names one)
_BRACE_NAME = re.compile(r"\{([^{}()]+)\}")
_NAME_YEAR = re.compile(rf"[\[(]\s*({_YEAR})\s*[\])]")
_LEAD_YEAR = re.compile(rf"^\s*({_YEAR})\s+[-–]\s+(?=\S)")  # "1994 - Title"
_VOLUME_WORD = r"(?i:tom|part|cz[eę][sś][cć]|vol\.?|volume|book|ksi[eę]ga)"
_VOLUME_START = re.compile(rf"^{_VOLUME_WORD}\s*(?:\d+|[IVX]{{1,5}})\b")
_VOLUME_YEAR = re.compile(rf"^({_VOLUME_WORD}\s*\d+(?:\.\d+)?)\s*[-–.]\s*({_YEAR})\s*[-–]\s*")  # "Vol 1 - 1994 - Title"
_ONLY_NUMBER = re.compile(rf"^(?:\d{{1,4}}|{_VOLUME_WORD}\s*\d+)$")
_LEAD_NUMBER = re.compile(r"^\d{1,3}\s*[-–.]\s+(?=\S)")
_LONG_DASH = re.compile(r"\s+[–—]\s+")
_TITLE_BY = re.compile(r"^(?P<title>.+?)\s+by\s+(?P<author>[^\W\d_][\w.'’-]*(?:\s+[^\W\d_][\w.'’-]*){1,3})$")
_HONORIFIC = re.compile(r"^(?:dr|prof|ks|sir|mr|mrs|ms)\.?\s+", re.I)


def narrator_in(text: str) -> str:
    return audio_names.narrator(text)[0]


@dataclass
class Hints:
    author: str = ""
    title: str = ""
    narrator: str = ""
    year: int | None = None
    explicit_author: bool = False  # "({Author})" in the name: stronger than the tags


def _names_person(text: str | None, people: Collection[str]) -> bool:
    """A name of a person: an author the library knows (``people``: author keys), or the shape of a name with a
    common given name."""
    from .audiobook_covers import likely_person
    from .authors import author_key
    from .books import looks_like_name

    text = _HONORIFIC.sub("", (text or "").strip())
    return bool(text) and (author_key(text) in people or (likely_person(text, people) and looks_like_name(text)))


def _take(rx: re.Pattern, text: str) -> tuple[re.Match | None, str]:
    """(the match, the text without it)."""
    m = rx.search(text)
    return m, f"{text[:m.start()]} {text[m.end():]}" if m else text


def _layout(root: Path, unit: Unit, people: Collection[str], tag_author: str) -> list[str]:
    """The names between ``root`` and the audiobook, its own last (a single file: without the type)."""
    from .authors import author_key
    from .dump_search import fold

    try:
        rel = unit.path.relative_to(root)
    except ValueError:
        rel = Path(unit.path.name)
    parts = list(rel.parts)
    if parts and parts[0].lower() in DUMP_FOLDERS and root.name.lower() not in DUMP_FOLDERS:
        parts = parts[1:]
    parts = [p for p in parts[:-1] if not audio_names.is_shelf(p)] + parts[-1:]
    if not unit.is_folder and parts:
        last = Path(parts[-1]).stem
        parts = parts[:-1]
        # "<Author>/<Title>/<Title>.m4b": the folder names the book, the file repeats it
        if parts and len(parts) >= 2 and clean_name(parts[-1]).lower() == clean_name(last).lower():
            parts = parts[:-1]
        return [*parts, last]
    if len(parts) == 1 and len(unit.tracks) == 1 and " - " not in parts[0]:
        # "<Author>/<Title>.m4b", the only book of an author: the folder is the author, the file the title
        folder, stem = clean_name(parts[0]), clean_name(unit.tracks[0][0].stem)
        if audio_names.is_title(stem) and fold(stem) != fold(folder) and not audio_names.is_piece(stem) \
                and (_names_person(folder, people) or (tag_author and author_key(tag_author) == author_key(folder))):
            return [parts[0], unit.tracks[0][0].stem]
    return parts


def _author_and_title(name: str, people: Collection[str], tag_author: str) -> tuple[str, str]:
    """(author, title) of a name without an author's folder above: "Author - Title", "Title by Author", "Title -
    Author" when only the right side is a person, or is the author of the tags. A long dash also joins a title and its
    subtitle: it needs a person at one side."""
    from .authors import author_key

    sides = [x.strip() for x in name.split(" - ")]
    m = _TITLE_BY.match(name)
    if m and _names_person(m["author"], people) and not _names_person(sides[0], people):
        return m["author"], m["title"]
    if len(sides) < 2 and (m := _LONG_DASH.search(name)):
        left, right = name[:m.start()].strip(), name[m.end():].strip()
        named = [(a, t) for a, t in ((left, right), (right, left))
                 if _names_person(a, people) or tag_author and author_key(a) == author_key(tag_author)]
        return named[0] if named else ("", name)
    if len(sides) < 2 or _ONLY_NUMBER.match(sides[0]):  # "03 - Title"
        return "", name
    left, right = (sides[0], " - ".join(sides[1:])), (sides[-1], " - ".join(sides[:-1]))
    if tag_author:
        for author, title in (left, right):
            if author_key(author) == author_key(tag_author):
                return author, title
    return right if _names_person(right[0], people) and not _names_person(left[0], people) else left


def _hints(root: Path, unit: Unit, people: Collection[str] = frozenset(), tag_author: str = "") -> Hints:
    """What the folder and file names say. ``people``: the author keys the library knows; ``tag_author``: the author
    the tags name (it tells which side of "A - B" and which folder is the author)."""
    from .authors import author_key

    parts = _layout(root, unit, people, tag_author)
    if not parts:
        return Hints()
    out = Hints()
    raw = parts[-1]
    above = [clean_name(p) for p in parts[:-1]]
    for rx in (_BRACE_AUTHOR, _PAREN_AUTHOR):
        if not out.author:
            m, raw = _take(rx, raw)
            if m:
                out.author, out.explicit_author = m.group(1).strip(), True
    m, rest = _take(_BRACE_NAME, raw)
    if m:
        name, raw = m.group(1).strip(), rest
        other_author = above or " - " in rest or (tag_author and author_key(tag_author) != author_key(name))
        if out.author or (other_author and author_key(name) not in people):
            out.narrator = name
        else:
            out.author, out.explicit_author = name, True
    m, rest = _take(_NAME_YEAR, raw)
    if m:
        raw = re.sub(r"^\s*[-–]\s+", "", rest)
    elif m := _LEAD_YEAR.match(raw):
        raw = raw[m.end():]
    if m:
        out.year = int(m.group(1))
    if m := _VOLUME_YEAR.match(raw):
        out.year, raw = out.year or int(m.group(2)), f"{m.group(1)} - {raw[m.end():]}"
    out.narrator = out.narrator or narrator_in(raw)
    title = clean_name(raw)
    if not out.author and above:  # the library's layout: <Author>/[<Series>/]<Title>
        # "Crime/<Author>/<Title>": the folder the tags name, else the person when the top one is none
        out.author = next((p for p in above[1:] if tag_author and author_key(p) == author_key(tag_author)), "") or (
            "" if _names_person(above[0], people) else next((p for p in above[1:] if _names_person(p, people)), "")
        ) or above[0]
        if len(above) >= 2 and _VOLUME_START.match(title):  # "<Author>/Harbour Tales/Tom 1 - Winter Ferry"
            title = f"{above[-1]} - {title}"
        elif len(above) >= 2:  # "<Author>/<Series>/01 - Title"
            title = _LEAD_NUMBER.sub("", title)
        left, _dash, right = (x.strip() for x in title.partition(" - "))  # "<Author>/<Author> - <Title>"
        if right and author_key(out.author) in (author_key(left), author_key(right)):
            other = right if author_key(left) == author_key(out.author) else left
            # "Harbour Tales/Harbour Tales - Tom 1 - Winter Ferry": the folder above is the series
            if _names_person(out.author, people) or not _VOLUME_START.match(other):
                title = other
    if out.author == UNKNOWN_AUTHOR:  # the folder an accept made for "no author"
        out.author = ""
    if not out.author:
        out.author, title = _author_and_title(title, people, tag_author)
    if not out.year and (m := _LEAD_YEAR.match(title)):  # "Author - 1994 - Title"
        out.year, title = int(m.group(1)), title[m.end():]
    out.title = title
    return out


def path_hints(root: Path, unit: Unit) -> tuple[str, str, str]:
    """(author, title, narrator) from the layout: "<Author>/<Title>", a name "Author - Title" or "Title ({Author})"."""
    h = _hints(root, unit)
    return h.author, h.title, h.narrator


@dataclass
class ReadResult:
    tracks: list[dict]
    tags: TrackInfo
    cover: bytes | None
    cover_source: str
    chapters: list[dict]


def _same_file(track: AudioTrack | None, st: os.stat_result | None) -> bool:
    """The file is the one read before (size and date)."""
    return track is not None and st is not None and track.size == st.st_size and abs(track.mtime - st.st_mtime) < 1


def _in_tag_order(unit: Unit, read: list[tuple]) -> list[tuple]:
    """Tracks whose names do not count, in the order of their disc and track tags when every one has its own."""
    keys = [(info.disc or 0, info.number) for _p, _st, _prev, info in read]
    if any(number is None for _disc, number in keys) or len(set(keys)) < len(keys):
        return read
    return [entry for _key, entry in sorted(zip(keys, read), key=lambda x: x[0])]


def read_unit(unit: Unit, old: dict[str, AudioTrack]) -> ReadResult:
    """Tracks in order with durations and titles: a track whose size and date match ``old`` (by relative path) is
    not opened again and keeps its title. Tags and the embedded picture come from the first track. All of them are
    opened when the order needs their track numbers (few names with a number, no playlist) or they are M4B files (each
    may have chapters). Tag texts in a wrong code page are put right, one audiobook at a time (``code_pages``)."""
    cover_pic = _cover_image(unit)
    ordered = ordered_tracks(unit)
    by_tags = len(ordered) > 1 and not unit.parts and not _playlist_rank(unit) \
        and 2 * sum(bool(re.search(r"\d", p.stem)) for p, _ in ordered) < len(ordered)
    chaptered = len(ordered) > 1 and not unit.parts and all(ext_of(p) in SINGLE_FILE_EXTS for p, _ in ordered)
    read: list[tuple[Path, os.stat_result, AudioTrack | None, TrackInfo | None]] = []
    for i, (p, st) in enumerate(ordered):
        prev = old.get(unit.rel(p))
        prev = prev if _same_file(prev, st) else None
        info = read_track(p, want_picture=(i == 0 and cover_pic is None)) \
            if i == 0 or prev is None or by_tags or chaptered else None
        read.append((p, st, prev, info))
    picture = read[0][3].picture if read else None
    if by_tags:
        read = _in_tag_order(unit, read)
    _repair_texts(read)
    tracks = [{"idx": i, "rel_path": unit.rel(p),
               "title": one_line(prev.title if prev is not None else info.title) or one_line(p.stem),
               "duration_s": prev.duration_s if info is None else info.duration, "size": st.st_size,
               "mtime": st.st_mtime} for i, (p, st, prev, info) in enumerate(read)]
    tags = (read[0][3] if read else None) or TrackInfo()
    cover, source = None, "placeholder"
    if cover_pic is not None:
        try:
            cover, source = cover_pic[0].read_bytes(), "folder"
            iostats.record("file_read")
        except OSError:
            cover = None
    if cover is None and picture:
        cover, source = picture, "embedded"
    chapters: list[dict] = []
    if len(tracks) == 1:
        for start, title in tags.chapters or cue_chapters(unit.cue, tags.duration):
            chapters.append({"title": title, "start": start, "track": 0, "offset": start})
    elif chaptered and any(len(info.chapters) > 1 for _p, _st, _prev, info in read):
        begin = 0.0
        for i, (_p, _st, _prev, info) in enumerate(read):
            for start, title in info.chapters if len(info.chapters) > 1 else [(0.0, tracks[i]["title"])]:
                chapters.append({"title": title, "start": begin + start, "track": i, "offset": start})
            begin += info.duration
    return ReadResult(tracks, tags, cover, source, chapters)


_TEXT_TAGS = ("title", "album", "artist", "album_artist", "narrator", "comment")


def _repair_texts(read: list[tuple]) -> None:
    """The tag texts of one audiobook read in the right code page. The stored titles of tracks not opened again are
    evidence too; they themselves stay as they are (Admin -> Tools -> Corrections offers them)."""
    infos = [info for _p, _st, _prev, info in read if info is not None]
    texts = [getattr(info, name) for info in infos for name in _TEXT_TAGS]
    texts += [title for info in infos for _start, title in info.chapters]
    good = iter(code_pages.repair(texts + [prev.title for _p, _st, prev, _info in read if prev is not None]))
    for info in infos:
        for name in _TEXT_TAGS:
            setattr(info, name, next(good))
    for info in infos:
        info.chapters = [(start, next(good)) for start, _title in info.chapters]


_CUE_TRACK = re.compile(r"\s*TRACK\s+\d+", re.I)
_CUE_TITLE = re.compile(r'\s*TITLE\s+"?(.*?)"?\s*$', re.I)
_CUE_START = re.compile(r"\s*INDEX\s+01\s+(\d{1,4}):(\d\d):(\d\d)", re.I)  # minutes:seconds:frames (75 a second)


def cue_chapters(cue: tuple[Path, os.stat_result] | None, duration: float) -> list[tuple[float, str]]:
    """(start in seconds, title) of the chapters of a cue sheet; none when it has under two, they do not ascend or
    they do not fit the file's length (the sheet of another recording)."""
    if cue is None:
        return []
    try:
        raw = cue[0].read_bytes()[:1_000_000]
        iostats.record("file_read")
    except OSError:
        return []
    text = ""
    for page in ("utf-8-sig", "cp1250", "latin-1"):
        try:
            text = raw.decode(page)
            break
        except UnicodeDecodeError:
            continue
    out: list[tuple[float, str]] = []
    title: str | None = None  # None before the first TRACK: the lines above it name the whole recording
    for line in text.splitlines():
        if _CUE_TRACK.match(line):
            title = ""
        elif title is not None and (m := _CUE_TITLE.match(line)):
            title = one_line(m[1])
        elif title is not None and (m := _CUE_START.match(line)):
            minutes, seconds, frames = map(int, m.groups())
            out.append((minutes * 60 + seconds + frames / 75, title or f"{len(out) + 1}"))
    starts = [start for start, _title in out]
    if len(out) < 2 or any(b <= a for a, b in zip(starts, starts[1:])) or starts[-1] >= duration:
        return []
    return out


def locked(a: Audiobook) -> set[str]:
    try:
        return set(json.loads(a.locked_fields_json or "[]"))
    except ValueError:
        return set()


def lock(a: Audiobook, fields: Iterable[str]) -> None:
    a.locked_fields_json = json.dumps(sorted(locked(a) | set(fields)))


_LINK = re.compile(r"(?:https?://|www\.)\S|[^\s/]+\.(?:com|org|net|info|io)(?:/|\W*$)", re.I)
_SENTENCE_END = re.compile(r"[^\W_][\"'”)]*[.!?…](?:\s|$)")
MIN_WORDS = 6  # without a full stop fewer words are a ripper's signature, a shop's name, "full cast": no description


def real_description(text: str | None) -> bool:
    """A tag's comment is a description of the book: it says something beside web addresses (a release's or a shop's
    link, "https://librivox.org/..." alone), it is a sentence, and not only the note who reads."""
    rest = " ".join(w for w in (text or "").split() if not _LINK.match(w.lstrip("([<\"'")))
    if not re.search(r"[^\W_]", rest) or audio_names.narrator_in_comment(rest):
        return False
    return len(rest.split(" ", MIN_WORDS)) >= MIN_WORDS or bool(_SENTENCE_END.search(rest))


def _tag_author(tags: TrackInfo, h: Hints, people: Collection[str]) -> str:
    """The author the tags name: the album artist or the artist. When they differ (one is often the publisher or the
    reader): the one the folder names, else the person, else the one that is no company."""
    from .authors import author_key
    from .dump_search import fold

    names = [n for n in (tags.album_artist, tags.artist)
             if plausible_author(n) and fold(n) != fold(tags.album) and not narrator_in(n)]
    if len({author_key(n) for n in names}) < 2:
        return names[0] if names else ""
    same = next((n for n in names if h.author and author_key(n) == author_key(h.author)), None)
    person = next((n for n in names if any(_names_person(p, people) for p in re.split(r"\s*[,;&/]\s*", n))), None)
    return same or person or next((n for n in names if not audio_names.is_company(n)), names[0])


def _names_from(unit: Unit, root: Path, tags: TrackInfo, people: Collection[str], *, tags_first: bool) -> dict:
    """Title, author, narrator, year and description of an audiobook from its tags and names (``apply_read``)."""
    from .authors import author_key
    from .dump_search import fold

    album = tags.album if audio_names.is_title(tags.album) else ""
    h = _hints(root, unit, people)
    t_author = _tag_author(tags, h, people)
    if t_author:
        h = _hints(root, unit, people, t_author)
    t_title = audio_names.without_disc(clean_name(album)) if album else ""
    if not t_title and not unit.is_folder and audio_names.is_title(tags.title):
        t_title = clean_name(tags.title)
    if tags_first:
        title, author = t_title or h.title, t_author or h.author
        if t_author and _names_person(h.author, people) and not _names_person(t_author, people):
            author = h.author  # the tags name a company, the folder a person
    else:
        title, author = h.title or t_title, h.author or t_author
        if t_title and t_author and author_key(h.title) == author_key(t_author):
            title, author = t_title, t_author  # an author's folder holding one book: its name is no title
        elif t_title and not h.author and " " not in unit.path.name and re.search(r"[_\d]", unit.path.name):
            title = t_title  # "winterferry_1001": a download's identifier
    if h.explicit_author:
        author = h.author
    if unit.merged:  # a merged audiobook: the names the user gave it (a row made again by a scan gets them too)
        title, author = unit.merged.get("title") or title, unit.merged.get("author") or author
    # the same words: the folder's spelling ("Potęga ogrodów" over a tag "Potega ogrodow")
    if h.title and fold(title) == fold(h.title):
        title = h.title
    if h.author and fold(author) == fold(h.author):
        author = h.author
    reader = (tags.narrator if plausible_author(tags.narrator) else "") or h.narrator or narrator_in(album) \
        or audio_names.narrator_in_comment(tags.comment)
    return {"title": one_line(title) or one_line(unit.path.stem), "author": one_line(author) or None,
            "narrator": one_line(reader) or None, "year": tags.year or h.year,
            "description": tags.comment if real_description(tags.comment) else None}


def apply_read(a: Audiobook, unit: Unit, root: Path, result: ReadResult, *, dump: bool,
               tags_first: bool | None = None, people: Collection[str] = frozenset(), keep_names: bool = False) -> None:
    """Writes what was read into the row; fields the user typed stay. Library: the folder layout first (it is the
    user's Author/Title), tags fill what it lacks. Dump and in-place libraries (``tags_first``): tags first (a
    download's folder name is often noise; an in-place tree is not laid out by the app). ``people``: the author keys
    the library knows (``audiobook_covers.known_people``). ``keep_names``: only the tracks, chapters and the cover;
    the names come from files that did not change, so the row keeps what an earlier version made of them."""
    if not keep_names:
        keep = locked(a)
        names = _names_from(unit, root, result.tags, people, tags_first=dump if tags_first is None else tags_first)
        if a.id is not None and not dump and a.description:
            names["description"] = result.tags.comment or None  # a row read before keeps showing what its tags say
        for name, value in names.items():
            if name not in keep:
                setattr(a, name, value)
    a.tracks[:] = []
    for t in result.tracks:
        a.tracks.append(AudioTrack(**t))
    a.track_count = len(result.tracks)
    a.duration_s = sum(t["duration_s"] for t in result.tracks)
    a.total_size = sum(t["size"] for t in result.tracks)
    chapters = result.chapters
    a.parts_json = json.dumps([{"dir": d.name, "title": unit.part_titles.get(d.name) or clean_name(d.name)}
                               for d in unit.parts], ensure_ascii=False) if unit.parts else None
    if unit.parts:
        chapters = part_chapters(unit, result.tracks)
    if not chapters and len(result.tracks) > 1:
        start = 0.0
        for t in result.tracks:
            chapters.append({"title": t["title"], "start": start, "track": t["idx"], "offset": 0.0})
            start += t["duration_s"]
    a.chapters_json = json.dumps(chapters, ensure_ascii=False)
    a.cover_source = result.cover_source
    a.is_folder = unit.is_folder
    a.error = None if result.tracks and a.duration_s > 0 else "No playable audio found"
    a.skipped_json = "[]"
    a.updated_at = utcnow()


def part_chapters(unit: Unit, tracks: list[dict]) -> list[dict]:
    """One chapter per part of a merged audiobook (at its first track), titled as the merge named it."""
    out, start, seen = [], 0.0, set()
    for t in tracks:
        head = t["rel_path"].split("/", 1)[0] if "/" in t["rel_path"] else ""
        if head not in seen:
            seen.add(head)
            title = unit.part_titles.get(head) or clean_name(head) if head else t["title"]
            out.append({"title": title, "start": start, "track": t["idx"], "offset": 0.0})
        start += t["duration_s"]
    return out


# --- covers (thumbnails folder) -------------------------------------------------------------------------------

def cover_file(audiobook_id: int) -> Path:
    from .pages import _cache_root

    return _cache_root("audiobook-covers") / f"{audiobook_id}.webp"


def cover_url(a: Audiobook) -> str:
    return f"/api/audiobooks/{a.id}/cover?v={(a.stamp or '0')[:12]}"


def extra_cover(a: Audiobook, reading: bool = False) -> Path | None:
    """An in-place audiobook's cover found online: kept in the data folder (never next to the files). None for a
    managed library (the picture is written beside the audiobook). ``reading``: also the data folder's picture of a
    library switched back to managed, while it is there."""
    if a.id is None:
        return None
    from ..config import get_config

    path = get_config().data_dir / "extras" / f"audiobook-{a.id}" / "cover.jpg"
    lib = getattr(a, "library", None)
    if lib is not None and getattr(lib, "in_place", False):
        return path
    return path if reading and path.is_file() else None


def store_cover(a: Audiobook, data: bytes | None) -> None:
    from . import atomic, images
    from .books import placeholder_cover

    if not data and (extra := extra_cover(a, reading=True)) is not None and extra.is_file():
        try:  # an in-place audiobook without a picture of its own: the cover found online (data folder)
            data = extra.read_bytes()
            a.cover_source = "folder"
        except OSError:
            data = None
    thumb = None
    if data:
        try:
            thumb = images.thumbnail(data, 480, quality=82)
        except Exception as exc:  # noqa: BLE001 - a broken picture: the placeholder instead
            log.info("Audiobook %s: cover picture unreadable (%s)", a.path, exc)
            a.cover_source = "placeholder"
    if thumb is None:
        thumb = images.thumbnail(placeholder_cover(a.title or "?", a.author), 480, quality=82)
    try:
        atomic.write_bytes(cover_file(a.id), thumb)
    except OSError as exc:
        log.warning("Audiobook %s: cover not stored: %s", a.id, exc)


def refresh_cover(a: Audiobook, unit: Unit, stamp_before: str | None = None) -> None:
    """The cover again after the app added or removed a picture next to the audiobook (a cover found
    online): the folder's picture, else the first track's embedded one, else the placeholder; stored like a scan
    stores it. The row's stamp follows the picture only when it was the files' stamp before (``stamp_before``), so
    a change the scan has not read yet still shows to the next scan. The caller commits."""
    data, source = None, "placeholder"
    if (pic := _cover_image(unit)) is not None:
        try:
            data, source = pic[0].read_bytes(), "folder"
            iostats.record("file_read")
        except OSError:
            data = None
    if data is None and unit.tracks:
        first = ordered_tracks(unit)[0][0]
        picture = read_track(first, want_picture=True).picture
        if picture:
            data, source = picture, "embedded"
    if stamp_before is not None and a.stamp == stamp_before:
        a.stamp = unit_stamp(unit)
    a.cover_source = source
    store_cover(a, data)
    a.updated_at = utcnow()


# --- scanning ----------------------------------------------------------------------------------------------------

def _rows_of(db: Session, library: Library) -> dict[str, Audiobook]:
    """Every audiobook of the library that is not in the trash, wherever its path points: a library whose path
    changed (or a renamed Dump/Audiobooks) must see its old rows, mark them missing and re-attach them."""
    rows = db.scalars(select(Audiobook).where(Audiobook.library_id == library.id, Audiobook.trashed.is_(False)))
    return {a.path: a for a in rows}


def _copying(unit: Unit, now: float) -> list[tuple[Path, os.stat_result]]:
    """The files of an audiobook that are still being copied."""
    from .scanner import still_being_written

    return [(p, st) for p, st in unit.tracks + unit.others if still_being_written(st, now, empty=False)]


def _remap_progress(db: Session, a: Audiobook, old_order: list[str]) -> None:
    """Listening positions follow their track (by relative path) when a rescan changed the order; a track
    that is gone hands over to the next one that is still there, from its start."""
    from ..models import AudioProgress

    new_index = {t.rel_path: t.idx for t in a.tracks}
    if not old_order or [t.rel_path for t in a.tracks] == old_order:
        return
    for p in db.scalars(select(AudioProgress).where(AudioProgress.audiobook_id == a.id)):
        if p.track >= len(old_order):
            continue
        rel = old_order[p.track]
        if rel in new_index:
            p.track = new_index[rel]
            continue
        after = [new_index[r] for r in old_order[p.track + 1:] if r in new_index]
        before = [new_index[r] for r in old_order[:p.track] if r in new_index]
        if after or before:
            p.track, p.position = (after[0] if after else before[-1]), 0.0


def scan_root(db: Session, library: Library, *args, **kwargs) -> dict:
    """``_scan_root`` under the folder rules of the library (an in-place library's own "My notes" folders are
    content: ``scanner.walk_rules``)."""
    from .scanner import walk_rules

    with walk_rules(library):
        return _scan_root(db, library, *args, **kwargs)

def _scan_root(db: Session, library: Library, root: Path, *, progress: Callable[[str], None] | None = None,
              force: bool = False, roots: list[Path] | None = None, only: set[str] | None = None) -> dict:
    """New, changed and gone audiobooks under ``root`` (an audiobook library, or Dump/Audiobooks; ``roots``: every
    audiobook folder of the Dump; ``only``: just these top folders of a library, ``scan_area``). One commit per
    audiobook; files still being copied wait for ``scanner.copies_done``."""
    from .scanner import note_copying

    roots = list(roots or [root])
    stats = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    if not any(r.is_dir() for r in roots):
        stats["skipped"] = True
        return stats
    dump = library.is_dump
    known = _rows_of(db, library)
    from .hidden_media import hidden_paths

    hidden = hidden_paths(db, Audiobook, library.id)  # in-place libraries: hidden audiobooks stay hidden
    rows = Known(db)
    unlisted: set[str] = set()  # folders and files that could not be looked at: unknown is not gone

    def find_units() -> list[Unit]:
        return sorted((u for r in roots if r.is_dir() for u in discover(r, rows, unlisted, only)
                       if str(u.path) not in hidden), key=lambda u: str(u.path))

    units = find_units()
    live = [a for a in known.values() if not a.missing]
    away = library_disk.away(db, library)
    if away or (not units and len(live) > 3):  # an empty mount point must not mark every audiobook missing
        if only is not None and not away:
            return _scan_root(db, library, root, progress=progress, force=force)
        log.warning("Audiobooks in %s look unmounted (nothing found, %d known): skipped", root, len(live))
        stats["skipped"] = True
        return stats
    known = scan_area.rows_in(known, root, only, {str(u.path) for u in units})
    unseen = {path for path, a in known.items()
              if out_of_sight.hides(unlisted, path, (t.rel_path for t in a.tracks))} if unlisted else set()
    if unlisted:
        stats["errors"] += len(unlisted)
        log.warning("Audiobooks in %s: %d folder(s) or file(s) could not be read, the audiobooks there stay as they "
                    "are: %s", root, len(unlisted), ", ".join(sorted(unlisted)[:5]))
    found = {str(u.path) for u in units}
    gone = [a for path, a in known.items() if path not in found and not a.missing and path not in unseen]
    for a in gone:
        a.missing = True
        stats["missing"] += 1
    db.commit()
    changed: list[int] = []
    now = time.time()
    ready = [u for u in units if not _copying(u, now)]
    moves = moved(db, library, ready, rows, roots, {a.id for a in gone})
    if moves:
        at = {str(u.path): u for u in units}
        if not all(m.grouped(at.get(str(m.path))) for m in moves):  # its files are grouped as the row holds them
            for m in moves:
                rows.hold(m.path, m.tracks)
            units = find_units()
            at = {str(u.path): u for u in units}
        moves = [m for m in moves if m.grouped(at.get(str(m.path)))]
    for m in moves:  # moved or renamed outside the app: the row keeps its id, progress and links
        log.info("Audiobook re-attached: %s -> %s", m.row.path, m.path)
        known.pop(m.row.path, None)
        m.row.path, m.row.library_id, m.row.missing, m.row.is_folder = str(m.path), library.id, False, m.is_folder
        known[m.row.path] = m.row
    db.commit()
    moved_ids = {m.row.id for m in moves}
    root_of = {str(u.path): r for r in roots for u in units if u.path == r or _inside(u.path, r)}
    people: Collection[str] | None = None  # the authors the library knows, read once when something is new
    for i, unit in enumerate(units, 1):
        stats["seen"] += 1
        busy = _copying(unit, now)
        if busy:
            for p, st in busy:
                note_copying(p, st)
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
            log.warning("Audiobook %s skipped: %s", unit.path, exc)
            stats["errors"] += 1
            continue
        skipped = split_empty(unit)
        if row is not None and row.stamp == stamp and not row.missing and not force:
            if row.id in moved_ids:
                changed.append(row.id)
            continue
        if progress:
            progress(f"{library.name}: {unit.path.name} ({i}/{len(units)})")
        try:
            old = {t.rel_path: t for t in row.tracks} if row is not None else {}
            old_order = [t.rel_path for t in row.tracks] if row is not None else []
            if people is None:
                from .audiobook_covers import known_people

                people = known_people(db)
            # the file the names came from did not change: they stay, whatever today's rules would make of it
            source = next((st for p, st in unit.tracks if old_order and unit.rel(p) == old_order[0]), None)
            keep_names = not force and bool(old_order) and _same_file(old[old_order[0]], source)
            db.commit()  # nothing open while the files are read
            result = read_unit(unit, old)
            if row is None:
                row = Audiobook(path=str(unit.path), library_id=library.id, added_at=utcnow())
                db.add(row)
            row.library_id, row.missing, row.stamp = library.id, False, stamp
            apply_read(row, unit, root_of.get(str(unit.path), root), result, dump=dump,
                       tags_first=dump or library.in_place, people=people, keep_names=keep_names)
            row.skipped_json = json.dumps(skipped, ensure_ascii=False)
            db.flush()
            _remap_progress(db, row, old_order)
            store_cover(row, result.cover)
            db.commit()
            changed.append(row.id)
            stats["new_or_changed"] += 1
            if row.error:
                stats["errors"] += 1
        except Exception as exc:  # noqa: BLE001 - one broken audiobook never stops the scan
            db.rollback()
            log.warning("Audiobook %s skipped: %s", unit.path, exc)
            stats["errors"] += 1
    stats["changed_ids"] = changed
    if dump:  # the series the folders propose (database only; rows unchanged on disk too)
        from .audiobook_series import propose_dump

        try:
            propose_dump(db, library)
        except Exception as exc:  # noqa: BLE001 - a proposal never fails the scan
            db.rollback()
            log.warning("Audiobook series proposals skipped: %s", exc)
    if changed:  # a new audiobook without a cover gets one looked up (services/audiobook_covers.py)
        from .audiobook_covers import after_scan

        after_scan(changed)
    return stats


def scan_library(db: Session, library: Library, *, progress=None, force: bool = False,
                 only: set[str] | None = None) -> dict:
    return scan_root(db, library, Path(library.path), progress=progress, force=force, only=only)


def dump_folders(dump: Library) -> list[Path]:
    """Every audiobook folder of the Dump (Audiobooks, audiobooki, ...: any of ``DUMP_FOLDERS``, any case)."""
    try:
        return sorted(e for e in Path(dump.path).iterdir() if e.name.lower() in DUMP_FOLDERS and e.is_dir()
                      and not e.is_symlink())
    except OSError:
        return []


def scan_dump(db: Session, dump: Library, *, progress=None) -> dict:
    folders = dump_folders(dump)
    if not folders:
        if library_disk.away(db, dump):
            return {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0, "skipped": True}
        for a in _rows_of(db, dump).values():
            if not a.missing:
                a.missing = True
        db.commit()
        return {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    return scan_root(db, dump, folders[0], progress=progress, roots=folders)


def scan_paths(db: Session, libraries: list[Library], paths: Iterable[Path]) -> dict:
    """The watcher's paths inside audiobook areas."""
    return scan_area.scan_changed(db, libraries, paths, Audiobook, in_area=in_area, scan_dump=scan_dump,
                                  scan_library=scan_library)


# --- moving an audiobook without ever replacing anything ------------------------------------------------------

class Busy(ValueError):
    """The audiobook's files are being copied or changed since the scan: the move waits (API: 409)."""


def _taken(db: Session | None, path: Path, taken: Callable[[Path], bool] | None = None) -> bool:
    if path.exists() or path.is_symlink():
        return True
    if taken is not None:
        return taken(path)
    if db is None:
        return False
    return db.scalar(select(Audiobook.id).where(Audiobook.path == str(path)).limit(1)) is not None


def candidates(dest: Path, db: Session | None = None, taken: Callable[[Path], bool] | None = None) -> Iterable[Path]:
    from .safe_move import NAME_MAX_BYTES, fit_name

    if not _taken(db, dest, taken):
        yield dest
    stem, suffix = (dest.name, "") if not dest.suffix or dest.is_dir() else (dest.stem, dest.suffix)
    for i in range(2, 1000):
        cand = dest.with_name(fit_name(stem, suffix, f" ({i})", limit=NAME_MAX_BYTES))
        if not _taken(db, cand, taken):
            yield cand


KEPT_STARTS = 3  # app starts that try a move which could not be finished or undone, before its journal is set aside
SET_ASIDE = "moves-set-aside"
# The kinds whose files a repair moves or leaves alone (comics to the trash and back, services/trash.py): it never removes
# the second of two copies (``_one_copy``).
HANDS_OFF = ("trash", "trash-restore")
# The journals a start or a failed undo could not settle (their library is not mounted, a file would not move): the
# next scan tries them again (``retry_moves``). A move in progress is never among them.
_unsettled: set[Path] = set()


def _journal_dir(kind: str = "audiobook") -> Path:
    """Where the journals of unfinished moves wait: ``<data>/audiobook-moves`` (``video-moves`` for the
    video courses, which share this machinery, services/videos.py)."""
    from ..config import get_config

    return get_config().data_dir / f"{kind}-moves"


def _rename_dir(src: Path, dest: Path) -> None:
    """A folder to a free name on the same file system (renameat2 NOREPLACE; without it: only when free)."""
    import ctypes

    from . import safe_move

    fn = safe_move._renameat2()
    if fn is not None:
        if fn(safe_move.AT_FDCWD, os.fsencode(str(src)), safe_move.AT_FDCWD, os.fsencode(str(dest)),
              safe_move.RENAME_NOREPLACE) == 0:
            return
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise FileExistsError(err, os.strerror(err), str(dest))
        if err not in safe_move._UNSUPPORTED:
            raise OSError(err, os.strerror(err), str(src), None, str(dest))
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dest))
    os.rename(src, dest)


def _put(src: Path, dest: Path, along: tuple[Path, Path] | None = None) -> None:
    """One step of a move or of its undo: a file (``safe_move.move_file``, never over anything) or a folder. ``along``:
    the folders the file moves with (``_folders_of``)."""
    from . import safe_move
    from .write_guard import guard_tree

    guard_tree(src, "move a folder")  # an in-place library: nothing moves in, out or inside it
    guard_tree(dest, "move a folder")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir() and not src.is_symlink():
        if safe_move.same_entry(src, dest):  # another spelling only, on a disk that ignores case
            safe_move.respell(src, dest)
        else:
            _rename_dir(src, dest)
    else:
        safe_move.move_file(src, dest, unique=False, along=along)


def _folders_of(src: Path, dest: Path, target: Path) -> tuple[Path, Path] | None:
    """The folders (from, to) of a step of the move of a folder to ``target``: ("/a/Old", "/b/New") for
    "/a/Old/CD 1/01.mp3" on its way to "/b/New/CD 1/01.mp3", or back. None for any other step."""
    for there, other in ((dest, src), (src, dest)):
        if target in there.parents:
            rel = there.relative_to(target).parts
            if other.parts[-len(rel):] == rel:
                home = other.parents[len(rel) - 1]
                return (home, target) if there is dest else (target, home)
    return None


def _prune(folder: Path, stop: Path | None = None) -> None:
    """Empty folders below and at ``folder`` go (bottom-up); nothing that holds a file. Never ``stop`` or above."""
    if not folder.is_dir() or folder.is_symlink():
        return
    for dirpath, _dirs, _files in sorted(os.walk(folder), key=lambda w: -len(w[0])):
        if stop is not None and Path(dirpath) == stop:
            continue
        try:
            os.rmdir(dirpath)
        except OSError:
            pass


@dataclass
class Move:
    """A move of an audiobook's files: ``target`` is the audiobook's new path. Until ``finish`` (called after the
    database commit) a journal in the data folder names every step, so a start after a crash finishes or undoes a
    half-done move (``recover_moves``) instead of leaving the book split over two places."""
    target: Path
    plan: list[tuple[Path, Path]]  # every step (source, destination), files or one whole folder
    done: list[tuple[Path, Path]] = field(default_factory=list)
    claimed: list[Path] = field(default_factory=list)  # folders made for the move: gone again on undo when empty
    files: list[str] = field(default_factory=list)  # what was moved, relative to ``target`` (a folder target)
    journal: Path | None = None
    kind: str = "audiobook"  # whose move: the journal folder "<kind>-moves" and the id key "<kind>_id"
    # the app's own files that make one audiobook of several (``PARTS_FILE``): there only with the rows that say so.
    # ``made`` goes again on an undo, ``drop`` goes on ``finish`` (both also after a crash)
    made: list[Path] = field(default_factory=list)
    drop: list[Path] = field(default_factory=list)

    def write_journal(self, audiobook_id: int | None, *, fsync: bool = True) -> None:
        """Written again (a step more) it keeps its file. Without ``fsync`` it outlives the app but maybe not a power
        cut: for moves done by the thousand, whose commits are no safer (``synchronous=NORMAL``, db.py)."""
        from . import atomic

        if self.journal is None:
            folder = _journal_dir(self.kind)
            folder.mkdir(parents=True, exist_ok=True)
            self.journal = folder / f"{int(time.time() * 1000)}-{secrets.token_hex(4)}.json"
        atomic.write_bytes(self.journal, json.dumps({
            f"{self.kind}_id": audiobook_id, "target": str(self.target), "claimed": [str(c) for c in self.claimed],
            "made": [str(p) for p in self.made], "drop": [str(p) for p in self.drop],
            "plan": [[str(a), str(b)] for a, b in self.plan]}, ensure_ascii=False).encode("utf-8"), fsync=fsync)

    def keep_journal(self, stuck: list[tuple[Path, Path]], forward: bool = False) -> None:
        """An undo that could not put every file back (``forward``: a finished move whose ``drop`` would not go): the
        journal stays (a move of one file gets one now) with those steps, so a later scan or start does them."""
        try:
            if self.journal is None:
                self.plan = stuck
                self.write_journal(None)
            data = json.loads(self.journal.read_text(encoding="utf-8"))
            _write_journal(self.journal, data | {"left": _steps_left(stuck), "forward": forward})
        except (OSError, ValueError) as exc:
            log.log(logging.WARNING if forward else logging.ERROR, "Audiobook move: no record of what is left to do: %s", exc)
            if forward:  # the journal says nothing of it: only a start may judge it, by the database
                self.journal = None
        if self.journal is not None:
            _unsettled.add(self.journal)
            self.journal = None

    def run(self) -> None:
        try:
            for src, dest in self.plan:
                _put(src, dest, _folders_of(src, dest, self.target))
                self.done.append((src, dest))
        except BaseException:
            self.undo()
            raise

    def undo(self) -> None:
        stuck = []
        for src, dest in reversed(self.done):
            try:
                _put(dest, src, _folders_of(dest, src, self.target))
            except OSError as exc:
                log.error("Audiobook move: %s could not go back to %s: %s", dest, src, exc)
                stuck.append((src, dest))
        self.done = []
        stuck += _unlink_all(self.made)
        for folder in sorted(self.claimed, key=lambda p: -len(str(p))):
            _prune(folder)
        if stuck:
            self.keep_journal(stuck[::-1])
        else:
            self._forget_journal()

    def finish(self) -> None:
        """The database has the move (or the files are back): what is left is to clean up, and a clean-up that fails
        never fails the move. The journal stays then and says that no step is left."""
        stuck = _unlink_all(self.drop)
        if not stuck:
            try:
                return self._forget_journal()
            except OSError as exc:
                log.warning("The move to %s is done, but its record could not be removed (tried again later): %s",
                            self.target, exc)
        self.keep_journal(stuck, forward=True)

    def _forget_journal(self) -> None:
        if self.journal is not None:
            self.journal.unlink(missing_ok=True)
            self.journal = None


def _steps_left(steps: Iterable[tuple[Path, Path]]) -> list[list[str]]:
    """The moves among ``steps`` for a journal's "left"; the app's own files (``_unlink_all``) are in "made" and "drop"."""
    return [[str(a), str(b)] for a, b in steps if a != b]


def _unlink_all(paths: Iterable[Path]) -> list[tuple[Path, Path]]:
    """Deletes these files of the app; those that would not go, as steps that are left."""
    left = []
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            log.error("Audiobook move: %s would not go: %s", path, exc)
            left.append((path, path))
    return left


def _make_parents(folder: Path) -> list[Path]:
    """mkdir -p; returns the folders it made (outermost first)."""
    missing = []
    probe = folder
    while not probe.exists() and probe != probe.parent:
        missing.append(probe)
        probe = probe.parent
    folder.mkdir(parents=True, exist_ok=True)
    return list(reversed(missing))


def _claim(dest: Path, db: Session | None, taken: Callable[[Path], bool] | None = None) -> Path:
    for cand in candidates(dest, db, taken):
        try:
            os.mkdir(cand)
        except FileExistsError:
            continue
        return cand
    raise FileExistsError(f"No free name for {dest}")


def move_folder(src: Path, dest: Path, *, db: Session | None = None, files: list[Path] | None = None,
                merge: bool = False, audiobook_id: int | None = None, kind: str = "audiobook",
                taken: Callable[[Path], bool] | None = None) -> Move:
    """Moves an audiobook folder to ``dest`` (" (n)" when taken), never over anything. Refused (WriteBlocked) for
    a folder in or into an in-place library.

    ``files=None``: the whole folder (only for a unit no other audiobook lies in): one atomic
    ``renameat2(RENAME_NOREPLACE)``; on another file system (or without it) the free name is claimed with ``mkdir``
    and every file moved by ``safe_move.move_file``. ``files``: exactly those files (an audiobook sharing its folder
    with other audiobooks), to their places relative to ``src`` in a claimed folder, or into ``dest`` itself with
    ``merge`` (a restore next to the books that stayed). A failure moves back what moved and removes the claimed
    folder. The caller commits, then calls ``finish`` (or ``undo`` when the commit fails). ``kind``/``taken``: the
    video courses' journal folder and their own "name in use" check (services/videos.py)."""
    from .write_guard import guard_tree

    guard_tree(src, "move a folder")
    guard_tree(dest, "move a folder")
    from . import safe_move

    src, dest = Path(src), Path(dest)
    made = _make_parents(dest.parent)  # an author folder made for this move goes again on undo
    if files is None:
        every = sorted(Path(dirpath, name) for dirpath, dirs, names in os.walk(src)
                       for name in [*names, *(d for d in dirs if os.path.islink(os.path.join(dirpath, d)))])
        rels = [f.relative_to(src).as_posix() for f in every]
        if src != dest and safe_move.same_entry(src, dest):  # its own folder is not in the way
            move = Move(dest, [(src, dest)], files=rels, kind=kind)
            move.write_journal(audiobook_id)
            move.run()
            return move
        for cand in candidates(dest, db, taken):
            if safe_move._renameat2() is not None:
                move = Move(cand, [(src, cand)], claimed=made, files=rels, kind=kind)
                move.write_journal(audiobook_id)
                try:
                    _rename_dir(src, cand)
                except FileExistsError:
                    move.finish()
                    continue
                except OSError as exc:
                    move.finish()
                    if exc.errno not in safe_move._UNSUPPORTED and exc.errno != errno.EXDEV:
                        raise
                else:
                    move.done.append((src, cand))
                    return move
            try:
                os.mkdir(cand)
            except FileExistsError:
                continue
            move = Move(cand, [(f, cand / f.relative_to(src)) for f in every], claimed=made + [cand], files=rels,
                        kind=kind)
            move.write_journal(audiobook_id)
            move.run()
            _prune(src)
            return move
        raise FileExistsError(f"No free name for {dest}")
    if merge:
        claimed = made + ([] if dest.exists() else [dest])
        dest.mkdir(parents=True, exist_ok=True)
        target = dest
    else:
        target = _claim(dest, db, taken)
        claimed = made + [target]
    plan = [(Path(f), target / Path(f).relative_to(src)) for f in files]
    move = Move(target, plan, claimed=claimed, files=[b.relative_to(target).as_posix() for _a, b in plan], kind=kind)
    move.write_journal(audiobook_id)
    move.run()
    for f in files:  # emptied disc folders go; the folder itself only when nothing else is left in it
        if Path(f).parent != src:
            _prune(Path(f).parent)
    return move


def move_dir(src: Path, dest: Path, *, db: Session | None = None) -> Path:
    """A whole folder to ``dest`` (" (n)" when taken), nothing to commit. Returns where it went."""
    move = move_folder(src, dest, db=db)
    move.finish()
    return move.target


def move_single(src: Path, dest: Path, *, db: Session | None = None) -> Move:
    """One file to ``dest`` (" (n)" when taken): the audiobook of a single file."""
    from . import safe_move

    target = safe_move.move_file(src, dest, db=db)
    return Move(target, [(src, target)], done=[(src, target)], files=[target.name])


def pending_moves(kind: str = "audiobook") -> list[Path]:
    folder = _journal_dir(kind)
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


def recover_moves(db: Session, *, done: Callable[[dict], bool | None] | None = None, kind: str = "audiobook") -> int:
    """At startup: moves a crash left half done. When the database already names the move's target (the commit
    happened) the move is finished, else it is undone (the files go back where the database says they are).
    ``kind`` "video" with its own ``done``: the video courses' journals (services/videos.py); None from it: every step
    was made and the database has them, nothing to finish (services/replace.py). A move whose files are at
    neither end now (the library is not mounted yet) or would not move keeps its journal and is tried again."""
    count = 0
    for journal in pending_moves(kind):
        data = _read_journal(journal)
        if data is None:
            continue
        if isinstance(data.get("forward"), bool):  # decided at the first try: the row may have changed since
            forward = data["forward"]
        elif done is not None:
            forward = done(data)
            if forward is None:
                count += _removed(journal, start=True)
                continue
        else:
            a = db.get(Audiobook, data["audiobook_id"]) if data.get("audiobook_id") else None
            forward = a is not None and a.path == data.get("target")
        count += _settle(db, journal, data, forward, start=True)
    return count


def moves_waiting() -> bool:
    return bool(_unsettled)


def retry_moves(db: Session) -> None:
    """Before a scan: the moves a start or an undo could not settle, tried again (of every kind; their library may be
    mounted now), so a book split over two folders is put together before the scan reads the folders."""
    for journal in sorted(_unsettled):
        data = _read_journal(journal) if journal.exists() else None
        if data is None:
            _unsettled.discard(journal)
        else:
            _settle(db, journal, data, data.get("forward") is True, start=False)


def _read_journal(journal: Path) -> dict | None:
    try:
        text = journal.read_text(encoding="utf-8")
        if not text:  # a power cut before it was on the disk
            log.warning("Audiobook move journal %s is empty: removed", journal)
            journal.unlink()
            return None
        data = json.loads(text)
        data["plan"] = [[str(Path(a)), str(Path(b))] for a, b in data["plan"]]
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.error("Audiobook move journal %s unreadable (%s): left for a look by hand", journal, exc)
        return None


def _write_journal(journal: Path, data: dict) -> None:
    from . import atomic

    atomic.write_bytes(journal, json.dumps(data, ensure_ascii=False).encode("utf-8"), fsync=True)


def _removed(journal: Path, *, start: bool) -> bool:
    """The journal of a move that is done goes. One that would not go stops neither the start nor a scan."""
    try:
        journal.unlink(missing_ok=True)
        return True
    except OSError as exc:
        log.log(logging.WARNING if start else logging.DEBUG, "Move journal %s could not be removed: %s", journal, exc)
        return False


def _settle(db: Session, journal: Path, data: dict, forward: bool, *, start: bool) -> bool:
    """Finishes (``forward``) or undoes the journal's move. True: every step is at its end and the journal is gone."""
    def there(path: Path) -> bool:
        return path.exists() or path.is_symlink()

    plan = [(Path(a), Path(b)) for a, b in (data["left"] if "left" in data else data["plan"])]
    left = []
    steps = plan if forward else [(b, a) for a, b in reversed(plan)]
    for i, (src, dest) in enumerate(steps):
        _drop_reserved(src, dest)
        if there(dest) and not there(src):
            continue
        if there(src) and not there(dest):
            try:
                _put(src, dest, _folders_of(src, dest, Path(data.get("target") or "/")))
                continue
            except OSError as exc:
                log.log(logging.ERROR if start else logging.DEBUG, "Audiobook move recovery: %s -> %s failed: %s",
                        src, dest, exc)
        elif there(src) and journal.parent in map(_journal_dir, HANDS_OFF):
            log.warning("Not put back, both places hold a file and neither is touched: %s, %s", src, dest)
            continue
        elif there(src) and _one_copy(src, dest):  # stopped between a copy to another disk and the end of its source
            continue
        elif not there(src) and any(dest == a for a, _b in steps[i + 1:]):
            continue  # a place in between: a later step takes the file on from there
        left.append((src, dest))
    own = [Path(p) for p in data.get("drop" if forward else "made") or []]
    left += [(p, p) for p in own if not there(p) and _away(db, p)] + _unlink_all(own)
    if not forward:
        for folder in sorted((Path(c) for c in data.get("claimed") or []), key=lambda p: -len(str(p))):
            _prune(folder)
    if left:
        # "left": a step that is done must not be judged again by files that came to its places since
        todo = left if forward else [(b, a) for a, b in reversed(left)]
        _keep(db, journal, data | {"forward": forward, "left": _steps_left(todo)}, left, start=start)
        return False
    if not _removed(journal, start=start):
        return False
    if plan or not forward:
        log.warning("Audiobook move interrupted before: %s (%d steps) %s", data.get("target"), len(plan),
                    "finished" if forward else "undone")
    _unsettled.discard(journal)
    return True


def _drop_reserved(one: Path, other: Path) -> None:
    """On a disk that knows no better way a move takes its new name with an empty file first
    (``safe_move.rename_noreplace``); the app was stopped before the file itself was there: the empty one goes. Only an
    empty file (never a link) while the other place of the step holds the whole one."""
    from .write_guard import writes_allowed

    try:
        sizes = [st.st_size if stat_mod.S_ISREG(st.st_mode) else None for st in (os.lstat(one), os.lstat(other))]
        if None in sizes or bool(sizes[0]) == bool(sizes[1]):
            return
        empty = other if sizes[0] else one
        if writes_allowed(empty):
            empty.unlink()
            log.info("Audiobook move recovery: a name reserved for the move is free again: %s", empty)
    except OSError:  # one of them is not there: the usual case
        pass


def _one_copy(src: Path, dest: Path) -> bool:
    """Two files with the same bytes: ``src`` goes. False when they differ (both stay)."""
    import filecmp

    from .safe_move import same_entry
    from .write_guard import writes_allowed

    try:
        if src.is_symlink() or dest.is_symlink() or not (src.is_file() and dest.is_file()) or same_entry(src, dest) \
                or not writes_allowed(src) or not filecmp.cmp(src, dest, shallow=False):
            return False
        src.unlink()
        return True
    except OSError as exc:
        log.warning("Audiobook move recovery: %s and %s not compared: %s", src, dest, exc)
        return False


def _keep(db: Session, journal: Path, data: dict, left: list[tuple[Path, Path]], *, start: bool) -> None:
    """A move that is not settled: its journal waits for the next scan or start. Not for ever: after ``KEPT_STARTS``
    starts with the library in place it is set aside (``<data>/moves-set-aside``, never deleted) and the files that are
    still at the wrong end are listed in Admin -> Diagnostics."""
    from .replace import note_leftover

    away = any(_away(db, path) for step in left for path in step)
    if start and not away:
        data["starts"] = int(data.get("starts") or 0) + 1
    try:
        _write_journal(journal, data)
        if data.get("starts", 0) >= KEPT_STARTS:
            aside = journal.parent.with_name(SET_ASIDE) / f"{journal.parent.name}-{journal.name}"
            aside.parent.mkdir(exist_ok=True)
            journal.rename(aside)
            _unsettled.discard(journal)
            log.error("Audiobook move to %s could not be %s: %d file(s) or folder(s) left, set aside as %s",
                      data.get("target"), "finished" if data["forward"] else "undone", len(left), aside)
            db.commit()  # note_leftover writes in a session of its own
            for src, _dest in left[:20]:
                if src.exists():
                    note_leftover(src)
            return
    except OSError as exc:
        log.error("Audiobook move journal %s not updated: %s", journal, exc)
    if journal not in _unsettled:
        _unsettled.add(journal)
        log.warning("Audiobook move to %s waits (%s): %d file(s) or folder(s) left", data.get("target"),
                    "its library is not there now" if away else "a file is not where the move left it", len(left))


def _away(db: Session, path: Path) -> bool:
    """The library (or trash folder) that holds ``path`` is not there now: gone, or an empty mount point."""
    from .scanner import library_for_path

    library = library_for_path(list(db.scalars(select(Library))), path)
    if library is None:
        trash = settings_store.trash_dir(db)
        return trash in path.parents and not trash.is_dir()
    try:
        return next(Path(library.path).iterdir(), None) is None
    except OSError:
        return True


def split_empty(unit: Unit) -> list[str]:
    """Takes 0-byte tracks out of the unit (a track whose copy never came): their relative paths."""
    empty = [unit.rel(p) for p, st in unit.tracks if st.st_size == 0]
    if empty:
        unit.tracks = [(p, st) for p, st in unit.tracks if st.st_size > 0]
    return empty


def check_ready(a: Audiobook, unit: Unit, *, stamp: bool) -> None:
    """Before a move: no file of the audiobook changed within the copy quiet period (mtime AND ctime: copy tools keep
    the source's mtime), and (``stamp``) the files are what the last scan read. Raises ``Busy``."""
    from .scanner import changed_lately

    now = time.time()
    if unit.is_folder and unit.exclusive:
        files = [Path(d, n) for d, _dirs, names in os.walk(unit.path) for n in names]
    else:
        files = own_files(unit)
    for f in files:
        if f.name == PARTS_FILE:  # written by the app (a merge): never a copy in progress
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        if changed_lately(st, now, touched=True):
            raise Busy("Files of this audiobook are still being copied: try again in a minute")
    if stamp:
        if unit_stamp(unit) != a.stamp:  # the stamp counts empty tracks too (scan_root takes it before skipping them)
            raise Busy("The files of this audiobook changed since the last scan: wait for the scan and try again")


def _move_unit(db: Session, a: Audiobook, unit: Unit, dest: Path) -> Move:
    """The audiobook to the folder ``dest`` (claimed: " (n)" when taken): a whole folder when no other audiobook
    lies in it, else only its own files; a single file goes INTO ``dest`` under its own name."""
    src = Path(a.path)
    if not a.is_folder:  # with its "<stem>.jpg" (a cover found online), under the same name
        return move_folder(src.parent, dest, db=db, files=own_files(unit), audiobook_id=a.id)
    if unit.exclusive:
        return move_folder(src, dest, db=db, audiobook_id=a.id)
    return move_folder(src, dest, db=db, files=own_files(unit), audiobook_id=a.id)


# --- Dump accept ---------------------------------------------------------------------------------------------

def destination(db: Session, a: Audiobook, author: str | None = None, title: str | None = None) -> Path | None:
    from .organizer import safe_folder

    lib = audiobook_library(db)
    if lib is None:
        return None
    return Path(lib.path) / safe_folder(author or a.author or UNKNOWN_AUTHOR) / safe_folder(
        title or a.title or Path(a.path).stem or "Untitled")


def accept(db: Session, a: Audiobook) -> Audiobook:
    """Moves a Dump audiobook into the audiobook library (Author/Title). The caller holds FILES_LOCK and DUMP_LOCK
    with no write open; commits. A failed commit moves the files back. Only the audiobook's own files move (never
    another audiobook in its folder); a single file lands in its own Author/Title folder and the audiobook is that
    folder from then on (as a library scan sees it)."""
    lib = audiobook_library(db)
    if lib is None:
        raise ValueError("There is no audiobook library switched on")
    if not a.library.is_dump or a.trashed or a.missing:
        raise ValueError("This audiobook is not waiting in the Dump")
    src = Path(a.path)
    unit = unit_of(a)
    if unit is None:
        raise FileNotFoundError(f"Not on disk any more: {src}")
    check_ready(a, unit, stamp=True)
    intake = next((f for f in dump_folders(a.library) if _inside(src, f)), Path(a.library.path))
    dest = destination(db, a)
    move = _move_unit(db, a, unit, dest)
    try:
        a.path, a.library_id, a.is_folder = str(move.target), lib.id, True
        # what the user accepted stays: a library scan reads the folder names the accept made, never better ones
        # ("Dune: Messiah" -> "Dune_ Messiah", no author -> "Unknown Author")
        lock(a, ["title", "author"] + [f for f in ("narrator", "year", "series", "series_index") if getattr(a, f)])
        db.commit()
        db.refresh(a)  # its library relationship follows the new id
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("accept", None, src.name, src, move.target, audiobook=a.id)
    from .folders import prune_empty

    # an author folder the book left empty in Dump/Audiobooks (never that folder); a folder still holding other
    # audiobooks stays
    prune_empty(src.parent if not unit.is_folder or unit.exclusive else src, intake)
    return a


# --- trash ---------------------------------------------------------------------------------------------------

def _other_trash_paths(db: Session, item_id: int | None) -> list[Path]:
    q = select(TrashItem.trash_path).where(TrashItem.audiobook_id.is_not(None))
    if item_id is not None:
        q = q.where(TrashItem.id != item_id)
    return [Path(p) for p in db.scalars(q)]


def _inside(path: Path, folder: Path) -> bool:
    return path != folder and str(path).startswith(str(folder).rstrip("/") + "/")


def trash_preview(a: Audiobook) -> dict:
    """What a trash would move: the audiobook's own files, whether the whole folder goes, and the subfolders that
    stay (other audiobooks)."""
    unit = unit_of(a)
    if unit is None:
        return {"files": [], "whole_folder": False, "kept": [], "missing": True}
    if not unit.is_folder:
        return {"files": [unit.path.name], "whole_folder": False, "kept": [], "missing": False}
    if unit.exclusive:
        files = sorted(Path(d, n).relative_to(unit.path).as_posix() for d, _ds, ns in os.walk(unit.path) for n in ns)
        return {"files": files, "whole_folder": True, "kept": [], "missing": False}
    files = [f.relative_to(unit.path).as_posix() for f in own_files(unit)]
    kept = []
    try:
        kept = sorted(e.name for e in os.scandir(unit.path) if e.is_dir(follow_symlinks=False)
                      and Path(e.path) not in unit.discs and not _skip(e.name))
    except OSError:
        pass
    return {"files": files, "whole_folder": False, "kept": kept, "missing": False}


def trash(db: Session, a: Audiobook, reason: str = "manual") -> TrashItem:
    """The audiobook's own files into the trash folder (the whole folder when no other audiobook lies in it); the
    row stays hidden (id, progress and links kept) for a restore. Commits; a failed commit moves it back."""
    from .organizer import _safe_component

    if a.trashed:
        item = db.scalar(select(TrashItem).where(TrashItem.audiobook_id == a.id).order_by(TrashItem.id.desc()))
        if item is not None:
            return item
        raise FileNotFoundError("Already in the trash")
    from .write_guard import writes_allowed

    if not writes_allowed(a.path):  # an in-place library: hidden in the app, the files stay where they are
        from .hidden_media import hide

        return hide(db, a, reason)
    src = Path(a.path)
    unit = unit_of(a)
    if unit is None:
        raise FileNotFoundError(f"Not on disk any more: {src}")
    check_ready(a, unit, stamp=False)
    library = a.library
    root = settings_store.trash_dir(db)
    try:
        dest = root / _safe_component(library.name) / src.relative_to(library.path)
    except ValueError:
        dest = root / src.name
    whole = a.is_folder and unit.exclusive
    if not a.is_folder:
        move = move_single(src, dest, db=db)
    else:
        move = move_folder(src, dest, db=db, files=None if whole else own_files(unit), audiobook_id=a.id)
    iostats.record("file_move")
    try:
        item = TrashItem(comic_id=None, audiobook_id=a.id, original_path=str(src), trash_path=str(move.target),
                         file_name=src.name, file_size=a.total_size, library_name=library.name, reason=reason,
                         trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": a.author or "", "title": a.title, "format": "audiobook",
                                                   "audiobook": True, "whole": bool(whole), "files": move.files},
                                                  ensure_ascii=False))
        db.add(item)
        a.trashed, a.missing, a.path = True, True, str(move.target)
        db.flush()
        from .trash import cover_file as trash_cover

        if cover_file(a.id).exists():
            trash_cover(item.id).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cover_file(a.id), trash_cover(item.id))
        else:
            trash_cover(item.id).unlink(missing_ok=True)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    audit.record("trash", None, src.name, src, move.target, reason=reason, audiobook=a.id)
    if not library.is_dump:
        from .folders import prune_empty

        prune_empty(src.parent if whole or not a.is_folder else src, Path(library.path))
    return item


def _snapshot(item: TrashItem) -> dict:
    try:
        return json.loads(item.snapshot_json or "{}")
    except ValueError:
        return {}


def _listed_files(db: Session, item: TrashItem) -> list[Path]:
    """The files a trashed folder holds that are this item's: the list made at trash time (older items: every file
    in it), never a file inside another trash item."""
    root = Path(item.trash_path)
    snap = _snapshot(item)
    if isinstance(snap.get("files"), list):
        files = [root / rel for rel in snap["files"] if isinstance(rel, str) and ".." not in Path(rel).parts]
    else:
        files = [Path(d, n) for d, _ds, ns in os.walk(root) for n in ns]
    others = [p for p in _other_trash_paths(db, item.id) if _inside(p, root) or p == root]
    return [f for f in files if (f.is_file() or f.is_symlink()) and not any(f == o or _inside(f, o) for o in others)]


def restore(db: Session, item: TrashItem) -> Audiobook | None:
    """An audiobook back where it was (the row comes back with its id and progress; when the row is gone only the
    files, and a scan makes a new one). Commits."""
    from .trash import media_row, put_files_back

    a = media_row(db, item)
    if a is None:
        return put_files_back(db, item)
    src = Path(item.trash_path)
    if not src.exists():
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = Path(item.original_path)
    snap = _snapshot(item)
    if not a.is_folder:
        move = move_single(src, dest, db=db)
    elif snap.get("whole", True) and not any(_inside(p, src) for p in _other_trash_paths(db, item.id)):
        move = move_folder(src, dest, db=db, audiobook_id=a.id)
    else:  # its own files back next to the audiobooks that stayed in that folder
        move = move_folder(src, dest, db=db, files=_listed_files(db, item), merge=True, audiobook_id=a.id)
    iostats.record("file_move")
    try:
        a.trashed, a.missing, a.path = False, False, str(move.target)
        from .trash import cover_file as trash_cover

        trash_cover(item.id).unlink(missing_ok=True)
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        move.undo()
        raise
    move.finish()
    if a.is_folder and src.is_dir():
        _prune(src)
    audit.record("restore", None, src.name, src, move.target, audiobook=a.id)
    return a


def delete_files(item: TrashItem, db: Session | None = None) -> int:
    """Deletes a trashed audiobook's files for good: exactly its own (the list made when it was trashed), never a
    file of another trash item lying inside its folder, never a folder that still holds something. Bytes freed."""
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
    _prune(path)
    return freed


# --- signed addresses for external players ------------------------------------------------------------------

SECRET = "_audio_url_secret"
TOKEN_RE = re.compile(r"[0-9]{1,12}\.[0-9]{1,12}\.[0-9]{1,12}\.[0-9a-f]{32}", re.ASCII)


def _secret(db: Session) -> bytes:
    value = settings_store.get_setting(db, SECRET)
    if not value:
        value = secrets.token_hex(32)
        settings_store.set_setting(db, SECRET, value)
        db.commit()
    return str(value).encode()


def _mac(db: Session, payload: str, scope: str) -> str:
    """A ``scope`` ("video") keeps the addresses of another kind of item apart: a video course's token
    never opens the audiobook with the same id (audiobooks keep the 0.73 form, no scope)."""
    text = f"{scope}:{payload}" if scope else payload
    return hmac.new(_secret(db), text.encode(), hashlib.sha256).hexdigest()[:32]


def sign(db: Session, user_id: int, audiobook_id: int, *, days: float = LINK_DAYS, now: float | None = None,
         scope: str = "") -> str:
    exp = int((now if now is not None else time.time()) + days * 86400)
    payload = f"{user_id}.{audiobook_id}.{exp}"
    return f"{payload}.{_mac(db, payload, scope)}"


def verify(db: Session, token: str, audiobook_id: int, *, now: float | None = None, scope: str = "") -> User | None:
    """The user a stream address was made for, when it is genuine, for this audiobook and not expired."""
    # 0.74 (security hardening): only the shape sign() makes, ASCII only (a non-ASCII token made compare_digest raise
    # TypeError -> 500; int() also takes non-ASCII digits); the MACs compared as bytes
    if not TOKEN_RE.fullmatch(token or ""):
        return None
    uid, aid, exp, mac = token.split(".")
    user_id, token_book, expires = int(uid), int(aid), int(exp)
    if token_book != audiobook_id or expires < (now if now is not None else time.time()):
        return None
    good = _mac(db, f"{uid}.{aid}.{exp}", scope)
    if not hmac.compare_digest(good.encode("ascii"), mac.encode("ascii")):
        return None
    from ..library_access import bind_user

    user = db.get(User, user_id)
    return bind_user(db, user) if user else None


def reset_links(db: Session) -> None:
    """Every address handed out so far stops working (a new key)."""
    settings_store.set_setting(db, SECRET, secrets.token_hex(32))
    db.commit()
