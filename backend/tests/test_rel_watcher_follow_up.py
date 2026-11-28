"""A watcher batch (``scan_paths``) used to queue a FULL ``dump_analyze`` pass every time, and a full pass that had
stepped aside (``REST_IDS``) was not deduped, so every batch added one (many passes over the same Dump files in a day).
Now a batch proposes again only the changed Dump files and the ones their change may touch
(``organizer.reproposal_ids(changed=True)``), and a waiting full pass covers a new full request. Made-up names only."""

import json
import queue

import pytest
from sqlalchemy import select, update

from app import jobs
from app.db import session_scope
from app.models import Comic, Job, OrganizeItem
from app.services import organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

FIELDS = ("library_id", "publisher", "series", "number", "year", "format", "title", "dest_path", "message",
          "edited_json", "status")


@pytest.fixture
def lanes(monkeypatch):
    monkeypatch.setattr(jobs, "_queue", jobs.PriorityLane())
    monkeypatch.setattr(jobs, "_fast_queue", queue.Queue())
    monkeypatch.setattr(jobs, "_ai_queue", jobs.PriorityLane())
    _no_waiting_analysis()
    yield
    _no_waiting_analysis()


def _no_waiting_analysis() -> None:
    """Jobs other tests left queued in the shared database stay out of the counts here."""
    with session_scope() as db:
        db.execute(update(Job).where(Job.status.in_(["queued", "running"])).values(status="done"))


def _analyses() -> list[dict]:
    with session_scope() as db:
        return [json.loads(p or "{}") for p in db.scalars(
            select(Job.params_json).where(Job.type == "dump_analyze", Job.status == "queued").order_by(Job.id))]


def _scan(*paths) -> str:
    return jobs.HANDLERS["scan_paths"](jobs.JobContext(0), {"paths": [str(p) for p in paths]})


def _state(db, ids) -> dict[int, tuple]:
    rows = db.execute(select(OrganizeItem).where(OrganizeItem.comic_id.in_(ids))).scalars()
    return {it.comic_id: tuple(getattr(it, f) for f in FIELDS) for it in rows}


def _dump_series(db, libs, name: str, numbers) -> list[Comic]:  # noqa: F811
    out = []
    for n in numbers:
        c = import_file(db, make_cbz(libs / "Dump" / f"{name} {n:03d}.cbz"))
        c.series_name, c.number, c.number_value = name, str(n), float(n)
        out.append(c)
    db.flush()
    for c in out:
        organizer.propose(db, c)
    db.commit()
    return out


def test_watcher_batches_never_add_a_second_full_pass(libs, lanes):  # noqa: F811
    full = jobs.enqueue("dump_analyze")
    # it ran and stepped aside for a more urgent job: back in the queue with the files it had left
    with session_scope() as db:
        db.execute(update(Job).where(Job.id == full).values(params_json=json.dumps({jobs.REST_IDS: [1, 2, 3]}),
                                                            message=jobs.PAUSED))
    for i in range(5):  # watcher batches, each with a new Dump file
        _scan(make_cbz(libs / "Dump" / f"RelBatch Lone {i}" / f"RelBatch Lone {i} 001.cbz"))
        with session_scope() as db:
            jobs._follow_up(db)  # other full requests (a scan's, metadata's end) while the pass waits
    passes = [p for p in _analyses() if not p.get("comic_ids")]
    assert len(passes) == 1, passes  # before: one more full pass per batch
    assert jobs.enqueue("dump_analyze") == full
    # a user-requested "every proposal again" is not folded into a pass that only has its rest left
    assert jobs.enqueue("dump_analyze", by_owner=True) != full


def test_a_new_file_reproposes_its_siblings_and_nothing_else(libs, lanes, monkeypatch):  # noqa: F811
    with session_scope() as db:
        siblings = _dump_series(db, libs, "RelSib Alpha", (1, 2))
        others = _dump_series(db, libs, "RelSib Omega", (1, 2))
        # a manual edit on one sibling: a new file of the series follows it (series lead)
        organizer.update_item(db, organizer.propose(db, siblings[0]), {"publisher": "Rel Owner Pub"})
        db.commit()
        sib_ids, other_ids = [c.id for c in siblings], [c.id for c in others]
    _no_waiting_analysis()
    new = make_cbz(libs / "Dump" / "RelSib Alpha 003.cbz")
    assert _scan(new).startswith("Processed: 1")
    with session_scope() as db:
        new_id = db.scalar(select(Comic.id).where(Comic.path == str(new)))
    targeted = [p for p in _analyses() if p.get("comic_ids")]
    assert [p for p in _analyses() if not p.get("comic_ids")] == []  # no full pass
    asked = set(targeted[0]["comic_ids"])
    assert {new_id, *sib_ids} <= asked
    assert not asked & set(other_ids)  # an unrelated series is not touched

    proposed: list[int] = []
    real = organizer.propose
    monkeypatch.setattr(organizer, "propose", lambda db, comic: proposed.append(comic.id) or real(db, comic))
    jobs.HANDLERS["dump_analyze"](_Ctx(), targeted[0])
    assert new_id in proposed and not set(proposed) & set(other_ids)
    monkeypatch.setattr(organizer, "propose", real)
    with session_scope() as db:
        mine = [new_id, *sib_ids, *other_ids]
        incremental = _state(db, mine)
        assert incremental[new_id][FIELDS.index("publisher")] == "Rel Owner Pub"  # followed its series lead
        for cid in mine:  # a full pass afterwards changes nothing
            organizer.propose(db, db.get(Comic, cid))
        db.flush()
        assert _state(db, mine) == incremental
        db.rollback()


def test_a_file_gone_from_the_dump_reproposes_its_siblings(libs, lanes):  # noqa: F811
    with session_scope() as db:
        files = _dump_series(db, libs, "RelGone Beta", (1, 2, 3))
        ids = [c.id for c in files]
        gone = files[1].path
    _no_waiting_analysis()
    from pathlib import Path

    Path(gone).unlink()
    assert _scan(gone) == "Processed: 0, missing: 1"
    targeted = [p for p in _analyses() if p.get("comic_ids")]
    assert len(_analyses()) == len(targeted) == 1
    assert {ids[0], ids[2]} <= set(targeted[0]["comic_ids"]) and ids[1] not in targeted[0]["comic_ids"]


def test_a_waiting_full_pass_covers_the_reproposals(libs, lanes):  # noqa: F811
    with session_scope() as db:
        files = _dump_series(db, libs, "RelCover Gamma", (1, 2))
    _no_waiting_analysis()
    jobs.enqueue("dump_analyze")  # not started yet: it reads every file after the change
    _scan(make_cbz(libs / "Dump" / "RelCover Gamma 003.cbz"))
    assert _analyses() == [{}]
    assert files  # the series was there


class _Ctx:
    job_id = 0
    failed: list = []

    def update(self, **_kw):
        pass

    def fail_item(self, *_a):
        pass
