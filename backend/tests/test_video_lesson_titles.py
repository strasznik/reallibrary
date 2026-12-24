"""An administrator's own title for a lesson of a video course: kept across scans, the file on the disk keeps its name.
Made-up names."""

from pathlib import Path

from app.db import session_scope
from app.models import VideoCourse
from app.services import videos
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_video_rules import _lib_course
from tests.test_videos import _admin, _reader, _video_lib, videofiles


def test_an_administrator_names_a_lesson_and_a_rescan_keeps_it(libs):  # noqa: F811
    with session_scope() as db:
        row = _lib_course(db, libs, "Zown Titles", "01 Zown Titles - Setup 1080p.mp4", "02 Zown Titles - Run 1080p.mp4",
                          "03 Zown Titles - End 1080p.mp4")
        cid, folder = row.id, Path(row.path)
    admin = _admin()
    before = admin.get(f"/api/videos/{cid}").json()["lessons"]
    assert [x["title"] for x in before] == ["01 Setup", "02 Run", "03 End"] and not any(x["title_own"] for x in before)
    assert before[1]["name"] == "02 Zown Titles - Run 1080p.mp4"  # the file's own name stays visible
    url = f"/api/videos/{cid}/lessons/1"
    assert _reader().patch(url, json={"key": before[1]["key"], "title": "x"}, headers=H).status_code == 403
    assert admin.patch(url, json={"key": "gone", "title": "x"}, headers=H).status_code == 404
    named = admin.patch(url, json={"key": before[1]["key"], "title": "  03 -  My   words "}, headers=H).json()
    assert [(x["title"], x["title_own"]) for x in named["lessons"]] == [
        ("01 Setup", False), ("03 - My words", True), ("03 End", False)]
    assert "lesson_titles" in named["locked"]
    with session_scope() as db:
        videofiles.make_video(folder / "04 Zown Titles - More 1080p.mp4")
        videos.scan_library(db, _video_lib(db, libs), force=True)
        assert [x.title for x in db.get(VideoCourse, cid).lessons] == ["01 Setup", "03 - My words", "03 End", "04 More"]
    back = admin.patch(url, json={"title": " "}, headers=H).json()
    assert [x["title"] for x in back["lessons"]] == ["01 Setup", "02 Run", "03 End", "04 More"]
    assert "lesson_titles" not in back["locked"] and not any(x["title_own"] for x in back["lessons"])
    assert sorted(p.name for p in folder.iterdir())[1] == "02 Zown Titles - Run 1080p.mp4"  # nothing on the disk changed
