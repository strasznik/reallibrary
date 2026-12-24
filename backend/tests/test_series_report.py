"""The series consistency report (services/series_report.py): database only, proposals to accept, undo."""

import json

from sqlalchemy import delete, func, select

from app.db import session_scope
from app.models import Comic, OrganizeItem, Series, SeriesFix
from app.services import series_report
from app.services.library import assign_series, lock
from tests.test_fast_accept import H, _admin_client
from tests.test_run_match import _run
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


def _book(db, name: str, title: str, number: str, year: int, *, head: str, first: int, last: int,
          run_year: int | None, fmt: str = "tpb", writer: str = "Ann Writer", into: Series | None = None) -> Comic:
    from pathlib import Path

    lib = _comics_lib(db)
    comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {title} ({year}).cbz"))
    comic.series_name, comic.format, comic.number, comic.number_value = name, fmt, number, float(number)
    comic.year, comic.title, comic.language, comic.volume = year, title, "en", None
    comic.creators_json = json.dumps({"writer": [writer]})
    comic.collected_json = json.dumps([{"title": head, "start": str(first), "end": str(last), "year": run_year}])
    comic.collected_status = "found"
    if into is not None:
        comic.series_name, comic.series_id = into.name, into.id
    else:
        assign_series(db, comic, lib)
    db.flush()
    return comic


def _groups(db, head: str) -> list[dict]:
    series_report.build(db)
    return [g for g in series_report.load()["groups"]
            if head in g["target"]["name"] or any(head in s["name"] for s in g["sources"])]


def test_report_merges_a_line_starts_a_missing_run_and_undoes(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        run = _run(db, "Srhero", 2011, numbers=range(1, 7))
        line = [_book(db, "Srhero by Ann Writer", f"v0{n}", str(n), 2012, head="Srhero", first=6 * n - 5,
                      last=6 * n, run_year=2011) for n in (1, 2)]
        line_series = line[0].series_id
        assert line[1].series_id == line_series != run.id
        old = _book(db, "Srhero", "Omnibus v01", "1", 2023, head="Srhero", first=1, last=41, run_year=1964,
                    fmt="omnibus", writer="Old Writer", into=run)
        run_id, old_id, line_ids = run.id, old.id, [c.id for c in line]
        groups = {g["action"]: g for g in _groups(db, "Srhero")}
        merge, new = groups["merge"], groups["new"]
        assert merge["target"]["series_id"] == run_id and merge["confidence"] == "high" and merge["count"] == 2
        assert merge["files"] == "none" and merge["sources"][0]["series_id"] == line_series
        assert new["target"] == {"series_id": None, "name": "Srhero", "year": 1964, "run": 1964, "new": True}
        assert [i["id"] for i in new["items"]] == [old_id]
        merge_id, new_id = merge["id"], new["id"]
    client = _admin_client(app)
    page = client.get("/api/admin/series-report", headers=H).json()
    assert {merge_id, new_id} <= {g["id"] for g in page["groups"]} and page["generated_at"]
    res = client.post("/api/admin/series-report/apply", json={"ids": [merge_id, new_id]}, headers=H).json()
    assert len(res["applied"]) == 2 and not res["failed"]
    with session_scope() as db:
        for cid in line_ids:
            comic = db.get(Comic, cid)
            assert comic.series_id == run_id and comic.series_name == "Srhero"
            assert comic.edition_line == "Srhero by Ann Writer"
        assert db.scalar(select(Series.id).where(Series.key.like("srherobyannwriter%"))) is None  # emptied: removed
        made = db.get(Series, db.get(Comic, old_id).series_id)
        assert made.id != run_id and (made.year, made.run_start, made.run_source) == (1964, 1964, "owner")
        assert db.get(Series, run_id).year == 2011
        fixes = list(db.scalars(select(SeriesFix).order_by(SeriesFix.id.desc()).limit(2)))
        merge_fix = next(f for f in fixes if f.action == "merge")
        # a rescan keeps the line's volumes in the run
        comic = db.get(Comic, line_ids[0])
        comic.series_name = "Srhero by Ann Writer"
        assign_series(db, comic, _comics_lib(db))
        assert comic.series_id == run_id
        fix_id = merge_fix.id
    page = client.get("/api/admin/series-report", headers=H).json()
    assert merge_id not in {g["id"] for g in page["groups"]}
    log = client.get("/api/admin/series-report/log", headers=H).json()
    assert log["items"][0]["id"] == max(e["id"] for e in log["items"]) and log["items"][0]["can_undo"]
    assert client.post(f"/api/admin/series-report/undo/{fix_id}", headers=H).status_code == 200
    with session_scope() as db:
        back = db.scalar(select(Series).where(Series.key.like("srherobyannwriter%")))
        assert back is not None and back.name == "Srhero by Ann Writer"
        for cid in line_ids:
            comic = db.get(Comic, cid)
            assert (comic.series_id, comic.series_name, comic.edition_line) == (back.id, "Srhero by Ann Writer", None)
    assert client.post(f"/api/admin/series-report/undo/{fix_id}", headers=H).status_code == 400


def test_report_moves_an_issue_block_and_leaves_decisions_alone(libs):  # noqa: F811
    with session_scope() as db:
        old = _run(db, "Srblock", 1991, numbers=range(1, 30))
        new = _run(db, "Srblock", 2019, numbers=(1,))
        from tests.test_v0_44_runs import _library_issues

        stray = _library_issues(db, "Srblock", [(str(n), 2019 + n // 12, "issue") for n in (2, 3, 4)])
        for c in stray:
            c.series_id = old.id  # filed into the 1991 run by an older rule
        db.flush()
        groups = _groups(db, "Srblock")
        move = next(g for g in groups if g["action"] == "move")
        assert move["target"]["series_id"] == new.id and {i["id"] for i in move["items"]} == {c.id for c in stray}
        assert move["sources"][0]["total"] == 32
        # the user's own decisions are listed, never proposed: a start year set on the series
        old.year_locked, old.year_locked_by = True, "owner"
        db.flush()
        assert not [g for g in _groups(db, "Srblock") if g["action"] == "move"]
        data = series_report.load()
        assert {r["comic_id"] for r in data["owner"]} >= {c.id for c in stray}
        mine = [r for r in data["owner"] if r["comic_id"] in {c.id for c in stray}]
        assert all("start year set on the series" in r["decision"] for r in mine)


def test_a_name_typed_in_the_dump_is_no_run_decision_and_skip_is_kept(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.main import app

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append(job_type) or 1)

    with session_scope() as db:
        run = _run(db, "Srtyped", 2011, numbers=range(1, 7))
        book = _book(db, "Srtyped by Ann Writer", "v01", "1", 2012, head="Srtyped", first=1, last=6, run_year=2011)
        lock(book, "series_name")  # typed on its Dump card: the proposal's edit marks say so
        db.add(OrganizeItem(comic_id=book.id, series="Srtyped by Ann Writer", status="applied",
                            edited_json=json.dumps(["series"])))
        db.flush()
        group = next(g for g in _groups(db, "Srtyped") if g["action"] == "merge")
        assert group["typed"] == ["Srtyped by Ann Writer"] and group["target"]["series_id"] == run.id
        editor = _book(db, "Srtyped by Bo Penn", "v01", "1", 2013, head="Srtyped", first=7, last=12, run_year=2011)
        lock(editor, "series_name")  # set in the editor (no Dump mark): a decision
        db.flush()
        groups = _groups(db, "Srtyped")
        # its list names the run: offered on its own, never with the certain groups
        assert [g["by_hand"] for g in groups if editor.id in [i["id"] for i in g["items"]]] == [True]
        editor.collected_json = json.dumps([{"title": "Srtyped", "start": "7", "end": "12", "year": None}])
        db.flush()
        assert not any(editor.id in [i["id"] for i in g["items"]] for g in _groups(db, "Srtyped"))
        gid = group["id"]
    client = _admin_client(app)
    assert client.post("/api/admin/series-report/skip", json={"id": gid}, headers=H).status_code == 200
    page = client.get("/api/admin/series-report", headers=H).json()
    assert next(g for g in page["groups"] if g["id"] == gid)["skipped"] is True
    with session_scope() as db:
        series_report.build(db)  # a new report keeps what was skipped
    assert gid in series_report.load()["skipped"]
    assert client.post("/api/admin/series-report/run", headers=H).status_code == 202 and queued == ["series_report"]
    assert "series_report" in jobs.HANDLERS and "series_report" in jobs.JOB_LABELS


def test_a_run_picked_on_the_dump_card_is_a_decision(libs):  # noqa: F811
    with session_scope() as db:
        _run(db, "Srpick", 2011, numbers=range(1, 7))
        other = _run(db, "Srpick", 2014, numbers=range(1, 7), writer="Bo Penn")
        book = _book(db, "Srpick", "v01", "1", 2012, head="Srpick", first=1, last=6, run_year=2011, into=other)
        assert any(book.id in [i["id"] for i in g["items"]] for g in _groups(db, "Srpick"))
        db.add(OrganizeItem(comic_id=book.id, series="Srpick", status="applied",
                            match_json=json.dumps({"choice": {"series_id": other.id}})))
        db.flush()
        # its list names the other run: offered by hand only
        assert [g["by_hand"] for g in _groups(db, "Srpick") if book.id in [i["id"] for i in g["items"]]] == [True]
        book.collected_json = json.dumps([{"title": "Srpick", "start": "1", "end": "6", "year": None}])
        db.flush()
        assert not any(book.id in [i["id"] for i in g["items"]] for g in _groups(db, "Srpick"))
        row = next(r for r in series_report.load()["owner"] if r["comic_id"] == book.id)
        assert row["decision"] == ["run picked in the Dump"] and row["run"] == 2011


def test_every_accepted_group_can_be_reached_however_many_there_are(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        rows = [SeriesFix(library_id=1, action=series_report.MERGE, summary=f"Group {n}", comics=1)
                for n in range(series_report.LOG_SHOWN + 5)]
        db.add_all(rows)
        db.flush()
        ids = [r.id for r in rows]
        total = db.scalar(select(func.count(SeriesFix.id)))
    client = _admin_client(app)
    first = client.get("/api/admin/series-report/log").json()
    assert first["total"] == total and [e["id"] for e in first["items"]] == ids[:4:-1]
    older = client.get("/api/admin/series-report/log", params={"before": first["items"][-1]["id"]}).json()["items"]
    assert [e["id"] for e in older][:5] == ids[4::-1] and older[0]["can_undo"]
    with session_scope() as db:
        db.execute(delete(SeriesFix).where(SeriesFix.id.in_(ids)))
