"""0.43: the main lane runs the most urgent tier first: 1 file changes, 2 the owner's own requests and the
watcher's scan_paths, 3 background work; FIFO by id inside a tier, kept over a restart. A running tier-3 job steps
aside between two items for a waiting tier-1/2 job and later does only what it had left (each item once); tier-1/2
jobs never step aside. Made-up names only."""

import json

import pytest
from sqlalchemy import select, update

from app import jobs
from app.db import session_scope
from app.models import Job
from app.services import organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def lanes(monkeypatch):
    """Fresh lanes: jobs other tests left queued in the shared database stay out of the order checked here."""
    import queue

    main = jobs.PriorityLane()
    monkeypatch.setattr(jobs, "_queue", main)
    monkeypatch.setattr(jobs, "_fast_queue", queue.Queue())
    monkeypatch.setattr(jobs, "_ai_queue", queue.Queue())
    yield main


def _drain(lane) -> list[int]:
    import queue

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


def test_tiers_of_the_job_types():
    on_main = jobs.FILE_CHANGING - jobs.FAST_LANE
    assert on_main == {"restore", "trash_purge", "disk_cleanup", "write_comicinfo", "convert_cbz",
                       "reorganize_folders", "merge_publishers", "move_thumbs",
                       "move_reader_cache", "dump_unzip",
                       "library_move", "article_import"}  # 0.45: trash_duplicates / trash_comics: fast lane
    for job_type in on_main | jobs.FAST_FILE_JOBS:  # a fast-lane trash job handed to the main lane: tier 1 too
        assert jobs.tier_for(job_type) == jobs.TIER_FILES
        assert jobs.tier_for(job_type, by_owner=True) == jobs.TIER_FILES  # never lower than a file change
    assert jobs.tier_for("scan_paths") == jobs.TIER_OWNER  # the watcher
    for job_type in ("dump_analyze", "collected", "detect_language", "content_hashes", "page_previews",
                     "cover_sizes", "tag_suggestions", "duplicates", "isbn_read", "scan", "read_retry"):
        assert jobs.tier_for(job_type) == jobs.TIER_BACKGROUND
        assert jobs.tier_for(job_type, by_owner=True) == jobs.TIER_OWNER


def test_a_task_of_days_waits_for_background_work_too(lanes, monkeypatch):
    for name in ("release_items", "_queue_dump_actions", "queue_dump_analysis"):
        monkeypatch.setattr(jobs, name, lambda *a, **kw: None)
    assert jobs.tier_for("contents_reread") == jobs.TIER_LONG
    assert jobs.tier_for("contents_reread", by_owner=True) == jobs.TIER_OWNER
    assert jobs.pausable("contents_reread", jobs.TIER_LONG)  # "Pause background work" holds it
    background = jobs.JobContext(0, "content_hashes", jobs.TIER_BACKGROUND)
    long = jobs.JobContext(0, "contents_reread", jobs.TIER_LONG)
    assert not long.should_yield()
    with session_scope() as db:  # queued at tier 3 by an older version
        old = Job(type="contents_reread", params_json='{"prio_test": "long"}', status="queued", priority=3)
        scan = Job(type="scan", params_json='{"prio_test": "long"}', status="queued", priority=3)
        db.add_all([old, scan])
        db.flush()
        made = [old.id, scan.id]
    jobs._recover()
    assert long.should_yield() and not background.should_yield()
    assert [i for i in _drain(lanes) if i in made] == made[::-1]
    _finish(*made)


def test_lane_order_with_mixed_tiers():
    lane = jobs.PriorityLane()
    for job_id, tier in ((10, 3), (11, 2), (12, 1), (13, 3), (14, 1), (15, 2)):
        lane.put(job_id, tier)
    lane.put(13, 2)  # asked for again by the owner: moves up, behind the older tier-2 one
    lane.put(12, 3)  # a less urgent repeat never moves a job down
    assert lane.waiting_above(3) and lane.waiting_above(2) and not lane.waiting_above(1)
    assert _drain(lane) == [12, 14, 11, 13, 15, 10]
    assert lane.empty()
    lane.put(20)  # a lane's retry after a crash keeps the tier it had
    assert _drain(lane) == [20]


def test_enqueue_keeps_the_tier_and_a_watcher_scan_jumps_over_queued_ocr(lanes):
    ocr = jobs.enqueue("detect_language", {"prio_test": "ocr"})
    hashes = jobs.enqueue("content_hashes", {"prio_test": "hashes"})
    watcher = jobs.enqueue("scan_paths", {"paths": ["/nowhere/prio-test.cbz"]})
    tidy = jobs.enqueue("reorganize_folders", {"prio_test": "tidy"}, dedupe=False, by_owner=True)
    again = jobs.enqueue("content_hashes", {"prio_test": "hashes"}, by_owner=True)  # the owner asks for a waiting one
    assert again == hashes
    with session_scope() as db:
        tiers = {j.id: j.priority for j in db.scalars(select(Job).where(Job.id.in_([ocr, hashes, watcher, tidy])))}
    assert tiers == {ocr: 3, hashes: 2, watcher: 2, tidy: 1}
    assert _drain(lanes) == [tidy, hashes, watcher, ocr]
    _finish(ocr, hashes, watcher, tidy)


def test_the_order_survives_a_restart(lanes, monkeypatch):
    for name in ("release_items", "_queue_dump_actions", "queue_dump_analysis"):
        monkeypatch.setattr(jobs, name, lambda *a, **kw: None)
    with session_scope() as db:
        made = []
        for tier, kind in ((3, "duplicates"), (2, "scan"), (1, "trash_purge")):  # oldest first, least urgent
            job = Job(type=kind, params_json=json.dumps({"prio_restart": tier}), status="queued", priority=tier)
            db.add(job)
            db.flush()
            made.append(job.id)
        legacy = Job(type="convert_cbz", params_json="{}", status="queued")
        db.add(legacy)
        db.flush()
        db.execute(update(Job).where(Job.id == legacy.id).values(priority=None))  # queued before 0.43
        made.append(legacy.id)
    jobs._recover()
    order = [i for i in _drain(lanes) if i in made]
    assert order == [made[2], made[3], made[1], made[0]]
    _finish(*made)


def _dump_files(libs, name: str, n: int) -> list[int]:  # noqa: F811
    with session_scope() as db:
        return [import_file(db, make_cbz(libs / "Dump" / name / f"{name} {i:03d} (2020).cbz")).id
                for i in range(1, n + 1)]


def test_a_background_job_steps_aside_and_finishes_its_items_afterwards(libs, lanes, monkeypatch):  # noqa: F811
    ids = _dump_files(libs, "Prioyield Saga", 4)
    seen: list[int] = []
    urgent: list[int] = []
    real = organizer.propose

    def propose(db, comic):
        if comic.id in ids:
            seen.append(comic.id)
            if not urgent:  # the owner starts "Tidy up folders" while the first file is analysed
                urgent.append(jobs.enqueue("reorganize_folders", {"prio_test": "yield"}, dedupe=False,
                                           by_owner=True))
        return real(db, comic)

    monkeypatch.setattr(organizer, "propose", propose)
    analyze = jobs.enqueue("dump_analyze", {"comic_ids": ids, "prio_test": "yield"})
    assert lanes.get(timeout=0) == analyze
    jobs._run(analyze)
    assert seen == [ids[0]]  # one file, then it stepped aside
    with session_scope() as db:
        row = db.get(Job, analyze)
        params = json.loads(row.params_json)
        assert row.status == "queued" and row.message == jobs.PAUSED and row.finished_at is None
        assert params[jobs.REST_IDS] == ids[1:] and params["comic_ids"] == ids  # the rest, nothing lost
    assert _drain(lanes) == [urgent[0], analyze]  # the file job first, then the paused one
    _finish(urgent[0])
    jobs._run(analyze)
    assert sorted(seen) == sorted(ids) and len(seen) == len(ids)  # every file exactly once
    with session_scope() as db:
        row = db.get(Job, analyze)
        assert row.status == "done", row.message


def test_owner_and_file_jobs_never_step_aside(libs, lanes, monkeypatch):  # noqa: F811
    ids = _dump_files(libs, "Priostay Saga", 3)
    seen: list[int] = []
    real = organizer.propose
    waiting = jobs.enqueue("trash_purge", {"prio_test": "stay"}, dedupe=False)

    def propose(db, comic):
        if comic.id in ids:
            seen.append(comic.id)
        return real(db, comic)

    monkeypatch.setattr(organizer, "propose", propose)
    analyze = jobs.enqueue("dump_analyze", {"comic_ids": ids, "prio_test": "stay"}, by_owner=True)
    jobs._run(analyze)
    assert seen == ids
    with session_scope() as db:
        assert db.get(Job, analyze).status == "done"
    for tier in (jobs.TIER_FILES, jobs.TIER_OWNER):
        assert not jobs.JobContext(0, "dump_analyze", tier).should_yield()
    assert jobs.JobContext(0, "dump_analyze", jobs.TIER_BACKGROUND).should_yield()
    assert not jobs.JobContext(0, "ai_fill", jobs.TIER_BACKGROUND).should_yield()  # other lanes: never
    _finish(waiting)
