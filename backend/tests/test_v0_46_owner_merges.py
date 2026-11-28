"""0.46: a merge stays until the user separates it. A "Join runs" pins its
target like a merge, and nothing automatic takes it apart: a rescan, a ComicVine match naming another volume, a full
Dump pass and an accept of a new volume of the name keep its comics, name, key and start year. The year hint never
shows on it by itself. Only the owner's Undo, "Split by runs" or own edits separate it."""

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import series_merge, series_rules
from app.services.library import assign_series
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _dump_tpbs
from tests.test_v0_45_merge import _four_runs


def _state(db, sid):
    s = db.get(Series, sid)
    comics = sorted(db.scalars(select(Comic.id).where(Comic.series_id == sid)))
    return (s.key, s.name, s.year, s.name_locked, s.name_locked_by, comics)


def test_a_join_survives_rescan_match_and_a_full_dump_pass(libs):  # noqa: F811
    with session_scope() as db:
        runs = _four_runs(db, libs, "Keepjoin")
        target_id = runs[2008].id
        out = series_merge.merge_many(db, runs[2008], [runs[y].id for y in (2009, 2010, 2011)], kind="join")
        assert len(out["merges"]) == 3
        before = _state(db, target_id)
        assert before[4] == "merge" and len(before[5]) == 7
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        # a rescan of every comic and a ComicVine match naming another volume
        for cid in before[5]:
            comic = db.get(Comic, cid)
            assign_series(db, comic, lib)
            comic.cv_volume_id = 777001
            assign_series(db, comic, lib)
        db.flush()
        assert _state(db, target_id) == before
        for cid in before[5]:
            db.get(Comic, cid).cv_volume_id = None
        # new volumes of the name in the Dump: a full pass proposes them, nothing in the library moves
        dump = _dump_tpbs(db, libs, "Keepjoin", [("v08 (2014)", "8", 2014), ("v01 - Again (2020)", "1", 2020)])
        dump_ids = [c.id for c in dump]
        db.commit()
    jobs.HANDLERS["dump_analyze"](jobs.JobContext(0), {})
    with session_scope() as db:
        assert _state(db, target_id) == before
        assert all(db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == cid)) for cid in dump_ids)
        target = db.get(Series, target_id)
        assert not series_rules.splittable(target) and series_rules.splittable(target, by_owner=True)
        assert series_rules.year_hint_hidden(target)
