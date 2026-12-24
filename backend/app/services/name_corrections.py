"""Corrections of stored values (services/corrections.py): comics and manga whose file name, title or pages today's
rules read better than the rules of the day they came in (services/volume_words.py, services/reading_direction.py).

* "file_names": the volume or chapter number, a range of them, the date, the series name and the format the file name
  gives now. Only where the stored value is the very one the older rules read from this name (``new_forms=False``), or
  nothing: a value of a ComicInfo.xml, a catalogue or a person differs from it and stays.
* "repeated_titles": a title that says nothing but the number ("v01", "Volume 4") goes.
* "strips_direction": a webtoon in a manga library, by its name or its stored page size, reads left to right.

A file waiting in the Dump counts too, unless it is proposed as another kind of item. What only the file itself can say
(ComicInfo ``<Manga>No``) is read when the file is read again.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (FMT_ATTACHMENT, FMT_BOOK, FMT_ISSUE, FMT_MANGA, FMT_OMNIBUS, FMT_TPB, KIND_COMIC, KIND_MANGA, Comic,
                      Library, OrganizeItem)
from . import corrections, reading_direction
from .books import file_stem
from .filename_parser import ParsedName, number_value, parse_filename, series_key
from .formats import collection_line, detect_format
from .volume_words import repeats_number

RANGE = "The file holds a range of numbers"
CHAPTER = "The file name says that this is a chapter"
NUMBER = "The file name says the number"
DATE = "The file name says the date"
OMNIBUS = "The file name says that several volumes are bound in one"
TITLE = "The title only repeats the number"
STRIPS = "The pages are strips of a webtoon, which reads left to right"

_COLUMNS = (Comic.id, Comic.file_name, Comic.original_name, Comic.series_name, Comic.number, Comic.number_kind,
            Comic.number_last, Comic.year, Comic.month, Comic.title, Comic.format, Comic.page_count, Comic.page_width,
            Comic.page_height, Comic.reading_direction, Comic.file_direction)


def _rows(db: Session, *where) -> Iterator:
    """Comics and manga (``kind``) with the columns the rules look at."""
    kind = func.coalesce(select(Library.kind).join(OrganizeItem, OrganizeItem.library_id == Library.id)
                         .where(OrganizeItem.comic_id == Comic.id, Comic.library.has(Library.is_dump.is_(True)))
                         .correlate(Comic).limit(1).scalar_subquery(), Library.kind).label("kind")
    return corrections.in_portions(db, select(*_COLUMNS, kind).join(Library, Library.id == Comic.library_id).where(
        kind.in_((KIND_COMIC, KIND_MANGA)), Comic.missing.is_(False), Comic.trashed.is_(False),
        Comic.book_id.is_(None), Comic.format.not_in((FMT_BOOK, FMT_ATTACHMENT)), *where), Comic.id)


def _label(row) -> str:
    return row.original_name or row.file_name


def _names(db: Session) -> Iterator[corrections.Fix]:
    for row in _rows(db):
        name = row.original_name or row.file_name  # the name it came with says more than the one the app gave it
        now = parse_filename(name)
        fix = _reading(row, name, now)
        if fix:
            new, reason = fix
            yield corrections.Fix("comic", row.id, _label(row), {field: getattr(row, field) for field in new}, new, reason)


def _reading(row, name: str, now: ParsedName) -> tuple[dict, str] | None:
    """What the name says now and the older rules did not read, with the reason for the most telling part."""
    if not now.series:
        return None  # only a number: the folder named the series, the older rules read that too
    numbered = now.number and (now.number, now.number_kind, now.last) != (row.number, row.number_kind, row.number_last)
    dated, fmt = now.year is not None and row.year is None, _format(row, name, now)
    if not (numbered or dated or fmt):
        return None
    before = parse_filename(name, new_forms=False)
    new, reason = {}, ""
    if dated and before.year is None:
        new, reason = {"year": now.year}, DATE
        if now.month and row.month is None:
            new["month"] = now.month
    if fmt:
        new["format"], reason = fmt, OMNIBUS if fmt == FMT_OMNIBUS else CHAPTER
        if fmt == FMT_ISSUE and row.number_kind != "chapter":
            new["number_kind"] = "chapter"
    if numbered and row.number == before.number:
        read = {"number": now.number} if row.number != now.number else {}
        if now.number_kind != row.number_kind == before.number_kind:
            read["number_kind"] = now.number_kind
        if now.last and row.number_last is None:
            read["number_last"] = now.last
        if read:
            reason = RANGE if "number_last" in read else reason or NUMBER
            if series_key(before.series) == series_key(row.series_name or "") != series_key(now.series):
                read["series_name"] = now.series
            new |= read
    return (new, reason) if new else None


def _format(row, name: str, now: ParsedName) -> str | None:
    """A chapter filed as a volume by its length, a book of several volumes filed as one: the format by today's rule."""
    if row.kind != KIND_MANGA or row.format not in (FMT_MANGA, FMT_TPB, FMT_OMNIBUS):
        return None
    if now.number_kind != "chapter" and now.format_hint is None or number_value(now.number) != number_value(row.number):
        return None
    fmt = detect_format(page_count=row.page_count or 0, filename_hint=now.format_hint, comicinfo_format=None,
                        number=now.number, number_kind=now.number_kind, manga=True, line=collection_line(name),
                        pack=bool(now.last))
    return fmt if fmt != row.format and fmt in (FMT_ISSUE, FMT_OMNIBUS) else None


def _titles(db: Session) -> Iterator[corrections.Fix]:
    for row in _rows(db, Comic.title.is_not(None), Comic.title != "", Comic.number.is_not(None)):
        if repeats_number(row.title, row.number, row.series_name):
            yield corrections.Fix("comic", row.id, _label(row), {"title": row.title}, {"title": None}, TITLE)


def _directions(db: Session) -> Iterator[corrections.Fix]:
    for row in _rows(db, Library.kind == KIND_MANGA, Comic.reading_direction == "rtl", Comic.file_direction.is_(None)):
        name = row.original_name or row.file_name
        if reading_direction.of_file(None, file_stem(name), parse_filename(name).series, row.page_width,
                                     row.page_height) == "ltr":
            yield corrections.Fix("comic", row.id, _label(row), {"file_direction": None, "reading_direction": "rtl"},
                                  {"file_direction": "ltr", "reading_direction": "ltr"}, STRIPS)


corrections.register(corrections.Kind(
    "file_names", "Numbers, dates and formats from file names",
    "Volume and chapter words of other languages, ranges such as c001-010, dates in square brackets, long chapters "
    "filed as volumes. Values from a ComicInfo.xml, a catalogue or your own edits stay.", _names, order=40))
corrections.register(corrections.Kind(
    "repeated_titles", "Titles that only repeat the number",
    "\"v01\" or \"Volume 4\" as the title of volume 1 or 4: the title becomes empty.", _titles, order=60))
corrections.register(corrections.Kind(
    "strips_direction", "Webtoons read left to right",
    "Files of a manga library whose pages are tall strips.", _directions, order=70))
