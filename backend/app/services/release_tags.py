"""What the user's own library says about the tag at the end of a file's name.

File names of comics and manga often end in a tag of whoever made the file: "Example v03 (2019) (Digital) (Handle).cbz".
The same people release the same kind of files, so a tag that stands on manga in the user's library is a sign of a
manga in the Dump too (``kind_evidence.release_tag_vote``: a weak vote, one of the signs that confirm grey pages). The
app knows no such tag itself: only the names of the files the user already filed count (``Comic.original_name``, the
name before the app renamed it), and a fresh install learns nothing.

``release_tag`` reads the last bracket that says who, not how: years, languages, editions, quality patterns
(``source_tags.json``) and the words of ``app/data/release_markers.json`` are passed over. ``manga_share`` counts the
files with that tag in the Comics and Manga libraries, without the ones of the same series: the volumes of one series
would only repeat how that series was filed. The counts come from one database query, kept for ``KEEP`` seconds."""

from __future__ import annotations

import re
import time
from collections import defaultdict
from functools import lru_cache
from typing import NamedTuple

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, KIND_MANGA, Comic, Library
from .filename_parser import series_key

MIN_FILES = 5  # files of other series with the tag, at least
MANGA_SHARE = 0.7  # and this part of them manga
KEEP = 3600  # seconds the counts are kept
_BRACKET = re.compile(r"[(\[]([^()\[\]]{2,60})[)\]]")
_NUMBER = re.compile(r"[a-z]?\d+[a-z]?")


class Share(NamedTuple):
    tag: str  # as the file's name writes it
    manga: int
    files: int


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


@lru_cache(maxsize=4096)
def _says_how(text: str) -> bool:
    """A bracket that says how the file was made or what it holds: no tag of anybody."""
    from .data_lists import shipped, source_tags
    from .language import from_name

    markers, sources = shipped("release_markers"), source_tags()
    return all(_NUMBER.fullmatch(w) or w in markers or from_name(f"({w})") for w in _words(text)) \
        or sources.is_edition(text) or any(p.search(text) for p in sources.patterns)


def release_tag(name: str | None) -> str | None:
    """The tag at the end of a file name that says who made the file, or None."""
    return next((t for text in reversed(_BRACKET.findall(name or "")) if not _says_how(t := text.strip())), None)


# tag key -> {series key: (manga, files)}
_Counts = dict[str, dict[str, tuple[int, int]]]
_counts: tuple[float, _Counts] | None = None


def forget() -> None:
    """The counts are read again at their next use (tests)."""
    global _counts
    _counts = None
    _says_how.cache_clear()


def _read(db: Session) -> _Counts:
    out: _Counts = defaultdict(dict)
    with db.no_autoflush:
        rows = db.execute(
            select(Comic.original_name, Comic.file_name, Comic.series_name, Library.kind)
            .join(Library, Library.id == Comic.library_id)
            .where(Library.is_dump.is_(False), Library.kind.in_((KIND_COMIC, KIND_MANGA)), Comic.missing.is_(False),
                   Comic.trashed.is_(False), or_(Comic.original_name.contains("("), Comic.original_name.contains("["),
                                                 Comic.file_name.contains("("), Comic.file_name.contains("[")))).all()
    keys: dict[str, str] = {}
    for original, name, series, kind in rows:
        tag = release_tag(original or name)
        if tag is None:
            continue
        counted = out[_key(tag)]
        key = keys.get(series or "")
        if key is None:
            key = keys[series or ""] = series_key(series or "")
        manga, files = counted.get(key, (0, 0))
        counted[key] = (manga + (kind == KIND_MANGA), files + 1)
    return dict(out)


def _key(tag: str) -> str:
    return " ".join(_words(tag))


def manga_share(db: Session, comic: Comic) -> Share | None:
    """The files of the user's library with this file's release tag, when enough of them are there and most are
    manga."""
    global _counts
    tag = release_tag(comic.original_name or comic.file_name)
    if tag is None:
        return None
    if _counts is None or time.monotonic() - _counts[0] > KEEP:
        _counts = (time.monotonic(), _read(db))
    own = series_key(comic.series_name or "")
    rest = [n for key, n in _counts[1].get(_key(tag), {}).items() if key != own]
    manga, files = sum(m for m, _ in rest), sum(n for _, n in rest)
    return Share(tag, manga, files) if files >= MIN_FILES and manga >= MANGA_SHARE * files else None
