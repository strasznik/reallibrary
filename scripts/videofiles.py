"""Tiny video files for samples and tests (training videos): no recorded content, a test pattern.

* ``make_video``: a copy of ``fixtures/lesson.mp4`` / ``lesson.webm`` / ``lesson.mkv`` (30 s of ffmpeg's lavfi
  ``testsrc`` at 96x64, 2 frames a second: a few KB each; MP4 and MKV H.264, WebM VP8). ``.m4v``/``.mov`` get the MP4
  bytes; ``.avi`` gets ``avi_header`` only (a main header with a length, no frames: the app lists it, no browser
  plays it, which is what an AVI is in a browser anyway); ``.flv`` gets ``flv_header`` only (the FLV header and an
  ``onMetaData`` script tag with the length, no frames: listed, played through "Open in VLC");
* ``mp4_boxes``: a hand-made MP4 box layout (``ftyp``, ``mdat``, ``moov``/``mvhd``) for the header reader's tests;
* ``srt``: a two-cue SubRip file;
* ``make_talk``: a few seconds of a test pattern WITH a tone in a chosen audio codec, made by ffmpeg on the spot (only
  where ffmpeg is installed: the podcast tests that extract audio skip without it).

Used by scripts/make_sample_library.py, dev/make_dev_library.py and the backend tests (tests/test_videos.py).
"""

from __future__ import annotations

import shutil
import struct
import subprocess
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FIXTURE_SECONDS = 30.0


def avi_header(seconds: float = 12.0, fps: int = 25) -> bytes:
    frames = int(seconds * fps)
    avih = struct.pack("<10I", 1_000_000 // fps, 0, 0, 0, frames, 0, 1, 0, 96, 64) + bytes(16)
    hdrl = b"hdrl" + b"avih" + struct.pack("<I", len(avih)) + avih
    body = b"AVI " + b"LIST" + struct.pack("<I", len(hdrl)) + hdrl
    return b"RIFF" + struct.pack("<I", len(body)) + body


def flv_header(seconds: float = 42.0) -> bytes:
    """An FLV file header, PreviousTagSize0 and one script tag: AMF0 "onMetaData" + an ECMA array {duration}."""
    data = b"\x02" + struct.pack(">H", 10) + b"onMetaData" + b"\x08" + struct.pack(">I", 1) \
        + struct.pack(">H", 8) + b"duration" + b"\x00" + struct.pack(">d", seconds) + b"\x00\x00\x09"
    tag = b"\x12" + len(data).to_bytes(3, "big") + bytes(4) + bytes(3) + data
    return b"FLV\x01\x05" + struct.pack(">I", 9) + struct.pack(">I", 0) + tag + struct.pack(">I", len(tag))


def make_video(path: Path, ext: str | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = (ext or path.suffix).lower()
    if ext == ".avi":
        path.write_bytes(avi_header())
        return path
    if ext == ".flv":
        path.write_bytes(flv_header())
        return path
    source = {".webm": "lesson.webm", ".mkv": "lesson.mkv"}.get(ext, "lesson.mp4")
    shutil.copyfile(FIXTURES / source, path)
    return path


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def mp4_boxes(seconds: float, *, timescale: int = 1000, moov_last: bool = True, version: int = 0,
              mdat_bytes: int = 4096) -> bytes:
    if version == 1:
        mvhd = bytes([1, 0, 0, 0]) + bytes(16) + struct.pack(">IQ", timescale, int(seconds * timescale)) + bytes(80)
    else:
        mvhd = bytes(4) + bytes(8) + struct.pack(">II", timescale, int(seconds * timescale)) + bytes(80)
    moov = _box(b"moov", _box(b"mvhd", mvhd))
    head = _box(b"ftyp", b"isom" + bytes(4) + b"isomiso2")
    mdat = _box(b"mdat", bytes(mdat_bytes))
    return head + (mdat + moov if moov_last else moov + mdat)


def srt(lines: tuple[str, str] = ("Hello from the lesson", "Second line")) -> str:
    return (f"1\r\n00:00:01,000 --> 00:00:04,000\r\n{lines[0]}\r\n\r\n"
            f"2\r\n00:00:05,500 --> 00:00:09,000\r\n{lines[1]}\r\n")


def make_talk(path: Path, seconds: float = 3.0, audio: str | None = "aac", *, video: str = "mpeg4") -> Path:
    """A small video with sound (``audio``: an ffmpeg encoder such as "aac", "ac3", "libmp3lame", "libopus",
    "flac"; None = no sound), its container from the suffix. Needs ffmpeg."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=64x48:rate=5:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}"]
    cmd += ["-c:v", video, "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", audio, "-shortest"]
        if audio == "libopus":
            cmd += ["-b:a", "48k"]
    subprocess.run(cmd + [str(path)], check=True, capture_output=True, timeout=120)
    return path
