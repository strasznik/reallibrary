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
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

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
