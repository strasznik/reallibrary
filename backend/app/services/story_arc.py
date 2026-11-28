"""Story arcs (0.28): one CBZ/CBR with a whole story arc ("X Story Arc.cbr"), bigger than an omnibus, and a
plain-text list of the issues inside next to it ("X Story Arc.txt", same name, any letter case).

* Only the file name makes a story arc (``formats.is_story_arc_name``); the user may pick the format by hand too.
* The list becomes the comic's collected issues (``collected_source`` "txt", status "manual"): one entry per line,
  "Series #N", "Series (Year) #1-6", ... read the way the indicia parser reads them, a line it cannot read kept as
  a plain label. The OCR and ComicVine passes never overwrite it. ``Comic.companion_mtime`` remembers the version
  read, so a scan reads the list again when it changes.
* The .txt travels with its archive wherever the sidecar does (``safe_move.move_sidecar``), never over a file.
"""

import json
import logging
import os
from pathlib import Path

from ..models import FMT_STORY_ARC, Comic
from .formats import is_story_arc_name

log = logging.getLogger(__name__)

TXT_SOURCE = "txt"
MAX_TXT_BYTES = 256 * 1024  # a list of issues, not a book: anything bigger is not read
_ENCODINGS = ("utf-8-sig", "cp1250", "latin-1")


def companion_txt(archive: str | Path) -> Path | None:
    """The .txt of the same name next to a story arc archive ("X Story Arc.cbr" -> "X Story Arc.txt"; the name is
    matched without regard to letter case), or None."""
    archive = Path(archive)
    if not is_story_arc_name(archive.name):
        return None
    exact = archive.with_suffix(".txt")
    if exact.is_file():
        return exact
    want = (archive.stem + ".txt").casefold()
    try:
        with os.scandir(archive.parent) as it:
            for entry in it:
                if entry.name.casefold() == want and entry.is_file():
                    return Path(entry.path)
    except OSError:
        return None
    return None


def companion_for(new_archive: str | Path, old_txt: Path) -> Path:
    """Where the list goes when its archive moves to ``new_archive``: the archive's new name with ".txt" (an
    archive that got " (2)" takes its list along under " (2)" too)."""
    return Path(new_archive).with_suffix(old_txt.suffix)


def decode(data: bytes) -> str:
    """UTF-8 (with or without a BOM), else Windows-1250 (Polish lists), else Latin-1 (never fails)."""
    for enc in _ENCODINGS:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def parse_list(text: str) -> list[dict]:
    """One entry per non-empty line: the issue ranges the line names ("Batman (2011) #1-7" -> one range), or the
    line itself as a label when it names none."""
    from .collected import _ranges_from_chunk, ranges_to_json

    out: list[dict] = []
    for raw in text.splitlines():
        line = raw.strip().strip("﻿").strip()
        if not line:
            continue
        line = line.lstrip("-*•").strip()
        if not line:
            continue
        ranges = _ranges_from_chunk(line if "#" in line else line)
        if ranges:
            out.extend(ranges_to_json(ranges))
        else:
            out.append({"label": line[:200]})
    return out


def read_list(comic: Comic, *, force: bool = False) -> bool:
    """Reads the story arc's .txt into the comic's collected issues when it is new or changed (or ``force``).
    A list typed by hand (locked "collected", source not "txt") is never replaced. Returns whether anything
    changed. A missing .txt leaves a list read earlier alone (the file may be on its way)."""
    if comic.format != FMT_STORY_ARC and not is_story_arc_name(comic.file_name):
        return False
    from .library import locked_fields

    if "collected" in locked_fields(comic) and comic.collected_source != TXT_SOURCE:
        return False
    txt = companion_txt(comic.path)
    if txt is None:
        return False
    try:
        st = txt.stat()
        if not force and comic.companion_mtime is not None and abs(comic.companion_mtime - st.st_mtime) < 1 \
                and comic.collected_source == TXT_SOURCE:
            return False
        if st.st_size > MAX_TXT_BYTES:
            log.warning("Story arc list %s is too big to be a list (%d bytes): not read", txt, st.st_size)
            return False
        data = txt.read_bytes()
    except OSError as exc:
        log.warning("Cannot read the story arc list %s: %s", txt, exc)
        return False
    entries = parse_list(decode(data))
    comic.companion_mtime = st.st_mtime
    if not entries:
        return False
    comic.collected_json = json.dumps(entries, ensure_ascii=False)
    comic.collected_status = "manual"
    comic.collected_source = TXT_SOURCE
    comic.collected_raw = None
    return True


def list_changed(comic: Comic) -> bool:
    """A scan's cheap check (one stat, only for story arcs): the .txt is new or not the version read last."""
    if comic.format != FMT_STORY_ARC:
        return False
    txt = companion_txt(comic.path)
    if txt is None:
        return False
    try:
        mtime = txt.stat().st_mtime
    except OSError:
        return False
    return comic.companion_mtime is None or abs(comic.companion_mtime - mtime) >= 1
