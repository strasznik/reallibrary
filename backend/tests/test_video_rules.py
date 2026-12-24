"""How a video course's folders and files are read: folders around and beside the lessons, lengths by content, one new
reading after a change of the rules. Made-up names."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app import migrations
from app.db import session_scope
from app.models import VideoCourse
from app.services import videos
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _row, _scan, _video_lib, videofiles

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg is not installed")


def _tree(root: Path, *rels: str) -> None:
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")


def _read(root: Path, **kw) -> dict[str, dict]:
    """{course: {"chapters": titles, "lessons": files, "attachments": files}} of what the scan finds."""
    return {c.path.relative_to(root).as_posix(): {
        "chapters": [ch["title"] for ch in c.chapters], "lessons": [c.rel(x.path) for x in c.lessons],
        "attachments": sorted(c.rel(p) for p, _st, _ch in c.attachments)} for c in videos.discover(root, **kw)}


# --- folders around and beside the lessons ------------------------------------------------------------------------

@pytest.mark.parametrize("wrapper", ["Zed Course", "Videos"])
def test_a_folder_that_only_wraps_the_chapters_is_no_chapter(tmp_path, wrapper):
    _tree(tmp_path, f"Zed Course/{wrapper}/01 Start/a.mp4", f"Zed Course/{wrapper}/02 End/b.mp4", "Zed Course/read.pdf")
    found = _read(tmp_path)
    assert list(found) == ["Zed Course"] and found["Zed Course"]["chapters"] == ["01 Start", "02 End"]
    assert found["Zed Course"]["attachments"] == ["read.pdf"]
    _tree(tmp_path, "Ola Course/Lessons (1080p)/01 Start/a.mp4", "Ola Course/Lessons (1080p)/02 End/b.mp4")
    assert _read(tmp_path, dump=True)["Ola Course"]["chapters"] == ["01 Start", "02 End"]  # one course in the Dump


def test_exercise_and_sample_clips_are_attachments(tmp_path):
    _tree(tmp_path, "Zed Course/01 Start/a.mp4", "Zed Course/02 End/b.mp4", "Zed Course/02 End/Exercise Files/clip.mp4",
          "Zed Course/Sample/sample.mp4")
    found = _read(tmp_path)["Zed Course"]
    assert found["lessons"] == ["01 Start/a.mp4", "02 End/b.mp4"]
    assert found["attachments"] == ["02 End/Exercise Files/clip.mp4", "Sample/sample.mp4"]


def test_an_authors_folder_with_one_course_is_no_wrapper(tmp_path):
    _tree(tmp_path, "Ola Zorn/Mixing/01 Start/1.mp4", "Ola Zorn/Mixing/02 End/1.mp4", "Ann Zorn/Videos/Piano/a.mp4",
          "Ann Zorn/Videos/Violin/b.mp4")
    assert set(_read(tmp_path)) == {"Ola Zorn/Mixing", "Ann Zorn/Videos"}


def test_the_sound_of_a_video_lesson_is_no_second_lesson(tmp_path):
    _tree(tmp_path, "Zed Course/1 Start.mp4", "Zed Course/1 Start.mp3", "Zed Course/2 Talk.mp3")
    found = _read(tmp_path)["Zed Course"]
    assert found["lessons"] == ["1 Start.mp4", "2 Talk.mp3"] and found["attachments"] == ["1 Start.mp3"]


def test_an_attachments_folder_with_the_only_videos_holds_the_lessons(tmp_path):
    _tree(tmp_path, "Zed Course/Materials/1.mp4", "Zed Course/Materials/2.mp4", "Zed Course/read.pdf",
          "Resources/Ola Course/1.mp4", "Other Course/1.mp4", "Other Course/Materials/clip.mp4")
    found = _read(tmp_path)
    assert found["Zed Course"]["lessons"] == ["Materials/1.mp4", "Materials/2.mp4"]
    assert found["Resources/Ola Course"]["lessons"] == ["1.mp4"]
    assert found["Other Course"]["lessons"] == ["1.mp4"] and found["Other Course"]["attachments"] == ["Materials/clip.mp4"]


# --- lengths --------------------------------------------------------------------------------------------------------

def test_the_length_comes_from_the_content_not_the_extension(tmp_path):
    for name, source in (("webm.mp4", ".webm"), ("mkv.mp4", ".mkv"), ("mp4.mkv", ".mp4"), ("mp4.wmv", ".mp4")):
        path = videofiles.make_video(tmp_path / name, source)
        assert videos.media_duration(path) == pytest.approx(30, abs=0.6), name
    (tmp_path / "flv.mp4").write_bytes(videofiles.flv_header(42))
    (tmp_path / "avi.mp4").write_bytes(videofiles.avi_header(12))
    assert videos.media_duration(tmp_path / "flv.mp4") == pytest.approx(42)
    assert videos.media_duration(tmp_path / "avi.mp4") == pytest.approx(12, abs=0.1)


def test_a_file_of_no_known_kind_has_no_length_and_starts_no_program(tmp_path, monkeypatch):
    monkeypatch.setattr(videos, "_ffprobe_duration", lambda p: pytest.fail(f"ffprobe for {p}"))
    (tmp_path / "text.mp4").write_bytes(b"not a video at all" * 100)
    (tmp_path / "empty.mp4").write_bytes(b"")
    assert videos.media_duration(tmp_path / "text.mp4") == videos.media_duration(tmp_path / "empty.mp4") == 0
    assert videos.media_duration(tmp_path / "missing.mp4") == 0


@needs_ffmpeg
def test_a_fragmented_mp4_is_measured_by_ffprobe(tmp_path):
    path = tmp_path / "fragments.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(videofiles.FIXTURES / "lesson.mp4"),
                    "-c", "copy", "-movflags", "frag_keyframe+empty_moov", str(path)], check=True, timeout=60)
    assert videos.media_duration(path) == pytest.approx(30, abs=1)


# --- a change of the rules -------------------------------------------------------------------------------------------

def _lib_course(db, libs, title: str, *names: str) -> VideoCourse:  # noqa: F811
    lib = _video_lib(db, libs)
    course = Path(lib.path) / "Zrules Trainer" / title
    for name in names:
        videofiles.make_video(course / name)
    _scan(db, lib)
    return _row(db, course)


def test_a_course_read_with_older_rules_is_read_once_more_and_keeps_its_name(libs):  # noqa: F811
    with session_scope() as db:
        row = _lib_course(db, libs, "Zolder Rules", "1 Start 720p.mp4", "2 End 720p.mp4")
        row.title, row.author, row.read_rules = "Zolder Rules 1080p", "Somebody", 0
        for x in row.lessons:
            x.title = "old"
        db.commit()
        lib = _video_lib(db, libs)
        assert row.id in videos.scan_library(db, lib)["changed_ids"]
        assert [x.title for x in row.lessons] == ["1 Start", "2 End"] and row.read_rules == videos.READ_RULES
        assert (row.title, row.author) == ("Zolder Rules 1080p", "Somebody")
        assert videos.scan_library(db, lib)["changed_ids"] == []


def test_a_course_moved_outside_the_app_takes_its_new_name(libs):  # noqa: F811
    with session_scope() as db:
        row = _lib_course(db, libs, "Zmoved Course", "1 Start.mp4", "2 End.mp4")
        cid, folder = row.id, Path(row.path)
        target = folder.parent.parent / "Zother Trainer" / "Zmoved Course, 2nd edition"
        target.parent.mkdir()
        os.rename(folder, target)
        _scan(db, _video_lib(db, libs))
        row = db.get(VideoCourse, cid)
        assert (row.path, row.author, row.title) == (str(target), "Zother Trainer", "Zmoved Course, 2nd edition")


def test_an_older_database_gets_the_columns(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE video_courses (id INTEGER PRIMARY KEY, title VARCHAR(512))"))
        conn.execute(text("INSERT INTO video_courses (title) VALUES ('Zed Course')"))
        for _ in range(2):
            have = {row[1] for row in conn.execute(text("PRAGMA table_info(video_courses)"))}
            for table, column, ddl in migrations.ADD_COLUMNS:
                if table == "video_courses" and column not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        assert conn.execute(text("SELECT title, read_rules, lesson_titles_json FROM video_courses")).all() == [
            ("Zed Course", 0, None)]
