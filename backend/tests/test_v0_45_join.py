"""0.45: "Join runs" finds series of one name that the run rule makes one run (a run rule can over-split
a volume series v01-v11 into several ``key@year`` series) and joins them with the 0.42 merge, one undo per
source. A start year the run rule locked does not block it; the owner's does. ``Series.year_locked_by`` says who."""

from sqlalchemy import select, text

from app import migrations
from app.db import get_engine, session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import run_join, run_split
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_start_year import _setup as _start_year_setup
from tests.test_v0_45_merge import _four_runs
from tests.test_v0_45_runs import BATCH_ORDER, RUN, _batch_accept, _dump_tpbs, _issue_series


def test_the_split_run_is_offered_as_one_join_into_its_earliest_series(libs):  # noqa: F811
    with session_scope() as db:
        runs = _four_runs(db, libs, "Joinone")
        issues_id = _issue_series(db, "Joinone")  # single issues of the name: never part of the join
        out = run_join.plan(db, runs[2010])
        assert out["target_id"] == runs[2008].id
        assert out["source_ids"] == [runs[2009].id, runs[2010].id, runs[2011].id]
        assert [s["comics"] for s in out["series"]] == [2, 1, 1, 3]
        assert run_join.plan(db, db.get(Series, issues_id)) is None
        # the owner's start year blocks: that series is left out, the others still join
        runs[2009].year_locked_by = "owner"
        db.flush()
        assert runs[2009].id not in run_join.plan(db, runs[2010])["source_ids"]
        assert run_join.plan(db, runs[2009]) is None
        runs[2010].name_locked = True  # pinned: left out too
        db.flush()
        assert run_join.plan(db, runs[2008])["source_ids"] == [runs[2011].id]


def test_two_real_runs_are_not_joined(libs):  # noqa: F811
    """v01 repeats with another year and title: two runs stay two series."""
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        made = []
        for key, year, specs in (("jointwo@2002", 2002, ((1, 2002, "First Light"), (2, 2003, "Last"))),
                                 ("jointwo@2009", 2009, ((1, 2009, "Wings"), (2, 2009, "Cold Echoes")))):
            s = Series(library_id=lib.id, key=key, name="Jointwo", year=year, year_locked=True, year_locked_by="rule")
            db.add(s)
            db.flush()
            for n, y, title in specs:
                c = import_file(db, make_cbz(libs / "Comics" / "Jointwo" / f"Jointwo v{n:02d} - {title} ({y}).cbz"))
                c.format, c.series_id, c.number, c.number_value, c.year, c.title = "tpb", s.id, str(n), float(n), y, title
            made.append(s)
        db.flush()
        assert run_join.plan(db, made[0]) is None and run_join.plan(db, made[1]) is None


def test_series_page_offers_join_and_the_merge_ignores_a_rule_lock(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.main import app
    from tests.test_delete_tag import H, _client

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    with session_scope() as db:
        runs = _four_runs(db, libs, "Joinapi")
        ids = {y: s.id for y, s in runs.items()}
    admin = _client(app, "join-admin", admin=True)
    try:
        detail = admin.get(f"/api/series/{ids[2010]}", headers=H).json()
        join = detail["join_runs"]
        assert join["target_id"] == ids[2008] and detail["year_locked_by"] == "rule"
        res = admin.post("/api/series/merge", json={"target_id": join["target_id"], "source_ids": join["source_ids"]},
                         headers=H)
        assert res.status_code == 200, res.text
        assert len(res.json()["merges"]) == 3 and not res.json()["failed"]
        after = admin.get(f"/api/series/{ids[2008]}", headers=H).json()
        assert len(after["comics"]) == 7 and after["join_runs"] is None and after["year"] == 2008
        # an undo gives the source back with its year lock and who set it
        undo = admin.post(f"/api/series-merges/{res.json()['merges'][0]['merge_id']}/undo", headers=H)
        assert undo.status_code == 200, undo.text
        with session_scope() as db:
            back = db.get(Series, ids[2009])
            assert back.year_locked and back.year_locked_by == "rule"
    finally:
        admin.__exit__(None, None, None)


def test_who_locked_the_year(libs):  # noqa: F811
    # the run rule's own series on accept: "rule"
    with session_scope() as db:
        _issue_series(db, "Joinlock")
        tpbs = _dump_tpbs(db, libs, "Joinlock", RUN + [("v01 - Restart", "1", 2016)])
        items = [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == c.id)) for c in tpbs]
        ids = [c.id for c in tpbs]
    _batch_accept([items[i] for i in BATCH_ORDER])
    with session_scope() as db:
        series = db.get(Series, db.get(Comic, ids[0]).series_id)
        assert series.year_locked and series.year_locked_by == "rule"
        assert len({db.get(Comic, i).series_id for i in ids[:len(RUN)]}) == 1
    # the owner's start year in the Dump: "owner"
    with session_scope() as db:
        lib, old, files, items = _start_year_setup(db, libs, "Joinowner")
        item = items[0]
        item.run_year = 2031
        item_id, comic_id = item.id, item.comic_id
    _batch_accept([item_id])
    with session_scope() as db:
        series = db.get(Series, db.get(Comic, comic_id).series_id)
        assert series.year_locked and series.year_locked_by == "owner"


def test_split_by_runs_locks_as_the_owner(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        s = Series(library_id=lib.id, key="joinsplit", name="Joinsplit", year=2002)
        db.add(s)
        db.flush()
        for n, y, title in ((1, 2002, "First Light"), (2, 2003, "Last"), (1, 2009, "Wings"), (2, 2009, "Echoes")):
            c = import_file(db, make_cbz(libs / "Comics" / "Joinsplit" / f"Joinsplit v{n:02d} - {title} ({y}).cbz"))
            c.format, c.series_id, c.number, c.number_value, c.year, c.title = "tpb", s.id, str(n), float(n), y, title
        db.flush()
        made = run_split.apply(db, s)["series"]
        assert made and all(db.get(Series, m["id"]).year_locked_by == "owner" for m in made)


def test_backfill_of_locks_made_by_0_44(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        tpbs = Series(library_id=lib.id, key="joinfill@2008", name="Joinfill", year=2008, year_locked=True)
        issues = Series(library_id=lib.id, key="joinfill@2019", name="Joinfill", year=2019, year_locked=True)
        owner = Series(library_id=lib.id, key="joinfill@2020", name="Joinfill", year=2020, year_locked=True)
        db.add_all([tpbs, issues, owner])
        db.flush()
        for s, fmt, name in ((tpbs, "tpb", "v01 (2008)"), (issues, "issue", "001 (2019)"), (owner, "tpb", "v01 (2020)")):
            c = import_file(db, make_cbz(libs / "Comics" / "Joinfill" / f"Joinfill {name}.cbz"))
            c.format, c.series_id = fmt, s.id
            if s is owner:
                db.add(OrganizeItem(comic_id=c.id, library_id=lib.id, status="applied", run_year=2020))
        db.flush()
        ids = (tpbs.id, issues.id, owner.id)
    with get_engine().begin() as conn:
        migrations._year_locked_by(conn)
        got = dict(conn.execute(text("SELECT id, year_locked_by FROM series WHERE id IN (:a, :b, :c)"),
                                {"a": ids[0], "b": ids[1], "c": ids[2]}).all())
    assert got == {ids[0]: "rule", ids[1]: "owner", ids[2]: "owner"}
