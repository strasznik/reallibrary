"""0.56 ("reading stats"): a per-day log of reading, the only reading history the app keeps.

``ReadProgress`` holds the last position per user and comic, ``kosync_progress`` the last thing a device sent: neither
says when or how much was read. From 0.56 every saved position adds to one ``reading_days`` row per user, local day
and comic (``note``):

- ``pages``: pages gone forward in a page-based file (comics, manga, PDF and CBZ books). Going back counts nothing.
- ``share``: the part of an e-book gone forward, from its percentage (the EPUB reader's, a KOReader device's). An EPUB
  has no pages (``ReadProgress.page`` is its chapter): the stats page turns ``share`` into estimated standard pages
  only when the book's text length is known (``fulltext``).
- ``hours``: a bit per local hour in which progress was saved (when reading happened, as far as saves show it).

A save that goes nowhere forward (opening a book, going back, the same place again) adds no row: a day on the log is a
day on which something was read.

"Mark as read" is not reading: it logs nothing (the finished date comes from ``ReadProgress.completed_at``). Progress
sent later from offline reading carries its own time (``at``) and goes to that day. Days and hours are the server's
local time (the container's ``TZ``, e.g. Europe/Berlin).
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Comic, ReadingDay, ReadProgress

EBOOK_EXTS = (".epub", ".kepub", ".mobi", ".azw", ".azw3", ".fb2", ".prc", ".pdb")


def page_based(comic: Comic) -> bool:
    return (comic.file_ext or "").lower() not in EBOOK_EXTS


def local(at: datetime | None) -> datetime:
    """A stored time (naive UTC) or now, in the server's local time."""
    if at is None:
        return datetime.now().astimezone()
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at.astimezone()


def share_of(comic: Comic, p: ReadProgress, page: int, completed: bool) -> float | None:
    """The percentage for a position saved without one: the stored one belongs to the place left behind, and an e-reader
    (KOSync) would be sent back there. Page-based files: from the page; an e-book: unknown (None) until the next save
    that says it. Progress that never had a percentage gets none."""
    if p.percentage is None:
        return None
    if completed:
        return 1.0
    return (page + 1) / comic.page_count if page_based(comic) and comic.page_count else None


def part_read(comic: Comic, p: ReadProgress) -> float | None:
    """How far a stored place is through its file (0..1), as far as it says; None: not started, or nothing to tell."""
    if p.completed:
        return 1.0
    if p.percentage is not None:
        return p.percentage or None
    if not p.page or not comic.page_count:
        return None
    return min(1.0, (p.page + 1 if page_based(comic) else p.page) / comic.page_count)


def place_at(comic: Comic, share: float) -> int:
    """The page (an e-book's chapter) that far through a file, for a place known only as a percentage."""
    count = max(comic.page_count or 0, 1)
    return min(count - 1, int(share * count))


def note(db: Session, user_id: int, comic: Comic, *, before_page: int | None, before_share: float | None,
         page: int | None, share: float | None, at: datetime | None = None) -> ReadingDay | None:
    """Add one saved position to the day's row. ``before_*``: the position before this save (None = none yet; a page
    without a share: a place whose percentage is not known, ``share_of``). The caller commits (with the progress
    itself)."""
    when = local(at)
    pages = 0.0
    gained = 0.0
    if page_based(comic):
        if page is not None:
            pages = min(max(0, page - (before_page or 0)), max(comic.page_count, 1))
    elif share is not None:
        if before_share is None and before_page is not None:  # what the log has already counted is not read again
            with db.no_autoflush:
                before_share = db.scalar(select(func.sum(ReadingDay.share)).where(
                    ReadingDay.user_id == user_id, ReadingDay.comic_id == comic.id))
        gained = max(0.0, min(1.0, share) - (before_share or 0.0))
    if pages <= 0 and gained <= 0:
        return None  # opened, gone back, or the same place: no reading to count (and no day for the streak)
    day = when.date().isoformat()
    with db.no_autoflush:  # the caller's progress row may still be half set (its defaults come at the INSERT)
        row = db.get(ReadingDay, (user_id, day, comic.id))
    if row is None:
        row = ReadingDay(user_id=user_id, day=day, comic_id=comic.id, pages=0, share=0.0, hours=0)
        db.add(row)
    row.pages = int(row.pages or 0) + int(pages)
    row.share = min(1.0, float(row.share or 0.0) + gained)
    row.hours = int(row.hours or 0) | (1 << when.hour)
    return row


def finish_book(db: Session, user_id: int, comic: Comic, when: datetime) -> None:
    """``comic`` was read to its end at ``when``: when it is another format of a book, the book counts as read (in the
    app and on an e-reader alike)."""
    if not comic.book_id:
        return
    book = db.get(ReadProgress, (user_id, comic.book_id))
    if book is None:
        book = ReadProgress(user_id=user_id, comic_id=comic.book_id, page=0)
        db.add(book)
    if not book.completed:
        book.completed, book.completed_at = True, when
        book.updated_at = max(book.updated_at or when, when)
