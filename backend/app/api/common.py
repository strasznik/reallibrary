"""Shared serializers and ordering helpers for the API."""

import json
import math
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from fastapi import Path as FPath
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_MAGAZINE, KIND_MANGA, VOLUME_FORMATS, Comic, Library, ReadProgress
from ..services import book_pages, magazine_order, previews, reading_places, run_numbering
from ..services.fan_made import fan_made
from ..services.filename_parser import natural_key
from ..services.library import unsure_fields
from ..services.number_range import last_value

# 0.46: what a request may name. A database id is 1..2**62 (SQLite holds 63 bits; a bigger number answered
# 500 from the driver), a list of ids at most MAX_IDS long (300 000 ids answered 500 "too many SQL variables"; a
# large library has tens of thousands of comics at most). Path ids: ``PathId``; body fields: ``DbId`` / ``IdList``.
MAX_ID = 2**62
MAX_IDS = 20000
DbId = Annotated[int, Field(ge=1, le=MAX_ID)]
IdList = Annotated[list[DbId], Field(max_length=MAX_IDS)]
PathId = Annotated[int, FPath(ge=1, le=MAX_ID)]
Year = Annotated[int, Field(ge=1, le=9999)]  # a year typed by the user (a comic's, a run's start)

_DIR_CACHE: dict[str, tuple[float, bool]] = {}


DIR_TTL = 900.0  # 0.70 (browsing must not wake the collection disks): was 30 s


def dir_exists(path: str, ttl: float = DIR_TTL) -> bool:
    """``Path.is_dir()`` remembered for a while: the sidebar asks for every library on every page, and each answer
    would otherwise be a round trip to a slow disk (0.70: a stat of a library folder at most every 15 minutes; a library
    edit forgets it, ``forget_dirs``)."""
    now = time.monotonic()
    hit = _DIR_CACHE.get(path)
    if hit is not None and now - hit[0] < ttl:
        return hit[1]
    exists = Path(path).is_dir()
    _DIR_CACHE[path] = (now, exists)
    return exists


def forget_dirs() -> None:
    """A library added, moved or switched on: its folder is checked again at the next list."""
    _DIR_CACHE.clear()

FORMAT_ORDER = {"issue": 0, "one_shot": 0, "unknown": 0, "book": 0, "annual": 0.5, "manga": 1, "tpb": 1, "omnibus": 2, "story_arc": 3}
# A manga: the volumes first, then the chapters that came out after the last volume
MANGA_FORMAT_ORDER = {"manga": 0, "tpb": 0, "omnibus": 1, "story_arc": 1, "issue": 2, "unknown": 2, "one_shot": 3,
                      "annual": 3}


def cover_version(c: Comic) -> str:
    """What the cover address names (an image cached by the browser must name its content): the cover page and the
    file's date; 0.56: "-o" plus the source when a book's cover comes from a catalogue."""
    online = c.cover_source if c.cover_source in ("openlibrary", "google") else None
    return f"{c.cover_page}-{int(c.file_mtime)}" + (f"-{online}" if online else "")


def file_version(c: Comic) -> str:
    """What the addresses of a file, its pages and thumbnails name: browsers keep pages for a day, and after a
    replaced or changed file they must ask for the new ones."""
    return f"{int(c.file_mtime)}-{c.file_size}"


def cover_url(c: Comic) -> str:
    return f"/api/comics/{c.id}/cover?v={cover_version(c)}"


def progress_map(db: Session, user_id: int, comic_ids: list[int]) -> dict[int, ReadProgress]:
    if not comic_ids:
        return {}
    out: dict[int, ReadProgress] = {}
    for chunk in range(0, len(comic_ids), 900):
        ids = comic_ids[chunk: chunk + 900]
        for p in db.scalars(select(ReadProgress).where(ReadProgress.user_id == user_id, ReadProgress.comic_id.in_(ids))):
            out[p.comic_id] = p
    return out


def progress_dict(p: ReadProgress | None) -> dict | None:
    if p is None:
        return None
    return {"page": p.page, "completed": p.completed, "location": p.location, "percentage": p.percentage,
            "updated_at": reading_places.stamp(p.updated_at),
            "again": reading_places.read_again(p.completed, p.completed_at, p.updated_at)}


def comic_summary(c: Comic, progress: ReadProgress | None = None) -> dict:
    return {
        "id": c.id,
        "library_id": c.library_id,
        "library_kind": c.library.kind if c.library else None,
        "series_id": c.series_id,
        "series_name": c.series.name if c.series else c.series_name,
        "series_year": c.series.year if c.series is not None else None,  # the run's start year: "Deadpool (1997)"
        # the edition line's name when the comic sits in its run under another name ("Example Hero by Ann Writer")
        "edition_line": c.edition_line,
        # a creative run of several volumes (services/creative_runs.py): the issue's volume start year, shown with
        # its number ("2011 #1")
        "run_volume": c.volume if c.series is not None and c.series.creative_json and c.volume
        and c.format not in VOLUME_FORMATS and 1930 <= c.volume <= 2100 else None,
        "title": c.title,
        "number": c.number,
        "number_kind": c.number_kind,
        "number_last": c.number_last,  # a file with a range: "Ch. 1-10" (services/number_range.py)
        "volume": c.volume,
        "year": c.year,
        "month": c.month,  # 0.77: a magazine tile's cover date ("05/2024")
        "format": c.format,
        "page_count": c.page_count,
        # what page_count counts ("pages", an EPUB's "chapters", "none") and an e-book's estimated pages
        **book_pages.facts(c),
        "publisher": c.publisher_name,
        "cover_url": cover_url(c),
        "added_at": c.added_at.isoformat() + "Z",
        "meta_status": c.meta_status,
        "collected_status": c.collected_status,
        "reading_direction": c.reading_direction,
        "language": c.language,
        "file_name": c.file_name,
        "error": c.error,
        "special": bool(c.special),
        "fan_made": fan_made(c),  # single issues somebody bound into one file (services/fan_made.py)
        # 1.3: a collected edition: the issues it reprints ("#7–12"), shown next to its format on the card
        "reprints": _reprints(c),
        "progress": progress_dict(progress),
    }


def _reprints(c: Comic) -> str | None:
    from ..services.coverage import reprints

    return reprints(c, c.series.name if c.series is not None else c.series_name)


def original_date(c: Comic) -> str | None:
    """The file's own date as it came in (Comic.original_mtime), ISO in UTC; None when unknown."""
    from datetime import UTC, datetime

    if not c.original_mtime:
        return None
    return datetime.fromtimestamp(c.original_mtime, UTC).replace(tzinfo=None).isoformat() + "Z"


def quality_dict(c: Comic) -> dict:
    """Cheap file-quality signals for choosing between copies (no disk access). A reflowable e-book (EPUB, MOBI,
    FB2, ...) has none: its cover's pixels and its bytes per chapter say nothing about the text."""
    if book_pages.kind_of(c) != book_pages.PAGES:
        return {"width": None, "height": None, "bytes_per_page": None}
    return {
        "width": c.cover_width or None,  # 0 x 0: the cover could not be read (pages.ensure_cover_dimensions)
        "height": c.cover_height or None,
        "bytes_per_page": c.file_size // c.page_count if c.page_count else None,
    }


def quality_rank(c: Comic) -> tuple[int, int]:
    """Higher is better: resolution first, then bytes per page."""
    if book_pages.kind_of(c) != book_pages.PAGES:
        return (0, 0)
    return ((c.cover_width or 0) * (c.cover_height or 0), c.file_size // c.page_count if c.page_count else 0)


def _series_text(c: Comic) -> str | None:
    """"About the series": the series' own text, or, for a Dump comic without a series yet, the text of the
    ComicVine volume it matched (read from the cache: no API call)."""
    if c.series is not None and c.series.description:
        return c.series.description
    if c.cv_volume_id:
        from sqlalchemy.orm import object_session

        from ..services.comicvine import cached_series_summary

        db = object_session(c)
        return (cached_series_summary(db, c.cv_volume_id) or None) if db is not None else None
    return None


def _original_sha256(c: Comic) -> str | None:
    """The SHA-256 the file entered the library with, when its bytes changed since (ComicInfo.xml written,
    converted, replaced); None when unknown or still the same."""
    from sqlalchemy.orm import object_session

    from ..services.hashes import original_sha256

    db = object_session(c)
    original = original_sha256(db, c) if db is not None else None
    return original if original and original != c.full_hash else None


def _book_type(c: Comic) -> str | None:
    if not c.book_id:
        return c.book_type
    from sqlalchemy.orm import object_session

    db = object_session(c)
    book = db.get(Comic, c.book_id) if db is not None else None
    return book.book_type if book is not None else None


def _isbn_lookup(c: Comic) -> dict:
    from ..services.isbn_lookup import detail

    return detail(c)


def open_library(library: Library | None) -> bool:
    """A library every signed-in user may see: switched on and not the Dump. The rest is the admin's."""
    return library is not None and not library.is_dump and bool(library.enabled)


def readable_by_all(c: Comic) -> bool:
    """0.46: a comic every signed-in user may open (detail, pages, download): not in the Dump, not in a
    switched-off library. The rest is the admin's."""
    return open_library(c.library)


def _caps(library) -> dict:
    from ..services.library_caps import capabilities

    return capabilities(library)


def comic_detail(c: Comic, progress: ReadProgress | None, prev_id: int | None, next_id: int | None, *,
                 admin: bool = True) -> dict:
    """admin: False for other users, who get no absolute path (0.46, like ``/libraries``)."""
    tags = defaultdict(list)
    for t in sorted(c.tags, key=lambda t: t.name.lower()):
        tags[t.kind].append(t.name)
    return comic_summary(c, progress) | {
        "path": c.path if admin else None,
        "original_name": c.original_name,
        "series_description": _series_text(c),
        "file_ext": c.file_ext,
        "file_size": c.file_size,
        "file_version": file_version(c),
        "quality": quality_dict(c),
        "sha256": c.full_hash,
        "original_sha256": _original_sha256(c),
        "month": c.month,
        "summary": c.summary,
        "tags": dict(tags),
        "creators": json.loads(c.creators_json or "{}"),
        "cv_issue_id": c.cv_issue_id,
        "cv_volume_id": c.cv_volume_id,
        "cv_url": c.cv_url,
        "meta_source": c.meta_source,
        "web_sources": json.loads(c.web_sources_json) if c.web_sources_json else None,  # 0.43: AI fields from the web
        "language_source": c.language_source,
        # 0.31: the ISBN read from the file (services/isbn.py), where it came from, other ISBNs found
        "isbn": c.isbn,
        "edition": c.edition,  # a book's edition out of its title (services/book_titles.py)
        "isbn_source": c.isbn_source,
        "isbn_alternates": json.loads(c.isbn_alternates or "[]"),
        "issn": c.issn,  # a magazine's ISSN read from its file (services/issn.py)
        "book_type": _book_type(c),  # 0.53: the admin's list (services/book_types.py); a format shows its book's
        "isbn_lookup": _isbn_lookup(c),  # 0.56: metadata by ISBN (services/isbn_lookup.py): who filled what
        "meta_checked_at": c.meta_checked_at.isoformat() + "Z" if c.meta_checked_at else None,
        "collected": {
            "status": c.collected_status,
            "issues": json.loads(c.collected_json or "[]"),
            "raw": c.collected_raw,
            "source": c.collected_source,
        },
        "cover_page": c.cover_page,
        "locked_fields": json.loads(c.locked_fields_json or "[]"),
        "unsure_fields": sorted(unsure_fields(c)),  # a book's names only a guess of the file name gave
        "library_name": c.library.name if c.library else None,
        "is_dump": bool(c.library and c.library.is_dump),
        # what may change the file (services/library_caps.py): an in-place library hides those actions
        "capabilities": _caps(c.library),
        "prev_id": prev_id,
        "next_id": next_id,
        "previews": previews.detail(c),  # "Allow spoilers": DB only, empty when off or not built yet
    }


def _is_manga(c: Comic) -> bool:
    return c.library is not None and c.library.kind == KIND_MANGA


def run_of(c: Comic):
    """The numbering a comic belongs to inside its series. Single issues: their run (ComicVine volume or
    ComicInfo volume), so "#5" of the 1963 run and "#5" of the 2018 run are different books. Numbered volumes
    (TPB, omnibus, manga volume) and everything in a manga library: one numbering (None)."""
    if _is_manga(c) or c.format in VOLUME_FORMATS:
        return None  # one numbering, whatever ComicVine volume each file was matched to
    return ("v", c.volume) if _fixed_volume(c) else c.cv_volume_id or ("v", c.volume)


def _fixed_volume(c: Comic) -> bool:
    """A volume's start year set for a creative run (services/creative_runs.py) or by the user: "2011 #1" and "2014 #1"
    of one series are two numberings whatever ComicVine volume each file was matched to."""
    return bool(c.volume and 1930 <= c.volume <= 2100
                and '"volume"' in (getattr(c, "locked_fields_json", None) or ""))


def _is_magazine(comics: list[Comic]) -> bool:
    return bool(comics) and comics[0].library is not None and comics[0].library.kind == KIND_MAGAZINE


def numbering(comics: list[Comic]) -> Callable[[Comic], object]:
    """``run_of`` for the comics of one series, told by all of them together: a magazine's numbers may start again every
    year (services/magazine_order.py), and a run of which ComicVine matched only a part is still one numbering
    (services/run_numbering.py)."""
    if _is_magazine(comics):
        by = magazine_order.numbering(comics)
        return lambda c: magazine_order.run_of(c, by)
    places: dict[float, list[Comic]] = defaultdict(list)  # issues and annuals count apart
    for c in comics:
        if run_of(c) is not None:
            places[FORMAT_ORDER.get(c.format, 0)].append(c)
    runs = {k: v for issues in places.values() for k, v in run_numbering.numbering(issues, run_of, _fixed_volume).items()}
    return lambda c: runs[id(c)] if id(c) in runs else run_of(c)


def series_order(comics: list[Comic]) -> list[Comic]:
    """Reading order inside a series (a magazine's: ``magazine_order.order``).

    Single issues of a comic: runs (``numbering``) are ordered by their first year,
    so "Amazing Spider-Man (1963)" comes before "(2018)"; inside a run by number. Issues come before TPBs,
    TPBs before omnibuses.
    Numbered volumes (TPB, omnibus, manga volume) and everything in a manga library have one numbering: they
    never split into runs (Dragon Ball Super v12-14 matched to another ComicVine volume stay between v11 and
    v15). A manga lists its volumes first, then the chapters.
    """
    if _is_magazine(comics):
        return magazine_order.order(comics)
    manga = _is_manga

    runs = numbering(comics)
    run_year: dict[object, int] = {}
    for c in comics:
        run = runs(c)
        if c.year and run is not None:
            run_year[run] = min(run_year.get(run, 9999), c.year)

    def key(c: Comic):
        run = runs(c)
        num = c.number_value if c.number_value is not None else math.inf
        return (
            (MANGA_FORMAT_ORDER if manga(c) else FORMAT_ORDER).get(c.format, 0),
            run_year.get(run, 9999) if run is not None else 0,
            str(run) if run is not None else "",
            num,
            c.year or 0,
            natural_key(c.file_name),
        )

    return sorted(comics, key=key)


def next_to_read(ordered: list[Comic], progress: dict[int, ReadProgress]) -> Comic | None:
    # A volume or issue read in one language is read: its copy in another language is not "next" (a series keeps
    # the same book in every language the user has). Any number, but only within one run: "#5" of the 1963 run
    # and "#5" of the 2018 run are different books, whatever their languages.
    magazine = _is_magazine(ordered)
    by = magazine_order.numbering(ordered) if magazine else None
    runs = None if magazine else numbering(ordered)

    def book(c: Comic) -> tuple | None:  # None: no number, no other file is the same book
        if magazine:
            return magazine_order.book_of(c, by)
        return None if c.number_value is None else (c.format, str(runs(c)), c.number_value, last_value(c))

    read_in: dict[tuple, set[str]] = {}
    for c in ordered:
        if c.language and progress.get(c.id) and progress[c.id].completed and (same := book(c)) is not None:
            read_in.setdefault(same, set()).add(c.language)

    def wanted(c: Comic) -> bool:
        p = progress.get(c.id)
        if p and p.completed:
            return False
        langs = read_in.get(book(c))
        return not (langs and c.language and c.language not in langs)

    last_done = -1
    for i, c in enumerate(ordered):
        p = progress.get(c.id)
        if p and p.completed:
            last_done = i
    for c in ordered[last_done + 1:]:
        if wanted(c):
            return c
    for c in ordered:
        if wanted(c):
            return c
    return None
