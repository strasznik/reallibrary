"""A job that ends the server (all the memory taken) is not started again for ever: after the third end in a row it is
failed and waits for a retry by hand, also when the app itself asks for it again at the start. An orderly stop, a job
that got further and a job that came to an end do not count."""

import json

import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Job

TYPE, PARAMS = "page_sizes", {"comic_ids": [1, 2, 3]}


@pytest.fixture(autouse=True)
def _own_jobs(monkeypatch):
    def forget():
        with session_scope() as db:
            db.execute(delete(Job))
            settings_store.set_setting(db, "_jobs_killed", None)
        while not jobs._queue.empty():
            jobs._queue.get_nowait()
        jobs._recover()  # a start with nothing running

    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda: None)
    monkeypatch.setattr(jobs, "_threads", [])
    forget()
    yield
    jobs._stop.clear()
    forget()


def _rows(job_type: str = TYPE) -> list[tuple[str, str]]:
    with session_scope() as db:
        return [(j.status, j.message or "") for j in db.scalars(select(Job).where(Job.type == job_type).order_by(Job.id))]


def _run_and_die(job_type: str = TYPE, rest: list[int] | None = None) -> None:
    """The waiting job starts and the process ends while it runs; then the app starts."""
    with session_scope() as db:
        job = db.scalar(select(Job).where(Job.type == job_type, Job.status == "queued"))
        assert job is not None, _rows(job_type)
        job.status = "running"
        if rest is not None:
            job.params_json = json.dumps(json.loads(job.params_json) | {jobs.REST_IDS: rest}, sort_keys=True)
    jobs._recover()


def test_the_third_end_in_a_row_is_the_last():
    jobs.enqueue(TYPE, PARAMS)
    for _ in range(3):
        _run_and_die()
    rows = _rows()
    assert [status for status, _ in rows] == ["interrupted", "interrupted", "failed"]
    assert jobs.JOB_LABELS[TYPE] in rows[-1][1] and "Retry" in rows[-1][1]
    # the app asks for the same job again at every start: not taken; another one of the kind is
    assert jobs.enqueue(TYPE, PARAMS) is None
    assert jobs.enqueue(TYPE, {"comic_ids": [4]}) is not None
    # by hand it runs, and once it comes to an end everything is as before
    job_id = jobs.enqueue(TYPE, PARAMS, by_owner=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(jobs.HANDLERS, TYPE, lambda ctx, params: "fine")
        jobs._run(job_id)
    assert _rows()[-1] == ("done", "fine")
    assert jobs.enqueue(TYPE, PARAMS) is not None


def test_a_retry_by_hand_that_ends_the_server_again_is_not_resumed():
    jobs.enqueue(TYPE, PARAMS)
    for _ in range(3):
        _run_and_die()
    jobs.enqueue(TYPE, PARAMS, by_owner=True)
    _run_and_die()
    assert [status for status, _ in _rows()][-2:] == ["failed", "failed"]


def test_an_orderly_stop_starts_the_count_anew():
    jobs.enqueue(TYPE, PARAMS)
    _run_and_die()
    _run_and_die()
    jobs._stop_lanes(0)  # an update of the app cuts the job off
    jobs._stop.clear()
    _run_and_die()
    _run_and_die()
    assert [status for status, _ in _rows()] == ["interrupted"] * 4 + ["queued"]
    _run_and_die()
    _run_and_die()
    assert _rows()[-1][0] == "failed"


def test_a_job_that_gets_further_goes_on():
    jobs.enqueue(TYPE, PARAMS)
    for rest in ([1, 2, 3], [2, 3], [3], [3]):
        _run_and_die(rest=rest)
    assert _rows()[-1][0] == "queued"
    _run_and_die()  # the third end with the same one left
    assert _rows()[-1][0] == "failed"


def test_a_job_that_changes_files_waits_as_before():
    with session_scope() as db:
        db.add(Job(type="convert_cbz", status="queued", params_json=json.dumps({"comic_ids": [0]})))
    _run_and_die("convert_cbz")
    assert _rows("convert_cbz") == [("interrupted", "Interrupted by an application restart")]
