"""EXPERIMENTAL Watch later (services/watch_later.py, api/watch_later.py): YouTube addresses only (no playlists, no
channels, no other sites), the download job with a fake yt-dlp (metadata, the format choice, progress, the size cap,
the free space, a stop, the staging folder), the folder and its record, subtitles in the video's own language, the
list / detail / stream / subtitles API, watched states per user, the trash, the scan rebuilding rows from
``watch.json``, cookies kept private, the AI summary over the whole transcript (map-reduce). Every video, id and
channel here is invented; nothing touches the network."""

import errno
import io
import json
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import KIND_WATCH, Job, Library, TrashItem, User, WatchState, WatchVideo
from app.services import library_disk, trash
from app.services import video_youtube as vy
from app.services import watch_later as wl
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

VID = "Aa1Bb2Cc3Dd"
VID2 = "Zz9Yy8Xx7Ww"
SRT = "1\n00:00:01,000 --> 00:00:02,000\n{text}\n"


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1280, 720), (20, 90, 160)).save(buf, "JPEG")
    return buf.getvalue()


def info(vid=VID, *, title="How Tide Clocks Work", language="en", subs=("en",), auto=("en-orig",), size=5_000_000,
         live="not_live"):
    return {"id": vid, "title": title, "channel": "Example Workshop", "duration": 600, "upload_date": "20240305",
            "language": language, "live_status": live,
            "description": "A short tour of tide clocks.\nhttps://example.invalid/link\n#clocks\nSecond line of text.",
            "subtitles": {k: [{"ext": "vtt", "url": f"https://example.invalid/{vid}/{k}"}] for k in subs},
            "automatic_captions": {k: [{"ext": "vtt", "url": f"https://example.invalid/a/{k}"}] for k in auto},
            "requested_formats": [
                {"format_id": "137", "vcodec": "avc1.640028", "acodec": "none", "width": 1920, "height": 1080,
                 "filesize": size - 1000, "url": "https://media.example.invalid/v?ip=203.0.113.5"},
                {"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "filesize": 1000,
                 "url": "https://media.example.invalid/a?ip=203.0.113.5"}]}


class FakeYtdlp:
    """Stands in for ``python -m yt_dlp``: -J (metadata), --load-info-json with --write-subs / --write-auto-subs
    (subtitles, through video_youtube's runner) and the download (``_download_runner``: writes the video and the
    thumbnail into -P, prints progress lines). Records every call; never touches the network."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.downloads: list[list[str]] = []
        self.videos: dict[str, dict] = {VID: info(), VID2: info(VID2, title="Second Video", subs=(), auto=("pl-orig",),
                                                                language="pl")}
        self.errors: dict[str, str] = {}
        self.download_error = ""
        self.video_bytes = b"\x00\x00\x00\x18ftypmp42" + b"x" * 4000
        self.on_download = None

    def meta(self, args, timeout, should_stop):
        self.calls.append(list(args))
        assert "--ignore-config" in args and "--skip-download" in args
        if "--load-info-json" in args:
            meta = json.loads(Path(args[args.index("--load-info-json") + 1]).read_text())
            folder = Path(args[args.index("-P") + 1])
            for key in args[args.index("--sub-langs") + 1].split(","):
                kind = "author" if "--write-subs" in args else "auto"
                (folder / f"{meta['id']}.{key}.srt").write_text(SRT.format(text=f"{kind} {key}"), encoding="utf-8")
            return 0, b"", ""
        vid = args[-1].rsplit("v=", 1)[-1]
        assert args[args.index("--") - 1] != "--" and args[-2] == "--"  # the address always after "--"
        if vid in self.errors:
            return 1, b"", self.errors[vid]
        return 0, json.dumps(self.videos[vid]).encode(), ""

    def download(self, args, on_line, should_stop):
        self.downloads.append(list(args))
        assert "--ignore-config" in args and "--skip-download" not in args and "--no-playlist" in args
        stage = Path(args[args.index("-P") + 1])
        assert stage.name.startswith(wl.STAGING)
        if self.on_download:
            self.on_download(stage, on_line, should_stop)
        if self.download_error:
            return 1, self.download_error
        on_line(f"{wl.PROGRESS_TAG} 137 2000 4000 NA 1048576\n")
        on_line(f"{wl.PROGRESS_TAG} 137 4000 4000 NA 1048576\n")
        (stage / "video.mp4").write_bytes(self.video_bytes)
        (stage / "video.f137.mp4.part").write_bytes(b"leftover")
        (stage / "thumbnail.jpg").write_bytes(jpeg())
        return 0, ""


def _queue_only(job_type, params=None, **kw):
    """``jobs.enqueue`` for these tests: the job row only, never handed to a lane (a worker thread another test left
    running would otherwise run the download or the summary next to the test's own call)."""
    with session_scope() as db:
        job = Job(type=job_type, status="queued", params_json=json.dumps(params or {}, sort_keys=True))
        db.add(job)
        db.flush()
        return job.id


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(jobs, "enqueue", _queue_only)
    f = FakeYtdlp()
    monkeypatch.setattr(vy, "_runner", f.meta)
    monkeypatch.setattr(vy, "MIN_GAP_S", 0.0)
    monkeypatch.setattr(wl, "_download_runner", f.download)
    return f


@contextmanager
def watch_library(libs, *, download=True):  # noqa: F811
    root = libs / "Watch later test"
    with session_scope() as db:
        row = db.scalar(select(Library).where(Library.kind == KIND_WATCH))
        if row is None:
            row = Library(name=wl.DEFAULT_NAME, path=str(root), kind=KIND_WATCH, sort_order=30)
            db.add(row)
        settings_store.set_setting(db, "watch_later_download", download)
        db.commit()
        lib_id = row.id
    root.mkdir(parents=True, exist_ok=True)
    try:
        yield root
    finally:
        with session_scope() as db:
            for item in db.scalars(select(TrashItem).where(TrashItem.watch_id.is_not(None))):
                db.delete(item)
            for v in db.scalars(select(WatchVideo)):
                db.delete(v)
            for job in db.scalars(select(Job).where(Job.type.in_((wl.JOB, wl.SUMMARY_JOB)))):
                db.delete(job)
            db.flush()
            row = db.get(Library, lib_id)
            if row is not None:
                db.delete(row)
            for key in ("watch_later_download", "watch_later_max_mb", "watch_later_prompt", "watch_later_style",
                        "_watch_later_cookies"):
                settings_store.set_setting(db, key, settings_store._defaults()[key])
            shutil.rmtree(settings_store.trash_dir(db) / wl.DEFAULT_NAME, ignore_errors=True)
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(wl.thumb_dir(), ignore_errors=True)
        wl.cookies_file().unlink(missing_ok=True)


@pytest.fixture
def lib(libs):  # noqa: F811
    with watch_library(libs) as root:
        yield root


class Ctx:
    job_id = 0

    def __init__(self):
        self.state = {"progress": 0, "total": 0, "message": None}
        self.messages: list[tuple[int, str]] = []

    def update(self, progress=None, total=None, message=None):
        if progress is not None:
            self.state["progress"] = progress
        if message:
            self.messages.append((self.state["progress"], message))

    def fail_item(self, item_id, error):
        pass


def _admin():
    from app.main import app

    return _client(app, "watch-admin", admin=True)


def _user():
    from app.main import app

    return _client(app, "watch-viewer", admin=False)


def _save(client, url=f"https://www.youtube.com/watch?v={VID}", **kw) -> dict:
    r = client.post("/api/watch-later", json={"url": url, **kw}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def _run(watch_id: int, ctx=None) -> str:
    with session_scope() as db:
        return wl.run_download(db, ctx or Ctx(), {"watch_id": watch_id})


# --- addresses ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url,expect", [
    (f"https://www.youtube.com/watch?v={VID}", (VID, None)),
    (f"https://youtube.com/watch?feature=share&v={VID}&t=30s", (VID, None)),
    (f"http://m.youtube.com/watch?v={VID}", (VID, None)),
    (f"https://youtu.be/{VID}?si=abc", (VID, None)),
    (f"https://www.youtube.com/shorts/{VID}", (VID, None)),
    (f"https://www.youtube.com/live/{VID}", (VID, None)),
    (f"https://www.youtube.com/watch?v={VID}&list=PLabcdefghijkl", (VID, wl.PLAYLIST_IGNORED)),
    (f"https://youtu.be/{VID}?list=PLabcdefghijkl", (VID, wl.PLAYLIST_IGNORED)),
])
def test_video_addresses(url, expect):
    assert wl.parse_url(url) == expect


@pytest.mark.parametrize("url,reason", [
    ("https://www.youtube.com/playlist?list=PLabcdefghijkl", wl.PLAYLIST_REFUSED),
    ("https://www.youtube.com/@example-workshop", wl.CHANNEL_REFUSED),
    ("https://www.youtube.com/channel/UCabcdefghijkl", wl.CHANNEL_REFUSED),
    (f"https://music.youtube.com/watch?v={VID}", wl.BAD_LINK),
    (f"https://example.com/redirect?to=//youtube.com/watch?v={VID}", wl.BAD_LINK),
    (f"https://evil.example/www.youtube.com/watch?v={VID}", wl.BAD_LINK),
    (f"https://www.youtube.com.evil.example/watch?v={VID}", wl.BAD_LINK),
    (f"ftp://www.youtube.com/watch?v={VID}", wl.BAD_LINK),
    (f"https://user:pw@www.youtube.com/watch?v={VID}", wl.BAD_LINK),
    (VID, wl.BAD_LINK),
    ("https://www.youtube.com/watch?v=short", wl.BAD_LINK),
    ("https://vimeo.com/12345", wl.BAD_LINK),
    ("https://www.youtube.com/embed/live_stream?channel=UCabcdefghijkl", wl.BAD_LINK),
    ("https://www.youtube.com/embed/videoseries?list=PLabcdefghijkl", wl.PLAYLIST_REFUSED),  # no video's id
])
def test_other_addresses_are_refused(url, reason):
    with pytest.raises(wl.WatchError) as exc:
        wl.parse_url(url)
    assert str(exc.value) == reason


def test_format_choice_prefers_h264_and_aac_up_to_the_quality():
    args = wl.format_args(1080)
    assert args[args.index("-S") + 1] == "lang,res:1080,vcodec:h264,acodec:aac"
    assert args[args.index("-f") + 1] == "bv*+ba/b" and args[args.index("--merge-output-format") + 1] == "mp4"


def test_settings_are_checked():
    assert wl.check_setting("watch_later_quality", "720") == 720
    with pytest.raises(ValueError):
        wl.check_setting("watch_later_quality", 1000)
    assert wl.check_setting("watch_later_max_mb", -5) == 0
    with pytest.raises(ValueError):
        wl.check_setting("watch_later_style", "cinema")
    assert wl.check_setting("watch_later_prompt", wl.DEFAULT_PROMPT) == ""
    assert wl.check_setting("watch_later_prompt", "  Mine  ") == "Mine"


# --- the download --------------------------------------------------------------------------------------------------

def test_save_downloads_into_a_folder_with_its_record(lib, fake):
    admin = _admin()
    got = _save(admin, quality=720)
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        assert v.status == "queued" and v.quality == 720 and v.path is None
        job = db.get(Job, got["job_id"])
        assert job.type == wl.JOB and json.loads(job.params_json) == {"watch_id": v.id}
    ctx = Ctx()
    assert _run(got["id"], ctx) == "Downloaded: How Tide Clocks Work"
    assert any("of" in m and "MB" in m for _p, m in ctx.messages)
    assert ctx.state["progress"] == 99
    # metadata asked with the format choice; the download from the metadata just read (no second page request)
    meta = fake.calls[0]
    assert "-J" in meta and meta[meta.index("-S") + 1] == "lang,res:720,vcodec:h264,acodec:aac"
    dl = fake.downloads[0]
    assert "--load-info-json" in dl and "--write-thumbnail" in dl and dl[dl.index("-S") + 1].endswith("acodec:aac")
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        folder = Path(v.path)
        assert v.status == "ready" and v.error is None and folder.parent.name == f"{v.saved_at:%Y}"
        assert folder.name.endswith(f"How Tide Clocks Work [{VID}]")
        assert sorted(p.name for p in folder.iterdir()) == ["subtitles.en.srt", "thumbnail.jpg", "video.mp4",
                                                            "watch.json"]
        assert v.channel == "Example Workshop" and v.upload_date == "2024-03-05" and v.language == "en"
        assert v.height == 1080 and v.vcodec == "avc1" and v.acodec == "mp4a" and v.file_size == len(fake.video_bytes)
        rec = json.loads((folder / "watch.json").read_text())
        assert rec["video_id"] == VID and rec["file"] == "video.mp4" and rec["subtitles"][0]["source"] == "youtube"
        text = (folder / "watch.json").read_text()
        assert "ip=" not in text and "media.example" not in text and "watch-admin" not in text  # no personal data
        assert not list(lib.glob(f"{wl.STAGING}*"))
        assert wl.thumbnail(v).is_file()  # the list's copy in the thumbnails cache
    shutil.rmtree(vy.work_dir(), ignore_errors=True)


def test_subtitles_in_the_video_language_auto_when_the_author_has_none(lib, fake):
    admin = _admin()
    got = _save(admin, url=f"https://youtu.be/{VID2}")
    _run(got["id"])
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        assert wl.subtitles_of(v) == [{"lang": "pl", "source": "youtube_auto", "file": "subtitles.pl.auto.srt"}]
        assert (Path(v.path) / "subtitles.pl.auto.srt").read_text() == SRT.format(text="auto pl-orig")


def test_duplicates_playlists_and_the_switch(lib, fake):
    admin = _admin()
    got = _save(admin, url=f"https://www.youtube.com/watch?v={VID}&list=PLabcdefghijkl")
    assert got["note"] == wl.PLAYLIST_IGNORED
    r = admin.post("/api/watch-later", json={"url": f"https://youtu.be/{VID}"}, headers=H)
    assert r.status_code == 409 and r.json()["existing"] == got["id"]
    assert _save(admin, url=f"https://youtu.be/{VID}", again=True)["id"] != got["id"]
    r = admin.post("/api/watch-later", json={"url": "https://www.youtube.com/playlist?list=PLabcdefghijkl"}, headers=H)
    assert r.status_code == 400 and r.json()["detail"] == wl.PLAYLIST_REFUSED
    r = admin.post("/api/watch-later", json={"url": f"https://youtu.be/{VID}", "quality": 999}, headers=H)
    assert r.status_code == 400
    # a user who is not an administrator never starts a download
    r = _user().post("/api/watch-later", json={"url": f"https://youtu.be/{VID2}"}, headers=H)
    assert r.status_code == 403
    with session_scope() as db:
        settings_store.set_setting(db, "watch_later_download", False)
        db.commit()
    r = admin.post("/api/watch-later", json={"url": f"https://youtu.be/{VID2}"}, headers=H)
    assert r.status_code == 400 and r.json()["detail"] == wl.DOWNLOAD_OFF
    with pytest.raises(jobs.JobRefused):
        _run(got["id"])  # a queued job after the switch went off: nothing is asked of YouTube
    assert fake.calls == [] and fake.downloads == []


def test_size_cap_and_free_space(lib, fake, monkeypatch):
    admin = _admin()
    with session_scope() as db:
        settings_store.set_setting(db, "watch_later_max_mb", 1)
        db.commit()
    got = _save(admin)
    with pytest.raises(jobs.JobRefused) as exc:
        _run(got["id"])
    assert "size cap" in str(exc.value) and fake.downloads == []  # refused before the download
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        assert v.status == "failed" and "size cap" in v.error and v.path is None
        settings_store.set_setting(db, "watch_later_max_mb", 0)
        db.commit()
    monkeypatch.setattr(wl.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**9, 10**9 - 1000, 1000))
    with pytest.raises(jobs.JobRefused) as exc:
        _run(got["id"])
    assert "free space" in str(exc.value)


def test_size_unknown_beforehand_is_stopped_while_downloading(lib, fake):
    admin = _admin()
    fake.videos[VID] = info(size=0)
    with session_scope() as db:
        settings_store.set_setting(db, "watch_later_max_mb", 1)
        db.commit()

    def grow(stage, on_line, should_stop):
        (stage / "video.f137.mp4.part").write_bytes(b"x" * 100)
        on_line(f"{wl.PROGRESS_TAG} 137 {3 * wl.MB} NA NA 1000\n")  # raises Killed("size"): the run is killed

    fake.on_download = grow
    got = _save(admin)
    with pytest.raises(jobs.JobRefused):
        _run(got["id"])
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        assert v.status == "failed" and "size cap" in v.error
    assert not list(lib.glob(f"{wl.STAGING}*")) and not list(lib.rglob("*.part"))  # the staging folder went


def test_stop_removes_the_partial_files(lib, fake, monkeypatch):
    admin = _admin()
    got = _save(admin)

    def stopped(stage, on_line, should_stop):
        (stage / "video.f137.mp4.part").write_bytes(b"x" * 100)
        raise wl.Killed("stop")

    fake.on_download = stopped
    monkeypatch.setattr(jobs, "stop_requested", lambda ctx: True)
    with pytest.raises(jobs.JobStopped):
        _run(got["id"])
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        assert v.status == "stopped" and v.error == jobs.STOPPED_BY_OWNER and v.path is None
    assert not list(lib.glob(f"{wl.STAGING}*"))
    # Retry queues it again
    r = admin.post(f"/api/watch-later/{got['id']}/retry", headers=H)
    assert r.status_code == 200 and r.json()["job_id"]


def test_youtube_errors_are_reasons(lib, fake):
    admin = _admin()
    fake.errors[VID] = "ERROR: [youtube] Aa1Bb2Cc3Dd: Private video. Sign in if you've been granted access"
    got = _save(admin)
    with pytest.raises(jobs.JobRefused) as exc:
        _run(got["id"])
    assert str(exc.value) == vy.PRIVATE
    fake.errors.clear()
    fake.videos[VID] = info(live="is_live")
    with pytest.raises(jobs.JobRefused) as exc:
        _run(got["id"])
    assert str(exc.value) == wl.LIVE_REFUSED
    fake.videos[VID] = info()
    fake.download_error = "ERROR: unable to download video data: HTTP Error 403: Forbidden"
    with pytest.raises(jobs.JobRefused):
        _run(got["id"])
    assert not list(lib.glob(f"{wl.STAGING}*"))


def test_startup_marks_cut_off_downloads_and_clears_staging(lib, fake):
    admin = _admin()
    got = _save(admin)
    (lib / f"{wl.STAGING}abc").mkdir()
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        v.status = "downloading"
        db.get(Job, got["job_id"]).status = "interrupted"
        db.commit()
        assert wl.recover(db) == 1
        v = db.get(WatchVideo, got["id"])
        assert v.status == "stopped" and v.error == wl.INTERRUPTED
    assert not (lib / f"{wl.STAGING}abc").exists()


# --- the API --------------------------------------------------------------------------------------------------------

def test_list_detail_stream_subtitles_and_states(lib, fake):
    admin = _admin()
    got = _save(admin)
    _run(got["id"])
    pending = _save(admin, url=f"https://youtu.be/{VID2}")  # not downloaded yet
    page = admin.get("/api/watch-later", headers=H).json()
    assert [i["id"] for i in page["items"]] == [pending["id"], got["id"]]  # newest first
    row = page["items"][1]
    assert row["short"].startswith("A short tour of tide clocks. Second line") and "https" not in row["short"]
    assert row["thumb_url"] and row["status"] == "ready" and page["can_save"] and page["style"] == "study"
    assert page["items"][0]["status"] == "queued"
    user = _user()
    seen = user.get("/api/watch-later", headers=H).json()
    assert [i["id"] for i in seen["items"]] == [got["id"]] and not seen["can_save"]  # downloads are the admins'
    assert user.get(f"/api/watch-later/{pending['id']}", headers=H).status_code == 404
    detail = user.get(f"/api/watch-later/{got['id']}", headers=H).json()
    assert detail["subtitles"][0]["lang"] == "en" and detail["video_url"] and detail["path"] is None
    assert user.get(detail["thumb_url"], headers=H).headers["content-type"] == "image/jpeg"
    r = user.get(detail["video_url"], headers={**H, "Range": "bytes=0-9"})
    assert r.status_code == 206 and r.content == fake.video_bytes[:10]
    vtt = user.get(detail["subtitles"][0]["url"], headers=H)
    assert vtt.text.startswith("WEBVTT") and "00:00:01.000 --> 00:00:02.000" in vtt.text
    srt = user.get(detail["subtitles"][0]["srt_url"], headers=H)
    assert srt.text == SRT.format(text="author en") and VID in srt.headers["content-disposition"]
    dl = user.get(detail["download_url"], headers=H)
    assert dl.content == fake.video_bytes and "attachment" in dl.headers["content-disposition"]
    # position and watched per user
    r = user.post(f"/api/watch-later/{got['id']}/progress", json={"lesson": 0, "position": 42.5}, headers=H)
    assert r.json() == {"position": 42.5, "completed": False, "updated_at": r.json()["updated_at"]}
    assert user.put(f"/api/watch-later/{got['id']}/state", json={"watched": True}, headers=H).json()["watched"]
    assert user.get("/api/watch-later?filter=unwatched", headers=H).json()["items"] == []
    assert [i["id"] for i in admin.get("/api/watch-later?filter=unwatched", headers=H).json()["items"]][-1] == got["id"]
    assert admin.get("/api/watch-later?q=tide", headers=H).json()["total"] == 1
    m3u = user.get(f"/api/watch-later/{got['id']}/playlist.m3u?origin=http://x", headers=H).text
    signed = m3u.strip().splitlines()[-1]
    assert "/api/wlater/" in signed and user.get(signed.replace("http://x", ""), headers=H).content == fake.video_bytes


def test_trash_restore_and_delete_for_good(lib, fake):
    admin = _admin()
    got = _save(admin)
    _run(got["id"])
    assert _user().delete(f"/api/watch-later/{got['id']}", headers=H).status_code == 403
    with session_scope() as db:
        folder = Path(db.get(WatchVideo, got["id"]).path)
    r = admin.delete(f"/api/watch-later/{got['id']}", headers=H)
    assert r.status_code == 200 and r.json()["trash_id"] and not folder.exists()
    assert admin.get(f"/api/watch-later/{got['id']}", headers=H).status_code == 404
    r = admin.post(f"/api/trash/{r.json()['trash_id']}/restore", headers=H)
    assert r.status_code == 200 and r.json()["watch_id"] == got["id"] and folder.is_dir()
    tid = admin.delete(f"/api/watch-later/{got['id']}", headers=H).json()["trash_id"]
    with session_scope() as db:
        item = db.get(TrashItem, tid)
        trash.delete_item(db, item)
        db.commit()
        assert db.get(WatchVideo, got["id"]) is None
    # a row never downloaded is simply removed
    failed = _save(admin, url=f"https://youtu.be/{VID2}")
    with session_scope() as db:
        db.get(WatchVideo, failed["id"]).status = "failed"
        db.get(WatchVideo, failed["id"]).job_id = None
        db.commit()
    assert admin.delete(f"/api/watch-later/{failed['id']}", headers=H).json() == {"ok": True, "trash_id": None}


def test_scan_rebuilds_rows_from_the_record(lib, fake):
    admin = _admin()
    got = _save(admin)
    _run(got["id"])
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        folder, uid = Path(v.path), v.uid
        db.delete(v)
        db.commit()
        library = db.scalar(select(Library).where(Library.kind == KIND_WATCH))
        stats = wl.scan_library(db, library)
        assert stats["new_or_changed"] == 1
        v = db.scalar(select(WatchVideo).where(WatchVideo.uid == uid))
        assert v.status == "ready" and v.video_id == VID and v.title == "How Tide Clocks Work" and v.file_name == "video.mp4"
        # moved by hand: the row follows its uid
        moved = lib / "elsewhere" / folder.name
        moved.parent.mkdir()
        folder.rename(moved)
        wl.scan_library(db, library)
        v2 = db.scalar(select(WatchVideo).where(WatchVideo.uid == uid))
        assert v2.id == v.id and v2.path == str(moved) and not v2.missing


def test_browsing_reads_no_library_file(lib, fake, monkeypatch):
    """The list and the detail read the database only (the thumbnail comes from the thumbnails cache)."""
    admin = _admin()
    got = _save(admin)
    _run(got["id"])
    real_open, real_stat = open, os.stat
    root = str(lib)

    def guard_open(file, *a, **kw):
        assert not str(file).startswith(root), file
        return real_open(file, *a, **kw)

    def guard_stat(path, *a, **kw):
        assert not str(path).startswith(root), path
        return real_stat(path, *a, **kw)

    monkeypatch.setattr("builtins.open", guard_open)
    monkeypatch.setattr(os, "stat", guard_stat)
    assert admin.get("/api/watch-later", headers=H).status_code == 200
    detail = admin.get(f"/api/watch-later/{got['id']}", headers=H)
    assert detail.status_code == 200
    assert admin.get(detail.json()["thumb_url"], headers=H).status_code == 200


# --- cookies --------------------------------------------------------------------------------------------------------

COOKIES = ("# Netscape HTTP Cookie File\n"
           ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tPREF\tf6=40000000\n"
           "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1999999999\tSID\tinvented-value-1\n"
           ".google.com\tTRUE\t/\tTRUE\t1999999999\tNID\tinvented-value-2\n"
           ".bank.example\tTRUE\t/\tTRUE\t1999999999\tsession\tnot-for-youtube\n")


def test_cookies_are_filtered_private_and_used_through_a_copy(lib, fake):
    admin = _admin()
    r = admin.put("/api/watch-later-admin/cookies", json={"text": "not a cookie file"}, headers=H)
    assert r.status_code == 400
    r = admin.put("/api/watch-later-admin/cookies", json={"text": COOKIES}, headers=H)
    assert r.status_code == 200 and r.json()["cookies"]["lines"] == 3 and "invented" not in r.text
    path = wl.cookies_file()
    assert oct(path.stat().st_mode & 0o777) == "0o600" and "bank.example" not in path.read_text()
    status = admin.get("/api/watch-later-admin", headers=H).json()
    assert status["cookies"]["present"] and "invented" not in json.dumps(status) and status["ytdlp"]
    assert _user().get("/api/watch-later-admin", headers=H).status_code == 403
    got = _save(admin)
    _run(got["id"])
    used = [c for c in fake.calls + fake.downloads if "--cookies" in c]
    assert used and all(Path(c[c.index("--cookies") + 1]) != path for c in used)  # a copy, never the file itself
    assert not list(vy.work_dir().rglob(".cookies-*")) if vy.work_dir().exists() else True
    assert admin.delete("/api/watch-later-admin/cookies", headers=H).json()["cookies"]["present"] is False
    assert not path.exists()


# --- the AI summary -------------------------------------------------------------------------------------------------

def test_transcript_collapses_rolling_captions():
    srt = ("1\n00:00:01,000 --> 00:00:02,000\nhello there\n\n2\n00:00:02,000 --> 00:00:03,000\nhello there\nhow are\n\n"
           "3\n00:00:03,000 --> 00:00:04,000\nhow are you\n\n4\n00:00:04,000 --> 00:00:05,000\n<c>fine</c> thanks\n")
    assert wl.transcript(srt) == "hello there\nhow are you\nfine thanks"


def test_transcript_keeps_spoken_numbers_and_leaves_out_what_is_not_spoken():
    vtt = ("WEBVTT\nKind: captions\nLanguage: en\n\nNOTE made by hand\nin two lines\n\nSTYLE\n::cue { color: red }\n\n"
           "intro\n00:01.000 --> 00:02.000 align:start\nIt was\n\n00:02.000 --> 00:03.000\n1984\nNOTE that well\n\n"
           "7\n01:00:03.000 --> 01:00:04.000\nshe plays the piano\nno\n")
    assert wl.transcript(vtt) == "It was\n1984\nNOTE that well\nshe plays the piano\nno"
    srt = "\ufeff1\r\n00:00:01,000 --> 00:00:02,000\r\n42\r\n\r\n2\r\n00:00:02,000 --> 00:00:03,000\r\nwas the answer\r\n"
    assert wl.transcript(srt) == "42\nwas the answer"


def test_chunks_cover_the_whole_text():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(400))
    parts = wl.chunks(text, 2000)
    assert len(parts) > 5 and all(len(p) <= 2000 for p in parts)
    assert "\n".join(parts) == text


def test_summary_map_reduce_covers_every_part(lib, fake, monkeypatch):
    from app.services import ai

    admin = _admin()
    got = _save(admin)
    _run(got["id"])
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        long = "".join(f"{i}\n00:00:{i % 60:02d},000 --> 00:00:{i % 60:02d},500\nsentence number {i} " + "y" * 80 + "\n\n"
                       for i in range(1, 800))
        (Path(v.path) / "subtitles.en.srt").write_text(long, encoding="utf-8")
    asked = []

    def fake_ask(settings, prompt, cover, system=None, schema=None):
        asked.append((prompt, system, schema))
        if schema is wl.NOTES_SCHEMA:
            return {"notes": "- notes of " + prompt.split("Transcript part ", 1)[-1][:6]}
        return {"summary": "## Overview\nAll of it."}

    monkeypatch.setattr(ai, "_ask", fake_ask)
    monkeypatch.setattr(wl, "CHUNK_CHARS", {"local": 5000, "default": 5000})
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, p=None, lang="en": [{"ai_provider": "anthropic"}])
    r = admin.post(f"/api/watch-later/{got['id']}/summary", json={"prompt": "My own prompt", "language": "pl",
                                                                  "save_default": True}, headers=H)
    assert r.status_code == 200, r.text
    with session_scope() as db:
        job = db.get(Job, r.json()["job_id"])
        assert job.type == wl.SUMMARY_JOB and wl.SUMMARY_JOB in jobs.AI_LANE
        assert settings_store.get_setting(db, "watch_later_prompt") == "My own prompt"
        out = wl.run_summary(db, Ctx(), json.loads(job.params_json))
    assert out == "Summary: How Tide Clocks Work"
    notes = [a for a in asked if a[2] is wl.NOTES_SCHEMA]
    final = [a for a in asked if a[2] is wl.SUMMARY_SCHEMA]
    assert len(notes) >= 10 and len(final) == 1
    assert "sentence number 1 " in notes[0][0] and "sentence number 799 " in notes[-1][0] or any(
        "sentence number 799 " in n[0] for n in notes)  # the end of the video is read too
    assert final[0][0].startswith("My own prompt") and "Polish" in final[0][1]
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        assert v.summary_md == "## Overview\nAll of it." and v.summary_prompt == "My own prompt" and v.summary_lang == "pl"
        assert (Path(v.path) / "summary.md").read_text() == v.summary_md
        assert json.loads((Path(v.path) / "watch.json").read_text())["summary"]["prompt"] == "My own prompt"
    detail = admin.get(f"/api/watch-later/{got['id']}", headers=H).json()
    assert "<h2>Overview</h2>" in detail["summary"]["html"]
    md = admin.get(f"/api/watch-later/{got['id']}/summary.md", headers=H)
    assert md.text.startswith("# How Tide Clocks Work") and "All of it." in md.text
    assert admin.get("/api/watch-later-prompt", headers=H).json()["prompt"] == "My own prompt"
    assert _user().post(f"/api/watch-later/{got['id']}/summary", json={"prompt": "x"}, headers=H).status_code == 403


def test_a_summary_is_kept_when_the_folder_cannot_be_written_to(lib, fake, monkeypatch):
    """The AI was paid for its answer; the file next to the video is the copy."""
    from app.services import ai, atomic

    got = _save(_admin())
    _run(got["id"])
    monkeypatch.setattr(ai, "_ask", lambda *_a, **_kw: {"summary": "## Overview\nAll of it."})
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, p=None, lang="en": [{"ai_provider": "anthropic"}])
    monkeypatch.setattr(atomic, "write_bytes", _no_space)
    with session_scope() as db:
        assert wl.run_summary(db, Ctx(), {"watch_id": got["id"]}) == "Summary: How Tide Clocks Work"
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        assert v.summary_md == "## Overview\nAll of it." and not (Path(v.path) / "summary.md").exists()


def _no_space(*_a, **_kw):
    raise OSError(errno.ENOSPC, "No space left on device")


def test_a_disk_that_is_away_is_named(lib, fake):
    """It was "no subtitles to summarise", and for a download "see the log"."""
    got = _save(_admin())
    _run(got["id"])
    other = _save(_admin(), f"https://youtu.be/{VID2}")
    disk = lib.rename(lib.with_name(lib.name + " (disk)"))
    try:
        with session_scope() as db, pytest.raises(jobs.JobRefused, match="disk of this library is not there"):
            wl.run_summary(db, Ctx(), {"watch_id": got["id"]})
        with pytest.raises(jobs.JobRefused, match="disk of this library is not there"):
            _run(other["id"])
        with session_scope() as db:
            v = db.get(WatchVideo, other["id"])
            assert (v.status, v.error) == ("failed", library_disk.REASON)
    finally:
        disk.rename(lib)


def test_job_rules():
    assert wl.JOB in jobs.MEDIA_LANE and wl.JOB in jobs.STOPPABLE and wl.JOB in jobs.HANDLERS
    assert wl.JOB not in jobs.AUTO_RESUME and wl.JOB not in jobs.FILE_CHANGING
    assert wl.SUMMARY_JOB in jobs.AI_LANE and wl.SUMMARY_JOB not in jobs.AUTO_RESUME
    assert wl.SUMMARY_JOB not in jobs.BACKGROUND_AI_JOBS


def test_nothing_runs_on_its_own(lib, fake, monkeypatch):
    """A scan, a page view and the list never ask YouTube or queue a download."""
    queued = []
    real = jobs.enqueue
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append(t) or real(t, p, **kw))
    with session_scope() as db:
        library = db.scalar(select(Library).where(Library.kind == KIND_WATCH))
        wl.scan_library(db, library)
    _admin().get("/api/watch-later", headers=H)
    assert wl.JOB not in queued and fake.calls == [] and fake.downloads == []


def test_admin_library_add_switches_downloads_on_and_is_always_managed(libs, tmp_path):  # noqa: F811
    admin = _admin()
    with session_scope() as db:
        assert db.scalar(select(Library).where(Library.kind == KIND_WATCH)) is None
        settings_store.set_setting(db, "watch_later_download", False)
        db.commit()
    r = admin.post("/api/admin/libraries", json={"name": "Later", "path": str(libs / "Later x"), "kind": "watch_later",
                                                  "mode": "in_place"}, headers=H)
    assert r.status_code == 400
    r = admin.post("/api/admin/libraries", json={"name": "Later", "path": str(libs / "Later x"), "kind": "watch_later"},
                   headers=H)
    assert r.status_code == 200, r.text
    try:
        with session_scope() as db:
            assert settings_store.get_setting(db, "watch_later_download") is True
        r = admin.post("/api/admin/libraries", json={"name": "Later 2", "path": str(libs / "Later y"),
                                                      "kind": "watch_later"}, headers=H)
        assert r.status_code == 400 and r.json()["detail"] == wl.ONE_LIBRARY
    finally:
        with session_scope() as db:
            for row in db.scalars(select(Library).where(Library.kind == KIND_WATCH)):
                db.delete(row)
            settings_store.set_setting(db, "watch_later_download", False)
        shutil.rmtree(libs / "Later x", ignore_errors=True)


# --- the setup wizard's experimental question ------------------------------------------------------------------------

WIZARD = r'''
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
result["prefill"] = client.get("/api/setup/status").json()["prefills"]["watch_later_path"]
'''


def test_wizard_yes_makes_the_library_switches_downloads_on_and_keeps_the_style(tmp_path):
    from tests.test_setup_wizard import FINISH, run_fresh

    out = run_fresh(tmp_path, FINISH + WIZARD + r'''
r = client.post("/api/setup/finish", json=finish_body(watch_later={"enabled": True, "style": "cinema"}), headers=H)
result["bad"] = r.status_code
r = client.post("/api/setup/finish", json=finish_body(watch_later={"enabled": True, "style": "video"}), headers=H)
result["finish"] = [r.status_code, r.text[:300]]
result["libraries"] = libraries()
with session_scope() as db:
    result["modes"] = {l.kind: l.mode for l in db.query(Library).all()}
    result["download"] = settings_store.get_setting(db, "watch_later_download")
    result["style"] = settings_store.get_setting(db, "watch_later_style")
''')
    lib = str(tmp_path / "library")
    assert out["prefill"] == lib + "/YouTube" == lib + "/" + wl.DEFAULT_FOLDER  # 1.4: "Watch later"
    assert out["bad"] == 400
    assert out["finish"][0] == 200, out["finish"]
    assert ["YouTube", lib + "/YouTube", "watch_later", False] in out["libraries"]  # the name in the menu
    assert out["modes"]["watch_later"] == "managed"
    assert out["download"] is True and out["style"] == "video"


def test_wizard_no_or_not_asked_makes_nothing_and_downloads_stay_off(tmp_path):
    from tests.test_setup_wizard import FINISH, run_fresh

    out = run_fresh(tmp_path, FINISH + WIZARD + r'''
libs_in = finish_body()["libraries"] + [{"kind": "watch_later", "name": "YouTube", "path": lib + "/YouTube",
                                         "enabled": True}]
r = client.post("/api/setup/finish", json=finish_body(libraries=libs_in, watch_later={"enabled": False}), headers=H)
result["finish"] = [r.status_code, r.text[:300]]
result["libraries"] = libraries()
result["folders"] = sorted(p.name for p in LIB.iterdir())
with session_scope() as db:
    result["download"] = settings_store.get_setting(db, "watch_later_download")
''')
    assert out["finish"][0] == 200, out["finish"]
    assert not [row for row in out["libraries"] if row[2] == "watch_later"]
    assert "YouTube" not in out["folders"] and out["download"] is False


def test_a_record_cannot_point_outside_its_folder(lib, fake):
    """``watch.json`` is a file on disk: names in it are taken only as the app writes them."""
    admin = _admin()
    got = _save(admin)
    _run(got["id"])
    with session_scope() as db:
        v = db.get(WatchVideo, got["id"])
        folder = Path(v.path)
        rec = json.loads((folder / "watch.json").read_text())
        rec["file"] = "../../outside.mp4"
        rec["subtitles"] = [{"lang": "en", "source": "youtube", "file": "../watch.json"},
                            {"lang": "en", "source": "youtube", "file": "subtitles.en.srt"}]
        rec["thumbnail"] = "../../secret.jpg"
        (folder / "watch.json").write_text(json.dumps(rec))
        library = db.scalar(select(Library).where(Library.kind == KIND_WATCH))
        wl.scan_library(db, library, force=True)
        v = db.get(WatchVideo, got["id"])
        assert v.file_name == "video.mp4" and v.thumb_name == "thumbnail.jpg"
        assert [s["file"] for s in wl.subtitles_of(v)] == ["subtitles.en.srt"]
        v.file_name = "../outside.mp4"
        with pytest.raises(FileNotFoundError):
            wl.video_file(v)
        db.rollback()


def test_a_download_stopped_while_it_waits_frees_its_row(lib, fake):
    """The jobs dock's Stop on a queued download ends the job without its handler: the row says so at once, and
    Retry and Remove work (not a row stuck at "queued")."""
    admin = _admin()
    got = _save(admin)
    assert jobs.request_stop(got["job_id"]) == jobs.STOPPED
    row = next(i for i in admin.get("/api/watch-later", headers=H).json()["items"] if i["id"] == got["id"])
    assert row["status"] == "stopped" and row["error"] == jobs.STOPPED_BY_OWNER
    r = admin.post(f"/api/watch-later/{got['id']}/retry", headers=H)
    assert r.status_code == 200 and r.json()["job_id"]
    assert jobs.request_stop(r.json()["job_id"]) == jobs.STOPPED
    assert admin.delete(f"/api/watch-later/{got['id']}", headers=H).json() == {"ok": True, "trash_id": None}


def test_the_stall_timer_waits_for_ffmpeg_while_it_merges(monkeypatch):
    """yt-dlp prints nothing while ffmpeg merges the parts: after a "[Merger]" line the run is not killed for silence."""
    monkeypatch.setattr(wl, "STALL_S", 0.5)
    lines = []
    code, _err = wl._run_download_cmd([sys.executable, "-c", "import time; print('[Merger] Merging formats', flush=True); "
                                       "time.sleep(2); print('done', flush=True)"], lines.append, None)
    assert code == 0 and [x.strip() for x in lines] == ["[Merger] Merging formats", "done"]
    with pytest.raises(wl.Killed) as exc:
        wl._run_download_cmd([sys.executable, "-c", "import time; print('x', flush=True); time.sleep(3)"],
                             lines.append, None)
    assert exc.value.reason == "stall"


# --- 1.5: the section is called "YouTube" -------------------------------------------------------------------------

def _rename_run(name: str) -> str:
    """The library's name after the start migrations ran with ``name`` stored and the done marker gone."""
    from sqlalchemy import delete

    from app import migrations
    from app.db import get_engine
    from app.models import Setting

    with session_scope() as db:
        db.execute(delete(Setting).where(Setting.key == migrations.YOUTUBE_NAME_MIGRATION))
        db.scalar(select(Library).where(Library.kind == KIND_WATCH)).name = name
    migrations.run(get_engine())
    with session_scope() as db:
        return db.scalar(select(Library).where(Library.kind == KIND_WATCH)).name


def test_the_old_default_name_becomes_youtube_once_and_the_folder_stays(lib):
    from app import migrations
    from app.db import get_engine

    assert _rename_run("Watch later") == "YouTube" == wl.DEFAULT_NAME
    with session_scope() as db:
        row = db.scalar(select(Library).where(Library.kind == KIND_WATCH))
        assert row.path == str(lib) and lib.is_dir()  # only the row's name: nothing on disk moved
        row.name = "Watch later"  # an administrator's own choice after the migration ran
    migrations.run(get_engine())  # once: the marker keeps it
    with session_scope() as db:
        assert db.scalar(select(Library).where(Library.kind == KIND_WATCH)).name == "Watch later"


def test_a_name_the_administrator_chose_is_kept(lib):
    assert _rename_run("Later videos") == "Later videos"
    assert _rename_run("watch later") == "watch later"  # only the exact default


def test_no_rename_when_another_library_is_called_youtube_already(lib, libs):  # noqa: F811
    with session_scope() as db:
        other = Library(name="Youtube", path=str(libs / "Youtube clips"), kind="video", sort_order=31)
        db.add(other)
        db.flush()
        other_id = other.id
    try:
        assert _rename_run("Watch later") == "Watch later"
    finally:
        with session_scope() as db:
            db.delete(db.get(Library, other_id))
