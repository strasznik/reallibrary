"""FLV lessons: an .flv file is a lesson like an AVI or MKV,
streamed as ``video/x-flv`` and played through "Open in VLC" (the frontend's ``playable`` says no; no conversion).
Its length comes from the FLV ``onMetaData`` tag; ffmpeg/ffprobe (frame covers, embedded subtitles, Whisper's audio)
read it like any other container."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library
from app.services import scanner, video_subtitles, videos
from app.services import video_thumbs as vt
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _dump, _reader, _row, _scan, _video_lib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import videofiles  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg is not installed")


def _real_flv(path: Path) -> Path:
    """The 30 s fixture re-encoded into a real FLV (FLV1 video, Sorenson): ffmpeg writes onMetaData itself."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(videofiles.FIXTURES / "lesson.mp4"),
                    "-c:v", "flv1", "-an", str(path)], check=True, timeout=60)
    return path


def test_flv_is_a_video_lesson_with_its_mime_type():
    assert videos.is_video("old talk.flv") and videos.is_video("OLD.FLV")
    assert videos.mime_of("old talk.flv") == "video/x-flv"
    assert ".flv" in videos.VIDEO_EXTS


def test_flv_length_from_its_metadata_tag_only(tmp_path):
    flv = videofiles.make_video(tmp_path / "talk.flv")
    assert videos.media_duration(flv) == pytest.approx(42.0)
    no_meta = tmp_path / "bare.flv"
    no_meta.write_bytes(b"FLV\x01\x05" + bytes(8) + b"\x09" * 50)  # a header without onMetaData: not known
    assert videos.media_duration(no_meta) == 0.0
    fake = tmp_path / "fake.flv"
    fake.write_bytes(b"\x00\x08duration\x00" + bytes(8))  # not an FLV signature
    assert videos.media_duration(fake) == 0.0


@needs_ffmpeg
def test_a_real_flv_length_frame_and_subtitle_probe(tmp_path, monkeypatch):
    # an app stop or a stopped job left behind by an earlier module must not kill the frame grab here
    monkeypatch.setattr(vt, "_stopping", lambda: False)
    flv = _real_flv(tmp_path / "real.flv")
    assert abs(videos.media_duration(flv) - 30.0) < 1.0
    png, how = vt.frame_of(flv, 30.0)  # the frame cover of a course whose first lesson is an FLV
    assert png and how in ("first", "fallback")
    assert video_subtitles.probe_subs(flv) == []  # ffprobe reads it: no subtitle streams inside


def test_dump_and_library_take_flv_lessons_and_stream_them(libs):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        dump = _dump(db)
        src = Path(dump.path) / "Videos" / "Zflash Course"
        videofiles.make_video(src / "01 - Intro.mp4")
        videofiles.make_video(src / "02 - Old Talk.flv")
        (src / "02 - Old Talk.srt").write_text(videofiles.srt(), encoding="utf-8")
        _scan(db, dump)
        assert db.scalar(select(Comic).where(Comic.path.like(f"{src}%"))) is None  # never a Dump comic
        assert not scanner.is_library_file(dump, src / "02 - Old Talk.flv")
        row = _row(db, src)
        assert row is not None and [Path(x.rel_path).name for x in row.lessons] == ["01 - Intro.mp4",
                                                                                   "02 - Old Talk.flv"]
        assert row.lessons[1].duration_s == pytest.approx(42.0)
        course = Path(lib.path) / "Zflash Trainer" / "Zflash Library Course"
        videofiles.make_video(course / "01 - Only.flv")
        _scan(db, lib)
        cid = _row(db, course).id
        from app import watcher

        libraries = list(db.scalars(select(Library)))
        assert watcher._interesting(None, str(Path(dump.path) / "Videos" / "C" / "lesson.flv"), libraries)
    reader = _reader()
    d = reader.get(f"/api/videos/{cid}").json()
    lesson = d["lessons"][0]
    assert lesson["mime"] == "video/x-flv" and lesson["ext"] == ".flv"
    got = reader.get(lesson["url"], headers={"Range": "bytes=0-2"})
    assert got.status_code == 206 and got.content == b"FLV" and got.headers["content-type"] == "video/x-flv"
    m3u = reader.get(f"/api/videos/{cid}/playlist.m3u").text.splitlines()  # what "Open in VLC" hands over
    assert m3u[0] == "#EXTM3U" and m3u[3].endswith(f"/{cid}/0/01%20-%20Only.flv")
