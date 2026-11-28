"""Video courses: no automatic "watched" at a lesson's end (only the owner's choice),
"Mark the course as watched / not watched", the owner's categories (list ops, lock against the AI, kept by a rescan,
library filter, Dump card), "AI description" as a proposal (mocked AI, nothing saved until the PATCH), one lesson into
the trash and back (with its subtitles, its progress kept). Made-up names only."""

import os
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import AiUsage, TrashItem, VideoCourse, VideoProgress
from app.services import ai, trash, video_categories, videos
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin, _course, _dump, _library_course, _reader, _row, _scan, _video_lib, videofiles

MOCK = [{"id": "mock", "kind": "local", "label": "Mock AI", "api_key": "", "model": "m-mock",
         "base_url": "http://127.0.0.1:9/v1"}]


@pytest.fixture
def cats():
    with session_scope() as db:
        settings_store.set_setting(db, "video_categories", ["Programowanie", "Bazy danych", "Sieci"])
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "video_categories", [])


@pytest.fixture
def provider():
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])


# --- the end of a lesson ----------------------------------------------------------------------------------------

def test_a_lesson_played_to_its_end_stays_in_progress_and_positions_are_kept(libs):  # noqa: F811
    cid = _library_course(libs, "Zend Course")
    reader = _reader()
    d = reader.get(f"/api/videos/{cid}").json()
    l0, l1 = d["lessons"][0], d["lessons"][1]
    assert l0["duration_s"] == pytest.approx(30, abs=1)
    reader.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "key": l0["key"], "position": 30.0}, headers=H)
    reader.post(f"/api/videos/{cid}/progress", json={"lesson": 1, "key": l1["key"], "position": 11.25}, headers=H)
    d = reader.get(f"/api/videos/{cid}").json()
    by = {x["idx"]: x["progress"] for x in d["lessons"]}
    assert by[0] == {**by[0], "position": 30.0, "completed": False}  # at its end, not watched
    assert by[1]["position"] == 11.25 and not by[1]["completed"]  # each lesson keeps its own position
    assert d["progress"]["done"] == 0
    home = reader.get("/api/videos/home").json()
    assert cid in [c["id"] for c in home["continue"]]  # still "Watching now"
    # the end-of-lesson card's "Yes": watched; a later save without "completed" keeps it
    yes = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "position": 30.0, "completed": True}, headers=H)
    assert yes.json()["completed"]
    again = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "position": 2.0}, headers=H)
    assert again.json()["completed"] and again.json()["position"] == 2.0
    # a late save (``age``) never overwrites a newer one
    late = reader.post(f"/api/videos/{cid}/progress", json={"lesson": 1, "position": 1.0, "age": 3600}, headers=H)
    assert late.json()["kept"] is True
    assert reader.get(f"/api/videos/{cid}").json()["lessons"][1]["progress"]["position"] == 11.25


# --- the whole course watched / not watched -------------------------------------------------------------------------

def test_mark_the_whole_course_watched_and_not_watched_per_user(libs):  # noqa: F811
    cid = _library_course(libs, "Zwhole Course")
    reader, admin = _reader(), _admin()
    reader.post(f"/api/videos/{cid}/progress", json={"lesson": 2, "position": 7.5}, headers=H)
    admin.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "position": 4.0}, headers=H)
    res = reader.post(f"/api/videos/{cid}/watched", json={"watched": True}, headers=H)
    assert res.status_code == 200 and res.json()["progress"]["completed"]
    d = reader.get(f"/api/videos/{cid}").json()
    assert all(x["progress"]["completed"] for x in d["lessons"])
    assert d["lessons"][2]["progress"]["position"] == 7.5  # positions kept
    assert cid not in [c["id"] for c in reader.get("/api/videos/home").json()["continue"]]
    listed = next(c for c in reader.get("/api/videos").json()["items"] if c["id"] == cid)
    assert listed["progress"]["completed"]
    # the other user's progress is untouched
    mine = admin.get(f"/api/videos/{cid}").json()
    assert mine["progress"]["done"] == 0 and mine["lessons"][0]["progress"]["position"] == 4.0
    off = reader.post(f"/api/videos/{cid}/watched", json={"watched": False}, headers=H)
    assert off.status_code == 200 and off.json()["progress"] is None
    d = reader.get(f"/api/videos/{cid}").json()
    assert all(x["progress"] is None for x in d["lessons"])  # every lesson from 0
    assert cid not in [c["id"] for c in reader.get("/api/videos/home").json()["continue"]]
    assert admin.get(f"/api/videos/{cid}").json()["lessons"][0]["progress"]["position"] == 4.0


# --- categories -------------------------------------------------------------------------------------------------

def test_category_list_add_rename_order_and_delete_with_move_or_clear(libs, cats):  # noqa: F811
    admin, reader = _admin(), _reader()
    assert reader.post("/api/admin/video-categories", json={"name": "X"}, headers=H).status_code == 403
    assert admin.post("/api/admin/video-categories", json={"name": "  Chmura   AWS "}, headers=H).status_code == 200
    assert admin.post("/api/admin/video-categories", json={"name": "programowanie"}, headers=H).status_code == 400
    a = _library_course(libs, "Zcat A")
    b = _library_course(libs, "Zcat B")
    assert admin.patch(f"/api/videos/{a}", json={"category": "sieci"}, headers=H).json()["category"] == "Sieci"
    assert admin.patch(f"/api/videos/{b}", json={"category": "Sieci"}, headers=H).status_code == 200
    assert admin.patch(f"/api/videos/{b}", json={"category": "Gotowanie"}, headers=H).status_code == 400  # not listed
    lst = reader.get("/api/video-categories").json()
    assert [c["name"] for c in lst["categories"]] == ["Programowanie", "Bazy danych", "Sieci", "Chmura AWS"]
    assert {c["name"]: c["courses"] for c in lst["categories"]}["Sieci"] == 2
    ren = admin.post("/api/admin/video-categories/rename", json={"old": "SIECI", "new": "Sieci komputerowe"}, headers=H)
    assert ren.status_code == 200 and ren.json()["courses_changed"] == 2
    assert reader.get(f"/api/videos/{a}").json()["category"] == "Sieci komputerowe"
    order = ["Sieci komputerowe", "Programowanie", "Bazy danych", "Chmura AWS"]
    assert admin.put("/api/admin/video-categories/order", json={"names": order}, headers=H).status_code == 200
    assert admin.put("/api/admin/video-categories/order", json={"names": order[:2]}, headers=H).status_code == 400
    assert [c["name"] for c in reader.get("/api/video-categories").json()["categories"]] == order
    busy = admin.post("/api/admin/video-categories/delete", json={"name": "Sieci komputerowe"}, headers=H)
    assert busy.status_code == 409
    moved = admin.post("/api/admin/video-categories/delete", json={"name": "Sieci komputerowe",
                                                                    "move_to": "Programowanie"}, headers=H)
    assert moved.status_code == 200 and moved.json()["courses_changed"] == 2
    assert reader.get(f"/api/videos/{b}").json()["category"] == "Programowanie"
    cleared = admin.post("/api/admin/video-categories/delete", json={"name": "Programowanie", "clear": True}, headers=H)
    assert cleared.status_code == 200
    assert reader.get(f"/api/videos/{a}").json()["category"] is None
    assert reader.get("/api/video-categories").json()["uncategorized"] >= 2
    assert admin.post("/api/admin/video-categories/delete", json={"name": "Bazy danych"}, headers=H).status_code == 200


def test_category_is_locked_kept_by_a_rescan_and_filters_the_library(libs, cats):  # noqa: F811
    admin, reader = _admin(), _reader()
    a = _library_course(libs, "Zfilter Alpha")
    b = _library_course(libs, "Zfilter Beta")
    res = admin.patch(f"/api/videos/{a}", json={"category": "bazy DANYCH"}, headers=H)
    assert res.status_code == 200 and res.json()["category"] == "Bazy danych" and "category" in res.json()["locked"]
    assert reader.patch(f"/api/videos/{a}", json={"category": "Sieci"}, headers=H).status_code == 403
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = Path(db.get(VideoCourse, a).path)
        videofiles.make_video(course / "02 - Deep Dive" / "11 Lesson 11.mp4")  # something changed: read again
        videos.scan_library(db, lib, force=True)
        db.commit()
        row = db.get(VideoCourse, a)
        assert row.lesson_count == 7 and row.category == "Bazy danych"
    items = reader.get("/api/videos?category=bazy%20danych").json()["items"]
    assert [c["id"] for c in items] == [a] and items[0]["category"] == "Bazy danych"
    none = [c["id"] for c in reader.get("/api/videos?category=none").json()["items"]]
    assert b in none and a not in none
    assert reader.get("/api/videos?category=Sieci").json()["items"] == []
    cleared = admin.patch(f"/api/videos/{a}", json={"category": ""}, headers=H)
    assert cleared.json()["category"] is None and "category" in cleared.json()["locked"]  # cleared by the owner


def test_dump_card_category_survives_the_accept(libs, cats):  # noqa: F811
    admin = _admin()
    with session_scope() as db:
        dump = _dump(db)
        _video_lib(db, libs)
        folder = Path(dump.path) / "Videos" / "Zdumpcat Course"
        videofiles.make_video(folder / "01 - Start" / "1 Hello.mp4")
        videofiles.make_video(folder / "01 - Start" / "2 World.mp4")
        old = time.time() - 3600
        for f in folder.rglob("*"):
            os.utime(f, (old, old))
        videos.scan_dump(db, dump)
        db.commit()
        cid = _row(db, folder).id
    assert admin.patch(f"/api/videos/{cid}", json={"category": "Sieci", "author": "Zed Trainer"},
                       headers=H).status_code == 200
    item = next(i for i in admin.get("/api/dump/videos").json()["items"] if i["id"] == cid)
    assert item["category"] == "Sieci" and "category" in item["locked"]
    res = admin.post(f"/api/dump/videos/{cid}/accept", headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["category"] == "Sieci" and not res.json()["is_dump"]


# --- AI description -----------------------------------------------------------------------------------------------

def test_ai_description_is_a_proposal_with_a_category_from_the_list_or_a_new_one(libs, cats, provider, monkeypatch):  # noqa: F811
    cid = _library_course(libs, "Zai Course")
    admin, reader = _admin(), _reader()
    seen = []
    answer = {"description": "Kurs uczy podstaw.", "category": "bazy danych"}

    def send(settings, prompt, cover, system=None, schema=None):
        seen.append((settings, prompt, system, schema))
        ai._got_usage("openai", {"prompt_tokens": 300, "completion_tokens": 40})
        return dict(answer)

    monkeypatch.setattr(ai, "_send", send)
    assert reader.post(f"/api/videos/{cid}/describe-ai?lang=pl", headers=H).status_code == 403
    res = admin.post(f"/api/videos/{cid}/describe-ai?lang=pl", headers=H)
    assert res.status_code == 200, res.text
    assert res.json() == {"description": "Kurs uczy podstaw.", "category": "Bazy danych", "category_new": False,
                          "category_kept": False}
    settings, prompt, system, schema = seen[0]
    assert settings["_language"] == "Polish" and "Polish" in system
    assert "Zai Course" in prompt and "02 - Deep Dive" in prompt and "slides.pdf" in prompt and "Lesson 10" in prompt
    assert '"Programowanie"' in prompt and schema["required"] == ["description", "category"]
    d = admin.get(f"/api/videos/{cid}").json()
    assert d["description"] is None and d["category"] is None  # nothing saved
    with session_scope() as db:
        row = db.scalars(select(AiUsage).where(AiUsage.job == "manual:video_describe")
                         .order_by(AiUsage.id.desc())).first()
        assert row is not None and row.input_tokens == 300 and row.ok
    # the owner accepts by saving the dialog
    saved = admin.patch(f"/api/videos/{cid}", json={"description": res.json()["description"],
                                                    "category": res.json()["category"]}, headers=H).json()
    assert saved["description"] == "Kurs uczy podstaw." and saved["category"] == "Bazy danych"
    # no category of the list fits -> a new one is PROPOSED, the list
    # does not grow from the proposal alone
    answer["category"] = "Gotowanie"
    with session_scope() as db:
        db.get(VideoCourse, cid).locked_fields_json = "[]"
    out = admin.post(f"/api/videos/{cid}/describe-ai", headers=H).json()
    assert out["category"] == "Gotowanie" and out["category_new"] is True
    with session_scope() as db:
        assert "Gotowanie" not in video_categories.category_list(db)
    # the owner's choice stays: a locked category gets no proposal
    admin.patch(f"/api/videos/{cid}", json={"category": "Sieci"}, headers=H)
    answer["category"] = "Programowanie"
    out = admin.post(f"/api/videos/{cid}/describe-ai", headers=H).json()
    assert out["category"] is None and out["category_kept"] is True
    assert admin.get(f"/api/videos/{cid}").json()["category"] == "Sieci"
    with session_scope() as db:
        assert video_categories.ai_pick(db, db.get(VideoCourse, cid), "Programowanie") is None
    # nothing usable: 404; the AI down: 400
    answer.update(description=None, category=None)
    assert admin.post(f"/api/videos/{cid}/describe-ai", headers=H).status_code == 404

    def down(*a, **kw):
        raise ai.ProviderUnavailable("Cannot reach http://127.0.0.1:9/v1: refused")

    monkeypatch.setattr(ai, "_send", down)
    assert admin.post(f"/api/videos/{cid}/describe-ai", headers=H).status_code == 400


def test_ai_description_without_a_provider_is_refused(libs):  # noqa: F811
    cid = _library_course(libs, "Znoai Course")
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])
    assert _admin().post(f"/api/videos/{cid}/describe-ai", headers=H).status_code == 400


# --- one lesson into the trash -----------------------------------------------------------------------------------

def _lesson_course(libs, title: str) -> tuple[int, Path]:  # noqa: F811
    """Chapter 1 with two lessons (the first with two subtitle files), chapter 2 with one lesson."""
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = Path(lib.path) / "Zlesson Trainer" / title
        videofiles.make_video(course / "01 - One" / "1 First.mp4")
        videofiles.make_video(course / "01 - One" / "2 Second.mp4")
        videofiles.make_video(course / "02 - Two" / "1 Only.mp4")
        (course / "01 - One" / "1 First.srt").write_text(videofiles.srt(), encoding="utf-8")
        (course / "01 - One" / "1 First.pl.srt").write_text(videofiles.srt(("Raz", "Dwa")), encoding="utf-8")
        (course / "01 - One" / "notes.txt").write_text("stays", encoding="utf-8")
        old = time.time() - 3600
        for f in course.rglob("*"):
            os.utime(f, (old, old))
        _scan(db, lib)
        return _row(db, course).id, course


def test_one_lesson_goes_to_the_trash_with_its_subtitles_and_comes_back(libs):  # noqa: F811
    cid, course = _lesson_course(libs, "Zlesson Course")
    admin, reader = _admin(), _reader()
    d = admin.get(f"/api/videos/{cid}").json()
    first = d["lessons"][0]
    assert first["name"] == "1 First.mp4" and len(first["subtitles"]) == 2
    admin.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "key": first["key"], "position": 9.5}, headers=H)
    assert reader.post(f"/api/videos/{cid}/lessons/0/trash", json={"key": first["key"]}, headers=H).status_code == 403
    res = admin.post(f"/api/videos/{cid}/lessons/0/trash", json={"key": first["key"]}, headers=H)
    assert res.status_code == 200, res.text
    ch1 = course / "01 - One"
    assert not (ch1 / "1 First.mp4").exists() and not (ch1 / "1 First.srt").exists()
    assert not (ch1 / "1 First.pl.srt").exists()
    assert (ch1 / "2 Second.mp4").is_file() and (ch1 / "notes.txt").is_file()  # nothing else moved
    after = res.json()["course"]
    assert after["lesson_count"] == 2 and [x["name"] for x in after["lessons"]] == ["2 Second.mp4", "1 Only.mp4"]
    assert after["duration_s"] == pytest.approx(60, abs=2)
    with session_scope() as db:
        item = db.get(TrashItem, res.json()["trash_id"])
        trash_dir = Path(item.trash_path)
        assert item.video_id == cid and videos.is_lesson_item(item) and videos.is_attachment_item(item)
        assert sorted(p.name for p in trash_dir.iterdir()) == ["1 First.mp4", "1 First.pl.srt", "1 First.srt"]
        assert db.get(VideoCourse, cid).trashed is False  # the course itself stays
        assert db.scalar(select(VideoProgress).where(VideoProgress.course_id == cid)) is not None  # kept
    listed = next(i for i in admin.get("/api/trash").json()["items"] if i["id"] == res.json()["trash_id"])
    assert listed["file_name"] == "1 First.mp4" and listed["snapshot"]["lesson"]
    back = admin.post(f"/api/trash/{res.json()['trash_id']}/restore", headers=H)
    assert back.status_code == 200 and back.json()["video_id"] == cid
    assert (ch1 / "1 First.mp4").is_file() and (ch1 / "1 First.srt").is_file() and (ch1 / "1 First.pl.srt").is_file()
    assert not trash_dir.exists()
    d = admin.get(f"/api/videos/{cid}").json()
    assert d["lesson_count"] == 3 and d["lessons"][0]["progress"]["position"] == 9.5  # progress back with it


def test_a_lesson_leaving_its_chapter_empty_and_the_last_lesson(libs):  # noqa: F811
    cid, course = _lesson_course(libs, "Zlast Course")
    admin = _admin()
    d = admin.get(f"/api/videos/{cid}").json()
    only = next(x for x in d["lessons"] if x["name"] == "1 Only.mp4")
    admin.post(f"/api/videos/{cid}/progress", json={"lesson": only["idx"], "position": 3.0}, headers=H)
    res = admin.post(f"/api/videos/{cid}/lessons/{only['idx']}/trash", json={"key": only["key"]}, headers=H)
    assert res.status_code == 200, res.text
    assert not (course / "02 - Two").exists()  # the emptied chapter folder goes
    assert len(res.json()["course"]["chapters"]) == 1
    # a file of the same name appeared meanwhile: the restore refuses instead of making a twin
    videofiles.make_video(course / "02 - Two" / "1 Only.mp4")
    with session_scope() as db:
        item = db.get(TrashItem, res.json()["trash_id"])
        with pytest.raises(ValueError):
            videos.restore(db, item)
    (course / "02 - Two" / "1 Only.mp4").unlink()
    (course / "02 - Two").rmdir()
    assert admin.post(f"/api/trash/{res.json()['trash_id']}/restore", headers=H).status_code == 200
    assert (course / "02 - Two" / "1 Only.mp4").is_file()
    # deleted for good: its files and its progress rows go, the course stays
    res = admin.post(f"/api/videos/{cid}/lessons/{only['idx']}/trash", json={"key": only["key"]}, headers=H)
    with session_scope() as db:
        item = db.get(TrashItem, res.json()["trash_id"])
        trash_dir = Path(item.trash_path)
        trash.delete_item(db, item)
        db.commit()
        assert db.get(VideoCourse, cid) is not None
        assert db.scalar(select(VideoProgress).where(VideoProgress.course_id == cid,
                                                     VideoProgress.rel_path == "02 - Two/1 Only.mp4")) is None
    assert not trash_dir.exists()
    # the course's last lesson is the course itself: refused
    d = admin.get(f"/api/videos/{cid}").json()
    second = d["lessons"][1]
    assert admin.post(f"/api/videos/{cid}/lessons/{second['idx']}/trash", json={"key": second["key"]},
                      headers=H).status_code == 200
    last = admin.get(f"/api/videos/{cid}").json()["lessons"]
    assert len(last) == 1
    refused = admin.post(f"/api/videos/{cid}/lessons/{last[0]['idx']}/trash", json={"key": last[0]["key"]}, headers=H)
    assert refused.status_code == 400 and "whole course" in refused.json()["detail"]
    assert (course / "01 - One" / "1 First.mp4").is_file()


def test_a_crash_after_the_lesson_trash_commit_keeps_the_trash(libs, monkeypatch):  # noqa: F811
    cid, course = _lesson_course(libs, "Zcrash Course")
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        lesson = c.lessons[1]
        monkeypatch.setattr(videos.audiobooks.Move, "finish", lambda self: None)  # the journal stays: a "crash"
        item = videos.trash_lesson(db, c, lesson)
        item_path = Path(item.trash_path)
    monkeypatch.undo()
    with session_scope() as db:
        assert videos.recover_moves(db) == 1
    assert (item_path / "2 Second.mp4").is_file() and not (course / "01 - One" / "2 Second.mp4").exists()
    assert not videos.audiobooks.pending_moves(videos.LESSON_KIND)


# --- lesson order -------------------------------------------------------------------------------

def test_lesson_number_detection():
    assert not videos.has_lesson_number("qzxwvopt - 1280x720 240K.mp4")
    assert not videos.has_lesson_number("plmokijn - 1280x720 342K")
    assert not videos.has_lesson_number("Intro 720p x264 60fps 2023.mkv")
    assert not videos.has_lesson_number("Setup.mp4")
    assert videos.has_lesson_number("01 Intro.mp4") and videos.has_lesson_number("Lesson 3 - Pods.mp4")
    assert videos.has_lesson_number("s01e02.mp4") and videos.has_lesson_number("Part 2 - 1280x720.mp4")
    assert videos.chapter_by_date(["akg - 1280x720 240K.mp4", "amc - 1280x720 342K.mp4"])
    assert not videos.chapter_by_date(["akg.mp4", "2 Second.mp4"])  # one numbered name: by name
    assert not videos.chapter_by_date(["only.mp4"])


def _random_course(root: Path, title: str, stamps: dict[str, float]) -> Path:
    course = root / title
    for name, at in stamps.items():
        f = videofiles.make_video(course / name)
        os.utime(f, (at, at))
    return course


RANDOM_STEMS = {"zq - 1280x720 240K.mp4": 1000.0, "ab - 1280x720 342K.mp4": 1001.0, "mm - 1280x720 100K.mp4": 1000.0,
          "cd - 1280x720 200K.mp4": 1001.0, "kk - 1280x720 300K.mp4": 999.0}
DATE_ORDER = ["kk - 1280x720 300K.mp4", "mm - 1280x720 100K.mp4", "zq - 1280x720 240K.mp4",
              "ab - 1280x720 342K.mp4", "cd - 1280x720 200K.mp4"]


def test_unnumbered_lessons_go_by_file_date_numbered_ones_by_name(libs, tmp_path):  # noqa: F811
    course = _random_course(tmp_path, "Zrandom Course", RANDOM_STEMS)
    found = videos.course_at(course, True)
    assert videos.order_lessons(found) == "date"
    assert [x.path.name for x in found.lessons] == DATE_ORDER  # oldest first, ties by name
    numbered = _random_course(tmp_path, "Znum Course", {"10 Ten.mp4": 1.0, "2 Two.mp4": 3.0, "1 One.mp4": 2.0})
    found = videos.course_at(numbered, True)
    assert videos.order_lessons(found) == "name"
    assert [x.path.name for x in found.lessons] == ["1 One.mp4", "2 Two.mp4", "10 Ten.mp4"]
    found = videos.course_at(numbered, True)
    videos.order_lessons(found, "date")
    assert [x.path.name for x in found.lessons] == ["10 Ten.mp4", "1 One.mp4", "2 Two.mp4"]


def test_order_switch_manual_order_new_and_vanished_files_and_progress(libs):  # noqa: F811
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = _random_course(Path(lib.path) / "Zorder Trainer", "Zorder Course", RANDOM_STEMS)
        _scan(db, lib)
        cid = _row(db, course).id
    admin, reader = _admin(), _reader()
    d = admin.get(f"/api/videos/{cid}").json()
    assert [x["name"] for x in d["lessons"]] == DATE_ORDER and d["lesson_order"] is None
    assert d["lesson_order_auto"] == "date"
    reader.post(f"/api/videos/{cid}/progress", json={"lesson": 0, "key": d["lessons"][0]["key"], "position": 6.5},
                headers=H)  # "kk" watched to 6.5 s
    assert reader.patch(f"/api/videos/{cid}", json={"lesson_order": "name"}, headers=H).status_code == 403
    by_name = admin.patch(f"/api/videos/{cid}", json={"lesson_order": "name"}, headers=H).json()
    assert [x["name"] for x in by_name["lessons"]] == sorted(RANDOM_STEMS) and "lesson_order" in by_name["locked"]
    with session_scope() as db:  # a rescan keeps the owner's choice
        videos.scan_library(db, _video_lib(db, libs), force=True)
        db.commit()
    assert [x["name"] for x in admin.get(f"/api/videos/{cid}").json()["lessons"]] == sorted(RANDOM_STEMS)
    manual = ["cd - 1280x720 200K.mp4", "kk - 1280x720 300K.mp4", "ab - 1280x720 342K.mp4",
              "zq - 1280x720 240K.mp4", "mm - 1280x720 100K.mp4"]
    res = admin.patch(f"/api/videos/{cid}", json={"lesson_order": "manual", "lesson_order_paths": manual}, headers=H)
    assert res.status_code == 200 and [x["name"] for x in res.json()["lessons"]] == manual
    assert admin.patch(f"/api/videos/{cid}", json={"lesson_order": "manual", "lesson_order_paths": ["nope.mp4"]},
                       headers=H).status_code == 400
    assert admin.patch(f"/api/videos/{cid}", json={"lesson_order": "sideways"}, headers=H).status_code == 400
    # progress follows the lesson (by its path), wherever it is now
    mine = reader.get(f"/api/videos/{cid}").json()
    kk = next(x for x in mine["lessons"] if x["name"] == "kk - 1280x720 300K.mp4")
    assert kk["idx"] == 1 and kk["progress"]["position"] == 6.5 and mine["progress"]["last_lesson"] == 1
    # a new file goes to the end, a vanished one drops out; the rescan keeps the manual order
    videofiles.make_video(course / "aa - 1280x720 50K.mp4")
    os.utime(course / "aa - 1280x720 50K.mp4", (1.0, 1.0))
    (course / "ab - 1280x720 342K.mp4").unlink()
    with session_scope() as db:
        videos.scan_library(db, _video_lib(db, libs), force=True)
        db.commit()
    names = [x["name"] for x in admin.get(f"/api/videos/{cid}").json()["lessons"]]
    assert names == ["cd - 1280x720 200K.mp4", "kk - 1280x720 300K.mp4", "zq - 1280x720 240K.mp4",
                     "mm - 1280x720 100K.mp4", "aa - 1280x720 50K.mp4"]
    back = admin.patch(f"/api/videos/{cid}", json={"lesson_order": "auto"}, headers=H).json()
    assert back["lesson_order"] is None and "lesson_order" not in back["locked"]
    assert [x["name"] for x in back["lessons"]][0] == "aa - 1280x720 50K.mp4"  # by date again (oldest first)


def test_a_manual_order_survives_the_dump_accept(libs):  # noqa: F811
    admin = _admin()
    with session_scope() as db:
        dump = _dump(db)
        _video_lib(db, libs)
        course = _random_course(Path(dump.path) / "Videos", "Zrandom Dump", RANDOM_STEMS)
        videos.scan_dump(db, dump)
        db.commit()
        cid = _row(db, course).id
    d = admin.get(f"/api/videos/{cid}").json()
    assert [x["name"] for x in d["lessons"]] == DATE_ORDER  # the Dump card too
    manual = list(reversed(DATE_ORDER))
    assert admin.patch(f"/api/videos/{cid}", json={"lesson_order": "manual", "lesson_order_paths": manual,
                                                  "author": "Zed Trainer"}, headers=H).status_code == 200
    res = admin.post(f"/api/dump/videos/{cid}/accept", headers=H)
    assert res.status_code == 200, res.text
    assert [x["name"] for x in res.json()["lessons"]] == manual
    with session_scope() as db:
        row = db.get(VideoCourse, cid)
        moved = Path(row.path)
        assert not row.library.is_dump
        assert (moved / "kk - 1280x720 300K.mp4").stat().st_mtime == 999.0  # dates kept by the move
        videos.scan_library(db, row.library, force=True)
        db.commit()
    assert [x["name"] for x in admin.get(f"/api/videos/{cid}").json()["lessons"]] == manual
    admin.patch(f"/api/videos/{cid}", json={"lesson_order": "auto"}, headers=H)
    assert [x["name"] for x in admin.get(f"/api/videos/{cid}").json()["lessons"]] == DATE_ORDER
