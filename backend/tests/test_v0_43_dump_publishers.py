"""0.43: Dump frames without a publisher get one in the background (job ``dump_publishers``,
services/dump_publishers.py): the library and the ComicVine cache first, then the AI in batches; only empty
publishers the owner did not edit, for the whole frame, with an "AI" hint the owner's edit removes; a frame the
AI was not sure about is not asked again until its series changes; nothing without a switched-on provider. The AI
is mocked (no provider is called). Made-up names only."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.api import manage
from app.db import session_scope
from app.models import (
    AiUsage,
    CvCache,
    DumpPublisherAnswer,
    Job,
    Library,
    OrganizeItem,
    Publisher,
    Series,
    utcnow,
)
from app.services import ai, dump_publishers, organizer
from app.services.comicvine import volume_cache_key
from app.services.filename_parser import series_key
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

OWNER = SimpleNamespace(username="owner")
MOCK = [{"id": "mock", "kind": "local", "label": "Mock AI", "api_key": "", "model": "m-mock",
         "base_url": "http://127.0.0.1:9/v1"}]
KNOWN = {"Pubai Saga": "Mock Comics", "Pubnull Renamed": "Renamed Press", "Pubown Saga": "Mock Comics",
         "Pubfree Saga": "Should Not Be Asked", "Pubcv Saga": "Should Not Be Asked"}


@pytest.fixture
def mock_ai(monkeypatch):
    calls: list[list[dict]] = []

    def send(settings, prompt, cover, system=None, schema=None):
        entries = json.loads(prompt.split("\n\n", 1)[1])["series"]
        calls.append(entries)
        ai._got_usage("openai", {"prompt_tokens": 900, "completion_tokens": 40})
        return {"frames": [{"id": e["id"], "publisher": KNOWN.get(e.get("series"))} for e in entries]}

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
        settings_store.set_setting(db, "auto_ai_publishers", True)
    yield calls
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [])


def asked(calls, name: str) -> bool:
    return any(e.get("series") == name for entries in calls for e in entries)


def _frame(libs, name: str, numbers=(1, 2, 3), lang: str = "en") -> list[int]:  # noqa: F811
    with session_scope() as db:
        comics = [import_file(db, make_cbz(libs / "Dump" / name / f"{name} v{n:02d} (2020).cbz")) for n in numbers]
        for c in comics:
            c.language = lang
        db.flush()
        items = [organizer.propose(db, c) for c in comics]
        db.flush()
        assert all(not i.publisher for i in items)
        return [i.id for i in items]


def _run() -> str:
    job_id = jobs.enqueue("dump_publishers")
    jobs._run(job_id)
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == "done", job.message
        return job.message


def _items(ids):
    with session_scope() as db:
        out = []
        for i in ids:
            item = db.get(OrganizeItem, i)
            out.append((item.publisher, set(json.loads(item.edited_json or "[]")), item.dest_path))
        return out


def test_free_sources_win_over_the_ai(libs, mock_ai):  # noqa: F811
    lib_frame = _frame(libs, "Pubfree Saga")
    cv_frame = _frame(libs, "Pubcv Saga")
    with session_scope() as db:
        # the library gains the series after the proposals were made; the other frame is linked to a cached volume
        comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
        pub = Publisher(name="Free Press")
        db.add(pub)
        db.flush()
        db.add(Series(library_id=comics_lib.id, key=series_key("Pubfree Saga"), name="Pubfree Saga",
                      year=2020, publisher_id=pub.id))  # the run the files are of
        for i in cv_frame:
            db.get(OrganizeItem, i).comic.cv_volume_id = 987654
        db.add(CvCache(key=volume_cache_key(987654), payload=json.dumps({"id": 987654, "name": "Pubcv Saga",
                                                                          "publisher": {"name": "Cv Press"}}),
                       fetched_at=utcnow()))
    _run()
    assert not asked(mock_ai, "Pubfree Saga") and not asked(mock_ai, "Pubcv Saga")
    for publisher, edited, dest in _items(lib_frame):
        assert publisher == "Free Press" and dump_publishers.AI_PUBLISHER not in edited and "/Free Press/" in dest
    for publisher, edited, _ in _items(cv_frame):
        assert publisher == "Cv Press" and dump_publishers.AI_PUBLISHER not in edited


def test_ai_fills_only_empty_unedited_publishers_of_the_whole_frame(libs, mock_ai):  # noqa: F811
    ids = _frame(libs, "Pubai Saga")
    with session_scope() as db:
        # the owner emptied the first file's publisher on purpose ("unknown"): the AI never writes it
        organizer.update_item(db, db.get(OrganizeItem, ids[0]), {"publisher": ""}, propagate=False)
    message = _run()
    assert "from the AI" in message
    assert asked(mock_ai, "Pubai Saga")
    first, *rest = _items(ids)
    assert first[0] == "" and "publisher" in first[1] and dump_publishers.AI_PUBLISHER not in first[1]
    for publisher, edited, dest in rest:
        assert publisher == "Mock Comics" and dump_publishers.AI_PUBLISHER in edited
        assert "publisher" not in edited and "/Mock Comics/" in dest
    with session_scope() as db:
        usage = db.scalars(select(AiUsage).where(AiUsage.job == "dump_publishers")).all()
        assert usage and usage[-1].input_tokens == 900
        # the Dump list shows the hint (the item's "edited" list carries the marker)
        item = db.get(OrganizeItem, ids[1])
        assert dump_publishers.AI_PUBLISHER in manage._item_dict(item, item.comic, db)["edited"]
        # a new analysis keeps it, and a file joining the frame later takes it without a new question
        organizer.propose(db, db.get(OrganizeItem, ids[1]).comic)
    calls_before = len(mock_ai)
    (new,) = _frame_after(libs, "Pubai Saga", 4)
    assert len(mock_ai) == calls_before
    assert _items([ids[1]])[0][0] == "Mock Comics"
    publisher, edited, _ = _items([new])[0]
    assert publisher == "Mock Comics" and dump_publishers.AI_PUBLISHER in edited
    # nothing left to do for this frame: the next run does not ask about it again
    mock_ai.clear()
    _run()
    assert not asked(mock_ai, "Pubai Saga")


def _frame_after(libs, name: str, number: int) -> list[int]:  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / name / f"{name} v{number:02d} (2021).cbz"))
        comic.language = "en"
        db.flush()
        item = organizer.propose(db, comic)
        db.flush()
        return [item.id]


def test_a_frame_the_ai_was_not_sure_about_is_not_asked_again_until_its_series_changes(libs, mock_ai):  # noqa: F811
    ids = _frame(libs, "Pubnull Saga")
    _run()
    assert asked(mock_ai, "Pubnull Saga")
    assert all(p == "" for p, _, _ in _items(ids))
    with session_scope() as db:
        row = db.scalar(select(DumpPublisherAnswer).where(DumpPublisherAnswer.series == "Pubnull Saga"))
        assert row is not None and row.publisher is None and row.source == "ai:mock"
    mock_ai.clear()
    _run()
    assert not asked(mock_ai, "Pubnull Saga")
    with session_scope() as db:  # the owner renames the series: a new question
        organizer.update_item(db, db.get(OrganizeItem, ids[0]), {"series": "Pubnull Renamed"})
    _run()
    assert asked(mock_ai, "Pubnull Renamed")
    for publisher, edited, _ in _items(ids):
        assert publisher == "Renamed Press" and dump_publishers.AI_PUBLISHER in edited


def test_the_owners_edit_wins_afterwards(libs, mock_ai):  # noqa: F811
    ids = _frame(libs, "Pubown Saga")
    _run()
    assert all(p == "Mock Comics" for p, _, _ in _items(ids))
    with session_scope() as db:  # the owner's edit on the card: every file of the frame follows, the AI hint goes
        out = manage.edit_item(ids[0], manage.ItemEdit(publisher="Own Choice"), db=db, user=OWNER)
        assert out["publisher"] == "Own Choice" and dump_publishers.AI_PUBLISHER not in out["edited"]
    for publisher, edited, _ in _items(ids):
        assert publisher == "Own Choice" and dump_publishers.AI_PUBLISHER not in edited
    _run()
    with session_scope() as db:
        for i in ids:
            organizer.propose(db, db.get(OrganizeItem, i).comic)
    assert _items(ids)[0][0] == "Own Choice" and "publisher" in _items(ids)[0][1]
    assert all(p == "Own Choice" and dump_publishers.AI_PUBLISHER not in e for p, e, _ in _items(ids))


def test_skipped_without_a_switched_on_provider_or_with_the_automatic_ai_off(libs, mock_ai):  # noqa: F811
    ids = _frame(libs, "Puboff Saga")
    for setting, value in (("ai_providers", []), ("auto_ai_publishers", False)):
        with session_scope() as db:
            settings_store.set_setting(db, "ai_providers", MOCK)
            settings_store.set_setting(db, "auto_ai_publishers", True)
            settings_store.set_setting(db, setting, value)
            assert jobs.queue_dump_publishers(db) is None  # not queued after the proposals
        mock_ai.clear()
        assert _run() == dump_publishers.NOT_AVAILABLE
        assert not mock_ai
        assert all(p == "" for p, _, _ in _items(ids))
    with session_scope() as db:
        settings_store.set_setting(db, "auto_ai_publishers", True)
        settings_store.set_setting(db, "ai_providers", MOCK)
        assert jobs.queue_dump_publishers(db)  # switched on again: queued
        for job in db.scalars(select(Job).where(Job.type == "dump_publishers", Job.status == "queued")):
            job.status = "done"


def test_the_owners_ai_request_goes_first(libs, mock_ai):  # noqa: F811
    _frame(libs, "Pubwait Saga")
    with session_scope() as db:
        waiting = Job(type="dump_frame_ai", params_json="{}", status="queued")
        db.add(waiting)
        db.flush()
        waiting_id = waiting.id
    message = _run()
    assert message.startswith(dump_publishers.YIELDED)
    assert not asked(mock_ai, "Pubwait Saga")
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.type == "dump_publishers", Job.status == "queued"))
        db.get(Job, waiting_id).status = "done"
        for job in db.scalars(select(Job).where(Job.type == "dump_publishers", Job.status == "queued")):
            job.status = "done"
    _run()
    assert asked(mock_ai, "Pubwait Saga")


def test_lanes_and_labels():
    assert jobs.lane_of("dump_publishers") == "ai"
    assert "dump_publishers" in jobs.JOB_LABELS and "dump_publishers" in jobs.AUTO_RESUME
    from app.services import dump_cache

    assert "dump_publishers" in dump_cache.BACKGROUND_JOBS


def test_the_answer_is_checked_and_canonicalised(libs):  # noqa: F811
    from app.services.publishers import ALIASES

    with session_scope() as db:
        settings_store.set_setting(db, ALIASES, {series_key("Mock Comics Group"): "Mock Canon"})
        data = {"frames": [{"id": 0, "publisher": "  Mock   Comics Group "}, {"id": 1, "publisher": "Unknown"},
                           {"id": 7, "publisher": "Not Asked"}, {"id": "2", "publisher": "Wrong Id Type"},
                           {"id": 3, "publisher": 12}]}
        assert dump_publishers.clean(db, data, {0, 1, 2, 3}) == {0: "Mock Canon", 1: None, 2: None, 3: None}
        assert dump_publishers.clean(db, "not json", {0}) == {0: None}
        settings_store.set_setting(db, ALIASES, {})
