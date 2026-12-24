"""A series never gets the id of a series that is gone (services/series_ids.py): what other rows keep about the old one
(the AI's answer, a merge to undo, a trashed variant cover) must not show on the new one."""

import json

from sqlalchemy import func, select

from app.db import session_scope
from app.models import Library, RunCheck, Series, Setting, VariantCover
from app.services import run_check, series_ids, series_merge, series_row
from app.services.library import cleanup_empty_series
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_user_series_kept import _series


def _newest(db):
    return db.scalar(select(func.max(Series.id)))


def test_the_id_of_the_newest_series_is_not_given_again(libs):  # noqa: F811
    with session_scope() as db:
        target, _ = _series(db, "Idhero", 2001, [1, 2])
        gone, comics = _series(db, "Idhero Two", 2010, [3])
        assert gone.id == _newest(db)
        gone_id = gone.id
        db.add(RunCheck(kind="series", series_id=gone_id, comic_ids_json=json.dumps([c.id for c in comics]),
                        fingerprint="x", status="ready", verdict="several", decided="dismissed", payload_json="{}"))
        done = series_merge.merge(db, gone, target)
        fresh, other = _series(db, "Idfresh", 2020, [1])
        lib = db.get(Library, target.library_id)
        pair = [Series(library_id=lib.id, key=f"idpair{n}", name="Idpair") for n in (1, 2)]
        db.add_all(pair)
        db.flush()
        assert gone_id < fresh.id < pair[0].id < pair[1].id
        assert run_check.series_view(db, fresh) is None
        series_merge.undo(db, done["merge_id"])
        assert db.get(Series, gone_id).name == "Idhero Two"  # the old one still comes back under its own id
        db.rollback()


def test_an_install_that_never_counted_starts_over_every_id_it_remembers(libs):  # noqa: F811
    with session_scope() as db:
        one, _ = _series(db, "Idcount", 2001, [1])
        high = one.id + 40
        db.add(VariantCover(series_id=high, path="/none/idcount.jpg", file_name="idcount.jpg", trashed=True))
        db.flush()
        db.delete(db.get(Setting, series_ids.KEY))
        db.flush()
        after, _ = _series(db, "Idcount After", 2001, [1])
        assert after.id > high
        db.rollback()


def test_an_answer_about_other_comics_is_not_shown(libs):  # noqa: F811
    with session_scope() as db:
        series, comics = _series(db, "Idanswer", 2001, [1, 2])
        row = RunCheck(kind="series", series_id=series.id, comic_ids_json=json.dumps([comics[-1].id + 1000]),
                       fingerprint="x", status="ready", verdict="several", payload_json="{}")
        db.add(row)
        db.flush()
        assert run_check.series_view(db, series) is None
        row.comic_ids_json = json.dumps([comics[0].id, comics[-1].id + 1000])
        db.flush()
        assert run_check.series_view(db, series)["verdict"] == "several"
        db.rollback()


def test_an_emptied_series_frees_no_id(libs):  # noqa: F811
    with session_scope() as db:
        gone, comics = _series(db, "Idempty", 2001, [1])
        gone_id = gone.id
        db.delete(comics[0])
        db.flush()
        cleanup_empty_series(db)
        db.expire_all()
        assert db.get(Series, gone_id) is None
        assert _series(db, "Idempty Next", 2001, [1])[0].id > gone_id
        db.rollback()


def test_an_undo_that_needs_another_id_takes_one_never_used(libs):  # noqa: F811
    with session_scope() as db:
        taken, _ = _series(db, "Idtaken", 2001, [1])
        gone, comics = _series(db, "Idfreed", 2001, [1])
        gone_id = gone.id
        db.delete(comics[0])
        db.flush()
        cleanup_empty_series(db)
        db.expire_all()
        row = series_row.values(taken) | {"key": "idtaken@2050"}
        back = series_row.revive(db, taken.library_id, row, taken.id)
        assert back.id > gone_id > taken.id
        db.add(back)
        db.flush()
        assert _series(db, "Idfreed Next", 2001, [1])[0].id > back.id  # the count goes on after it
        db.rollback()
