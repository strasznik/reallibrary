"""``GET /api/jobs/dock``, asked every two seconds by every open page while something runs: small however long the queue
is, and it names every job that ended since the answer before, so that a page is refreshed while others go on."""

import json
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select

from app.api import manage
from app.db import session_scope
from app.models import Job, User, utcnow

READER = User(username="dock-reader", is_admin=False)


@pytest.fixture
def add():
    ids = []

    def _add(n: int = 1, **values) -> list[int]:
        with session_scope() as db:
            rows = [Job(**{"type": "fulltext_index", "status": "queued"} | values) for _ in range(n)]
            db.add_all(rows)
            db.flush()
            ids.extend(r.id for r in rows)
            return [r.id for r in rows]

    yield _add
    with session_scope() as db:
        db.execute(delete(Job).where(Job.id.in_(ids)))


def _ask(since: int = 0, user: User | None = None) -> dict:
    with session_scope() as db:
        return manage.dock_jobs(since, db, user)


def test_a_long_queue_is_a_number_and_its_next_jobs(add):
    with session_scope() as db:
        others = db.scalar(select(func.count(Job.id)).where(Job.status == "queued"))
    running = add(2, status="running", started_at=utcnow())
    waiting = add(300)
    out = _ask()
    assert set(running) <= {j["id"] for j in out["running"]} and out["waiting_count"] == others + 300
    assert len(out["waiting"]) == manage.DOCK_WAITING and all(j["status"] == "queued" for j in out["waiting"])
    if not others:
        assert [j["id"] for j in out["waiting"]] == waiting[:manage.DOCK_WAITING]
    assert len(json.dumps(out)) < 10_000
    # the same estimates as in the whole list
    with session_scope() as db:
        whole = {j["id"]: j for j in manage.active_jobs(None, db, None)}
    assert all(whole[j["id"]].get("starts_in_s") == j.get("starts_in_s") for j in out["waiting"])


def test_what_ended_since_the_last_answer_is_named_also_when_it_was_written_late(add):
    before = _ask()
    assert before["ended"] == [] and before["finished"] == []  # a page just opened has nothing to catch up with
    add(status="running")
    old = add(status="done", finished_at=utcnow() - timedelta(minutes=5))
    scan = add(type="scan", status="done", finished_at=utcnow(), message="Added 1")
    late = add(type="trash_purge", status="failed", finished_at=utcnow() - timedelta(seconds=manage.DOCK_OVERLAP_S - 5))
    out = _ask(before["now"])
    ended = {i: t for i, t in out["ended"]}
    assert ended[scan[0]] == "scan" and ended[late[0]] == "trash_purge" and old[0] not in ended
    assert next(j for j in out["finished"] if j["id"] == scan[0])["message"] == "Added 1"
    assert out["now"] >= before["now"]
    # many at once: each is named, only the newest are described
    many = add(12, status="done", finished_at=utcnow() + timedelta(seconds=1))
    out = _ask(before["now"])
    assert set(many) <= {i for i, _ in out["ended"]} and len(out["finished"]) == manage.DOCK_FINISHED


def test_an_ordinary_user_gets_no_messages(add):
    add(status="running", message="Reading /collection/Hidden/x.cbz")
    add(status="done", finished_at=utcnow(), message="Read /collection/Hidden/y.cbz")
    out = _ask(_ask()["now"], READER)
    assert out["running"] and out["finished"] and "Hidden" not in json.dumps(out)


def test_a_page_asks_for_the_jobs_it_waits_for(add):
    plan = add(type="reading_plan")
    add()
    with session_scope() as db:
        assert [j["id"] for j in manage.active_jobs(["reading_plan", "reading_plan_recalc"], db, None)] == plan
