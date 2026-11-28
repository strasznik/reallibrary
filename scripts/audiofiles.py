"""Tiny audio files for samples and tests (audiobooks): no recorded content, silence or a generated tone.

* ``make_mp3``: a valid MPEG-1 Layer III file of silent frames (mono, 32 kbit/s, 44.1 kHz), written in pure Python;
  ID3 tags (and an embedded cover) through mutagen when it is installed (the backend's requirements have it);
* ``make_m4b``: a copy of ``fixtures/chapters.m4b`` (6 s of a 330 Hz tone, AAC, three chapters at 0/2/4 s; made with
  ffmpeg from a lavfi sine source), retagged with mutagen.

Used by scripts/make_sample_library.py, dev/make_dev_library.py and the backend tests (tests/test_audiobooks.py).
"""

from __future__ import annotations

import shutil
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FRAME_HEADER = bytes([0xFF, 0xFB, 0x10, 0xC0])  # MPEG-1 Layer III, no CRC, 32 kbit/s, 44.1 kHz, mono
FRAME_BYTES = 144 * 32000 // 44100  # 104: a frame without padding
FRAME_SECONDS = 1152 / 44100


def mp3_bytes(seconds: float) -> bytes:
    """Silent frames: side info and main data all zero decode as silence in every MP3 decoder."""
    frames = max(1, round(seconds / FRAME_SECONDS))
    return (FRAME_HEADER + bytes(FRAME_BYTES - 4)) * frames


def make_mp3(path: Path, seconds: float = 2.0, *, title: str | None = None, artist: str | None = None,
             album: str | None = None, album_artist: str | None = None, narrator: str | None = None,
             year: int | None = None, cover: bytes | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(mp3_bytes(seconds))
    if any(v is not None for v in (title, artist, album, album_artist, narrator, year, cover)):
        from mutagen.id3 import APIC, ID3, TALB, TCOM, TDRC, TIT2, TPE1, TPE2

        tags = ID3()
        for frame, value in ((TIT2, title), (TPE1, artist), (TALB, album), (TPE2, album_artist), (TCOM, narrator),
                             (TDRC, str(year) if year else None)):
            if value:
                tags.add(frame(encoding=3, text=[value]))
        if cover:
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover))
        tags.save(str(path), v2_version=3)
    return path


def make_m4b(path: Path, *, title: str | None = None, artist: str | None = None, narrator: str | None = None,
             year: int | None = None) -> Path:
    """Six seconds, three chapters ("Chapter 1" at 0 s, "Chapter 2" at 2 s, "Chapter 3" at 4 s)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURES / "chapters.m4b", path)
    if any(v is not None for v in (title, artist, narrator, year)):
        from mutagen.mp4 import MP4

        m = MP4(str(path))
        for key, value in (("\xa9nam", title), ("\xa9alb", title), ("\xa9ART", artist), ("\xa9nrt", narrator),
                           ("\xa9day", str(year) if year else None)):
            if value:
                m[key] = [value]
        m.save()
    return path
