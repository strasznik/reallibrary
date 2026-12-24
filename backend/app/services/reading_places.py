"""Whose place counts when an item is open on two devices: one rule for comics and books, audiobooks, videos, podcasts,
Watch later and articles.

A live save carries no time and wins, which is right for the device the user reads on and wrong for one that was left
open: a comic open on a tablet since yesterday would take back everything read on the phone. So a reader says which
place it started from (``based_on``): the ``updated_at`` the app gave with the place it opened at, or with the answer
to its own last save; "" when there was no place yet. When the stored place is newer than that, another device moved
it in the meantime. The save is then not taken: the answer carries the stored place with ``kept`` and ``elsewhere``,
and the reader asks the user (frontend/src/placeKeeper.ts). "Stay here" saves again, started from that newer place.

Without ``based_on`` everything is as it was: older clients, e-readers (KOSync, CrossPoint, OPDS page streams), a tick
in a list, and a save sent late from a device's offline queue, which says how old it is (``age``) and loses to
anything newer.

A finished item opens at its beginning. Read on again, it stays finished and opens where that reading stopped
(``read_again``, sent as ``again`` with the place).

A file replaced by one with fewer pages takes the places beyond its end along (``fit_pages``): an unfinished item
never becomes a finished one that way.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from sqlalchemy import select

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from ..models import Comic

# what a save says about the place it started from; None: nothing (the field was left out)
StartedFrom = datetime | Literal[""] | None

# what the answer to a save that was not taken says, beside the stored place
ELSEWHERE = {"kept": True, "elsewhere": True}


def stamp(at: datetime | None) -> str | None:
    """A stored time (naive UTC) as the app sends it, and as ``based_on`` brings it back."""
    return at.isoformat() + "Z" if at else None


def read_again(completed: bool, completed_at: datetime | None, updated_at: datetime | None) -> bool:
    """Whether a finished item was read on after it was finished (both times are set together when it is finished)."""
    return bool(completed and completed_at and updated_at and updated_at > completed_at + timedelta(seconds=1))


def moved_elsewhere(stored_at: datetime | None, based_on: StartedFrom) -> bool:
    """Whether the stored place (None: there is none) was saved after the one this save started from."""
    if based_on is None or stored_at is None:
        return False
    if based_on == "":
        return True
    if based_on.tzinfo is not None:
        based_on = based_on.astimezone(UTC).replace(tzinfo=None)
    return stored_at > based_on


def fit_pages(db: Session, comic: Comic, before: int) -> None:
    """The item's file has another number of pages now (``before``: how many it had). A place that would be its last page
    or past it moves to the same share of the new file, still before the last page; one inside the new file stays, and
    so does the time it was saved: nobody read on. An e-book's chapters have no such last page: only a chapter past
    the end moves, without the position inside it."""
    from ..models import ReadProgress
    from .reading_log import page_based

    now, pages = comic.page_count, page_based(comic)
    if not 0 < now < before:
        return
    first = now - 1 if pages else now
    for p in db.scalars(select(ReadProgress).where(ReadProgress.comic_id == comic.id, ReadProgress.page >= first)):
        if p.completed:
            p.page = now - 1
            continue
        p.page = max(0, min(round(p.page * now / before), now - 2 if pages else now - 1))
        if not pages:
            p.location = None  # the reader opens at the share of the book, else at the chapter
