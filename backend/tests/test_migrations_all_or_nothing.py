"""An update whose first start fails half-way (a full disk, the process killed) leaves the database as it was: the new
columns stayed without their one-time fill before, and the second start took them for filled. Made-up names only."""

import pytest
from sqlalchemy import create_engine, inspect, text

from app import migrations
from app.db import Base


@pytest.fixture
def old(tmp_path):
    """A database an older version left: no column for the default tags of the Dump, none for "What's new"."""
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE comics DROP COLUMN tags_defaulted"))
        conn.execute(text("ALTER TABLE users DROP COLUMN last_seen_version"))
        now = "2001-02-03 04:05:06"
        for table, given in (("libraries", {"name": "Dump", "path": "/nowhere/Dump", "kind": "comic", "is_dump": 1}),
                             ("comics", {"path": "/nowhere/Dump/a.cbz", "file_name": "a.cbz", "library_id": 1}),
                             ("users", {"username": "older"})):
            values = {c["name"]: given.get(c["name"], now if "DATE" in str(c["type"]) else "0")
                      for c in inspect(conn).get_columns(table)
                      if c["name"] in given or (not c["nullable"] and not c["primary_key"])}
            conn.execute(text(f"INSERT INTO {table} (id, {', '.join(values)}) "
                              f"VALUES (1, {', '.join(':' + v for v in values)})"), values)
    yield engine
    engine.dispose()


def _filled(engine) -> tuple:
    with engine.connect() as conn:
        return (conn.execute(text("SELECT tags_defaulted FROM comics")).scalar(),
                conn.execute(text("SELECT last_seen_version FROM users")).scalar())


def test_the_start_after_a_failed_one_fills_the_new_columns(old, monkeypatch):
    def full(_conn):
        raise OSError("database or disk is full")

    monkeypatch.setattr("app.services.whats_new.previous_release", lambda: "1.0")
    with monkeypatch.context() as mp:
        mp.setattr(migrations, "_letter_keys", full)
        with pytest.raises(OSError):
            migrations.run(old)
    assert "tags_defaulted" not in {c["name"] for c in inspect(old).get_columns("comics")}
    migrations.run(old)
    assert _filled(old) == (0, "1.0")
    with old.begin() as conn:
        conn.execute(text("UPDATE comics SET tags_defaulted = 1"))
    migrations.run(old)
    assert _filled(old) == (1, "1.0")  # once
