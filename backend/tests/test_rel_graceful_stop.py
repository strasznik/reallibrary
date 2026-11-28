"""A stop (redeploy) cut running jobs off ("interrupted"). Now ``jobs.stop``
sets the stop event, a running job steps aside at its next yield point (back to "queued" with the items it had left,
as for a more urgent job; an item in progress, e.g. a file being moved, is finished first) and the lanes are joined
for at most ``STOP_WAIT`` seconds; a job without yield points is left to end with the process, as before."""

import json
import queue
import threading
import time

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Job

ITEMS = list(range(1, 301))


@pytest.fixture
def lane(monkeypatch):
    """A real main-lane worker on fresh lanes; the stop event is cleared again afterwards (it is module state)."""
    monkeypatch.setattr(jobs, "_queue", jobs.PriorityLane())
    monkeypatch.setattr(jobs, "_fast_queue", queue.Queue())
    monkeypatch.setattr(jobs, "_ai_queue", jobs.PriorityLane())
    monkeypatch.setattr(jobs, "_threads", [])
    monkeypatch.setattr(jobs, "background_paused", lambda: False)
    jobs._stop.clear()
    t = threading.Thread(target=jobs._worker, name="worker", daemon=True)
    t.start()
    jobs._threads.append(t)
    yield t
    jobs._stop.set()
    t.join(5)
    jobs._stop.clear()
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.type.like("rel_stop_%"), Job.status.in_(["queued", "running"]))):
            job.status = "done"


def _register(monkeypatch, name, fn):
    monkeypatch.setitem(jobs.HANDLERS, name, fn)


def _wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_a_running_job_steps_aside_and_keeps_its_rest(lane, monkeypatch):
    done: list[int] = []
    started: list[int] = []

    def long_job(ctx, params):
        ids = jobs.rest_only(params, ITEMS)
        for i, item in enumerate(ids):
            jobs.yield_point(ctx, ids[i:], done={"items": i})
            started.append(item)
            time.sleep(0.03)  # one item (a file read or moved whole) is never cut in two
            done.append(item)
        return f"items: {jobs.tally(ctx, items=len(ids))['items']}"

    _register(monkeypatch, "rel_stop_long", long_job)
    job_id = jobs.enqueue("rel_stop_long")
    assert _wait_for(lambda: len(done) >= 5)
    t0 = time.monotonic()
    left = jobs._stop_lanes(5.0)
    assert left == [] and time.monotonic() - t0 < 2.0 and not lane.is_alive()
    assert started == done  # the item in progress was finished
    with session_scope() as db:
        job = db.get(Job, job_id)
        params = json.loads(job.params_json)
        assert job.status == "queued" and job.message == jobs.PAUSED_STOP and job.finished_at is None
    rest = params[jobs.REST_IDS]
    assert rest and done + rest == ITEMS  # every item once: done before the stop or left for after it
    assert params[jobs.DONE_BEFORE]["items"] == len(done)


def test_a_user_started_job_steps_aside_too(lane, monkeypatch):
    done: list[int] = []

    def users_job(ctx, params):
        ids = jobs.rest_only(params, ITEMS)
        for i, item in enumerate(ids):
            jobs.yield_point(ctx, ids[i:])
            time.sleep(0.03)
            done.append(item)
        return "ok"

    _register(monkeypatch, "rel_stop_user", users_job)
    job_id = jobs.enqueue("rel_stop_user", by_owner=True)
    assert _wait_for(lambda: len(done) >= 3)
    assert jobs._stop_lanes(5.0) == []
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == "queued" and job.priority == jobs.TIER_OWNER  # comes back as the user's
        assert done + json.loads(job.params_json)[jobs.REST_IDS] == ITEMS


def test_a_job_without_yield_points_never_holds_the_stop_longer_than_the_wait(lane, monkeypatch):
    release = threading.Event()
    running = threading.Event()

    def stubborn(ctx, params):
        running.set()
        release.wait(30)
        return "done"

    _register(monkeypatch, "rel_stop_stubborn", stubborn)
    jobs.enqueue("rel_stop_stubborn")
    assert running.wait(10)
    t0 = time.monotonic()
    left = jobs._stop_lanes(0.5)
    took = time.monotonic() - t0
    release.set()
    assert left == ["worker"] and 0.4 < took < 2.0


def test_the_stop_wait_fits_a_docker_grace_period():
    assert jobs.STOP_WAIT <= 20
