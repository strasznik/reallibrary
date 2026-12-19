"""0.90 fixes of the video backend: the thumbnail job against accepts, trash and restore, audio-only lessons,
the media lane's order (subtitle jobs before "Regenerate covers" at any tier, per lesson), resumable "Regenerate
covers", subtitle jobs that meet an unwritable folder, the course page's cost, and smaller rules."""

import io
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import event, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Job, TrashItem, VideoCourse
from app.services import video_subtitles as vs
from app.services import video_thumbs as vt
from app.services import videos
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_video_subtitles import _make as _sub_course
from tests.test_video_subtitles import _run as _sub_run
from tests.test_video_subtitles import whisper  # noqa: F401 (fixture)
from tests.test_video_thumbs import Ctx, _make, _run, make_clip, needs_ffmpeg
from tests.test_videos import _admin, _row, _scan, _video_lib


@pytest.fixture(autouse=True)
def no_background_run(monkeypatch):
    monkeypatch.setitem(jobs.HANDLERS, vt.JOB, lambda ctx, params: "test: not run")
    jobs._stop.clear()  # an earlier test of the session may have left the app's stop event set
    jobs._stop_requests.clear()


@pytest.fixture(autouse=True)
def frame_default():
    with session_scope() as db:
        settings_store.set_setting(db, vt.SETTING, {"mode": vt.FRAME})
    yield


@pytest.fixture
def media_lane(monkeypatch):
    """A media lane of the test's own (the session's lanes hold every job earlier tests queued; no worker runs)."""
    lane = jobs.PriorityLane()
    monkeypatch.setattr(jobs, "_media_queue", lane)
    return lane


def _png(colour="red") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), colour).save(buf, "PNG")
    return buf.getvalue()


def _state(cid: int) -> dict:
    with session_scope() as db:
        return vt.state(db.get(VideoCourse, cid))


# --- an accept moving the course while the job reads it -------------------------------------------------------

@needs_ffmpeg
def test_a_course_moved_during_the_job_is_read_at_its_new_place_never_marked_failed(libs, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Moving Course")
    new = path.parent / "Moving Course (moved)"
    real = vt.frame_of
    calls = []

    def frame_of(p, duration=0.0):
        if not calls:  # the accept moves the folder and the row while ffmpeg starts on the old path
            shutil.move(str(path), str(new))
            with session_scope() as db:
                db.get(VideoCourse, cid).path = str(new)
        calls.append(p)
        return real(p, duration)

    monkeypatch.setattr(vt, "frame_of", frame_of)
    msg = _run([cid])
    assert msg == "Video thumbnails: 2 made, 0 failed (placeholder kept), 1 course(s)"
    st = _state(cid)
    assert sorted(st["lessons"].values()) == ["ok", "ok"] and st["cover"]
    assert str(calls[0]).startswith(str(path)) and str(calls[1]).startswith(str(new))


@needs_ffmpeg
def test_a_lesson_file_gone_during_the_job_is_not_marked_failed(libs, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Vanishing Course")
    gone = "ffmpeg could not read a frame of this file: No such file or directory"
    monkeypatch.setattr(vt, "frame_of", lambda p, duration=0.0: (None, gone))
    for f in path.rglob("*.mp4"):
        f.unlink()
    assert _run([cid]).startswith("Video thumbnails: 0 made, 0 failed")
    with session_scope() as db:
        assert vt.state(db.get(VideoCourse, cid))["lessons"] == {}  # tried again after the rescan
        assert vt.needs_work(db.get(VideoCourse, cid))


@needs_ffmpeg
def test_an_audio_only_lesson_is_failed_with_its_reason_and_marked_audio_only(libs, caplog):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = Path(lib.path) / "Thumb Trainer" / "Audio Lesson Course"
        make_clip(course / "01 - Start" / "1 Video.mp4", [("red", 2)])
        audio = course / "01 - Start" / "2 Audio only.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=d=2",
                        "-c:a", "aac", str(audio)], check=True, timeout=60)
        for f in (course / "01 - Start").iterdir():
            os.utime(f, (time.time() - 3600, time.time() - 3600))
        _scan(db, lib)
        cid = _row(db, course).id
    with caplog.at_level("INFO", logger="app.services.video_thumbs"):
        assert _run([cid]) == "Video thumbnails: 1 made, 1 failed (placeholder kept), 1 course(s)"
    st = _state(cid)
    assert sorted(st["reasons"].values()) == [vt.NO_VIDEO]
    assert any("not made: " in r.getMessage() and vt.NO_VIDEO in r.getMessage() for r in caplog.records)
    lessons = {x["name"]: x for x in _admin().get(f"/api/videos/{cid}").json()["lessons"]}
    assert lessons["2 Audio only.mp4"]["audio_only"] is True and lessons["1 Video.mp4"]["audio_only"] is False
    assert lessons["2 Audio only.mp4"]["thumb_url"] is None


def test_reasons_from_ffmpeg_output():
    assert vt.reason_of(vt.NO_VIDEO) == vt.NO_VIDEO
    assert vt.reason_of("ffmpeg could not read a frame of this file: no video stream") == vt.NO_VIDEO
    assert vt.reason_of("ffmpeg could not read a frame of this file: moov atom not found") == vt.UNREADABLE
    assert vt.reason_of("ffmpeg could not read a frame of this file: timed out") == vt.TIMED_OUT


# --- trash during the job, then a restore ----------------------------------------------------------------------

@needs_ffmpeg
def test_a_course_trashed_during_the_job_keeps_no_state_and_a_restore_makes_thumbnails_again(libs, monkeypatch):  # noqa: F811
    cid, _path = _make(libs, "Trashed Meanwhile")
    admin = _admin()
    calls = []
    trash = {}

    def frame_of(p, duration=0.0):
        calls.append(p)
        if len(calls) == 2:  # the last lesson: grabbed fine, then the owner trashes the course before the job saves
            res = admin.post(f"/api/videos/{cid}/trash", headers=H)
            assert res.status_code == 200, res.text
            trash["id"] = res.json()["trash_id"]
            return _png(), "first"
        return _png(), "first"

    monkeypatch.setattr(vt, "frame_of", frame_of)
    _run([cid])
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        assert c.trashed and c.thumbs_json is None
    assert not vt.folder(cid).exists()
    with session_scope() as db:
        videos.restore(db, db.get(TrashItem, trash["id"]))
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        assert vt.needs_work(c) and vt.cover_key(c) is None
    d = admin.get(f"/api/videos/{cid}").json()
    assert "-f" not in d["cover_url"] and all(x["thumb_url"] is None for x in d["lessons"])


@needs_ffmpeg
def test_restore_resets_a_state_written_back_after_the_trash(libs):  # noqa: F811
    cid, _path = _make(libs, "Stale State")
    _run([cid])
    admin = _admin()
    res = admin.post(f"/api/videos/{cid}/trash", headers=H)
    with session_scope() as db:  # an older job wrote its state back after the trash (as older builds did)
        c = db.get(VideoCourse, cid)
        c.thumbs_json = json.dumps({"lessons": {vt.lesson_key(x): "ok" for x in c.lessons},
                                    "cover": vt.lesson_key(vt.first_lesson(c))})
    with session_scope() as db:
        videos.restore(db, db.get(TrashItem, res.json()["trash_id"]))
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        assert vt.needs_work(c) and vt.state(c)["lessons"] == {}


@needs_ffmpeg
def test_a_frame_cover_address_without_its_file_is_not_cached(libs):  # noqa: F811
    cid, _path = _make(libs, "Lost Frame")
    _run([cid])
    admin = _admin()
    url = admin.get(f"/api/videos/{cid}").json()["cover_url"]
    shutil.rmtree(vt.folder(cid))
    res = admin.get(url)
    assert res.status_code == 200 and "immutable" not in res.headers["cache-control"]


# --- the media lane's order ------------------------------------------------------------------------------------

def test_thumbnails_step_aside_for_a_subtitle_job_at_any_tier(media_lane):
    owner_thumbs = jobs.JobContext(999101, vt.JOB, jobs.TIER_OWNER)
    try:
        assert not owner_thumbs.should_yield()
        jobs._put(vt.JOB, 999102, jobs.TIER_OWNER)  # another thumbnail request: no reason to step aside
        assert not owner_thumbs.should_yield()
        background = jobs.JobContext(999105, vt.JOB, jobs.TIER_BACKGROUND)
        assert background.should_yield()  # the owner's "Regenerate covers" goes before a background pass
        jobs._put("video_subtitles", 999103, jobs.TIER_OWNER)
        assert owner_thumbs.should_yield()
        assert not jobs.JobContext(999104, "video_subtitles", jobs.TIER_OWNER).should_yield()
    finally:
        for j in (999101, 999104, 999105):
            jobs._live.pop(j, None)


def _job_row(params: dict, tier=jobs.TIER_OWNER) -> int:
    with session_scope() as db:
        job = Job(type=vt.JOB, status="running", params_json=json.dumps(params, sort_keys=True), priority=tier)
        db.add(job)
        db.flush()
        return job.id


def test_regenerate_covers_steps_aside_per_lesson_and_resumes_without_resetting_again(libs, monkeypatch,  # noqa: F811
                                                                                     media_lane):
    cid, _path = _make(libs, "Long Regenerate", lessons=3) if shutil.which("ffmpeg") else pytest.skip("ffmpeg")
    calls = []

    def frame_of(p, duration=0.0):
        calls.append(p)
        if len(calls) == 1:  # the owner asks for subtitles while the first lesson is read
            jobs._put("video_subtitles", 999201, jobs.TIER_OWNER)
        return _png(), "first"

    monkeypatch.setattr(vt, "frame_of", frame_of)
    params = {"course_ids": [cid], "force": True}
    job_id = _job_row(params)
    ctx = jobs.JobContext(job_id, vt.JOB, jobs.TIER_OWNER)
    try:
        with session_scope() as db, pytest.raises(jobs.JobYielded) as exc:
            vt.run(db, ctx, params)
    finally:
        jobs._live.pop(job_id, None)
    assert len(calls) == 1 and exc.value.params[jobs.REST_IDS] == [cid] and exc.value.message == jobs.PAUSED
    with session_scope() as db:  # the reset is noted in the job's own row (a restart resumes from it)
        assert json.loads(db.get(Job, job_id).params_json)[vt.FORCED] == [cid]
    assert len([v for v in _state(cid)["lessons"].values() if v == "ok"]) == 1  # the first lesson's work was kept
    media_lane.get_nowait()  # the subtitle job ran
    resumed = params | exc.value.params
    ctx = jobs.JobContext(job_id, vt.JOB, jobs.TIER_OWNER)
    try:
        with session_scope() as db:
            vt.run(db, ctx, resumed)
    finally:
        jobs._live.pop(job_id, None)
    assert len(calls) == 3  # lessons 2 and 3 only: not reset again
    assert sorted(_state(cid)["lessons"].values()) == ["ok", "ok", "ok"]


def test_a_thumbnail_job_that_stepped_aside_waits_behind_the_subtitle_job(media_lane, monkeypatch):
    def yielding(ctx, params):
        raise jobs.JobYielded({jobs.REST_IDS: [1]}, jobs.PAUSED)

    monkeypatch.setitem(jobs.HANDLERS, vt.JOB, yielding)
    with session_scope() as db:
        thumbs = Job(type=vt.JOB, status="queued", params_json="{}", priority=jobs.TIER_OWNER)
        subs = Job(type="video_subtitles", status="queued", params_json='{"course_id": -1}', priority=jobs.TIER_OWNER)
        db.add_all([thumbs, subs])
        db.flush()
        thumbs_id, subs_id = thumbs.id, subs.id
    jobs._put("video_subtitles", subs_id, jobs.TIER_OWNER)
    jobs._run(thumbs_id)  # an older id at the same tier: it would be taken first again, for ever
    with session_scope() as db:
        row = db.get(Job, thumbs_id)
        assert row.status == "queued" and row.priority == jobs.TIER_OWNER  # still the owner's request
        row.status = db.get(Job, subs_id).status = "done"
    assert media_lane.get_nowait() == subs_id and media_lane.get_nowait() == thumbs_id


# --- subtitle jobs and an unwritable folder ------------------------------------------------------------------


def test_one_unwritable_chapter_folder_fails_its_lessons_only(libs, whisper):  # noqa: F811
    cid, path = _sub_course(libs, "Zro Course")
    locked = path / "02 - Deep Dive"
    locked.chmod(0o555)
    try:
        msg, ctx = _sub_run(cid)
    finally:
        locked.chmod(0o755)
    assert "2 made by Whisper" in msg and "3 failed" in msg, msg
    assert len(ctx.failed) == 3 and all("could not be written" in f["error"] for f in ctx.failed)
    assert not list(locked.glob(".rc-sub-*")) and not list(locked.glob("*.srt"))


def test_a_failed_record_commit_leaves_no_subtitle_file_behind(libs, whisper, monkeypatch):  # noqa: F811
    from sqlalchemy.exc import OperationalError

    cid, path = _sub_course(libs, "Zrec Course")

    def locked(db, write):
        raise OperationalError("COMMIT", {}, Exception("database is locked"))

    monkeypatch.setattr(jobs, "write_retrying", locked)
    msg, ctx = _sub_run(cid, lessons=[1])
    assert "1 failed" in msg and "could not be recorded" in ctx.failed[0]["error"]
    assert sorted(p.name for p in (path / "01 - Introduction").glob("2 *.srt")) == []
    with session_scope() as db:
        assert vs.records(db, cid) == {}


def test_an_app_stop_while_waiting_for_the_file_locks_steps_aside(libs, whisper, monkeypatch):  # noqa: F811
    import threading

    from app import locks

    cid, _path = _sub_course(libs, "Zwait Course")
    held = threading.Event()
    release = threading.Event()

    def hold():
        with locks.FILES_LOCK:
            held.set()
            release.wait(10)

    threading.Thread(target=hold, daemon=True).start()
    held.wait(5)
    threading.Timer(0.5, jobs._stop.set).start()
    try:
        with session_scope() as db, pytest.raises(jobs.JobYielded) as exc:
            c = db.get(VideoCourse, cid)
            rel = next(x.rel_path for x in c.lessons if x.idx == 1)
            vs.run(db, Ctx(), {"course_id": cid, "lessons": [rel], "overwrite": False})
    finally:
        jobs._stop.clear()
        release.set()
    assert exc.value.params[jobs.REST_IDS] == [rel] and exc.value.message == jobs.PAUSED_STOP


# --- the course page's and the course list's cost --------------------------------------------------------------

def test_the_course_page_tells_app_made_subtitles_by_stat_not_by_reading_them(libs, whisper, monkeypatch):  # noqa: F811
    cid, _path = _sub_course(libs, "Zcost Course")
    _sub_run(cid)
    with session_scope() as db:
        assert all(r.mtime_ns for r in vs.records(db, cid).values())
    reads = []
    monkeypatch.setattr(vs, "_sha1", lambda path: reads.append(path) or "x")
    d = _admin().get(f"/api/videos/{cid}").json()
    assert reads == []
    assert sum(1 for x in d["lessons"] for s in x["subtitles"] if s["generated"]) == 5
    # an older record without the mtime: the SHA-1 as before, and a job notes the mtime
    with session_scope() as db:
        for r in vs.records(db, cid).values():
            r.mtime_ns = None
    monkeypatch.undo()
    d = _admin().get(f"/api/videos/{cid}").json()
    assert sum(1 for x in d["lessons"] for s in x["subtitles"] if s["generated"]) == 5
    with session_scope() as db:
        assert all(r.mtime_ns is None for r in vs.records(db, cid).values())  # a page view writes nothing
    _sub_run(cid)
    with session_scope() as db:
        assert all(r.mtime_ns for r in vs.records(db, cid).values())
    # an edit of the file (same size, new date) is the owner's file now
    srt = next(iter(_path.rglob("2 Lesson 2.*.srt")))
    os.utime(srt, (time.time() - 50, time.time() - 50))
    d = _admin().get(f"/api/videos/{cid}").json()
    assert sum(1 for x in d["lessons"] for s in x["subtitles"] if s["generated"]) == 4


def _count_sql(fn) -> list[str]:
    from app.db import get_engine

    seen = []

    def note(_conn, _cursor, statement, *_a, **_k):
        # only the request's own queries: the test client runs the sync endpoint in AnyIO's worker threads, while
        # job workers or watchers left by earlier tests may query the same engine meanwhile
        if not threading.current_thread().name.startswith("AnyIO worker thread"):
            return
        if "auth_sessions" not in statement and "UPDATE users" not in statement:  # a session's "last seen" touch
            seen.append(statement)

    event.listen(get_engine(), "before_cursor_execute", note)
    try:
        fn()
    finally:
        event.remove(get_engine(), "before_cursor_execute", note)
    return seen


def test_the_course_list_costs_the_same_number_of_queries_for_more_courses(libs):  # noqa: F811
    from tests.test_videos import _course

    admin = _admin()
    with session_scope() as db:
        settings_store.set_setting(db, vt.SETTING, None)  # no stored setting: a read per course before 0.90
        lib = _video_lib(db, libs)
        for n in range(2):
            _course(Path(lib.path), "Zsql Trainer", f"Zsql Course {n}")
        _scan(db, lib)
        ids = [c.id for c in db.scalars(select(VideoCourse).where(VideoCourse.author == "Zsql Trainer"))]
    for cid in ids:  # progress on every course: the progress summary needs the lessons
        assert admin.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "position": 5}, headers=H).status_code == 200
    few = _count_sql(lambda: admin.get("/api/videos?q=Zsql"))
    with session_scope() as db:
        lib = _video_lib(db, libs)
        for n in range(2, 8):
            _course(Path(lib.path), "Zsql Trainer", f"Zsql Course {n}")
        _scan(db, lib)
        more = [c.id for c in db.scalars(select(VideoCourse).where(VideoCourse.author == "Zsql Trainer"))]
    for cid in set(more) - set(ids):
        admin.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "position": 5}, headers=H)
    res = admin.get("/api/videos?q=Zsql")
    assert res.json()["total"] == 8
    many = _count_sql(lambda: admin.get("/api/videos?q=Zsql"))
    with session_scope() as db:  # out of the lists of later tests (a page holds 60)
        for c in db.scalars(select(VideoCourse).where(VideoCourse.author == "Zsql Trainer")):
            c.missing = True
    assert len(many) == len(few), [x for x in many if x not in few] or many


@needs_ffmpeg
def test_a_renamed_course_gets_its_placeholder_drawn_again_under_a_new_address(libs):  # noqa: F811
    cid, _path = _make(libs, "Placeholder Course")
    admin = _admin()
    admin.patch(f"/api/videos/{cid}", json={"cover_mode": "name"}, headers=H)
    before = admin.get(f"/api/videos/{cid}").json()["cover_url"]
    old = videos.cover_file(cid).read_bytes()
    d = admin.patch(f"/api/videos/{cid}", json={"title": "A Different Title"}, headers=H).json()
    assert d["cover_url"] != before and videos.cover_file(cid).read_bytes() != old


# --- smaller rules ----------------------------------------------------------------------------------------------

def test_extract_mode_counts_a_stream_that_cannot_be_converted_as_failed(libs, whisper, monkeypatch):  # noqa: F811
    cid, _path = _sub_course(libs, "Zconv Course")
    monkeypatch.setattr(vs, "ffprobe_path", lambda: "/usr/bin/ffprobe")
    monkeypatch.setattr(vs, "probe_subs", lambda video: [{"index": 2, "codec": "mov_text", "lang": "en", "title": ""}])
    monkeypatch.setattr(vs, "extract_streams", lambda video, texts, forced: [])
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        rel = next(x.rel_path for x in c.lessons if x.idx == 1)
        ctx = Ctx()
        ctx.failed = []
        ctx.fail_item = lambda item, error: ctx.failed.append((item, error))
        msg = vs.run(db, ctx, {"course_id": cid, "lessons": [rel], "mode": "extract", "language": "en"})
    assert "1 failed" in msg and ctx.failed == [(rel, vs.NOT_CONVERTED)]


def test_category_counts_leave_out_dump_and_missing_courses(libs):  # noqa: F811
    from app.services import video_categories as cats
    from tests.test_videos import _course, _dump

    with session_scope() as db:
        lib = _video_lib(db, libs)
        here = _course(Path(lib.path), "Zcat Trainer", "Zcat Shown")
        gone = _course(Path(lib.path), "Zcat Trainer", "Zcat Missing")
        dump = _course(Path(_dump(db).path) / "Videos", "Zcat Trainer", "Zcat Dump")
        _scan(db, lib)
        videos.scan_dump(db, _dump(db))
        db.commit()
        for p in (here, gone, dump.parent):  # a Dump/Videos top folder is one course
            _row(db, p).category = "Zcatcount"
        _row(db, gone).missing = True
        settings_store.set_setting(db, cats.SETTING, ["Zcatcount"])
    with session_scope() as db:
        row = next(x for x in cats.listing(db)["categories"] if x["name"] == "Zcatcount")
    assert row["courses"] == 1


def test_a_retry_of_a_crashed_overwrite_job_skips_the_lessons_it_finished(libs, whisper):  # noqa: F811
    from datetime import timedelta

    from app.models import utcnow
    from app.services import retry

    cid, _path = _sub_course(libs, "Zredo Course")
    started = utcnow() - timedelta(seconds=5)
    _sub_run(cid, lessons=[1, 2])  # these finished before the crash
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        done = {x.rel_path for x in c.lessons if x.idx in (1, 2)}
        job = Job(type=vs.JOB, status="interrupted", started_at=started,
                  params_json=json.dumps({"course_id": cid, "lessons": None, "overwrite": True}))
        db.add(job)
        db.flush()
        out = retry.preflight(db, job)
        assert out["retryable"] and not done & set(out["params"]["lessons"])
        assert len(out["params"]["lessons"]) == len(c.lessons) - 2
        db.rollback()


def test_a_youtube_rerun_asks_youtube_only_about_lessons_without_the_language(libs, monkeypatch):  # noqa: F811
    from app.services import video_youtube as yt

    cid, _path = _sub_course(libs, "Zyt Course")
    monkeypatch.setattr(yt, "available", lambda: True)
    asked = []
    monkeypatch.setattr(yt, "fetch_info", lambda vid, **kw: asked.append(vid) or (_ for _ in ()).throw(
        yt.YoutubeError(yt.UNAVAILABLE, "failed")))
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        for x in c.lessons:
            yt.remember(db, c, x.rel_path, "abcdefghijk")
        db.commit()
        # lesson 1 has "1 Lesson 1.pl.srt": asked about the other five only
        yt.run(db, Ctx(), {"course_id": cid, "lessons": None, "language": "pl", "overwrite": False})
    assert len(asked) == 5


def test_youtube_track_keys_that_are_no_language_codes_are_ignored():
    from app.services import video_youtube as yt

    table = {"en": [{}], "pt-BR": [{}], "en-orig": [{}], "zh-Hans": [{}], "../../x": [{}], "live_chat": [{}],
             "en/../a": [{}], "e": [{}]}
    assert sorted(yt._tracks(table)) == ["en", "en-orig", "pt-BR", "zh-Hans"]
    picks, _why = yt.pick_tracks({"subtitles": {"en": [{}], "a b": [{}], "en-GB": [{}]}}, yt.ALL)
    assert sorted(p.label for p in picks) == ["en", "en-GB"]


def test_accept_or_trash_during_a_subtitle_job_says_so(libs, monkeypatch):  # noqa: F811
    from app.services import scanner

    cid, path = _sub_course(libs, "Zbusy Course")
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    (path / "01 - Introduction" / "2 Lesson 2.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    with session_scope() as db:
        job = Job(type=vs.JOB, status="running", params_json=json.dumps({"course_id": cid}))
        db.add(job)
    try:
        res = _admin().post(f"/api/videos/{cid}/trash", headers=H)
        assert res.status_code == 409 and res.json()["detail"] == videos.SUBTITLES_BEING_MADE
    finally:
        with session_scope() as db:
            db.get(Job, job.id).status = "done"
    res = _admin().post(f"/api/videos/{cid}/trash", headers=H)
    assert res.status_code == 409 and "still being copied" in res.json()["detail"]


def test_stale_working_files_go_on_a_scan_and_a_job_start_fresh_ones_stay(libs, whisper):  # noqa: F811
    cid, path = _sub_course(libs, "Zstale Course")
    folder = path / "02 - Deep Dive"
    old, new = folder / ".rc-sub-0123456789ab.srt", folder / ".rc-sub-ba9876543210.srt"
    for p in (old, new):
        p.write_text("x")
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    with session_scope() as db:
        _scan(db, _video_lib(db, libs))
        videos.refresh(db, db.get(VideoCourse, cid))
    assert not old.exists() and new.exists()
    os.utime(new, (time.time() - 7200, time.time() - 7200))
    with session_scope() as db:
        assert vs.clear_stale_temps(db.get(VideoCourse, cid)) == 1
    assert not new.exists()


@needs_ffmpeg
def test_kill_all_is_gone_and_unread_frames_keep_ffmpegs_reason(tmp_path):
    assert not hasattr(vt, "kill_all")
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"\x00\x00\x00\x18ftypisom" + os.urandom(4000))
    png, how = vt.frame_of(bad, 10.0)
    assert png is None and how.startswith("ffmpeg could not read a frame of this file: ") and len(how) > 50
    assert vt.reason_of(how) == vt.UNREADABLE


# --- "Stop" on media-lane jobs --------------------------------------------------------------------------------------

def _row_job(job_type: str, status: str, params: dict) -> int:
    with session_scope() as db:
        job = Job(type=job_type, status=status, params_json=json.dumps(params, sort_keys=True),
                  priority=jobs.TIER_OWNER)
        db.add(job)
        db.flush()
        return job.id


def _status(job_id: int) -> tuple[str, str | None]:
    with session_scope() as db:
        job = db.get(Job, job_id)
        return job.status, job.message


def test_stop_route_rules(libs):  # noqa: F811
    from tests.test_videos import _reader

    queued = _row_job(vs.JOB, "queued", {"course_id": -5})
    admin = _admin()
    assert _reader().post(f"/api/jobs/{queued}/stop", headers=H).status_code == 403
    assert admin.post(f"/api/jobs/{queued}/stop").status_code == 403  # CSRF: the app's own header is required
    res = admin.post(f"/api/jobs/{queued}/stop", headers=H)
    assert res.status_code == 200 and res.json()["status"] == jobs.STOPPED
    assert _status(queued) == (jobs.STOPPED, jobs.STOPPED_BY_OWNER)
    assert admin.post(f"/api/jobs/{queued}/stop", headers=H).status_code == 409  # over already
    other = _row_job("scan", "queued", {})
    try:
        assert admin.post(f"/api/jobs/{other}/stop", headers=H).status_code == 400
    finally:
        with session_scope() as db:
            db.get(Job, other).status = "done"
    assert admin.post("/api/jobs/99999999/stop", headers=H).status_code == 404
    listed = next(j for j in admin.get("/api/jobs").json() if j["id"] == queued)
    assert listed["status"] == "stopped" and listed["stoppable"] is False


def test_a_running_whisper_job_stops_at_once_keeps_its_files_and_ends_stopped(libs, whisper, monkeypatch):  # noqa: F811
    import threading

    import httpx

    cid, path = _sub_course(libs, "Zstopw Course")
    started = threading.Event()
    calls = []

    def slow(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json={"language": "en", "duration": 30.0, "text": "First",
                                             "segments": [{"start": 0, "end": 2, "text": "First"}]})
        started.set()
        time.sleep(4)
        return httpx.Response(200, json={"language": "en", "segments": [], "text": ""})

    monkeypatch.setattr(vs, "_transport", httpx.MockTransport(slow))
    job_id = _row_job(vs.JOB, "queued", {"course_id": cid, "lessons": None, "overwrite": False})
    runner = threading.Thread(target=jobs._run, args=(job_id,), daemon=True)
    runner.start()
    assert started.wait(30)
    t0 = time.monotonic()
    assert jobs.request_stop(job_id) == "stopping"
    assert _status(job_id) == ("running", jobs.STOP_REQUESTED)
    # The stop is immediate: the runner may already have ended the job here, then nothing is active.
    active = _admin().get(f"/api/videos/{cid}/subtitles/job").json()["active"]
    assert active is None or active["stop_requested"] is True
    runner.join(30)
    assert time.monotonic() - t0 < 3  # no wait for the request to end
    status, message = _status(job_id)
    assert status == jobs.STOPPED and message.startswith("Stopped by you (Subtitles: 0 extracted from the files, 1 made")
    assert len(list(path.rglob("*.en.srt"))) == 1 and not jobs.stop_pending(job_id)
    assert list(vs.audio_dir().glob("*.ogg")) == []


def test_the_course_job_shows_a_requested_stop(libs, whisper):  # noqa: F811
    """The course page's "stopping" state, on a running row no runner works on (so it cannot end meanwhile)."""
    cid, _path = _sub_course(libs, "Zstopr Course")
    job_id = _row_job(vs.JOB, "running", {"course_id": cid, "lessons": None, "overwrite": False})
    try:
        assert jobs.request_stop(job_id) == "stopping"
        active = _admin().get(f"/api/videos/{cid}/subtitles/job").json()["active"]
        assert active["id"] == job_id and active["stop_requested"] is True
    finally:
        with jobs._stop_lock:
            jobs._stop_requests.discard(job_id)
        with session_scope() as db:
            db.get(Job, job_id).status = "done"


def test_a_running_thumbnail_job_stops_between_lessons_and_keeps_what_it_made(libs, monkeypatch, media_lane):  # noqa: F811
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg")
    cid, _path = _make(libs, "Zstopt Course", lessons=3)
    params = {"course_ids": [cid]}
    job_id = _row_job(vt.JOB, "running", params)
    calls = []

    def frame_of(p, duration=0.0):
        calls.append(p)
        jobs.request_stop(job_id)
        return _png(), "first"

    monkeypatch.setattr(vt, "frame_of", frame_of)
    ctx = jobs.JobContext(job_id, vt.JOB, jobs.TIER_OWNER)
    try:
        with session_scope() as db, pytest.raises(jobs.JobStopped) as exc:
            vt.run(db, ctx, params)
    finally:
        jobs._live.pop(job_id, None)
        jobs._stop_requests.discard(job_id)
        with session_scope() as db:
            db.get(Job, job_id).status = "done"
    assert len(calls) == 1 and str(exc.value).startswith("Stopped by you (Video thumbnails: 1 made")
    assert list(_state(cid)["lessons"].values()) == ["ok"]
    assert vt._job_id is None


def test_a_stop_asked_before_a_restart_is_not_resumed(libs):  # noqa: F811
    job_id = _row_job(vt.JOB, "running", {"course_ids": [-7]})
    with session_scope() as db:
        db.get(Job, job_id).message = jobs.STOP_REQUESTED
    jobs._recover()
    assert _status(job_id) == (jobs.STOPPED, jobs.STOPPED_BY_OWNER)
    with session_scope() as db:
        assert not db.scalars(select(Job).where(Job.retry_of == job_id)).all()


def test_a_youtube_job_stopped_during_a_ytdlp_run_ends_stopped(libs, monkeypatch):  # noqa: F811
    from app.services import video_youtube as yt

    cid, _path = _sub_course(libs, "Zstopy Course")
    monkeypatch.setattr(yt, "available", lambda: True)
    params = {"course_id": cid, "lessons": None, "language": "en", "overwrite": False}
    job_id = _row_job(yt.JOB, "running", params)

    def fetch(vid, should_stop=None, **kw):
        jobs.request_stop(job_id)
        assert should_stop()  # yt-dlp's run is killed by its stop check
        raise yt.Stopped()

    monkeypatch.setattr(yt, "fetch_info", fetch)
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        for x in c.lessons:
            yt.remember(db, c, x.rel_path, "abcdefghijk")
        db.commit()
    ctx = jobs.JobContext(job_id, yt.JOB, jobs.TIER_OWNER)
    try:
        with session_scope() as db, pytest.raises(jobs.JobStopped) as exc:
            yt.run(db, ctx, params)
    finally:
        jobs._live.pop(job_id, None)
        jobs._stop_requests.discard(job_id)
        with session_scope() as db:
            db.get(Job, job_id).status = "done"
    assert str(exc.value).startswith("Stopped by you (YouTube subtitles:")


# --- "Use the best available source" --------------------------------------------------------------------------------

def _best_setup(libs, monkeypatch, title):  # noqa: F811
    from app.services import video_youtube as yt

    cid, _path = _sub_course(libs, title)
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        by_idx = {x.idx: x.rel_path for x in c.lessons}
        yt.remember(db, c, by_idx[1], "abcdefghijk")  # lesson 1: the owner confirmed its YouTube video
        db.commit()
    embedded_file = Path(by_idx[0]).name
    monkeypatch.setattr(vs, "ffprobe_path", lambda: "/usr/bin/ffprobe")
    monkeypatch.setattr(vs, "probe_subs", lambda video: [{"index": 2, "codec": "subrip", "lang": "en", "title": ""}]
                        if video.name == embedded_file else [])
    from_file = "1\n00:00:01,000 --> 00:00:02,000\nFrom the file\n"
    monkeypatch.setattr(vs, "extract_streams", lambda video, texts, forced: [("en", from_file)])
    monkeypatch.setattr(yt, "available", lambda: True)
    asked = []

    def info(vid, **kw):
        asked.append(vid)
        return {"id": vid, "subtitles": {"en": [{"ext": "vtt"}]}, "automatic_captions": {}}

    monkeypatch.setattr(yt, "fetch_info", info)
    monkeypatch.setattr(yt, "download", lambda info, picks, **kw: {p.key: "1\n00:00:01,000 --> 00:00:02,000\nFrom YT\n"
                                                                   for p in picks})
    return cid, by_idx, asked


def test_best_source_takes_the_file_then_youtube_then_whisper(libs, whisper, monkeypatch):  # noqa: F811
    cid, by_idx, asked = _best_setup(libs, monkeypatch, "Zbest Course")
    ctx = Ctx()
    with session_scope() as db:
        msg = vs.run(db, ctx, {"course_id": cid, "lessons": [by_idx[0], by_idx[1], by_idx[2]], "mode": "best",
                               "language": "en", "overwrite": False})
    assert msg.startswith("Subtitles: 1 extracted from the files, 1 made by Whisper") and \
        msg.endswith("; 1 from YouTube (the author's subtitles)"), msg
    assert asked == ["abcdefghijk"]  # YouTube only for the lesson with a confirmed video and no subtitles in the file
    assert len(whisper.extracted) == 1  # Whisper for the third lesson only
    with session_scope() as db:
        recs = vs.records(db, cid)
        assert sorted(r.source for r in recs.values()) == ["embedded", "whisper", "youtube"]


def test_best_source_without_whisper_does_the_cheap_lessons_and_fails_the_rest(libs, whisper, monkeypatch):  # noqa: F811
    cid, by_idx, _asked = _best_setup(libs, monkeypatch, "Zbest2 Course")
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))  # Whisper not set up
    admin = _admin()
    res = admin.post(f"/api/videos/{cid}/subtitles/generate", json={"mode": "auto", "language": "en"}, headers=H)
    assert res.status_code == 400  # Whisper's own mode still needs it
    ctx = Ctx()
    ctx.failed = []
    ctx.fail_item = lambda item, error: ctx.failed.append((item, error))
    with session_scope() as db:
        msg = vs.run(db, ctx, {"course_id": cid, "lessons": [by_idx[0], by_idx[1], by_idx[2]], "mode": "best",
                               "language": "en", "overwrite": False})
    assert "1 extracted" in msg and "1 failed" in msg and "1 from YouTube" in msg
    assert ctx.failed == [(by_idx[2], vs.NOT_SET_UP)]
    assert whisper.extracted == []


def test_best_source_is_a_mode_of_the_generate_route(libs, whisper, monkeypatch):  # noqa: F811
    cid, _path = _sub_course(libs, "Zbest3 Course")
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params, **kw: params.setdefault("_queued", 1) and 4242)
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))
    admin = _admin()
    res = admin.post(f"/api/videos/{cid}/subtitles/generate", json={"mode": "best", "language": "auto"}, headers=H)
    assert res.status_code == 200, res.text
    assert admin.post(f"/api/videos/{cid}/subtitles/generate", json={"mode": "cheap"}, headers=H).status_code == 400
