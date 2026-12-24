"""Jobs of a few long steps (the sound of podcast videos, subtitles, downloads) when they have to end in the middle of
one: the user's Stop ends the job, a stop of the app or maintenance puts it back into the queue with that step first.
And what they say about a file that is not there. Made-up names only."""

import json
import shutil
import threading

import pytest
from sqlalchemy import delete

from app import jobs, maintenance_mode
from app.db import session_scope
from app.models import Job, Library, Podcast, PodcastEpisode, PodcastExtract
from app.services import library_disk, podcasts
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture
def stop(monkeypatch):
    """The app's stop signal, of this test alone; maintenance is over at its end."""
    event = threading.Event()
    monkeypatch.setattr(jobs, "_stop", event)
    yield event
    maintenance_mode.status(False)


def run(kind: str, params: dict, job_id: int | None = None) -> Job:
    """Runs a job the user asked for (again); its row afterwards."""
    if job_id is None:
        job_id = jobs.enqueue(kind, params, by_owner=True, dedupe=False)
    jobs._run(job_id)
    with session_scope() as db:
        return db.get(Job, job_id)


def failed(job: Job) -> list[str]:
    return [f["error"] for f in json.loads(job.result_json or "{}").get("failed", [])]


@pytest.fixture
def show(libs, monkeypatch):  # noqa: F811
    """A podcast of three video episodes; the "extraction" of each only notes its name."""
    root = libs / "Zmedia podcasts"
    folder = root / "Lamplight Talks"
    folder.mkdir(parents=True)
    names = ["Pilot", "Second Talk", "Third Talk"]
    with session_scope() as db:
        db.add(lib := Library(name=root.name, path=str(root), kind="podcast", sort_order=81))
        db.flush()
        db.add(p := Podcast(library_id=lib.id, path=str(folder), title=folder.name))
        for i, name in enumerate(names):
            (folder / f"{name}.mp4").write_bytes(b"video")
            p.episodes.append(PodcastEpisode(idx=i, key=name, title=name, video_rel=f"{name}.mp4", video_size=5,
                                             video_duration=60.0))
        db.flush()
        ids = lib.id, p.id
    made: list[str] = []

    def extract(video, *, should_stop, **_kw):
        if should_stop():
            raise podcasts._Stopped()
        made.append(video.stem)
        return {"audio": video.with_suffix(".m4a"), "codec": "aac", "copied": True, "video_duration": 60.0,
                "audio_duration": 60.0, "size": 5, "mtime_ns": 1}

    monkeypatch.setattr(podcasts, "extract_episode", extract)
    monkeypatch.setattr(podcasts, "refresh", lambda *_a, **_kw: None)
    yield {"id": ids[1], "names": names, "made": made, "folder": folder, "extract": extract}
    with session_scope() as db:
        db.execute(delete(PodcastExtract).where(PodcastExtract.podcast_id == ids[1]))
        db.delete(db.get(Podcast, ids[1]))
        db.flush()
        db.delete(db.get(Library, ids[0]))
    shutil.rmtree(root)


@pytest.mark.parametrize("why", ["the app stops", "maintenance"])
def test_an_extraction_cut_off_goes_on_with_the_same_episode(show, stop, monkeypatch, why):
    def cut(video, **kw):
        if video.stem == "Second Talk":  # ffmpeg works on it when the app has to end
            stop.set() if why == "the app stops" else maintenance_mode.status(True)
        return show["extract"](video, **kw)

    params = {"podcast_id": show["id"], "keys": show["names"]}
    monkeypatch.setattr(podcasts, "extract_episode", cut)
    job = run("podcast_extract", params)
    assert (job.status, show["made"]) == ("queued", ["Pilot"]), job.message
    assert json.loads(job.params_json)[jobs.REST_IDS] == ["Second Talk", "Third Talk"]
    stop.clear()
    maintenance_mode.status(False)
    monkeypatch.setattr(podcasts, "extract_episode", show["extract"])
    job = run("podcast_extract", params, job.id)
    assert (job.status, job.message) == ("done", "Extracted the audio of 3 episode(s), 0 failed")
    assert show["made"] == show["names"]


def test_an_extraction_the_user_stopped_says_what_was_made(show, stop, monkeypatch):
    def cut(video, **kw):
        if video.stem == "Second Talk":
            monkeypatch.setattr(jobs, "stop_pending", lambda _job_id: True)
        return show["extract"](video, **kw)

    monkeypatch.setattr(podcasts, "extract_episode", cut)
    job = run("podcast_extract", {"podcast_id": show["id"], "keys": show["names"]})
    assert job.status == jobs.STOPPED
    assert job.message == "Stopped by you (Extracted the audio of 1 episode(s), 0 failed)"


def test_a_video_that_is_not_there_is_not_one_without_sound(show, stop):
    """ffprobe has the same empty answer for both, and it was read as "The video has no sound"."""
    (show["folder"] / "Second Talk.mp4").unlink()
    job = run("podcast_extract", {"podcast_id": show["id"], "keys": show["names"]})
    assert failed(job) == [jobs.FILE_NOT_THERE] and show["made"] == ["Pilot", "Third Talk"]
    root = show["folder"].parent
    disk = root.rename(root.with_name("Zmedia podcasts (disk)"))
    try:
        job = run("podcast_extract", {"podcast_id": show["id"], "keys": show["names"][:1]})
        assert failed(job) == [library_disk.REASON]
    finally:
        disk.rename(root)
