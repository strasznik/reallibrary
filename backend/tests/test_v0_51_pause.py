"""0.51: "Pause background work for 1 h". While paused, a running tier-3 main-lane job steps aside at its
next item (same row, the items it had left, nothing failed) and the lanes hold queued background work (tier 3 on the
main lane, the automatic AI jobs at tier 3); the owner's own jobs, the owner's AI requests and the fast lane keep
running. The pause is stored (a restart keeps it), an expired one is no pause, "Resume now" and the expiry put the
held jobs back on their lanes, and the scheduler's background passes (the daily full Dump pass among them) wait for
the end instead of being skipped. Made-up names only."""

import json
import queue
import time

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Job
from app.services import background_pause, organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_43_job_priority import _drain, _finish, lanes  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


@pytest.fixture
def paused():
    """A pause of an hour, stored like the API stores it; resumed (and the setting cleared) at the end."""
    background_pause.pause(60)
    yield
    background_pause.resume()
    jobs._held.clear()


def _dump_files(libs, name: str, n: int) -> list[int]:  # noqa: F811
    with session_scope() as db:
        return [import_file(db, make_cbz(libs / "Dump" / name / f"{name} {i:03d} (2020).cbz")).id
                for i in range(1, n + 1)]


def test_which_jobs_a_pause_holds():
    # the main lane: background (tier 3) only
    assert jobs.pausable("dump_analyze", jobs.TIER_BACKGROUND)
    assert jobs.pausable("page_sizes", jobs.TIER_BACKGROUND)
    assert jobs.pausable("content_hashes", jobs.TIER_BACKGROUND)
    assert not jobs.pausable("collected", jobs.TIER_OWNER)  # the owner's button
    assert not jobs.pausable("scan_paths", jobs.TIER_OWNER)  # the watcher
    assert not jobs.pausable("disk_cleanup", jobs.TIER_FILES)
    # the fast lane: never (accepts, Dump edits, the trash jobs)
    for job_type in jobs.FAST_LANE:
        assert not jobs.pausable(job_type, jobs.TIER_BACKGROUND)
    # the AI lane: the automatic jobs, not the owner's requests (also when queued without by_owner)
    for job_type in ("ai_fill", "fill_after_ban", "dump_publishers", "cv_pending_fill", "dump_run_check",
                     "series_run_check"):
        assert jobs.pausable(job_type, jobs.TIER_BACKGROUND), job_type
        assert not jobs.pausable(job_type, jobs.TIER_OWNER), job_type  # "Fill in" / "Run now" by the owner
    for job_type in ("dump_frame_ai", "reading_plan", "reading_plan_recalc", "tag_cleanup", "series_run_check_owner",
                     "plan_tie_ins", "coverage_recalc_ai", "story_dates_ai"):
        assert not jobs.pausable(job_type, jobs.TIER_BACKGROUND), job_type
    assert jobs.BACKGROUND_AI_JOBS <= jobs.AI_LANE


def test_status_pause_extend_resume_and_expiry():
    now = time.time()
    assert background_pause.status(now)["paused"] is False
    try:
        end = background_pause.pause(60, now=now)
        assert end == pytest.approx(now + 3600)
        st = background_pause.status(now)
        assert st["paused"] and st["seconds_left"] == 3600 and st["until"].endswith("Z")
        assert background_pause.pause(60, extend=True, now=now) == pytest.approx(now + 7200)  # "+1 h"
        assert background_pause.pause(60, now=now) == pytest.approx(now + 3600)  # a new pause starts from now
        # never further than MAX_MINUTES from now, whatever is asked
        assert background_pause.pause(10 ** 6, extend=True, now=now) == pytest.approx(now + 24 * 3600)
        assert not background_pause.active(now + 24 * 3600 + 1)  # expired: no pause, nothing to clear
        background_pause.resume()
        assert not background_pause.active(now)
    finally:
        background_pause.resume()


def test_a_tier3_job_steps_aside_while_paused_and_resumes_after(libs, lanes, monkeypatch):  # noqa: F811
    ids = _dump_files(libs, "Pausefrog Saga", 4)
    seen: list[int] = []
    real = organizer.propose

    def propose(db, comic):
        if comic.id in ids:
            seen.append(comic.id)
            if len(seen) == 1:  # the owner presses "Pause background work" while the first file is analysed
                background_pause.pause(60)
        return real(db, comic)

    monkeypatch.setattr(organizer, "propose", propose)
    analyze = jobs.enqueue("dump_analyze", {"comic_ids": ids, "pause_test": "yield"})
    try:
        assert lanes.get(timeout=0) == analyze
        jobs._run(analyze)
        assert seen == [ids[0]]  # one file, then it stepped aside
        with session_scope() as db:
            row = db.get(Job, analyze)
            params = json.loads(row.params_json)
            assert row.status == "queued" and row.message == jobs.PAUSED_BACKGROUND and row.finished_at is None
            assert params[jobs.REST_IDS] == ids[1:]  # the rest, nothing lost, nothing failed
        # the lane takes it and holds it: not run while the pause lasts
        assert jobs._take(lanes, "main") is None
        assert jobs.is_held(analyze) and lanes.empty()
        assert seen == [ids[0]]
    finally:
        background_pause.resume()
    assert jobs.release_held(force=True) == 1  # "Resume now"
    assert not jobs.is_held(analyze)
    assert jobs._take(lanes, "main") == analyze
    jobs._run(analyze)
    assert sorted(seen) == sorted(ids) and len(seen) == len(ids)  # every file exactly once
    with session_scope() as db:
        assert db.get(Job, analyze).status == "done"


def test_the_owners_jobs_and_requests_keep_running_while_paused(lanes, paused):  # noqa: F811
    background = jobs.enqueue("tag_suggestions", {"pause_test": "bg"})
    owner = jobs.enqueue("collected", {"comic_ids": [987654], "pause_test": "owner"}, by_owner=True)
    files = jobs.enqueue("trash_purge", {"pause_test": "files"}, dedupe=False)
    # the lane hands out the owner's and the file job, and holds the background one
    taken = [jobs._take(lanes, "main") for _ in range(3)]
    assert taken == [files, owner, None]
    assert jobs.is_held(background)
    # a tier-2 / tier-1 job never steps aside for the pause; a tier-3 one does
    assert not jobs.JobContext(0, "collected", jobs.TIER_OWNER).should_yield()
    assert not jobs.JobContext(0, "disk_cleanup", jobs.TIER_FILES).should_yield()
    assert jobs.JobContext(0, "collected", jobs.TIER_BACKGROUND).should_yield()
    # the owner's job runs to its end
    jobs._run(owner)
    with session_scope() as db:
        assert db.get(Job, owner).status == "done"
    # the AI lane: an automatic ai_fill is held, the owner's AI request and the owner's own fill are not
    ai = queue.Queue()
    auto_fill = jobs.enqueue("ai_fill", {"pause_test": "auto"})
    frame_ai = jobs.enqueue("dump_frame_ai", {"pause_test": "frame"}, dedupe=False)  # queued without by_owner
    own_fill = jobs.enqueue("ai_fill", {"pause_test": "own"}, by_owner=True)
    for job_id in (auto_fill, frame_ai, own_fill):
        ai.put(job_id)
    assert [jobs._take(ai, "ai") for _ in range(3)] == [None, frame_ai, own_fill]
    assert jobs.is_held(auto_fill)
    assert jobs.held_by_pause(jobs.JobContext(0, "ai_fill", jobs.TIER_BACKGROUND))
    assert not jobs.held_by_pause(jobs.JobContext(0, "ai_fill", jobs.TIER_OWNER))
    assert not jobs.held_by_pause(object())  # a stand-in context of a direct call
    _finish(background, files, auto_fill, frame_ai, own_fill)


def test_the_fast_lane_still_runs_while_paused(libs, paused):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Pausetoad" / "Pausetoad 001 (2020).cbz"))
        cid = comic.id
    job_id = jobs.enqueue("trash_comics", {"comic_ids": [cid], "with_files": True, "by": "owner"}, dedupe=False)
    assert not jobs._hold(job_id)  # a fast-lane job is never held
    jobs._run(job_id, fast=True)
    with session_scope() as db:
        assert db.get(Job, job_id).status == "done"
        assert db.get(Comic, cid).trashed


def test_held_jobs_come_back_when_the_pause_expires(lanes):  # noqa: F811
    background_pause.pause(60)
    job_id = jobs.enqueue("tag_suggestions", {"pause_test": "expiry"})
    try:
        assert jobs._take(lanes, "main") is None and jobs.is_held(job_id)
        assert jobs.release_held() == 0  # still paused: stays held
        background_pause._store(time.time() - 1)  # the hour is over
        assert not background_pause.active()
        assert jobs._take(lanes, "main") == job_id  # the lane's next look gives it back and takes it
        assert not jobs.is_held(job_id)
    finally:
        background_pause.resume()
        _finish(job_id)


def test_a_restart_keeps_the_pause_and_holds_the_queued_jobs_again(lanes, monkeypatch, paused):  # noqa: F811
    for name in ("release_items", "_queue_dump_actions", "queue_dump_analysis"):
        monkeypatch.setattr(jobs, name, lambda *a, **kw: None)
    job_id = jobs.enqueue("tag_suggestions", {"pause_test": "restart"})
    assert jobs._take(lanes, "main") is None and jobs.is_held(job_id)
    # a restart: the memory is gone (held jobs, the remembered pause), the database keeps both
    jobs._held.clear()
    background_pause.forget()
    with session_scope() as db:
        assert settings_store.get_setting(db, background_pause.PAUSED_UNTIL) > time.time()
        assert db.get(Job, job_id).status == "queued"
    assert background_pause.active()
    jobs._recover()
    taken = [jobs._take(lanes, "main") for _ in range(lanes.qsize())]
    assert job_id not in taken and jobs.is_held(job_id)
    _finish(job_id)


def test_the_scheduler_defers_its_background_passes_while_paused(monkeypatch):
    ran: list[str] = []
    monkeypatch.setattr(jobs, "_queue_background_passes", lambda: ran.append("passes"))
    background_pause.pause(60)
    try:
        assert jobs._background_tick() is False and ran == []
    finally:
        background_pause.resume()
    assert jobs._background_tick() is True and ran == ["passes"]


def test_the_daily_full_dump_pass_waits_for_the_end_of_the_pause(monkeypatch):
    queued: list[tuple] = []
    for name in ("queue_dump_analysis", "queue_cover_sizes", "_queue_fill_after_ban", "_queue_run_checks",
                 "_queue_cv_pending", "_auto_disk_cleanup"):
        monkeypatch.setattr(jobs, name, lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "new_volumes_due", lambda: False)
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, *a, **kw: queued.append((job_type, a)) or 1)
    with session_scope() as db:
        settings_store.set_setting(db, jobs.DUMP_FULL_AT, "2000-01-01T00:00:00")  # long due
    background_pause.pause(60)
    try:
        for _ in range(3):  # three ticks inside the pause
            jobs._background_tick()
        assert queued == []
        with session_scope() as db:
            assert settings_store.get_setting(db, jobs.DUMP_FULL_AT) == "2000-01-01T00:00:00"  # not moved: deferred
    finally:
        background_pause.resume()
    jobs._background_tick()
    assert ("dump_analyze", ()) in queued  # the first tick after the pause
    with session_scope() as db:
        assert settings_store.get_setting(db, jobs.DUMP_FULL_AT) != "2000-01-01T00:00:00"


def test_pause_api(libs):  # noqa: F811
    from tests.test_duplicates_bulk import _client

    from app.main import app

    admin = _client(app, "pause-admin", admin=True)
    guest = _client(app, "pause-guest", admin=False)
    job_id = jobs.enqueue("tag_suggestions", {"pause_test": "api"})
    try:
        assert guest.get("/api/jobs/pause").json()["paused"] is False  # anyone sees it (the dock)
        assert guest.post("/api/jobs/pause", json={"minutes": 60}, headers=H).status_code == 403
        assert admin.post("/api/jobs/pause", json={"minutes": 0}, headers=H).status_code == 400
        res = admin.post("/api/jobs/pause", json={"minutes": 60}, headers=H)
        assert res.status_code == 200, res.text
        assert res.json()["paused"] and 3500 < res.json()["seconds_left"] <= 3600
        more = admin.post("/api/jobs/pause", json={"minutes": 60, "extend": True}, headers=H).json()
        assert 7100 < more["seconds_left"] <= 7200
        assert jobs._hold(job_id)  # the lane would hold it now
        active = {j["id"]: j for j in admin.get("/api/jobs/active").json()}
        assert active[job_id]["held"] is True
        assert guest.post("/api/jobs/resume", headers=H).status_code == 403
        out = admin.post("/api/jobs/resume", headers=H).json()
        assert out["paused"] is False and out["released"] == 1
        assert not jobs.is_held(job_id)
        assert admin.get("/api/jobs/active").json() and all(not j["held"] for j in admin.get("/api/jobs/active").json())
    finally:
        background_pause.resume()
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
        _finish(job_id)
        _drain(jobs._queue)  # the released job went on the module's main lane (no worker runs in tests)


def test_an_interrupted_owner_job_comes_back_as_the_owners(lanes, monkeypatch):  # noqa: F811
    """A restart resumes side-effect-free jobs; the owner's one keeps tier 2, so a pause never holds it."""
    for name in ("release_items", "_queue_dump_actions", "queue_dump_analysis"):
        monkeypatch.setattr(jobs, name, lambda *a, **kw: None)
    with session_scope() as db:
        made = {}
        for tier in (jobs.TIER_OWNER, jobs.TIER_BACKGROUND):
            job = Job(type="tag_suggestions", params_json=json.dumps({"pause_resume": tier}), status="running",
                      priority=tier)
            db.add(job)
            db.flush()
            made[tier] = job.id
    jobs._recover()
    with session_scope() as db:
        again = {tier: db.scalar(select(Job).where(Job.retry_of == job_id)) for tier, job_id in made.items()}
        assert again[jobs.TIER_OWNER].priority == jobs.TIER_OWNER
        assert again[jobs.TIER_BACKGROUND].priority == jobs.TIER_BACKGROUND
        ids = [j.id for j in again.values()]
    _drain(lanes)
    _finish(*ids)


def test_a_database_that_cannot_be_read_means_no_pause(monkeypatch):
    background_pause.forget()

    def busy():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(background_pause, "_load", busy)
    assert background_pause.active() is False  # never raises into a job's yield point
