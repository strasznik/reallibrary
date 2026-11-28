"""0.39: elapsed time and estimates of jobs (services/job_eta.py)."""
from datetime import datetime, timedelta

from app.services import job_eta as e


def test_rate_comes_from_recent_steps_not_the_whole_run():
    # a slow first phase (1 step per 60 s for an hour), then fast steps (1 per 2 s) in the last minute
    samples = [(i * 60.0, i) for i in range(60)] + [(3600 + i * 2.0, 60 + i) for i in range(30)]
    now = 3600 + 60.0
    eta = e.rate_eta(samples, 89, 189, now)
    assert eta is not None and 150 < eta < 400  # ~2-3 s per step for 100 steps, not ~60 s per step


def test_too_few_steps_or_no_progress_gives_no_estimate():
    assert e.rate_eta([(0, 0), (1, 1)], 1, 10, 2) is None  # two samples
    assert e.rate_eta([(0, 0), (5, 1), (10, 2)], 2, 10, 11) is None  # span below MIN_SPAN_S
    assert e.rate_eta([(0, 3), (20, 3), (40, 3)], 3, 10, 41) is None  # no progress
    assert e.rate_eta([(0, 0), (20, 1), (40, 2)], 2, 0, 41) is None  # no total
    assert e.rate_eta([(0, 0), (20, 1), (40, 2)], 10, 10, 41) == 0.0


def test_never_negative_or_absurd():
    assert e.rate_eta([(0, 0), (20, 1), (40, 2)], 2, 10 ** 9, 41) is None  # weeks: not shown
    eta = e.rate_eta([(0, 0), (20, 1), (40, 2)], 2, 3, 4000)  # a step taking very long slows it down
    assert eta is not None and eta > 0


def test_slow_jobs_use_their_last_steps():
    samples = [(i * 600.0, i) for i in range(5)]  # one step per ten minutes: never 3 in the window
    eta = e.rate_eta(samples, 4, 10, 2400.0 + 10)
    assert eta is not None and 3000 < eta < 4500


def test_a_new_total_or_a_step_back_starts_a_new_phase():
    e.forget(1)
    e.note(1, 0, 10, now=0)
    e.note(1, 5, None, now=10)
    e.note(1, None, 99, now=11)  # a new phase with its own total
    assert e.samples_of(1) == []
    e.note(1, 3, None, now=12)
    e.note(1, 1, None, now=13)  # back to 1: a new phase too
    assert e.samples_of(1) == [(13, 1)]
    e.forget(1)
    assert e.samples_of(1) == []


def _run(job_type, minutes, status="done", retry_of=None, total=0, at=datetime(2026, 11, 2)):
    return (job_type, status, retry_of, at, at + timedelta(minutes=minutes), total)


def test_history_median_skips_failed_interrupted_resumed_and_empty_runs():
    rows = [_run("collected", 10), _run("collected", 20), _run("collected", 30),
            _run("collected", 500, status="interrupted"), _run("collected", 400, status="failed"),
            _run("collected", 300, retry_of=7),
            ("collected", "done", None, datetime(2026, 11, 2), datetime(2026, 11, 2), 0)]  # nothing to do
    stats = e.history_stats(rows)
    assert stats["collected"]["duration"] == 20 * 60 and stats["collected"]["runs"] == 3


def test_history_keeps_the_last_runs_and_a_time_per_item():
    rows = [_run("scan_paths", 2, total=4)] * 3 + [_run("scan_paths", 100, total=1)] * 30
    stats = e.history_stats(rows)
    assert stats["scan_paths"]["runs"] == e.HISTORY_RUNS
    assert stats["scan_paths"]["per_item"] == 6000  # median of 30 s x3 and 6000 s x17
    assert e.typical(stats, "scan_paths", items=2) == 12000
    assert e.typical(stats, "scan_paths") == stats["scan_paths"]["duration"]
    assert e.typical(stats, "unknown") is None


def test_estimate_kinds():
    stats = {"collected": {"duration": 600.0, "per_item": None, "runs": 5}}
    running = dict(job_type="collected", status="running", samples=[], stats=stats, now=100)
    assert e.estimate(progress=1, total=50, elapsed=30, **running)["eta_kind"] == "estimating"
    no_total = e.estimate(progress=0, total=0, elapsed=200, **running)
    assert no_total == {"eta_s": 400, "eta_kind": "typical", "typical_s": 600}
    late = e.estimate(progress=0, total=0, elapsed=900, **running)
    assert late["eta_s"] is None and late["eta_kind"] == "typical"  # longer than usual: no negative time
    queued = e.estimate(job_type="collected", status="queued", progress=0, total=0, samples=[], stats=stats,
                        elapsed=None)
    assert queued["eta_s"] == 600 and queued["eta_kind"] == "typical"
    assert e.estimate(job_type="x", status="queued", progress=0, total=0, samples=[], stats={}, elapsed=None) \
        == {"eta_s": None, "eta_kind": None, "typical_s": None}


def test_starts_in_sums_the_jobs_ahead_on_the_lane():
    lane = [{"status": "running", "eta_s": 120, "eta_kind": "rate"}, {"status": "queued", "eta_s": 60},
            {"status": "queued", "eta_s": None}, {"status": "queued", "eta_s": 30}]
    assert e.starts_in(lane) == [None, 120, 180, None]
    assert e.starts_in([{"status": "running", "eta_s": None, "eta_kind": "typical"},
                        {"status": "queued", "eta_s": 5}]) == [None, 0]
    assert e.starts_in([{"status": "running", "eta_s": None, "eta_kind": "estimating"},
                        {"status": "queued", "eta_s": 5}]) == [None, None]


def test_items_of_a_queued_job():
    assert e.items_of({"comic_ids": [1, 2, 3]}) == 3 and e.items_of({"paths": ["a"]}) == 1
    assert e.items_of({}) == 0 and e.items_of({"all": True}) == 0


def test_history_is_cached(monkeypatch):
    calls = []

    class DB:
        def execute(self, q):
            calls.append(q)
            return type("R", (), {"all": lambda self: []})()

    e.drop_history()
    e.history(DB(), now=0)
    e.history(DB(), now=100)
    assert len(calls) == 1
    e.history(DB(), now=e.HISTORY_TTL + 1)
    assert len(calls) == 2
    e.drop_history()


def test_active_jobs_answer_has_timing():
    from app import jobs
    from app.api import manage
    from app.db import session_scope

    jid = jobs.enqueue("disk_cleanup", {"auto": True, "move_files": False})
    with session_scope() as db:
        rows = manage.active_jobs(db=db, user=None)
    mine = next(r for r in rows if r["id"] == jid)
    assert mine["server_now"].endswith("Z") and mine["lane"] == "main" and "starts_in_s" in mine
    assert "eta_kind" in mine
    with session_scope() as db:
        from app.models import Job

        db.get(Job, jid).status = "done"
