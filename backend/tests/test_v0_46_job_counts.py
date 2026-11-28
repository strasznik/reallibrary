"""0.46: a job that stepped aside for a more urgent one (``JobYielded``) came back with only its rest, and
its result message counted only the last run ("Proposals: N" of a pass over many Dump files). The counts of
the runs before ride in the params (``DONE_BEFORE``, like ``FAILED_BEFORE``) and ``JobContext.tally`` adds them."""

import json

from app import jobs
from app.db import session_scope
from app.models import Job
from app.services.retry import preflight


def test_the_result_counts_every_run_after_two_yields(monkeypatch):
    items = [201, 202, 203, 204, 205]

    def handler(ctx, params):
        todo = jobs.rest_only(params, items)
        found = 0
        for n, item in enumerate(todo):
            if n == 1:  # one item per run, then a more urgent job waits
                jobs.yield_point(ctx, todo[n:], done={"found": found, "items": n})
            found += item % 2
        out = jobs.tally(ctx, found=found, items=len(todo))
        return f"Found {out['found']} of {out['items']}"

    monkeypatch.setitem(jobs.HANDLERS, "t046_counts", handler)
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: True)
    monkeypatch.setattr(jobs, "_put", lambda *a, **kw: None)
    job_id = jobs.enqueue("t046_counts", {"comic_ids": items}, dedupe=False)
    jobs._run(job_id)  # 201, steps aside
    jobs._run(job_id)  # 202, steps aside again
    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == "queued" and json.loads(row.params_json)[jobs.DONE_BEFORE] == {"found": 1, "items": 2}
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: False)
    jobs._run(job_id)  # the rest
    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == "done" and row.message == "Found 3 of 5"  # 0.45: "Found 2 of 3"
        row.type = "collected"
        assert jobs.DONE_BEFORE not in preflight(db, row, only_failed=False)["params"]


def test_a_stand_in_context_counts_its_own_run():
    assert jobs.tally(object(), read=4) == {"read": 4}
