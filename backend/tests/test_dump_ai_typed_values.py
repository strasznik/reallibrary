"""The Dump's AI and what the user typed. The AI button leaves values typed before it alone and lists them; "Undo" of
an answer or of a split puts back what the AI wrote and nothing else, so a value typed after it stays, with its mark.
The AI is mocked, made-up names only."""

import json

from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, OrganizeItem
from app.services import ai_frames, organizer
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_37_ai_frames import OWNER, _run_job, _setup, mock_ai  # noqa: F401 (fixtures)
from tests.test_v0_44_ai_runs import _ask, _runs, answer  # noqa: F401 (fixture)
from tests.test_v0_44_ai_runs import _setup as _runs_setup


def _click(ids: list[int]) -> int:
    with session_scope() as db:
        rid = manage.frame_ai(manage.FrameAiIn(item_ids=ids), db=db, user=OWNER)["id"]
    _run_job(rid)
    return rid


def _type(item_id: int, **values) -> None:
    with session_scope() as db:
        organizer.update_item(db, db.get(OrganizeItem, item_id), values, propagate=False)


def _again(ids: list[int]) -> None:
    with session_scope() as db:  # the next re-proposal, whatever asked for it
        for i in ids:
            organizer.propose(db, db.get(OrganizeItem, i).comic)


def _marks(item: OrganizeItem) -> set[str]:
    return set(json.loads(item.edited_json))


def test_undo_of_an_answer_keeps_what_was_typed_after_it(libs, mock_ai):  # noqa: F811
    en, _pl = _setup(libs, "Undotyped Saga")
    _type(en[2], publisher="First House")  # before the click: this mark was there, and comes back
    with session_scope() as db:
        before = {i: (db.get(OrganizeItem, i).series, db.get(OrganizeItem, i).number, db.get(OrganizeItem, i).year)
                  for i in en}
    rid = _click(en)
    _type(en[0], title="A Title Of Mine")
    _type(en[1], number="77")
    with session_scope() as db:
        assert db.get(OrganizeItem, en[0]).series == "Frameai Chronicles"
        assert manage.frame_ai_undo_apply(rid, db=db, user=OWNER)["applied"]
    for _ in range(2):
        with session_scope() as db:
            first, second, third = (db.get(OrganizeItem, i) for i in en)
            assert (first.series, first.number, first.year) == before[en[0]]
            assert first.title == "A Title Of Mine" and _marks(first) == {"title"}
            assert second.number == "77" and _marks(second) == {"number"}
            assert second.series == before[en[1]][0]
            assert _marks(third) == {"publisher"} and third.publisher == "First House"
        _again(en)


def test_undo_of_a_split_keeps_what_was_typed_after_it(libs, answer):  # noqa: F811
    with session_scope() as db:
        _lib, old, _files, items = _runs_setup(db, libs, "Undosplit")
        old_id, ids = old.id, [it.id for it in items.values()]
        before = {it.id: it.run_year for it in items.values()}
    answer["make"] = lambda names, frame: _runs(names, "Undosplit", old_id)
    rid = _ask(ids)
    with session_scope() as db:
        assert manage.frame_ai_split(rid, db=db, user=OWNER)["applied"]
        split = json.loads(db.get(AiFrameSuggestion, rid).payload_json)["_split"]
        assert set(split["planned"]) == set(split["before"]) == {str(i) for i in ids}
    _type(ids[0], series="Another Name", title="Typed Later")
    _type(ids[1], run_year=1975)
    with session_scope() as db:
        assert manage.frame_ai_undo_split(rid, db=db, user=OWNER)["applied"]
    for _ in range(2):
        with session_scope() as db:
            first, second, third = (db.get(OrganizeItem, i) for i in ids)
            assert (first.series, first.title, first.run_year) == ("Another Name", "Typed Later", before[ids[0]])
            assert _marks(first) == {"series", "title"}
            assert second.run_year == 1975 and _marks(second) == {"run_year"}
            assert third.run_year == before[ids[2]] and not _marks(third)
        _again(ids)


def test_the_ai_button_leaves_typed_values_and_says_so(libs, mock_ai):  # noqa: F811
    en, _pl = _setup(libs, "Keeptyped Saga")
    _type(en[0], number="5", year=2010)
    _type(en[2], publisher="House Of Mine")
    rid = _click(en)
    with session_scope() as db:
        first, second, third = (db.get(OrganizeItem, i) for i in en)
        assert (first.number, first.year) == ("5", 2010)
        assert (third.publisher, third.number, third.year) == ("House Of Mine", "3", 2003)
        assert first.series == second.series == third.series == "Frameai Chronicles"  # nobody typed the series
        assert first.publisher == second.publisher == "Mock Press"
        auto = json.loads(db.get(AiFrameSuggestion, rid).payload_json)["_auto"]
        assert auto["skipped"] == [] and auto["kept"] == [
            {"item_id": None, "file": None, "fields": ["publisher"]},
            {"item_id": en[0], "file": first.comic.file_name, "fields": ["number", "year"]}]
        # the panel's own "Apply" is the user's word: it takes the AI's values too
        assert [s["id"] for s in ai_frames.listing(db) if s["id"] == rid] == [rid]
        out = manage.frame_ai_apply(rid, manage.FrameAiApply(frame=True, item_ids=en), db=db, user=OWNER)
        assert out["applied"]
    with session_scope() as db:
        first, third = db.get(OrganizeItem, en[0]), db.get(OrganizeItem, en[2])
        assert (first.number, first.year) == ("1", 2001) and third.publisher == "Mock Press"


def test_a_name_typed_on_one_file_holds_for_the_files_that_followed(libs, mock_ai):  # noqa: F811
    en, _pl = _setup(libs, "Followed Saga")
    with session_scope() as db:
        organizer.update_item(db, db.get(OrganizeItem, en[1]), {"series": "The Followed Saga"})
    rid = _click(en)
    with session_scope() as db:
        assert {db.get(OrganizeItem, i).series for i in en} == {"The Followed Saga"}  # one frame still
        auto = json.loads(db.get(AiFrameSuggestion, rid).payload_json)["_auto"]
        assert auto["kept"] == [{"item_id": None, "file": None, "fields": ["series"]}]


def test_a_newer_answer_may_replace_what_the_ai_gave_before(libs, mock_ai):  # noqa: F811
    en, _pl = _setup(libs, "Askedtwice Saga")
    _click(en)
    _type(en[0], number="9")  # the user's word on one field of one file; the frame changed: a new question
    with session_scope() as db:
        assert organizer.typed_fields(db.get(OrganizeItem, en[0])) == {"number"}
        assert organizer.typed_fields(db.get(OrganizeItem, en[2])) == set()
        organizer.update_item(db, db.get(OrganizeItem, en[2]), {"number": "33"}, propagate=False,
                              ai=frozenset({"number"}))  # an older answer of the AI
    rid = _click(en)
    with session_scope() as db:
        assert db.get(OrganizeItem, en[0]).number == "9" and db.get(OrganizeItem, en[2]).number == "3"
        kept = json.loads(db.get(AiFrameSuggestion, rid).payload_json)["_auto"]["kept"]
        assert [(k["item_id"], k["fields"]) for k in kept] == [(en[0], ["number"])]
