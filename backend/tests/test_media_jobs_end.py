"""Jobs of a few long steps (the sound of podcast videos, subtitles, downloads) when they have to end in the middle of
one: the user's Stop ends the job, a stop of the app or maintenance puts it back into the queue with that step first.
And what they say about a file that is not there. Made-up names only."""

import errno
import io
import json
import os
import shutil
import threading
import time

import pytest
from PIL import Image
from sqlalchemy import delete

from app import jobs, maintenance_mode
from app.db import session_scope
from app.models import Job, Library, Podcast, PodcastEpisode, PodcastExtract, VideoCourse, VideoLesson, VideoYoutubeMatch
from app.services import atomic, library_disk, podcasts, video_subtitles, video_thumbs, video_youtube
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture
def stop(monkeypatch):
    """The app's stop signal and a media lane, of this test alone; maintenance is over at its end."""
    event = threading.Event()
    monkeypatch.setattr(jobs, "_stop", event)
    monkeypatch.setattr(jobs, "_media_queue", jobs.PriorityLane())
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


@pytest.fixture
def course(libs, monkeypatch):  # noqa: F811
    """A video course of three lessons; Whisper is set up, nothing is asked."""
    root = libs / "Zmedia courses"
    folder = root / "Ada Zorn" / "Lamp Making"
    folder.mkdir(parents=True)
    names = [f"{i} Lesson {i}.mp4" for i in (1, 2, 3)]
    with session_scope() as db:
        db.add(lib := Library(name=root.name, path=str(root), kind="video", sort_order=82))
        db.flush()
        db.add(c := VideoCourse(library_id=lib.id, path=str(folder), title=folder.name, is_folder=True))
        for i, name in enumerate(names):
            (folder / name).write_bytes(b"video")
            c.lessons.append(VideoLesson(idx=i, rel_path=name, title=name, size=5, mtime=1.0))
        db.flush()
        for name in names:
            db.add(VideoYoutubeMatch(course_id=c.id, rel_path=name, video_id="abcdefghijk"))
        ids = lib.id, c.id
    monkeypatch.setattr(video_subtitles, "settings", lambda _db: {"url": "http://127.0.0.1:9", "model": "small"})
    monkeypatch.setattr(video_subtitles, "ffmpeg_path", lambda: "/bin/false")
    monkeypatch.setattr(video_subtitles, "ffprobe_path", lambda: None)
    monkeypatch.setattr(video_youtube, "available", lambda: True)
    yield {"id": ids[1], "names": names, "folder": folder, "root": root}
    with session_scope() as db:
        db.execute(delete(VideoYoutubeMatch).where(VideoYoutubeMatch.course_id == ids[1]))
        db.delete(db.get(VideoCourse, ids[1]))
        db.flush()
        db.delete(db.get(Library, ids[0]))
    shutil.rmtree(root)


def test_maintenance_does_not_wait_for_a_transcription(course, stop, monkeypatch):
    """Nothing but the sign-in answers during maintenance, and a request to Whisper may take hours."""
    release = threading.Event()

    def listen(*_a, **_kw):
        maintenance_mode.status(True)
        release.wait(20)
        return ""

    monkeypatch.setattr(video_subtitles, "extract_audio", listen)
    monkeypatch.setattr(video_subtitles, "transcribe", lambda *_a: ("", "en"))
    begun = time.monotonic()
    job = run("video_subtitles", {"course_id": course["id"], "language": "en"})
    release.set()
    assert job.status == "queued" and time.monotonic() - begun < 10, job.message
    assert json.loads(job.params_json)[jobs.REST_IDS] == course["names"]


def test_a_stopped_job_leaves_no_ffmpeg_beside_the_next_one(course, stop, monkeypatch, tmp_path):
    """Stop, then the next lesson at once: the thread of the stopped job looks a second later."""
    pid, ffmpeg = tmp_path / "pid", tmp_path / "ffmpeg"
    ffmpeg.write_text(f"#!/bin/sh\necho $$ > {pid}\nexec sleep 20\n")
    ffmpeg.chmod(0o755)
    monkeypatch.setattr(video_subtitles, "ffmpeg_path", lambda: str(ffmpeg))
    first = jobs.JobContext(987650, video_subtitles.JOB, jobs.TIER_OWNER)
    monkeypatch.setattr(jobs, "stop_pending", lambda job_id: job_id == first.job_id and pid.exists())
    try:
        with pytest.raises(jobs.JobStopped):
            video_subtitles._call(lambda: video_subtitles.extract_audio(course["folder"], tmp_path / "a.opus"), first,
                                  course["names"], {})
        running = int(pid.read_text())
        assert video_subtitles._call(lambda: "next", jobs.JobContext(987651, video_subtitles.JOB, jobs.TIER_OWNER),
                                     course["names"], {}) == "next"
        for _ in range(40):
            time.sleep(0.1)
            if not _alive(running):
                break
        assert not _alive(running)
    finally:
        jobs._live.pop(987650, None)
        jobs._live.pop(987651, None)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("kind", ["video_subtitles", "video_youtube_subs"])
def test_lessons_on_a_disk_that_is_away_did_not_leave_their_course(course, stop, kind):
    (course["folder"] / course["names"][1]).unlink()
    job = run(kind, {"course_id": course["id"], "lessons": course["names"][1:2], "language": "en"})
    assert failed(job) == [video_subtitles.LESSON_GONE]
    disk = course["root"].rename(course["root"].with_name("Zmedia courses (disk)"))
    try:
        job = run(kind, {"course_id": course["id"], "language": "en"})
        assert failed(job) == [library_disk.REASON] * 3
    finally:
        disk.rename(course["root"])


def test_thumbnails_that_cannot_be_stored_say_nothing_about_the_lessons(course, stop, monkeypatch):
    """A full disk marked every lesson as a video that cannot be read, and none of them was tried again."""
    write, grabbed = atomic.write_bytes, []
    png = io.BytesIO()
    Image.new("RGB", (64, 36), (200, 30, 30)).save(png, "PNG")

    def full(path, data):
        if len(grabbed) == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        write(path, data)

    monkeypatch.setattr(video_thumbs, "ffmpeg_path", lambda: "/bin/false")
    monkeypatch.setattr(video_thumbs, "frame_of", lambda path, _s: grabbed.append(path.name) or (png.getvalue(), "first"))
    monkeypatch.setattr(atomic, "write_bytes", full)
    job = run("video_thumbs", {"course_ids": [course["id"]]})
    assert job.message == ("Stopped: No space left on device (Video thumbnails: 1 made, 0 failed (placeholder kept), "
                           "0 course(s))")
    assert grabbed == course["names"][:2]
    grabbed.clear()
    monkeypatch.setattr(atomic, "write_bytes", write)
    job = run("video_thumbs", {"course_ids": [course["id"]]})
    assert job.message == "Video thumbnails: 2 made, 0 failed (placeholder kept), 1 course(s)"
    assert grabbed == course["names"][1:]
