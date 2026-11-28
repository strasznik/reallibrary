"""0.56 (clicking AI on a big Dump frame answered "Too many files for one AI call"): a
frame larger than one call (``ai_frames.MAX_FILES``) is asked in batches inside ONE ``dump_frame_ai`` job: batches
of consecutive numbers, each with the same frame context plus what the earlier batches answered, merged into one
stored answer (one row, one click, applied by itself as since 0.51). A disagreement on the series or publisher is
kept as a note (majority wins), at most one web step per frame, all or nothing when a batch fails, and a hard
upper bound of ``MAX_FRAME_FILES`` files. The AI is mocked. Made-up names only."""

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import settings_store
from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, AiUsage, Job, OrganizeItem
from app.services import ai, ai_frames, organizer, web_search
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_37_ai_frames import MOCK, _run_job

OWNER = SimpleNamespace(username="owner")


def _big_frame(libs, name: str, count: int) -> list[int]:  # noqa: F811
    with session_scope() as db:
        comics = [import_file(db, make_cbz(libs / "Dump" / name / f"{name} v{n:03d} (2020).cbz", pages=1))
                  for n in range(1, count + 1)]
        for c in comics:
            c.language = "en"
        db.flush()
        items = [organizer.propose(db, c) for c in comics]
        db.flush()
        return [i.id for i in items]


@pytest.fixture
def batch_ai(monkeypatch):
    """The mock answers each batch from its files; ``state["series"]`` / ``["fail"]`` per batch number."""
    state: dict = {"calls": [], "series": {}, "publisher": {}, "fail": None, "publisher_null": False}

    def send(settings, prompt, cover, system=None, schema=None):
        frame = json.loads(prompt.split("\n\n", 1)[1])
        n = (frame.get("batch") or {}).get("number", 1)
        state["calls"].append({"frame": frame, "system": system})
        ai._got_usage("openai", {"prompt_tokens": 100, "completion_tokens": 50})
        if state["fail"] == n:
            raise ai.AIError("Unexpected response from the AI server")
        files = [{"id": f["id"], "number": f["proposal"].get("number"), "year": 2001, "format": "tpb", "run": None,
                  "other_series": None} for f in frame["files"]]
        return {"series": state["series"].get(n, "Bigframe Chronicles"),
                "publisher": None if state["publisher_null"] else state["publisher"].get(n, "Mock Press"),
                "library_series_id": None, "files": files, "runs": None, "notes": f"batch {n}"}

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
    yield state
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])


def _click(ids: list[int], lang: str = "en") -> int:
    with session_scope() as db:
        return manage.frame_ai(manage.FrameAiIn(item_ids=ids, lang=lang), db=db, user=OWNER)["id"]


def _numbers(n: int) -> list[str]:
    return [str(x) for x in range(1, n + 1)]


def test_batches_hold_consecutive_numbers_of_even_size():
    items = [(SimpleNamespace(id=1000 - n, number=str(n)), None) for n in range(125, 0, -1)]  # ids against numbers
    out = ai_frames.batches(items)
    assert [len(b) for b in out] == [42, 42, 41] and all(len(b) <= ai_frames.MAX_FILES for b in out)
    assert [it.number for b in out for it, _ in b] == _numbers(125)  # in number order: consecutive volumes
    assert len(ai_frames.batches(items[:60])) == 1 and len(ai_frames.batches(items[:61])) == 2
    odd = [(SimpleNamespace(id=i, number=num), None) for i, num in enumerate(["10", "2", None, "Annual", "1.5"])]
    assert [it.number for b in ai_frames.batches(odd, 2) for it, _ in b] == ["1.5", "2", "10", "Annual", None]


def test_a_125_file_frame_is_three_calls_one_answer_applied_by_itself(libs, batch_ai):  # noqa: F811
    ids = _big_frame(libs, "Bigframe Saga", 125)
    rid = _click(ids)
    done = _run_job(rid)
    assert done.status == "ready", done.error
    calls = batch_ai["calls"]
    assert len(calls) == 3  # one call per batch, one job
    assert [len(c["frame"]["files"]) for c in calls] == [42, 42, 41]
    sent = [int(f["proposal"]["number"]) for c in calls for f in c["frame"]["files"]]
    assert sent == list(range(1, 126))  # consecutive volumes per batch, every file once
    assert [c["frame"]["batch"] for c in calls] == [{"number": n, "of": 3, "files_in_group": 125} for n in (1, 2, 3)]
    for c in calls:  # the same frame context every time
        assert c["frame"]["frame"] == calls[0]["frame"]["frame"]
        assert c["frame"]["library_series"] == calls[0]["frame"]["library_series"]
        assert c["system"] == ai_frames.BATCH_SYSTEM
    assert "earlier_batches" not in calls[0]["frame"]
    earlier = calls[2]["frame"]["earlier_batches"]
    assert earlier["series"] == "Bigframe Chronicles" and earlier["publisher"] == "Mock Press"
    assert earlier["files_answered"] == 84 and earlier["numbers"][:4] == ["1", "2", "3", "4"]
    assert earlier["numbers"][-1] == "84" and earlier["formats"] == ["tpb"]
    payload = json.loads(done.payload_json)
    assert payload["series"] == "Bigframe Chronicles" and payload["publisher"] == "Mock Press"
    assert set(payload["files"]) == {str(i) for i in ids}
    assert payload["batches"] == {"count": 3, "sizes": [42, 42, 41], "disagree": {}}
    assert payload["notes"] == "batch 1"  # no disagreement: the first batch's note only
    with session_scope() as db:
        job = db.get(Job, done.job_id)
        assert job.status == "done" and "in 3 AI calls" in job.message and "applied to 125 file(s)" in job.message
        assert len(db.scalars(select(AiUsage).where(AiUsage.job == "dump_frame_ai")).all()) >= 3
        assert all(db.get(OrganizeItem, i).series == "Bigframe Chronicles" for i in ids)
        assert all(db.get(OrganizeItem, i).status not in ("queued", "applied") for i in ids)  # proposals only
        row = db.get(AiFrameSuggestion, rid)
        auto = json.loads(row.payload_json)["_auto"]
        assert auto["pending"] is False and len(auto["planned"]) == 125
        assert [s for s in ai_frames.listing(db) if s["id"] == rid]  # one row, still shown on the frame
        out = manage.frame_ai_undo_apply(rid, db=db, user=OWNER)  # one "Undo" for the whole frame
        assert out["restored"] == 125
    with session_scope() as db:
        assert all(db.get(OrganizeItem, i).series != "Bigframe Chronicles" for i in ids)


def test_batches_that_disagree_keep_the_majority_with_a_note(libs, batch_ai, monkeypatch):  # noqa: F811
    ids = _big_frame(libs, "Splitvote Saga", 7)
    monkeypatch.setattr(ai_frames, "MAX_FILES", 3)  # 3 + 2 + 2: three calls, as 125 files make
    batch_ai["series"] = {2: "Other Chronicles"}
    batch_ai["publisher"] = {1: "First Press", 2: "Second Press", 3: "Third Press"}
    rid = _click(ids, lang="pl")
    done = _run_job(rid)
    assert done.status == "ready", done.error
    payload = json.loads(done.payload_json)
    assert payload["series"] == "Bigframe Chronicles"  # batches 1 and 3 against 2: never mixed
    assert payload["publisher"] == "First Press"  # three different answers: the first batch's
    assert payload["batches"]["disagree"] == {
        "series": {"Bigframe Chronicles": [1, 3], "Other Chronicles": [2]},
        "publisher": {"First Press": [1], "Second Press": [2], "Third Press": [3]}}
    note = payload["notes"]
    assert note.startswith("Partie pytań do AI nie zgodziły się") and "Other Chronicles" in note
    assert "(partie 2)" in note and "przyjęto „Bigframe Chronicles”" in note and note.endswith("batch 1")
    with session_scope() as db:
        assert all(db.get(OrganizeItem, i).series == "Bigframe Chronicles" for i in ids)  # the whole frame alike


def test_a_failed_batch_fails_the_job_and_nothing_is_applied(libs, batch_ai, monkeypatch):  # noqa: F811
    ids = _big_frame(libs, "Failbatch Saga", 7)
    monkeypatch.setattr(ai_frames, "MAX_FILES", 3)  # 3 + 2 + 2: three calls, as 125 files make
    with session_scope() as db:
        before = {i: db.get(OrganizeItem, i).series for i in ids}
    batch_ai["fail"] = 2
    rid = _click(ids)
    done = _run_job(rid)
    assert done.status == "failed" and done.error.startswith("Batch 2 of 3: ")
    assert len(batch_ai["calls"]) == 2  # batch 3 never asked
    assert done.payload_json is None
    with session_scope() as db:
        assert db.get(Job, done.job_id).status == "failed"
        assert all(db.get(OrganizeItem, i).series == before[i] for i in ids)


def test_one_web_step_per_frame(libs, batch_ai, monkeypatch):  # noqa: F811
    ids = _big_frame(libs, "Websearch Saga", 7)
    monkeypatch.setattr(ai_frames, "MAX_FILES", 3)  # 3 + 2 + 2: three calls, as 125 files make
    batch_ai["publisher_null"] = True  # every batch leaves the publisher empty: each would want a search
    searches = []

    def web_ask(settings, prompt, system, schema, max_calls=3):
        searches.append(json.loads(prompt.split("\n\n", 1)[1])["batch"]["number"])
        return ({"series": "Bigframe Chronicles", "publisher": "Web Press", "files": [], "runs": None},
                [{"url": "https://example.org/web-press", "title": "Web Press"}])

    monkeypatch.setattr(web_search, "allowed", lambda settings: True)
    monkeypatch.setattr(web_search, "reserve", lambda job=None, want=3: want)
    monkeypatch.setattr(web_search, "release", lambda job, got: None)
    monkeypatch.setattr(web_search, "ask", web_ask)
    rid = _click(ids)
    done = _run_job(rid)
    assert done.status == "ready", done.error
    assert searches == [1] and len(batch_ai["calls"]) == 3  # three calls, one search
    payload = json.loads(done.payload_json)
    assert payload["publisher"] == "Web Press" and payload["web"]["fields"] == ["publisher"]


def test_more_than_the_upper_bound_is_refused(libs, monkeypatch):  # noqa: F811
    ids = _big_frame(libs, "Toolarge Saga", 6)
    monkeypatch.setattr(ai_frames, "MAX_FRAME_FILES", 5)
    with pytest.raises(HTTPException) as err:
        _click(ids)
    assert err.value.status_code == 400 and err.value.detail == ai_frames.TOO_MANY
    assert "400" in ai_frames.TOO_MANY and ai_frames.MAX_FRAME_FILES == 5


def test_runs_of_the_batches_merge_into_one_split():
    parts = [
        ([1, 2, 3], {"runs": [{"name": "Saga", "start_year": 1991, "file_ids": [1, 2, 9], "collects": "Saga #1-12",
                               "evidence_url": None, "same_run_as_library_series_id": 7},
                              {"name": "Saga", "start_year": 2004, "file_ids": [3], "collects": None,
                               "evidence_url": None, "same_run_as_library_series_id": None}]}),
        ([4, 5], {"runs": [{"name": "saga", "start_year": 1991, "file_ids": [4], "collects": "Saga #13-24",
                            "evidence_url": "https://example.org/a", "same_run_as_library_series_id": 8},
                           {"name": "Saga", "start_year": 2004, "file_ids": [5, 1], "collects": "Saga (2004) #1-6",
                            "evidence_url": None, "same_run_as_library_series_id": None}]}),
        ([6], {"runs": None}),
    ]
    runs = ai_frames._merge_runs([(set(ids), a) for ids, a in parts])
    assert runs == [
        {"name": "Saga", "start_year": 1991, "file_ids": [1, 2, 4], "collects": "Saga #1-12; Saga #13-24",
         "evidence_url": "https://example.org/a", "same_run_as_library_series_id": None},  # 7 vs 8: no claim
        {"name": "Saga", "start_year": 2004, "file_ids": [3, 5], "collects": "Saga (2004) #1-6",
         "evidence_url": None, "same_run_as_library_series_id": None}]  # a batch speaks only for its own files
    assert ai_frames._merge_runs([({1}, {"runs": None}), ({2}, {})]) is None


def test_batches_with_masterworks_answers_pass_the_bare_line_guard_and_normalize(libs, batch_ai, monkeypatch):  # noqa: F811
    """Integration of 0.56 parts: a batch answering only the line ("Marvel Masterworks") does not vote (it would
    outvote the character and then be dropped by ``clean``), and two spellings of one Masterworks series vote
    together and end as the dictionary's "Marvel Masterworks: X"."""
    ids = _big_frame(libs, "Mockman Masterworks", 7)
    monkeypatch.setattr(ai_frames, "MAX_FILES", 3)  # three calls
    batch_ai["series"] = {1: "Marvel Masterworks", 2: "Marvel Masterworks", 3: "Mockman Masterworks"}
    batch_ai["publisher"] = {1: "Marvel", 2: "Marvel", 3: "Marvel"}
    done = _run_job(_click(ids))
    assert done.status == "ready", done.error
    payload = json.loads(done.payload_json)
    assert payload["series"] == "Marvel Masterworks: Mockman"
    assert payload["batches"]["disagree"] == {}  # the bare line is no vote, so nothing to disagree with

    ids2 = _big_frame(libs, "Mockgirl Masterworks", 7)
    batch_ai["series"] = {1: "Mockgirl Masterworks", 2: "Marvel Masterworks: Mockgirl", 3: "Marvel Masterworks"}
    done = _run_job(_click(ids2))
    payload = json.loads(done.payload_json)
    assert payload["series"] == "Marvel Masterworks: Mockgirl"
    assert payload["batches"]["disagree"] == {}  # one series key for both spellings
