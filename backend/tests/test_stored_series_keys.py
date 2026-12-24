"""What an undo makes a series from, and what the user decided by a series' key, follow the series keys when those learn
to keep more letters (services/stored_keys.py): a series that comes back is found by the next file of its name."""

import hashlib
import json

import pytest
from sqlalchemy import select, text

from app import migrations, settings_store
from app.db import get_engine, session_scope
from app.models import (KIND_COMIC, KIND_MAGAZINE, BookRename, Comic, Library, RunCheck, Series, SeriesFix, SeriesMerge,
                        SeriesRename, TrashItem)
from app.services import creative_runs, magazines, run_split, series_merge, series_report, series_row, trash
from app.services.library import assign_series
from tests.test_creative_runs import _groups, _volumes, libs  # noqa: F401 (fixture)

NAME, OLD, NEW = "Żółty Łoś", "zotyos", "zoltylos"  # the older rule dropped "ł"


@pytest.fixture()
def lib(tmp_path):
    with session_scope() as db:
        row = Library(name="Stored keys", path=str(tmp_path), kind=KIND_COMIC)
        db.add(row)
        db.flush()
        lib_id = row.id
    yield lib_id
    with session_scope() as db:
        for table in (SeriesMerge, SeriesFix, SeriesRename, BookRename, RunCheck, TrashItem):
            db.query(table).delete()
        db.query(Comic).filter(Comic.library_id == lib_id).delete()
        db.delete(db.get(Library, lib_id))
        for key in (magazines.APART, creative_runs.SETTING, "_series_fix_splits"):
            settings_store.set_setting(db, key, {} if key == creative_runs.SETTING else [])


def _series(db, lib, key, name=NAME, year=2001, numbers=(1, 2)):
    series = Series(library_id=lib, key=key, name=name, year=year)
    db.add(series)
    db.flush()
    comics = [_comic(db, lib, series, n) for n in numbers]
    return series, comics


def _comic(db, lib, series, number, name=NAME, year=2001):
    folder = series.key if series else "new"
    comic = Comic(library_id=lib, path=f"/stored/{folder}/{number}.cbz", file_name=f"{name} {number:03d}.cbz",
                  file_ext=".cbz", number=str(number), number_value=float(number), format="issue", series_name=name,
                  series=series, year=year)
    db.add(comic)
    db.flush()
    return comic


def _migrate():
    """Two starts; the second one changes nothing."""
    def stored():
        with get_engine().connect() as conn:
            return [conn.execute(text(f"SELECT * FROM {t}")).all() for t in (
                "series", "series_merges", "series_fixes", "trash_items", "run_checks", "series_renames",
                "book_renames", "settings")]
    migrations.run(get_engine())
    once = stored()
    migrations.run(get_engine())
    assert stored() == once


def _next_file_joins(db, lib, series, number=9):
    comic = _comic(db, lib, None, number, year=series.year)
    assign_series(db, comic, db.get(Library, lib))
    return comic.series_id == series.id


def test_an_undone_merge_gives_a_series_the_next_file_finds(lib):
    with session_scope() as db:
        target, _ = _series(db, lib, "another", "Another", 2001)
        source, comics = _series(db, lib, OLD)
        sid, merge_id = source.id, series_merge.merge(db, source, target)["merge_id"]
        assert json.loads(db.get(SeriesMerge, merge_id).source_json)["key"] == OLD
    _migrate()
    with session_scope() as db:
        series_merge.undo(db, merge_id)
        source = db.get(Series, sid)
        assert source.key == NEW and _next_file_joins(db, lib, source)


def test_a_key_taken_by_another_series_makes_it_another_run(lib):
    with session_scope() as db:
        target, _ = _series(db, lib, "another", "Another", 2001)
        source, _ = _series(db, lib, OLD, year=2004)
        merge_id = series_merge.merge(db, source, target)["merge_id"]
        _series(db, lib, NEW, "Zolty Los", 2015, (5,))
    _migrate()
    with session_scope() as db:
        assert json.loads(db.get(SeriesMerge, merge_id).source_json)["key"] == f"{NEW}@2004"


def _fix(db, lib, target, sources, moved):
    row = SeriesFix(library_id=lib, action="move", summary="", target_id=target.id, comics=len(moved),
                    comics_json=json.dumps([[c.id, s.id, NAME, None] for s, c in moved]),
                    series_json=json.dumps({s.id: series_row.values(s) for s in sources}, ensure_ascii=False))
    db.add(row)
    for _s, c in moved:
        c.series_id, c.series_name = target.id, target.name
    db.flush()
    return row.id


def test_an_undone_report_group_goes_back_to_the_series_that_is_still_there(lib):
    """The source's own key changed: it is the same series, no second one is made beside it."""
    with session_scope() as db:
        target, _ = _series(db, lib, "another", "Another", 2001)
        stays, mine = _series(db, lib, OLD)
        gone, all_of = _series(db, lib, f"{OLD}@2010", year=2010, numbers=(3,))
        fix_id = _fix(db, lib, target, [stays, gone], [(stays, mine[1]), (gone, all_of[0])])
        ids = stays.id, gone.id, mine[1].id, all_of[0].id
        db.delete(gone)
    _migrate()
    with session_scope() as db:
        series_report.undo(db, fix_id)
        assert [db.get(Comic, i).series_id for i in ids[2:]] == list(ids[:2])
        assert [db.get(Series, i).key for i in ids[:2]] == [NEW, f"{NEW}@2010"]


def test_a_series_in_the_trash_and_a_split_log(lib):
    with session_scope() as db:
        source, comics = _series(db, lib, OLD, numbers=(1,))
        row = {trash.SERIES_ROW: series_row.values(source) | {"id": source.id}, "series_id": source.id}
        item = TrashItem(comic_id=comics[0].id, original_path="/a", trash_path="/b", file_name="a.cbz",
                         snapshot_json=json.dumps(row, ensure_ascii=False))
        comics[0].trashed, comics[0].series_id = True, None
        before = {f: getattr(source, f) for f in run_split.LOG_FIELDS}
        log = {"source": {"id": source.id, "library_id": lib, "before": before, "after": before}, "targets": [],
               "moves": []}
        check = RunCheck(kind="series", series_id=source.id, fingerprint="x", status="ready",
                         payload_json=json.dumps({"_applied": {"log": log}}, ensure_ascii=False))
        db.add_all([item, check])
        settings_store.set_setting(db, "_series_fix_splits", [{"id": "s", "log": log}])
        db.delete(source)
        db.flush()
        ids = item.id, check.id
    _migrate()
    with session_scope() as db:
        assert json.loads(db.get(TrashItem, ids[0]).snapshot_json)[trash.SERIES_ROW]["key"] == NEW
        logged = json.loads(db.get(RunCheck, ids[1]).payload_json)["_applied"]["log"]["source"]
        assert logged["before"]["key"] == logged["after"]["key"] == NEW
        assert settings_store.get_setting(db, "_series_fix_splits")[0]["log"]["source"]["before"]["key"] == NEW
        assert run_split.undo_groups(db, logged | {"source": logged})["source_id"]
        assert db.scalar(select(Series.key).where(Series.library_id == lib)) is None  # nothing went back: it is empty


def test_the_old_name_of_a_rename(lib):
    with session_scope() as db:
        s, comics = _series(db, lib, "new", "New")
        series = SeriesRename(series_id=s.id, library_id=lib, old_name=NAME, old_key=OLD, new_name="New", new_key="new")
        book = BookRename(comic_id=comics[0].id, series_id=s.id, old_series_name=NAME, old_series_row_name=NAME,
                          old_series_key=f"{OLD}@2001", new_series_name="New", new_series_key="new")
        db.add_all([series, book])
        db.flush()
        ids = series.id, book.id
    _migrate()
    with session_scope() as db:
        assert db.get(SeriesRename, ids[0]).old_key == NEW
        assert db.get(BookRename, ids[1]).old_series_key == f"{NEW}@2001"


def test_a_magazine_kept_apart_and_the_answers_about_creative_runs_stay(lib):
    with session_scope() as db:
        db.get(Library, lib).kind = KIND_MAGAZINE
        s, _ = _series(db, lib, OLD)
        _series(db, lib, "plain", "Plain")
        settings_store.set_setting(db, magazines.APART, [[lib, OLD], [lib, "plain"], [lib, "gone"]])
        no, yes = {"same": False, "confidence": "high"}, {"same": True, "confidence": "high"}
        settings_store.set_setting(db, creative_runs.SETTING, {
            creative_runs.pair_key(lib, OLD, 2011, 2014, "a writer"): no,
            creative_runs.pair_key(lib, "plain", 2011, 2014, "a writer"): yes,
            creative_runs.pair_key(lib, "plain", 2014, 2018, "m osiecki"): no})
        comic = db.scalar(select(Comic).join(Series, Comic.series_id == Series.id).where(
            Series.key == "plain", Series.library_id == lib))
        comic.creators_json = json.dumps({"writer": ["Marek Łosiecki", "Ann Writer"]})
        sid = s.id
    _migrate()
    with session_scope() as db:
        assert settings_store.get_setting(db, magazines.APART) == [[lib, NEW], [lib, "plain"], [lib, "gone"]]
        assert magazines.parent_magazine(db, db.get(Series, sid)) is None
        assert creative_runs.answers(db) == {creative_runs.pair_key(lib, NEW, 2011, 2014, "a writer"): no,
                                             creative_runs.pair_key(lib, "plain", 2011, 2014, "a writer"): yes,
                                             creative_runs.pair_key(lib, "plain", 2014, 2018, "m losiecki"): no}


def test_a_skipped_group_stays_skipped_when_only_its_key_changed(libs):  # noqa: F811
    with session_scope() as db:
        _volumes(db, "Skipkey", matched=True)
        group = next(g for g in _groups(db, "Skipkey") if g["action"] == "creative")
        data = series_report.load()
        old_id = hashlib.sha1(b"the same group under its older title key").hexdigest()[:16]
        next(g for g in data["groups"] if g["id"] == group["id"])["id"] = old_id
        series_report.save(data | {"skipped": [old_id]})
        again = series_report.build(db)
        assert again["skipped"] == [group["id"]]
        db.rollback()


@pytest.mark.parametrize(("name", "new"), [("Example C++", "examplecplusplus"), ("Example C#", "examplecsharp")])
def test_the_undo_of_a_merge_follows_the_keys_of_letters_with_a_sign(lib, name, new):
    with session_scope() as db:
        target, _ = _series(db, lib, "example", "Example", 2001)
        gone, _ = _series(db, lib, "examplec", name, 2001, (3, 4))
        done = series_merge.merge(db, gone, target)
        row = db.get(SeriesMerge, done["merge_id"])
        assert json.loads(row.source_json)["key"] == "examplec"  # as an older version stored it
    _migrate()
    with session_scope() as db:
        back = db.get(Series, series_merge.undo(db, done["merge_id"])["source_id"])
        assert back.key == new
