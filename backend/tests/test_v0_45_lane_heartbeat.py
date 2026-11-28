"""0.45: Diagnostics shows each job lane's heartbeat (thread alive, last activity,
the running job) and flags a running job whose progress has not moved for 30 minutes."""

import threading
import time

from app import jobs
from app.db import session_scope
from app.services import health
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _thread(name: str, alive: bool) -> threading.Thread:
    stop = threading.Event()
    t = threading.Thread(target=stop.wait, name=name, daemon=True)
    if alive:
        t.start()
        t._test_stop = stop  # type: ignore[attr-defined]
    return t


def test_progress_moves_only_on_a_change(monkeypatch):
    monkeypatch.setattr(jobs, "_live", {})
    ctx = jobs.JobContext(990001, "metadata")
    first = ctx.state["moved_at"]
    ctx.state["moved_at"] = first - 100
    ctx.update(progress=0, total=0)  # nothing changed
    assert ctx.state["moved_at"] == first - 100
    ctx.update(progress=1)
    assert ctx.state["moved_at"] > first - 100 and ctx.state["type"] == "metadata"


def test_lane_status_and_diagnostics(libs, monkeypatch):  # noqa: F811
    now = time.time()
    main, fast = _thread("worker", True), _thread("fast_worker", False)
    try:
        monkeypatch.setattr(jobs, "_threads", [main, fast, threading.Thread(name="ai_worker")])
        monkeypatch.setattr(jobs, "_live", {990002: {"progress": 3, "total": 10, "message": "x",
                                                     "moved_at": now - jobs.STALL_S - 60, "type": "collected"}})
        monkeypatch.setattr(jobs, "_running", {"main": 990002})
        monkeypatch.setattr(jobs, "_beats", {"main": now - jobs.STALL_S - 120, "fast": now - 5})
        lanes = {x["lane"]: x for x in jobs.lane_status(now)}
        assert lanes["main"]["alive"] and lanes["main"]["stalled"] and lanes["main"]["job_type"] == "collected"
        assert lanes["main"]["last_at"] == now - jobs.STALL_S - 60  # the job's last move is newer than the beat
        assert lanes["fast"]["started"] and not lanes["fast"]["alive"] and not lanes["fast"]["stalled"]
        assert lanes["ai"]["started"] and not lanes["ai"]["alive"]
        with session_scope() as db:
            checks = {c["key"]: c for c in health.run_checks(db)}
        assert checks["lane_main"]["status"] == "warning" and checks["lane_main"]["job_id"] == 990002
        assert checks["lane_fast"]["status"] == "error"  # its thread died
        monkeypatch.setattr(jobs, "_threads", [])  # not started in this process: information only
        with session_scope() as db:
            checks = {c["key"]: c for c in health.run_checks(db)}
        assert {checks[f"lane_{n}"]["status"] for n in ("main", "fast", "ai")} == {"info"}
        # a job that moved recently is fine
        jobs._live[990002]["moved_at"] = now - 60
        monkeypatch.setattr(jobs, "_threads", [main])
        assert not {x["lane"]: x for x in jobs.lane_status(now)}["main"]["stalled"]
    finally:
        main._test_stop.set()  # type: ignore[attr-defined]


def test_the_runner_marks_the_lane_busy_and_beats_after(monkeypatch):
    seen = {}
    monkeypatch.setattr(jobs, "_run", lambda job_id, fast=False: seen.update(dict(jobs._running)))
    monkeypatch.setattr(jobs, "_running", {})
    monkeypatch.setattr(jobs, "_beats", {})
    jobs._run_guarded(990003, jobs._ai_queue)
    assert seen == {"ai": 990003} and jobs._running == {} and jobs._beats["ai"] > 0
