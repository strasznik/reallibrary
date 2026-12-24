"""Corrections of stored values, reviewed by the administrator (Admin -> Tools -> Corrections).

When a rule of the app gets better, items filed before keep the value the old rule gave them. A provider looks at the
stored rows with today's rules and proposes a correction for each value they read differently; nothing changes until
the administrator applies it, every applied correction keeps the old value and can be undone, and a value somebody
changed since the proposal (or since the correction, for an undo) is left alone.

A provider is a function ``propose(db)`` that yields ``Fix`` objects, registered with ``register``. It only reads the
database (no file, no network, no AI): the list is built on request.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

ENTITIES = ("comic", "series", "audiobook", "course")


@dataclass(frozen=True)
class Fix:
    """One proposed correction of one row: every field of ``old`` as it is stored now, and its value in ``new``
    (None: cleared). The values are JSON: strings, numbers, lists, dicts, None. ``sure`` = ticked when the list opens:
    False for a doubtful one and for a field the user locked. ``reason``: a short English sentence, translated by the
    interface. ``kept``: only in the fix given to a kind's ``undo``: what its ``apply`` returned."""

    entity: str
    entity_id: int
    label: str
    old: dict
    new: dict
    reason: str
    sure: bool = True
    kept: dict | None = None


@dataclass(frozen=True)
class Kind:
    """What a provider corrects: ``label`` and ``hint`` are shown in the interface (English, translated there).
    ``apply(db, fix)`` and ``undo(db, fix)`` write more than the columns named in ``old`` / ``new`` (links, other
    tables); without them the columns are written as they are. ``apply`` may return a JSON dict: it is stored with the
    correction and given to ``undo`` as ``fix.kept``. Neither commits; both may refuse with a ValueError (its message is
    shown).

    ``current(db, fix)`` returns the values stored now for the fields of ``fix.old``, written the same way; without it
    the columns are read. It is needed when a field is no column of the entity (tags as ``{"tags": [sorted names]}``,
    the titles of an audiobook's tracks). A correction is applied only while ``current`` equals ``fix.old`` and undone
    only while it equals ``fix.new``."""

    key: str
    label: str
    hint: str
    propose: Callable[[Session], Iterable[Fix]]
    apply: Callable[[Session, Fix], dict | None] | None = None
    undo: Callable[[Session, Fix], None] | None = None
    order: int = field(default=100)
    current: Callable[[Session, Fix], dict] | None = None


KINDS: dict[str, Kind] = {}


def register(kind: Kind) -> Kind:
    KINDS[kind.key] = kind
    return kind
