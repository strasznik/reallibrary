"""A forced scan (e.g. after a library kind switch) cut short by a restart goes on where it stopped."""

import json

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Job, Library
from app.services import scanner
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)


class Crash(BaseException):
    """Stands for the container stopping: not caught by the scan's per-file error handling."""


def _library(db, root, name="Resume"):
    lib = db.scalar(select(Library).where(Library.name == name))
    if lib is None:
        lib = Library(name=name, path=str(root / name), kind="comic", sort_order=9)
        db.add(lib)
        db.flush()
    return lib


def test_resume_after_skips_files_already_read_again(libs, monkeypatch):  # noqa: F811
    paths = [make_cbz(libs / "Resume" / "Arc" / f"Arc {n:03d} (2020).cbz") for n in range(1, 5)]
    with session_scope() as db:
        lib = _library(db, libs)
        scanner.scan_library(db, lib)  # first import
        forced = []
        real = scanner.process_file

        def spy(db_, lib_, path, st, *, force=False, regroup=True):
            if force:
                forced.append(path.name)
            return real(db_, lib_, path, st, force=force, regroup=regroup)

        monkeypatch.setattr(scanner, "process_file", spy)
        seen = []
        monkeypatch.setattr(scanner, "FORCE_CHECKPOINT_EVERY", 1)
        scanner.scan_library(db, lib, force=True, resume_after=str(sorted(paths)[1]), checkpoint=seen.append)
        assert forced == ["Arc 003 (2020).cbz", "Arc 004 (2020).cbz"]  # 001 and 002 were done before the restart
        assert seen[-1] == str(sorted(paths)[-1])


def test_a_restarted_forced_scan_job_continues_from_its_checkpoint(libs, monkeypatch):  # noqa: F811
    paths = sorted(make_cbz(libs / "ResumeJob" / "Job" / f"Job {n:03d} (2021).cbz") for n in range(1, 7))
    with session_scope() as db:
        lib = _library(db, libs, "ResumeJob")
        scanner.scan_library(db, lib)
        job = Job(type="scan", status="running", params_json=json.dumps({"library_id": lib.id, "force": True}))
        db.add(job)
        db.flush()
        job_id, lib_id = job.id, lib.id
    monkeypatch.setattr(scanner, "FORCE_CHECKPOINT_EVERY", 2)
    real = scanner.process_file
    forced = []

    def crash_after_three(db_, lib_, path, st, *, force=False, regroup=True):
        if force:
            if len(forced) == 3 and lib_.id == lib_id:
                raise Crash()
            forced.append(path.name)
        return real(db_, lib_, path, st, force=force, regroup=regroup)

    monkeypatch.setattr(scanner, "process_file", crash_after_three)
    with pytest.raises(Crash):
        jobs.HANDLERS["scan"](jobs.JobContext(job_id), {"library_id": lib_id, "force": True})
    with session_scope() as db:
        saved = json.loads(db.get(Job, job_id).params_json)
    assert saved["forced_after"][str(lib_id)] == str(paths[1])  # checkpoint after every 2 files re-read
    assert lib_id not in saved["forced_done"]

    forced.clear()
    monkeypatch.setattr(scanner, "process_file", lambda *a, **kw: (forced.append(a[2].name) if kw.get("force") else None) or real(*a, **kw))
    jobs.HANDLERS["scan"](jobs.JobContext(job_id), saved)  # what start() re-enqueues after the restart
    assert forced == [p.name for p in paths[2:]]  # resumed after the checkpoint, nothing read twice beyond it
    with session_scope() as db:
        done = json.loads(db.get(Job, job_id).params_json)
    assert lib_id in done["forced_done"]
