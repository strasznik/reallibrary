"""What SQLite knows about the items when it chooses an index (``sqlite_stat1``: the rows of the table, the rows per value of
an index). It knows nothing until it is asked to measure, and guesses then: "one of these four libraries" looked better to
it than "one of these 900 series", and it read the whole library.

Two indexes of the items only (``MEASURED``). The figure of an index is an average, and one of a column that is empty in most
items says nothing true about its values: with figures for all indexes the item with one reader id was looked for in all
items. Figures of other tables changed many plans and made no list faster.

Measured by the scheduler (``jobs``), never by a request: once there are ``LARGE`` items, and again when they have grown by a
quarter. Figures from the time the library was small are worse than none, so the scheduler looks every minute (at the number
of the newest item, no reading). ANALYZE holds the write lock while it reads: one index at a time, each read before, so the
lock is for milliseconds also on a slow disk.

One thing to know when writing a statement: "in the libraries this SELECT gives" is planned as some 25 libraries, which is
the whole table by these figures, and read as such. Few libraries out of many items: ``of_libraries``."""
import logging

from sqlalchemy import false, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..db import get_engine
from ..models import Comic

log = logging.getLogger(__name__)

LARGE = 1000  # items; below that every plan is fast
GROWN = 1.25
MEASURED = {"ix_comics_library_id": "library_id", "ix_comics_series_id": "series_id"}
_measured = 0  # the number of the newest item when the figures were last found right


def of_libraries(db: Session, libraries):
    """The condition "an item of the libraries this SELECT gives", with their ids."""
    ids = list(db.scalars(libraries))
    return Comic.library_id.in_(ids) if ids else false()


def keep_up(engine: Engine | None = None) -> bool:
    """Measures the items when their figures are missing or old; whether it did."""
    global _measured
    engine = engine or get_engine()
    with engine.connect() as conn:
        newest = conn.execute(text("SELECT max(rowid) FROM comics")).scalar() or 0
        if newest < LARGE or newest <= _measured * GROWN:
            return False
        old = not _fit(conn)
        if old:
            _measure(conn)
        _measured = newest
    if old:
        engine.dispose()  # a connection that is open already would go on with the old figures
        log.info("Database: the indexes of the items measured (%d)", newest)
    return old


def _fit(conn) -> bool:
    """The figures of an earlier start still fit: these two and no others, of about as many items as now."""
    if not conn.execute(text("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_stat1'")).first():
        return False
    kept = dict(conn.execute(text("SELECT idx, stat FROM sqlite_stat1 WHERE tbl = 'comics'")).all())
    if kept.keys() != MEASURED.keys():
        return False
    rows, then = conn.execute(text("SELECT count(*) FROM comics")).scalar(), int(kept["ix_comics_library_id"].split()[0])
    return then / GROWN <= rows <= then * GROWN


def _measure(conn) -> None:
    for name, column in MEASURED.items():
        # read now, without the lock (not by a count: that takes the smallest index, whatever it is told)
        conn.execute(text(f"SELECT total({column}) FROM comics INDEXED BY {name}")).scalar()
        conn.execute(text(f"ANALYZE {name}"))
        conn.commit()
    conn.execute(text("DELETE FROM sqlite_stat1 WHERE tbl = 'comics' AND idx NOT IN "  # (an ANALYZE by somebody else)
                      f"({', '.join(map(repr, MEASURED))})"))
    conn.commit()
