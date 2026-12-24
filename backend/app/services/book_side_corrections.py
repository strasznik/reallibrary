"""Corrections of books whose own row does not say what the user typed (services/corrections.py). In older versions
a correction stayed on the file that was the book's main one when it was made; when another file took its place (a better
format, an EPUB copy, a trip to the trash), the book went back to what the new file says of itself. What the user locked
on such a side file and the book says otherwise is listed; since then it goes along (``book_marks.hand_over``).

Ticked only where the book has no value of its own. A value it has may be the better one: the file was linked to another
book later, or the user typed it anew. A fact the user locked on the book itself is never listed.

Applying writes the value as the item editor does and locks it on the book, as the user had it; the undo takes both back.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..models import KIND_BOOK, ROLE_FORMAT, Comic, Library
from . import correction_writes as writes
from . import corrections
from .book_marks import TAG_LOCKS
from .library import get_or_create_tag, lock, locked_fields
from .tag_links import AUTO, MANUAL, mark, sources_of

TYPED = "You corrected this on another file of the book"

FACTS = {  # lock -> the columns it holds
    "title": ("title",), "creators": ("creators_json",), "series_name": ("series_name",), "number": ("number",),
    "volume": ("volume",), "year": ("year",), "month": ("month",), "publisher_name": ("publisher_name",),
    "summary": ("summary",), "language": ("language",), "isbn": ("isbn",), "issn": ("issn",), "edition": ("edition",),
    "book_type": ("book_type",),
}
TAGS = {"genres": "genre", "tags": "tag"}  # field -> the kind of its tags


def _names(comic: Comic, kind: str) -> list[str]:
    return sorted(t.name for t in comic.tags if t.kind == kind)


def _value(comic: Comic, field: str):
    return _names(comic, TAGS[field]) if field in TAGS else getattr(comic, field)


def _held(comic: Comic) -> set[str]:
    """The fields the user decided on this file."""
    locks = locked_fields(comic)
    held = {column for name in locks & set(FACTS) for column in FACTS[name]}
    return held | {field for field, kind in TAGS.items()
                   if any(TAG_LOCKS[name] in (None, kind) for name in locks & set(TAG_LOCKS))}


def _propose(db: Session) -> Iterator[corrections.Fix]:
    from .book_authors import book_names
    from .book_cycles import stand_in

    sides = defaultdict(list)
    for side in db.scalars(select(Comic).join(Library, Library.id == Comic.library_id).where(
            Library.kind == KIND_BOOK, Library.is_dump.is_(False), Comic.book_id.is_not(None),
            Comic.file_role == ROLE_FORMAT, Comic.locked_fields_json != "[]", Comic.trashed.is_(False),
            Comic.missing.is_(False)).options(selectinload(Comic.tags)).order_by(Comic.updated_at.desc(), Comic.id)):
        if _held(side):
            sides[side.book_id].append(side)  # what was typed last counts
    for book in db.scalars(select(Comic).where(Comic.id.in_(sides), Comic.trashed.is_(False), Comic.missing.is_(False))
                           .options(selectinload(Comic.tags)).order_by(Comic.id)):
        seen = _held(book)
        for side in sides[book.id]:
            for field in sorted(_held(side) - seen):
                seen.add(field)
                old, new = _value(book, field), _value(side, field)
                if old == new or field == "creators_json" and book_names(book) == book_names(side) \
                        or field == "series_name" and stand_in(new, side.title) and stand_in(old, book.title):
                    continue
                empty = stand_in(old, book.title) if field == "series_name" else not old or old == "[]"
                yield corrections.Fix("comic", book.id, book.title or book.file_name, {field: old}, {field: new}, TYPED,
                                      sure=bool(new) and empty)


def _current(db: Session, fix: corrections.Fix) -> dict:
    comic = db.get(Comic, fix.entity_id)
    return {field: _value(comic, field) for field in fix.old}


def _lock_of(field: str) -> str:
    return next((name for name, columns in FACTS.items() if field in columns), field)


def _apply(db: Session, fix: corrections.Fix) -> dict:
    comic, (field,) = db.get(Comic, fix.entity_id), fix.new
    kept, touched = {}, {comic.id}
    if field in TAGS:
        sources = sources_of(db, comic.id)
        kept = {t.name: sources.get(t.id) for t in comic.tags if t.kind == TAGS[field]}
        _set_names(db, comic, field, dict.fromkeys(fix.new[field], MANUAL))
    else:
        kept, touched = writes.apply(db, "comic", comic, fix.new, by=None)
    name = _lock_of(field)
    fresh = name not in locked_fields(comic)
    lock(comic, name)
    return {"write": kept, "locked": name if fresh else None, "comic_ids": sorted(touched)}


def _undo(db: Session, fix: corrections.Fix) -> None:
    comic, (field,) = db.get(Comic, fix.entity_id), fix.old
    if field in TAGS:
        _set_names(db, comic, field, fix.kept["write"])
    else:
        writes.undo(db, "comic", comic, fix.old, fix.kept["write"], by=None)
    if name := fix.kept["locked"]:
        comic.locked_fields_json = json.dumps(sorted(locked_fields(comic) - {name}))


def _set_names(db: Session, comic: Comic, field: str, names: dict[str, str | None]) -> None:
    """The item's tags of one kind: name -> who added it."""
    kind = TAGS[field]
    have = {t.name for t in comic.tags if t.kind == kind}
    added = [get_or_create_tag(db, kind, name, raw=True) for name in names if name not in have]
    comic.tags = [t for t in comic.tags if t.kind != kind or t.name in names] + added
    for tag in added:
        mark(db, comic, [tag], names[tag.name] or AUTO)


corrections.register(corrections.Kind(
    "book_side", "Your corrections left on another file of a book",
    "A book with several files says what its main file says. In older versions a correction stayed on the file that was "
    "the main one then. Applying gives it to the book and locks it, as you had it.",
    _propose, _apply, _undo, 44, _current))
