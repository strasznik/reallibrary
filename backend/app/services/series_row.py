"""A series that goes away and may come back: a merge (services/series_merge.py), an accepted group of the series
report (services/series_report.py), the trash (services/trash.py) and a correction or a book's new name that empties its
series (``whole``, ``bring_back``) keep its whole row, so their undo brings it back as it was.

``values`` is every column of the row but its id, read from the table: a column added later is kept by itself (a value
JSON cannot hold fails tests/test_series_comes_back.py). ``revive`` builds the series from such a row, a partial one of
an older version included. Its places in the users' favourites and read-later queues: ``queue.series_places``."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Comic, Publisher, Series
from . import series_rules
from .series_ids import free_id

_COLUMNS = {c.name: c.key for c in Series.__table__.columns if c.name != "id"}
# a reference whose target went meanwhile is empty (the database refuses it, or the id is another thing's now)
_REFERENCES = {"publisher_id": Publisher, "cover_comic_id": Comic}
_NOTES = "_notes"  # in a ``whole`` row: the folder of the user's notes about the series
GIVEN = "_given"  # beside such a row: [the series the item went to, what that one got from it (``assign_series``)]


def values(series: Series) -> dict:
    return {name: getattr(series, key) for name, key in _COLUMNS.items()}


def revive(db: Session, library_id: int, row: dict, series_id: int) -> Series:
    """The series of ``row`` (``values``) again, under its old id while that one is free (old links work again), else
    under a new one (a freed id was given to the next series before ``series_ids``). Not added to the session; the
    caller checked that no series has its key."""
    fields = {_COLUMNS[k]: v for k, v in row.items() if k in _COLUMNS and k != "library_id"}
    for name, model in _REFERENCES.items():
        if fields.get(name) and db.get(model, fields[name]) is None:
            fields[name] = None
    if db.get(Series, series_id) is not None:
        series_id = free_id(db)
    return Series(id=series_id, library_id=library_id, **fields)


def whole(db: Session, series: Series) -> dict:
    """All that an undo needs of a series its last item is about to leave: ``values``, its id, its places in the users'
    lists and the folder of its notes."""
    from . import own_files, queue

    return values(series) | {"id": series.id, queue.PLACES: queue.series_places(db, series.id),
                             _NOTES: own_files.place_path(db, own_files.KIND_SERIES, series.id)}


def bring_back(db: Session, row: dict, went_to: int | None) -> Series:
    """The series of ``row`` (``whole``): the one that has its key, else made again with its places in the users' lists.
    Its notes come back from ``went_to``, the series its item is in now, unless they were moved or joined since."""
    from . import own_files, queue

    series = db.scalar(select(Series).where(Series.library_id == row["library_id"], Series.key == row["key"]))
    if series is None:
        series = revive(db, row["library_id"], row, row["id"])
        db.add(series)
        db.flush()
        queue.give_places(db, {series.id: row[queue.PLACES]})
        if went_to and row[_NOTES] and own_files.place_path(db, own_files.KIND_SERIES, went_to) == row[_NOTES]:
            own_files.rehome(db, own_files.KIND_SERIES, went_to, series.id)
    return series


def take_back(db: Session, series_id: int | None, given: dict) -> None:
    """The item leaves the series ``series_id`` again: its year and publisher from before, where they are still the ones
    the item gave (``library.assign_series``) and nobody locked the year."""
    series = db.get(Series, series_id) if series_id else None
    for name, (before, after) in given.items() if series is not None else ():
        if getattr(series, name) == after and (name != "year" or series_rules.year_free(series)):
            setattr(series, name, before)
