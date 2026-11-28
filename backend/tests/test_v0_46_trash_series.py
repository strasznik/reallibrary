"""0.46: trashing the only comic of a series removed the series (``cleanup_empty_series``); the restore made
a new one without its pin, ComicVine link or description (a library full of one-comic series). The trash item
keeps the series' columns (``trash.series_row``) and the restore brings it back under its old id
(``trash.revive_series``); the 0.45 home-series rule (``_home_series``, the stored ``series_id``) still decides
everywhere else."""

import json
from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series, TrashItem
from app.services import trash
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _lib(db) -> Library:
    return db.scalar(select(Library).where(Library.name == "Comics"))


def _alone(db, libs, name: str) -> tuple[int, int]:  # noqa: F811
    lib = _lib(db)
    c = import_file(db, make_cbz(Path(lib.path) / name / f"{name} 001 (2011).cbz"))
    c.series_name, c.format, c.number, c.number_value, c.year = name, "issue", "1", 1.0, 2011
    assign_series(db, c, lib)
    db.flush()
    s = db.get(Series, c.series_id)
    s.name = f"{name} (pinned)"
    s.name_locked, s.name_locked_by = True, "owner"
    s.year, s.year_locked, s.year_locked_by = 2010, True, "owner"
    s.cv_volume_id, s.cv_issue_count, s.description, s.universe = 31337, 12, "About the series.", "Own Universe"
    db.commit()
    return c.id, s.id


def test_a_one_comic_series_comes_back_with_its_id_pin_and_link(libs):  # noqa: F811
    with session_scope() as db:
        cid, sid = _alone(db, libs, "Solo Trash")
        item = trash.move_to_trash(db, db.get(Comic, cid), commit=True)
        item_id = item.id
        assert db.get(Series, sid) is None  # the trash emptied it, as before
        row = json.loads(item.snapshot_json)[trash.SERIES_ROW]
        assert row["id"] == sid and row["cv_volume_id"] == 31337 and row["name_locked"]
    with session_scope() as db:
        comic = trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        assert comic.series_id == sid
        s = db.get(Series, sid)
        assert (s.name, s.name_locked, s.name_locked_by) == ("Solo Trash (pinned)", True, "owner")
        assert (s.year, s.year_locked, s.year_locked_by) == (2010, True, "owner")
        assert (s.cv_volume_id, s.cv_issue_count, s.description, s.universe) == (31337, 12, "About the series.",
                                                                                 "Own Universe")


def test_a_series_of_its_name_made_meanwhile_takes_the_restored_comic(libs):  # noqa: F811
    with session_scope() as db:
        cid, sid = _alone(db, libs, "Solo Taken")
        old_key = db.get(Series, sid).key
        item_id = trash.move_to_trash(db, db.get(Comic, cid), commit=True).id
        lib = _lib(db)
        newer = Series(library_id=lib.id, key=old_key, name="Solo Taken", year=2011)
        db.add(newer)
        db.flush()
        c = import_file(db, make_cbz(Path(lib.path) / "Solo Taken" / "Solo Taken 002 (2011).cbz"))
        c.series_name, c.format, c.number, c.number_value, c.year = "Solo Taken", "issue", "2", 2.0, 2011
        c.series_id = newer.id
        db.commit()
        newer_id = newer.id
    with session_scope() as db:
        comic = trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        assert comic.series_id == newer_id  # (SQLite may hand the freed id to the new series)
        s = db.get(Series, newer_id)
        assert s.name == "Solo Taken" and not s.name_locked and s.cv_volume_id is None
        assert db.scalar(select(Series.id).where(Series.name == "Solo Taken (pinned)")) is None


def test_a_freed_id_taken_by_another_series_gives_a_new_id(libs):  # noqa: F811
    with session_scope() as db:
        cid, sid = _alone(db, libs, "Solo Reused")
        item_id = trash.move_to_trash(db, db.get(Comic, cid), commit=True).id
        lib = _lib(db)
        db.add(Series(id=sid, library_id=lib.id, key="someotherseries", name="Some Other Series"))
        db.commit()
    with session_scope() as db:
        comic = trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        s = db.get(Series, comic.series_id)
        assert s.id != sid and s.name == "Solo Reused (pinned)" and s.cv_volume_id == 31337 and s.name_locked
        assert db.get(Series, sid).name == "Some Other Series"


def test_a_series_with_other_comics_is_not_snapshotted_and_the_045_home_rule_holds(libs):  # noqa: F811
    with session_scope() as db:
        lib = _lib(db)
        made = []
        for n in (1, 2):
            c = import_file(db, make_cbz(Path(lib.path) / "Duo Trash" / f"Duo Trash {n:03d} (2012).cbz"))
            c.series_name, c.format, c.number, c.number_value, c.year = "Duo Trash", "issue", str(n), float(n), 2012
            assign_series(db, c, lib)
            db.flush()
            made.append(c)
        sid = made[0].series_id
        assert made[1].series_id == sid
        db.commit()
        item = trash.move_to_trash(db, made[0], commit=True)
        assert trash.SERIES_ROW not in json.loads(item.snapshot_json)
        item_id, cid = item.id, made[0].id
    with session_scope() as db:
        comic = trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        assert comic.id == cid and comic.series_id == sid


def _night_rider(db, libs, name: str) -> tuple[int, list[int]]:  # noqa: F811
    """A series "Night Rider (2019)" (pinned, start year locked, ComicVine-linked) holds a 2019
    issue and a 1973 comic; the run rule alone would put the 1973 one into a run of its own."""
    lib = _lib(db)
    s = Series(library_id=lib.id, key=f"{name.lower().replace(' ', '')}@2019", name=name, year=2019,
               name_locked=True, name_locked_by="owner", year_locked=True, year_locked_by="owner",
               cv_volume_id=900301, cv_issue_count=7, description="The 2019 run.")
    db.add(s)
    db.flush()
    made = []
    for n, year in ((1, 2019), (2, 1973)):
        c = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {n:03d} ({year}).cbz"))
        c.series_name, c.format, c.number, c.number_value, c.year = name, "issue", str(n), float(n), year
        c.series_id = s.id
        made.append(c.id)
    db.commit()
    return s.id, made


def _fields(s: Series) -> tuple:
    return (s.key, s.name, s.year, s.name_locked, s.name_locked_by, s.year_locked, s.year_locked_by, s.cv_volume_id,
            s.cv_issue_count, s.description)


import pytest  # noqa: E402


@pytest.mark.parametrize("first", [0, 1])
def test_a_series_emptied_by_two_trashes_comes_back_whole_in_either_order(libs, first):  # noqa: F811
    name = f"Night Rider Sim{first}"
    with session_scope() as db:
        sid, ids = _night_rider(db, libs, name)
        before = _fields(db.get(Series, sid))
        items = [trash.move_to_trash(db, db.get(Comic, cid), commit=True).id for cid in ids]
        assert db.get(Series, sid) is None
        snaps = [json.loads(db.get(TrashItem, i).snapshot_json) for i in items]
        assert trash.SERIES_ROW not in snaps[0] and snaps[1][trash.SERIES_ROW]["id"] == sid  # the last one holds it
    order = [items[first], items[1 - first]]
    for item_id in order:
        with session_scope() as db:
            comic = trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
            assert comic.series_id == sid
            assert _fields(db.get(Series, sid)) == before
    with session_scope() as db:
        assert {c.series_id for c in db.scalars(select(Comic).where(Comic.id.in_(ids)))} == {sid}
        assert len(list(db.scalars(select(Series).where(Series.name == name)))) == 1  # never split


def test_deleting_the_item_that_holds_the_series_row_hands_it_over(libs):  # noqa: F811
    name = "Night Rider Handover"
    with session_scope() as db:
        sid, ids = _night_rider(db, libs, name)
        before = _fields(db.get(Series, sid))
        items = [trash.move_to_trash(db, db.get(Comic, cid), commit=True).id for cid in ids]
        trash.delete_item(db, db.get(TrashItem, items[1]))  # the one holding the row, for good
        db.commit()
        assert json.loads(db.get(TrashItem, items[0]).snapshot_json)[trash.SERIES_ROW]["id"] == sid
    with session_scope() as db:
        comic = trash.restore_item(db, db.get(TrashItem, items[0]), commit=True)
        assert comic.series_id == sid and _fields(db.get(Series, sid)) == before
