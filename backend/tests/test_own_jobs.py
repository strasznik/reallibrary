"""What somebody who is not an administrator reads of a job they started for themselves: its message, without the folders
of the server; nothing of another user's job, nor of a job of the library."""

import json

import pytest

from app.db import session_scope
from app.models import Job
from app.services import own_jobs
from tests.test_regressions_0_04 import _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_46_validation import _client


@pytest.mark.parametrize("status,message,shown", [
    ("failed", "The site answered HTTP 404", "The site answered HTTP 404"),
    ("failed", "[Errno 28] No space left on device: '/data/Some Library/Lanterns'", "[Errno 28] No space left on device"),
    ("failed", "/data/Some Library/Lanterns", None),
    ("failed", "The page is only a redirect (it forwards to https://example.org/a/-/lanterns): save that address",
     "The page is only a redirect (it forwards to https://example.org/a/-/lanterns): save that address"),
    ("done", "Saved: Lanterns / Example Magazine", "Saved: Lanterns / Example Magazine"),
    ("failed", None, None),
])
def test_the_message_without_the_folders(status, message, shown):
    assert own_jobs.shown_message(status, message) == shown


def _job(db, job_type: str, status: str, message: str, **params) -> int:
    job = Job(type=job_type, status=status, message=message, params_json=json.dumps(params))
    db.add(job)
    db.flush()
    return job.id


def test_a_user_reads_what_their_own_job_says(libs):  # noqa: F811
    password = "own-jobs-pass-1"
    with _client("own-jobs-reader", admin=False) as reader, _client("own-jobs-other", admin=False) as other, \
            _client("own-jobs-admin", admin=True) as admin:
        mine = _user("own-jobs-reader", password)
        with session_scope() as db:
            refused = _job(db, "article_fetch", "failed", "The site answered HTTP 404",
                           url="https://example.org/lanterns", user_id=mine)
            full = _job(db, "article_fetch", "failed", "[Errno 28] No space left on device: '/data/articles/Lanterns'",
                        url="https://example.org/lanterns", user_id=mine)
            saved = _job(db, "article_fetch", "done", "Saved: Lanterns", url="https://example.org/lanterns", user_id=mine)
            db.get(Job, saved).result_json = json.dumps({"article_id": 41})
            waiting = _job(db, "convert_book", "running", "Lanterns", comic_id=1, user_id=mine)
            scan = _job(db, "scan", "failed", "Cannot read /data/Comics/Lanterns 01.cbz", user_id=mine)
            sent = _job(db, "send_to_kindle", "failed", "Not found: '/data/Books/Lanterns.epub'", comic_id=1, user_id=mine)
        try:
            assert reader.get(f"/api/jobs/{refused}").json()["message"] == "The site answered HTTP 404"
            one = reader.get(f"/api/jobs/{full}").json()
            assert one["message"] == "[Errno 28] No space left on device" and one["retryable"] is False
            done = reader.get(f"/api/jobs/{saved}").json()
            assert done["message"] == "Saved: Lanterns" and done["article_id"] == 41
            # every list that names it, the jobs dock's too
            for path, said in (("/api/jobs/active", None), ("/api/jobs/active?type=convert_book", None),
                               ("/api/jobs/dock", "running")):
                for client, message in ((reader, "Lanterns"), (other, None)):
                    rows = client.get(path).json()
                    rows = rows[said] if said else rows
                    assert next(j for j in rows if j["id"] == waiting)["message"] == message, path
            assert reader.get(f"/api/jobs/{scan}").json()["message"] is None
            assert reader.get(f"/api/reader/jobs/{sent}").json()["message"] == "Not found"

            for job_id in (refused, full, saved, scan):
                theirs = other.get(f"/api/jobs/{job_id}").json()
                assert theirs["message"] is None and "article_id" not in theirs
            assert "/data/articles" in admin.get(f"/api/jobs/{full}").json()["message"]
            assert admin.get(f"/api/jobs/{saved}").json()["article_id"] == 41
        finally:
            with session_scope() as db:
                for job_id in (refused, full, saved, waiting, scan, sent):
                    db.delete(db.get(Job, job_id))
