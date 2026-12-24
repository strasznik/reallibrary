"""The AI proposes a category of the owner's list for video courses
(services/video_category_ai.py): queued after a Dump scan for new courses, a one-off batch for courses without one,
stored as proposals, shown on the Dump card / the course page / the review list, applied on the Dump accept unless the
owner picked a category, accepted / changed / rejected by the owner, following renames and deletes of the list. The AI
is faked (no network). Made-up names only."""

import json
import os
import shutil
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import VideoCourse
from app.services import ai, ai_fill, coverage_recalc, video_categories, video_category_ai, videos
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin, _dump, _library_course, _row, _video_lib, videofiles

CATS = ["Programowanie", "Pianino", "Joga", "Inne"]
PREFIX = "Zcatai"


class Ctx:
    def __init__(self):
        self.failed = []
        self.total = None

    def update(self, **kw):
        self.total = kw.get("total", self.total)

    def fail_item(self, item, error):
        self.failed.append((item, error))


@pytest.fixture
def setup(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "video_categories", list(CATS))
        settings_store.set_setting(db, "auto_ai_fill", True)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local",
                                                               "_language": "Polish"}])
    monkeypatch.setattr(coverage_recalc, "owner_ai_waiting", lambda db: False)
    queued: list = []
    real_enqueue = jobs.enqueue

    def enqueue(job_type, params=None, **kw):
        if job_type != video_category_ai.JOB:
            return real_enqueue(job_type, params, **kw)
        queued.append((job_type, params, kw))
        return 9000 + len(queued)

    monkeypatch.setattr(jobs, "enqueue", enqueue)
    real_all = video_category_ai._all_courses
    # other modules' courses are not this test's business
    monkeypatch.setattr(video_category_ai, "_all_courses",
                        lambda db: [c for c in real_all(db) if PREFIX in (c.title or "") + c.path])
    yield queued
    with session_scope() as db:
        settings_store.set_setting(db, "video_categories", [])
        for c in db.scalars(select(VideoCourse).where(VideoCourse.path.like(f"%{PREFIX}%"))):
            # out of every later list and scan: the folder and the row go (a trashed row with its folder still on disk
            # made later scans try a second row for the same path; a missing row is re-attached by its files' stamp)
            shutil.rmtree(c.path, ignore_errors=True)
            db.delete(c)


def _answers(table: dict, asked: list):
    """A fake AI: the answer for the first key of ``table`` found in the course title."""

    def fake(settings, data):
        asked.append(data)
        key = next(k for k in table if k in data["title"])
        return dict(table[key])

    return fake


def _dump_course(db, libs, name: str, lessons=("1 Hello.mp4", "2 World.mp4")) -> int:  # noqa: F811
    dump = _dump(db)
    _video_lib(db, libs)
    folder = Path(dump.path) / "Videos" / name
    for lesson in lessons:
        videofiles.make_video(folder / "01 - Start" / lesson)
    (folder / "scales.pdf").write_bytes(b"%PDF-1.4 scales")
    old = time.time() - 3600
    for f in folder.rglob("*"):
        os.utime(f, (old, old))
    videos.scan_dump(db, dump)
    db.commit()
    return _row(db, folder).id


def _course(db, cid) -> VideoCourse:
    return db.get(VideoCourse, cid)


def test_a_new_dump_course_is_queued_and_gets_a_proposal_from_the_list(libs, setup, monkeypatch):  # noqa: F811
    asked: list = []
    monkeypatch.setattr(video_category_ai, "ask", _answers(
        {"Keyrunner": {"category": "pianino", "confidence": 0.82, "reason": "Ćwiczenia gam."}}, asked))
    with session_scope() as db:
        cid = _dump_course(db, libs, f"Anna Teacher - {PREFIX} Keyrunner Basics")
        assert video_category_ai.state(_course(db, cid)) == video_category_ai.QUEUED
    assert [q[0] for q in setup] == [video_category_ai.JOB] and setup[0][2] == {}  # background (tier 3)
    with session_scope() as db:
        out = video_category_ai.run(db, Ctx())
    assert out.startswith("Video categories: 1 courses asked, 1 got a proposal")
    data = asked[0]
    # names only: title, folder, author, chapters, lessons, attachments, the list
    assert data["title"] == f"{PREFIX} Keyrunner Basics" and data["author_or_platform"] == "Anna Teacher"
    assert data["folder_name"] == f"Anna Teacher - {PREFIX} Keyrunner Basics"
    assert data["lessons"] == ["1 Hello", "2 World"] and data["attachments"] == ["scales.pdf"]
    assert data["video_categories"] == CATS and data["chapters"][0]["folder"] == "01 - Start"
    with session_scope() as db:
        c = _course(db, cid)
        assert c.category is None  # a proposal, never written by the job
        stored = json.loads(c.category_ai_json)
        assert stored["state"] == "proposed" and stored["category"] == "Pianino" and stored["source"] == "dump"
    item = next(i for i in _admin().get("/api/dump/videos").json()["items"] if i["id"] == cid)
    assert item["category"] is None and item["category_ai"]["category"] == "Pianino"
    assert item["category_ai"]["reason"] == "Ćwiczenia gam."
    # a rescan of the same course never asks again
    setup.clear()
    with session_scope() as db:
        video_category_ai.queue_new(db, [cid])
    assert setup == []
    # the Dump accept applies it (not locked: the owner did not pick it)
    res = _admin().post(f"/api/dump/videos/{cid}/accept", headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["category"] == "Pianino" and "category" not in res.json()["locked"]
    assert res.json()["category_ai"] is None
    with session_scope() as db:
        assert video_category_ai.state(_course(db, cid)) == video_category_ai.ACCEPTED


def test_the_owners_choice_wins_over_the_proposal(libs, setup, monkeypatch):  # noqa: F811
    monkeypatch.setattr(video_category_ai, "ask", _answers(
        {"Owner": {"category": "Pianino", "confidence": 0.9, "reason": "x"},
         "Meanwhile": {"category": "Pianino", "confidence": 0.9, "reason": "x"}}, []))
    admin = _admin()
    with session_scope() as db:
        cid = _dump_course(db, libs, f"{PREFIX} Owner Course")
        later = _dump_course(db, libs, f"{PREFIX} Meanwhile Course")
    # the owner picks another category on the card while the job has not asked yet: the job skips it
    admin.patch(f"/api/videos/{later}", json={"category": "Joga"}, headers=H)
    with session_scope() as db:
        out = video_category_ai.run(db, Ctx())
    assert "1 got a proposal" in out and "1 chosen by the owner meanwhile" in out
    with session_scope() as db:
        assert video_category_ai.state(_course(db, later)) == video_category_ai.SKIPPED
    # a proposal waiting, then the owner picks another one: his pick wins, the accept keeps it
    item = next(i for i in admin.get("/api/dump/videos").json()["items"] if i["id"] == cid)
    assert item["category_ai"]["category"] == "Pianino"
    admin.patch(f"/api/videos/{cid}", json={"category": "Programowanie"}, headers=H)
    item = next(i for i in admin.get("/api/dump/videos").json()["items"] if i["id"] == cid)
    assert item["category"] == "Programowanie" and item["category_ai"] is None
    res = admin.post(f"/api/dump/videos/{cid}/accept", headers=H).json()
    assert res["category"] == "Programowanie" and "category" in res["locked"]
    with session_scope() as db:
        assert video_category_ai.state(_course(db, cid)) == video_category_ai.CHANGED
    # a cleared category (the owner's lock without a value) is never proposed for
    with session_scope() as db:
        c = _course(db, later)
        c.category = None
        db.commit()
        assert not video_category_ai.wants(c)
        assert video_category_ai.shown(c, CATS) is None


def test_an_answer_outside_the_list_null_or_unsure_gives_no_proposal(libs, setup, monkeypatch):  # noqa: F811
    monkeypatch.setattr(video_category_ai, "ask", _answers({
        "Outside": {"category": "Gotowanie", "confidence": 0.95, "reason": "x"},
        "Nulled": {"category": None, "confidence": 0.2, "reason": "too little"},
        "Unsure": {"category": "Joga", "confidence": 0.3, "reason": "x"},
        "Other": {"category": "inne", "confidence": 0.7, "reason": "fits nothing else"}}, []))
    with session_scope() as db:
        ids = [_dump_course(db, libs, f"{PREFIX} {n} Course") for n in ("Outside", "Nulled", "Unsure", "Other")]
        out = video_category_ai.run(db, Ctx())
    assert "4 courses asked, 1 got a proposal, 3 without a fitting category" in out
    with session_scope() as db:
        states = [video_category_ai.state(_course(db, i)) for i in ids]
        assert states == ["none", "none", "none", "proposed"]
        assert json.loads(_course(db, ids[0]).category_ai_json)["category"] == "Gotowanie"  # kept for the record
        assert video_category_ai.shown(_course(db, ids[0]), CATS) is None
        assert video_category_ai.shown(_course(db, ids[3]), CATS)["category"] == "Inne"  # the AI said so itself
    # the Dump accept without a proposal leaves the category empty
    res = _admin().post(f"/api/dump/videos/{ids[0]}/accept", headers=H).json()
    assert res["category"] is None


def test_nothing_is_queued_without_categories_or_with_the_automatic_ai_off(libs, setup):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "auto_ai_fill", False)
        off = _dump_course(db, libs, f"{PREFIX} Autooff Course")
        settings_store.set_setting(db, "auto_ai_fill", True)
        settings_store.set_setting(db, "video_categories", [])
        empty = _dump_course(db, libs, f"{PREFIX} Emptylist Course")
        assert video_category_ai.proposal(_course(db, off)) is None
        assert video_category_ai.proposal(_course(db, empty)) is None
    assert setup == []


def test_the_batch_queues_only_courses_without_a_category_and_the_review(libs, setup, monkeypatch):  # noqa: F811
    admin = _admin()
    a = _library_course(libs, f"{PREFIX} Alpha")
    b = _library_course(libs, f"{PREFIX} Beta")
    chosen = _library_course(libs, f"{PREFIX} Chosen")
    rejected = _library_course(libs, f"{PREFIX} Rejected")
    admin.patch(f"/api/videos/{chosen}", json={"category": "Joga"}, headers=H)
    with session_scope() as db:
        video_category_ai._store(_course(db, rejected), {"state": "rejected", "category": "Joga"})
        db.commit()
    review = admin.get("/api/admin/video-categories/ai").json()
    assert review["eligible"] == 2 and review["again"] == 1 and review["items"] == [] and review["ai"] is True
    res = admin.post("/api/admin/video-categories/ai", json={}, headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["queued"] == 2 and setup[-1][0] == video_category_ai.JOB and setup[-1][2] == {"by_owner": True}
    with session_scope() as db:
        assert {i for i in video_category_ai.pending_ids(db)} == {a, b}
        assert video_category_ai.state(_course(db, rejected)) == "rejected"  # not proposed again
    monkeypatch.setattr(video_category_ai, "ask", _answers(
        {"Alpha": {"category": "Programowanie", "confidence": 0.9, "reason": "Programowanie."},
         "Beta": {"category": "Joga", "confidence": 0.8, "reason": "Pływanie."}}, []))
    with session_scope() as db:
        assert "2 got a proposal" in video_category_ai.run(db, Ctx())
    review = admin.get("/api/admin/video-categories/ai").json()
    assert [(x["id"], x["category"]) for x in review["items"]] == [(a, "Programowanie"), (b, "Joga")]
    assert review["proposals"] == 2 and review["eligible"] == 0
    with session_scope() as db:
        assert _course(db, a).category is None  # proposals, not applied
    # the course page shows it to the admin
    assert admin.get(f"/api/videos/{a}").json()["category_ai"]["category"] == "Programowanie"
    # accept -> the owner's choice (locked); change -> another name; reject -> gone for good
    acc = admin.post(f"/api/videos/{a}/category-ai/accept", json={}, headers=H).json()
    assert acc["category"] == "Programowanie" and "category" in acc["locked"] and acc["category_ai"] is None
    chg = admin.post(f"/api/videos/{b}/category-ai/accept", json={"category": "pianino"}, headers=H).json()
    assert chg["category"] == "Pianino"
    assert admin.post(f"/api/videos/{b}/category-ai/accept", json={"category": "Nope"}, headers=H).status_code == 400
    with session_scope() as db:
        assert video_category_ai.state(_course(db, a)) == "accepted"
        assert video_category_ai.state(_course(db, b)) == "changed"
    # "again": the rejected one is asked once more only when the owner says so
    res = admin.post("/api/admin/video-categories/ai", json={"again": True}, headers=H).json()
    assert res["queued"] == 1
    with session_scope() as db:
        assert video_category_ai.pending_ids(db) == [rejected]


def test_reject_and_accept_all(libs, setup, monkeypatch):  # noqa: F811
    admin = _admin()
    ids = [_library_course(libs, f"{PREFIX} {n}") for n in ("Gamma", "Delta", "Eps")]
    with session_scope() as db:
        for cid, cat in zip(ids, ("Pianino", "Joga", "Inne"), strict=True):
            video_category_ai._store(_course(db, cid), {"state": "proposed", "category": cat, "confidence": 0.9,
                                                        "reason": "r"})
        db.commit()
    rej = admin.post(f"/api/videos/{ids[0]}/category-ai/reject", headers=H)
    assert rej.status_code == 200 and rej.json()["category_ai"] is None and rej.json()["category"] is None
    with session_scope() as db:
        assert video_category_ai.state(_course(db, ids[0])) == "rejected"
        assert video_category_ai.batch_candidates(db) == []  # a plain batch never asks it again
    res = admin.post("/api/admin/video-categories/ai/accept-all", headers=H).json()
    assert res["accepted"] == 2 and res["items"] == []
    with session_scope() as db:
        assert [_course(db, i).category for i in ids] == [None, "Joga", "Inne"]


def test_rename_and_delete_of_a_category_update_the_proposals(libs, setup):  # noqa: F811
    admin = _admin()
    ids = [_library_course(libs, f"{PREFIX} {n}") for n in ("Rho", "Sigma", "Tau")]
    with session_scope() as db:
        for cid, cat in zip(ids, ("Pianino", "Joga", "Joga"), strict=True):
            video_category_ai._store(_course(db, cid), {"state": "proposed", "category": cat, "confidence": 0.9})
        db.commit()
    assert admin.post("/api/admin/video-categories/rename", json={"old": "Pianino", "new": "Muzyka"},
                      headers=H).status_code == 200
    assert admin.get(f"/api/videos/{ids[0]}").json()["category_ai"]["category"] == "Muzyka"
    # delete with a move: the proposals follow; then a plain delete: they are dropped (the course may be asked again)
    assert admin.post("/api/admin/video-categories/delete", json={"name": "Joga", "move_to": "Inne"},
                      headers=H).status_code == 200
    assert admin.get(f"/api/videos/{ids[1]}").json()["category_ai"]["category"] == "Inne"
    assert admin.post("/api/admin/video-categories/delete", json={"name": "Muzyka"}, headers=H).status_code == 200
    with session_scope() as db:
        assert _course(db, ids[0]).category_ai_json is None
        assert ids[0] in [c.id for c in video_category_ai.batch_candidates(db)]
        assert video_categories.category_list(db) == ["Programowanie", "Inne"]


def test_a_failed_or_unavailable_ai_leaves_the_course_to_ask_again(libs, setup, monkeypatch):  # noqa: F811
    with session_scope() as db:
        cid = _dump_course(db, libs, f"{PREFIX} Down Course")

    def down(settings, data):
        raise ai.ProviderUnavailable("Cannot reach http://127.0.0.1:9/v1: refused")

    monkeypatch.setattr(video_category_ai, "ask", down)
    with session_scope() as db:
        out = video_category_ai.run(db, Ctx())
    assert out.startswith("Stopped:")
    with session_scope() as db:
        assert video_category_ai.state(_course(db, cid)) == "queued"  # the next run asks it


def test_a_course_the_ai_failed_on_is_asked_by_the_retry(libs, setup, monkeypatch):  # noqa: F811
    with session_scope() as db:
        cid = _dump_course(db, libs, f"{PREFIX} Failed Course")
    asked = []

    def ask(settings, data):
        asked.append(1)
        raise ai.AIError("The answer was no JSON")

    monkeypatch.setattr(video_category_ai, "ask", ask)
    ctx = Ctx()
    with session_scope() as db:
        video_category_ai.run(db, ctx)
    assert [i for i, _e in ctx.failed] == [cid]
    before = len(asked)
    with session_scope() as db:
        video_category_ai.run(db, Ctx())
    assert len(asked) == before  # not asked again by itself
    with session_scope() as db:
        video_category_ai.run(db, Ctx(), {"course_ids": [cid]})
    assert len(asked) > before


def test_a_stopped_run_is_continued_by_the_scheduler(libs, setup, monkeypatch):  # noqa: F811
    with session_scope() as db:
        cid = _dump_course(db, libs, f"{PREFIX} Later Course")
        settings_store.set_setting(db, video_category_ai.AT, 0)
    monkeypatch.setattr(video_category_ai, "active", lambda db: None)  # the shared database's other runs
    setup.clear()
    now = time.time()
    assert video_category_ai.queue_if_due(now) and len(setup) == 1  # the course is still waiting
    assert video_category_ai.queue_if_due(now + 600) is None  # not at every tick
    asked: list = []
    monkeypatch.setattr(video_category_ai, "ask", _answers({"Later": {
        "category": "Joga", "confidence": 0.9, "reason": "x"}}, asked))
    with session_scope() as db:
        video_category_ai.run(db, Ctx())
        assert video_category_ai.state(_course(db, cid)) == "proposed"
    assert video_category_ai.queue_if_due(now + 7200) is None and len(setup) == 1  # nothing waits
    with session_scope() as db:
        video_category_ai._store(_course(db, cid), {"state": "queued"})
        settings_store.set_setting(db, "auto_ai_fill", False)
    assert video_category_ai.queue_if_due(now + 20000) is None  # the automatic AI is off


def test_a_run_ends_when_the_automatic_ai_is_switched_off(libs, setup, monkeypatch):  # noqa: F811
    with session_scope() as db:
        ids = [_dump_course(db, libs, f"{PREFIX} Switch {n}") for n in ("One", "Two")]
    asked: list = []

    def ask(settings, data):
        asked.append(data["title"])
        with session_scope() as db:
            settings_store.set_setting(db, "auto_ai_fill", False)
        return {"category": "Joga", "confidence": 0.9, "reason": "x"}

    monkeypatch.setattr(video_category_ai, "ask", ask)
    with session_scope() as db:
        assert video_category_ai.run(db, Ctx()).startswith(ai_fill.TURNED_OFF)
    assert len(asked) == 1
    with session_scope() as db:
        assert sorted(video_category_ai.state(_course(db, i)) for i in ids) == ["proposed", "queued"]


def test_the_job_is_registered_on_the_ai_lane():
    assert video_category_ai.JOB in jobs.AI_LANE and video_category_ai.JOB in jobs.AUTO_RESUME
    assert video_category_ai.JOB in jobs.BACKGROUND_AI_JOBS and video_category_ai.JOB in jobs.JOB_LABELS
    assert video_category_ai.JOB not in jobs.FILE_CHANGING and video_category_ai.JOB not in jobs.OWNER_AI_TYPES
    assert jobs.tier_for(video_category_ai.JOB) == jobs.TIER_BACKGROUND
    assert jobs.tier_for(video_category_ai.JOB, by_owner=True) == jobs.TIER_OWNER


def test_the_prompt_is_short_and_names_the_list():
    assert "never a name that is not on the list" in video_category_ai.SYSTEM
    assert video_category_ai.SCHEMA["required"] == ["category", "confidence", "reason"]
    judged = video_category_ai.judge({"category": " programowanie ", "confidence": "0.7", "reason": "  a\nb "}, CATS)
    assert judged["state"] == "proposed" and judged["category"] == "Programowanie" and judged["reason"] == "a b"
    assert video_category_ai.judge("not json", CATS)["state"] == "none"


@pytest.mark.parametrize("answer, share", [(0.7, 0.7), ("0.7", 0.7), (1, 1), (85, 0.85), ("85%", 0.85), ("1%", 0.01), (850, 0), (-3, 0),
                                           (None, 0), ("high", 0), (float("nan"), 0), (float("inf"), 0), ([], 0)])
def test_a_confidence_is_a_share_whatever_the_model_writes(answer, share):
    out = video_category_ai.judge({"category": "Joga", "confidence": answer, "reason": ""}, CATS)
    assert out["confidence"] == share
    assert out["state"] == ("proposed" if share >= video_category_ai.MIN_CONFIDENCE else "none")
    json.dumps(out, allow_nan=False)


@pytest.mark.parametrize("raw", ["Joga.", '"Joga"', " joga ", "„Joga”"])
def test_signs_around_a_category_do_not_lose_it(raw):
    assert video_category_ai.judge({"category": raw, "confidence": 0.9}, CATS)["category"] == "Joga"


@pytest.mark.parametrize("raw", ["null", "None", "UNKNOWN", "N/A", "n/a.", "not applicable"])
def test_no_category_is_called_nothing(raw):
    assert video_categories.ai_name(raw) is None and video_categories.ai_name("Unknown waters") == "Unknown waters"
