"""0.56 ("yearly goal and stats"): a user's reading year, from data the app really has.

- Finished books: ``ReadProgress.completed_at`` (older rows without it: ``updated_at``), one per book (a book's
  formats count once, ``Comic.book_id``), in the year asked, per month. This works back to the first progress ever
  saved.
- Pages, days read, the streak and the hours: the ``reading_days`` log (``services/reading_log.py``), which starts
  with 0.56; ``log_since`` tells the page from when. EPUB pages are estimates: the share of the book read times its
  text length in standard pages of 1800 characters (``fulltext.STANDARD_PAGE``), only for books the full-text index
  has read; the rest is counted as ``ebook_share`` (books' worth) and said so.
- Goal: ``reading_goals`` (books in a year; the Books libraries).

``kind`` picks the libraries: "book" (the default, what the goal counts), "comic", "manga", "artbook", or "all".
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import LIBRARY_KINDS, Comic, Library, ReadingDay, ReadingGoal, ReadProgress
from .reading_log import local

KINDS = (*LIBRARY_KINDS, "all")


def _libraries(kind: str):
    q = select(Library.id).where(Library.is_dump.is_(False))
    return q if kind == "all" else q.where(Library.kind == kind)


def finished(db: Session, user_id: int, year: int, kind: str = "book") -> list[dict]:
    """The books (comics) finished in ``year``, oldest first: the book's id and the local date."""
    when = func.coalesce(ReadProgress.completed_at, ReadProgress.updated_at)
    rows = db.execute(
        select(func.coalesce(Comic.book_id, Comic.id), when)
        .join(Comic, Comic.id == ReadProgress.comic_id)
        .where(ReadProgress.user_id == user_id, ReadProgress.completed.is_(True), Comic.trashed.is_(False),
               Comic.library_id.in_(_libraries(kind)),
               when >= datetime(year - 1, 12, 31), when < datetime(year + 1, 1, 2))  # widened: local time below
    ).all()
    first: dict[int, datetime] = {}
    for key, at in rows:
        at = local(at)
        if at.year == year and (key not in first or at < first[key]):
            first[key] = at
    return [{"id": k, "at": at.date().isoformat(), "month": at.month}
            for k, at in sorted(first.items(), key=lambda kv: kv[1])]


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
    from . import fulltext

    today = today or local(None).date()
    done = finished(db, user_id, year, kind)
    per_month = Counter(b["month"] for b in done)
    goal = db.get(ReadingGoal, (user_id, year))

    log_rows = db.execute(
        select(ReadingDay.day, ReadingDay.comic_id, ReadingDay.pages, ReadingDay.share, ReadingDay.hours,
               Comic.file_ext, Comic.page_count, Comic.text_chars)
        .join(Comic, Comic.id == ReadingDay.comic_id)
        .where(ReadingDay.user_id == user_id, Comic.library_id.in_(_libraries(kind)))
    ).all()
    since = db.scalar(select(func.min(ReadingDay.day)).where(ReadingDay.user_id == user_id))
    # the text length the scanner counted (every e-book type), the full-text index's where it has the book
    chars = {r.comic_id: r.text_chars for r in log_rows if r.share and r.text_chars}
    chars.update(fulltext.chars_of(sorted({r.comic_id for r in log_rows if r.share})))
    pages = estimated = 0.0
    share_left = 0.0  # e-book reading whose length is unknown (not indexed): books' worth
    pages_month: Counter = Counter()
    hours: Counter = Counter()
    days_this_year: set[str] = set()
    all_days: list[str] = []
    for r in log_rows:
        all_days.append(r.day)
        if not r.day.startswith(f"{year}-"):
            continue
        days_this_year.add(r.day)
        month = int(r.day[5:7])
        if r.pages:
            pages += r.pages
            pages_month[month] += r.pages
        if r.share:
            if r.comic_id in chars and not page_based_ext(r.file_ext):
                est = r.share * chars[r.comic_id] / fulltext.STANDARD_PAGE
                estimated += est
                pages_month[month] += est
            else:
                share_left += r.share
        for h in range(24):
            if r.hours and r.hours >> h & 1:
                hours[h] += 1
    current, longest = streaks(all_days, today)
    return {
        "year": year,
        "kind": kind,
        "goal": goal.books if goal is not None and goal.books > 0 else None,
        "finished": len(done),
        "finished_books": done,
        "per_month": [per_month.get(m, 0) for m in range(1, 13)],
        "pages": round(pages),
        "estimated_pages": round(estimated),
        "pages_per_month": [round(pages_month.get(m, 0)) for m in range(1, 13)],
        "ebook_share": round(share_left, 2),
        "days_read": len(days_this_year),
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
