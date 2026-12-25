"""The repairs of rows written by older versions run at every start, whoever wrote the rows; what they can change is found
by an index (models ``ix_comics_start``), so a start does not read the whole library again. Made-up names only."""

import random
import shutil

import pytest
from sqlalchemy import create_engine, event, inspect, text

from app import migrations
from app.db import Base, _set_sqlite_pragmas, session_scope
from app.models import Library
from app.services import filename_parser, issn, stored_keys
from app.services.filename_parser import ascii_key, keyed_anew, series_key

NAMES = ["Example Heroes", "The Example Heroes", "Słowa i burza", "Slowa i burza", "Straße der Beispiele", "Møon Cat",
         "C++ in Practice", "C# in Practice", "C in Practice", "21世紀の少年", "Пример", "Example & Sons vol 2", "Zażółć #3",
         "Dr. Strange", "Daredevil Masterworks", "Naïve Tales", "Example  Heroes", " Example Heroes", "Tab\tTales", "", "ø"]


def _engine(path):
    engine = create_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", _set_sqlite_pragmas)
    return engine


def _add(conn, table, **given):
    """A row as another version writes it: plain SQL, what the table needs filled with nothing."""
    values = {c["name"]: "2001-02-03 04:05:06" if "DATE" in str(c["type"]) else "0"
              for c in inspect(conn).get_columns(table) if not c["nullable"] and not c["primary_key"]} | given
    conn.execute(text(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join(':' + v for v in values)})"), values)


@pytest.fixture
def old(tmp_path):
    """A library of a version before these repairs: keys of the older rule, untidy names, manga filed as TPB, files
    without their original date. The index is there already, as after a start of this version."""
    engine = _engine(tmp_path / "old.db")
    Base.metadata.create_all(engine)
    migrations.run(engine)
    rng = random.Random(7)
    with engine.begin() as conn:
        for lib, (kind, dump) in enumerate([("comic", 0), ("manga", 0), ("comic", 1), ("magazine", 0)], 1):
            _add(conn, "libraries", id=lib, name=f"L{lib}", path=f"/nowhere/{lib}", kind=kind, is_dump=dump, enabled=1)
        used = set()
        for sid in range(1, 81):
            name = rng.choice(NAMES)
            key = rng.choice([ascii_key(name), series_key(name), ascii_key(rng.choice(NAMES))]) or "x"
            lib = rng.choice([1, 2])
            while (lib, key) in used:
                key += "@2001" if "@" not in key else "0"
            used.add((lib, key))
            _add(conn, "series", id=sid, library_id=lib, key=key, name=name, year=2001)
        for cid in range(1, 401):
            sid = rng.randint(1, 80)
            name = rng.choice(NAMES)
            _add(conn, "comics", id=cid, path=f"/nowhere/{cid}.cbz", file_name=f"{cid}.cbz", file_ext=".cbz",
                 library_id=rng.choice([1, 2, 3]), series_id=sid, series_name=name, locked_fields_json=rng.choice(
                     ["[]", "", '["format"]']), format=rng.choice(["tpb", "issue", "manga"]),
                 reading_direction=rng.choice(["ltr", "rtl"]), file_direction=rng.choice([None, "ltr"]),
                 collected_status=rng.choice(["na", "failed", "pending"]), original_mtime=rng.choice([None, 5.0]),
                 file_mtime=rng.choice([0, 981172000.0, 1900000000.0]))
            if cid % 2:
                shown = rng.choice([*NAMES, ""])
                _add(conn, "organize_items", id=cid, comic_id=cid, series=shown,
                     series_key=rng.choice([ascii_key(shown or name or ""), series_key(shown or name or ""), "other"]))
            if cid % 3 == 0:
                tag = rng.choice(NAMES)
                _add(conn, "tag_suggestions", comic_id=cid, tag_name=tag, tag_key=ascii_key(tag))
    yield engine
    engine.dispose()


def _rows(engine) -> dict:
    with engine.connect() as conn:
        return {t: conn.execute(text(f"SELECT * FROM {t} ORDER BY 1")).all()
                for t in ("comics", "series", "organize_items", "tag_suggestions", "settings")}


def test_the_short_way_finds_the_same_rows(old, tmp_path, monkeypatch):
    before = _rows(old)
    with old.begin() as conn:
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    shutil.copy(tmp_path / "old.db", tmp_path / "whole.db")
    migrations.run(old)
    after = _rows(old)
    changed = {t: sum(a != b for a, b in zip(before[t], after[t])) for t in before}
    assert min(changed[t] for t in ("comics", "series", "organize_items", "tag_suggestions")) > 3, changed

    whole = _engine(tmp_path / "whole.db")
    with monkeypatch.context() as mp:  # every row is looked at
        mp.setattr("app.models.LOOKED_AT_AT_START", "1")
        mp.setattr(filename_parser, "keyed_anew", lambda name: True)
        mp.setattr(stored_keys, "keyed_anew", lambda name: True)
        migrations.run(whole)
    assert _rows(whole) == after
    whole.dispose()
    migrations.run(old)
    assert _rows(old) == after


def test_what_another_version_writes_in_between_is_repaired(old):
    migrations.run(old)
    with old.begin() as conn:  # nothing tells this version that another one was here
        _add(conn, "series", id=900, library_id=1, key=ascii_key("Żółw pustyni"), name="Żółw pustyni")
        _add(conn, "series", id=901, library_id=1, key=ascii_key("Żółw morski"), name="The Sea Turtle")  # renamed
        for cid, name, sid in ((900, "Żółw pustyni", 900), (901, "Żółw morski", 901), (902, "Two  spaces", None)):
            _add(conn, "comics", id=cid, path=f"/new/{cid}.cbz", file_name=f"{cid}.cbz", library_id=2, series_id=sid,
                 series_name=name, format="tpb", file_mtime=981172000.0, added_at="2001-02-04 00:00:00")
    migrations.run(old)
    with old.connect() as conn:
        keys = conn.execute(text("SELECT key FROM series WHERE id >= 900 ORDER BY id")).scalars().all()
        comics = conn.execute(text("SELECT series_name, format, original_mtime FROM comics WHERE id >= 900 ORDER BY id")).all()
    assert keys == [series_key("Żółw pustyni"), series_key("Żółw morski")] == ["zolwpustyni", "zolwmorski"]
    assert comics == [("Żółw pustyni", "manga", 981172000.0), ("Żółw morski", "manga", 981172000.0),
                      ("Two spaces", "manga", 981172000.0)]


def test_a_start_reads_the_items_by_an_index_only(old):
    seen = []

    def note(conn, cursor, statement, params, *rest):
        if "comics" in statement and statement.startswith(("SELECT", "UPDATE")):
            seen.append((statement, params))

    migrations.run(old)
    event.listen(old, "before_cursor_execute", note)
    migrations.run(old)
    event.remove(old, "before_cursor_execute", note)
    assert len(seen) > 5
    with old.connect() as conn:
        for statement, params in seen:
            plan = [row[3] for row in conn.exec_driver_sql("EXPLAIN QUERY PLAN " + statement, params)]
            whole = [line for line in plan if line.split()[:2] in (["SCAN", "comics"], ["SCAN", "c"]) and "INDEX" not in line]
            assert not whole, (statement, plan)


def test_a_name_of_plain_letters_keeps_its_key():
    rng = random.Random(3)
    words = ["The", "Dr.", "Strange", "Marvel", "Masterworks:", "vol", "2", "&", "C+", "C++", "C#", "#3", "a", "Ł", "é", "-",
             "\t", "\x7f", "日本", "Epic Collection", "Doctor", "(2001)", "+", "'"]
    skipped = 0
    for _ in range(4000):
        name = rng.choice(["", " "]).join(rng.choice(words) for _ in range(rng.randint(0, 5)))
        if not keyed_anew(name):
            skipped += 1
            assert series_key(name) == ascii_key(name), name
    assert skipped > 500
    with session_scope() as db:  # the same question asked in SQL
        for name in (*words, *NAMES, "a++b", "~", "plain"):
            assert bool(db.scalar(text(f"SELECT {migrations._keyed_anew(':n')}"), {"n": name})) is keyed_anew(name), name


def test_the_magazines_without_an_issn_are_looked_for_in_their_library():
    seen = []
    with session_scope() as db:
        engine = db.get_bind()
        db.add(Library(name="Looked for", path="/nowhere/looked for", kind="magazine"))
        db.flush()
        note = lambda conn, cursor, statement, params, *rest: seen.append((statement, params))  # noqa: E731
        event.listen(engine, "before_cursor_execute", note)
        issn.unread_ids(db)
        event.remove(engine, "before_cursor_execute", note)
        (statement, params), = [x for x in seen if "FROM comics" in x[0]]
        plan = " ".join(row[3] for row in db.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + statement, params))
        db.rollback()
    assert "SEARCH comics USING INDEX ix_comics_library_id" in plan
