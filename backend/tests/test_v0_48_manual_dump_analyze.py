"""0.48: Admin -> Jobs -> Run manually has "Dump proposals" (``dump_analyze``) and "Find tag suggestions".
A manual ``dump_analyze`` is a FULL pass at the owner's tier: it never joins a queued incremental refresh (the
accepted files' neighbours, ``comic_ids``), it takes over a queued full pass of the scheduler (moved up to tier 2),
and its run records ``_dump_full_at``."""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from app import jobs, settings_store
from app.api.manage import ALLOWED_MANUAL_JOBS
from app.db import session_scope
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

ADMIN_PAGE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "AdminPage.tsx"


def _admin():
    from app.main import app

    return _client(app, "manual-dump-admin", admin=True)


def _queued(db, job_type: str) -> list:
    return list(db.scalars(select(jobs.Job).where(jobs.Job.type == job_type, jobs.Job.status == "queued")
                           .order_by(jobs.Job.id)))


def _settle(job_type: str) -> None:
    with session_scope() as db:  # never run by a worker in tests
        for job in _queued(db, job_type):
            job.status = "done"


def test_every_button_of_run_manually_is_a_job_the_api_allows():
    # 0.74: the buttons are in Admin -> Tools (adminMenu.ts TOOL_GROUPS), no longer AdminPage's MANUAL_JOBS
    menu = ADMIN_PAGE.parent.parent / "adminMenu.ts"
    block = menu.read_text().split("export const TOOL_GROUPS", 1)[1]
    buttons = re.findall(r'\{ type: "(\w+)",', block)
    assert {"dump_analyze", "tag_suggestions"} <= set(buttons)
    assert set(buttons) <= ALLOWED_MANUAL_JOBS


def test_manual_dump_analyze_is_a_full_pass_at_the_owners_tier_beside_a_queued_incremental_one(libs):  # noqa: F811
    _settle("dump_analyze")
    incremental = jobs.enqueue("dump_analyze", {"comic_ids": [11, 12]})  # an accept's neighbours, tier 3
    admin = _admin()
    res = admin.post("/api/jobs", json={"type": "dump_analyze"}, headers=H)
    assert res.status_code == 200, res.text
    manual = res.json()["job_id"]
    assert manual != incremental
    with session_scope() as db:
        rows = {j.id: j for j in _queued(db, "dump_analyze")}
        assert json.loads(rows[manual].params_json) == {}  # no ids: every Dump file
        assert rows[manual].priority == jobs.TIER_OWNER
        assert json.loads(rows[incremental].params_json) == {"comic_ids": [11, 12]}  # untouched
        assert rows[incremental].priority == jobs.TIER_BACKGROUND
    # a later incremental refresh does not merge into the full pass either
    later = jobs.enqueue("dump_analyze", {"comic_ids": [13]})
    with session_scope() as db:
        assert json.loads(db.get(jobs.Job, manual).params_json) == {}
        assert later == incremental  # it joins the other incremental one
    # pressed twice: one full pass
    assert admin.post("/api/jobs", json={"type": "dump_analyze"}, headers=H).json()["job_id"] == manual
    _settle("dump_analyze")


def test_manual_dump_analyze_takes_over_the_schedulers_queued_full_pass_and_moves_it_up(libs):  # noqa: F811
    _settle("dump_analyze")
    scheduled = jobs.enqueue("dump_analyze")  # the daily full pass, tier 3
    with session_scope() as db:
        assert db.get(jobs.Job, scheduled).priority == jobs.TIER_BACKGROUND
    res = _admin().post("/api/jobs", json={"type": "dump_analyze"}, headers=H)
    assert res.json()["job_id"] == scheduled
    with session_scope() as db:
        assert db.get(jobs.Job, scheduled).priority == jobs.TIER_OWNER
    _settle("dump_analyze")


def test_the_manual_full_pass_records_its_time(libs):  # noqa: F811
    class Ctx:
        job_id = 0
        failed: list = []

        def update(self, **_kw):
            pass

    with session_scope() as db:
        settings_store.set_setting(db, jobs.DUMP_FULL_AT, (datetime.now() - timedelta(hours=30)).isoformat())
    before = datetime.now()
    jobs.HANDLERS["dump_analyze"](Ctx(), {})  # the params the button sends
    with session_scope() as db:
        assert datetime.fromisoformat(settings_store.get_setting(db, jobs.DUMP_FULL_AT)) >= before
        assert not jobs._full_analysis_due(db)


def test_find_tag_suggestions_from_the_button(libs):  # noqa: F811
    _settle("tag_suggestions")
    res = _admin().post("/api/jobs", json={"type": "tag_suggestions"}, headers=H)
    assert res.status_code == 200
    with session_scope() as db:
        job = db.get(jobs.Job, res.json()["job_id"])
        assert job.type == "tag_suggestions" and job.priority == jobs.TIER_OWNER
    _settle("tag_suggestions")
