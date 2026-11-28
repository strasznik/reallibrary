"""0.51: when the owner clicks "AI" on a
Dump frame, its answer is applied to the frame's proposals by itself (the Apply path: each file its own stored edit
with a hand edit's checks), never accepted into a library. A file refused (book confirmation, format) is skipped
with the reason and the rest applied; the answer stays on the frame (what was skipped, "Undo", "Apply" again). Only
the owner's click: a frame question asked any other way still waits for "Apply". The AI is mocked. Made-up names only."""

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, Job, OrganizeItem
from app.services import ai_frames, organizer
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_37_ai_frames import _run_job, _setup, mock_ai  # noqa: F401 (fixtures)

OWNER = SimpleNamespace(username="owner")


def _click(ids: list[int]) -> int:
    with session_scope() as db:
        return manage.frame_ai(manage.FrameAiIn(item_ids=ids), db=db, user=OWNER)["id"]


def test_the_owners_click_applies_the_answer_by_itself(libs, mock_ai):  # noqa: F811
    en, pl = _setup(libs, "Autoframe Saga")
    with session_scope() as db:
        before_pl = {i: db.get(OrganizeItem, i).series for i in pl}
        before_en = {i: (db.get(OrganizeItem, i).series, db.get(OrganizeItem, i).number) for i in en}
    rid = _click(en)
    with session_scope() as db:
        job = db.get(Job, db.get(AiFrameSuggestion, rid).job_id)
        assert json.loads(job.params_json)["auto_apply"] is True
    done = _run_job(rid)
    with session_scope() as db:
        job = db.get(Job, done.job_id)
        assert job.status == "done" and "applied to 3 file(s)" in job.message, job.message
        for n, i in enumerate(en):
            item = db.get(OrganizeItem, i)
            assert item.series == "Frameai Chronicles" and item.publisher == "Mock Press"
            assert item.status not in ("queued", "applied")  # a proposal only, never accepted
        assert db.get(OrganizeItem, en[2]).number == "3" and db.get(OrganizeItem, en[2]).format == "tpb"
        assert all(db.get(OrganizeItem, i).series == before_pl[i] for i in pl)  # the other language never follows
        row = db.get(AiFrameSuggestion, rid)
        auto = json.loads(row.payload_json)["_auto"]
        assert row.status == "ready" and auto["pending"] is False and auto["skipped"] == []
        assert auto["before"][str(en[0])]["series"] == before_en[en[0]][0]
        listed = [s for s in ai_frames.listing(db) if s["id"] == rid]
        assert listed and listed[0]["payload"]["_auto"]["by"] == "owner"  # still shown on the frame
        # "Undo": the values from before come back
        out = manage.frame_ai_undo_apply(rid, db=db, user=OWNER)
        assert out["applied"] and out["restored"] == 3
    with session_scope() as db:
        for i in en:
            item = db.get(OrganizeItem, i)
            assert (item.series, item.number) == before_en[i]
        assert db.get(AiFrameSuggestion, rid).status == "rejected"
        with pytest.raises(HTTPException) as err:
            manage.frame_ai_undo_apply(rid, db=db, user=OWNER)
        assert err.value.status_code == 409


def test_a_refused_file_is_skipped_with_the_reason_and_the_rest_applied(libs, mock_ai, monkeypatch):  # noqa: F811
    en, _pl = _setup(libs, "Autoskip Saga")
    real = manage._check_edit

    def check(db, item, changes):
        if item.id == en[1]:
            raise HTTPException(428, organizer.BOOK_NEEDS_CONFIRM)
        return real(db, item, changes)

    monkeypatch.setattr(manage, "_check_edit", check)
    rid = _click(en)
    _run_job(rid)
    with session_scope() as db:
        assert db.get(OrganizeItem, en[0]).series == "Frameai Chronicles"
        assert db.get(OrganizeItem, en[2]).series == "Frameai Chronicles"
        assert db.get(OrganizeItem, en[1]).series != "Frameai Chronicles"
        auto = json.loads(db.get(AiFrameSuggestion, rid).payload_json)["_auto"]
        assert [(s["item_id"], s["reason"]) for s in auto["skipped"]] == [(en[1], organizer.BOOK_NEEDS_CONFIRM)]
        assert str(en[1]) not in auto["planned"]


def test_a_question_asked_another_way_waits_for_apply(libs, mock_ai):  # noqa: F811
    en, _pl = _setup(libs, "Autowait Saga")
    with session_scope() as db:
        rid = ai_frames.request(db, en, None, "en", by="owner").id  # no owner click: no auto_apply
    done = _run_job(rid)
    assert done.status == "ready" and "_auto" not in json.loads(done.payload_json)
    with session_scope() as db:
        assert all(db.get(OrganizeItem, i).series != "Frameai Chronicles" for i in en)
    # the owner then clicks "AI": the stored answer is fresh, no new call, applied now
    calls = len(mock_ai)
    assert _click(en) == rid and len(mock_ai) == calls
    with session_scope() as db:
        assert all(db.get(OrganizeItem, i).series == "Frameai Chronicles" for i in en)


def test_a_changed_frame_is_never_applied(libs, mock_ai):  # noqa: F811
    en, _pl = _setup(libs, "Autostale Saga")
    with session_scope() as db:
        rid = ai_frames.request(db, en, None, "en").id
    _run_job(rid)
    with session_scope() as db:
        organizer.update_item(db, db.get(OrganizeItem, en[2]), {"number": "42"}, propagate=False)
        db.commit()
        with pytest.raises(manage.FrameApplyError) as err:
            manage.apply_frame_answer(db, db.get(AiFrameSuggestion, rid), frame=True, item_ids=[], edits=None,
                                      by="owner", auto=True)
        assert err.value.status == 409
        assert db.get(OrganizeItem, en[0]).series != "Frameai Chronicles"


def test_a_run_check_split_is_never_applied_by_itself():
    row = AiFrameSuggestion(payload_json=json.dumps({"runs": [], "run_check": True}), source="run_check:1")
    assert not ai_frames.wants_auto_apply(row)
    assert ai_frames.wants_auto_apply(AiFrameSuggestion(payload_json=json.dumps({"series": "X"}), source="ai:mock"))
