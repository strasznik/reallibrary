"""Frame covers and lesson thumbnails of video courses: the first non-black frame of the first
15 s (else 10% of the length, the middle of a short video), a portrait course cover from the first lesson and a small
thumbnail per lesson, made by a background job on the media lane (never inside a scan); the admin default
("frame" / "name") and the course's own choice (locked, kept across rescans); a folder picture always wins; files
regenerated when a lesson file changes and removed with the course or lesson; a broken file keeps the placeholder."""

import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Job, VideoCourse
from app.services import video_thumbs as vt
from app.services import videos
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin, _dump, _reader, _row, _scan, _video_lib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg is not installed")


class Ctx:
    """A stand-in job context (jobs.yield_point never steps aside for it)."""

    job_id = 4343

    def __init__(self):
        self.messages = []

    def update(self, progress=None, total=None, message=None):
        if message:
            self.messages.append(message)

    def fail_item(self, item_id, error):
        pass


def make_clip(path: Path, segments: list[tuple[str, float]], size: str = "160x90", rate: int = 4) -> Path:
    """A video of plain colour segments (lavfi ``color`` sources joined): [("black", 1), ("red", 3)]."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]
    for colour, seconds in segments:
        cmd += ["-f", "lavfi", "-i", f"color=c={colour}:s={size}:r={rate}:d={seconds}"]
    chain = "".join(f"[{i}:v]" for i in range(len(segments)))
    cmd += ["-filter_complex", f"{chain}concat=n={len(segments)}:v=1:a=0[v]", "-map", "[v]", "-c:v", "mpeg4",
            "-g", "8", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True, timeout=60)
    return path


def colour_of(data: bytes) -> tuple[int, int, int]:
    with Image.open(io.BytesIO(data)) as img:
        img = img.convert("RGB")
        return img.getpixel((img.width // 2, img.height // 2))


def is_red(rgb) -> bool:
    return rgb[0] > 150 and rgb[1] < 90 and rgb[2] < 90


def is_green(rgb) -> bool:
    return rgb[1] > 90 and rgb[0] < 90 and rgb[2] < 90


def _course(root: Path, author: str, title: str, *, cover: bool = False, lessons: int = 2) -> Path:
    course = root / author / title
    for n in range(1, lessons + 1):
        make_clip(course / "01 - Start" / f"{n} Lesson {n}.mp4", [("black", 1), ("red", 2)])
    if cover:
        (course / "cover.jpg").write_bytes(bookfiles.cover_jpeg(title))
    return course


def _make(libs, title: str, **kw) -> tuple[int, Path]:  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        path = _course(Path(lib.path), "Thumb Trainer", title, **kw)
        _scan(db, lib)
        return _row(db, path).id, path


def _run(ids, force=False) -> str:
    with session_scope() as db:
        return vt.run(db, Ctx(), {"course_ids": list(ids), **({"force": True} if force else {})})


_mark = 0


def _clear_queue():
    """From here on ``_queued`` lists the thumbnail jobs queued after this point (whatever their status: a test
    client's start runs the lanes, and the handler is a stub here)."""
    global _mark
    with session_scope() as db:
        # thumbnail jobs earlier tests left waiting (no worker runs them) would read as queued by this test
        for job in db.scalars(select(Job).where(Job.type == vt.JOB, Job.status == "queued")):
            job.status = "done"
        db.flush()
        _mark = db.scalar(select(Job.id).order_by(Job.id.desc()).limit(1)) or 0


def _queued() -> list[Job]:
    with session_scope() as db:
        # a new row, or the waiting one a new request joined (one waiting row per request kind)
        rows = list(db.scalars(select(Job).where(Job.type == vt.JOB, (Job.id > _mark) | (Job.status == "queued"))))
        db.expunge_all()
        return rows


@pytest.fixture(autouse=True)
def no_background_run(monkeypatch):
    """The lanes a test client started never run the real job next to the test's own ``_run``."""
    monkeypatch.setitem(jobs.HANDLERS, vt.JOB, lambda ctx, params: "test: not run")


@pytest.fixture(autouse=True)
def frame_default():
    with session_scope() as db:
        settings_store.set_setting(db, vt.SETTING, {"mode": vt.FRAME})
    yield
    with session_scope() as db:
        settings_store.set_setting(db, vt.SETTING, {"mode": vt.FRAME})


# --- choosing the frame -------------------------------------------------------------------------------------------

@needs_ffmpeg
def test_first_non_black_frame_after_a_black_second(tmp_path):
    clip = make_clip(tmp_path / "a.mp4", [("black", 1), ("red", 3)])
    at, looked = vt.analyse(clip)
    assert at is not None and 0.9 <= at <= 1.6 and looked <= 4  # stopped at the first coloured sample
    png, how = vt.frame_of(clip, 4.0)
    assert how == "first" and is_red(colour_of(png))
    # a video starting with a picture: the very first sample, one frame read
    clip2 = make_clip(tmp_path / "b.mp4", [("green", 3)])
    assert vt.analyse(clip2) == (0.0, 1)


def test_fallback_time_rules():
    assert vt.fallback_time(200.0, 30) == pytest.approx(20.0)  # 10% of a long video
    assert vt.fallback_time(8.0, 16) == pytest.approx(4.0)  # shorter than the window: the middle
    assert vt.fallback_time(40.0, 10) == pytest.approx(20.0)  # the window ended early (the file did): the middle
    assert vt.fallback_time(0.0, 0) == 0.0


@needs_ffmpeg
def test_no_frame_in_the_window_takes_ten_percent_of_the_length(tmp_path):
    # black for the whole window, red around 10% (20 s of 200), green in the middle (100 s)
    clip = make_clip(tmp_path / "long.mp4", [("black", 16), ("red", 14), ("green", 170)], size="64x36", rate=2)
    assert vt.analyse(clip)[0] is None
    png, how = vt.frame_of(clip, 0.0)  # the length unknown: read with ffprobe
    assert how == "fallback" and is_red(colour_of(png))
    short = make_clip(tmp_path / "short.mp4", [("black", 4)])
    png, how = vt.frame_of(short, 4.0)
    assert how == "fallback" and png  # all black: the middle frame, black or not


@needs_ffmpeg
def test_a_hung_ffmpeg_is_killed_at_the_timeout_and_on_app_stop(tmp_path, monkeypatch):
    fake = tmp_path / "ffmpeg"
    fake.write_text("#!/bin/sh\nexec sleep 60\n")
    fake.chmod(0o755)
    monkeypatch.setattr(vt, "ffmpeg_path", lambda: str(fake))
    monkeypatch.setattr(vt, "GRAB_TIMEOUT", 0.6)
    t0 = time.monotonic()
    assert vt.grab(tmp_path / "x.mp4", 0.0) is None
    assert time.monotonic() - t0 < 5
    monkeypatch.setattr(vt, "GRAB_TIMEOUT", 30.0)
    jobs._stop.set()
    try:
        t0 = time.monotonic()
        assert vt.analyse(tmp_path / "x.mp4") == (None, 0)
        assert time.monotonic() - t0 < 5
    finally:
        jobs._stop.clear()
    assert not vt._procs


# --- the job, covers and thumbnails -------------------------------------------------------------------------------

@needs_ffmpeg
def test_scan_queues_a_background_job_and_the_job_makes_cover_and_thumbnails(libs):  # noqa: F811
    _clear_queue()
    cid, path = _make(libs, "Frame Course")
    assert vt.folder(cid).exists() is False or not any(vt.folder(cid).iterdir())  # nothing grabbed by the scan
    queued = _queued()
    assert queued and all(jobs.lane_of(j.type) == "media" and j.priority == jobs.TIER_BACKGROUND for j in queued)
    admin = _admin()
    before = admin.get(f"/api/videos/{cid}").json()
    assert "-f" not in before["cover_url"].split("?v=")[1] and all(x["thumb_url"] is None for x in before["lessons"])
    assert before["thumbs"]["pending"] is True
    msg = _run([cid])
    assert msg == "Video thumbnails: 2 made, 0 failed (placeholder kept), 1 course(s)"
    d = admin.get(f"/api/videos/{cid}").json()
    assert "-f" in d["cover_url"] and d["thumbs"]["pending"] is False and d["cover_mode_default"] == "frame"
    cover = admin.get(d["cover_url"])
    assert cover.status_code == 200 and cover.headers["content-type"] == "image/webp"
    assert "immutable" in cover.headers["cache-control"]
    with Image.open(io.BytesIO(cover.content)) as img:
        assert img.size == vt.COVER_SIZE
    assert is_red(colour_of(cover.content))
    for x in d["lessons"]:
        res = admin.get(x["thumb_url"])
        assert res.status_code == 200 and "immutable" in res.headers["cache-control"]
        with Image.open(io.BytesIO(res.content)) as img:
            assert img.width == 160  # a small source keeps its size (never scaled up)
        assert is_red(colour_of(res.content))
    # a reader sees them in an enabled video library; nobody without a session
    reader = _reader()
    assert reader.get(d["lessons"][0]["thumb_url"]).status_code == 200
    assert reader.get(f"/api/videos/{cid}").json()["lessons"][0]["thumb_url"]
    from fastapi.testclient import TestClient

    from app.main import app

    assert TestClient(app).get(d["lessons"][0]["thumb_url"]).status_code == 401
    assert admin.get(f"/api/videos/{cid}/lessons/99/thumb").status_code == 404
    # the video files were only read
    assert sorted(p.name for p in path.rglob("*")) == ["01 - Start", "1 Lesson 1.mp4", "2 Lesson 2.mp4"]
    # a second run has nothing to do
    assert _run([cid]) == "Video thumbnails: 0 made, 0 failed (placeholder kept), 0 course(s)"


@needs_ffmpeg
def test_a_folder_picture_always_wins_lessons_still_get_thumbnails(libs):  # noqa: F811
    cid, _path = _make(libs, "Folder Pic Course", cover=True)
    _run([cid])
    admin = _admin()
    d = admin.get(f"/api/videos/{cid}").json()
    assert d["cover_source"] == "folder" and "-f" not in d["cover_url"]
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        assert videos.shown_cover(c) == videos.cover_file(cid) and vt.state(c)["cover"] is None
    assert all(x["thumb_url"] for x in d["lessons"])
    for mode in ("frame", "name"):
        admin.patch(f"/api/videos/{cid}", json={"cover_mode": mode}, headers=H)
        assert "-f" not in admin.get(f"/api/videos/{cid}").json()["cover_url"]


@needs_ffmpeg
def test_admin_default_course_override_and_lock_across_rescans(libs):  # noqa: F811
    cid, _path = _make(libs, "Mode Course")
    _run([cid])
    admin, reader = _admin(), _reader()
    assert reader.put("/api/admin/video-covers", json={"mode": "name"}, headers=H).status_code == 403
    assert admin.put("/api/admin/video-covers", json={"mode": "odd"}, headers=H).status_code == 400
    res = admin.put("/api/admin/video-covers", json={"mode": "name"}, headers=H)
    assert res.status_code == 200 and res.json()["mode"] == "name"
    assert admin.get("/api/admin/video-covers").json()["mode"] == "name"
    d = admin.get(f"/api/videos/{cid}").json()
    assert "-f" not in d["cover_url"] and all(x["thumb_url"] is None for x in d["lessons"])
    assert admin.get(f"/api/videos/{cid}/lessons/0/thumb").status_code == 404  # "name": no frame thumbnails
    # the course's own choice wins over the default, is locked and survives a forced rescan
    res = admin.patch(f"/api/videos/{cid}", json={"cover_mode": "frame"}, headers=H)
    assert res.status_code == 200 and res.json()["cover_mode"] == "frame" and "cover_mode" in res.json()["locked"]
    assert "-f" in res.json()["cover_url"] and all(x["thumb_url"] for x in res.json()["lessons"])
    with session_scope() as db:
        lib = _video_lib(db, libs)
        videos.scan_library(db, lib, force=True)
        db.commit()
        assert db.get(VideoCourse, cid).cover_mode == "frame"
    assert "-f" in admin.get(f"/api/videos/{cid}").json()["cover_url"]
    # "name" on the course under a "frame" default: the placeholder (today's cover)
    admin.put("/api/admin/video-covers", json={"mode": "frame"}, headers=H)
    d = admin.patch(f"/api/videos/{cid}", json={"cover_mode": "name"}, headers=H).json()
    assert "-f" not in d["cover_url"] and all(x["thumb_url"] is None for x in d["lessons"])
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        assert videos.shown_cover(c) == videos.cover_file(cid)
    assert admin.get(d["cover_url"]).content == videos.cover_file(cid).read_bytes()
    # back to "as in the settings": unlocked
    d = admin.patch(f"/api/videos/{cid}", json={"cover_mode": ""}, headers=H).json()
    assert d["cover_mode"] is None and "cover_mode" not in d["locked"] and "-f" in d["cover_url"]
    assert admin.patch(f"/api/videos/{cid}", json={"cover_mode": "bogus"}, headers=H).status_code == 400


@needs_ffmpeg
def test_a_changed_lesson_file_gets_a_new_thumbnail_and_the_old_one_goes(libs):  # noqa: F811
    cid, path = _make(libs, "Change Course")
    _run([cid])
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        first = vt.first_lesson(c)
        old_key = vt.lesson_key(first)
        old_cover = vt.cover_frame_file(cid, old_key)
    assert vt.lesson_file(cid, old_key).is_file() and old_cover.is_file()
    lesson = path / "01 - Start" / "1 Lesson 1.mp4"
    make_clip(lesson, [("green", 3)], size="128x72")
    os.utime(lesson, (time.time() - 3600, time.time() - 3600))  # out of the copy quiet period
    _clear_queue()
    with session_scope() as db:
        _scan(db, _video_lib(db, libs))
        c = db.get(VideoCourse, cid)
        new_key = vt.lesson_key(vt.first_lesson(c))
        assert new_key != old_key and vt.needs_work(c)
    assert not vt.lesson_file(cid, old_key).exists() and not old_cover.exists()
    assert _queued()
    _run([cid])
    assert vt.lesson_file(cid, new_key).is_file()
    assert is_green(colour_of(vt.cover_frame_file(cid, new_key).read_bytes()))


@needs_ffmpeg
def test_trash_removes_thumbnails_restore_makes_them_again(libs):  # noqa: F811
    cid, _path = _make(libs, "Trash Course", lessons=3)
    _run([cid])
    admin = _admin()
    d = admin.get(f"/api/videos/{cid}").json()
    gone = d["lessons"][2]
    with session_scope() as db:
        key = vt.lesson_key(next(x for x in db.get(VideoCourse, cid).lessons if x.idx == 2))
    assert vt.lesson_file(cid, key).is_file()
    res = admin.post(f"/api/videos/{cid}/lessons/2/trash", json={"key": gone["key"]}, headers=H)
    assert res.status_code == 200, res.text
    assert not vt.lesson_file(cid, key).exists()  # the trashed lesson's thumbnail went with it
    res = admin.post(f"/api/videos/{cid}/trash", headers=H)
    assert res.status_code == 200, res.text
    assert not vt.folder(cid).exists()
    from app.services import trash as trash_svc

    assert trash_svc.cover_file(res.json()["trash_id"]).is_file()  # the trash list shows the frame cover
    _clear_queue()
    with session_scope() as db:
        from app.models import TrashItem

        item = db.get(TrashItem, res.json()["trash_id"])
        videos.restore(db, item)
    assert _queued()
    _run([cid])
    assert "-f" in admin.get(f"/api/videos/{cid}").json()["cover_url"]


@needs_ffmpeg
def test_sweep_removes_folders_of_gone_courses(libs):  # noqa: F811
    stray = vt.folder(987654)
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "x.webp").write_bytes(b"x")
    with session_scope() as db:
        assert vt.sweep(db) >= 1
    assert not stray.exists()


@needs_ffmpeg
def test_a_broken_file_keeps_the_placeholder_and_is_not_tried_again(libs, monkeypatch, caplog):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = Path(lib.path) / "Thumb Trainer" / "Broken Course"
        (course / "01 - Start").mkdir(parents=True, exist_ok=True)
        (course / "01 - Start" / "1 Bad.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + os.urandom(4000))
        (course / "01 - Start" / "2 Bad.mkv").write_bytes(os.urandom(3000))
        for f in (course / "01 - Start").iterdir():
            os.utime(f, (time.time() - 3600, time.time() - 3600))
        _scan(db, lib)
        cid = _row(db, course).id
    with caplog.at_level("INFO", logger="app.services.video_thumbs"):
        msg = _run([cid])
    assert msg == "Video thumbnails: 0 made, 2 failed (placeholder kept), 1 course(s)"
    assert sum("not made" in r.getMessage() for r in caplog.records) == 2
    d = _admin().get(f"/api/videos/{cid}").json()
    assert "-f" not in d["cover_url"] and all(x["thumb_url"] is None for x in d["lessons"])
    assert _admin().get(d["cover_url"]).status_code == 200  # the placeholder
    calls = []
    monkeypatch.setattr(vt, "frame_of", lambda *a, **k: calls.append(a) or (None, "x"))
    with session_scope() as db:
        assert not vt.needs_work(db.get(VideoCourse, cid))
    assert _run([cid]).endswith("0 course(s)") and calls == []  # never tried again until the file changes
    monkeypatch.undo()
    # "Regenerate covers" tries again (the owner's tier)
    _clear_queue()
    res = _admin().post(f"/api/videos/{cid}/covers/regenerate", headers=H)
    assert res.status_code == 200
    with session_scope() as db:  # (a test client's start runs the lanes: the job may have run already)
        job = db.get(Job, res.json()["job_id"])
        assert job.type == vt.JOB and job.priority == jobs.TIER_OWNER and '"force": true' in job.params_json
    assert _run([cid], force=True).startswith("Video thumbnails: 0 made, 2 failed")


def test_missing_ffmpeg_queues_nothing_and_keeps_placeholders(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(vt, "ffmpeg_path", lambda: None)
    monkeypatch.setattr(vt, "_warned_missing", False)
    _clear_queue()
    assert vt.queue() is None
    assert not [j for j in _queued() if j.id > _mark]
    with session_scope() as db:
        assert vt.run(db, Ctx(), {}) == vt.FFMPEG_MISSING
    admin = _admin()
    assert admin.post("/api/admin/video-covers/regenerate", headers=H).status_code == 409
    assert admin.get("/api/admin/video-covers").json() == {"mode": "frame", "ffmpeg": False}


@needs_ffmpeg
def test_dump_video_courses_get_frames_too(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        course = Path(dump.path) / "Videos" / "Dump Frame Course"
        make_clip(course / "1 Intro.mp4", [("black", 1), ("red", 2)])
        os.utime(course / "1 Intro.mp4", (time.time() - 3600, time.time() - 3600))
        videos.scan_dump(db, dump)
        db.commit()
        cid = _row(db, course).id
        assert vt.needs_work(db.get(VideoCourse, cid))
    _run([cid])
    assert "-f" in _admin().get(f"/api/videos/{cid}").json()["cover_url"]


def test_the_job_is_background_work_on_the_media_lane(monkeypatch):
    # a media lane of the test's own: the session's lanes hold the jobs earlier tests queued (no worker runs)
    monkeypatch.setattr(jobs, "_media_queue", jobs.PriorityLane())
    assert jobs.lane_of(vt.JOB) == "media"
    assert jobs.tier_for(vt.JOB) == jobs.TIER_BACKGROUND and jobs.tier_for(vt.JOB, by_owner=True) == jobs.TIER_OWNER
    assert jobs.pausable(vt.JOB, jobs.TIER_BACKGROUND) and not jobs.pausable(vt.JOB, jobs.TIER_OWNER)
    assert not jobs.pausable("video_subtitles", jobs.TIER_OWNER)
    assert vt.JOB in jobs.AUTO_RESUME and vt.JOB not in jobs.FILE_CHANGING
    ctx = jobs.JobContext(999001, vt.JOB, jobs.TIER_BACKGROUND)
    assert not ctx.should_yield()
    jobs._media_queue.put(999002, jobs.TIER_OWNER)  # the owner's subtitle job waits: the thumbnails step aside
    try:
        assert ctx.should_yield()
        assert not jobs.JobContext(999003, "video_subtitles", jobs.TIER_OWNER).should_yield()
    finally:
        jobs._media_queue.get_nowait()
        jobs._live.pop(999001, None)
        jobs._live.pop(999003, None)


def test_scan_never_grabs_frames_itself():
    """The frames are only ever grabbed by the job: no ffmpeg call from the scan's code path."""
    src = (Path(videos.__file__)).read_text(encoding="utf-8")
    assert "frame_of" not in src and "ffmpeg" not in src.split('"""', 2)[2]
