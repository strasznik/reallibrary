"""0.50: series names lose leading/trailing spaces and runs of spaces on every input path
(``models.tidy_name`` on the attributes), and a migration tidies the stored ones. ``series_key`` ignores spaces, so
keys, series and files stay where they are."""

from pathlib import Path

from sqlalchemy import select, text

from app import migrations
from app.db import get_engine, session_scope
from app.models import Comic, OrganizeItem, Series, tidy_name
from app.services import organizer
from app.services.filename_parser import parse_filename, series_key
from app.services.library import assign_series
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


def test_tidy_name():
    assert tidy_name("  Ember  War ") == "Ember War"
    assert tidy_name("Ember\tWar\n") == "Ember War"
    assert tidy_name("Ember War") == "Ember War"
    assert tidy_name("") == "" and tidy_name(None) is None
    assert series_key("Ember  War") == series_key("Ember War")  # display only: the key is the same


def test_the_parser_gives_tidy_names():
    assert parse_filename("Ember  War   v01 (2024).cbz").series == "Ember War"


def test_every_attribute_write_is_tidied(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        comic = import_file(db, make_cbz(Path(lib.path) / "Tidyx" / "Tidyx 001 (2020).cbz"))
        comic.series_name = "  Tidy  Name  "  # the comic editor, an AI answer, ComicVine
        assert comic.series_name == "Tidy Name"
        series = Series(library_id=lib.id, key="tidyname", name=" Tidy   Name")  # a new series, a rename
        assert series.name == "Tidy Name"
        db.add(series)
        db.flush()
        series.name = "Tidy  Name  2"
        assert series.name == "Tidy Name 2"
        item = OrganizeItem(comic_id=comic.id, series=" Tidy  Name ")  # a Dump proposal or frame edit
        assert item.series == "Tidy Name"
        item.series = "Tidy  Name"
        assert item.series == "Tidy Name"


def test_the_api_paths_store_tidy_names(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        lib = _comics_lib(db)
        comic = import_file(db, make_cbz(Path(lib.path) / "Tidyapi" / "Tidyapi 001 (2020).cbz"))
        assign_series(db, comic, lib)
        db.flush()
        comic_id, series_id = comic.id, comic.series_id
    client = _admin_client(app)
    res = client.patch(f"/api/comics/{comic_id}", json={"series_name": "  Tidyapi  Two "}, headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        assert db.get(Comic, comic_id).series_name == "Tidyapi Two"
        series_id = db.get(Comic, comic_id).series_id
    res = client.patch(f"/api/series/{series_id}", json={"name": " Tidyapi   Renamed "}, headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        assert db.get(Series, series_id).name == "Tidyapi Renamed"


def test_the_migration_tidies_names_and_keeps_keys(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        comic = import_file(db, make_cbz(Path(lib.path) / "Tidymig" / "Tidymig 001 (2020).cbz"))
        assign_series(db, comic, lib)
        dump_comic = import_file(db, make_cbz(libs / "Dump" / "Tidymig 002 (2020).cbz"))
        organizer.propose(db, dump_comic)
        db.flush()
        comic_id, series_id, dump_id = comic.id, comic.series_id, dump_comic.id
        key = db.get(Series, series_id).key
        path = comic.path
        item_key = db.scalar(select(OrganizeItem.series_key).where(OrganizeItem.comic_id == dump_id))
    engine = get_engine()
    with engine.begin() as conn:  # rows as an older version stored them (no attribute events)
        conn.execute(text("UPDATE comics SET series_name = 'Tidy  mig ' WHERE id = :id"), {"id": comic_id})
        conn.execute(text("UPDATE series SET name = ' Tidy  mig' WHERE id = :id"), {"id": series_id})
        conn.execute(text("UPDATE organize_items SET series = 'Tidy   mig' WHERE comic_id = :id"), {"id": dump_id})
    with engine.begin() as conn:
        migrations._tidy_series_names(conn)
        migrations._tidy_series_names(conn)  # a second start: nothing left to do
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        series = db.get(Series, series_id)
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == dump_id))
        assert comic.series_name == "Tidy mig" and series.name == "Tidy mig" and item.series == "Tidy mig"
        assert series.key == key and comic.series_id == series_id and comic.path == path  # nothing moved
        assert item.series_key == item_key
        assert Path(path).exists()
