"""Audio lessons in video courses (an mp3 may be a course without a picture, as a sound recording): in Dump/Videos and video libraries, .mp3/.m4a/.aac/.ogg/.opus/.flac/.wav
files are lessons (the audiobooks' MIME types, length from their tags), marked audio only; inside an attachments folder
they stay attachments; Dump/Audiobooks is untouched. Made-up names only."""

import os
import sys
import time
from pathlib import Path

import pytest

from app.db import session_scope
from app.services import videos
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin, _dump, _row, _scan, _video_lib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402
import videofiles  # noqa: E402


def _old(folder: Path) -> None:
    old = time.time() - 3600
    for f in folder.rglob("*"):
        os.utime(f, (old, old))


def test_audio_types_are_lessons_with_the_audiobook_mime_types():
    for ext, mime in {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
                      ".opus": "audio/ogg", ".flac": "audio/flac", ".wav": "audio/wav"}.items():
        assert videos.is_video(f"talk{ext}") and videos.is_audio(f"talk{ext}") and videos.mime_of(f"talk{ext}") == mime
    assert not videos.is_audio("talk.mp4") and not videos.is_video("book.m4b")


def test_audio_length_from_its_tags(tmp_path):
    mp3 = audiofiles.make_mp3(tmp_path / "talk.mp3", 3.0)
    assert videos.media_duration(mp3) == pytest.approx(3.0, abs=0.3)


def test_an_audio_only_dump_course_and_its_page(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        _video_lib(db, libs)
        src = Path(dump.path) / "Videos" / "Zaudio Course"
        audiofiles.make_mp3(src / "01 - Talk one.mp3", 2.0)
        audiofiles.make_mp3(src / "02 - Talk two.mp3", 2.0)
        _old(src)
        videos.scan_dump(db, dump)
        db.commit()
        row = _row(db, src)
        assert row is not None and row.lesson_count == 2 and row.duration_s > 3
        cid = row.id
    d = _admin().get(f"/api/videos/{cid}").json()
    assert [x["mime"] for x in d["lessons"]] == ["audio/mpeg", "audio/mpeg"]
    assert all(x["audio_only"] for x in d["lessons"]) and d["attachments"] == []
    res = _admin().get(d["lessons"][0]["url"])
    assert res.status_code == 200 and res.headers["content-type"].startswith("audio/mpeg")


def test_a_mixed_course_keeps_order_and_audio_in_attachments_stays_an_attachment(libs):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = Path(lib.path) / "Zmix Trainer" / "Zmix Course"
        videofiles.make_video(course / "01 - Intro.mp4")
        audiofiles.make_mp3(course / "02 - Podcast.mp3", 2.0)
        videofiles.make_video(course / "03 - Outro.mp4")
        audiofiles.make_mp3(course / "Attachments" / "bonus.mp3", 1.0)
        _scan(db, lib)
        row = _row(db, course)
        assert [Path(x.rel_path).name for x in row.lessons] == ["01 - Intro.mp4", "02 - Podcast.mp3", "03 - Outro.mp4"]
        assert [Path(a["rel_path"]).name for a in videos.attachments_of(row)[0]] == ["bonus.mp3"]
        cid = row.id
    d = _admin().get(f"/api/videos/{cid}").json()
    assert [x["audio_only"] for x in d["lessons"]] == [False, True, False]
