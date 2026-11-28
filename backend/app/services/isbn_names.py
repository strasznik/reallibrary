"""0.30: names of books that carry an ISBN ("Robo Pals Stats and Facts (9780000000019)").

Up to 0.29 a book's file name went into its title and series as written, ISBN included. ``clean_names`` takes a
valid ISBN in brackets out of the titles and series names of the Books libraries (database only: no file is
renamed, no sidecar written) and keeps it as the book's ISBN. Names the user edited are left alone: a comic's
locked "title" / "series_name", a series renamed by hand (``Series.name_locked``). Each change is logged.
"""

import logging

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, Comic, Library, Series
from .books import normalize_isbn, strip_isbn
from .filename_parser import series_key
from .library import locked_fields

log = logging.getLogger(__name__)


def _bracketed(column):
    return or_(column.like("%(%"), column.like("%[%"))


def clean_names(db: Session) -> int:
    """Strips bracketed ISBNs from book titles and series names; returns how many rows changed."""
    books = select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False))
    changed = 0
    # series first: a series whose cleaned name another series has already keeps its key (the two stay apart),
    # and then its comics keep their series name too (0.32: a cleaned name would re-attach them to the other
    # series on the next assign_series)
    kept_apart: set[int] = set()
    for series in db.scalars(select(Series).where(Series.library_id.in_(books), Series.name_locked.is_(False),
                                                  _bracketed(Series.name))):
        new, isbn = strip_isbn(series.name, trailing=False)
        if not isbn or not new:
            continue
        suffix = series.key.partition("@")[2]
        key = series_key(new) + (f"@{suffix}" if suffix else "")
        taken = db.scalar(select(Series.id).where(Series.library_id == series.library_id, Series.key == key,
                                                  Series.id != series.id))
        log.info("ISBN %s taken out of the name of series=%s: %r -> %r", isbn, series.id, series.name, new)
        series.name = new
        if taken:  # another series of that name already: the name changes, the two stay apart
            kept_apart.add(series.id)
        else:
            series.key = key
        changed += 1
    comics = db.scalars(select(Comic).where(Comic.library_id.in_(books),
                                            or_(_bracketed(Comic.title), _bracketed(Comic.series_name))))
    for comic in comics:
        locked = locked_fields(comic)
        found: str | None = None
        for field in ("title", "series_name"):
            value = getattr(comic, field)
            if not value or field in locked:
                continue
            new, isbn = strip_isbn(value, trailing=False)
            if field == "series_name" and comic.series_id in kept_apart:
                found = found or isbn
                continue  # its series kept its key: so does the comic's series name
            if isbn and new:
                log.info("ISBN %s taken out of the %s of comic=%s: %r -> %r", isbn, field, comic.id, value, new)
                setattr(comic, field, new)
                found = found or isbn
        if found:
            if not comic.isbn and "isbn" not in locked:
                comic.isbn = found
            changed += 1
    if changed:
        db.flush()
    return changed


def isbn13_everywhere(db: Session) -> int:
    """0.31: ISBNs are stored as ISBN-13. A 10-digit ISBN stored by 0.30 becomes its ISBN-13 (database only; an
    invalid value is dropped). Returns how many rows changed; a quick no-op once done."""
    from sqlalchemy import func

    changed = 0
    for comic in db.scalars(select(Comic).where(Comic.isbn.is_not(None), func.length(Comic.isbn) != 13)):
        new = normalize_isbn(comic.isbn)
        log.info("ISBN of comic=%s stored as ISBN-13: %r -> %r", comic.id, comic.isbn, new)
        comic.isbn = new
        changed += 1
    if changed:
        db.flush()
    return changed
