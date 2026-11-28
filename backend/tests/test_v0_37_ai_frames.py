"""0.37 (B1): one AI call per Dump frame. The answer is a proposal on the frame: nothing changes until the user
accepts it, the accept goes through the frame-edit path (each file its own edit, the format check per library),
it never reaches another frame (another language), it is stored until the frame changes, and a changed frame is
never applied. The AI is mocked (no provider is called). Made-up names only."""

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app import jobs, settings_store
from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, AiUsage, Job, OrganizeItem
from app.services import ai, ai_frames, organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

MOCK = [{"id": "mock", "kind": "local", "label": "Mock AI", "api_key": "", "model": "m-mock",
         "base_url": "http://127.0.0.1:9/v1"}]
OWNER = SimpleNamespace(username="owner")


@pytest.fixture
def mock_ai(monkeypatch):
    calls: list[dict] = []

    def send(settings, prompt, cover, system=None, schema=None):
        frame = json.loads(prompt.split("\n\n", 1)[1])
        calls.append({"prompt": prompt, "frame": frame, "schema": schema, "settings": settings})
        files = [{"id": f["id"], "number": str(i + 1), "year": 2001 + i, "format": "tpb", "run": None,
                  "other_series": None} for i, f in enumerate(frame["files"])]
        files.append({"id": 999999, "number": "7", "year": 1999, "format": "tpb", "run": None, "other_series": None})
        files[0]["other_series"] = "Something Else Entirely"
        files[1]["year"] = 3000  # out of range: dropped
        ai._got_usage("openai", {"prompt_tokens": 1500, "completion_tokens": 800})
        return {"series": "Frameai Chronicles", "publisher": "Mock Press", "library_series_id": 424242,
                "files": files, "notes": "from the file names"}

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
    yield calls
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])


def _frame(db, dump, name: str, lang: str, folder: str = "") -> list[OrganizeItem]:
    comics = [import_file(db, make_cbz(dump / folder / f"{name} v{n:02d} (2020).cbz")) for n in (1, 2, 3)]
    for c in comics:
        c.language = lang
    db.flush()
    items = [organizer.propose(db, c) for c in comics]
    db.flush()
    return items


def _setup(libs, name):  # noqa: F811
    with session_scope() as db:
        en = _frame(db, libs / "Dump", name, "en")
        pl = _frame(db, libs / "Dump", name, "pl", "pl")
        return [i.id for i in en], [i.id for i in pl]


def _run_job(row_id: int) -> AiFrameSuggestion:
    with session_scope() as db:
        job_id = db.get(AiFrameSuggestion, row_id).job_id
    jobs._run(job_id)
    with session_scope() as db:
        row = db.get(AiFrameSuggestion, row_id)
        db.expunge(row)
        return row


def test_one_call_per_frame_stored_until_the_frame_changes(libs, mock_ai):  # noqa: F811
    en, pl = _setup(libs, "Frameai Saga")
    with session_scope() as db:
        row = ai_frames.request(db, en, None, "en", by="owner")
        rid = row.id
        assert row.status == "pending" and row.job_id
    done = _run_job(rid)
    assert done.status == "ready", done.error
    assert len(mock_ai) == 1  # one call for three files
    sent = mock_ai[0]["frame"]
    assert sorted(f["id"] for f in sent["files"]) == sorted(en)  # the frame's files, nothing of the PL frame
    assert "language" not in json.dumps(mock_ai[0]["schema"]["properties"])  # the AI is never asked the language
    assert "library_id" not in mock_ai[0]["schema"]["properties"]
    payload = json.loads(done.payload_json)
    assert payload["series"] == "Frameai Chronicles" and payload["publisher"] == "Mock Press"
    assert payload["library_series"] is None  # 424242 is no candidate: ignored
    assert set(payload["files"]) == {str(i) for i in en}  # the id outside the frame is dropped
    assert "year" not in payload["files"][str(en[1])]  # 3000 is no year
    assert payload["files"][str(en[0])]["other_series"] == "Something Else Entirely"  # a hint, never applied
    with session_scope() as db:
        usage = db.scalars(select(AiUsage).where(AiUsage.job == "dump_frame_ai")).all()
        assert usage and usage[-1].input_tokens == 1500 and usage[-1].output_tokens == 800
        # asked again: the stored answer, no new job, no new call
        jobs_before = db.scalar(select(func.count(Job.id)).where(Job.type == "dump_frame_ai"))
        again = ai_frames.request(db, en, None, "en")
        assert again.id == rid
        assert db.scalar(select(func.count(Job.id)).where(Job.type == "dump_frame_ai")) == jobs_before
        assert [s["id"] for s in ai_frames.listing(db) if s["frame_key"] == done.frame_key] == [rid]
        # nothing changed in the Dump yet: the AI only proposes
        for i in en:
            item = db.get(OrganizeItem, i)
            assert item.series != "Frameai Chronicles" and item.publisher != "Mock Press"
        # an edit of one file changes the frame: the answer is no longer shown and cannot be applied
        organizer.update_item(db, db.get(OrganizeItem, en[2]), {"number": "42"}, propagate=False)
        db.commit()
        assert not [s for s in ai_frames.listing(db) if s["id"] == rid]
        with pytest.raises(HTTPException) as err:
            manage.frame_ai_apply(rid, manage.FrameAiApply(frame=True, item_ids=en), db=db, user=OWNER)
        assert err.value.status_code == 409


def test_accept_whole_frame_and_one_file_stays_in_the_frame(libs, mock_ai):  # noqa: F811
    en, pl = _setup(libs, "Frameok Saga")
    with session_scope() as db:
        before_pl = {i: (db.get(OrganizeItem, i).series, db.get(OrganizeItem, i).publisher) for i in pl}
        before_numbers = {i: db.get(OrganizeItem, i).number for i in en}
        rid = ai_frames.request(db, en, None, "en").id
    _run_job(rid)
    with session_scope() as db:
        out = manage.frame_ai_apply(rid, manage.FrameAiApply(frame=True, item_ids=[en[2]]), db=db, user=OWNER)
    assert out["applied"] and not out["errors"], out
    with session_scope() as db:
        for i in en:
            item = db.get(OrganizeItem, i)
            assert item.series == "Frameai Chronicles" and item.publisher == "Mock Press"
            assert {"series", "publisher"} <= set(json.loads(item.edited_json))  # the user's own edit
        third = db.get(OrganizeItem, en[2])
        assert third.number == "3" and third.year == 2003 and third.format == "tpb"
        assert db.get(OrganizeItem, en[0]).number == before_numbers[en[0]]  # not ticked: number kept
        for i in pl:  # the other-language frame never follows
            item = db.get(OrganizeItem, i)
            assert (item.series, item.publisher) == before_pl[i]
        assert db.get(AiFrameSuggestion, rid).status == "accepted"
        assert not [s for s in ai_frames.listing(db) if s["id"] == rid]


def test_files_of_two_frames_are_refused(libs, mock_ai):  # noqa: F811
    en, pl = _setup(libs, "Twoframe Saga")
    with session_scope() as db:
        with pytest.raises(ai_frames.FrameError):
            ai_frames.request(db, en + pl, None, "en")
        with pytest.raises(HTTPException) as err:
            manage.frame_ai(manage.FrameAiIn(item_ids=en + pl), db=db, user=OWNER)
        assert err.value.status_code == 409
    assert not mock_ai


def test_format_the_library_does_not_hold_is_dropped_and_reject(libs, mock_ai, monkeypatch):  # noqa: F811
    en, _ = _setup(libs, "Formatcheck Saga")
    with session_scope() as db:
        item = db.get(OrganizeItem, en[0])
        lib_kind = db.get(organizer.Library, item.library_id).kind
        formats = ai_frames.allowed_formats(db.get(organizer.Library, item.library_id))
        assert "story_arc" not in formats and "unknown" not in formats
        if lib_kind == "comic":
            assert "book" not in formats  # "book" would send the file to another library
        answer = {"series": "X", "publisher": None, "library_series_id": None, "notes": None,
                  "files": [{"id": en[0], "number": "1", "year": 2000, "format": "book", "run": None,
                             "other_series": None}]}
        members = ai_frames.members_of(db, en)
        payload = ai_frames.clean(db, answer, members, [], formats)
        assert "format" not in payload["files"][str(en[0])]
        rid = ai_frames.request(db, en, None, "en").id
        manage.frame_ai_reject(rid, db=db, user=OWNER)
        assert db.get(AiFrameSuggestion, rid).status == "rejected"
    # the job of a withdrawn question asks nothing
    _run_job(rid)
    assert not mock_ai


def test_provider_failure_marks_the_proposal_failed(libs, monkeypatch):  # noqa: F811
    en, _ = _setup(libs, "Failframe Saga")

    def down(settings, prompt, cover, system=None, schema=None):
        raise ai.ProviderUnavailable("Cannot reach the mock")

    monkeypatch.setattr(ai, "_send", down)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
        rid = ai_frames.request(db, en, None, "en").id
    row = _run_job(rid)
    assert row.status == "failed" and "mock" in row.error
    with session_scope() as db:
        assert [s["status"] for s in ai_frames.listing(db) if s["id"] == rid] == ["failed"]
        settings_store.set_setting(db, "ai_providers", [])


def test_new_job_types_are_on_the_ai_lane():
    assert {"dump_frame_ai", "tag_cleanup"} <= jobs.AI_LANE
    assert not ({"dump_frame_ai", "tag_cleanup"} & jobs.FILE_CHANGING)
