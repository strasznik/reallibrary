"""0.56 (books part 1, cycles): book cycles ("Wiedźmin, tom 3", "Diuna 1-6").

A cycle is the existing ``Series`` of a Books library: every book already has a series (a book without one is its own
series, named after its title: the "stand-in"), its volume is ``Comic.number`` and the order is the series order. So
no parallel model: a Books series is a cycle when it is more than the stand-in of one book (a volume number, a name
other than the book's title, or several books). What 0.56 adds on the series: ``book_total`` (how many volumes the
cycle has) and ``book_total_source`` ("owner" = locked; "ai"; an outside source such as "isbn"), the missing volumes
and the next unread one.

Where a book's cycle comes from (lowest -> highest, as before): folders, file name (``books.parse_book_filename``:
"Author - Cycle 03 - Title", "Cycle, tom 3", 0.56: "Title (Cycle #3)", ranges "Diuna 1-6"), the file's metadata
(EPUB ``calibre:series`` / EPUB 3 ``belongs-to-collection`` + ``group-position``, FB2 ``sequence``), the sidecar, the
AI fill (only for a book without a cycle, existing cycle names first, ``existing_spelling``), the user (the editor
and the Dump lock "series_name" / "number"). The user's total is never overwritten.

For other parts (ISBN metadata): ``set_from_source(db, book, cycle=, volume=, total=, source=)`` writes a cycle,
volume and total as a non-user, unlocked value (only where the user set nothing and the book has no cycle yet).
"""

from __future__ import annotations

import logging
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, Comic, Library, Series
from .filename_parser import series_key

log = logging.getLogger(__name__)

OWNER, AI = "owner", "ai"
MAX_TOTAL = 500
FAR_VOLUME = 10
TOTAL_INVALID = "The number of volumes must be a whole number from 1 to 500, or empty"
_RANGE = re.compile(r"^\s*(\d{1,3})\s*[-–]\s*(\d{1,3})\s*$")


def volumes_of(number: str | None) -> list[int]:
    """Whole volumes a book's number covers: "3" -> [3], "1-6" -> [1..6] (an omnibus of a cycle), "2.5" / "" -> []."""
    if not number:
        return []
    text = str(number).strip()
    if (m := _RANGE.match(text)):
        a, b = int(m.group(1)), int(m.group(2))
        return list(range(a, b + 1)) if 1 <= a <= b <= MAX_TOTAL else []
    try:
        value = float(text)
    except ValueError:
        return []
    return [int(value)] if value >= 1 and value.is_integer() and value <= MAX_TOTAL else []


def stand_in(series_name: str | None, title: str | None) -> bool:
    """The series is only the book's own title (no cycle)."""
    return bool(series_name) and series_key(series_name or "") == series_key(title or "")


def has_cycle(book: Comic) -> bool:
    """The book is in a real cycle: a series name that is not only its own title (``stand_in``), nor empty."""
    return bool((book.series_name or "").strip()) and not stand_in(book.series_name, book.title)


def is_cycle(series: Series, books: list[Comic]) -> bool:
    if len(books) > 1 or series.book_total:
        return True
    return any(b.number or not stand_in(series.name, b.title) for b in books)


def ordered(books: list[Comic]) -> list[Comic]:
    def key(c: Comic):
        vols = volumes_of(c.number)
        first = vols[0] if vols else (c.number_value if c.number_value is not None else 10_000)
        return (first, c.year or 9999, (c.title or "").casefold(), c.id)

    return sorted(books, key=key)


def owned_volumes(series: Series, books: list[Comic]) -> set[int]:
    """The volumes on the shelf. A book without a number that is named like the cycle is its volume 1 ("Winter Gardens"
    next to "Winter Gardens 2"), unless another book is."""
    owned = {n for b in books for n in volumes_of(b.number)}
    if 1 not in owned and (owned or series.book_total) \
            and any(not b.number and stand_in(series.name, b.title) for b in books):
        owned.add(1)
    return owned


def missing(series: Series, books: list[Comic]) -> list[int]:
    """Volumes not on the shelf: every gap below the highest volume owned, and up to the total when it is known.
    Without a total, one or two books with high numbers (``FAR_VOLUME``: number 227 of a publisher's line) say nothing
    about the numbers before them."""
    owned, total = owned_volumes(series, books), series.book_total
    if not owned and not total:
        return []
    first = 1 if total or min(owned) <= FAR_VOLUME or len(owned) > 2 else min(owned)
    return [n for n in range(first, max([*owned, total or 0]) + 1) if n not in owned]


def placeholders(series: Series, books: list[Comic]) -> list[dict]:
    """The series page's grey placeholders for a cycle (services/missing.py shape, format "book")."""
    owned_top = max(owned_volumes(series, books), default=0)
    out = []
    for n in missing(series, books):
        out.append({"format": "book", "run": "", "run_year": None, "number": str(n), "number_value": float(n),
                    "label": f"Vol. {n}", "query": f"{series.name} {n}",
                    "source": "gap" if n < owned_top else "total"})
    return out


def next_unread(books: list[Comic], progress: dict) -> Comic | None:
    """The first volume in cycle order not finished (a book read in another language counts as read)."""
    done_vols = {n for b in books if (p := progress.get(b.id)) is not None and p.completed for n in volumes_of(b.number)}
    for b in ordered(books):
        p = progress.get(b.id)
        if p is not None and p.completed:
            continue
        vols = volumes_of(b.number)
        if vols and set(vols) <= done_vols:
            continue
        return b
    return None


def view(series: Series, books: list[Comic], progress: dict) -> dict:
    """What the series page shows for a Books series (database only)."""
    nxt = next_unread(books, progress)
    order = ordered(books)
    return {
        "is_cycle": is_cycle(series, books),
        "total": series.book_total,
        "total_source": series.book_total_source,
        "owned": len(owned_volumes(series, books)),
        "missing": missing(series, books),
        "next_id": nxt.id if nxt else None,
        "order": [b.id for b in order],
        "volumes": [{"id": b.id, "number": b.number, "title": b.title,
                     "read": bool((p := progress.get(b.id)) and p.completed)} for b in order],
    }


def valid_total(value) -> int | None:
    """A user's total: None (unknown) or 1..MAX_TOTAL; ValueError(TOTAL_INVALID) otherwise."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(TOTAL_INVALID)
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(TOTAL_INVALID) from None
    if n != value and str(n) != str(value).strip() or not 1 <= n <= MAX_TOTAL:
        raise ValueError(TOTAL_INVALID)
    return n


def set_total(series: Series, total: int | None, source: str) -> bool:
    """A cycle's total. The user's is locked (also "unknown": None by the user clears the lock, so the AI or an
    outside source may fill it later); any other source fills only an empty total that is not the user's."""
    if source == OWNER:
        series.book_total = total
        series.book_total_source = OWNER if total else None
        return True
    if not total or series.book_total_source == OWNER or series.book_total:
        return False
    if not 1 <= total <= MAX_TOTAL:
        return False
    series.book_total, series.book_total_source = int(total), source[:16]
    return True


def _books_library_ids(db: Session, *, everything: bool = True) -> list[int]:
    q = select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False))
    return list(db.scalars(q if everything else q.where(Library.enabled.is_(True))))


def cycle_names(db: Session, library_id: int | None = None, limit: int = 300, *, everything: bool = True) -> list[str]:
    """Names of the cycles in Books (a series holding a numbered book, or several books, or a name that is not its
    book's title), most books first: the AI's list to choose from, the Dump's suggestions. ``everything`` False:
    without switched-off libraries."""
    libs = [library_id] if library_id else _books_library_ids(db, everything=everything)
    if not libs:
        return []
    rows = db.execute(
        select(Series.id, Series.name, func.count(Comic.id), func.max(Comic.number), func.max(Comic.title),
               func.max(Series.book_total))
        .join(Comic, Comic.series_id == Series.id)
        .where(Series.library_id.in_(libs), Comic.book_id.is_(None), Comic.missing.is_(False))
        .group_by(Series.id)).all()
    out = [(n, name) for _, name, n, number, title, total in rows
           if n > 1 or number or total or not stand_in(name, title)]
    out.sort(key=lambda r: (-r[0], r[1].casefold()))
    return [name for _, name in out[:limit]]


def existing_spelling(comic: Comic, name: str) -> str:
    """The AI named a cycle: the spelling of the existing cycle of that key in the book's library, if any."""
    from sqlalchemy.orm import object_session

    try:
        db = object_session(comic)
    except Exception:  # noqa: BLE001 - a stand-in object in tests
        db = None
    if db is None or not name:
        return name
    key = series_key(name)
    for existing in cycle_names(db, comic.library_id):
        if series_key(existing) == key:
            return existing
    return name


def cycles_for_prompt(comic: Comic, limit: int = 120) -> list[str]:
    """The cycles the AI chooses from first (read through the comic's session; [] without one)."""
    from sqlalchemy.orm import object_session

    try:
        db = object_session(comic)
    except Exception:  # noqa: BLE001
        db = None
    return cycle_names(db, comic.library_id, limit) if db is not None else []


def apply_ai_total(db: Session, comic: Comic, data: dict) -> bool:
    """The AI fill's ``cycle_total`` for the book's cycle: only into an empty total that is not the user's, and only
    when the book is in a cycle (not its stand-in)."""
    try:
        total = int(data.get("cycle_total") or 0)
    except (TypeError, ValueError):
        return False
    series = db.get(Series, comic.series_id) if comic.series_id else None
    if series is None or total < 1 or stand_in(series.name, comic.title) and not comic.number:
        return False
    return set_total(series, total, AI)


def set_from_source(db: Session, book: Comic, *, cycle: str | None = None, volume: str | None = None,
                    total: int | None = None, source: str) -> list[str]:
    """An outside source (``source``: "isbn", ...) gives a book's cycle, volume and the cycle's total. Written as a
    non-user value: the cycle and volume only for a book still in its stand-in series (no cycle), never over the
    user's lock ("series_name" / "number"); the total only into an empty one that is not the user's. The book is
    put into the cycle's series at once (``library.assign_series``). Returns what was written."""
    from .filename_parser import number_value
    from .library import assign_series, locked_fields

    locked = locked_fields(book)
    filled: list[str] = []
    cycle = " ".join((cycle or "").split())[:255]
    if cycle and "series_name" not in locked and stand_in(book.series_name, book.title) \
            and series_key(cycle) != series_key(book.title or ""):
        book.series_name = existing_spelling(book, cycle)
        filled.append("cycle")
        vol = (volume or "").strip()[:32]
        if vol and "number" not in locked and not book.number:
            book.number, book.number_value, book.number_kind = vol, number_value(vol), "issue"
            filled.append("volume")
        if book.library is not None:
            assign_series(db, book, book.library)
    elif volume and "number" not in locked and not book.number and not stand_in(book.series_name, book.title):
        vol = volume.strip()[:32]
        book.number, book.number_value, book.number_kind = vol, number_value(vol), "issue"
        filled.append("volume")
    if total:
        db.flush()
        series = db.get(Series, book.series_id) if book.series_id else None
        if series is not None and not stand_in(series.name, book.title) and set_total(series, int(total), source):
            filled.append("total")
    db.flush()
    return filled
