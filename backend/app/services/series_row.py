"""A series that goes away and may come back: a merge (services/series_merge.py), an accepted group of the series
report (services/series_report.py) and the trash (services/trash.py) keep its whole row, so their undo brings it back as
it was.

``values`` is every column of the row but its id, read from the table: a column added later is kept by itself (a value
JSON cannot hold fails tests/test_series_comes_back.py). ``revive`` builds the series from such a row, a partial one of
an older version included. Its places in the users' favourites and read-later queues: ``queue.series_places``."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Comic, Publisher, Series

_COLUMNS = {c.name: c.key for c in Series.__table__.columns if c.name != "id"}
# a reference whose target went meanwhile is empty (the database refuses it, or the id is another thing's now)
_REFERENCES = {"publisher_id": Publisher, "cover_comic_id": Comic}


def values(series: Series) -> dict:
    return {name: getattr(series, key) for name, key in _COLUMNS.items()}


def revive(db: Session, library_id: int, row: dict, series_id: int) -> Series:
    """The series of ``row`` (``values``) again, under its old id while that one is free (old links work again), else
    under a new one (SQLite hands a freed id to the next series). Not added to the session; the caller checked that no
    series has its key."""
    fields = {_COLUMNS[k]: v for k, v in row.items() if k in _COLUMNS and k != "library_id"}
    for name, model in _REFERENCES.items():
        if fields.get(name) and db.get(model, fields[name]) is None:
            fields[name] = None
    if db.get(Series, series_id) is not None:
        series_id = (db.scalar(select(func.max(Series.id))) or 0) + 1
    return Series(id=series_id, library_id=library_id, **fields)
