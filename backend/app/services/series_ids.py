"""A series never gets the id of a series that is gone. SQLite gives a new row the highest id plus one, so once the
newest series is merged, emptied or removed with its library, the next one had its id, and with it what other rows
keep about it: the AI's answer on its page, the merges and report groups to undo, a trashed variant cover. The last id
given is kept (``settings``) and only goes up. A series an undo brings back has its own id again, or, where another
series has that by now, a ``free_id`` (``series_row.revive``). ``next_id`` is one statement that writes, so two
connections never get one id."""

import json

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

KEY = "_last_series_id"

# the first time: over every id something still remembers
_REMEMBERED = """SELECT max(id) AS n FROM series
    UNION ALL SELECT max(series_id) FROM run_checks
    UNION ALL SELECT max(series_id) FROM variant_covers
    UNION ALL SELECT max(series_id) FROM series_renames
    UNION ALL SELECT max(series_id) FROM book_renames
    UNION ALL SELECT max(max(source_id, target_id)) FROM series_merges
    UNION ALL SELECT max(max(coalesce(target_id, 0), coalesce(created_series_id, 0))) FROM series_fixes
    UNION ALL SELECT max(CAST(one.key AS INTEGER))
        FROM series_fixes, json_each(CASE WHEN json_valid(series_json) THEN series_json END) AS one"""

_NEXT = text(f"""INSERT INTO settings (key, value)
    VALUES (:key, CAST(1 + (SELECT coalesce(max(n), 0) FROM ({_REMEMBERED})) AS TEXT))
    ON CONFLICT (key) DO UPDATE SET value = CAST(1 + max(CAST(value AS INTEGER),
                                                         (SELECT coalesce(max(id), 0) FROM series)) AS TEXT)
    RETURNING value""")

_FREE = text(f"""SELECT 1 + max(coalesce((SELECT CAST(value AS INTEGER) FROM settings WHERE key = :key), 0),
    (SELECT coalesce(max(n), 0) FROM ({_REMEMBERED})))""")


def next_id(connection: Connection) -> int:
    return int(json.loads(connection.execute(_NEXT, {"key": KEY}).scalar_one()))


def free_id(db: Session) -> int:
    """The id the next series would get. Reads only: a restore from the trash writes nothing before its file is read."""
    return db.execute(_FREE, {"key": KEY}).scalar_one()


def given(connection: Connection, series_id: int) -> None:
    """A series is written under an id chosen before: the count goes on after it."""
    connection.execute(text("UPDATE settings SET value = :id WHERE key = :key AND CAST(value AS INTEGER) < :id"),
                       {"id": series_id, "key": KEY})
