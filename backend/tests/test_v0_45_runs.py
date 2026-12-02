"""0.45: a run of TPBs must not split into several series. A series of TPBs v01-v11 (2008-2013, one run, "v05"
dated 2008) accepted from the Dump in one batch next to a series of single issues of the same name (ComicVine start
2015) could become ``key@2008``, ``@2009``, ``@2010`` and ``@2011``: the accept job filed the files one by one, each
without the others accepted with it (``organizer._dump_siblings`` hid "queued" files), and
``library.volume_runs`` replayed the library's runs by year, so a volume dated before every volume of a run
started a run of its own. Rules now: a numbered TPB sequence without a repeated number is one run whatever its
years; only a repeated number with another year and title starts another run."""

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, OrganizeItem, Series
from app.services import organizer
from app.services.library import _pick_run, assign_series, cleanup_empty_series, volume_runs
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib, _dump_tpbs, _groups, _library_issues

NAME = "Lntc"
# (title, number, year): file-name years
RUN = [("v01 - The Seven Lanterns", "1", 2008), ("v02 - Long Watch Book 1", "2", 2009),
       ("v03 - Long Watch Book 2", "3", 2010), ("v04 - Unwound", "4", 2011), ("Vol. 05 - Shadowed", "5", 2008),
       ("Vol. 06 - Steadfast Book 2", "6", 2011), ("v07 - My Gremlins", "7", 2011), ("Vol. 08 - Unbendable", "8", 2012),
       ("Vol. 09 - Ember", "9", 2012), ("Vol. 10 - Long Road Home", "10", 2013), ("Vol. 11 - The Horizon", "11", 2013)]
# the order a job may file them in (v07, v04, v03, v02, v01, v11, v10, v09, v08, v06, v05)
BATCH_ORDER = [6, 3, 2, 1, 0, 10, 9, 8, 7, 5, 4]
# another run of the name left in the Dump next to it (the repeated numbers that made the rule split)
OTHER = [("v01 - Restart", "1", 2016), ("Vol. 2 - The Iron Engines", "2", 2016), ("v03 - Quiet War II", "3", 2017),
         ("Vol. 05 - Steadfast Book 1", "5", 2010)]


def _issue_series(db, name: str = NAME) -> int:
    issues = _library_issues(db, name, [("96", 1977, "issue"), ("1", 2015, "issue"), ("14", 2016, "issue")])
    series = db.get(Series, issues[0].series_id)
    series.year, series.cv_volume_id = 2015, 770002  # a ComicVine volume starting 2015, issues 1977-2016
    for c in issues:
        c.series_id = series.id
    db.flush()
    cleanup_empty_series(db)
    db.flush()
    return series.id


def _batch_accept(item_ids: list[int]) -> None:
    """What ``dump_apply`` does: every accepted item "queued" first, then filed one at a time."""
    with session_scope() as db:
        jobs._mark_queued(db, item_ids)
    for item_id in item_ids:
        with session_scope() as db:
            organizer.apply_item(db, db.get(OrganizeItem, item_id), allow_duplicate=True)


def _run_series(db, ids: list[int]) -> set[int]:
    return {db.get(Comic, cid).series_id for cid in ids}


def test_the_rule_keeps_a_tpb_sequence_without_repeats_one_run():
    new = [(i, float(n), y, t) for i, (t, n, y) in enumerate(RUN)]
    assert volume_runs([], new) == {}  # no number repeats: nothing splits, whatever the years
    with_other = volume_runs([], new + [(100 + i, float(n), y, t) for i, (t, n, y) in enumerate(OTHER)])
    assert {with_other[i] for i in range(len(RUN))} == {"y2008"}  # one run, v05 "2008" included
    assert with_other[100] == with_other[101] == with_other[102] == "y2016"
    assert with_other[103] == "y2010"  # the second v05 (another year and title): another run


def test_a_volume_dated_before_a_library_run_joins_it():
    fixed = [("run457", 4.0, 2011, "Unwound"), ("run457", 7.0, 2011, "My Gremlins")]
    other = [(9, 3.0, 2017, "Quiet War II")]  # a v03 of another run in the Dump: the rule runs (forced)
    assert volume_runs(fixed, [(1, 3.0, 2010, "Long Watch Book 2")] + other)[1] == "run457"
    assert volume_runs(fixed, [(2, 1.0, 2008, "Five Nightmares")], force=True) == {2: "run457"}
    # a lower number dated after the run's next volume is no part of it: another run
    assert volume_runs(fixed, [(3, 1.0, 2016, "Reboot")], force=True) == {3: "y2016"}


def test_the_batch_accept_makes_one_series(libs):  # noqa: F811
    with session_scope() as db:
        issues_id = _issue_series(db, "Lnta")
        tpbs = _dump_tpbs(db, libs, "Lnta", RUN)
        ids = [c.id for c in tpbs]
        items = [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == c.id)) for c in tpbs]
    _batch_accept([items[i] for i in BATCH_ORDER])
    with session_scope() as db:
        homes = _run_series(db, ids)
        assert len(homes) == 1 and issues_id not in homes  # one run, not the single issues' series
        series = db.get(Series, homes.pop())
        assert series.year == 2008
        assert len(list(db.scalars(select(Series).where(Series.key.like("lnta%"))))) == 2


def test_the_frame_with_another_run_in_the_dump(libs):  # noqa: F811
    """Another run in the Dump too: v01-v03 of the 2016 run and a second v05 (2010): repeated numbers, so
    the rule replays the runs. The 11 accepted together still go to one series; the others stay in the Dump."""
    with session_scope() as db:
        issues_id = _issue_series(db, "Lntb")
        tpbs = _dump_tpbs(db, libs, "Lntb", RUN + OTHER)
        ids = [c.id for c in tpbs]
        items = [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == c.id)) for c in tpbs]
        labels = {organizer.run_label(v) for k, v in _groups(db, tpbs).items() if k in ids[:len(RUN)]}
        assert labels == {"o2008"}  # what the Dump page shows for the 11: one frame
    _batch_accept([items[i] for i in BATCH_ORDER])
    with session_scope() as db:
        homes = _run_series(db, ids[:len(RUN)])
        assert len(homes) == 1 and issues_id not in homes
        assert all(db.get(Comic, cid).library.is_dump for cid in ids[len(RUN):])
    # and the other run, accepted later, is a series of its own (v01-v03 2016-2017); the 2010 v05 another.
    # A series is a run: between the issues' run and the editions' series the matcher asks, and the user picks
    with session_scope() as db:
        from app.services import run_match

        for item_id in items[len(RUN):len(RUN) + 3]:
            item = db.get(OrganizeItem, item_id)
            run_match.refresh(db, item, item.comic)
            assert run_match.uncertain(item)
            run_match.set_choice(db, item, "y:2016")
    _batch_accept(items[len(RUN):len(RUN) + 3])
    _batch_accept(items[-1:])
    with session_scope() as db:
        assert len(_run_series(db, ids[len(RUN):len(RUN) + 3])) == 1
        assert _run_series(db, ids[len(RUN):len(RUN) + 3]).isdisjoint(homes | {issues_id})
        assert _run_series(db, ids[-1:]).isdisjoint(homes | {issues_id})


def test_one_at_a_time_in_the_batch_order_also_makes_one_series(libs):  # noqa: F811
    with session_scope() as db:
        _issue_series(db, "Lntd")
        tpbs = _dump_tpbs(db, libs, "Lntd", RUN + OTHER)
        ids = [c.id for c in tpbs]
        items = [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == c.id)) for c in tpbs]
    for i in BATCH_ORDER:  # eleven separate accepts
        _batch_accept([items[i]])
    with session_scope() as db:
        assert len(_run_series(db, ids[:len(RUN)])) == 1


def test_pick_run_puts_an_early_volume_into_a_year_locked_tpb_run(libs):  # noqa: F811
    """A rescan / ComicVine match of "v01 (2008)" next to a TPB-only run year-locked at 2011 (made by the rule)."""
    with session_scope() as db:
        lib = _comics_lib(db)
        _issue_series(db, "Lnte")
        run = Series(library_id=lib.id, key="lnte@2011", name="Lnte", year=2011, year_locked=True)
        db.add(run)
        db.flush()
        tpbs = _dump_tpbs(db, libs, "Lnte", [RUN[6], RUN[3], RUN[0]])
        for c in tpbs[:2]:
            c.series_id = run.id
        db.flush()
        picked = _pick_run(db, tpbs[2], lib, "lnte")
        assert picked is run, (picked.key, picked.year, [(s.key, s.year) for s in db.scalars(select(Series))])
        tpbs[2].library_id = lib.id
        assign_series(db, tpbs[2], lib)
        assert tpbs[2].series_id == run.id
