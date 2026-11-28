"""More video lesson types: .mpg/.mpeg/.vob (video/mpeg), .wmv
(video/x-ms-wmv), .ts/.m2ts/.mts (video/mp2t) and .3gp (video/3gpp) are lessons like FLV: streamed with their type,
played through "Open in VLC" (frontend ``playable``; 3GP asked), never converted. Length: the ASF File Properties of a
WMV, the MP4 boxes of a 3GP, ffprobe for MPEG streams (no header holds it). Made-up names only."""

import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from app.db import session_scope
from app.services import scanner, videos
from app.services import video_thumbs as vt
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _dump, _row, _scan

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import videofiles  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg is not installed")

TYPES = {".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".vob": "video/mpeg", ".wmv": "video/x-ms-wmv",
         ".ts": "video/mp2t", ".m2ts": "video/mp2t", ".mts": "video/mp2t", ".3gp": "video/3gpp"}
ENCODE = {".mpg": ["-c:v", "mpeg1video", "-r", "25"], ".wmv": ["-c:v", "wmv2"],
          ".ts": ["-c:v", "mpeg2video", "-r", "25", "-f", "mpegts"], ".vob": ["-c:v", "mpeg2video", "-r", "25", "-f", "vob"],
          ".3gp": ["-c:v", "h263", "-s", "352x288", "-r", "25"]}


def _real(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(videofiles.FIXTURES / "lesson.mp4"),
                    *ENCODE[path.suffix], "-an", str(path)], check=True, timeout=120)
    return path


def test_the_new_types_are_lessons_with_their_mime_types():
    for ext, mime in TYPES.items():
        assert videos.is_video(f"old talk{ext}") and videos.is_video(f"OLD{ext.upper()}")
        assert videos.mime_of(f"old talk{ext}") == mime and ext in videos.VIDEO_EXTS


def test_wmv_length_from_its_asf_header_only(tmp_path):
    props = (videos._ASF_FILE_PROPERTIES + struct.pack("<Q", 104) + bytes(16) + bytes(24)
             + struct.pack("<QQQ", 425_000_000, 0, 2500) + bytes(4))
    wmv = tmp_path / "talk.wmv"
    wmv.write_bytes(videos._ASF_HEADER + struct.pack("<Q", 30 + len(props)) + struct.pack("<IBB", 1, 1, 2) + props)
    assert videos.media_duration(wmv) == pytest.approx(40.0)  # 42.5 s minus the 2.5 s preroll
    fake = tmp_path / "fake.wmv"
    fake.write_bytes(props)  # no ASF header
    assert videos.media_duration(fake) == 0.0


def test_mpeg_length_without_ffprobe_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    mpg = tmp_path / "talk.mpg"
    mpg.write_bytes(b"\x00\x00\x01\xba" + bytes(100))
    assert videos.media_duration(mpg) == 0.0


@needs_ffmpeg
@pytest.mark.parametrize("ext", [".mpg", ".wmv", ".ts", ".vob", ".3gp"])
def test_real_files_length_and_frame(tmp_path, monkeypatch, ext):
    monkeypatch.setattr(vt, "_stopping", lambda: False)
    f = _real(tmp_path / f"real{ext}")
    assert abs(videos.media_duration(f) - 30.0) < 1.5, ext
    png, how = vt.frame_of(f, 30.0)
    assert png and how in ("first", "fallback")


@needs_ffmpeg
def test_dump_takes_mpg_and_wmv_lessons(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        src = Path(dump.path) / "Videos" / "Zmpeg Course"
        _real(src / "01 - Intro.mpg")
        _real(src / "02 - Next.wmv")
        _scan(db, dump)
        assert not scanner.is_library_file(dump, src / "01 - Intro.mpg")
        row = _row(db, src)
        assert row is not None and [Path(x.rel_path).name for x in row.lessons] == ["01 - Intro.mpg", "02 - Next.wmv"]
        assert all(abs(x.duration_s - 30.0) < 1.5 for x in row.lessons)
