"""0.52 (user-clicked dump_frame_ai jobs must not wait at tier 3 behind a long background ai_fill): the user's AI requests are tier 2, the AI lane runs (tier, id) like the main lane, a background
ai_fill steps aside between two comics for them (same job, the comics left, nothing lost), and rows stored at tier 3
by 0.51 come back at tier 2 on start."""

import json
import queue

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Job
from app.services import ai_fill
from tests.test_ai_fill import _answer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def lanes(monkeypatch):
    """Fresh lanes: jobs other tests left queued in the shared database stay out of the order checked here."""
    ai = jobs.PriorityLane()
    monkeypatch.setattr(jobs, "_queue", jobs.PriorityLane())
    monkeypatch.setattr(jobs, "_fast_queue", queue.Queue())
    monkeypatch.setattr(jobs, "_ai_queue", ai)
    yield ai


def _drain(lane) -> list[int]:
    out = []
    while True:
        try:
            out.append(lane.get(timeout=0))
        except queue.Empty:
            return out


def _finish(*ids) -> None:
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.id.in_(ids))):
            if job.status in ("queued", "running"):
                job.status = "done"


def test_owner_ai_requests_are_tier_2_whoever_queues_them():
    for job_type in jobs.OWNER_AI_TYPES:
        assert job_type in jobs.AI_LANE
        assert jobs.tier_for(job_type) == jobs.TIER_OWNER
    for job_type in jobs.BACKGROUND_AI_JOBS:  # the automatic ones stay background unless the owner pressed "Run now"
        assert jobs.tier_for(job_type) == jobs.TIER_BACKGROUND
        assert jobs.tier_for(job_type, by_owner=True) == jobs.TIER_OWNER
    from app.services.dump_publishers import AI_STEP_JOBS

    assert set(AI_STEP_JOBS) == set(jobs.OWNER_AI_TYPES)  # the jobs background AI work steps aside for


def test_the_ai_lane_runs_the_owners_requests_first(lanes):
    fill = jobs.enqueue("ai_fill", {"lane_test": 1})
    publishers = jobs.enqueue("dump_publishers", {"lane_test": 1})
    frame = jobs.enqueue("dump_frame_ai", {"suggestion_id": 0, "lane_test": 1}, dedupe=False)  # no by_owner: tier 2
    plan = jobs.enqueue("reading_plan", {"lane_test": 1}, dedupe=False, by_owner=True)
    assert _drain(lanes) == [frame, plan, fill, publishers]
    with session_scope() as db:
        assert db.get(Job, frame).priority == jobs.TIER_OWNER
    _finish(fill, publishers, frame, plan)


def test_the_frame_ai_request_is_the_owners(libs, lanes, monkeypatch):  # noqa: F811
    from app.models import OrganizeItem
    from app.services import ai_frames, organizer

    monkeypatch.setattr(ai_frames, "ai_available", lambda db: True, raising=False)
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / "Lanetest Frame 001 (2020).cbz"))
        item = organizer.propose(db, comic)
        db.flush()
        item_id = item.id
        try:
            row = ai_frames.request(db, [item_id], None, "en", by="owner")
        except Exception as exc:  # noqa: BLE001 - no AI configured in tests: the enqueue is checked in the source
            pytest.skip(f"frame AI request needs a provider here: {exc}")
        job_id = row.job_id
    with session_scope() as db:
        assert db.get(Job, job_id).priority == jobs.TIER_OWNER
        assert db.get(OrganizeItem, item_id) is not None
    _finish(job_id)


def test_a_background_ai_fill_steps_aside_for_the_owners_ai_request(libs, lanes, monkeypatch):  # noqa: F811
    """At the next comic: the same job goes back to the queue with the comics it had left, behind the owner's
    request; its second run does those only and its result counts both runs."""
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    with session_scope() as db:
        ids = []
        for n in range(1, 4):
            c = import_file(db, make_cbz(libs / "Comics" / "AiLane" / f"Lane Saga {n:03d} (2010).cbz"))
            c.meta_status, c.summary = "pending", None
            ids.append(c.id)
        db.commit()
    asked: list[int] = []
    owner: list[int] = []

    def suggest(settings, comic):
        asked.append(comic.id)
        if len(asked) == 1:  # the owner clicks "AI Assist" on a Dump frame while the first comic is asked
            owner.append(jobs.enqueue("dump_frame_ai", {"suggestion_id": 0, "lane_test": 2}, dedupe=False))
        return _answer()

    monkeypatch.setattr("app.services.ai.suggest", suggest)
    fill = jobs.enqueue("ai_fill", {"lane_test": 2})
    assert _drain(lanes) == [fill]
    jobs._run(fill)
    assert len(asked) == 1  # one comic (another test's pending comic may come first), then it stepped aside
    with session_scope() as db:
        job = db.get(Job, fill)
        assert job.status == "queued" and job.message == jobs.PAUSED and job.priority == jobs.TIER_BACKGROUND
        params = json.loads(job.params_json)
        assert set(ids) - set(asked) <= set(params[jobs.REST_IDS]) and asked[0] not in params[jobs.REST_IDS]
        assert params[jobs.DONE_BEFORE]["filled"] == 1 and params[jobs.DONE_BEFORE]["seen"] == 1
    assert _drain(lanes) == [owner[0], fill]  # the owner's request first, then the rest of the fill
    _finish(owner[0])
    jobs._run(fill)
    with session_scope() as db:
        job = db.get(Job, fill)
        assert job.status == "done" and job.message.startswith("Filled")
        assert sorted(i for i in asked if i in ids) == sorted(ids)  # every comic asked once, none lost
        assert len(asked) == len(set(asked))
        assert all(db.get(Comic, i).meta_status == "ai" for i in ids)
        total = int(job.message.split(" of ")[1].split()[0])
        assert total >= 3  # both runs counted


def test_the_owners_own_fill_in_never_steps_aside(libs, lanes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    with session_scope() as db:
        ids = []
        for n in range(1, 3):
            c = import_file(db, make_cbz(libs / "Comics" / "AiLaneOwn" / f"Own Saga {n:03d} (2010).cbz"))
            c.meta_status, c.summary = "pending", None
            ids.append(c.id)
        db.commit()
    owner: list[int] = []

    def suggest(settings, comic):
        if not owner:
            owner.append(jobs.enqueue("dump_frame_ai", {"suggestion_id": 0, "lane_test": 3}, dedupe=False))
        return _answer()

    monkeypatch.setattr("app.services.ai.suggest", suggest)
    fill = jobs.enqueue("ai_fill", {"lane_test": 3}, by_owner=True)
    _drain(lanes)
    jobs._run(fill)
    with session_scope() as db:
        assert db.get(Job, fill).status == "done"
        assert all(db.get(Comic, i).meta_status == "ai" for i in ids)
    _finish(*owner)


def test_recover_brings_stored_owner_ai_jobs_back_at_tier_2(lanes):
    with session_scope() as db:
        frame = Job(type="dump_frame_ai", params_json=json.dumps({"suggestion_id": 0, "lane_test": 4}),
                    status="queued", priority=jobs.TIER_BACKGROUND)  # as 0.51 stored them
        fill = Job(type="ai_fill", params_json=json.dumps({"lane_test": 4}), status="queued",
                   priority=jobs.TIER_BACKGROUND)
        db.add_all([fill, frame])
        db.flush()
        ids = (fill.id, frame.id)
    jobs._recover()
    order = [i for i in _drain(lanes) if i in ids]
    assert order == [ids[1], ids[0]]  # the owner's frame AI before the older background fill
    with session_scope() as db:
        assert db.get(Job, ids[1]).priority == jobs.TIER_OWNER
        assert db.get(Job, ids[0]).priority == jobs.TIER_BACKGROUND
    _finish(*ids)
