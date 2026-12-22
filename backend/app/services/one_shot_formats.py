"""Numbered issues stored as one-shots: the Dump gave every new file of a title the format its library series held most
of, so one real special ("Example Hero (1982)") made the whole run after it one-shots. ``organizer.keeps_own_format``
stops that; ``fix`` moves the comics stored before, once (``main._one_shot_issues_once``).

Only what is plain: a comics library, the format not locked, a number of its own, no "one-shot" in the file name, and at
least two such files with different numbers in one series. The database and the sidecars; no file moves."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import FMT_ISSUE, FMT_ONE_SHOT, KIND_COMIC, Comic, Library
from .formats import name_format
from .library import locked_fields


def candidates(db: Session) -> list[Comic]:
    rows = db.scalars(select(Comic).join(Library, Library.id == Comic.library_id).where(
        Library.is_dump.is_(False), Library.kind == KIND_COMIC, Comic.format == FMT_ONE_SHOT,
        Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None), Comic.special.is_(False),
        Comic.series_id.is_not(None), Comic.number_value.is_not(None)).order_by(Comic.id))
    held: dict[int, list[Comic]] = defaultdict(list)
    for comic in rows:
        if "format" not in locked_fields(comic) and name_format(comic.original_name or comic.file_name) != FMT_ONE_SHOT:
            held[comic.series_id].append(comic)
    return [c for comics in held.values() if len({x.number_value for x in comics}) > 1 for c in comics]


def fix(db: Session) -> list[int]:
    """Makes ``candidates`` issues; the caller commits and rewrites their sidecars."""
    found = candidates(db)
    for comic in found:
        comic.format = FMT_ISSUE
    return [c.id for c in found]
