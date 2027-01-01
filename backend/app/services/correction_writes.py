"""How a correction of the review (``corrections``) gets into the database and out again, for the kinds that bring no
``apply`` / ``undo`` of their own: the columns it names, and what the app keeps next to them, as the item editor, the
series editor and the book names tool do it.

* a comic: the number's value and kind, the collected-issues state of a format, the online lookup of an ISBN; another
  series name files it in the series of that name (``library.assign_series``), and the undo puts it back into the very
  series it left, made again when the move emptied it (``series_row.whole``);
* a library book: title and series through ``book_titles.rename`` / ``undo`` (its series renamed with it, its other
  formats following);
* a series: a new name gets its key and goes to its comics, unless the user pinned the name;
* an audiobook, a video course: their columns; a course's drawn cover follows its title.

Nothing here locks a field, commits, or changes a file of the collection. The metadata sidecars follow after the commit
(``follow_up``).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import FMT_BOOK, KIND_BOOK, Audiobook, Comic, Series, VideoCourse, utcnow
from . import series_row

log = logging.getLogger(__name__)

MODELS = {"comic": Comic, "series": Series, "audiobook": Audiobook, "course": VideoCourse}
# never written by a correction: what a row is, where its file lies, its state and the user's locks
PROTECTED = frozenset({"id", "path", "library_id", "file_name", "file_ext", "original_name", "missing", "trashed",
                       "locked_fields_json", "series_id", "book_id", "key"})
# a comic's columns that follow a corrected one; their values before and after are kept for the undo
FOLLOWING = ("number_value", "number_kind", "number_last", "collected_status", "isbn_lookup", "publisher_name", "edition_line")
# the name a field is (also) locked under
LOCKED_AS = {"creators_json": "creators", "number_value": "number", "number_kind": "number", "number_last": "number",
             "collected_json": "collected", "tags": "default_tags"}
# the names of a book that may be a guess of its file name only (``library.unsure_fields``), and their columns
GUESSES = {"title": "title", "creators": "creators_json"}
KEY_TAKEN = "A series with the old name was created since: this cannot be undone"
NEEDS_NAME = "A name cannot be empty"


def fields(entity: str) -> frozenset[str]:
    """The columns of an entity a correction may name (plain values only)."""
    return frozenset(c.key for c in MODELS[entity].__mapper__.column_attrs
                     if c.key not in PROTECTED and c.columns[0].type.python_type in (str, int, float, bool))


def locked(entity: str, row, names) -> list[str]:
    """Those of the named fields the user decided: typed, locked or pinned."""
    if entity == "comic":
        from .library import locked_fields

        held = locked_fields(row)
    elif entity == "series":
        held = _series_held(row)
    elif entity == "audiobook":
        from . import audiobooks

        held = audiobooks.locked(row)
    else:
        from . import videos

        held = videos.locked(row)
    return sorted(n for n in names if held & {n, LOCKED_AS.get(n, n)})


def locks(row) -> set[str]:
    """The names in the row's list of locked fields (a series has none)."""
    return set(json.loads(getattr(row, "locked_fields_json", None) or "[]"))


def keep_only(row, held: set[str]) -> None:
    """Taking a correction back decides nothing about the old value: a lock set on the way goes again, only those in
    ``held`` stay. The book names tool sets one (``book_titles.undo``); the automatic renames leave such a book alone
    without it (``book_titles.declined``)."""
    now = locks(row)
    if now - held:
        row.locked_fields_json = json.dumps(sorted(now & held))


def guesses(db: Session, comic: Comic) -> dict[str, dict]:
    """{comic id: {name: value}}: the names of a book and of its other files that are marked as a guess. Another value
    takes the mark away (``models._guess_replaced``), so this is read before a correction writes."""
    from .library import unsure_fields

    rows = db.scalars(select(Comic).where((Comic.id == comic.id) | (Comic.book_id == comic.id),
                                          Comic.unsure_fields_json.is_not(None)))
    return {str(row.id): {name: getattr(row, GUESSES[name]) for name in sorted(unsure_fields(row) & set(GUESSES))}
            for row in rows}


def guesses_back(db: Session, before: dict[str, dict]) -> None:
    """After the undo: the names that have the guessed value again, and that nobody locked, are marked as guesses again."""
    from .library import locked_fields, mark_unsure, unsure_fields

    for comic_id, names in before.items():
        if (row := db.get(Comic, int(comic_id))) is None:
            continue
        back = {name for name, value in names.items() if getattr(row, GUESSES[name]) == value} - locked_fields(row)
        if back:
            mark_unsure(row, unsure_fields(row) | back)


def _series_held(series: Series) -> set[str]:
    from . import series_rules

    return {name for name, held in (
        ("name", series_rules.name_by(series) is not None),
        ("year", series_rules.year_by(series) in (series_rules.OWNER, series_rules.MERGE)),
        ("run_start", series.run_source == "owner"),
        ("description", series.description_source == "owner"),
        ("book_total", series.book_total_source == "owner"),
        ("universe", bool(series.universe)),  # only ever set by hand
        ("title_group", bool(series.title_group))) if held}


def newer_than(db: Session, entity: str, row, when) -> bool:
    """The row was made after ``when``: another item under a freed id, not the one corrected then."""
    if entity == "series":
        born = db.scalar(select(func.min(Comic.added_at)).where(Comic.series_id == row.id))
    else:
        born = row.added_at
    return bool(born and when and born > when)


# --- writing --------------------------------------------------------------------------------------------------------

def apply(db: Session, entity: str, row, new: dict, *, by: str | None) -> tuple[dict, set[int]]:
    """Writes ``new``. Returns what the undo needs besides the old values, and the comics whose sidecars follow.
    ValueError: it cannot be written, with the reason."""
    if entity == "comic":
        return _apply_comic(db, row, new, by)
    if entity == "series":
        return _apply_series(db, row, new)
    if "title" in new and not str(new["title"] or "").strip():
        raise ValueError(NEEDS_NAME)
    _set(row, new)
    row.updated_at = utcnow()
    return {}, set()


def undo(db: Session, entity: str, row, old: dict, kept: dict, *, by: str | None) -> set[int]:
    """Writes the ``old`` values back, with what ``apply`` kept. Returns the comics whose sidecars follow."""
    if entity == "comic":
        return _undo_comic(db, row, old, kept, by)
    if entity == "series":
        return _undo_series(db, row, old, kept)
    _set(row, old)
    row.updated_at = utcnow()
    return set()


def _set(row, values: dict) -> None:
    for name, value in values.items():
        setattr(row, name, value)


def follow_up(db: Session, entity: str, entity_id: int, names, comic_ids) -> set[int]:
    """After the commit: the sidecars of the changed comics (read again: a file may have moved meanwhile) and a
    course's drawn cover. Returns the comics waiting in the Dump: their proposals are made again."""
    from .library import save_sidecar

    waiting = set()
    for comic in db.scalars(select(Comic).where(Comic.id.in_(comic_ids)).execution_options(populate_existing=True)):
        if comic.library.is_dump:
            waiting.add(comic.id)
        if not comic.missing and Path(comic.path).exists():
            save_sidecar(db, comic)
    if entity == "course" and {"title", "author"} & set(names):
        from . import videos

        course = db.get(VideoCourse, entity_id)
        if course is not None and course.cover_source != "folder":
            videos.store_cover(course, None)
    return waiting


# --- a comic or a book ----------------------------------------------------------------------------------------------

def _apply_comic(db: Session, comic: Comic, new: dict, by: str | None) -> tuple[dict, set[int]]:
    from .organizer import check_format_for_library

    if "format" in new:
        check_format_for_library(comic.library, new["format"], comic.format)
    if "series_name" in new and not (new["series_name"] or "").strip():
        raise ValueError(NEEDS_NAME)
    kept: dict = {}
    touched = {comic.id}
    if _library_book(comic) and new.get("title", comic.title) and {"title", "series_name"} & set(new):
        renamed = _rename_book(db, comic, new, by)
        kept["rename"] = renamed.id
        touched.update(cid for cid, *_ in json.loads(renamed.others_json or "[]"))
    before = {name: getattr(comic, name) for name in FOLLOWING}
    moves = "series_name" in new and comic.series_name != new["series_name"]
    series = db.get(Series, comic.series_id) if moves and comic.series_id else None
    left = series_row.whole(db, series) if series is not None else None
    _set(comic, new)
    _derive(comic, new)
    if moves:
        given = _file(db, comic)
        if left is not None and left["id"] != comic.series_id:
            kept["series"] = left
            kept["filed"] = comic.series_id
            kept["given"] = given
    follow = {name: [value, getattr(comic, name)] for name, value in before.items()
              if name not in new and getattr(comic, name) != value}
    if follow:
        kept["follow"] = follow
    return kept, touched


def _undo_comic(db: Session, comic: Comic, old: dict, kept: dict, by: str | None) -> set[int]:
    touched = {comic.id}
    if kept.get("rename"):
        from . import book_titles

        touched.update(book_titles.undo(db, kept["rename"], by=by)["comic_ids"])
    moves = "series_name" in old and comic.series_name != old["series_name"]
    _set(comic, old)
    _derive(comic, old)
    for name, (value, after) in (kept.get("follow") or {}).items():
        if getattr(comic, name) == after:
            setattr(comic, name, value)
    if moves:
        series_row.take_back(db, kept.get("filed"), kept.get("given") or {})
        _back(db, comic, kept)
    return touched


def _derive(comic: Comic, values: dict) -> None:
    """The columns the item editor sets with these (``api.comics._edit_comic``), unless the correction names them."""
    from .filename_parser import number_value
    from .isbn_lookup import isbn_changed
    from .library import settle_collected

    if "number" in values:
        if "number_value" not in values:
            comic.number_value = number_value(comic.number)
        if "number_kind" not in values:
            kind = comic.number_kind if comic.number_kind not in (None, "none") else "issue"
            comic.number_kind = kind if comic.number else "none"
    if "format" in values and "collected_status" not in values:
        settle_collected(comic, comic.library)
    if {"isbn", "issn"} & set(values) and "isbn_lookup" not in values:
        isbn_changed(comic)


def _library_book(comic: Comic) -> bool:
    return comic.format == FMT_BOOK and comic.book_id is None and comic.library.kind == KIND_BOOK \
        and not comic.library.is_dump


def _rename_book(db: Session, comic: Comic, new: dict, by: str | None):
    """Title and series as the book names tool writes them. A series that is only the book's title follows a new title,
    unless the correction names a series or the user typed this one."""
    from . import book_titles
    from .book_cycles import stand_in
    from .library import locked_fields

    title, series = new.get("title", comic.title), new.get("series_name", comic.series_name)
    if "series_name" not in new and (not series or stand_in(series, comic.title)) \
            and "series_name" not in locked_fields(comic):
        series = title
    return book_titles.rename(db, comic, {"title": title, "series": series, "number": new.get("number"),
                                          "edition": new.get("edition"), "source": "correction"}, by=by, sidecar=False)


def _file(db: Session, comic: Comic) -> dict:
    from .library import assign_series, cleanup_empty_series

    given = assign_series(db, comic, comic.library, manual=True)
    db.flush()
    cleanup_empty_series(db)
    return given


def _back(db: Session, comic: Comic, kept: dict) -> None:
    """Into the series the correction took the comic from; when somebody filed it elsewhere since, or a new series has
    the old one's name, into the series its old name leads to."""
    from .library import cleanup_empty_series

    left = kept.get("series")
    if left is None or comic.library.is_dump or comic.series_id != kept.get("filed") \
            or left["library_id"] != comic.library_id:
        _file(db, comic)
        return
    comic.series_id = series_row.bring_back(db, left, comic.series_id).id
    db.flush()
    cleanup_empty_series(db)


# --- a series -------------------------------------------------------------------------------------------------------

def _apply_series(db: Session, series: Series, new: dict) -> tuple[dict, set[int]]:
    from . import series_rules
    from .filename_parser import series_key
    from .library import locked_fields
    from .omnibus_names import _free_key

    if "name" not in new or new["name"] == series.name:
        _set(series, new)
        return {}, set()
    if not (new["name"] or "").strip():
        raise ValueError(NEEDS_NAME)
    old_name, old_key = series.name, series.key
    _set(series, new)
    moved = []
    for comic in db.scalars(select(Comic).where(Comic.series_id == series.id).order_by(Comic.id)):
        if comic.series_name == old_name and "series_name" not in locked_fields(comic):
            comic.series_name = series.name
            moved.append(comic.id)
    if series_rules.name_by(series) is None and series_key(series.name) != old_key.split("@", 1)[0]:
        series.key = _free_key(db, series, series_key(series.name))
    return {"key": [old_key, series.key], "comics": moved}, set(moved)


def _undo_series(db: Session, series: Series, old: dict, kept: dict) -> set[int]:
    name = series.name
    _set(series, old)
    if "key" not in kept:
        return set()
    before, after = kept["key"]
    if series.key == after != before:
        if db.scalar(select(Series.id).where(Series.library_id == series.library_id, Series.key == before,
                                             Series.id != series.id).limit(1)) is not None:
            raise ValueError(KEY_TAKEN)
        series.key = before
    back = set()
    for comic in db.scalars(select(Comic).where(Comic.id.in_(kept["comics"]), Comic.series_id == series.id)):
        if comic.series_name == name:
            comic.series_name = series.name
            back.add(comic.id)
    return back
