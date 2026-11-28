"""Video subtitles from a LOCAL Whisper server: the local-only address rule, the API key never sent
back, "Test connection", per-lesson and whole-course jobs, skip / overwrite rules (an owner's subtitle file is never
replaced, a generated file the owner edited counts as the owner's), file names with the detected or the forced
language, the temporary audio deleted, SRT and ZIP downloads, permissions, Dump courses (the SRT moves with the course
on accept), the media lane, stepping aside on an application stop, the retry preflight; categories: "+ New category"
and the AI's new category added only when the owner saves. The Whisper HTTP API is an httpx.MockTransport; ffmpeg is
replaced by a stub except in one test that makes a real tiny video with sound. Made-up names only."""

import io
import json
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Job, VideoCourse, VideoSubtitleFile
from app.services import retry, video_categories, video_subtitles as vs, video_youtube as yt, videos
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin, _course, _dump, _reader, _row, _scan, _video_lib, videofiles

REAL_PROBE = vs.probe_subs

PRIVATE = {"whisper": ["192.168.1.61"], "gpu-box.local": ["10.0.0.7"], "evil": ["8.8.8.8"],
           "mixed.local": ["192.168.1.36", "1.1.1.1"]}


def fake_resolve(host):
    if host not in PRIVATE:
        raise OSError("no such name")
    return PRIVATE[host]


class Ctx:
    """A stand-in job context (jobs.yield_point never steps aside for it)."""

    job_id = 4242

    def __init__(self):
        self.failed, self.messages = [], []

    def update(self, progress=None, total=None, message=None):
        if message:
            self.messages.append(message)

    def fail_item(self, item_id, error):
        self.failed.append({"id": item_id, "error": error})

    def tally(self, **counts):
        return counts


class Stub:
    """The Whisper server: records each request, answers verbose_json (language, segments)."""

    def __init__(self, language="en", text=("Hello from the lesson", "Second line"), status=200):
        self.language, self.text, self.status, self.calls = language, text, status, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        self.calls.append({"url": str(request.url), "method": request.method, "body": body,
                           "auth": request.headers.get("authorization")})
        if request.url.path == "/health":
            return httpx.Response(200, json={"ok": True, "model": "small", "loaded": True})
        if self.status != 200:
            return httpx.Response(self.status, text="boom")
        forced = b'name="language"' in body
        lang = body.split(b'name="language"\r\n\r\n', 1)[1].split(b"\r\n", 1)[0].decode() if forced else self.language
        segs = [{"start": 0.5 + 3 * i, "end": 2.5 + 3 * i, "text": f" {t} "} for i, t in enumerate(self.text)]
        return httpx.Response(200, json={"language": lang, "duration": 30.0, "segments": segs,
                                         "text": " ".join(self.text)})


@pytest.fixture
def whisper(monkeypatch):
    """Whisper set up at a private address, a mocked server, ffmpeg replaced by a stub that writes a small file."""
    stub = Stub()
    monkeypatch.setattr(vs, "_transport", httpx.MockTransport(stub))
    monkeypatch.setattr(vs, "_resolve", fake_resolve)
    monkeypatch.setattr(vs, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    extracted = []

    def fake_extract(video, out, duration=0.0):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"OggS fake audio of " + video.name.encode())
        extracted.append(out)

    monkeypatch.setattr(vs, "extract_audio", fake_extract)
    stub.extracted = extracted
    monkeypatch.setattr(vs, "probe_subs", lambda video: [])  # no subtitle streams (the real ones: tests below)
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, {"url": "http://192.168.1.61:8000", "model": "small",
                                                     "api_key": "", "language": ""})
    yield stub
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))


def _make(libs, title: str) -> tuple[int, Path]:  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        path = _course(Path(lib.path), "Zsub Trainer", title)
        _scan(db, lib)
        return _row(db, path).id, path


def _run(cid: int, lessons=None, overwrite=False) -> tuple[str, Ctx]:
    ctx = Ctx()
    with session_scope() as db:
        rels = None
        if lessons is not None:
            c = db.get(VideoCourse, cid)
            rels = [x.rel_path for x in c.lessons if x.idx in lessons]
        msg = vs.run(db, ctx, {"course_id": cid, "lessons": rels, "overwrite": overwrite})
    return msg, ctx


def _subs(cid: int, idx: int) -> list[dict]:
    d = _admin().get(f"/api/videos/{cid}").json()
    return next(x for x in d["lessons"] if x["idx"] == idx)["subtitles"]


# --- the local-only rule ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://192.168.1.61:8000", "http://10.1.2.3:8000/", "https://172.20.0.5", "http://127.0.0.1:8000",
    "http://169.254.10.10:9000", "http://[::1]:8000", "http://[fe80::1]:8000", "http://[fd00::5]:8000",
    "http://whisper:8000", "http://gpu-box.local:8000", "http://192.168.1.2:8000/whisper",
])
def test_private_addresses_are_allowed(url):
    assert vs.check_url(url, resolve=fake_resolve) == url.rstrip("/")


@pytest.mark.parametrize("url", [
    "http://8.8.8.8:8000", "https://api.openai.com", "http://whisper.example.com:8000", "http://evil:8000",
    "http://mixed.local:8000", "http://100.64.0.1:8000", "http://[2001:db8::1]:8000", "http://[::ffff:8.8.8.8]:80",
    "http://172.32.0.1:8000", "http://11.0.0.1",
])
def test_public_addresses_are_refused(url):
    with pytest.raises(ValueError) as exc:
        vs.check_url(url, resolve=fake_resolve)
    assert str(exc.value) == vs.LOCAL_ONLY


@pytest.mark.parametrize("url", ["ftp://192.168.1.2", "http://user:pw@192.168.1.2:8000", "192.168.1.2:8000",
                                 "http://192.168.1.2:99999", "http://192.168.1.2/?x=1", "http://"])
def test_malformed_addresses_are_refused(url):
    with pytest.raises(ValueError) as exc:
        vs.check_url(url, resolve=fake_resolve)
    assert str(exc.value) == vs.BAD_URL


def test_a_name_that_does_not_resolve_is_refused():
    with pytest.raises(ValueError, match="does not resolve"):
        vs.check_url("http://nowhere:8000", resolve=fake_resolve)


# --- settings ---------------------------------------------------------------------------------------------------------

def test_settings_never_send_the_key_back_and_refuse_a_public_server(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(vs, "_resolve", fake_resolve)
    admin, reader = _admin(), _reader()
    assert reader.get("/api/admin/whisper").status_code == 403
    assert reader.put("/api/admin/whisper", json={"url": "http://192.168.1.2:8000"}, headers=H).status_code == 403
    bad = admin.put("/api/admin/whisper", json={"url": "https://api.openai.com"}, headers=H)
    assert bad.status_code == 400 and bad.json()["detail"] == vs.LOCAL_ONLY
    key = "sk-secret-whisper-key-9876"
    res = admin.put("/api/admin/whisper", json={"url": "http://192.168.1.61:8000/", "model": "medium",
                                                "api_key": key, "language": "PL"}, headers=H)
    assert res.status_code == 200, res.text
    out = res.json()
    assert out == {**out, "url": "http://192.168.1.61:8000", "model": "medium", "language": "pl",
                   "api_key_set": True, "api_key_hint": "…9876", "configured": True}
    assert key not in res.text and key not in admin.get("/api/admin/whisper").text
    assert key not in admin.get("/api/admin/settings").text  # never in the generic settings either
    # an empty key keeps it, clear_api_key removes it
    admin.put("/api/admin/whisper", json={"api_key": "", "model": "small"}, headers=H)
    with session_scope() as db:
        assert vs.settings(db)["api_key"] == key and vs.settings(db)["model"] == "small"
    assert admin.put("/api/admin/whisper", json={"clear_api_key": True}, headers=H).json()["api_key_set"] is False
    assert admin.put("/api/admin/whisper", json={"language": "Polish!"}, headers=H).status_code == 400
    assert admin.put("/api/admin/whisper", json={"model": "small; rm -rf"}, headers=H).status_code == 400
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))


def test_test_connection_calls_health_with_the_key(libs, whisper):  # noqa: F811
    admin = _admin()
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, vs.settings(db) | {"api_key": "k-123456789"})
    res = admin.post("/api/admin/whisper/test", json={}, headers=H)
    assert res.status_code == 200 and res.json() == {"ok": True, "model": "small", "loaded": True}
    assert whisper.calls[-1]["url"] == "http://192.168.1.61:8000/health"
    assert whisper.calls[-1]["auth"] == "Bearer k-123456789"
    # an address typed but not saved: the same rule
    bad = admin.post("/api/admin/whisper/test", json={"url": "http://8.8.8.8:8000"}, headers=H)
    assert bad.status_code == 400 and bad.json()["detail"] == vs.LOCAL_ONLY
    assert _reader().post("/api/admin/whisper/test", json={}, headers=H).status_code == 403


def test_test_connection_says_when_the_server_is_down(libs, whisper, monkeypatch):  # noqa: F811
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(vs, "_transport", httpx.MockTransport(refuse))
    res = _admin().post("/api/admin/whisper/test", json={}, headers=H)
    assert res.status_code == 400 and res.json()["detail"] == "Whisper is not reachable: ConnectError"


# --- the job ----------------------------------------------------------------------------------------------------------

def test_one_lesson_gets_subtitles_in_the_detected_language(libs, whisper):  # noqa: F811
    cid, path = _make(libs, "Zone Lesson")
    msg, ctx = _run(cid, lessons=[1])
    assert msg == "Subtitles: 0 extracted from the files, 1 made by Whisper, 0 skipped (they have subtitles), 0 kept (your own files), 0 without speech, 0 failed"
    srt = path / "01 - Introduction" / "2 Lesson 2.en.srt"
    assert srt.is_file()
    text = srt.read_text(encoding="utf-8")
    assert text.startswith("1\n00:00:00,500 --> 00:00:02,500\nHello from the lesson\n") and "Second line" in text
    # the request: verbose_json, the model, no language (detected), the audio file
    call = whisper.calls[-1]
    assert call["url"] == "http://192.168.1.61:8000/v1/audio/transcriptions" and call["auth"] is None
    assert b'name="response_format"\r\n\r\nverbose_json' in call["body"] and b'name="model"\r\n\r\nsmall' in call["body"]
    assert b'name="language"' not in call["body"] and b"OggS fake audio of 2 Lesson 2.mp4" in call["body"]
    # the temporary audio is gone, nothing else was written next to the video
    assert whisper.extracted and not any(p.exists() for p in whisper.extracted)
    assert list(vs.audio_dir().glob("*.ogg")) == []
    assert sorted(p.name for p in (path / "01 - Introduction").iterdir() if not p.name.endswith(".mp4")) == [
        "1 Lesson 1.pl.srt", "1 Lesson 1.srt", "2 Lesson 2.en.srt"]
    # the course read again: the player offers it, marked as made by the app
    subs = _subs(cid, 1)
    assert [(s["lang"], s["generated"]) for s in subs] == [("en", True)]
    assert ctx.messages and ctx.messages[-1].startswith("Transcribing lesson 1 of 1: ")
    with session_scope() as db:
        rec = db.scalar(select(VideoSubtitleFile).where(VideoSubtitleFile.course_id == cid))
        assert rec.rel_path == "01 - Introduction/2 Lesson 2.en.srt" and rec.lang == "en" and rec.model == "small"
        assert db.get(VideoCourse, cid).stamp == videos.course_stamp(videos.course_at(path, True))


def test_the_whole_course_skips_lessons_with_subtitles_and_sends_the_key(libs, whisper):  # noqa: F811
    cid, path = _make(libs, "Zwhole Subs")
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, vs.settings(db) | {"api_key": "k-abcdefgh42"})
    msg, ctx = _run(cid)
    assert msg.startswith("Subtitles: 0 extracted from the files, 5 made by Whisper, 1 skipped (they have subtitles), 0 kept")
    assert all(c["auth"] == "Bearer k-abcdefgh42" for c in whisper.calls)
    assert not (path / "01 - Introduction" / "1 Lesson 1.en.srt").exists()  # it had subtitles (automatic: any)
    assert (path / "02 - Deep Dive" / "10 Lesson 10.en.srt").is_file()
    # again: everything has subtitles now
    msg, _ = _run(cid)
    assert msg.startswith("Subtitles: 0 extracted from the files, 0 made by Whisper, 6 skipped")


def test_a_forced_language_names_the_file_and_is_sent(libs, whisper):  # noqa: F811
    cid, path = _make(libs, "Zforced Lang")
    admin = _admin()
    res = admin.patch(f"/api/videos/{cid}", json={"subtitle_language": "PL"}, headers=H)
    assert res.status_code == 200 and res.json()["subtitle_language"] == "pl" and "subtitle_language" in res.json()["locked"]
    assert admin.patch(f"/api/videos/{cid}", json={"subtitle_language": "polski"}, headers=H).status_code == 400
    msg, _ = _run(cid)
    # lesson 1 has Polish subtitles already; the others get <stem>.pl.srt
    assert msg.startswith("Subtitles: 0 extracted from the files, 5 made by Whisper, 1 skipped")
    assert (path / "01 - Introduction" / "2 Lesson 2.pl.srt").is_file()
    assert all(b'name="language"\r\n\r\npl' in c["body"] for c in whisper.calls)
    # back to automatic
    assert admin.patch(f"/api/videos/{cid}", json={"subtitle_language": ""}, headers=H).json()["subtitle_language"] is None


def test_overwrite_replaces_only_the_apps_own_files(libs, whisper):  # noqa: F811
    cid, path = _make(libs, "Zover Write")
    owner_pl = path / "01 - Introduction" / "1 Lesson 1.pl.srt"
    owner_text = owner_pl.read_bytes()
    with session_scope() as db:
        db.get(VideoCourse, cid).subtitle_language = "pl"
    _run(cid)
    mine = path / "01 - Introduction" / "2 Lesson 2.pl.srt"
    edited = path / "02 - Deep Dive" / "1 Lesson 1.pl.srt"
    edited.write_text("1\n00:00:01,000 --> 00:00:02,000\nPoprawione przez właściciela\n", encoding="utf-8")
    whisper.text = ("Nowy tekst", "Druga linia")
    msg, _ = _run(cid, overwrite=True)
    # lesson 1 (owner's .pl.srt) and the generated file the owner edited: kept, not even transcribed; 4 replaced
    assert msg == "Subtitles: 0 extracted from the files, 4 made by Whisper, 0 skipped (they have subtitles), 2 kept (your own files), 0 without speech, 0 failed"
    assert owner_pl.read_bytes() == owner_text
    assert "Poprawione przez właściciela" in edited.read_text(encoding="utf-8")
    assert "Nowy tekst" in mine.read_text(encoding="utf-8")
    assert len(whisper.calls) == 5 + 4  # first run: 5 lessons without Polish; second: the 4 files of the app
    with session_scope() as db:
        rec = db.scalar(select(VideoSubtitleFile).where(VideoSubtitleFile.rel_path == "01 - Introduction/2 Lesson 2.pl.srt",
                                                        VideoSubtitleFile.course_id == cid))
        assert rec.sha1 == vs._sha1(mine)


def test_automatic_overwrite_never_replaces_an_owner_file_of_the_detected_language(libs, whisper):  # noqa: F811
    cid, path = _make(libs, "Zauto Owner")
    whisper.language = "polish"  # some servers name the language: normalised to "pl"
    owner_pl = path / "01 - Introduction" / "1 Lesson 1.pl.srt"
    before = owner_pl.read_bytes()
    msg, _ = _run(cid, lessons=[0], overwrite=True)
    assert msg.startswith("Subtitles: 0 extracted from the files, 0 made by Whisper, 0 skipped (they have subtitles), 1 kept (your own files)")
    assert owner_pl.read_bytes() == before
    assert not list((path / "01 - Introduction").glob(".rc-sub-*"))  # no working file left


def test_failures_are_items_the_audio_is_deleted_and_no_half_file_stays(libs, whisper):  # noqa: F811
    cid, path = _make(libs, "Zfail Course")
    whisper.status = 500
    msg, ctx = _run(cid, lessons=[1, 2, 3, 4])
    assert msg.startswith("Stopped: Whisper answered HTTP 500 (Subtitles: 0 extracted from the files, 0 made by Whisper")  # 3 in a row stop the job
    assert len(ctx.failed) == 3 and ctx.failed[0]["error"] == "Whisper answered HTTP 500"
    assert list(vs.audio_dir().glob("*.ogg")) == []
    assert not list(path.rglob("*.en.srt")) and not list(path.rglob(".rc-sub-*"))


def test_an_unreachable_server_stops_the_job_at_once(libs, whisper, monkeypatch):  # noqa: F811
    cid, _path = _make(libs, "Zdown Course")

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(vs, "_transport", httpx.MockTransport(refuse))
    msg, ctx = _run(cid)
    assert msg.startswith("Stopped: Whisper is not reachable: ConnectError (") and len(ctx.failed) == 1


def test_no_speech_writes_nothing(libs, whisper):  # noqa: F811
    cid, path = _make(libs, "Zsilent Course")
    whisper.text = ()
    msg, _ = _run(cid, lessons=[1])
    assert "1 without speech" in msg and not list(path.rglob("*.en.srt"))


def test_not_set_up_or_a_public_address_runs_nothing(libs, whisper):  # noqa: F811
    cid, _path = _make(libs, "Znot Set")
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))
    assert _run(cid)[0] == f"Not run: {vs.NOT_SET_UP}"
    with session_scope() as db:  # a stored address that is not local (an older value, a hand edit): refused
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS) | {"url": "http://8.8.8.8:8000"})
    assert _run(cid)[0] == f"Not run: {vs.LOCAL_ONLY}"
    assert whisper.calls == []


def test_the_job_steps_aside_on_an_application_stop(libs, whisper, monkeypatch):  # noqa: F811
    cid, _path = _make(libs, "Zstop Course")
    started = threading.Event()

    def slow(request):
        started.set()
        time.sleep(3)
        return httpx.Response(200, json={"language": "en", "segments": [], "text": ""})

    monkeypatch.setattr(vs, "_transport", httpx.MockTransport(slow))
    ctx = jobs.JobContext(987654, vs.JOB, jobs.TIER_OWNER)
    jobs._stop.clear()  # an earlier test of the session may have left the stop event set
    threading.Thread(target=lambda: started.wait(30) and jobs._stop.set(), daemon=True).start()
    try:
        with session_scope() as db, pytest.raises(jobs.JobYielded) as exc:
            c = db.get(VideoCourse, cid)
            rels = [x.rel_path for x in c.lessons]
            vs.run(db, ctx, {"course_id": cid, "lessons": None, "overwrite": False})
    finally:
        jobs._stop.clear()
        jobs._live.pop(987654, None)
    # lesson 1 has subtitles (skipped), lesson 2 was being transcribed: it is done again after the restart
    assert exc.value.params[jobs.REST_IDS] == rels[1:] and exc.value.message == jobs.PAUSED_STOP
    assert list(vs.audio_dir().glob("*.ogg")) == []


def test_media_lane_and_job_rules():
    assert vs.JOB in jobs.MEDIA_LANE and jobs.lane_of(vs.JOB) == "media" and vs.JOB in jobs.HANDLERS
    assert vs.JOB in jobs.JOB_LABELS and vs.JOB not in jobs.AUTO_RESUME and vs.JOB not in jobs.FILE_CHANGING
    assert vs.JOB not in jobs.AI_LANE and jobs.tier_for(vs.JOB, by_owner=True) == jobs.TIER_OWNER
    assert "media" in jobs.LANE_THREADS and jobs._lane_queue(vs.JOB) is jobs._media_queue
    assert vs.request_timeout(600) == 3 * 600 + 120 and vs.request_timeout(0) == vs.UNKNOWN_LENGTH_TIMEOUT


def test_language_names_and_srt_building():
    assert vs.norm_lang("english") == "en" and vs.norm_lang("pol") == "pl" and vs.norm_lang("PL") == "pl"
    assert vs.norm_lang("klingon-ish") == "" and vs.norm_lang(None) == ""
    srt = vs.to_srt([{"start": 3661.25, "end": 3662, "text": " a  b "}, {"start": 1, "end": 2, "text": "  "}])
    assert srt == "1\n01:01:01,250 --> 01:01:02,000\na b\n"
    assert vs.to_srt([], "Only text", 12).startswith("1\n00:00:00,000 --> 00:00:12,000\nOnly text")
    assert vs.to_srt(None, "", 0) == ""


def test_decide_rules():
    owner, mine = False, True
    assert vs.decide([], "", False, "a.mp4") is None
    assert vs.decide([("a.srt", "", owner)], "", False, "a.mp4") == "have"
    assert vs.decide([("a.en.srt", "en", owner)], "pl", False, "a.mp4") is None
    assert vs.decide([("a.pl.srt", "pl", mine)], "pl", False, "a.mp4") == "have"
    assert vs.decide([("a.pl.srt", "pl", mine)], "pl", True, "a.mp4") is None
    assert vs.decide([("a.PL.srt", "PL", owner)], "pl", True, "a.mp4") == "owner"
    assert vs.decide([("a.srt", "", owner)], "", True, "a.mp4") is None


# --- the API ----------------------------------------------------------------------------------------------------------

def test_generate_endpoint_queues_one_job_per_course_and_only_for_admins(libs, whisper, monkeypatch):  # noqa: F811
    cid, _path = _make(libs, "Zqueue Course")
    queued = []
    monkeypatch.setattr(jobs, "_put", lambda job_type, job_id, tier=None: queued.append((job_type, job_id, tier)))
    admin, reader = _admin(), _reader()
    d = admin.get(f"/api/videos/{cid}").json()
    assert d["whisper"]["configured"] is True and d["subtitles_zip_url"].endswith("/subtitles.zip")
    assert "whisper" not in reader.get(f"/api/videos/{cid}").json()
    lesson = d["lessons"][2]
    assert reader.post(f"/api/videos/{cid}/subtitles/generate", json={}, headers=H).status_code == 403
    res = admin.post(f"/api/videos/{cid}/subtitles/generate",
                     json={"lessons": [{"idx": lesson["idx"], "key": lesson["key"]}], "overwrite": True}, headers=H)
    assert res.status_code == 200, res.text
    job_id = res.json()["job_id"]
    assert queued[-1] == (vs.JOB, job_id, jobs.TIER_OWNER)
    with session_scope() as db:
        params = json.loads(db.get(Job, job_id).params_json)
        assert params["lessons"] == [lesson["rel_path"]] and params["overwrite"] is True and params["course_id"] == cid
    state = admin.get(f"/api/videos/{cid}/subtitles/job").json()
    assert state["active"]["id"] == job_id and state["active"]["status"] == "queued"
    again = admin.post(f"/api/videos/{cid}/subtitles/generate", json={}, headers=H)
    assert again.status_code == 409
    with session_scope() as db:
        db.get(Job, job_id).status = "done"
    assert admin.get(f"/api/videos/{cid}/subtitles/job").json()["last"]["id"] == job_id
    # not set up: refused before queueing
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))
    res = admin.post(f"/api/videos/{cid}/subtitles/generate", json={}, headers=H)
    assert res.status_code == 400 and res.json()["detail"] == vs.NOT_SET_UP


def test_srt_and_zip_downloads_for_every_user(libs, whisper):  # noqa: F811
    cid, path = _make(libs, "Zdown Load")
    (path / "02 - Deep Dive" / "2 Lesson 2.de.vtt").write_text(
        "WEBVTT\n\nNOTE made by hand\n\n00:01.000 --> 00:02.500 align:start\nHallo\n\n1\n00:00:03.000 --> 00:00:04.000\nZwei\n",
        encoding="utf-8")
    with session_scope() as db:
        videos.refresh(db, db.get(VideoCourse, cid))
    reader = _reader()
    d = reader.get(f"/api/videos/{cid}").json()
    l0 = d["lessons"][0]
    res = reader.get(l0["subtitles"][1]["srt_url"])
    assert res.status_code == 200 and "Cześć" in res.text
    assert 'filename*=UTF-8\'\'1%20Lesson%201.pl.srt' in res.headers["content-disposition"]
    vtt_lesson = next(x for x in d["lessons"] if x["rel_path"] == "02 - Deep Dive/2 Lesson 2.mp4")
    res = reader.get(vtt_lesson["subtitles"][0]["srt_url"])
    assert res.text == "1\n00:00:01,000 --> 00:00:02,500\nHallo\n\n2\n00:00:03,000 --> 00:00:04,000\nZwei\n"
    assert "2%20Lesson%202.de.srt" in res.headers["content-disposition"]
    z = reader.get(f"/api/videos/{cid}/subtitles.zip")
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        names = sorted(zf.namelist())
        assert names == ["01 - Introduction/1 Lesson 1.pl.srt", "01 - Introduction/1 Lesson 1.srt",
                         "02 - Deep Dive/2 Lesson 2.de.srt"]
        assert zf.read("02 - Deep Dive/2 Lesson 2.de.srt").startswith(b"1\n00:00:01,000")
    assert reader.get(f"/api/videos/{cid}/lessons/0/subtitles/9.srt").status_code == 404


def test_zip_of_a_course_without_subtitles_is_404(libs):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        p = videofiles.make_video(Path(lib.path) / "Zbare" / "Zno Subs" / "1 Intro.mp4")
        videofiles.make_video(p.parent / "2 Next.mp4")
        _scan(db, lib)
        cid = _row(db, p.parent).id
    assert _reader().get(f"/api/videos/{cid}/subtitles.zip").status_code == 404


# --- Dump courses -----------------------------------------------------------------------------------------------------

def test_dump_course_subtitles_move_with_the_course_on_accept(libs, whisper):  # noqa: F811
    with session_scope() as db:
        _video_lib(db, libs)
        dump = _dump(db)
        src = Path(dump.path) / "Videos" / "Zsubdump Course"
        videofiles.make_video(src / "01 Start" / "lesson.mp4")
        videofiles.make_video(src / "02 More" / "lesson.mp4")
        loose = videofiles.make_video(Path(dump.path) / "Videos" / "Zsubdump Talk.mp4")
        _scan(db, dump)
        cid, lid = _row(db, src).id, _row(db, loose).id
    assert _run(cid)[0].startswith("Subtitles: 0 extracted from the files, 2 made by Whisper")
    assert _run(lid)[0].startswith("Subtitles: 0 extracted from the files, 1 made by Whisper")
    assert (src / "01 Start" / "lesson.en.srt").is_file() and (loose.parent / "Zsubdump Talk.en.srt").is_file()
    admin = _admin()
    assert admin.post(f"/api/dump/videos/{cid}/accept", headers=H).status_code == 200
    res = admin.post(f"/api/dump/videos/{lid}/accept", headers=H)
    assert res.status_code == 200, res.text
    dest = libs / "Videos" / "Unknown Author" / "Zsubdump Course"
    assert (dest / "01 Start" / "lesson.en.srt").is_file() and (dest / "02 More" / "lesson.en.srt").is_file()
    talk = Path(res.json()["path"])
    assert (talk / "Zsubdump Talk.en.srt").is_file() and not loose.with_name("Zsubdump Talk.en.srt").exists()
    # still the app's own files after the move (same rel_path in the course, same content)
    assert all(s["generated"] for s in admin.get(f"/api/videos/{lid}").json()["lessons"][0]["subtitles"])


# --- the retry --------------------------------------------------------------------------------------------------------

def test_retry_preflight_runs_the_failed_lessons_again(libs, whisper):  # noqa: F811
    cid, _path = _make(libs, "Zretry Course")
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        rel = c.lessons[3].rel_path
        job = Job(type=vs.JOB, status="failed", params_json=json.dumps({"course_id": cid, "lessons": None,
                                                                        "overwrite": False}),
                  result_json=json.dumps({"failed": [{"id": rel, "error": "Whisper answered HTTP 500"}]}))
        db.add(job)
        db.flush()
        out = retry.preflight(db, job, only_failed=True)
        assert out["retryable"] and out["params"]["lessons"] == [rel] and out["items"] == 1
        c.trashed = True
        out = retry.preflight(db, job, only_failed=True)
        assert not out["retryable"]
        db.rollback()


# --- real ffmpeg ------------------------------------------------------------------------------------------------------

@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_real_ffmpeg_extracts_mono_16k_opus(tmp_path):
    video = tmp_path / "talk.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=5",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-shortest", "-c:v", "mpeg4",
                    "-c:a", "aac", str(video)], check=True)
    out = tmp_path / "cache" / "a.ogg"
    vs.extract_audio(video, out, 2.0)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out)], capture_output=True,
                           check=True)
    streams = json.loads(probe.stdout)["streams"]
    assert [(s["codec_type"], s["codec_name"], s["channels"], s["sample_rate"]) for s in streams] == [
        ("audio", "opus", 1, "48000")] or [(s["codec_type"], s["codec_name"], s["channels"]) for s in streams] == [
        ("audio", "opus", 1)]
    with pytest.raises(vs.WhisperError, match="ffmpeg could not read the audio"):
        vs.extract_audio(tmp_path / "missing.mp4", tmp_path / "cache" / "b.ogg")


# --- categories (B) ---------------------------------------------------------------------------------------------------

@pytest.fixture
def cats():
    with session_scope() as db:
        settings_store.set_setting(db, "video_categories", ["Programowanie", "IT"])
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "video_categories", [])
        for c in db.scalars(select(VideoCourse).where(VideoCourse.category.is_not(None))):
            c.category = None  # other test files count courses per category


def test_new_category_inline_then_picked(libs, cats):  # noqa: F811
    cid, _path = _make(libs, "Zcat Inline")
    admin, reader = _admin(), _reader()
    assert reader.post("/api/admin/video-categories", json={"name": "Sieci"}, headers=H).status_code == 403
    res = admin.post("/api/admin/video-categories", json={"name": "  Sieci   komputerowe "}, headers=H)
    assert res.status_code == 200 and [c["name"] for c in res.json()["categories"]][-1] == "Sieci komputerowe"
    saved = admin.patch(f"/api/videos/{cid}", json={"category": "sieci KOMPUTEROWE"}, headers=H).json()
    assert saved["category"] == "Sieci komputerowe" and "category" in saved["locked"]


def test_ai_new_category_is_created_only_when_the_owner_saves(libs, cats):  # noqa: F811
    cid, _path = _make(libs, "Zcat Ai")
    admin = _admin()
    # without create_category a name off the list is refused (and the list does not grow)
    bad = admin.patch(f"/api/videos/{cid}", json={"category": "Bazy danych"}, headers=H)
    assert bad.status_code == 400 and bad.json()["detail"] == video_categories.NOT_ON_LIST
    with session_scope() as db:
        assert video_categories.category_list(db) == ["Programowanie", "IT"]
    ok = admin.patch(f"/api/videos/{cid}", json={"category": "Bazy danych", "create_category": True}, headers=H)
    assert ok.status_code == 200 and ok.json()["category"] == "Bazy danych"
    with session_scope() as db:
        assert video_categories.category_list(db) == ["Programowanie", "IT", "Bazy danych"]
    # a name already on the list (other case) is that one, nothing added
    again = admin.patch(f"/api/videos/{cid}", json={"category": "programowanie", "create_category": True}, headers=H)
    assert again.json()["category"] == "Programowanie"
    with session_scope() as db:
        assert len(video_categories.category_list(db)) == 3


def test_ai_choice_tidies_new_names_and_keeps_the_owners_lock(libs, cats):  # noqa: F811
    cid, _path = _make(libs, "Zcat Choice")
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        assert video_categories.ai_choice(db, c, "programowanie") == ("Programowanie", False)
        assert video_categories.ai_choice(db, c, "it") == ("IT", False)
        assert video_categories.ai_choice(db, c, "Machine Learning") == ("Machine learning", True)
        assert video_categories.ai_choice(db, c, "DevOps And AWS") == ("DevOps and AWS", True)
        assert video_categories.ai_choice(db, c, "  „bazy danych”. ") == ("Bazy danych", True)
        assert video_categories.ai_choice(db, c, "A very long category name that is a sentence") == (None, False)
        assert video_categories.ai_choice(db, c, "") == (None, False)
        c.locked_fields_json = json.dumps(["category"])
        assert video_categories.ai_choice(db, c, "Machine Learning") == (None, False)
        assert video_categories.category_list(db) == ["Programowanie", "IT"]  # nothing added by a proposal
        db.rollback()


# --- subtitles inside the video file (if there are any, just extract them) ------------------------------

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg is not installed")


def _with_subs(path: Path, tracks: list[tuple[str, str]], codec: str) -> Path:
    """A 2 s video with sound and the given subtitle tracks [(language, text)]."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=5",
           "-f", "lavfi", "-i", "sine=frequency=440"]
    for n, (_lang, text) in enumerate(tracks):
        srt = path.parent / f".track{n}.srt"
        srt.write_text(f"1\n00:00:00,100 --> 00:00:01,500\n{text}\n", encoding="utf-8")
        cmd += ["-i", str(srt)]
    cmd += ["-map", "0:v", "-map", "1:a"] + [x for n in range(len(tracks)) for x in ("-map", f"{n + 2}:s")]
    cmd += ["-t", "2", "-c:v", "mpeg4", "-c:a", "aac", "-c:s", codec]
    for n, (lang, _text) in enumerate(tracks):
        cmd += [f"-metadata:s:s:{n}", f"language={lang}"]
    subprocess.run(cmd + [str(path)], check=True)
    for n in range(len(tracks)):
        (path.parent / f".track{n}.srt").unlink()
    return path


def _embedded_course(libs, title, ext, tracks, codec):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        folder = Path(lib.path) / "Zemb Trainer" / title
        _with_subs(folder / f"01 Talk{ext}", tracks, codec)
        _with_subs(folder / f"02 Plain{ext}", [], codec)
        _scan(db, lib)
        return _row(db, folder).id, folder


@needs_ffmpeg
def test_mp4_mov_text_is_extracted_and_whisper_is_not_asked(libs, whisper, monkeypatch):  # noqa: F811
    monkeypatch.setattr(vs, "probe_subs", REAL_PROBE)
    monkeypatch.setattr(vs, "ffmpeg_path", lambda: shutil.which("ffmpeg"))
    cid, folder = _embedded_course(libs, "Zmp4 Embedded", ".mp4", [("eng", "Embedded hello")], "mov_text")
    msg, _ = _run(cid)
    assert msg.startswith("Subtitles: 1 extracted from the files, 1 made by Whisper, 0 skipped"), msg
    srt = folder / "01 Talk.en.srt"
    assert "Embedded hello" in srt.read_text(encoding="utf-8")
    assert len(whisper.calls) == 1 and b"02 Plain.mp4" in whisper.calls[0]["body"]  # only the lesson without one
    d = _admin().get(f"/api/videos/{cid}").json()
    talk = next(x for x in d["lessons"] if x["name"] == "01 Talk.mp4")
    assert talk["embedded"] == {"text": ["en"], "bitmap": 0}
    assert [(s["lang"], s["source"]) for s in talk["subtitles"]] == [("en", "embedded")]
    assert list(vs.audio_dir().glob("*.srt")) == []


@needs_ffmpeg
def test_mkv_with_two_subrip_tracks_extract_only_mode(libs, whisper, monkeypatch):  # noqa: F811
    monkeypatch.setattr(vs, "probe_subs", REAL_PROBE)
    monkeypatch.setattr(vs, "ffmpeg_path", lambda: shutil.which("ffmpeg"))
    with session_scope() as db:  # extraction needs no Whisper server
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))
    cid, folder = _embedded_course(libs, "Zmkv Embedded", ".mkv", [("pol", "Cześć"), ("eng", "Hello")], "srt")
    ctx = Ctx()
    with session_scope() as db:
        msg = vs.run(db, ctx, {"course_id": cid, "lessons": None, "overwrite": False, "mode": "extract"})
    assert msg == ("Subtitles: 1 extracted from the files, 0 made by Whisper, 0 skipped (they have subtitles), 0 kept "
                   "(your own files), 0 without speech, 0 failed; 1 without text subtitles in the file")
    assert "Cześć" in (folder / "01 Talk.pl.srt").read_text(encoding="utf-8")
    assert "Hello" in (folder / "01 Talk.en.srt").read_text(encoding="utf-8")
    assert whisper.calls == []
    langs = sorted(s["lang"] for s in _subs(cid, 0))
    assert langs == ["en", "pl"]  # the player offers both
    # a forced language with a matching stream: extracted, the rest of the streams too; again: skipped
    with session_scope() as db:
        msg = vs.run(db, Ctx(), {"course_id": cid, "lessons": None, "overwrite": False, "mode": "extract"})
    assert msg.startswith("Subtitles: 0 extracted from the files, 0 made by Whisper, 1 skipped")


def test_picture_subtitles_only_fall_back_to_whisper(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zpgs Course")
    monkeypatch.setattr(vs, "ffprobe_path", lambda: "/usr/bin/ffprobe")
    monkeypatch.setattr(vs, "probe_subs", lambda video: [{"index": 2, "codec": "hdmv_pgs_subtitle", "lang": "en",
                                                          "title": ""}])
    called = []
    monkeypatch.setattr(vs, "extract_streams", lambda *a: called.append(a) or [])
    msg, _ = _run(cid, lessons=[1])
    assert msg == ("Subtitles: 0 extracted from the files, 1 made by Whisper, 0 skipped (they have subtitles), 0 kept "
                   "(your own files), 0 without speech, 0 failed; 1 with picture subtitles only (no text to extract)")
    assert called == [] and len(whisper.calls) == 1
    assert _subs(cid, 1)[0]["source"] == "whisper"
    lesson = next(x for x in _admin().get(f"/api/videos/{cid}").json()["lessons"] if x["idx"] == 1)
    assert lesson["embedded"] == {"text": [], "bitmap": 1}


def test_a_text_stream_in_another_language_does_not_stop_whisper_for_a_forced_one(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zother Lang")
    with session_scope() as db:
        db.get(VideoCourse, cid).subtitle_language = "de"
    monkeypatch.setattr(vs, "ffprobe_path", lambda: "/usr/bin/ffprobe")
    monkeypatch.setattr(vs, "probe_subs", lambda video: [{"index": 2, "codec": "subrip", "lang": "en", "title": ""}])
    monkeypatch.setattr(vs, "extract_streams", lambda *a: [("en", "1\n00:00:01,000 --> 00:00:02,000\nx\n")])
    msg, _ = _run(cid, lessons=[1])
    assert "0 extracted from the files, 1 made by Whisper" in msg  # no German stream: Whisper in German
    assert (path / "01 - Introduction" / "2 Lesson 2.de.srt").is_file()
    # an untagged stream counts as the forced language
    monkeypatch.setattr(vs, "probe_subs", lambda video: [{"index": 2, "codec": "subrip", "lang": "", "title": ""}])
    monkeypatch.setattr(vs, "extract_streams", lambda video, texts, forced: [(forced, "1\n00:00:01,000 --> 00:00:02,000\nx\n")])
    msg, _ = _run(cid, lessons=[2])
    assert msg.startswith("Subtitles: 1 extracted from the files, 0 made by Whisper")
    assert (path / "01 - Introduction" / "10 Lesson 10.de.srt").is_file()


def test_stream_language_tags_and_counters():
    assert vs.stream_lang("pol") == "pl" and vs.stream_lang("eng") == "en" and vs.stream_lang("ger") == "de"
    assert vs.stream_lang("und") == "" and vs.stream_lang(None) == "" and vs.stream_lang("hrv") == "hr"
    assert vs.stream_lang("tlh") == "tlh"  # a valid code the app does not know stays as it is
    assert vs.decide([("a.en.2.srt", "en.2", False)], "en", False, "a.mp4") == "have"


# --- the language asked for each time; only on request -------------------------------

def _generate(cid: int, body: dict, monkeypatch, queued: list):
    monkeypatch.setattr(jobs, "_put", lambda job_type, job_id, tier=None: queued.append((job_type, job_id)))
    return _admin().post(f"/api/videos/{cid}/subtitles/generate", json=body, headers=H)


def _params(job_id: int) -> dict:
    with session_scope() as db:
        job = db.get(Job, job_id)
        params = json.loads(job.params_json)
        job.status = "done"  # the next request may queue again
    return params


def _run_params(params: dict) -> tuple[str, Ctx]:
    ctx = Ctx()
    with session_scope() as db:
        msg = vs.run(db, ctx, params)
    return msg, ctx


def test_request_language_is_sent_to_whisper_and_names_the_file(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zreq Lang")
    with session_scope() as db:  # the course and the admin default say otherwise: the request wins for this run
        db.get(VideoCourse, cid).subtitle_language = "de"
        settings_store.set_setting(db, vs.SETTING, vs.settings(db) | {"language": "fr"})
    lesson = _admin().get(f"/api/videos/{cid}").json()["lessons"][1]
    queued: list = []
    res = _generate(cid, {"lessons": [{"idx": lesson["idx"], "key": lesson["key"]}], "language": "PL"}, monkeypatch, queued)
    assert res.status_code == 200, res.text
    assert res.json()["language"] == "pl" and queued[-1][0] == vs.JOB
    params = _params(res.json()["job_id"])
    assert params["language"] == "pl"
    msg, _ = _run_params(params)
    assert "1 made by Whisper" in msg
    assert len(whisper.calls) == 1 and b'name="language"\r\n\r\npl' in whisper.calls[0]["body"]
    assert (path / "01 - Introduction" / "2 Lesson 2.pl.srt").is_file()
    assert not list(path.rglob("*.de.srt")) and not list(path.rglob("*.fr.srt"))
    with session_scope() as db:  # not remembered: the course keeps its own choice
        assert db.get(VideoCourse, cid).subtitle_language == "de"


def test_automatic_request_sends_no_language_and_names_the_file_by_the_detected_one(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zauto Req")
    with session_scope() as db:
        db.get(VideoCourse, cid).subtitle_language = "pl"
    whisper.language = "german"
    queued: list = []
    res = _generate(cid, {"lessons": None, "language": "auto"}, monkeypatch, queued)
    assert res.status_code == 200 and res.json()["language"] is None
    params = _params(res.json()["job_id"])
    assert params["language"] == ""
    msg, _ = _run_params(params)
    # automatic: a lesson with any subtitles is skipped (lesson 1 has two), the rest in the detected language
    assert msg.startswith("Subtitles: 0 extracted from the files, 5 made by Whisper, 1 skipped"), msg
    assert all(b'name="language"' not in c["body"] for c in whisper.calls)
    assert (path / "01 - Introduction" / "2 Lesson 2.de.srt").is_file() and not list(path.rglob("*.pl.srt"))[1:]


@pytest.mark.parametrize("value", ["polski", "xx", "tlh", "p", "en-US", "", "automatic", "123"])
def test_an_invalid_request_language_is_400(libs, whisper, monkeypatch, value):  # noqa: F811
    cid, _path = _make(libs, "Zbad Lang")
    queued: list = []
    res = _generate(cid, {"language": value, "remember": True}, monkeypatch, queued)
    assert res.status_code == 400 and queued == []
    assert res.json()["detail"] == vs.BAD_REQUEST_LANGUAGE or "language" in res.text.lower()
    with session_scope() as db:
        assert db.get(VideoCourse, cid).subtitle_language is None
    assert vs.request_language("AUTO") == "" and vs.request_language("pol") == "pl" and vs.request_language("uk") == "uk"
    for code in ("pl", "en", "de", "fr", "es", "it", "uk", "ru", "ja", "cs", "sk", "nl", "pt"):
        assert code in vs.REQUEST_LANGUAGES


def test_skip_check_follows_the_chosen_language(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zskip Lang")
    # lesson 1 has "1 Lesson 1.pl.srt" and an untagged "1 Lesson 1.srt"
    base = {"course_id": cid, "lessons": None, "overwrite": False}
    msg, _ = _run_params(base | {"language": "pl"})
    assert msg.startswith("Subtitles: 0 extracted from the files, 5 made by Whisper, 1 skipped"), msg
    msg, _ = _run_params(base | {"language": "en"})  # nobody has English: all six
    assert msg.startswith("Subtitles: 0 extracted from the files, 6 made by Whisper, 0 skipped"), msg
    msg, _ = _run_params(base | {"language": ""})  # automatic: every lesson has subtitles now
    assert msg.startswith("Subtitles: 0 extracted from the files, 0 made by Whisper, 6 skipped"), msg
    assert (path / "01 - Introduction" / "1 Lesson 1.en.srt").is_file()


def test_a_request_without_language_behaves_as_before(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zold Client")
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, vs.settings(db) | {"language": "it"})
    queued: list = []
    res = _generate(cid, {"lessons": None}, monkeypatch, queued)
    assert res.status_code == 200 and res.json()["language"] == "it"
    params = _params(res.json()["job_id"])
    assert "language" not in params
    msg, _ = _run_params(params)
    assert "6 made by Whisper" in msg and all(b'name="language"\r\n\r\nit' in c["body"] for c in whisper.calls)
    assert (path / "01 - Introduction" / "1 Lesson 1.it.srt").is_file()
    # the course's own language comes before the setting's default, as before
    with session_scope() as db:
        db.get(VideoCourse, cid).subtitle_language = "es"
    msg, _ = _run_params({"course_id": cid, "lessons": None, "overwrite": False})
    assert "6 made by Whisper" in msg and (path / "01 - Introduction" / "1 Lesson 1.es.srt").is_file()


def test_remember_for_this_course_saves_and_locks_the_choice(libs, whisper, monkeypatch):  # noqa: F811
    cid, _path = _make(libs, "Zremember Lang")
    queued: list = []
    res = _generate(cid, {"language": "cs", "remember": True}, monkeypatch, queued)
    assert res.status_code == 200
    _params(res.json()["job_id"])
    d = _admin().get(f"/api/videos/{cid}").json()
    assert d["subtitle_language"] == "cs" and "subtitle_language" in d["locked"]
    # automatic + remember = back to the default
    res = _generate(cid, {"language": "auto", "remember": True}, monkeypatch, queued)
    assert res.status_code == 200
    _params(res.json()["job_id"])
    assert _admin().get(f"/api/videos/{cid}").json()["subtitle_language"] is None
    # without the tick nothing is saved; a refused request (a job running) saves nothing either
    res = _generate(cid, {"language": "nl"}, monkeypatch, queued)
    assert _admin().get(f"/api/videos/{cid}").json()["subtitle_language"] is None
    again = _generate(cid, {"language": "ja", "remember": True}, monkeypatch, queued)
    assert again.status_code == 409
    assert _admin().get(f"/api/videos/{cid}").json()["subtitle_language"] is None
    _params(res.json()["job_id"])


def test_an_untagged_embedded_stream_takes_the_chosen_language_else_und(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zuntagged Lang")
    with session_scope() as db:
        db.get(VideoCourse, cid).subtitle_language = "de"  # only a preselection: never used with a request language
    monkeypatch.setattr(vs, "ffprobe_path", lambda: "/usr/bin/ffprobe")
    monkeypatch.setattr(vs, "probe_subs", lambda video: [{"index": 2, "codec": "subrip", "lang": "", "title": ""}])
    seen = []
    monkeypatch.setattr(vs, "extract_streams", lambda video, texts, forced: seen.append(forced) or [
        (forced or vs.UNKNOWN_LANG, "1\n00:00:01,000 --> 00:00:02,000\nx\n")])
    rels = None
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        rels = {x.idx: x.rel_path for x in c.lessons}
    msg, _ = _run_params({"course_id": cid, "lessons": [rels[1]], "overwrite": False, "language": "uk"})
    assert msg.startswith("Subtitles: 1 extracted from the files, 0 made by Whisper"), msg
    assert (path / "01 - Introduction" / "2 Lesson 2.uk.srt").is_file()
    msg, _ = _run_params({"course_id": cid, "lessons": [rels[2]], "overwrite": False, "language": ""})
    assert msg.startswith("Subtitles: 1 extracted from the files, 0 made by Whisper"), msg
    assert (path / "01 - Introduction" / "10 Lesson 10.und.srt").is_file()
    assert seen == ["uk", ""] and whisper.calls == []


def test_subtitles_are_never_queued_by_a_scan_an_accept_or_the_start(libs, whisper, monkeypatch):  # noqa: F811
    """Generation only on request, for a single file or the whole course - never automatic."""
    import re

    queued: list = []
    real_enqueue = jobs.enqueue

    def spy(job_type, params=None, **kw):
        queued.append(job_type)
        return real_enqueue(job_type, params, **kw)

    monkeypatch.setattr(jobs, "enqueue", spy)
    monkeypatch.setattr(jobs, "_put", lambda *a, **kw: None)
    # a scan of a video library and of the Dump, the follow-up of new files, a Dump accept
    with session_scope() as db:
        lib = _video_lib(db, libs)
        _course(Path(lib.path), "Zauto Trainer", "Znever Auto")
        dump = _dump(db)
        src = Path(dump.path) / "Videos" / "Zneverdump Course"
        videofiles.make_video(src / "01 Start" / "lesson.mp4")
        _scan(db, lib)
        _scan(db, dump)
        jobs._follow_up(db, changed=True)
        did = _row(db, src).id
    assert _admin().post(f"/api/dump/videos/{did}/accept", headers=H).status_code == 200
    # the start: an interrupted subtitle job stays interrupted (the owner's retry), never queued again by itself
    with session_scope() as db:
        job = Job(type=vs.JOB, status="running", params_json=json.dumps({"course_id": did, "lessons": None,
                                                                        "overwrite": False, "language": "pl"}))
        db.add(job)
        db.flush()
        jid = job.id
    jobs._recover()
    with session_scope() as db:
        assert db.get(Job, jid).status == "interrupted"
        db.get(Job, jid).status = "failed"
    assert vs.JOB not in queued and vs.JOB not in jobs.AUTO_RESUME
    # the YouTube subtitles likewise (only on request, never automatic)
    assert yt.JOB not in queued and yt.JOB not in jobs.AUTO_RESUME and yt.JOB not in jobs.FILE_CHANGING
    assert whisper.calls == []
    # and in the code: the only place that queues each job is the owner's request ("Generate" / "Download from
    # YouTube"); ``svc`` is the service module each router imports under that name
    root = Path(vs.__file__).resolve().parents[1]
    callers = {}
    for f in root.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        if re.search(r"enqueue\(\s*(svc\.JOB|vs\.JOB|yt\.JOB|video_subtitles\.JOB|video_youtube\.JOB|"
                     r"[\"']video_subtitles[\"']|[\"']video_youtube_subs[\"'])", text):
            svc_module = re.search(r"from \.\.services import (\w+) as svc", text)
            callers[f.relative_to(root).as_posix()] = svc_module.group(1) if svc_module else None
    assert callers == {"api/video_subtitles.py": "video_subtitles", "api/video_youtube.py": "video_youtube"}


# --- "Extract subtitles from the files" asks for the language too --------------------------------

def test_extract_mode_labels_untagged_streams_with_the_chosen_language_else_und(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zextract Lang")
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))  # extraction needs no Whisper server
        db.get(VideoCourse, cid).subtitle_language = "de"  # only the preselection
        rels = {x.idx: x.rel_path for x in db.get(VideoCourse, cid).lessons}
    monkeypatch.setattr(vs, "ffprobe_path", lambda: "/usr/bin/ffprobe")
    monkeypatch.setattr(vs, "probe_subs", lambda video: [{"index": 2, "codec": "subrip", "lang": "", "title": ""},
                                                         {"index": 3, "codec": "subrip", "lang": "en", "title": ""}])
    srt = "1\n00:00:01,000 --> 00:00:02,000\nx\n"
    monkeypatch.setattr(vs, "extract_streams", lambda video, texts, forced: [
        (x["lang"] or forced or vs.UNKNOWN_LANG, srt) for x in texts])
    base = {"overwrite": False, "mode": "extract", "course_id": cid}
    msg, _ = _run_params(base | {"lessons": [rels[1]], "language": "pl"})
    assert msg.startswith("Subtitles: 1 extracted from the files, 0 made by Whisper"), msg
    folder = path / "01 - Introduction"
    assert (folder / "2 Lesson 2.pl.srt").is_file() and (folder / "2 Lesson 2.en.srt").is_file()  # tagged: own tag
    msg, _ = _run_params(base | {"lessons": [rels[2]], "language": ""})
    assert msg.startswith("Subtitles: 1 extracted from the files"), msg
    assert (folder / "10 Lesson 10.und.srt").is_file() and (folder / "10 Lesson 10.en.srt").is_file()
    assert not list(path.rglob("*.de.srt")) and whisper.calls == []
    # only tagged streams in another language: still extracted with a chosen language
    monkeypatch.setattr(vs, "probe_subs", lambda video: [{"index": 3, "codec": "subrip", "lang": "fr", "title": ""}])
    msg, _ = _run_params(base | {"lessons": [rels[3]], "language": "pl"})
    assert msg.startswith("Subtitles: 1 extracted from the files"), msg


def test_extract_mode_skip_rule_follows_the_chosen_language(libs, whisper, monkeypatch):  # noqa: F811
    cid, path = _make(libs, "Zextract Skip")
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))
    probed = []
    monkeypatch.setattr(vs, "ffprobe_path", lambda: "/usr/bin/ffprobe")
    monkeypatch.setattr(vs, "probe_subs", lambda video: probed.append(video.name) or [])
    base = {"course_id": cid, "lessons": None, "mode": "extract"}
    # lesson 1 has "1 Lesson 1.pl.srt" and an untagged "1 Lesson 1.srt"
    msg, _ = _run_params(base | {"overwrite": False, "language": "pl"})
    assert "1 skipped" in msg and len(probed) == 5
    probed.clear()
    msg, _ = _run_params(base | {"overwrite": False, "language": "en"})
    assert "0 skipped" in msg and len(probed) == 6
    probed.clear()
    msg, _ = _run_params(base | {"overwrite": False, "language": ""})  # automatic: any subtitles
    assert "1 skipped" in msg and len(probed) == 5
    probed.clear()
    msg, _ = _run_params(base | {"overwrite": True, "language": "en"})  # overwrite: nothing skipped
    assert "0 skipped" in msg and len(probed) == 6
    probed.clear()
    msg, _ = _run_params(base | {"overwrite": True, "language": "pl"})  # the owner's own .pl.srt is never replaced
    assert "0 skipped" in msg and "1 kept (your own files)" in msg and len(probed) == 5


def test_extract_request_carries_language_and_remember(libs, whisper, monkeypatch):  # noqa: F811
    cid, _path = _make(libs, "Zextract Api")
    with session_scope() as db:
        settings_store.set_setting(db, vs.SETTING, dict(vs.DEFAULTS))
    queued: list = []
    res = _generate(cid, {"mode": "extract", "language": "sk", "remember": True}, monkeypatch, queued)
    assert res.status_code == 200, res.text
    params = _params(res.json()["job_id"])
    assert params["mode"] == "extract" and params["language"] == "sk"
    assert _admin().get(f"/api/videos/{cid}").json()["subtitle_language"] == "sk"
    assert _generate(cid, {"mode": "extract", "language": "xx"}, monkeypatch, queued).status_code == 400
    res = _generate(cid, {"mode": "extract"}, monkeypatch, queued)  # an older client: no language, as before
    assert res.status_code == 200 and "language" not in _params(res.json()["job_id"])
