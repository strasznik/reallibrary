"""Every index of the models is made for a table that lacks it (migrations ``_indexes``): a column indexed by a later
version, a table whose creation was cut off before its indexes. Deleting a comic then never reads a whole table."""

import logging

from sqlalchemy import text

from app import migrations
from app.db import Base, get_engine


def _indexes(conn) -> set[str]:
    return {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"))}


def test_missing_indexes_are_made_once(caplog):
    names = {ix.name for table in Base.metadata.tables.values() for ix in table.indexes}
    with get_engine().begin() as conn:
        assert names <= _indexes(conn)
        for name in ("ix_series_cover_comic_id", "ix_read_progress_comic_id", "ix_corrections_status_kind"):
            conn.execute(text(f"DROP INDEX {name}"))
    with caplog.at_level(logging.INFO, "app.migrations"):
        migrations.run(get_engine())
        made = [r.getMessage() for r in caplog.records if "index" in r.getMessage()]
        assert len(made) == 3
        migrations.run(get_engine())
        assert len([r for r in caplog.records if "index" in r.getMessage()]) == 3
    with get_engine().begin() as conn:
        assert names <= _indexes(conn)


def test_a_table_without_the_column_is_left_alone(tmp_path):
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE read_progress (user_id INTEGER, comic_id INTEGER, page INTEGER)"))
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(64))"))
        conn.execute(text("INSERT INTO users (username) VALUES ('ann'), ('ann')"))  # a unique index would refuse to start
        migrations._indexes(conn)
        assert _indexes(conn) == {"ix_read_progress_comic_id"}


def test_deleting_a_comic_reads_no_whole_table_of_progress_or_series():
    with get_engine().connect() as conn:
        for table, column in (("series", "cover_comic_id"), ("read_progress", "comic_id"), ("reading_days", "comic_id"),
                              ("reading_statuses", "comic_id")):
            plan = " ".join(str(row[3]) for row in conn.execute(text(
                f"EXPLAIN QUERY PLAN SELECT 1 FROM {table} WHERE {column} = 7")))
            assert "SEARCH" in plan and "SCAN" not in plan, (table, plan)


def _plan(conn, where: str) -> str:
    return " ".join(str(row[3]) for row in conn.execute(text(f"EXPLAIN QUERY PLAN SELECT title FROM comics WHERE {where}")))


def test_the_index_on_the_book_of_an_item_holds_only_items_with_one(caplog):
    """A list asks for the items that are nobody's format ("book_id IS NULL", nearly all of them) of some series: with
    those rows in the index SQLite read all of them instead of the series'."""
    listed = "book_id IS NULL AND series_id IN (1, 2, 3)"
    with get_engine().begin() as conn:  # as an older version made it
        conn.execute(text("DROP INDEX ix_comics_book_id"))
        conn.execute(text("CREATE INDEX ix_comics_book_id ON comics (book_id)"))
        assert "ix_comics_book_id" in _plan(conn, listed)
    with caplog.at_level(logging.INFO, "app.migrations"):
        migrations.run(get_engine())
        migrations.run(get_engine())
        assert [r.getMessage() for r in caplog.records if "index" in r.getMessage()] == ["Migration: index ix_comics_book_id"]
    with get_engine().connect() as conn:
        assert "ix_comics_series_id" in _plan(conn, listed)
        for where in ("book_id = 7", "book_id IN (7, 8)", "book_id IS NOT NULL",
                      "book_id = (SELECT id FROM comics WHERE path = 'x')"):
            assert "USING INDEX ix_comics_book_id" in _plan(conn, where), where
