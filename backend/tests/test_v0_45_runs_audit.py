"""0.45, runs and series. Typical shapes of runs (made-up names)."""

from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Series
from app.services.library import assign_series, cleanup_empty_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


def _series(db, key: str, name: str, year: int | None, **kw) -> Series:
    lib = _comics_lib(db)
    series = Series(library_id=lib.id, key=key, name=name, year=year, **kw)
    db.add(series)
    db.flush()
    return series


def _put(db, series: Series, fmt: str, number: str | None, year: int | None, *, title: str | None = None,
         cv: int | None = None, volume: int | None = None) -> Comic:
    """A library comic already filed in ``series`` (the state a merge or an older version left)."""
    lib = _comics_lib(db)
    tag = f"{fmt} {number or 'x'} ({year}) {title or ''} {series.id}".strip()
    comic = import_file(db, make_cbz(Path(lib.path) / series.name / f"{series.name} {tag}.cbz"))
    comic.series_name, comic.format, comic.number, comic.year, comic.title = series.name, fmt, number, year, title
    comic.number_value = float(number) if number is not None else None
    comic.language, comic.cv_volume_id, comic.volume, comic.series_id = "en", cv, volume, series.id
    db.flush()
    return comic


def _rescan(db, comics: list[Comic], passes: int = 3) -> list[dict[int, int]]:
    """What a rescan does for each file: assign_series, flush; the empty series go at the end of a pass."""
    seen = []
    for _ in range(passes):
        for comic in comics:
            assign_series(db, comic, comic.library)
            db.flush()
        cleanup_empty_series(db)
        db.flush()
        seen.append({c.id: c.series_id for c in comics})
    return seen


# --- automatic paths keep a comic in its current run -------------------------------------------------

def test_a_rescan_keeps_the_mixed_1991_and_2019_issues_in_their_series(libs):  # noqa: F811
    with session_scope() as db:
        mixed = _series(db, "xfaud", "Xfaud", 1991)
        old = [_put(db, mixed, "issue", str(n), 1991 + n // 12) for n in (1, 2, 3, 8, 12, 15)]
        new = [_put(db, mixed, "issue", str(n), 2019 + n // 12, volume=2019) for n in (1, 2, 3, 8, 12)]
        tpbs = [_put(db, mixed, "tpb", str(n), y, title=t) for n, y, t in ((1, 2008, "Wings"), (2, 2009, "Cold Echoes"))]
        omni = _put(db, mixed, "omnibus", "1", 2016, title="Omnibus")
        everyone = old + new + tpbs + [omni]
        before = {c.id: mixed.id for c in everyone}
        assert all(state == before for state in _rescan(db, everyone))
        assert set(db.scalars(select(Series.key).where(Series.key.like("xfaud%")))) == {"xfaud"}


def test_a_rescan_keeps_two_tpb_runs_of_one_name_apart_without_oscillating(libs):  # noqa: F811
    with session_scope() as db:
        a = _series(db, "witchaud", "Witchaud", 2014)
        b = _series(db, "witchaud@2017", "Witchaud", 2017)
        in_a = [_put(db, a, "tpb", n, y, title=t) for n, y, t in (
            (None, 2019, "Omnibus"), ("1", 2014, "The Glass Harbour"), ("2", 2015, "Lantern Children"),
            ("3", 2026, "Omnibus Volume 3"), ("5", 2022, "Salt Memories"), ("7", 2023, "Three Hares"),
            ("8", 2024, "Quiet Animals"), ("9", 2025, "Corvo Nero"), ("10", 2026, "Heron and Moth"),
            ("11", 2026, "Iron Pebble"))]
        in_b = [_put(db, b, "tpb", n, y, title=t) for n, y, t in (
            ("3", 2017, "Choir of Crows"), ("4", 2019, "Of Salt and Flame"), ("6", 2021, "Weaver's Lament"))]
        before = {**{c.id: a.id for c in in_a}, **{c.id: b.id for c in in_b}}
        assert all(state == before for state in _rescan(db, in_a + in_b))
        assert set(db.scalars(select(Series.key).where(Series.key.like("witchaud%")))) == {"witchaud", "witchaud@2017"}


def test_a_comicvine_volume_of_another_run_still_moves_the_comic(libs):  # noqa: F811
    with session_scope() as db:
        a = _series(db, "avaud", "Avaud", 2018, cv_volume_id=1001)
        b = _series(db, "avaud@2024", "Avaud", 2021, cv_volume_id=2002)
        tpb = _put(db, a, "tpb", "1", 2021, cv=2002)  # matched to the volume the other run is linked to
        stays = _put(db, a, "tpb", "2", 2022, cv=3003)  # a volume no run is linked to: stays
        issue = _put(db, a, "issue", "5", 2019, cv=1001)
        _rescan(db, [tpb, stays, issue], passes=1)
        assert tpb.series_id == b.id and stays.series_id == a.id and issue.series_id == a.id


def test_an_issue_of_another_comicvine_volume_than_its_run_goes_to_its_run(libs):  # noqa: F811
    with session_scope() as db:
        a = _series(db, "ghaud", "Ghaud", 2017, cv_volume_id=1001)
        b = _series(db, "ghaud@2019", "Ghaud", 2019, cv_volume_id=2002)
        issue = _put(db, a, "issue", "3", 2019, cv=2002)
        _rescan(db, [issue], passes=1)
        assert issue.series_id == b.id



# --- the run rule's own series never is a library run the rule kept the file apart from --------------

def test_a_dump_run_kept_apart_from_a_library_run_never_lands_in_it(libs):  # noqa: F811
    from app.services import organizer
    from tests.test_v0_44_runs import _dump_tpbs, _groups
    from tests.test_v0_45_runs import _batch_accept

    with session_scope() as db:
        # "vnaud@2012" (made by the run rule, year locked) holds v03/v04 of 2018
        locked = _series(db, "vnaud@2012", "Vnaud", 2012, year_locked=True, year_locked_by="rule")
        held = [_put(db, locked, "tpb", n, 2018, title=t) for n, t in (("3", "Embers"), ("4", "Lullaby"))]
        other = _series(db, "vnaud@2017", "Vnaud", 2017, year_locked=True, year_locked_by="rule")
        _put(db, other, "tpb", "1", 2017, title="Return Trip")
        _put(db, other, "tpb", "2", 2017, title="Land After Rain")
        tpbs = _dump_tpbs(db, libs, "Vnaud", [("v01 - Shiver", "1", 2012), ("v02 - Run", "2", 2013),
                                               ("v03 - Twist", "3", 2016)])
        ids = [c.id for c in tpbs]
        labels = {organizer.run_label(g) for g in _groups(db, tpbs).values()}
        # v03 repeats with another year and title: a run of its own, kept apart from both library runs
        assert labels == {f"o2012~{locked.id}.{other.id}"}
        target = organizer.label_target(labels.pop())
        assert target == ("own_year", 2012, frozenset({locked.id, other.id}))
        item = db.scalar(select(organizer.OrganizeItem).where(organizer.OrganizeItem.comic_id == ids[0]))
        assert organizer.existing_series(db, item, tpbs[0], target=target) is None  # never the 2018 run's card
        assert organizer.label_target("o2012") == ("own_year", 2012)
        items = [db.scalar(select(organizer.OrganizeItem.id).where(organizer.OrganizeItem.comic_id == i)) for i in ids]
        locked_id, held_ids = locked.id, [c.id for c in held]
    _batch_accept(items)
    with session_scope() as db:
        landed = {db.get(Comic, i).series_id for i in ids}
        assert len(landed) == 1 and locked_id not in landed
        assert db.get(Series, landed.pop()).key == "vnaud@2012-2"
        assert {c.id for c in db.scalars(select(Comic).where(Comic.series_id == locked_id))} == set(held_ids)


def test_own_series_skips_the_runs_it_is_told_to(libs):  # noqa: F811
    from app.services.organizer import own_series

    with session_scope() as db:
        locked = _series(db, "ownaud@2012", "Ownaud", 2012, year_locked=True)
        _put(db, locked, "tpb", "3", 2018)
        lib_id = locked.library_id
        assert own_series(db, lib_id, "ownaud", 2012)[0].id == locked.id  # joined: an earlier file of the run
        assert own_series(db, lib_id, "ownaud", 2012, exclude={locked.id}) == (None, "ownaud@2012-2")


# --- a split run of single issues never goes into a series of collected editions only ----------------

def test_split_issues_never_join_a_tpb_only_series_of_their_year(libs):  # noqa: F811
    from app.services import run_split
    from app.services.organizer import own_series

    with session_scope() as db:
        mixed = _series(db, "ivaud", "Ivaud", 1991)
        [_put(db, mixed, "issue", str(n), 1991 + (n - 1) // 12) for n in range(1, 25)]
        new = [_put(db, mixed, "issue", str(n), 2019) for n in range(2, 7)]
        tpbs = _series(db, "ivaud@2019", "Ivaud", 2019, year_locked=True, year_locked_by="rule")
        tpb = _put(db, tpbs, "tpb", "1", 2019, title="Undo")
        plan = run_split.plan(db, mixed, targets=True)
        moving = [g for g in plan["groups"] if g["kind"] == "issues" and not g["stays"]]
        assert [g["year"] for g in moving] == [2019]
        assert moving[0]["target"] is None  # the preview: a new series, never the TPB series
        run_split.apply(db, mixed)
        db.flush()
        homes = {c.series_id for c in new}
        assert len(homes) == 1 and tpbs.id not in homes
        assert db.get(Series, homes.pop()).key == "ivaud@2019-2"
        assert tpb.series_id == tpbs.id and tpbs.year_locked_by == "rule"  # the TPB run keeps the rule's lock
        assert own_series(db, tpbs.library_id, "ivaud", 2019)[0].id == tpbs.id  # its next TPB still joins it


# --- TPBs and omnibuses are numbered apart, one run's editions share its series ------------------------

def test_tpbs_and_omnibuses_of_one_name_stay_one_series(libs):  # noqa: F811
    from app.services import organizer, run_split
    from app.services.library import _pick_run
    from tests.test_v0_44_runs import _dump_tpbs, _groups
    from tests.test_v0_45_runs import _batch_accept

    with session_scope() as db:
        tpbs = _dump_tpbs(db, libs, "Twaud", [("v01 - First", "1", 2010), ("v02 - Second", "2", 2011)])
        omnis = _dump_tpbs(db, libs, "Twaud", [("Omnibus v01", "1", 2020), ("Omnibus v02", "2", 2021)])
        for c in omnis:
            c.format = "omnibus"
            db.get(organizer.OrganizeItem, db.scalar(select(organizer.OrganizeItem.id).where(
                organizer.OrganizeItem.comic_id == c.id))).format = "omnibus"
        db.flush()
        everyone = tpbs + omnis
        assert {organizer.run_label(g) for g in _groups(db, everyone).values()} == {""}  # one frame, no runs
        ids = [c.id for c in everyone]
        items = [db.scalar(select(organizer.OrganizeItem.id).where(organizer.OrganizeItem.comic_id == i)) for i in ids]
    _batch_accept(items)
    with session_scope() as db:
        homes = {db.get(Comic, i).series_id for i in ids}
        assert len(homes) == 1
        series = db.get(Series, homes.pop())
        assert series.key == "twaud"
        assert not run_split.plan(db, series)["mixed"]  # no "Split by runs" hint either
        # a third omnibus later (a rescan of a new file) joins the same series, never "twaud@2022"
        lib = series.library
        late = _put(db, series, "omnibus", "3", 2022, title="Omnibus v03")
        late.series_id = None
        assert _pick_run(db, late, lib, "twaud").id == series.id


def test_undated_omnibuses_join_the_tpb_run_not_the_issues(libs):  # noqa: F811
    """Issues (ComicVine start 2015) and a TPB run v01-v11 (2008-2013, its own
    series made by the run rule); the omnibuses v01-v03 without a year went into the issues' series (their numbers
    were "taken" by the TPBs), v02-v04 of 2024-2026 into a series of their own."""
    from app.services import organizer
    from tests.test_v0_44_runs import _dump_tpbs
    from tests.test_v0_45_runs import _batch_accept

    with session_scope() as db:
        issues = _series(db, "imaud", "Imaud", 2015, cv_volume_id=770002)
        [_put(db, issues, "issue", str(n), 2015 + n // 12) for n in (1, 2, 14)]
        run = _series(db, "imaud@2008", "Imaud", 2008, year_locked=True, year_locked_by="rule")
        [_put(db, run, "tpb", str(n), 2007 + n, title=f"Book {n}") for n in (1, 2, 3, 4)]
        omnis = _dump_tpbs(db, libs, "Imaud", [("Omnibus v01", "1", None), ("Omnibus v02", "2", None),
                                               ("Omnibus v03", "3", None), ("Omnibus Vol. 2", "2", 2024),
                                               ("Omnibus Vol. 3", "3", 2024), ("Omnibus Vol. 4", "4", 2026)])
        for c in omnis:
            c.format = "omnibus"
            item = db.scalar(select(organizer.OrganizeItem).where(organizer.OrganizeItem.comic_id == c.id))
            item.format, item.year = "omnibus", c.year
        db.flush()
        ids = [c.id for c in omnis]
        items = [db.scalar(select(organizer.OrganizeItem.id).where(organizer.OrganizeItem.comic_id == i)) for i in ids]
        issues_id, run_id = issues.id, run.id
    # their collected lists are not read yet and two series could be theirs: the matcher asks, the user picks
    with session_scope() as db:
        from app.services import run_match

        for item_id in items:
            item = db.get(organizer.OrganizeItem, item_id)
            run_match.refresh(db, item, item.comic)
            if run_match.uncertain(item):
                run_match.set_choice(db, item, f"s:{run_id}")
    _batch_accept(items)
    with session_scope() as db:
        assert {db.get(Comic, i).series_id for i in ids} == {run_id}
        assert db.scalar(select(Series.id).where(Series.key.like("imaud@20%"), Series.id != run_id)) is None
        assert all(c.format == "issue" for c in db.scalars(select(Comic).where(Comic.series_id == issues_id)))


def test_an_unnumbered_or_undated_edition_never_joins_an_issues_only_series(libs):  # noqa: F811
    from app.services.library import _pick_run

    with session_scope() as db:
        issues = _series(db, "unaud", "Unaud", 2010)
        [_put(db, issues, "issue", str(n), 2010) for n in (1, 2, 3, 4)]
        lib = issues.library
        for number, year in ((None, 2011), ("1", None), (None, None)):
            tpb = _put(db, issues, "tpb", number, year, title="Collected")
            tpb.series_id = None
            assert _pick_run(db, tpb, lib, "unaud") is None, (number, year)
            db.delete(tpb)
            db.flush()
        dated = _put(db, issues, "tpb", "1", 2011, title="Collected")
        dated.series_id = None
        assert _pick_run(db, dated, lib, "unaud").id == issues.id  # a numbered, dated TPB still joins its issues


# --- merge undo: the target's pin -------------------------------------------------------------------------------

def _merged_into(db, libs, name):  # noqa: F811
    """Merges 1-3 of three runs into one target (``series_merge.merge_many``)."""
    from app.services import series_merge
    from tests.test_v0_45_merge import _four_runs

    runs = _four_runs(db, libs, name)
    target = runs[2008]
    # 0.46: one merge per source, as "Merge series" (merge_many of these runs is a join: no pin)
    out = [series_merge.merge(db, runs[y], target, by="owner") for y in (2009, 2010, 2011)]
    db.flush()
    return target.id, [m["merge_id"] for m in out]


def test_undoing_one_of_several_merges_keeps_the_target_pinned(libs):  # noqa: F811
    from app.services import series_merge

    with session_scope() as db:
        target_id, (m1, m2, m3) = _merged_into(db, libs, "Pinmany")
        target = db.get(Series, target_id)
        assert target.name_locked and target.name_locked_by == "merge"
        series_merge.undo(db, m1)  # the first merge (the one that pinned it) while 2 and 3 are still in force
        db.flush()
        assert db.get(Series, target_id).name_locked
        series_merge.undo(db, m3)
        db.flush()
        assert db.get(Series, target_id).name_locked
        series_merge.undo(db, m2)  # the last one: the merges' pin goes
        db.flush()
        assert not db.get(Series, target_id).name_locked and db.get(Series, target_id).name_locked_by is None


def test_undo_never_clears_a_pin_the_owner_set_after_the_merge(libs):  # noqa: F811
    from app.api.library import SeriesEdit, edit_series
    from app.services import series_merge
    from tests.test_v0_44_series_split import ADMIN

    with session_scope() as db:
        target_id, merges = _merged_into(db, libs, "Pinowner")
        db.commit()
        edit_series(target_id, SeriesEdit(name="Pinowner Saga"), db=db, user=ADMIN)  # the owner renames: his pin
        for merge_id in merges:
            series_merge.undo(db, merge_id)
        db.flush()
        target = db.get(Series, target_id)
        assert target.name_locked and target.name_locked_by == "owner"


def test_a_target_pinned_before_the_merge_stays_pinned(libs):  # noqa: F811
    from app.services import series_merge
    from tests.test_v0_45_merge import _four_runs

    with session_scope() as db:
        runs = _four_runs(db, libs, "Pinbefore")
        target = runs[2008]
        target.name_locked, target.name_locked_by = True, "owner"
        out = series_merge.merge(db, runs[2009], target)
        series_merge.undo(db, out["merge_id"])
        db.flush()
        assert target.name_locked and target.name_locked_by == "owner"


def test_the_migration_tells_merge_pins_from_owner_pins(libs):  # noqa: F811
    from sqlalchemy import text

    from app.db import get_engine
    from app.migrations import _name_locked_by
    from tests.test_v0_45_merge import _four_runs

    with session_scope() as db:
        target_id, _ = _merged_into(db, libs, "Pinmigr")
        runs = _four_runs(db, libs, "Pinmigr2")
        runs[2008].name_locked = True  # pinned by a rename before 0.45
        owner_id = runs[2008].id
        db.commit()
        db.execute(text("UPDATE series SET name_locked_by = NULL WHERE id IN (:a, :b)"), {"a": target_id, "b": owner_id})
        db.commit()
    with get_engine().begin() as conn:
        _name_locked_by(conn)
    with session_scope() as db:
        assert db.get(Series, target_id).name_locked_by == "merge"
        assert db.get(Series, owner_id).name_locked_by == "owner"


# --- merges: series read again under DUMP_LOCK ----------------------------------------------------------------

def _merge_meanwhile(monkeypatch, source_id: int, into_id: int):
    """Another request's merge of ``source_id`` that holds DUMP_LOCK while this request waits for it."""
    from app import locks
    from app.services import series_merge

    original = locks.acquire_for_owner

    def acquire(*args, **kwargs):
        with session_scope() as other:
            series_merge.merge(other, other.get(Series, source_id), other.get(Series, into_id), by="other tab")
        return original(*args, **kwargs)

    monkeypatch.setattr(locks, "acquire_for_owner", acquire)


def test_a_merge_of_a_series_merged_meanwhile_answers_404(libs, monkeypatch):  # noqa: F811
    import pytest
    from fastapi import HTTPException

    from app.api.library import SeriesMergeIn, merge_series
    from app.models import SeriesMerge
    from tests.test_v0_44_series_split import ADMIN
    from tests.test_v0_45_merge import _four_runs

    with session_scope() as db:
        runs = _four_runs(db, libs, "Racemerge")
        ids = {y: s.id for y, s in runs.items()}
    _merge_meanwhile(monkeypatch, ids[2009], ids[2010])
    with session_scope() as db:
        with pytest.raises(HTTPException) as err:
            merge_series(ids[2009], SeriesMergeIn(target_id=ids[2008]), db=db, user=ADMIN)
        assert err.value.status_code == 404
    with session_scope() as db:
        rows = list(db.scalars(select(SeriesMerge).where(SeriesMerge.source_id == ids[2009])))
        assert [(r.target_id, r.comics) for r in rows] == [(ids[2010], 1)]  # no phantom row with nothing moved


def test_merge_many_reads_its_series_under_the_lock(libs, monkeypatch):  # noqa: F811
    import pytest
    from fastapi import HTTPException

    from app.api.library import SeriesMergeManyIn, merge_many_series
    from app.models import SeriesMerge
    from tests.test_v0_44_series_split import ADMIN
    from tests.test_v0_45_merge import _four_runs

    with session_scope() as db:
        runs = _four_runs(db, libs, "Racemany")
        ids = {y: s.id for y, s in runs.items()}
    _merge_meanwhile(monkeypatch, ids[2009], ids[2011])  # a source merged elsewhere meanwhile
    with session_scope() as db:
        out = merge_many_series(SeriesMergeManyIn(target_id=ids[2008], source_ids=[ids[2009], ids[2010]]),
                                db=db, user=ADMIN)
        assert [m["source_id"] for m in out["merges"]] == [ids[2010]]
        assert [f["source_id"] for f in out["failed"]] == [ids[2009]]
    monkeypatch.undo()
    _merge_meanwhile(monkeypatch, ids[2008], ids[2011])  # the target itself merged away meanwhile
    with session_scope() as db:
        with pytest.raises(HTTPException) as err:
            merge_many_series(SeriesMergeManyIn(target_id=ids[2008], source_ids=[ids[2011]]), db=db, user=ADMIN)
        assert err.value.status_code == 404
    with session_scope() as db:
        assert db.scalar(select(SeriesMerge.id).where(SeriesMerge.comics == 0)) is None
