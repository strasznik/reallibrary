"""The plan of "Tidy up folders" asks the database a fixed number of questions, however many files the library has."""

import json
from contextlib import contextmanager

from sqlalchemy import event

from app import settings_store
from app.db import session_scope
from app.models import Author, BookAuthor, Comic, Library, Publisher, Series, TrashItem, VariantCover
from app.services import reorganize
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@contextmanager
def _counted(db):
    seen: list[str] = []

    def note(_conn, _cursor, statement, *_rest):
        seen.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", note)


def _fill(db, lib: Library, files: range) -> None:
    """Rows only (no file is read by a plan): one series, publisher and author per file."""
    for i in files:
        name = f"Quiet Pier {i:03}"
        series = Series(name=name, key=name.lower(), library_id=lib.id, publisher=Publisher(name=f"{lib.name} House {i:03}"))
        db.add(series)
        comic = Comic(path=f"{lib.path}/loose/{name}.epub", file_name=f"{name}.epub", file_ext=".epub", library_id=lib.id,
                      series=series, series_name=name, title=f"Tide {i:03}", publisher_name="Pier",
                      creators_json=json.dumps({"author": ["Nobody"]}))
        db.add(comic)
        db.flush()
        author = Author(name=f"Ivy Pier {i:03}")
        db.add(author)
        db.flush()
        db.add(BookAuthor(comic_id=comic.id, author_id=author.id, position=0))
    db.flush()


def test_a_plan_does_not_ask_for_every_file(libs, tmp_path):  # noqa: F811
    with session_scope() as db:
        counts = []
        for kind in ("comic", "book"):
            lib = Library(name=f"Pier {kind}", path=str(tmp_path / kind), kind=kind, sort_order=60)
            db.add(lib)
            db.flush()
            for files in (range(3), range(3, 40)):
                _fill(db, lib, files)
                db.expire_all()
                with _counted(db) as seen:
                    items = reorganize.plan(db, lib.id)
                assert len(items) == files.stop
                counts.append(len(seen))
            assert max(i["to"] for i in items).startswith("Pier comic House 039/" if kind == "comic" else "Ivy Pier 039/")
        db.rollback()
        assert counts[0] == counts[1] and counts[2] == counts[3], counts


def test_a_plan_passes_by_the_names_only_the_database_holds(libs, tmp_path):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Held", path=str(tmp_path / "held"), kind="comic", sort_order=61)
        db.add(lib)
        db.flush()
        _fill(db, lib, range(4))
        rows = sorted(lib_rows(db, lib), key=lambda c: c.path)
        homes = [f"{lib.path}/Held House {i:03}/Quiet Pier {i:03}/Quiet Pier {i:03}.epub" for i in range(4)]
        db.add(Comic(path=homes[0], file_name="x.epub", file_ext=".epub", library_id=lib.id, missing=True))
        db.add(TrashItem(original_path=f"{lib.path}/x.epub", trash_path=homes[1], file_name="x.epub"))
        db.add(VariantCover(series_id=rows[0].series_id, path=homes[2], file_name="x.jpg"))
        db.flush()
        names = {i["comic_id"]: i["to"].rsplit("/", 1)[1] for i in reorganize.plan(db, lib.id)}
        assert [names[c.id] for c in rows] == ["Quiet Pier 000 (2).epub", "Quiet Pier 001 (2).epub",
                                               "Quiet Pier 002 (2).epub", "Quiet Pier 003.epub"]
        db.rollback()


def lib_rows(db, lib: Library) -> list[Comic]:
    return db.query(Comic).filter(Comic.library_id == lib.id).all()


def test_settings_read_once_for_a_pass():
    with session_scope() as db:
        settings_store.set_setting(db, "folder_template", "{series}")
        db.flush()
        with settings_store.read_once(db):
            with _counted(db) as seen:
                for _ in range(5):
                    assert settings_store.get_setting(db, "folder_template") == "{series}"
                    assert settings_store.get_setting(db, "_no_such_setting") is None
            assert len(seen) <= 2
            settings_store.set_setting(db, "folder_template", "{publisher}")
            assert settings_store.get_setting(db, "folder_template") == "{publisher}"
        settings_store.set_setting(db, "folder_template", "{series}")
        assert settings_store.get_setting(db, "folder_template") == "{series}"
        db.rollback()
