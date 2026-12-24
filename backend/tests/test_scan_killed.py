"""A scan that ends the server (a file that takes all the memory) is not started again for ever: after the second end
at the same place it waits for the administrator, automatic scans leave that library out, and a stop of the app is no
such end. One library that cannot be scanned never stops the scan of the others. Made-up names only."""

import json

import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Job
from app.services import health, scan_place, scanner
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)


class Killed(BaseException):
    """The process ended: nothing after it runs."""


@pytest.fixture(autouse=True)
def _own_jobs(monkeypatch):
    def forget():
        scan_place.clear()
        with session_scope() as db:
            db.execute(delete(Job))
            settings_store.set_setting(db, scan_place.KILLED, None)
        while not jobs._queue.empty():
            jobs._queue.get_nowait()

    forget()
    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda: None)
    yield
    jobs._stop.clear()
    forget()


def _scans() -> list[tuple[str, str]]:
    with session_scope() as db:
        return [(j.status, j.message or "") for j in db.scalars(select(Job).where(Job.type == "scan").order_by(Job.id))]


def _start_and_die(monkeypatch, at: str) -> None:
    """The app starts, runs the waiting scan and is killed while it reads the file ``at``."""
    jobs._recover()
    with session_scope() as db:
        job = db.scalar(select(Job).where(Job.type == "scan", Job.status == "queued"))
        assert job is not None, _scans()
        job.status = "running"
        job_id, params = job.id, json.loads(job.params_json)
    real = scanner.process_file

    def read(db, library, path, st, **kw):
        if path.name == at:
            raise Killed()
        return real(db, library, path, st, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(scanner, "process_file", read)
        place = scan_place._file()
        mp.setattr(scan_place, "clear", lambda: None)  # a killed process cleans nothing up
        with pytest.raises(Killed):
            jobs.HANDLERS["scan"](jobs.JobContext(job_id, "scan", jobs.TIER_BACKGROUND), params)
        assert place.is_file()


def test_the_second_end_at_the_same_file_is_the_last(shelf, monkeypatch):  # noqa: F811
    s, other = shelf("Killed shelf", files=1), shelf("Killed other", files=1)
    bad = make_cbz(s.root / "Pub" / "Heavy" / "Heavy 002.cbz")
    jobs.enqueue("scan", {"library_id": s.id})
    _start_and_die(monkeypatch, bad.name)
    make_cbz(s.root / "Pub" / "Heavy" / "Heavy 001.cbz")  # read before it: the count in the progress text changes
    _start_and_die(monkeypatch, bad.name)
    jobs._recover()  # the third start
    states = _scans()
    assert [status for status, _ in states] == ["interrupted", "failed"]
    assert bad.name in states[-1][1] and "Killed shelf" in states[-1][1]
    with session_scope() as db:
        check = next(c for c in health.run_checks(db) if c["key"] == "scan_stuck")
        assert check["status"] == "error" and bad.name in check["detail"]
        assert scan_place.left_out(db, s.id) and not scan_place.left_out(db, other.id)
    # an automatic scan leaves the library out, the others are scanned
    fresh = make_cbz(other.root / "Pub" / "Lamplight (2001)" / "Lamplight 009 (2001).cbz")
    only = [s.id, other.id]
    ctx = jobs.JobContext(0, "scan", jobs.TIER_BACKGROUND)
    message = jobs.HANDLERS["scan"](ctx, {"auto": True, jobs.REST_IDS: only})
    assert "new/changed: 1" in message and f"{jobs.LEFT_OUT}: Killed shelf" in message and fresh.is_file()
    # somebody asks for it: it runs, and once it gets to the end nothing is left of it
    bad.unlink()
    assert "Left out" not in jobs.HANDLERS["scan"](ctx, {"library_id": s.id})
    with session_scope() as db:
        assert scan_place.stuck(db) is None


def test_another_place_or_a_stop_of_the_app_does_not_count(shelf, monkeypatch):  # noqa: F811
    s = shelf("Killed twice", files=1)
    for n in (2, 3):
        make_cbz(s.root / "Pub" / "Heavy" / f"Heavy {n:03}.cbz")
    jobs.enqueue("scan", {"library_id": s.id})
    _start_and_die(monkeypatch, "Heavy 002.cbz")
    _start_and_die(monkeypatch, "Heavy 003.cbz")  # it got further
    monkeypatch.setattr(jobs, "_threads", [])
    jobs._stop_lanes(0)  # an orderly stop while that file is read again
    jobs._stop.clear()
    jobs._recover()
    assert [status for status, _ in _scans()] == ["interrupted", "interrupted", "queued"]


def test_a_scan_steps_aside_when_the_app_stops_and_goes_on(shelf, monkeypatch):  # noqa: F811
    first, second = shelf("Stop first", files=1), shelf("Stop second", files=1)
    make_cbz(first.root / "Pub" / "Later" / "Later 001.cbz")
    for n in (1, 2):
        make_cbz(second.root / "Pub" / "Later" / f"Later {n:03}.cbz")
    real = scanner.process_file

    def read(db, library, path, st, **kw):
        if library.id == second.id:
            jobs._stop.set()  # the stop comes while its first file is read
        return real(db, library, path, st, **kw)

    ctx = jobs.JobContext(0, "scan", jobs.TIER_BACKGROUND)
    params = {jobs.REST_IDS: [first.id, second.id]}
    with monkeypatch.context() as mp:
        mp.setattr(scanner, "process_file", read)
        with pytest.raises(jobs.JobYielded) as aside:
            jobs.HANDLERS["scan"](ctx, params)
    jobs._stop.clear()
    assert aside.value.params[jobs.REST_IDS] == [second.id] and not scan_place._file().exists()
    after = jobs.JobContext(0, "scan", jobs.TIER_BACKGROUND)
    after.done_before = aside.value.params[jobs.DONE_BEFORE]
    assert "new/changed: 2" in jobs.HANDLERS["scan"](after, aside.value.params)  # one before the stop, one after


def test_one_library_that_fails_does_not_stop_the_others(shelf, monkeypatch):  # noqa: F811
    broken, fine = shelf("Fails", files=1), shelf("Fine", files=1)
    make_cbz(fine.root / "Pub" / "Later" / "Later 001.cbz")
    real = scanner.scan_library

    def scan(db, library, **kw):
        if library.id == broken.id:
            raise RuntimeError("a row nobody expected")
        return real(db, library, **kw)

    monkeypatch.setattr(scanner, "scan_library", scan)
    ctx = jobs.JobContext(0, "scan", jobs.TIER_BACKGROUND)
    message = jobs.HANDLERS["scan"](ctx, {jobs.REST_IDS: [broken.id, fine.id]})
    assert "new/changed: 1" in message and f"{jobs.NOT_SCANNED}: Fails (a row nobody expected)" in message
    with pytest.raises(RuntimeError, match="a row nobody expected"):  # nothing was scanned: the job failed
        jobs.HANDLERS["scan"](ctx, {"library_id": broken.id})


def test_a_start_takes_over_an_automatic_scan_cut_short(monkeypatch):
    with session_scope() as db:
        db.add(Job(type="scan", status="queued", params_json=json.dumps({"auto": True, jobs.REST_IDS: [1]})))
    jobs._recover()
    jobs.enqueue("scan", {"auto": True})  # what every start asks for
    with session_scope() as db:
        assert [json.loads(j.params_json) for j in db.scalars(select(Job).where(Job.type == "scan"))] == [{"auto": True}]


def test_the_watcher_batch_keeps_its_place_too(shelf, monkeypatch):  # noqa: F811
    s = shelf("Killed batch", files=1)
    new = make_cbz(s.root / "Pub" / "Heavy" / "Heavy 001.cbz")
    seen = []
    monkeypatch.setattr(scanner, "_process_quietly", lambda *a, **kw: seen.append(
        json.loads(scan_place._file().read_text())) or False)
    jobs.HANDLERS["scan_paths"](jobs.JobContext(0, "scan_paths", jobs.TIER_OWNER), {"paths": [str(new)]})
    assert seen == [{"library_id": s.id, "library": "Killed batch", "at": "Killed batch: Heavy 001.cbz"}]
    assert not scan_place._file().exists()
