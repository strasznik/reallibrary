"""0.56 ("yearly goal and stats"): a user's reading year, from data the app really has.

- Finished books: ``ReadProgress.completed_at`` (older rows without it: ``updated_at``), one per book (a book's
  formats count once, ``Comic.book_id``), in the year asked, per month. This works back to the first progress ever
  saved.
- Pages, days read, the streak and the hours: the ``reading_days`` log (``services/reading_log.py``), which starts
  with 0.56; ``log_since`` tells the page from when. EPUB pages are estimates: the share of the book read times its
  text length in standard pages of 1800 characters (``fulltext.STANDARD_PAGE``), only for books the full-text index
  has read; the rest is counted as ``ebook_share`` (books' worth) and said so.
- Goal: ``reading_goals`` (books in a year; the Books libraries).

What was read stays read: a book in the trash counts, and before a row goes for good (the trash emptied, a missing file
forgotten, its library removed) ``keep`` adds its days and its finished date to ``reading_past``, sums per day that do
not say of which book. "Mark as unread" takes a finished book back as long as it is there.

``kind`` picks the libraries: "book" (the default, what the goal counts), "comic", "manga", "artbook", or "all".
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import LIBRARY_KINDS, Comic, Library, ReadingDay, ReadingGoal, ReadingPast, ReadProgress
from .reading_log import local

KINDS = (*LIBRARY_KINDS, "all")
_BOOK = func.coalesce(Comic.book_id, Comic.id)  # one id for all files of a book
_FINISHED_AT = func.coalesce(ReadProgress.completed_at, ReadProgress.updated_at)


def _of(kind: str) -> tuple:
    return (Library.is_dump.is_(False),) if kind == "all" else (Library.is_dump.is_(False), Library.kind == kind)


def finished(db: Session, user_id: int, year: int, kind: str = "book") -> list[dict]:
    """The books (comics) finished in ``year``, oldest first: the book's id and the local date."""
    rows = db.execute(
        select(_BOOK, _FINISHED_AT)
        .join(Comic, Comic.id == ReadProgress.comic_id).join(Library, Library.id == Comic.library_id)
        .where(ReadProgress.user_id == user_id, ReadProgress.completed.is_(True), *_of(kind),
               _FINISHED_AT >= datetime(year - 1, 12, 31),
               _FINISHED_AT < datetime(year + 1, 1, 2))  # widened: local time below
    ).all()
    first: dict[int, datetime] = {}
    for key, at in rows:
        at = local(at)
        if at.year == year and (key not in first or at < first[key]):
            first[key] = at
    return [{"id": k, "at": at.date().isoformat(), "month": at.month}
            for k, at in sorted(first.items(), key=lambda kv: kv[1])]


@dataclass
class _Day:
    """What a user read on one day, of one book or of all that are gone."""

    user_id: int
    day: str
    kind: str
    pages: int
    estimated: float
    share: float
    hours: int


def _days(db: Session, *where) -> list[_Day]:
    from . import fulltext

    rows = db.execute(
        select(ReadingDay.user_id, ReadingDay.day, ReadingDay.comic_id, ReadingDay.pages, ReadingDay.share,
               ReadingDay.hours, Comic.file_ext, Comic.text_chars, Library.kind)
        .join(Comic, Comic.id == ReadingDay.comic_id).join(Library, Library.id == Comic.library_id).where(*where)
    ).all()
    # the text length the scanner counted (every e-book type), the full-text index's where it has the book
    chars = {r.comic_id: r.text_chars for r in rows if r.share and r.text_chars}
    chars.update(fulltext.chars_of(sorted({r.comic_id for r in rows if r.share})))
    out = []
    for r in rows:
        share, estimated = r.share or 0.0, 0.0
        if share and r.comic_id in chars and not page_based_ext(r.file_ext):
            share, estimated = 0.0, share * chars[r.comic_id] / fulltext.STANDARD_PAGE
        out.append(_Day(r.user_id, r.day, r.kind, r.pages or 0, estimated, share, r.hours or 0))
    return out


def keep(db: Session, comic_ids: Iterable[int]) -> None:
    """These rows are about to go for good: what the users read of them stays in their numbers (``ReadingPast``). A
    finished book another file of which stays finished is still counted there. The caller commits, with the deletion."""
    ids = sorted(comic_ids)
    going = set(ids)
    past: dict[tuple[int, str, str], ReadingPast] = {}

    def row(user_id: int, day: str, kind: str) -> ReadingPast:
        key = (user_id, day, kind)
        if key not in past:
            found = db.get(ReadingPast, key)
            if found is None:
                found = ReadingPast(user_id=user_id, day=day, kind=kind, finished=0, pages=0, estimated=0.0, share=0.0,
                                    hours=0)
                db.add(found)
            past[key] = found
        return past[key]

    first: dict[tuple[int, int], tuple[datetime, str]] = {}  # (user, book) -> finished when, in which kind of library
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for d in _days(db, ReadingDay.comic_id.in_(part), *_of("all")):
            sums = row(d.user_id, d.day, d.kind)
            sums.pages += d.pages
            sums.estimated += d.estimated
            sums.share += d.share
            sums.hours |= d.hours
        for user_id, book_id, at, kind in db.execute(
                select(ReadProgress.user_id, _BOOK, _FINISHED_AT, Library.kind)
                .join(Comic, Comic.id == ReadProgress.comic_id).join(Library, Library.id == Comic.library_id)
                .where(ReadProgress.comic_id.in_(part), ReadProgress.completed.is_(True), *_of("all"))):
            if (user_id, book_id) not in first or at < first[user_id, book_id][0]:
                first[user_id, book_id] = (at, kind)
    books = sorted({book_id for _user, book_id in first})
    for i in range(0, len(books), 500):
        for user_id, book_id, comic_id in db.execute(
                select(ReadProgress.user_id, _BOOK, Comic.id).join(Comic, Comic.id == ReadProgress.comic_id)
                .where(_BOOK.in_(books[i:i + 500]), ReadProgress.completed.is_(True))):
            if comic_id not in going:
                first.pop((user_id, book_id), None)
    for (user_id, _book), (at, kind) in first.items():
        row(user_id, local(at).date().isoformat(), kind).finished += 1
    db.flush()


def keep_library(db: Session, library_id: int) -> None:
    """``keep`` for every row of a library that is about to go."""
    keep(db, db.scalars(select(Comic.id).where(
        Comic.library_id == library_id, or_(Comic.id.in_(select(ReadProgress.comic_id)),
                                            Comic.id.in_(select(ReadingDay.comic_id))))).all())


def streaks(days: list[str], today: date) -> tuple[int, int]:
    """(current, longest) runs of consecutive days. The current run counts up to today, or up to yesterday when
    nothing was read yet today (the streak is not lost before the day is over)."""
    have = sorted({date.fromisoformat(d) for d in days})
    longest = run = 0
    prev = None
    for d in have:
        run = run + 1 if prev is not None and d - prev == timedelta(days=1) else 1
        longest = max(longest, run)
        prev = d
    present = set(have)
    current = 0
    cursor = today if today in present else today - timedelta(days=1)
    while cursor in present:
        current += 1
        cursor -= timedelta(days=1)
    return current, longest


def summary(db: Session, user_id: int, year: int, kind: str = "book", today: date | None = None) -> dict:
    today = today or local(None).date()
    done = finished(db, user_id, year, kind)
    per_month = Counter(b["month"] for b in done)
    goal = db.get(ReadingGoal, (user_id, year))

    past = db.scalars(select(ReadingPast).where(
        ReadingPast.user_id == user_id, *(() if kind == "all" else (ReadingPast.kind == kind,)))).all()
    gone = 0  # finished, and no longer in the app
    for r in past:
        if r.finished and r.day.startswith(f"{year}-"):
            gone += r.finished
            per_month[int(r.day[5:7])] += r.finished
    log = [d for d in (*_days(db, ReadingDay.user_id == user_id, *_of(kind)), *past) if d.pages or d.estimated or d.share]
    since = min((day for day in (
        db.scalar(select(func.min(ReadingDay.day)).where(ReadingDay.user_id == user_id)),
        db.scalar(select(func.min(ReadingPast.day)).where(ReadingPast.user_id == user_id, or_(
            ReadingPast.pages > 0, ReadingPast.estimated > 0, ReadingPast.share > 0)))) if day), default=None)
    pages = estimated = 0.0
    share_left = 0.0  # e-book reading whose length is unknown (not indexed): books' worth
    pages_month: Counter = Counter()
    hours_of: Counter = Counter()  # day -> its hours, a bit each
    all_days: list[str] = []
    for d in log:
        all_days.append(d.day)
        if not d.day.startswith(f"{year}-"):
            continue
        pages += d.pages
        estimated += d.estimated
        share_left += d.share
        pages_month[int(d.day[5:7])] += d.pages + d.estimated
        hours_of[d.day] |= d.hours
    hours = Counter(h for bits in hours_of.values() for h in range(24) if bits >> h & 1)
    current, longest = streaks(all_days, today)
    return {
        "year": year,
        "kind": kind,
        "goal": goal.books if goal is not None and goal.books > 0 else None,
        "finished": len(done) + gone,
        "finished_books": done,
        "per_month": [per_month.get(m, 0) for m in range(1, 13)],
        "pages": round(pages),
        "estimated_pages": round(estimated),
        "pages_per_month": [round(pages_month.get(m, 0)) for m in range(1, 13)],
        "ebook_share": round(share_left, 2),
        "days_read": len(hours_of),
        "streak": current,
        "longest_streak": longest,
        # how many days of the year had progress saved in each local hour (0-23); empty when nothing was logged
        "hours": [hours.get(h, 0) for h in range(24)] if hours else [],
        "log_since": since,
        "today": today.isoformat(),
    }


def page_based_ext(ext: str | None) -> bool:
    """``reading_log.page_based`` for a file extension."""
    from .reading_log import EBOOK_EXTS

    return (ext or "").lower() not in EBOOK_EXTS


def set_goal(db: Session, user_id: int, year: int, books: int) -> ReadingGoal | None:
    """``books`` 0 = no goal for that year. The caller commits."""
    row = db.get(ReadingGoal, (user_id, year))
    if books <= 0:
        if row is not None:
            db.delete(row)
        return None
    if row is None:
        row = ReadingGoal(user_id=user_id, year=year, books=books)
        db.add(row)
    row.books = books
    return row
