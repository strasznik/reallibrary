"""Which subtitle file belongs to which lesson (services/video_sub_files.py): names, labels and folders. Made-up
names only."""

import json
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import VideoCourse
from app.services import video_sub_files, video_subtitles, videos
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin, _scan, _video_lib, videofiles


@pytest.mark.parametrize("text, code", [
    ("en", "en"), ("EN", "en"), ("eng", "en"), ("English", "en"), ("Polski", "pl"), ("polish", "pl"), ("Deutsch", "de"),
    ("español", "es"), ("en-US", "en"), ("pt_br", "pt"), ("es-419", "es"), ("zh-Hans", "zh"), ("en.2", "en"),
    ("English (SDH)", "en"), ("[Polish]", "pl"), ("Portuguese Brazil", "pt"), ("pl.auto", "pl"),
    ("", ""), ("Intro", ""), ("English Grammar", ""), ("part", ""), ("Setup", ""), ("final", ""), ("2", ""), ("notes", "")])
def test_the_language_a_label_names(text, code):
    assert video_sub_files.language_of(text) == code


@pytest.mark.parametrize("sub, label", [
    # beside the lesson
    ("Topic.srt", ""), ("topic.SRT", ""), ("Topic.en.srt", "en"), ("Topic.en.2.srt", "en.2"), ("Topic.en-US.vtt", "en-US"),
    ("Topic_en.srt", "en"), ("Topic-pl.srt", "pl"), ("Topic [Polish].srt", "pl"), ("Topic (English).srt", "en"),
    ("Topic - English.srt", "en"), ("Topic.mp4.srt", ""), ("Topic.MP4.pl.srt", "pl"), ("Subs/English/Topic.mp4.srt", "en"),
    # in a subtitles folder, in a language's folder, in the lesson's own
    ("Subs/Topic.srt", ""), ("subtitles/Topic.pl.srt", "pl"), ("Napisy/Topic.srt", ""), ("Subs/English/Topic.srt", "en"),
    ("Subs/Topic/2_English.srt", "en"), ("Subs/Topic/Polish.srt", "pl"), ("en/Topic.srt", "en"), ("Polski/Topic.srt", "pl"),
    # never
    ("Topic Two.srt", None), ("Topics.srt", None), ("Topic_final.srt", None), ("Other.srt", None), ("English.srt", None),
    ("Drafts/Topic.srt", None), ("Subs/English.srt", None), ("Subs/Drafts/Topic.srt", None), ("Subs/en/x/Topic.srt", None)])
def test_a_subtitle_and_its_label(sub, label):
    root = Path("/v/Course")
    found = video_sub_files.match([root / "Topic.mp4", root / "Second.mp4"], [root / sub])
    assert found == ({} if label is None else {root / "Topic.mp4": [(root / sub, label)]})


def test_the_longest_name_wins_and_a_file_belongs_to_one_lesson():
    root = Path("/v/Course")
    one, two = root / "1.mp4", root / "1.2.mp4"
    subs = [root / "1.srt", root / "1.2.srt", root / "1.2.en.srt", root / "1.2.pl.srt"]
    assert video_sub_files.match([one, two], subs) == {
        one: [(subs[0], "")], two: [(subs[1], ""), (subs[2], "en"), (subs[3], "pl")]}


def test_a_single_lesson_takes_files_named_after_languages():
    root = Path("/v/Course/01 Start")
    found = video_sub_files.match([root / "Topic.mp4"], [root / "Subs/2_English.srt", root / "Subs/Polish.srt",
                                                         root / "Subs/readme.srt"])
    assert found == {root / "Topic.mp4": [(root / "Subs/2_English.srt", "en"), (root / "Subs/Polish.srt", "pl")]}


def test_matching_is_linear_in_the_number_of_files():
    root = Path("/v/Course")
    lessons = [root / f"{i:04d} Topic {i}.mp4" for i in range(3000)]
    subs = [p.with_suffix(".en.srt") for p in lessons]
    start = time.process_time()
    found = video_sub_files.match(lessons, subs)
    assert len(found) == 3000 and time.process_time() - start < 3


@pytest.mark.parametrize("asked, code", [("en-US", "en"), ("pt_BR", "pt"), ("English", "en"), ("pl", "pl"), ("pol", "pl")])
def test_a_label_with_a_region_counts_as_its_language(asked, code):
    assert video_subtitles.norm_lang(asked) == code


def test_a_lesson_takes_its_subtitles_from_folders_to_the_trash_and_back(libs):  # noqa: F811
    admin = _admin()
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = Path(lib.path) / "Zed Subs" / "Zfolders Course"
        for name in ("01 Setup", "02 Run"):
            videofiles.make_video(course / f"{name}.mp4")
            for folder in ("Subs", "Subs/English"):
                (course / folder).mkdir(parents=True, exist_ok=True)
                (course / folder / f"{name}.srt").write_text(videofiles.srt((name, folder)), encoding="utf-8")
        _scan(db, lib)
        cid = db.scalar(select(VideoCourse.id).where(VideoCourse.path == str(course)))
    first = admin.get(f"/api/videos/{cid}").json()["lessons"][0]
    assert [(s["lang"], s["code"]) for s in first["subtitles"]] == [("", ""), ("en", "en")]
    assert "Subs/English" in admin.get(first["subtitles"][1]["url"]).text
    res = admin.post(f"/api/videos/{cid}/lessons/0/trash", json={"key": first["key"]}, headers=H)
    assert res.status_code == 200, res.text
    left = sorted(p.relative_to(course).as_posix() for p in course.rglob("*") if p.is_file())
    assert left == ["02 Run.mp4", "Subs/02 Run.srt", "Subs/English/02 Run.srt"]
    assert admin.post(f"/api/trash/{res.json()['trash_id']}/restore", headers=H).status_code == 200
    with session_scope() as db:
        row = db.get(VideoCourse, cid)
        assert [json.loads(x.subtitles_json) for x in row.lessons] == [
            [{"rel_path": f"Subs/{n}.srt", "lang": ""}, {"rel_path": f"Subs/English/{n}.srt", "lang": "en"}]
            for n in ("01 Setup", "02 Run")]
        assert videos.attachments_of(row) == ([], False)
