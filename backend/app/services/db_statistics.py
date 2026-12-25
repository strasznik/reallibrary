"""What SQLite knows about the items when it chooses an index (``sqlite_stat1``: the rows of the table, the rows per value of
each index). It knows nothing until it is asked to measure, and guesses then: "one of these four libraries" looked better
to it than "one of these 900 series", and it read the whole library. The items only: figures of the other tables changed
many plans and made no list faster.

Measured by the scheduler (``jobs``), never by a request: once there are ``LARGE`` items, and again when they have grown by a
quarter. Figures from the time the library was small are worse than none, so the scheduler looks every minute (at the number
of the newest item, no reading). ANALYZE holds the write lock while it reads: one index at a time, each read before, so the
lock is for milliseconds also on a slow disk.

One thing to know when writing a statement: "in the libraries this SELECT gives" is planned as some 25 libraries, which is
the whole table by these figures, and read as such. Few libraries out of many items: give their ids."""
import logging

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..db import get_engine

log = logging.getLogger(__name__)

LARGE = 1000  # items; below that every plan is fast
GROWN = 1.25
_measured = 0  # the number of the newest item when the figures were last found right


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


def _indexes(conn) -> dict[str, bool]:
    """{index: only for some rows}, the one of the unique path too."""
    return {row[1]: bool(row[4]) for row in conn.execute(text("PRAGMA index_list(comics)"))}


def _fit(conn) -> bool:
    """The figures of an earlier start still fit: one for each index, of about as many items as now."""
    if not conn.execute(text("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_stat1'")).first():
        return False
    kept = dict(conn.execute(text("SELECT idx, stat FROM sqlite_stat1 WHERE tbl = 'comics'")).all())
    indexes = _indexes(conn)
    if not indexes.keys() <= kept.keys():
        return False
    rows = conn.execute(text("SELECT count(*) FROM comics")).scalar()
    then = max(int(kept[name].split()[0]) for name, partial in indexes.items() if not partial)
    return then / GROWN <= rows <= then * GROWN


def _measure(conn) -> None:
    for name, partial in _indexes(conn).items():
        if not partial:  # (one for some rows only is small, and not every query may use it)
            conn.execute(text(f'SELECT count(*) FROM comics INDEXED BY "{name}"')).scalar()
        conn.execute(text(f'ANALYZE "{name}"'))
        conn.commit()
