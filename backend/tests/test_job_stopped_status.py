"""0.90: a job that ends early because a service cannot be asked now (an AI provider, ComicVine, the ISBN
catalogues) or because someone stopped it ends with status "stopped", not "done" (it did not finish) nor "failed"
(nothing broke). Retries and the job history treat it like "done"."""

import json

import pytest

from app import jobs
from app.db import session_scope
from app.models import Job
from app.services import retry


@pytest.mark.parametrize("message,stopped", [
    ("Stopped: Azure is unavailable (TLS); the automatic fill tries again in 30 min (filled 3)", True),
    ("Stopped after 3 AI errors in a row: bad json", True),
    ("Stopped: every switched-on AI provider failed (A -> B)", True),
    ("Found 3 of 10 books, filled 2; stopped: the catalogues cannot be asked now (paused or not answering)", True),
    ("Stopped by the owner. 3 described", True),
    (jobs.StoppedResult("Course gone"), True),
    ("Found 3 of 10 books, filled 2", False),
    ("Not run: ComicVine is off", False),
    (None, False),
])
def test_what_counts_as_stopped(message, stopped):
    assert jobs.is_stopped_result(message) is stopped


def _job(job_type: str) -> int:
    with session_scope() as db:
        job = Job(type=job_type, status="queued", params_json=json.dumps({}))
        db.add(job)
        db.flush()
        return job.id


def test_a_job_that_stops_early_ends_stopped_and_one_that_finishes_done(monkeypatch):
    monkeypatch.setitem(jobs.HANDLERS, "zz_stops", lambda ctx, params: "Stopped: Local model is unavailable (x)")
    monkeypatch.setitem(jobs.HANDLERS, "zz_finishes", lambda ctx, params: "filled 3")

    def stops_with_failures(ctx, params):
        ctx.fail_item(7, "Refused by the AI provider's content filter")
        return jobs.StoppedResult("Stopped: ComicVine cannot be asked now")

    monkeypatch.setitem(jobs.HANDLERS, "zz_stops_failed", stops_with_failures)
    ids = [_job("zz_stops"), _job("zz_finishes"), _job("zz_stops_failed")]
    try:
        for job_id in ids:
            jobs._run(job_id)
        with session_scope() as db:
            stopped, done, partly = (db.get(Job, i) for i in ids)
            assert (stopped.status, stopped.message) == (jobs.STOPPED, "Stopped: Local model is unavailable (x)")
            assert stopped.finished_at is not None and done.status == "done"
            assert type(stopped.message) is str  # the marker class never reaches the database
            # retries treat it like "done": nothing to retry without failed items, the failed ones can be retried
            assert retry.preflight(db, stopped)["retryable"] is False
            assert retry.preflight(db, partly, only_failed=True)["retryable"] is True
    finally:
        with session_scope() as db:
            for i in ids:
                db.delete(db.get(Job, i))


def test_the_job_api_and_diagnostics_show_it(monkeypatch):
    from app.api.manage import _job_dict
    from app.services.health import run_checks

    monkeypatch.setitem(jobs.HANDLERS, "zz_stops", lambda ctx, params: "Stopped: the catalogues cannot be asked")
    job_id = _job("zz_stops")
    try:
        jobs._run(job_id)
        with session_scope() as db:
            job = db.get(Job, job_id)
            assert job.status == "stopped"
            row = next(c for c in run_checks(db) if c["key"] == "jobs")
            assert row["stopped"] >= 1 and row["status"] in ("ok", "warning")
            assert "stopped in the last 24 h" in row["detail"]
            assert _job_dict(job)["status"] == "stopped" and _job_dict(job)["retryable"] is False
            job.result_json = json.dumps({"failed": [{"id": 1, "error": "x"}]})
            assert _job_dict(job)["retryable"] is True  # like "done" with failed items
    finally:
        with session_scope() as db:
            db.delete(db.get(Job, job_id))
