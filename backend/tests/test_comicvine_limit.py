"""ComicVine rate limit: hourly budget, pause after a block, stopped jobs resumed later, no database lock."""

import errno
import os
import time

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import CvCache, Library, Series, utcnow
from app.services import comicvine


class FakeResponse:
    def __init__(self, status: int, payload: dict | None = None):
        self.status_code = status
        self.headers = {}
        self._payload = payload or {"status_code": 1, "results": {"id": 1}}

    def json(self):
        return self._payload


@pytest.fixture
def cv(monkeypatch):
    monkeypatch.setattr(comicvine, "MIN_INTERVAL", 0)
    monkeypatch.setattr(comicvine, "_paused_until", 0.0)
    monkeypatch.setattr(comicvine, "_seeded", True)
    monkeypatch.setattr(comicvine, "_by_resource", comicvine.defaultdict(comicvine.deque))
    sent = []
    responses: list[FakeResponse] = []

    def fake_get(url, **_kw):
        sent.append(url)
        return responses.pop(0) if responses else FakeResponse(200)

    monkeypatch.setattr(comicvine.httpx, "get", fake_get)
    return comicvine.ComicVine("key"), sent, responses


def test_hourly_budget_stops_before_comicvine_refuses(cv, monkeypatch):
    client, sent, _ = cv
    monkeypatch.setattr(comicvine, "HOURLY_BUDGET", 3)
    for i in range(3):
        client._get(f"issue/4000-{9000 + i}", {"n": time.time()}, ttl=comicvine.timedelta(0))
    with pytest.raises(comicvine.ComicVineLimit):
        client._get("issue/4000-9100", {}, ttl=comicvine.timedelta(0))
    assert len(sent) == 3 and comicvine.paused_until()  # the fourth request was never sent
    with pytest.raises(comicvine.ComicVineLimit):
        client._get("volume/4050-1", {}, ttl=comicvine.timedelta(0))  # nothing goes out during the pause


def test_block_pauses_every_request(cv):
    client, sent, responses = cv
    responses.append(FakeResponse(420))
    with pytest.raises(comicvine.ComicVineLimit):
        client._get("search", {"query": "x"}, ttl=comicvine.timedelta(0))
    assert comicvine.paused_until() and comicvine.paused_until() > time.time() + 3000
    with pytest.raises(comicvine.ComicVineLimit):
        client._get("issue/4000-1", {}, ttl=comicvine.timedelta(0))
    assert len(sent) == 1


def test_stopped_jobs_resume_after_the_pause(cv, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **_kw: queued.append((job_type, params)))
    comicvine.pause(600)
    with session_scope() as db:
        note = jobs.defer_for_comicvine(db, "metadata", {"comic_ids": [1, 2]})
        jobs.defer_for_comicvine(db, "metadata", {"comic_ids": [1, 2]})  # the same work is kept once
        jobs.defer_for_comicvine(db, "fill_creators", {})
    assert "continues by itself" in note
    assert jobs.resume_deferred() == 0 and queued == []  # still paused
    monkeypatch.setattr(comicvine, "_paused_until", 0.0)
    with session_scope() as db:  # e.g. after a restart: the pause is forgotten, the waiting jobs remember it
        items = settings_store.get_setting(db, "_cv_deferred")
        assert jobs.resume_deferred() == 0 and comicvine.paused_until()
        settings_store.set_setting(db, "_cv_deferred", [i | {"after": time.time() - 1, "paused_until": None} for i in items])
    monkeypatch.setattr(comicvine, "_paused_until", 0.0)
    assert jobs.resume_deferred() == 2
    assert queued == [("metadata", {"comic_ids": [1, 2]}), ("fill_creators", {})]
    with session_scope() as db:
        assert settings_store.get_setting(db, "_cv_deferred") == []


def test_series_texts_do_not_lock_the_database(cv):
    """The metadata job wrote series texts and then asked ComicVine, whose cache write waited for the job's own
    lock ("database is locked" after 30 s)."""

    class SlowCv:
        def volume(self, volume_id):
            with session_scope() as db:  # what ComicVine._get does with a fresh answer
                db.add(CvCache(key=f"test-volume-{volume_id}-{time.time()}", payload="{}", fetched_at=utcnow()))
            return {"deck": f"A long enough text about volume {volume_id} to be a real description."}

    with session_scope() as db:
        lib = db.scalar(select(Library).limit(1))
        if lib is None:
            lib = Library(name="Comics", path="/tmp/rc-none", kind="comic")
            db.add(lib)
            db.flush()
        # volume ids no other test uses; the database is shared, so other series may be filled too: the
        # assertions are about these two and the time, not the total
        for vid in (60881, 60882):
            db.add(Series(library_id=lib.id, key=f"lock-test-{vid}", name=f"Lock test {vid}", cv_volume_id=vid))
    with session_scope() as db:
        start = time.time()
        assert jobs._fill_series_descriptions(db, SlowCv()) >= 2
        assert time.time() - start < 5
        texts = list(db.scalars(select(Series.description).where(Series.cv_volume_id.in_((60881, 60882)))))
        assert len(texts) == 2 and all(t and "A long enough text" in t for t in texts)


def test_archive_steps_wait_and_retry_on_a_file_caught_mid_copy(tmp_path, monkeypatch):
    from app.services.archive import ArchiveError

    path = tmp_path / "Moving 001.cbz"
    path.write_bytes(b"PK")
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ArchiveError("RAR extraction failed: Failed the read enough data: req=35542 got=0")
        return "written"

    assert jobs._with_retry(flaky, path) == "written" and len(calls) == 3

    from app.services.comicinfo_writer import WriteError

    def no_space():
        calls.append(1)
        raise WriteError("Not enough free space next to the file to convert it")

    calls.clear()
    with pytest.raises(WriteError):
        jobs._with_retry(no_space, path)
    assert len(calls) == 1  # a real problem is not retried



def test_settled_does_not_wait_for_a_file_nobody_writes_to(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "SETTLE_SECONDS", 5)
    path = tmp_path / "Old 001.cbz"
    path.write_bytes(b"PK")
    old = time.time() - 3600
    os.utime(path, (old, old))
    start = time.time()
    jobs._settled(path)
    assert time.time() - start < 0.5  # the usual case costs nothing


def test_retry_gives_up_at_once_on_a_full_disk(tmp_path):
    path = tmp_path / "Full 001.cbz"
    path.write_bytes(b"PK")
    calls = []

    def full():
        calls.append(1)
        raise OSError(errno.ENOSPC, "No space left on device")

    with pytest.raises(OSError):
        jobs._with_retry(full, path)
    assert len(calls) == 1
