"""Podcasts: an optional library kind. One folder = one podcast, its audio and video files = the episodes (an audio
and a video file of the same name are one episode); episode order from dates / numbers / names; per-user progress,
listened marks and order; "Extract the audio" (stream copy or AAC, checked by ffprobe, never over a file, nothing left
behind on a failure); "Delete the video, keep the audio" only for a verified extract, through the trash; Dump intake;
trash; M3U; uploads; the setup wizard's optional kind; the library move's path list."""

import shutil
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Library, Podcast, PodcastExtract, PodcastProgress, TrashItem
from app.services import podcasts, scanner, trash
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402
import videofiles  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg is not installed")


@pytest.fixture(scope="module", autouse=True)
def _leave_no_trace():
    """Other test files expect the shared database and library folder without this file's rows (an extra library
    shifted the ids they remember): the podcast library, its podcasts, trash items and folders go afterwards."""
    yield
    from app.config import get_config

    with session_scope() as db:
        for item in db.scalars(select(TrashItem).where(TrashItem.podcast_id.is_not(None))):
            db.delete(item)
        for p in db.scalars(select(Podcast)):
            db.delete(p)
        db.flush()
        for lib in db.scalars(select(Library).where(Library.kind == "podcast")):
            db.delete(lib)
    root = get_config().library_dir
    for folder in (root / "Podcasts", root / "Dump" / "Podcasts"):
        shutil.rmtree(folder, ignore_errors=True)


def _app():
    from app.main import app

    return app


def _admin():
    return _client(_app(), "podcast-admin", admin=True)


def _reader():
    return _client(_app(), "podcast-reader", admin=False)


def _other_reader():
    return _client(_app(), "podcast-reader-2", admin=False)


def _podcast_lib(db, libs) -> Library:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == "podcast"))
    if lib is None:
        lib = Library(name="Podcasts", path=str(libs / "Podcasts"), kind="podcast", sort_order=8)
        db.add(lib)
        db.flush()
    Path(lib.path).mkdir(parents=True, exist_ok=True)
    return lib


def _dump(db) -> Library:
    return db.scalar(select(Library).where(Library.is_dump.is_(True)))


def _row(db, path: Path) -> Podcast:
    return db.scalar(select(Podcast).where(Podcast.path == str(path)))


def _show(root: Path, name: str, *, talk: bool = False) -> Path:
    """Three episodes: two audio files with dates in their names, one video (with sound when ``talk``), the video's
    date the newest."""
    folder = root / name
    audiofiles.make_mp3(folder / "2024-01-05 Pilot.mp3", 2.0, title="Pilot", artist="Ann Host")
    audiofiles.make_mp3(folder / "2024-02-10 Second Talk.mp3", 2.0)
    if talk:
        videofiles.make_talk(folder / "2024-03-15 Studio Visit.mp4", 3.0, "aac")
    else:
        videofiles.make_video(folder / "2024-03-15 Studio Visit.mp4")
    return folder


def _library_show(libs, name: str, *, talk: bool = False) -> int:  # noqa: F811
    with session_scope() as db:
        lib = _podcast_lib(db, libs)
        folder = _show(Path(lib.path), name, talk=talk)
        scanner.scan_library(db, lib)
        db.commit()
        return _row(db, folder).id


class Ctx:
    """A stand-in job context (a direct call never steps aside)."""
    job_id = None

    def __init__(self):
        self.failed: list[dict] = []
        self.state: dict = {}

    def update(self, progress=None, total=None, message=None):
        self.state.update({k: v for k, v in (("progress", progress), ("total", total), ("message", message))
                           if v is not None})

    def fail_item(self, item_id, error):
        self.failed.append({"id": item_id, "error": str(error)})


# --- recognising podcasts and episodes --------------------------------------------------------------------------

def test_one_folder_is_one_podcast_audio_and_video_of_one_name_are_one_episode(tmp_path):
    root = tmp_path / "Podcasts"
    show = _show(root, "Example Show")
    audiofiles.make_mp3(show / "2024-03-15 Studio Visit.m4a", 1.0)  # the video's own audio: the same episode
    (show / "cover.jpg").write_bytes(b"\xff\xd8 not really a picture")
    (show / "notes.txt").write_text("show notes", encoding="utf-8")
    other = root / "Another Show"
    audiofiles.make_mp3(other / "Episode 1.mp3", 1.0)
    audiofiles.make_mp3(other / "Bonus" / "Extra 1.mp3", 1.0)  # a subfolder with episodes: a podcast of its own
    audiofiles.make_mp3(root / "loose.mp3", 1.0)  # at the top of the library: no podcast
    units = {u.path.relative_to(root).as_posix(): u for u in podcasts.discover(root)}
    assert set(units) == {"Example Show", "Another Show", "Another Show/Bonus"}
    eps = {e.key: e for e in units["Example Show"].episodes}
    assert set(eps) == {"2024-01-05 Pilot", "2024-02-10 Second Talk", "2024-03-15 Studio Visit"}
    both = eps["2024-03-15 Studio Visit"]
    assert both.audio[0].name.endswith(".m4a") and both.video[0].name.endswith(".mp4")
    assert units["Example Show"].exclusive and not units["Another Show"].exclusive


def test_two_files_of_one_kind_and_name_stay_two_episodes(tmp_path):
    files = []
    for name in ("Talk.mp3", "talk.ogg", "Talk.mkv"):
        (tmp_path / name).write_bytes(b"x")
        files.append((tmp_path / name, (tmp_path / name).stat()))
    eps = podcasts.pair_files(files)
    assert sorted((e.key, bool(e.audio), bool(e.video)) for e in eps) == [
        ("Talk", True, True), ("talk.ogg", True, False)]


@pytest.mark.parametrize("name, number, date", [
    ("2024-05-01 Title", None, "2024-05-01"),
    ("Title 20240501", None, "2024-05-01"),
    ("01.05.2024 Title", None, "2024-05-01"),
    ("Episode 12 - Title", 12, None),
    ("Ep. 7 Guests", 7, None),
    ("Odcinek 3", 3, None),
    ("#42 Talk", 42, None),
    ("S02E05 Talk", 2005, None),
    ("015 - Title", 15, None),
    ("2024-05-01 Episode 9", 9, "2024-05-01"),  # the date is never read as a number
    ("Talk about things", None, None),
    ("2024-13-45 not a date", None, None),
])
def test_episode_numbers_and_dates_from_names(name, number, date):
    assert podcasts.number_in(name) == number
    assert podcasts.date_in(name)[0] == date


def test_order_rules_dates_then_numbers_then_names_then_file_dates():
    rows = [{"key": "b", "date": "2024-02-01", "number": 1}, {"key": "a", "date": "2024-03-01", "number": 2},
            {"key": "c", "date": "2024-01-01", "number": 3}]
    ordered, rule = podcasts.order_episodes(rows)
    assert rule == "date" and [r["key"] for r in ordered] == ["c", "b", "a"]
    rows = [{"key": "Ep 10", "date": None, "number": 10}, {"key": "Ep 2", "date": "2024-01-01", "number": 2}]
    ordered, rule = podcasts.order_episodes(rows)
    assert rule == "number" and [r["key"] for r in ordered] == ["Ep 2", "Ep 10"]
    rows = [{"key": "Part 10 x", "date": None, "number": None}, {"key": "Part 9 y", "date": None, "number": None},
            {"key": "Intro", "date": None, "number": None}]
    ordered, rule = podcasts.order_episodes(rows)
    assert rule == "name" and [r["key"] for r in ordered] == ["Intro", "Part 9 y", "Part 10 x"]
    rows = [{"key": "Zeta", "date": None, "number": None, "mtime": 1.0},
            {"key": "Alpha", "date": None, "number": None, "mtime": 2.0}]
    ordered, rule = podcasts.order_episodes(rows)
    assert rule == "file_date" and [r["key"] for r in ordered] == ["Zeta", "Alpha"]


def test_scan_reads_a_podcast_with_audio_and_video_episodes(libs):  # noqa: F811
    pid = _library_show(libs, "Zscan Show")
    with session_scope() as db:
        p = db.get(Podcast, pid)
        assert p.title == "Zscan Show" and p.author == "Ann Host" and p.episode_count == 3
        assert p.order_rule == "date"
        assert [e.title for e in p.episodes] == ["Pilot", "Second Talk", "Studio Visit"]  # oldest first
        assert p.episodes[2].video_rel == "2024-03-15 Studio Visit.mp4" and p.episodes[2].audio_rel is None
        assert p.episodes[0].audio_duration > 1.5 and p.episodes[2].video_duration == pytest.approx(30, abs=1)
        assert p.episodes[0].date == "2024-01-05"
        assert podcasts.cover_file(pid).is_file()  # the drawn placeholder
        stamp = p.stamp
        lib = p.library
        assert scanner.scan_library(db, lib)["new_or_changed"] == 0  # nothing changed: nothing read
        assert db.get(Podcast, pid).stamp == stamp


def test_podcast_libraries_hold_no_comics_and_the_dump_area_is_the_podcasts(libs):  # noqa: F811
    with session_scope() as db:
        lib = _podcast_lib(db, libs)
        dump = _dump(db)
        assert scanner.library_exts(lib) == set()
        pdf = Path(dump.path) / "Podcasts" / "Some Show" / "notes.pdf"
        assert podcasts.in_area(dump, pdf) and not scanner.is_library_file(dump, pdf)
        assert not podcasts.in_area(dump, Path(dump.path) / "Comics" / "x.cbz")


# --- API: lists, detail, progress per user, order, listened, authorisation --------------------------------------

def test_detail_lists_episodes_newest_first_and_streams_both_kinds(libs):  # noqa: F811
    pid = _library_show(libs, "Zapi Show")
    reader = _reader()
    d = reader.get(f"/api/podcasts/{pid}").json()
    assert d["path"] is None and d["oldest_first"] is False and len(d["episodes"]) == 3
    video = d["episodes"][2]
    assert video["video"]["mime"] == "video/mp4" and video["audio"] is None and not video["extracted"]
    assert d["episodes"][0]["audio"]["mime"] == "audio/mpeg" and d["episodes"][0]["date"] == "2024-01-05"
    full = reader.get(video["video"]["url"])
    assert full.status_code == 200 and full.headers["content-type"] == "video/mp4"
    part = reader.get(video["video"]["url"], headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and len(part.content) == 10
    assert reader.get(f"/api/podcasts/{pid}/episodes/0/video").status_code == 404  # an audio-only episode
    assert reader.get(f"/api/podcasts/{pid}/episodes/0/../x").status_code == 404
    listed = reader.get("/api/podcasts?q=zapi").json()
    assert listed["total"] == 1 and listed["items"][0]["episode_count"] == 3
    libs_list = {x["kind"]: x for x in reader.get("/api/libraries").json() if not x["is_dump"]}
    assert libs_list["podcast"]["podcast_count"] >= 1


def test_progress_listened_and_order_are_per_user(libs):  # noqa: F811
    pid = _library_show(libs, "Zprogress Show")
    a, b = _reader(), _other_reader()
    key0 = a.get(f"/api/podcasts/{pid}").json()["episodes"][0]["key"]
    res = a.post(f"/api/podcasts/{pid}/progress", json={"lesson": 0, "key": key0, "position": 1.25}, headers=H)
    assert res.status_code == 200 and res.json()["progress"]["in_progress"]
    assert a.get(f"/api/podcasts/{pid}").json()["episodes"][0]["progress"]["position"] == 1.25
    assert b.get(f"/api/podcasts/{pid}").json()["episodes"][0]["progress"] is None
    home = a.get("/api/podcasts/home").json()
    assert pid in [x["id"] for x in home["continue"]] and pid not in [x["id"] for x in b.get(
        "/api/podcasts/home").json()["continue"]]
    assert a.post(f"/api/podcasts/{pid}/episodes/0/listened", json={"listened": True, "key": key0},
                  headers=H).json()["completed"]
    assert pid not in [x["id"] for x in a.get("/api/podcasts/home").json()["continue"]]
    assert a.put(f"/api/podcasts/{pid}/view", json={"oldest_first": True}, headers=H).status_code == 200
    assert a.get(f"/api/podcasts/{pid}").json()["oldest_first"] is True
    assert b.get(f"/api/podcasts/{pid}").json()["oldest_first"] is False
    back = a.post(f"/api/podcasts/{pid}/episodes/0/listened", json={"listened": False, "key": key0}, headers=H)
    assert back.json()["completed"] is False and back.json()["position"] == 0


def test_readers_cannot_change_files_and_never_see_the_dump(libs):  # noqa: F811
    pid = _library_show(libs, "Zauth Show")
    reader = _reader()
    assert reader.post(f"/api/podcasts/{pid}/extract", json={}, headers=H).status_code == 403
    assert reader.post(f"/api/podcasts/{pid}/episodes/2/delete-video", json={}, headers=H).status_code == 403
    assert reader.post(f"/api/podcasts/{pid}/trash", headers=H).status_code == 403
    assert reader.patch(f"/api/podcasts/{pid}", json={"title": "x"}, headers=H).status_code == 403
    assert reader.put(f"/api/podcasts/{pid}/upload?name=x.mp3", content=b"x", headers=H).status_code == 403
    assert reader.get("/api/dump/podcasts").status_code == 403
    with session_scope() as db:
        dump = _dump(db)
        folder = Path(dump.path) / "Podcasts" / "Zhidden Show"
        audiofiles.make_mp3(folder / "Episode 1.mp3", 1.0)
        podcasts.scan_dump(db, dump)
        hidden = _row(db, folder).id
    assert reader.get(f"/api/podcasts/{hidden}").status_code == 404
    assert _admin().get(f"/api/podcasts/{hidden}").status_code == 200


def test_edit_keeps_typed_fields_over_a_rescan(libs):  # noqa: F811
    pid = _library_show(libs, "Zedit Show")
    admin = _admin()
    d = admin.patch(f"/api/podcasts/{pid}", json={"title": "Typed Title", "author": "Typed Host",
                                                   "description": "About it"}, headers=H).json()
    assert d["title"] == "Typed Title" and set(d["locked"]) >= {"title", "author", "description"}
    with session_scope() as db:
        p = db.get(Podcast, pid)
        audiofiles.make_mp3(Path(p.path) / "2024-04-01 Fourth.mp3", 1.0)
        scanner.scan_library(db, p.library)
        p = db.get(Podcast, pid)
        assert p.title == "Typed Title" and p.author == "Typed Host" and p.episode_count == 4


def test_m3u_has_signed_addresses_for_this_podcast_only(libs):  # noqa: F811
    pid = _library_show(libs, "Zm3u Show")
    reader = _reader()
    text = reader.get(f"/api/podcasts/{pid}/playlist.m3u").text
    urls = [line for line in text.splitlines() if line.startswith("http")]
    assert len(urls) == 3 and "/api/pcast/" in urls[0]
    assert urls[0].endswith("/video/2024-03-15%20Studio%20Visit.mp4")  # newest first; no audio: its video
    from urllib.parse import urlsplit

    path = urlsplit(urls[1]).path
    anon = _client(_app(), "podcast-anon", admin=False)
    anon.cookies.clear()
    assert anon.get(path).status_code == 200
    token = path.split("/")[3]
    assert anon.get(path.replace(f"/pcast/{token}/{pid}/", f"/pcast/{token}/{pid + 1000}/")).status_code in (403, 404)
    assert anon.get(f"/api/watch/{token}/{pid}/0/x.mp4").status_code == 403  # a podcast's token opens no course


def test_upload_adds_an_episode_never_over_a_file(libs):  # noqa: F811
    pid = _library_show(libs, "Zupload Show")
    admin = _admin()
    data = audiofiles.mp3_bytes(1.0)
    res = admin.put(f"/api/podcasts/{pid}/upload?name=2024-01-05%20Pilot.mp3", content=data, headers=H)
    assert res.status_code == 200 and res.json()["name"] == "2024-01-05 Pilot (2).mp3"
    assert admin.put(f"/api/podcasts/{pid}/upload?name=notes.txt", content=b"x", headers=H).status_code == 400
    with session_scope() as db:
        assert db.get(Podcast, pid).episode_count == 4


# --- "Extract the audio" ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("codec, ext, copy", [
    ("aac", ".m4a", True), ("mp3", ".mp3", True), ("opus", ".opus", True), ("vorbis", ".ogg", True),
    ("flac", ".flac", True), ("ac3", ".m4a", False), ("eac3", ".m4a", False), ("dts", ".m4a", False),
    ("pcm_s16le", ".m4a", False), ("mp2", ".m4a", False), ("", ".m4a", False)])
def test_stream_copy_or_encode(codec, ext, copy):
    plan = podcasts.plan_extract(codec, 2)
    assert (plan.ext, plan.copy) == (ext, copy)
    assert ("copy" in plan.args) == copy
    assert ("-ac" in podcasts.plan_extract("ac3", 6).args) and "-ac" not in podcasts.plan_extract("aac", 6).args


def test_length_check():
    assert podcasts.length_ok(3600, 3601.5) and podcasts.length_ok(3600, 3630)  # within 1 %
    assert not podcasts.length_ok(3600, 3700) and not podcasts.length_ok(10, 13) and not podcasts.length_ok(0, 0)


@needs_ffmpeg
@pytest.mark.parametrize("encoder, suffix, out, copied", [
    ("aac", ".mp4", ".m4a", True), ("ac3", ".mkv", ".m4a", False), ("libmp3lame", ".mkv", ".mp3", True)])
def test_extract_episode_copies_or_encodes_and_checks_the_result(tmp_path, encoder, suffix, out, copied):
    video = videofiles.make_talk(tmp_path / f"Talk{suffix}", 3.0, encoder)
    got = podcasts.extract_episode(video)
    assert got["audio"] == tmp_path / f"Talk{out}" and got["copied"] is copied
    probe = podcasts.probe(got["audio"])
    assert probe["audio"] and not probe["video"] and podcasts.length_ok(got["video_duration"], got["audio_duration"])
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([video.name, f"Talk{out}"])  # no temp left


@needs_ffmpeg
def test_extract_never_overwrites_and_a_failed_check_leaves_nothing(tmp_path, monkeypatch):
    video = videofiles.make_talk(tmp_path / "Talk.mp4", 2.0, "aac")
    (tmp_path / "Talk.m4a").write_bytes(b"the user's own file")
    with pytest.raises(podcasts.ExtractError, match="is there already"):
        podcasts.extract_episode(video)
    assert (tmp_path / "Talk.m4a").read_bytes() == b"the user's own file"
    (tmp_path / "Talk.m4a").unlink()
    monkeypatch.setattr(podcasts, "length_ok", lambda a, b: False)
    with pytest.raises(podcasts.ExtractError, match="not kept"):
        podcasts.extract_episode(video)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Talk.mp4"]
    silent = videofiles.make_talk(tmp_path / "Silent.mp4", 2.0, None)
    with pytest.raises(podcasts.ExtractError, match="no sound"):
        podcasts.extract_episode(silent)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Silent.mp4", "Talk.mp4"]


@needs_ffmpeg
def test_extract_job_then_delete_the_video_through_the_trash(libs):  # noqa: F811
    pid = _library_show(libs, "Zextract Show", talk=True)
    admin = _admin()
    d = admin.get(f"/api/podcasts/{pid}").json()
    video_ep = d["episodes"][2]
    # no verified extract yet: deleting the video is refused
    refused = admin.post(f"/api/podcasts/{pid}/episodes/2/delete-video", json={"key": video_ep["key"]}, headers=H)
    assert refused.status_code == 400
    with session_scope() as db:
        p = db.get(Podcast, pid)
        folder = Path(p.path)
        ctx = Ctx()
        msg = podcasts.run_extract(db, ctx, {"podcast_id": pid, "keys": ["2024-03-15 Studio Visit"]})
        assert "1 episode" in msg and not ctx.failed and ctx.state["progress"] == ctx.state["total"]
        rec = db.scalar(select(PodcastExtract).where(PodcastExtract.podcast_id == pid))
        assert rec.verified and rec.copied and rec.audio_rel == "2024-03-15 Studio Visit.m4a"
    d = admin.get(f"/api/podcasts/{pid}").json()
    ep = d["episodes"][2]
    assert d["episode_count"] == 3 and ep["audio"]["ext"] == ".m4a" and ep["video"] and ep["extracted"]
    assert admin.get(ep["audio"]["url"]).status_code == 200
    # a progress made on the video is the episode's: the audio shares it
    admin.post(f"/api/podcasts/{pid}/progress", json={"lesson": 2, "key": ep["key"], "position": 1.5}, headers=H)
    res = admin.post(f"/api/podcasts/{pid}/episodes/2/delete-video", json={"key": ep["key"]}, headers=H)
    assert res.status_code == 200, res.text
    after = res.json()["podcast"]["episodes"][2]
    assert after["video"] is None and after["audio"] and after["progress"]["position"] == 1.5
    assert not (folder / "2024-03-15 Studio Visit.mp4").exists() and (folder / "2024-03-15 Studio Visit.m4a").is_file()
    item_id = res.json()["trash_id"]
    listed = next(i for i in admin.get("/api/trash").json()["items"] if i["id"] == item_id)
    assert listed["snapshot"]["episode_file"] and listed["file_name"] == "2024-03-15 Studio Visit.mp4"
    back = admin.post(f"/api/trash/{item_id}/restore", headers=H)
    assert back.status_code == 200 and back.json()["podcast_id"] == pid
    assert (folder / "2024-03-15 Studio Visit.mp4").is_file()
    assert admin.get(f"/api/podcasts/{pid}").json()["episodes"][2]["extracted"]
    # trashed again and deleted for good: only the video goes, the record of the pair with it
    res = admin.post(f"/api/podcasts/{pid}/episodes/2/delete-video", json={"key": ep["key"]}, headers=H)
    with session_scope() as db:
        item = db.get(TrashItem, res.json()["trash_id"])
        trash.delete_item(db, item)
        db.commit()
        assert db.scalar(select(PodcastExtract).where(PodcastExtract.podcast_id == pid)) is None
    assert (folder / "2024-03-15 Studio Visit.m4a").is_file()


@needs_ffmpeg
def test_delete_video_refused_when_the_audio_changed_after_the_extract(libs):  # noqa: F811
    pid = _library_show(libs, "Zchanged Show", talk=True)
    with session_scope() as db:
        podcasts.run_extract(db, Ctx(), {"podcast_id": pid, "keys": ["2024-03-15 Studio Visit"]})
        folder = Path(db.get(Podcast, pid).path)
    audio = folder / "2024-03-15 Studio Visit.m4a"
    audio.write_bytes(audio.read_bytes() + b"\0" * 10)  # changed by hand: no longer the checked extract
    admin = _admin()
    with session_scope() as db:
        podcasts.refresh(db, db.get(Podcast, pid))
    ep = admin.get(f"/api/podcasts/{pid}").json()["episodes"][2]
    assert not ep["extracted"]
    res = admin.post(f"/api/podcasts/{pid}/episodes/2/delete-video", json={"key": ep["key"]}, headers=H)
    assert res.status_code == 400 and (folder / "2024-03-15 Studio Visit.mp4").is_file()


@needs_ffmpeg
def test_extract_api_queues_a_media_job_and_moves_wait_for_it(libs, monkeypatch):  # noqa: F811
    pid = _library_show(libs, "Zqueue Show", talk=True)
    admin = _admin()
    res = admin.post(f"/api/podcasts/{pid}/extract", json={}, headers=H)
    assert res.status_code == 200 and res.json()["job_id"]
    assert admin.post(f"/api/podcasts/{pid}/extract", json={}, headers=H).status_code == 409  # one at a time
    assert admin.post(f"/api/podcasts/{pid}/trash", headers=H).status_code == 409  # never moved while it runs
    with session_scope() as db:
        from app.models import Job

        job = db.get(Job, res.json()["job_id"])
        assert job.type == "podcast_extract" and job.priority == 2
        job.status = "done"
    from app import jobs

    assert "podcast_extract" in jobs.MEDIA_LANE and "podcast_extract" in jobs.STOPPABLE
    assert "podcast_extract" not in jobs.FILE_CHANGING and "podcast_extract" not in jobs.AUTO_RESUME


# --- Dump intake and trash ---------------------------------------------------------------------------------------

def test_dump_podcast_is_accepted_into_the_podcast_library(libs, monkeypatch):  # noqa: F811
    # the Dump scan reads Dump/Podcasts too; its comic part is left out here (other files' Dump comics stay as they are)
    monkeypatch.setattr(scanner, "_scan_files", lambda db, library, root, stats, **kw: stats)
    with session_scope() as db:
        lib = _podcast_lib(db, libs)
        dump = _dump(db)
        folder = Path(dump.path) / "Podcasts" / "Zdump Show"
        audiofiles.make_mp3(folder / "Episode 1.mp3", 1.0)
        audiofiles.make_mp3(folder / "Episode 2.mp3", 1.0)
        stats = scanner.scan_library(db, dump)
        assert stats.get("podcasts", 0) >= 1
        pid = _row(db, folder).id
        lib_path = Path(lib.path)
    admin = _admin()
    items = {x["id"]: x for x in admin.get("/api/dump/podcasts").json()["items"]}
    assert items[pid]["destination"] == str(lib_path / "Zdump Show")
    res = admin.post(f"/api/dump/podcasts/{pid}/accept", headers=H)
    assert res.status_code == 200, res.text
    assert not folder.exists() and (lib_path / "Zdump Show" / "Episode 1.mp3").is_file()
    assert res.json()["is_dump"] is False and "title" in res.json()["locked"]
    assert pid not in {x["id"] for x in admin.get("/api/dump/podcasts").json()["items"]}


def test_trash_and_restore_a_podcast_keeps_its_progress(libs):  # noqa: F811
    pid = _library_show(libs, "Ztrash Show")
    admin = _admin()
    with session_scope() as db:
        folder = Path(db.get(Podcast, pid).path)
    files = sorted(p.name for p in folder.iterdir())
    key0 = admin.get(f"/api/podcasts/{pid}").json()["episodes"][0]["key"]
    admin.post(f"/api/podcasts/{pid}/progress", json={"lesson": 0, "key": key0, "position": 0.5}, headers=H)
    assert admin.get(f"/api/podcasts/{pid}/trash-preview").json()["whole_folder"]
    res = admin.post(f"/api/podcasts/{pid}/trash", headers=H)
    assert res.status_code == 200 and not folder.exists()
    assert admin.get(f"/api/podcasts/{pid}").status_code == 404
    back = admin.post(f"/api/trash/{res.json()['trash_id']}/restore", headers=H)
    assert back.status_code == 200 and back.json()["podcast_id"] == pid
    assert sorted(p.name for p in folder.iterdir()) == files
    assert admin.get(f"/api/podcasts/{pid}").json()["episodes"][0]["progress"]["position"] == 0.5
    res = admin.post(f"/api/podcasts/{pid}/trash", headers=H)
    with session_scope() as db:
        item = db.get(TrashItem, res.json()["trash_id"])
        trash.delete_item(db, item)
        db.commit()
        assert db.get(Podcast, pid) is None
        assert db.scalar(select(PodcastProgress).where(PodcastProgress.podcast_id == pid)) is None


# --- an optional kind ----------------------------------------------------------------------------------------------

def test_podcasts_are_an_optional_kind_of_the_wizard(tmp_path):
    from app.models import LIBRARY_KINDS
    from app.services import setup
    from app.services.library import missing_dump_hints

    assert "podcast" in LIBRARY_KINDS
    assert "podcast" not in {k for k, *_ in setup.DEFAULT_LIBRARIES}  # never made by default
    assert "podcast" in {x["kind"] for x in setup.prefills()["libraries"]}  # offered (the wizard leaves it unticked)
    dump = tmp_path / "Dump"
    dump.mkdir()
    assert not any(p.name == "Podcasts" for p in missing_dump_hints(dump))
    assert dump / "Podcasts" in missing_dump_hints(dump, {"podcast"})
    (dump / "podcasty").mkdir()
    assert dump / "Podcasts" not in missing_dump_hints(dump, {"podcast"})  # an existing folder counts
    plan = setup.plan_libraries([{"kind": "comic", "name": "Comics", "path": str(tmp_path / "Comics")}],
                                str(tmp_path / "D1"), str(tmp_path / "Trash"), [])
    setup.make_folders(plan)
    assert not (tmp_path / "D1" / "Podcasts").exists()
    plan = setup.plan_libraries([{"kind": "podcast", "name": "Podcasts", "path": str(tmp_path / "Pods")}],
                                str(tmp_path / "D2"), str(tmp_path / "Trash2"), [])
    setup.make_folders(plan)
    assert (tmp_path / "D2" / "Podcasts").is_dir() and (tmp_path / "Pods").is_dir()
    assert setup._kind_folders()["podcast"] == podcasts.LIBRARY_FOLDERS


def test_a_library_move_rewrites_the_podcast_paths(libs):  # noqa: F811
    from app.services import library_move

    assert ("podcasts", "path") in library_move.PATH_COLUMNS
    with session_scope() as db:
        lib = _podcast_lib(db, libs)
        row = Podcast(library_id=lib.id, path="/old-root/Podcasts/Zmoved Show", title="Zmoved Show")
        db.add(row)
        db.flush()
        library_move.rewrite_root(db, "/old-root/Podcasts", "/new-root/Podcasts")
        db.refresh(row)
        assert row.path == "/new-root/Podcasts/Zmoved Show"
        db.delete(row)
