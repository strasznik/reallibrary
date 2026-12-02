"""0.46: one "who decided" model for series (``services/series_rules.py``). Owner > merge > rule >
automatic, read the same way by the accept, automatic paths (rescan, ComicVine/AI match), "Split by runs", "Join
runs", "Merge series" and their undo. The 0.45's cases: a series the run rule locked could not be split
(a long-running series mixing two runs), a join pinned its target, an owner's start year on an issue frame relabelled the rule's
TPB run as the owner's, and a comic whose series name the owner typed was moved by its ComicVine volume."""

import json
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select, text

from app import migrations
from app.db import get_engine, session_scope
from app.models import Comic, Library, OrganizeItem, Series, SeriesMerge
from app.services import organizer, run_join, run_split, series_merge, series_rules
from app.services.library import assign_series, cleanup_empty_series, lock
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _dump_tpbs
from tests.test_v0_45_merge import _four_runs
from tests.test_v0_45_runs import RUN, _batch_accept, _issue_series


def _lib(db) -> Library:
    return db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))


def _items(db, comics) -> list[int]:
    return [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == c.id)) for c in comics]


def test_the_rules_rank_owner_merge_rule():
    s = SimpleNamespace(name_locked=False, name_locked_by=None, year_locked=False, year_locked_by=None, year=None)
    assert series_rules.decided_by(s) is None and series_rules.splittable(s) and not series_rules.holds(s)
    assert series_rules.lock_year(s, 2012, series_rules.RULE) and s.year == 2012
    assert series_rules.splittable(s) and series_rules.joinable(s) and series_rules.holds(s)
    assert not series_rules.year_free(s)
    assert series_rules.lock_year(s, 2012, series_rules.OWNER) and s.year_locked_by == "owner"  # the owner confirms
    assert not series_rules.lock_year(s, 2015, series_rules.RULE) and s.year == 2012  # never downgraded
    assert not series_rules.splittable(s)
    t = SimpleNamespace(name_locked=False, name_locked_by=None, year_locked=False, year_locked_by=None)
    assert series_rules.lock_name(t, series_rules.MERGE) and series_rules.decided_by(t) == "merge"
    assert not series_rules.splittable(t)
    assert series_rules.lock_name(t, series_rules.OWNER) and t.name_locked_by == "owner"
    assert not series_rules.lock_name(t, series_rules.MERGE) and t.name_locked_by == "owner"
    assert not series_rules.unlock_name(t, series_rules.MERGE) and t.name_locked  # only who set it
    assert series_rules.unlock_name(t, series_rules.OWNER) and not t.name_locked and t.name_locked_by is None
    old = SimpleNamespace(name_locked=True, name_locked_by=None, year_locked=True, year_locked_by=None)
    assert series_rules.name_by(old) == "owner" and series_rules.year_by(old) == "owner"  # pre-0.45 rows


def test_lifecycle_accept_rescan_match_split_join_merge_undo(libs):  # noqa: F811
    """Dump -> accept (the run rule's own series, a rule lock) -> rescan and a ComicVine match keep everything ->
    a rule-locked series mixing two runs is splittable (the 0.45 case) -> the split run joins nothing it should not
    -> a join pins nothing and is undone -> a real merge pins, blocks split and join, and its undo unpins."""
    name = "Lfcy"
    with session_scope() as db:
        _issue_series(db, name)  # the single issues of the name (ComicVine volume 85110, start 2015)
        tpbs = _dump_tpbs(db, libs, name, RUN + [("v01 - Reboot", "1", 2016), ("Vol. 2 - War Machines", "2", 2016)])
        items, ids = _items(db, tpbs), [c.id for c in tpbs]
        # a series is a run: between the issues' run and the editions' series the matcher asks; the user picks
        from app.services import run_match

        for item_id in items[-2:]:  # the two volumes of the 2016 run
            run_match.set_choice(db, db.get(OrganizeItem, item_id), "y:2016")
    _batch_accept(items)
    with session_scope() as db:
        lib = _lib(db)
        run = db.get(Series, db.get(Comic, ids[0]).series_id)
        reboot = db.get(Series, db.get(Comic, ids[-1]).series_id)
        assert run.id != reboot.id
        assert series_rules.year_by(run) == "rule" and series_rules.year_by(reboot) == "owner"  # the user's pick
        homes = {cid: db.get(Comic, cid).series_id for cid in ids}
        # a rescan (assign_series without a target) and a ComicVine match of another volume move nothing
        for cid in ids:
            comic = db.get(Comic, cid)
            comic.cv_volume_id = 4242
            assign_series(db, comic, lib)
        db.flush()
        assert {cid: db.get(Comic, cid).series_id for cid in ids} == homes
        assert db.get(Series, run.id).year == 2008 and series_rules.year_by(db.get(Series, run.id)) == "rule"
        for cid in ids:
            db.get(Comic, cid).cv_volume_id = None
        # the 0.45 case: an older version put the reboot's v01 into the rule's series; 0.45 refused the split
        stray = db.get(Comic, ids[len(RUN)])
        stray.series_id = run.id
        db.flush()
        plan = run_split.plan(db, run)
        assert not plan["pinned"] and plan["mixed"]
        out = run_split.apply(db, run)
        assert out["comic_ids"] == [stray.id]
        moved_to = db.get(Series, db.get(Comic, stray.id).series_id)
        assert moved_to.id == reboot.id and series_rules.year_by(moved_to) == "owner"  # the owner's split
        assert series_rules.year_by(db.get(Series, run.id)) == "rule"  # the series that stayed keeps the rule's
        db.commit()


def test_a_join_pins_like_a_merge_and_its_undo_gives_the_runs_back(libs):  # noqa: F811
    """A merge stays until the user separates it: a join pins its target
    like a merge (0.46's "a join pins nothing" reversed); the undo of the last one unpins it."""
    with session_scope() as db:
        runs = _four_runs(db, libs, "Jnpn")
        target = runs[2008]
        plan = run_join.plan(db, target)
        assert plan["target_id"] == target.id
        assert series_merge.is_join(db, target, plan["source_ids"])
        out = series_merge.merge_many(db, target, plan["source_ids"], by="owner", kind="join")
        assert len(out["merges"]) == 3
        target = db.get(Series, target.id)
        assert target.name_locked and target.name_locked_by == "merge"
        assert not series_rules.splittable(target) and series_rules.splittable(target, by_owner=True)
        assert run_join.plan(db, target) is None and not run_split.plan(db, target)["mixed"]  # no hint nags
        rows = [db.get(SeriesMerge, m["merge_id"]) for m in out["merges"]]
        assert all(json.loads(r.source_json)[series_merge.JOIN] is True for r in rows)
        back = series_merge.undo(db, rows[0].id)
        db.flush()
        assert db.get(Series, target.id).name_locked  # two joins into it are still active
        source = db.get(Series, back["source_id"])
        assert source.key == "jnpn@2009" and series_rules.year_by(source) == "rule" and not source.name_locked
        for r in rows[1:]:
            series_merge.undo(db, r.id)
        db.flush()
        target = db.get(Series, target.id)
        assert not target.name_locked and target.name_locked_by is None  # the last one unpins
        assert run_join.plan(db, target)["target_id"] == target.id  # offered as one join again
        db.commit()


def test_a_merge_pins_and_blocks_split_and_join_until_its_undo(libs):  # noqa: F811
    with session_scope() as db:
        runs = _four_runs(db, libs, "Mrgp")
        lib = _lib(db)
        other = Series(library_id=lib.id, key="mrgpsaga", name="Mrgp Saga", year=2012)
        db.add(other)
        db.flush()
        c = import_file(db, make_cbz(libs / "Comics" / "Mrgp Saga" / "Mrgp Saga v01 (2012).cbz"))
        c.format, c.series_id, c.series_name, c.year = "tpb", other.id, "Mrgp Saga", 2012
        c.number, c.number_value = "1", 1.0
        db.flush()
        target = runs[2011]
        assert not series_merge.is_join(db, target, [other.id])
        out = series_merge.merge_many(db, target, [other.id], by="owner")
        target = db.get(Series, target.id)
        assert series_rules.name_by(target) == "merge"
        assert not series_rules.splittable(target) and not run_join.joinable(target)
        assert run_split.plan(db, target)["pinned"]  # the hint: never on a merged series
        assert not run_split.plan(db, target, by_owner=True)["pinned"]  # the owner may still split it
        series_merge.undo(db, out["merges"][0]["merge_id"])
        db.flush()
        target = db.get(Series, target.id)
        assert series_rules.name_by(target) is None and series_rules.splittable(target)
        db.commit()


def test_an_owner_start_year_on_issues_never_takes_the_rules_tpb_run(libs):  # noqa: F811
    """Issues of 2019 with the owner's start year 2019 must not be filed into the rule's TPB series
    ``key@2019``, nor its lock become the owner's."""
    name = "Owyr"
    with session_scope() as db:
        lib = _lib(db)
        tpbs = Series(library_id=lib.id, key="owyr@2019", name=name, year=2019, year_locked=True,
                      year_locked_by="rule")
        db.add(tpbs)
        db.flush()
        for n in (1, 2):
            c = import_file(db, make_cbz(Path(lib.path) / name / f"{name} v{n:02d} (2019).cbz"))
            c.format, c.series_id, c.series_name, c.year = "tpb", tpbs.id, name, 2019
            c.number, c.number_value = str(n), float(n)
        db.flush()
        cleanup_empty_series(db)
        dump = []
        for n in (1, 2, 3):
            comic = import_file(db, make_cbz(libs / "Dump" / f"{name} {n:03d} (2019).cbz"))
            comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(n), float(n)
            comic.year, comic.volume, comic.language = 2019, None, "en"
            dump.append(comic)
        items = [organizer.propose(db, c) for c in dump]
        db.flush()
        for item in items:
            organizer.update_item(db, item, {"run_year": 2019}, propagate=False)
        db.flush()
        label = organizer.run_label(organizer.dump_group_keys(db, [(i, c) for i, c in zip(items, dump)])[dump[0].id])
        assert label == "y2019"  # a new run of 2019, not ``run<tpbs>``
        target = organizer.accept_target(db, items[0], dump[0])
        assert organizer.existing_series(db, items[0], dump[0], target=target) is None
        item_ids, ids, tpbs_id = [i.id for i in items], [c.id for c in dump], tpbs.id
    _batch_accept(item_ids)
    with session_scope() as db:
        homes = {db.get(Comic, cid).series_id for cid in ids}
        assert len(homes) == 1 and tpbs_id not in homes
        issues = db.get(Series, homes.pop())
        assert issues.year == 2019 and series_rules.year_by(issues) == "owner"
        assert series_rules.year_by(db.get(Series, tpbs_id)) == "rule"  # not relabelled


def test_a_comic_whose_series_name_the_owner_typed_stays_put(libs):  # noqa: F811
    name = "Hldn"
    with session_scope() as db:
        lib = _lib(db)
        free = Series(library_id=lib.id, key="hldn", name=name, year=2010)
        linked = Series(library_id=lib.id, key="hldn@2020", name=name, year=2020, cv_volume_id=7777)
        db.add_all([free, linked])
        db.flush()
        made = []
        for n in (1, 2):
            c = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {n:03d} (2010).cbz"))
            c.series_name, c.format, c.number, c.number_value, c.year = name, "issue", str(n), float(n), 2010
            c.series_id = free.id
            made.append(c)
        other = import_file(db, make_cbz(Path(lib.path) / name / f"{name} 001 (2020).cbz"))
        other.series_name, other.format, other.number, other.number_value, other.year = name, "issue", "1", 1.0, 2020
        other.series_id, other.cv_volume_id = linked.id, 7777
        db.flush()
        cleanup_empty_series(db)
        held, loose = made
        lock(held, "series_name")  # the owner typed it in the editor
        for comic in made:
            comic.cv_volume_id = 7777  # a ComicVine match naming the other run's volume
            assign_series(db, comic, lib)
        db.flush()
        assert held.series_id == free.id  # 0.45 moved it
        assert loose.series_id == linked.id  # nobody decided: its ComicVine volume moves it, as before
        db.commit()


def test_migration_keeps_joins_pinned_and_clears_stray_deciders(libs):  # noqa: F811
    """Three 0.45 joins into one target. The one-time unpinning of 0.45 joins
    is gone: the target stays pinned; a decider without its lock is still cleared."""
    with session_scope() as db:
        runs = _four_runs(db, libs, "Mgjn")
        target = runs[2008]
        for year in (2009, 2010, 2011):  # the 0.45 joins: merges with a pin, no JOIN marker
            series_merge.merge(db, runs[year], target, by="owner")
        db.flush()
        lib = _lib(db)
        stray = Series(library_id=lib.id, key="mgjnstray", name="Mgjn Stray", year_locked=False, year_locked_by="rule",
                       name_locked=False, name_locked_by="owner")
        db.add(stray)
        db.flush()
        ids = target.id, stray.id
        db.commit()
    for _ in range(2):
        with get_engine().begin() as conn:
            migrations._series_rules(conn)
    with session_scope() as db:
        joined, stray = (db.get(Series, i) for i in ids)
        assert joined.name_locked and joined.name_locked_by == "merge"
        assert not any(json.loads(m.source_json).get("_join") for m in db.scalars(
            select(SeriesMerge).where(SeriesMerge.target_id == joined.id)))
        assert stray.year_locked_by is None and stray.name_locked_by is None
