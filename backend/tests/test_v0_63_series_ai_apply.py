"""0.63: the series page's
"AI Assist" click applies the AI's split by itself when the answer comes (``run_check.auto_apply``, the "Split" path
with its checks), logs what it changed in the check, and one "Undo" puts every comic and every series field back.
The background run check still only proposes. The AI is the fake of ``test_v0_50_run_check``. Made-up names only."""

import json
import threading

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.locks import DUMP_LOCK
from app.models import Comic, RunCheck, Series
from app.services import run_check, run_split
from app.services.filename_parser import series_key
from app.services.library import cleanup_empty_series
from tests.test_ai_comicvine import Ctx
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib
from tests.test_v0_50_run_check import GRIM, SOURCE, _library_series, _owner_params, ai  # noqa: F401 (fixture)


def _state(db) -> dict:
    """Every series of the comics library with the fields a split may touch, and where every comic is."""
    lib = _comics_lib(db)
    series = {s.id: {f: getattr(s, f) for f in run_split.LOG_FIELDS}
              for s in db.scalars(select(Series).where(Series.library_id == lib.id))}
    comics = dict(db.execute(select(Comic.id, Comic.series_id).where(Comic.library_id == lib.id)).all())
    return {"series": series, "comics": comics}


def _click(client, sid: int) -> int:
    res = client.post(f"/api/series/{sid}/run-check", headers=H)
    assert res.status_code == 200, res.text
    params = _owner_params()
    assert params["auto_apply"] is True and params["series_id"] == sid
    jobs.HANDLERS[run_check.JOB_OWNER](Ctx(), params)
    return res.json()["id"]


def test_one_click_applies_the_split_and_undo_restores_it_exactly(libs, ai):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        sid = _library_series(db, "Clix", GRIM).id
        before = _state(db)
    ai["split"].add("Clix")
    client = _admin_client(app)
    check_id = _click(client, sid)
    with session_scope() as db:  # applied without a second click
        assert [c.year for c in run_check.series_comics(db, db.get(Series, sid))] == [2010, 2012]
        row = db.get(RunCheck, check_id)
        assert row.decided == "split" and row.verdict == "several"
        made = [s for s in db.scalars(select(Series)) if s.key == series_key("Clix") + "@2016"]
        assert len(made) == 1 and made[0].year == 2016 and made[0].year_locked_by == "owner"
        made_id = made[0].id
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    applied = view["applied"]
    assert applied and applied["auto"] and not applied["undone"] and applied["by"] == "fast-admin"
    assert applied["stays"]["id"] == sid and applied["stays"]["year"] == 2010
    assert [(m["id"], m["year"], m["count"]) for m in applied["made"]] == [(made_id, 2016, 1)]
    assert len(applied["moves"]) == 1 and applied["moves"][0]["year"] == 2016
    assert applied["moves"][0]["from"]["id"] == sid and applied["moves"][0]["to"]["id"] == made_id
    assert applied["series"][0]["created"] is True and applied["skipped"] == [] and view["not_applied"] is None
    # "Undo": exactly as before, the series the split made is gone
    res = client.post(f"/api/series/{sid}/run-check/{check_id}/undo", headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["back"] == 1 and res.json()["not_back"] == []
    with session_scope() as db:
        assert _state(db) == before
        assert db.get(Series, made_id) is None
        assert db.get(RunCheck, check_id).decided is None
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    assert view["applied"]["undone"] and view["decided"] is None and not view["stale"]
    # once undone, never twice; the proposal can still be split by hand
    assert client.post(f"/api/series/{sid}/run-check/{check_id}/undo", headers=H).status_code == 400
    res = client.post(f"/api/series/{sid}/run-check/{check_id}/split", headers=H)
    assert res.status_code == 200, res.text
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    assert view["applied"] and not view["applied"]["auto"] and not view["applied"]["undone"]


def test_an_owner_merged_series_is_split_and_given_back_with_its_locks(libs, ai):  # noqa: F811
    """The click is the owner's: a merged (pinned) series may be split; an existing run series the split joins gets
    its own lock and year back on Undo, and keeps its own book."""
    from app.main import app

    with session_scope() as db:
        series = _library_series(db, "Mrgx", GRIM, name_locked=True, name_locked_by="merge", year_locked=True,
                                 year_locked_by="rule")
        sid, lib = series.id, _comics_lib(db)
        other = Series(library_id=lib.id, key=series_key("Mrgx") + "@2016", name="Mrgx", year=None,
                       year_locked=True, year_locked_by="rule")
        db.add(other)
        db.flush()
        own = import_file(db, make_cbz(libs / "Comics" / "Mrgx" / "Mrgx v04 - Fourth (2017).cbz"))
        own.series_name, own.format, own.year, own.number, own.number_value = "Mrgx", "tpb", 2017, "4", 4.0
        own.series_id, own.language = other.id, "en"
        other_id, own_id = other.id, own.id
        db.flush()
        cleanup_empty_series(db)  # the series the import made for the book before it was put in ``other``
        db.flush()
        before = _state(db)
    ai["split"].add("Mrgx")
    client = _admin_client(app)
    check_id = _click(client, sid)
    with session_scope() as db:
        merged = db.get(Series, sid)
        assert merged.name_locked and merged.name_locked_by == "merge"  # the pin stays on the series that stays
        moved = [c for c in db.scalars(select(Comic).where(Comic.series_id == other_id))]
        assert sorted(c.year for c in moved) == [2016, 2017]
        target = db.get(Series, other_id)
        assert target.year_locked_by == "owner" and target.year == 2016
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    change = view["applied"]["series"][0]
    assert change["created"] is False and change["id"] == other_id
    assert {"field": "year_locked_by", "before": "rule", "after": "owner"} in change["fields"]
    assert {"field": "year", "before": None, "after": 2016} in change["fields"]
    assert client.post(f"/api/series/{sid}/run-check/{check_id}/undo", headers=H).status_code == 200
    with session_scope() as db:
        assert _state(db) == before
        assert db.get(Comic, own_id).series_id == other_id


def test_undo_leaves_a_comic_moved_since_and_says_so(libs, ai):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        sid = _library_series(db, "Movx", GRIM).id
    ai["split"].add("Movx")
    client = _admin_client(app)
    check_id = _click(client, sid)
    with session_scope() as db:
        elsewhere = Series(library_id=_comics_lib(db).id, key="movxelsewhere", name="Movx Elsewhere")
        db.add(elsewhere)
        db.flush()
        elsewhere_id = elsewhere.id
        moved = db.scalar(select(Comic).where(Comic.year == 2016, Comic.series_name == "Movx"))
        moved.series_id, moved_id = elsewhere_id, moved.id  # the owner moved it on since
    res = client.post(f"/api/series/{sid}/run-check/{check_id}/undo", headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["back"] == 0
    assert res.json()["not_back"] == [{"id": moved_id, "reason": run_split.NOT_BACK}]
    with session_scope() as db:
        assert db.get(Comic, moved_id).series_id == elsewhere_id
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    assert view["applied"]["not_back"][0]["id"] == moved_id


def test_an_owner_pinned_series_is_not_split_and_the_page_says_why(libs, ai):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        sid = _library_series(db, "Pinx", GRIM, name_locked=True, name_locked_by="owner").id
        before = _state(db)
    ai["split"].add("Pinx")
    client = _admin_client(app)
    check_id = _click(client, sid)
    with session_scope() as db:
        assert _state(db) == before
        assert db.get(RunCheck, check_id).decided is None
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    assert view["verdict"] == "several" and view["applied"] is None
    assert view["not_applied"]["error"] == run_split.PINNED and not view["splittable"]


def test_a_busy_library_leaves_the_split_to_the_owners_click(libs, ai, monkeypatch):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        sid = _library_series(db, "Busx", GRIM).id
        before = _state(db)
    ai["split"].add("Busx")
    monkeypatch.setattr(run_check, "AUTO_WAIT", 0.2)
    held, done = threading.Event(), threading.Event()

    def hold():
        with DUMP_LOCK:
            held.set()
            done.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    client = _admin_client(app)
    try:
        check_id = _click(client, sid)
    finally:
        done.set()
        holder.join()
    with session_scope() as db:
        assert _state(db) == before
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    assert view["not_applied"]["error"] == run_check.BUSY and view["decided"] is None
    res = client.post(f"/api/series/{sid}/run-check/{check_id}/split", headers=H)  # the old review's "Split"
    assert res.status_code == 200, res.text
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    assert view["applied"] and view["not_applied"] is None


def test_a_run_that_cannot_be_applied_is_listed_with_the_reason(libs, ai, monkeypatch):  # noqa: F811
    from app.main import app

    specs = GRIM + [("v04 - Fourth", "4", 2020)]
    with session_scope() as db:
        sid = _library_series(db, "Parx", specs).id

    def ask(settings, context):
        files = {f["year"]: f["id"] for f in context["files"]}
        return {"same_run": False, "notes": "Three numberings.", "_web": {"fields": ["runs"], "sources": [SOURCE]},
                "runs": [{"name": "Parx", "start_year": 2010, "file_ids": [files[2010], files[2012]]},
                         {"name": "Parx", "start_year": 2016, "file_ids": [files[2016]]},
                         {"name": "Parx Again", "start_year": None, "file_ids": [files[2020]]}]}

    monkeypatch.setattr(run_check, "ask", ask)
    client = _admin_client(app)
    _click(client, sid)
    with session_scope() as db:
        assert sorted(c.year for c in run_check.series_comics(db, db.get(Series, sid))) == [2010, 2012, 2020]
        last = db.scalar(select(Comic).where(Comic.year == 2020, Comic.series_name == "Parx")).id
    view = client.get(f"/api/series/{sid}", headers=H).json()["run_check"]
    applied = view["applied"]
    assert [m["year"] for m in applied["made"]] == [2016]
    assert applied["skipped"] == [{"name": "Parx Again", "year": None, "comic_ids": [last],
                                   "reason": run_split.SKIP_NO_YEAR}]


def test_the_background_check_still_only_proposes(libs, ai):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        sid = _library_series(db, "Bgx", GRIM).id
        before = _state(db)
    ai["split"].add("Bgx")
    jobs.HANDLERS[run_check.JOB_SERIES](Ctx(), {})
    with session_scope() as db:
        assert _state(db) == before
        row = db.scalar(select(RunCheck).where(RunCheck.series_id == sid))
        assert row.verdict == "several" and row.decided is None
        assert "_applied" not in json.loads(row.payload_json)
    # an owner job queued without the click's flag (before 0.63) does not apply either
    with session_scope() as db:
        row = run_check.request_series(db, db.get(Series, sid), "fast-admin")
        rid = row.id
    jobs.HANDLERS[run_check.JOB_OWNER](Ctx(), {"series_id": sid, "check_id": rid, "by": "fast-admin"})
    with session_scope() as db:
        assert _state(db) == before
    view = _admin_client(app).get(f"/api/series/{sid}", headers=H).json()["run_check"]
    assert view["verdict"] == "several" and view["applied"] is None and view["not_applied"] is None
