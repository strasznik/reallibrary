"""What SQLite knows about the items of a large library (``services/db_statistics``): measured by the scheduler, again when
they have grown, never for few, and the write lock is free between two indexes."""
import sqlite3

import pytest
from sqlalchemy import create_engine, event, insert, text
from sqlalchemy.orm import Session

from app import models as m
from app.db import Base
from app.services import db_statistics


@pytest.fixture
def database(tmp_path, monkeypatch):
    """An engine over a database of its own, with four libraries."""
    monkeypatch.setattr(db_statistics, "_measured", 0)
    engine = create_engine(f"sqlite:///{tmp_path}/figures.db")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        conn.execute(insert(m.Library.__table__), [
            {"id": i, "name": f"Shelf {i}", "path": f"/none/{i}"} for i in range(1, 5)])
    yield engine
    engine.dispose()


def _items(engine, first: int, last: int) -> None:
    """Items ``first`` .. ``last - 1``: spread over the four libraries, three in each series."""
    with engine.begin() as conn:
        conn.execute(insert(m.Comic.__table__), [
            {"id": i, "path": f"/none/{i}.cbz", "file_name": f"{i}.cbz", "file_ext": ".cbz", "library_id": i % 4 + 1,
             "series_id": i // 3 + 1} for i in range(first, last)])


def _figures(engine) -> dict[str, str]:
    with engine.connect() as conn:
        if not conn.execute(text("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_stat1'")).first():
            return {}
        return dict(conn.execute(text("SELECT idx, stat FROM sqlite_stat1")).all())


def test_items_are_measured_when_many_and_again_when_grown(database):
    _items(database, 1, 901)
    assert db_statistics.keep_up(database) is False and _figures(database) == {}  # small: any plan is fast
    _items(database, 901, 1201)
    assert db_statistics.keep_up(database) is True
    figures = _figures(database)
    assert figures["ix_comics_library_id"] == "1200 300" and figures["ix_comics_series_id"] == "1200 3"
    assert figures.keys() == set(db_statistics.MEASURED)
    _items(database, 1201, 1301)
    assert db_statistics.keep_up(database) is False  # a little more: the same plans
    _items(database, 1301, 2401)
    assert db_statistics.keep_up(database) is True
    assert _figures(database)["ix_comics_library_id"] == "2400 600"


def test_a_restart_measures_only_what_changed(database):
    _items(database, 1, 2001)
    assert db_statistics.keep_up(database) is True
    db_statistics._measured = 0
    assert db_statistics.keep_up(database) is False
    db_statistics._measured = 0
    with database.begin() as conn:
        conn.execute(text("DELETE FROM comics WHERE id < 901"))
    assert db_statistics.keep_up(database) is True
    db_statistics._measured = 0
    with database.begin() as conn:
        conn.execute(text("DELETE FROM sqlite_stat1 WHERE idx = 'ix_comics_series_id'"))
    assert db_statistics.keep_up(database) is True
    db_statistics._measured = 0
    with database.begin() as conn:
        conn.execute(text("ANALYZE"))
    assert db_statistics.keep_up(database) is True and _figures(database).keys() >= db_statistics.MEASURED.keys()
    assert "ix_comics_ko_hash" not in _figures(database)


def test_nothing_is_read_while_nothing_grows(database):
    _items(database, 1, 1501)
    db_statistics.keep_up(database)
    sent = []
    event.listen(database, "before_cursor_execute", lambda _c, _cur, sql, *_a: sent.append(sql))
    assert db_statistics.keep_up(database) is False
    assert len(sent) == 1 and "count(" not in sent[0]
    with database.connect() as conn:
        plan = [row[3] for row in conn.execute(text("EXPLAIN QUERY PLAN SELECT max(rowid) FROM comics"))]
    assert plan == ["SEARCH comics"]  # the end of the table, not all of it


def test_another_writer_gets_in_between_two_indexes(database):
    _items(database, 1, 1501)
    asked, read = [], []

    @event.listens_for(database, "before_cursor_execute")
    def write(_conn, _cursor, sql, *_args):
        if not sql.startswith(("SELECT total", "ANALYZE")):
            return
        asked.append(sql)
        other = sqlite3.connect(database.url.database, timeout=0, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")  # refused while somebody else holds the write lock
        other.execute("ROLLBACK")
        if sql.startswith("SELECT"):
            read.append(other.execute("EXPLAIN QUERY PLAN " + sql).fetchone()[3])
        other.close()

    assert db_statistics.keep_up(database) is True
    assert [sql.split()[0] for sql in asked] == ["SELECT", "ANALYZE"] * 2
    assert read == [f"SCAN comics USING COVERING INDEX {name}" for name in db_statistics.MEASURED]  # what ANALYZE reads next


def test_the_items_of_some_series_are_found_by_their_series(database):
    """A list of a user limited to some libraries asks for "one of these series and one of these libraries"."""
    _items(database, 1, 6001)
    asked = ("EXPLAIN QUERY PLAN SELECT title FROM comics WHERE book_id IS NULL AND library_id IN (1, 2, 3) AND series_id IN "
             f"({', '.join(map(str, range(1, 301)))})")
    with database.connect() as held:  # a connection from before keeps its figures; one of the pool must not
        assert "ix_comics_library_id" in str(held.execute(text(asked)).all())
        db_statistics.keep_up(database)
    with database.connect() as conn:
        assert "ix_comics_series_id" in str(conn.execute(text(asked)).all())


@pytest.fixture
def plans(database):
    """What SQLite does for each SELECT of items sent since then: ``plans(db)``."""
    sent = []
    event.listen(database, "before_cursor_execute", lambda _c, _cur, sql, values, *_a: sent.append((sql, values)))

    def told(db) -> list[str]:
        asked = [(sql, values) for sql, values in sent if "FROM comics" in sql and " 0 = 1" not in sql]
        return [" | ".join(row[3] for row in db.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + sql, values))
                for sql, values in asked]

    return told


def test_the_items_of_the_libraries_a_select_gives_are_asked_for_by_id(database, plans):
    """The other side of the figures: a SELECT of libraries is planned as 25 of them, more than there are items. The
    questions of every minute, of every start and of the pages."""
    from app import main
    from app.services import (book_classify, book_types, dump_attachments, dump_extras, fulltext, isbn_lookup, kosync,
                              organizer, unzip)
    from app.services.filename_parser import series_key

    _items(database, 1, 4001)
    with database.begin() as conn:
        conn.execute(text("UPDATE libraries SET kind = 'book' WHERE id = 2"))
        conn.execute(text("UPDATE comics SET format = 'book', file_ext = '.epub' WHERE library_id = 2"))
        conn.execute(text("UPDATE libraries SET is_dump = 1 WHERE id = 4"))
        conn.execute(text("UPDATE comics SET unpack_status = 'pending' WHERE id = 3"))  # in the Dump, as every fourth
        conn.execute(text("UPDATE comics SET ko_hash = 'the one' WHERE id = 1"))
        conn.execute(insert(m.Series.__table__), [
            {"id": 1, "library_id": 2, "name": "Far Lands", "key": series_key("Far Lands")}])
        conn.execute(text("UPDATE comics SET number = '1' WHERE id = 1"))
    db_statistics.keep_up(database)
    with Session(database) as db:
        assert sum(book_types.counts(db).values()) == book_classify.waiting_count(db) == len(fulltext.candidates(db)) == 1000
        assert [c.id for c in unzip.pending(db)] == [3]
        assert len(db.scalars(organizer.unproposed_dump_query(db)).all()) == 1000
        assert dump_extras.unmarked_attachments(db) == dump_attachments.misread(db) == []
        by_name = kosync.name_md5("9.cbz")
        assert {k: c.id for k, c in kosync.find_comics(db, ["the one", by_name]).items()} == {"the one": 1, by_name: 9}
        assert isbn_lookup.cycle_of(db, "Far Lands", None, 9) == "Far Lands"
        assert main.artbooks_book_format(db) == 0  # no such library: nothing is read
        found = plans(db)
    assert len(found) > 9
    assert not [plan for plan in found if "SCAN comics" in plan.replace("SCAN comics USING COVERING INDEX ix_comics_library_id", "")
                .replace("SCAN comics USING COVERING INDEX ix_comics_series_id", "")]


def test_the_scheduler_keeps_the_figures():
    import inspect

    from app import jobs

    assert "db_statistics.keep_up," in inspect.getsource(jobs._scheduler)
