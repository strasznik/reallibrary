"""0.45 fixes from the 0.44: each test names the item it covers. Made-up names only."""

import json

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Job
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.query_threads import foreground


# --- per-item failures survive a job stepping aside ---------------------------------------------------------

def test_failures_survive_two_yields_and_stay_retryable(monkeypatch):
    from app.services.retry import preflight

    items = [101, 102, 103, 104, 105]
    calls: list[list[int]] = []

    def handler(ctx, params):
        todo = jobs.rest_only(params, items)
        calls.append(list(todo))
        for n, item in enumerate(todo):
            if n == 1:  # one item per run, then a more urgent job waits
                ctx.yield_point(todo[n:])
            if item in (101, 103):
                ctx.fail_item(item, f"broken {item}")
        return "ok"

    monkeypatch.setitem(jobs.HANDLERS, "t045_items", handler)
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: True)
    monkeypatch.setattr(jobs, "_put", lambda *a, **kw: None)
    job_id = jobs.enqueue("t045_items", {"comic_ids": items}, dedupe=False)
    jobs._run(job_id)  # 101 fails, steps aside
    jobs._run(job_id)  # 102, steps aside again
    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == "queued" and json.loads(row.params_json)[jobs.FAILED_BEFORE] == [
            {"id": 101, "error": "broken 101"}]
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: False)
    jobs._run(job_id)  # the rest: 103 fails
    assert calls == [items, items[1:], items[2:]]
    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == "done"
        assert [f["id"] for f in json.loads(row.result_json)["failed"]] == [101, 103]
        row.type = "collected"  # a retryable job type: the retry asks for both failures, not the last run's rest
        check = preflight(db, row, only_failed=True)
        assert jobs.REST_IDS not in check["params"] and jobs.FAILED_BEFORE not in check["params"]
        db.rollback()


# --- the best version does not depend on the input order -----------------------------------------------------

def test_best_version_is_the_same_for_every_order():
    from itertools import permutations

    from tests.test_v0_43_best_version import _c

    a = _c(1, "Saga Alpha v01 (Digital).cbz", 100, 10)
    b = _c(2, "Saga Alpha v01 (c2c).cbz", 102, 10)
    c = _c(3, "Saga Alpha v01.cbz", 104, 10)
    from app.services import quality

    for order in permutations([a, b, c]):
        # complete = within 3% of the most pages (104): B and C; A (100) is lower; B wins by its source
        assert [x.id for x, _ in quality.ranked(list(order))] == [2, 3, 1]
        marks = quality.best_of(list(order))
        assert marks[2]["best"] and not marks[1]["best"] and not marks[3]["best"]
        assert marks[1]["lower_quality"] and marks[3]["lower_quality"]  # pages (A), source (C)
        assert quality.MOST_PAGES in marks[2]["quality_reason"]


# --- KOSync never answers with a trashed book, and its times are UTC ------------------------------------------

@pytest.fixture
def berlin_tz(monkeypatch):
    import os
    import time

    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_kosync_skips_a_trashed_copy_and_sends_utc_times(libs, berlin_tz):  # noqa: F811
    import hashlib
    import shutil
    import time
    from datetime import timedelta

    from fastapi.testclient import TestClient

    from app.main import app
    from app.models import Comic, ReadProgress, User, utcnow
    from app.services.kosync import find_comic, partial_md5
    from tests.test_kosync import _book
    from tests.test_regressions_0_04 import H, _signed_in, _user

    _user("sync-045", "reader-pass-045")
    with session_scope() as db:
        first = _book(db, libs, "Trashed Novel 045")
        db.commit()
        first_id, doc, path = first.id, partial_md5(first.path), first.path
    with TestClient(app) as client:
        _signed_in(client, "sync-045", "reader-pass-045")
        key = client.post("/api/keys", json={"name": "X4 045"}, headers=H).json()["key"]
        dev = {"x-auth-user": "sync-045", "x-auth-key": hashlib.md5(key.encode()).hexdigest()}
        before = int(time.time())
        assert client.put("/kosync/syncs/progress", headers=dev, json={
            "document": doc, "progress": "/x", "percentage": 0.4, "device": "X4"}).status_code == 200
        stamp = client.get(f"/kosync/syncs/progress/{doc}", headers=dev).json()["timestamp"]
        assert abs(stamp - before) <= 5  # UTC, not an hour or two off on a server in another time zone
        with session_scope() as db:
            gone = db.get(Comic, first_id)
            gone.trashed = gone.missing = True  # the owner trashed it; a copy of the same bytes stays
            copy = libs / "Books" / "Trashed Novel 045 copy" / "Trashed Novel 045 copy.epub"
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, copy)
            second = import_file(db, copy)
            second.ko_hash = doc
            db.flush()
            assert find_comic(db, doc).id == second.id
            uid = db.scalar(select(User.id).where(User.username == "sync-045"))
            db.add(ReadProgress(user_id=uid, comic_id=second.id, page=3, percentage=0.7,
                                updated_at=utcnow() + timedelta(minutes=1)))
            db.commit()
        back = client.get(f"/kosync/syncs/progress/{doc}", headers=dev).json()
        assert back["percentage"] == 0.7 and back["device"] == "RealLibrary"  # the live copy, not the trashed one
    with session_scope() as db:  # no e-books left behind for the update tasks of later tests
        for comic in db.scalars(select(Comic).where(Comic.file_name.like("Trashed Novel 045%"))):
            comic.missing = True


# --- merge keeps year_locked; undo clears what the merge filled in the target ---------------------------------

def test_merge_undo_restores_year_lock_and_the_targets_blanks(libs):  # noqa: F811
    from app.models import Comic, Library, Publisher, Series, SeriesMerge
    from app.services import series_merge

    with session_scope() as db:
        comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
        pub = Publisher(name="Mergehouse 045")
        db.add(pub)
        db.flush()
        source = Series(library_id=comics_lib.id, key="mergesaga045@2011", name="Merge Saga 045", year=2011,
                        publisher_id=pub.id, year_locked=True)
        target = Series(library_id=comics_lib.id, key="mergesaga045", name="Merge Saga 045")
        db.add_all([source, target])
        db.flush()
        comic = import_file(db, make_cbz(libs / "Comics" / "Loose 045" / "Loose Book 045 v01.cbz"))
        comic.series_id = source.id
        db.flush()
        source_id, target_id, pub_id = source.id, target.id, pub.id
        assert target.year is None and target.publisher_id is None
        out = series_merge.merge(db, source, target, by="t")
        assert (target.year, target.publisher_id) == (2011, pub_id)
        series_merge.undo(db, out["merge_id"], by="t")
        back = db.get(Series, source_id)
        assert back.year_locked and back.year == 2011
        target = db.get(Series, target_id)
        assert target.year is None and target.publisher_id is None  # what the merge filled is cleared again

        # a merge row from before 0.45 (no year_locked, nothing recorded as filled) still undoes
        out = series_merge.merge(db, back, target, by="t")
        row = db.get(SeriesMerge, out["merge_id"])
        old = json.loads(row.source_json)
        old.pop("year_locked")
        old.pop(series_merge.FILLED)
        row.source_json = json.dumps(old)
        target.year = 2012  # changed since: never touched by the undo
        db.flush()
        series_merge.undo(db, row.id, by="t")
        assert db.get(Series, target_id).year == 2012 and not db.get(Comic, comic.id).series_id == target_id
        db.rollback()


# --- OPDS pages, covers and files only for what the key's feeds offer -----------------------------------------

def test_opds_pages_respect_the_key_and_the_dump(libs):  # noqa: F811
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_regressions_0_04 import H, _signed_in, _user

    _user("opds-045", "opds-pass-045")
    with session_scope() as db:
        lib_comic = import_file(db, make_cbz(libs / "Comics" / "Opds 045" / "Opds Saga 045 001 (2020).cbz"))
        dump_comic = import_file(db, make_cbz(libs / "Dump" / "Opds Dump 045 001 (2020).cbz"))
        db.commit()
        lib_id, dump_id = lib_comic.id, dump_comic.id
    with TestClient(app) as client:
        _signed_in(client, "opds-045", "opds-pass-045")
        full = client.post("/api/keys", json={"name": "tablet 045"}, headers=H).json()["key"]
        epub = client.post("/api/keys", json={"name": "e-ink 045", "formats": "epub"}, headers=H).json()["key"]
        client.cookies.clear()
        assert client.get(f"/opds/key/{full}/comics/{lib_id}/page/0").status_code == 200
        assert client.get(f"/opds/key/{epub}/comics/{lib_id}/page/0").status_code == 404  # EPUB-only key
        assert client.get(f"/opds/key/{epub}/comics/{lib_id}/file").status_code == 404
        for route in ("page/0", "cover.jpg", "thumb.jpg", "file"):  # never a Dump file
            assert client.get(f"/opds/key/{full}/comics/{dump_id}/{route}").status_code == 404, route


# --- a reading-plan step whose books all came earlier is dropped, not shown as "missing" ----------------------

def test_reading_plan_drops_a_step_of_repeats_and_keeps_the_chain():
    from app.services import reading_plans

    data = {"nodes": [{"key": "v1", "label": "Vol 1", "comic_ids": [1, 2]},
                      {"key": "v2", "label": "Vol 2", "comic_ids": [2]},  # all repeats of Vol 1
                      {"key": "v3", "label": "Vol 3", "comic_ids": [3]},
                      {"key": "get", "label": "Vol 4 (not owned)", "comic_ids": []}],
            "edges": [{"from": "v1", "to": "v2"}, {"from": "v2", "to": "v3"}, {"from": "v3", "to": "get"}]}
    with session_scope() as db:
        plan = reading_plans.clean_plan(db, data, {1, 2, 3})
    labels = [(n["label"], n["comic_ids"]) for n in plan["nodes"]]
    assert labels == [("Vol 1", [1, 2]), ("Vol 3", [3]), ("Vol 4 (not owned)", [])]
    key = {n["label"]: n["key"] for n in plan["nodes"]}
    assert [(e["from"], e["to"]) for e in plan["edges"]] == [(key["Vol 1"], key["Vol 3"]),
                                                           (key["Vol 3"], key["Vol 4 (not owned)"])]


# --- (a): files that reach the Dump while a full analysis is paused are still analysed ---------------------------

def test_a_paused_full_dump_analysis_does_not_cover_new_files(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "_put", lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "_analysis_asked", {})
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.type == "dump_analyze", Job.status.in_(["queued", "running"]))):
            job.status = "done"  # left over by other tests: they would cover every file
    with session_scope() as db:
        old = import_file(db, make_cbz(libs / "Dump" / "Paused 045" / "Paused Saga 045 001 (2020).cbz"))
        db.commit()
        old_id = old.id
        paused = Job(type="dump_analyze", status="queued", message=jobs.PAUSED,
                     params_json=json.dumps({jobs.REST_IDS: [old_id]}))
        db.add(paused)
        db.commit()
        paused_id = paused.id
    try:
        assert jobs.queue_dump_analysis([old_id]) is None  # the paused one still has it
        with session_scope() as db:
            new_id = import_file(db, make_cbz(libs / "Dump" / "Paused 045" / "Paused Saga 045 002 (2020).cbz")).id
        job_id = jobs.queue_dump_analysis([old_id, new_id])
        assert job_id is not None and job_id != paused_id
        with session_scope() as db:
            assert json.loads(db.get(Job, job_id).params_json)["comic_ids"] == [new_id]
    finally:
        with session_scope() as db:
            for job in db.scalars(select(Job).where(Job.type == "dump_analyze", Job.status == "queued")):
                job.status = "done"


# --- (c): undoing an AI split brings the edit marks back also when the edits wait for the Dump lock ---------------

def test_undo_split_restores_edit_marks_when_queued(libs, monkeypatch):  # noqa: F811
    from app.api import manage
    from app.models import OrganizeItem
    from app.services import dump_actions
    from app import settings_store
    from app.services import ai
    from tests.test_v0_44_ai_runs import MOCK, OWNER, _ask, _runs, _setup

    def send(settings, prompt, cover, system=None, schema=None):
        frame = json.loads(prompt.split("\n\n", 1)[1])
        return _runs({f["file"]: f["id"] for f in frame["files"]}, "Xaiq Renamed", old_id)

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
        lib, old, files, items = _setup(db, libs, "Xaiq")
        old_id, item_ids = old.id, [it.id for it in items.values()]
        for it in items.values():
            it.edited_json = json.dumps(["publisher"])  # the owner's own edit before the split
        db.commit()
    try:
        rid = _ask(item_ids)
        with session_scope() as db:
            manage.frame_ai_split(rid, db=db, user=OWNER)
        with session_scope() as db:  # the split gave the runs their start years (0.66: never the AI's run name)
            assert all("run_year" in json.loads(db.get(OrganizeItem, i).edited_json) for i in item_ids)
        real = dump_actions.run_many_now_or_queue
        monkeypatch.setattr(dump_actions, "run_many_now_or_queue", lambda db, ids: (False, {}))  # lock busy
        with session_scope() as db:
            assert not manage.frame_ai_undo_split(rid, db=db, user=OWNER)["applied"]
        monkeypatch.setattr(dump_actions, "run_many_now_or_queue", real)
        with session_scope() as db:
            dump_actions.apply_pending(db)  # what the dump_actions job does
            db.commit()
        with session_scope() as db:
            for item_id in item_ids:
                assert json.loads(db.get(OrganizeItem, item_id).edited_json) == ["publisher"]
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "ai_providers", [])


# --- (d): a retry of "Move to trash" never trashes again what the owner restored meanwhile ----------------------

def test_trash_comics_retry_skips_trashed_and_restored(libs):  # noqa: F811
    from datetime import timedelta

    from app.models import utcnow
    from app.services.retry import preflight

    with session_scope() as db:
        made = [import_file(db, make_cbz(libs / "Comics" / "Retry 045" / f"Retry Saga 045 {n:03d}.cbz"))
                for n in (1, 2, 3)]
        db.flush()
        job = Job(type="trash_comics", status="interrupted", started_at=utcnow() - timedelta(minutes=5),
                  params_json=json.dumps({"comic_ids": [c.id for c in made], "with_files": True, "by": "t"}))
        db.add(job)
        db.flush()
        for c in made:  # imported before the job started
            c.updated_at = utcnow() - timedelta(minutes=10)
        db.flush()
        made[0].trashed = made[0].missing = True  # the job trashed it
        made[1].title = "Restored 045"  # trashed by the job, then restored by the owner
        db.flush()
        check = preflight(db, job)
        assert check["params"]["comic_ids"] == [made[2].id]  # only the one it never reached
        assert {s["id"] for s in check["skipped"]} == {made[0].id, made[1].id}
        db.rollback()


# --- one grouping pass reads the libraries and library series once -------------------------------------------

def _dump_shape(db, tag: str, files: int, *, with_run: bool = False) -> None:
    from app.models import Comic, Library, OrganizeItem, Series

    libs = {lib.name: lib for lib in db.scalars(select(Library))}
    if "Manga" not in libs:
        from app.config import get_config

        libs["Manga"] = Library(name="Manga", path=str(get_config().library_dir / "Manga"), kind="manga")
        db.add(libs["Manga"])
        db.flush()
    comics_lib, dump = libs["Comics"], libs["Dump"]
    for n in range(4):  # library series of other names
        db.add(Series(library_id=comics_lib.id, key=f"shelf{tag}{n}", name=f"Shelf {tag} {n}", year=1990 + n))
    if with_run:  # a run of a Dump name in the library: library._pick_run decides those files
        db.add(Series(library_id=comics_lib.id, key=f"pass{tag}0@2001", name=f"Pass {tag} 0", year=2001))
    for n in range(files):
        name = f"Pass {tag} {n % 7}"
        lib = libs["Manga"] if n % 7 == 6 else comics_lib
        c = Comic(library_id=dump.id, series_name=name, path=f"/nowhere/Dump/{tag}/{n}.cbz", file_name=f"{n}.cbz",
                  file_ext=".cbz", file_size=1, format="tpb" if n % 3 == 0 else "issue", number=str(n + 1),
                  number_value=float(n + 1), year=1995 + n % 20, language="en")
        db.add(c)
        db.flush()
        db.add(OrganizeItem(comic_id=c.id, library_id=lib.id, series=name, number=str(n + 1), year=c.year,
                            format=c.format, status="proposed"))
    db.flush()


def _statements(db, fn):
    from sqlalchemy import event

    seen: list[str] = []
    engine = db.get_bind()

    def note(conn, cursor, statement, *_a):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", note)
    try:
        out = fn()
    finally:
        event.remove(engine, "before_cursor_execute", note)
    return out, seen


@pytest.fixture
def made_up_dump():
    """The made-up Dump files of these tests (no real files) are gone again afterwards (later tests count comics)."""
    yield
    from app.models import Comic

    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.path.like("/nowhere/Dump/%"))):
            comic.missing = True


def _only(monkeypatch, tag: str) -> None:
    """compute() over this test's Dump files only (the test database is shared with other tests)."""
    from app.models import Comic, Library
    from app.services import organizer

    def pending(db):
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        return list(db.scalars(select(Comic).where(Comic.library_id == dump.id, Comic.missing.is_(False),
                                                   Comic.path.like(f"/nowhere/Dump/{tag}/%"))))

    monkeypatch.setattr(organizer, "pending_dump_comics", pending)


def test_dump_grouping_statements_do_not_grow_with_the_dump(libs, monkeypatch, made_up_dump):  # noqa: F811
    from app.models import OrganizeItem
    from app.services import dump_cache, organizer

    counts = []
    for files in (20, 80):  # four times the files: the same statements
        _only(monkeypatch, f"q{files}")
        with session_scope() as db:
            _dump_shape(db, f"q{files}", files)
            db.commit()
        with session_scope() as db:
            snap, seen = _statements(db, lambda: dump_cache.compute(db))
            counts.append(len(seen))
            items = {it.comic_id: it for it in db.scalars(select(OrganizeItem))}
            rows = [(items.get(c.id), c) for c in organizer.pending_dump_comics(db) if c.id in snap.groups]
            with db.no_autoflush:
                plain = organizer._dump_group_keys(db, rows, None)  # without the pass: one query per load
            assert plain == dict(snap.groups)  # the same grouping
    assert counts[0] == counts[1] < 50, counts


def test_dump_grouping_reads_libraries_once_with_library_runs(libs, monkeypatch, made_up_dump):  # noqa: F811
    from app.services import dump_cache

    _only(monkeypatch, "r")
    with session_scope() as db:
        _dump_shape(db, "r", 60, with_run=True)
        db.commit()
    with session_scope() as db:
        _, seen = _statements(db, lambda: dump_cache.compute(db))
    libraries = [s for s in seen if "FROM libraries" in s]
    assert len(libraries) <= 2, len(libraries)  # one for the pass (+ the Dump library), not one per file


# --- past the TTL with nothing changed, the Dump grouping is renewed, not computed again -----------------------

def test_dump_snapshot_is_renewed_after_the_ttl(libs, monkeypatch):  # noqa: F811
    import time as _time

    from app.services import dump_cache

    with session_scope() as db:
        import_file(db, make_cbz(libs / "Dump" / "Renew 045" / "Renew Saga 045 001 (2020).cbz"))
    passes = []
    real = dump_cache.compute
    monkeypatch.setattr(dump_cache, "compute", lambda db: passes.append(1) or real(db))
    dump_cache.invalidate("test")
    with session_scope() as db:
        first, _ = dump_cache.snapshot_info(db, allow_stale=True)
    assert passes == [1]
    monkeypatch.setattr(dump_cache, "_last_seconds", 5.0)  # a slow Dump: before 0.45 the poll said "regrouping"
    first.made -= dump_cache.TTL + 1
    with session_scope() as db:
        again, stale = dump_cache.snapshot_info(db, allow_stale=True)
    dump_cache.wait_idle()
    assert again is first and not stale and passes == [1]  # no pass, in the request or in a thread
    assert _time.monotonic() - again.made < 5  # renewed


# --- the Dump list answers 304 while nothing changed; the replacement index is light and kept ----------------

def test_dump_list_etag_and_cached_replacement_index(libs, monkeypatch):  # noqa: F811
    from app.api import manage
    from app.main import app
    from app.models import Comic
    from app.services import dump_cache, replace
    from tests.test_delete_tag import H, _client

    # every list sees the same Dump: on a slow runner the list's own proposals (at most INLINE_SECONDS) cover only
    # part of what earlier tests left, the next list proposes more, and its answer is new (200, not 304)
    monkeypatch.setattr(manage, "INLINE_PROPOSALS", 0)
    with session_scope() as db:
        twin = import_file(db, make_cbz(libs / "Comics" / "Etag Saga 045" / "Etag Saga 045 001 (2020).cbz"))
        dump_file = import_file(db, make_cbz(libs / "Dump" / "Etag Saga 045 001 (2020).cbz"))
        db.commit()
        twin_id, dump_id = twin.id, dump_file.id
    admin = _client(app, "etag-admin-045", admin=True)
    try:
        first = admin.get("/api/dump", headers=H)
        assert first.status_code == 200 and first.headers["etag"]
        assert "no-cache" in first.headers["cache-control"]
        entry = next(i for i in first.json()["items"] if i["comic"]["id"] == dump_id)
        assert entry["replace_candidate"]["id"] == twin_id  # found through the light index
        etag = first.headers["etag"]
        assert etag.startswith('W/"')  # gzipped: a weak validator, compared without the W/
        again = admin.get("/api/dump", headers=H | {"If-None-Match": etag})
        assert again.status_code == 304 and again.content == b""
        assert admin.get("/api/dump?page=1&frames=20", headers=H | {"If-None-Match": etag}).status_code == 200
        with session_scope() as db:  # any change of the Dump: a new answer
            db.get(Comic, dump_id).series_name = "Etag Saga 045 Renamed"
        changed = admin.get("/api/dump", headers=H | {"If-None-Match": etag})
        assert changed.status_code == 200 and changed.headers["etag"] != etag
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        key = dump_cache.state_key()
        one = replace.replacement_index(db, key)
        assert replace.replacement_index(db, key) is one  # kept for the same versions
        db.get(Comic, twin_id).year = 2021
        db.commit()
        assert replace.replacement_index(db, dump_cache.state_key()) is not one  # a comic changed: read again


# --- the collected job is queued only when it has something to do --------------------------------------------

def test_collected_is_queued_by_the_query_the_job_runs(libs, monkeypatch):  # noqa: F811
    from app.models import Comic, Library

    with session_scope() as db:
        off = Library(name="Off 045", path=str(libs / "Off045"), kind="comic", enabled=False)
        db.add(off)
        db.flush()
        made = {}
        for tag, fmt, lib in (("issue", "issue", None), ("off", "tpb", off), ("locked", "tpb", None),
                              ("txt", "tpb", None), ("todo", "tpb", None)):
            c = import_file(db, make_cbz(libs / "Comics" / "Coll 045" / f"Coll Saga 045 {tag}.cbz"))
            c.format, c.collected_status = fmt, "pending"
            if lib is not None:
                c.library_id = lib.id
            made[tag] = c
        made["locked"].locked_fields_json = json.dumps(["collected"])
        made["txt"].collected_source = "txt"
        db.commit()
        ids = {tag: c.id for tag, c in made.items()}
        found = set(db.scalars(jobs.collected_query().with_only_columns(Comic.id)))
        assert ids["todo"] in found
        assert not found & {ids["issue"], ids["off"], ids["locked"], ids["txt"]}
        made["todo"].collected_status = "done"
        db.commit()
        queued: list[str] = []
        monkeypatch.setattr(jobs, "enqueue", lambda job_type, *a, **kw: queued.append(job_type))
        jobs._follow_up(db, changed=False)
        # queued exactly when the job would find something (other tests' comics may still be waiting)
        assert ("collected" in queued) == bool(db.scalar(jobs.collected_query().with_only_columns(Comic.id).limit(1)))
        for c in made.values():
            c.collected_status = "na"
            c.library_id = made["todo"].library_id
        db.delete(db.get(Library, off.id))  # no switched-off library left behind for later tests
        db.commit()


# --- bsdtar's failure on a RAR is remembered for the file, not per container ----------------------------------

def test_bsdtar_failure_is_remembered_across_containers(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from app.services import archive
    from tests.test_rar_unrar import _container

    monkeypatch.setattr(archive, "BSDTAR", "/usr/bin/bsdtar")
    monkeypatch.setattr(archive, "UNRAR", "/usr/bin/unrar")
    monkeypatch.setattr(archive, "_BSDTAR_FAILED", archive.OrderedDict())
    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd[0])
        if cmd[0].endswith("bsdtar"):
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"Prefix found")
        return SimpleNamespace(returncode=0, stdout=b"page", stderr=b"")

    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    (tmp_path / "x.cbr").write_bytes(b"rar")
    assert _container(tmp_path).read("001.jpg") == b"page"
    assert calls == ["/usr/bin/bsdtar", "/usr/bin/unrar"]
    assert _container(tmp_path).read("002.jpg") == b"page"  # a new container of the same file: unrar at once
    assert calls[2:] == ["/usr/bin/unrar"]
    import os

    os.utime(tmp_path / "x.cbr", ns=(1, 1))  # the file changed: bsdtar is tried again
    _container(tmp_path).read("003.jpg")
    assert calls[3:] == ["/usr/bin/bsdtar", "/usr/bin/unrar"]


# --- the series list reads the publishers in one query -------------------------------------------------------

def test_series_list_reads_publishers_once(libs):  # noqa: F811
    from app.main import app
    from app.models import Library, Publisher, Series
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        lib_id = db.scalar(select(Library.id).where(Library.name == "Comics"))
        for n in range(6):
            comic = import_file(db, make_cbz(libs / "Comics" / f"Pubhouse 045 {n}" / f"Pubsaga 045 {n}" /
                                             f"Pubsaga 045 {n} 001.cbz"))
            pub = db.scalar(select(Publisher).where(Publisher.name == f"Pubhouse 045 {n}"))
            if pub is None:  # the scanner may have made it from the folder
                pub = Publisher(name=f"Pubhouse 045 {n}")
                db.add(pub)
                db.flush()
            db.get(Series, comic.series_id).publisher_id = pub.id
    admin = _client(app, "series-admin-045", admin=True)
    try:
        from sqlalchemy import event

        from app.db import get_engine

        seen: list[str] = []
        note = lambda conn, cur, statement, *a: foreground() and seen.append(statement)  # noqa: E731
        event.listen(get_engine(), "before_cursor_execute", note)
        try:
            out = admin.get(f"/api/series?library_id={lib_id}", headers=H).json()
        finally:
            event.remove(get_engine(), "before_cursor_execute", note)
        names = {s["name"]: s["publisher"] for s in out if s["name"].startswith("Pubsaga 045")}
        assert names == {f"Pubsaga 045 {n}": f"Pubhouse 045 {n}" for n in range(6)}
        assert sum(1 for s in seen if "FROM publishers" in s) == 1, [s for s in seen if "FROM publishers" in s]
    finally:
        admin.__exit__(None, None, None)


# --- the publisher AI gets the library's names and its answers are mapped onto them --------------------------

def test_dump_publisher_answers_use_the_librarys_names(libs, monkeypatch):  # noqa: F811
    from app import settings_store
    from app.models import Comic
    from app.services import ai, dump_publishers, publishers

    with session_scope() as db:
        for n, pub in enumerate(("Quillfeather", "Quillfeather", "Vizzle", "Moonleaf Comics")):
            c = import_file(db, make_cbz(libs / "Comics" / "Pubmap 045" / f"Pubmap Saga 045 {n:03d}.cbz"))
            c.publisher_name = pub
        settings_store.set_setting(db, publishers.ALIASES, {"bigmarvelous": "Moonleaf Comics"})
        db.commit()
        known = publishers.known_publishers(db)
        assert known.index("Quillfeather") < known.index("Vizzle")  # most used first
        data = {"frames": [{"id": 0, "publisher": "Quillfeather Publishing"}, {"id": 1, "publisher": "Vizzle Media"},
                           {"id": 2, "publisher": "moonleaf comics"}, {"id": 3, "publisher": "Big Marvelous"},
                           {"id": 4, "publisher": "Zq Prasa 045"}, {"id": 5, "publisher": None}]}
        out = dump_publishers.clean(db, data, set(range(6)), known)
        assert out == {0: "Quillfeather", 1: "Vizzle", 2: "Moonleaf Comics", 3: "Moonleaf Comics",
                       4: "Zq Prasa 045", 5: None}
        settings_store.set_setting(db, publishers.ALIASES, {})
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Pubmap Saga 045%"))):
            c.missing = True
        db.commit()
    seen = {}

    def ask_web(settings, prompt, cover, system, schema, plan):
        seen["prompt"], seen["system"] = prompt, system
        return {"frames": []}

    monkeypatch.setattr(ai, "_ask_web", ask_web)
    dump_publishers.ask({}, [{"id": 0, "series": "X"}], ["Quillfeather", "Vizzle"])
    payload = json.loads(seen["prompt"].split("\n\n", 1)[1])
    assert payload["known_publishers"] == ["Quillfeather", "Vizzle"] and payload["series"][0]["series"] == "X"
    assert "Viz Media" not in seen["system"] and "known_publishers" in seen["system"]


# --- the AI fill's web search runs for year, publisher or summary (or an unsure answer), within its share ----

def test_web_search_trigger_and_job_share(monkeypatch):
    from app.services import ai, web_search

    plan = ai.suggest_web_plan()
    known = {"series": "Saga", "number": "1", "year": 2012, "publisher": "Image", "summary": "x", "confidence": 0.8}
    assert not plan.missing(known | {"title": None, "writer": [], "artist": None})  # no search for these alone
    assert plan.missing(known | {"publisher": None}) and plan.missing(known | {"summary": ""})
    assert plan.missing(known | {"confidence": 0.3})
    merged, filled = plan.merge(known | {"publisher": None, "title": None},
                                {"series": "Saga", "number": "1", "publisher": "Image", "title": "Chapter One"})
    assert set(filled) == {"publisher", "title"}  # once it runs, every empty field may be filled

    used = {"all": 0, "ai_fill": 0}
    monkeypatch.setattr(web_search, "daily_limit", lambda db: 100)
    monkeypatch.setattr("app.services.ai_usage.web_searches_since",
                        lambda db, since, job=None: used.get(job or "all", 0))
    with session_scope() as db:
        used.update(all=70, ai_fill=70)
        assert not web_search.budget_left(db, job="ai_fill")  # its 70% is used (0.46: 0.6 -> 0.7)
        assert web_search.budget_left(db, job="dump_publishers")  # the rest stays for the others
        from app.services import ai_usage

        with ai_usage.context(job="ai_fill"):
            assert not web_search.budget_left(db)  # the job comes from the AI-usage context
        used.update(all=100)
        assert not web_search.budget_left(db, job="dump_publishers")  # the whole budget is used


# --- step 2 of an unsure answer counts only when it names the same book ---------------------------------------

def test_web_merge_keeps_step_one_when_step_two_names_another_book():
    from app.services import ai

    plan = ai.suggest_web_plan()
    unsure = {"series": "Saga", "number": "1", "publisher": None, "summary": None, "confidence": 0.2}
    other, filled = plan.merge(unsure, {"series": "Saga", "number": "2", "publisher": "Image", "summary": "y",
                                        "confidence": 0.9})
    assert filled == [] and other["confidence"] == 0.2 and other["publisher"] is None
    other, filled = plan.merge(unsure, {"series": "Another", "number": "1", "publisher": "Image", "confidence": 0.9})
    assert filled == [] and other["confidence"] == 0.2
    same, filled = plan.merge(unsure, {"series": "saga", "number": "01", "publisher": "Image", "summary": "y",
                                       "confidence": 0.9})
    assert {"publisher", "summary"} <= set(filled) and same["confidence"] == 0.9
    nameless, filled = plan.merge(unsure, {"publisher": "Image", "confidence": 0.9})
    assert filled == [] and nameless["confidence"] == 0.2  # unsure, and step 2 named no book: not taken


# --- a null publisher given without a web search is asked once more when a search is possible -----------------

def test_null_publisher_without_search_is_asked_again_once(libs, monkeypatch):  # noqa: F811
    from app.models import DumpPublisherAnswer
    from app.services import dump_publishers, web_search
    from tests.test_v0_43_dump_publishers import _frame, _run, asked

    calls = []
    from app import settings_store
    from app.services import ai
    from tests.test_v0_43_dump_publishers import MOCK

    def send(settings, prompt, cover, system=None, schema=None):
        entries = json.loads(prompt.split("\n\n", 1)[1])["series"]
        calls.append(entries)
        return {"frames": [{"id": e["id"], "publisher": None} for e in entries]}

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
        settings_store.set_setting(db, "auto_ai_fill", True)
        # 0.46: the Dump publishers' own share (5%) of a day's budget other tests may have lowered
        settings_store.set_setting(db, "web_search_daily", 1000)
    try:
        _frame(libs, "Pubweb045 Saga")
        _run()
        assert asked(calls, "Pubweb045 Saga")
        with session_scope() as db:
            row = db.scalar(select(DumpPublisherAnswer).where(DumpPublisherAnswer.series == "Pubweb045 Saga"))
            assert row.publisher is None and row.unsure_reason == dump_publishers.NO_WEB
        calls.clear()
        _run()  # still no search possible: not asked again
        assert not asked(calls, "Pubweb045 Saga")
        searched = []
        monkeypatch.setattr(web_search, "allowed", lambda settings: True)
        monkeypatch.setattr(web_search, "budget_left", lambda db=None, job=None: True)
        monkeypatch.setattr(web_search, "ask", lambda *a, **kw: searched.append(1) or ({"frames": []}, []))
        _run()  # a search is possible now: asked once more, with the search
        assert asked(calls, "Pubweb045 Saga") and searched
        with session_scope() as db:
            row = db.scalar(select(DumpPublisherAnswer).where(DumpPublisherAnswer.series == "Pubweb045 Saga"))
            assert row.publisher is None and row.unsure_reason is None  # searched: final
        calls.clear()
        _run()
        assert not asked(calls, "Pubweb045 Saga")
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "ai_providers", [])


# --- an unreachable last AI provider stops the fill at once, fails no comic, and pauses the automatic fill -----

def test_ai_fill_stops_at_once_when_the_provider_is_down(libs, monkeypatch):  # noqa: F811
    from app.models import Comic
    from app.services import ai_fill
    from app.services.ai import ProviderUnavailable
    from tests.test_ai_fill import Ctx

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    asked = []

    def down(settings, comic):
        asked.append(comic.id)
        raise ProviderUnavailable("Cannot reach http://127.0.0.1:1234/v1")

    monkeypatch.setattr("app.services.ai.suggest", down)
    with session_scope() as db:
        for n in range(3):
            c = import_file(db, make_cbz(libs / "Comics" / "AiDown 045" / f"Down Saga 045 00{n}.cbz"))
            c.meta_status = "pending"
        db.commit()
    ctx = Ctx()
    msg = jobs.HANDLERS["ai_fill"](ctx, {})
    assert msg.startswith("Stopped: local is unavailable") and len(asked) == 1
    assert not getattr(ctx, "failed", [])  # no comic failed
    with session_scope() as db:
        assert db.scalar(select(func_count(Comic.id)).where(Comic.file_name.like("Down Saga 045%"),
                                                            Comic.meta_status == "pending")) == 3
    assert ai_fill.backing_off()
    queued: list[str] = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, *a, **kw: queued.append(job_type))
    with session_scope() as db:
        from app import settings_store

        settings_store.set_setting(db, "auto_ai_fill", True)
        jobs._follow_up(db, changed=False)
        settings_store.set_setting(db, "auto_ai_fill", False)
    assert "ai_fill" not in queued  # the automatic fill waits
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Down Saga 045%"))):
            c.meta_status = "done"


def func_count(col):
    from sqlalchemy import func

    return func.count(col)


# --- a web search's pages go only to the publisher answer that cites them -------------------------------------

def test_publisher_sources_per_entry():
    from app.services import dump_publishers
    from app.services.web_search import ListPlan

    found = [{"url": "https://example.org/a", "title": "A"}, {"url": "https://example.org/b", "title": "B"}]
    data = {"frames": [{"id": 0, "publisher": "P", "source_url": "https://example.org/b"},
                       {"id": 1, "publisher": "Q", "source_url": "https://made.up/page"},
                       {"id": 2, "publisher": "R", "source_url": None}]}
    assert dump_publishers.entry_sources(data, 0, found) == [found[1]]
    assert dump_publishers.entry_sources(data, 1, found) == []  # a page the search did not return: none
    assert dump_publishers.entry_sources(data, 2, found) == []
    assert "source_url" in dump_publishers.schema()["properties"]["frames"]["items"]["properties"]
    # step 2's source_url travels with the entry it fills
    merged, filled = ListPlan("frames", "publisher", ("source_url",)).merge(
        {"frames": [{"id": 0, "publisher": None, "source_url": None}]},
        {"frames": [{"id": 0, "publisher": "P", "source_url": "https://example.org/a"}]})
    assert filled == ["0"] and merged["frames"][0]["source_url"] == "https://example.org/a"


# --- the schema is sent once; the web answer may be long -------------------------------------------------------

def _fake_post(bodies, replies):
    import copy

    import httpx

    def post(url, json=None, headers=None, timeout=None):
        bodies.append(copy.deepcopy(json))
        status, payload = replies.pop(0)
        return httpx.Response(status, json=payload, request=httpx.Request("POST", url))

    return post


def test_schema_once_and_long_web_answers(monkeypatch):
    from app.services import ai, web_search

    settings = {"ai_provider": "local", "ai_model": "m", "ai_base_url": "http://127.0.0.1:9/v1"}
    ok = {"choices": [{"message": {"content": '{"series": "X"}'}}]}
    bodies: list[dict] = []
    monkeypatch.setattr(ai.httpx, "post", _fake_post(bodies, [(200, ok)]))
    ai._openai_compatible(settings, "p", None, local=True, system="sys", schema={"type": "object"})
    assert bodies[0]["messages"][0]["content"] == "sys"  # not the schema again
    assert bodies[0]["response_format"]["json_schema"]["schema"] == {"type": "object"}
    bodies.clear()  # a server without json_schema: plain JSON mode, the schema in the system text
    monkeypatch.setattr(ai.httpx, "post", _fake_post(bodies, [
        (400, {"error": {"message": "response_format json_schema is not supported"}}), (200, ok)]))
    ai._openai_compatible(settings, "p", None, local=True, system="sys", schema={"type": "object"})
    assert bodies[1]["response_format"] == {"type": "json_object"}
    assert bodies[1]["messages"][0]["content"].startswith("sys\nJSON schema:\n")

    bodies.clear()
    monkeypatch.setattr(web_search.httpx, "post", _fake_post(bodies, [(200, {"output": [], "usage": {}})]))
    monkeypatch.setattr("app.services.ai_usage.record", lambda *a, **kw: None)
    web_search._openai({"ai_provider": "openai", "ai_model": "m", "ai_api_key": "k"}, "p", None, None)
    assert bodies[0]["max_output_tokens"] == 16000


# --- the optional reasoning effort is sent only when set ------------------------------------------------------

def test_reasoning_effort_is_sent_only_when_set(monkeypatch):
    from app import settings_store
    from app.services import ai, web_search

    with session_scope() as db:
        before = settings_store.get_setting(db, "ai_providers")
        settings_store.save_ai_providers(db, [
            {"id": "think045", "kind": "openai", "model": "m", "api_key": "k", "reasoning_effort": "high"},
            {"id": "plain045", "kind": "local", "model": "m", "base_url": "http://127.0.0.1:9/v1"},
            {"id": "odd045", "kind": "local", "model": "m", "reasoning_effort": "extreme"},
            {"id": "claude045", "kind": "anthropic", "reasoning_effort": "low"}])
        public = {p["id"]: p["reasoning_effort"] for p in settings_store.public_ai_providers(db)}
        assert public == {"think045": "high", "plain045": "", "odd045": "", "claude045": ""}
        think = settings_store.provider_settings(db, "think045")
        plain = settings_store.provider_settings(db, "plain045")
        settings_store.set_setting(db, "ai_providers", before)
    assert think["_reasoning_effort"] == "high" and plain["_reasoning_effort"] is None
    ok = {"choices": [{"message": {"content": "{}"}}]}
    bodies: list[dict] = []
    monkeypatch.setattr(ai.httpx, "post", _fake_post(bodies, [(200, ok), (200, ok)]))
    ai._openai_compatible(think, "p", None, local=False)
    ai._openai_compatible(plain, "p", None, local=True)
    assert bodies[0]["reasoning_effort"] == "high" and "reasoning_effort" not in bodies[1]
    bodies.clear()
    monkeypatch.setattr(web_search.httpx, "post", _fake_post(bodies, [(200, {"output": []}), (200, {"output": []})]))
    web_search._openai(think, "p", None, None)
    web_search._openai(think | {"_reasoning_effort": None}, "p", None, None)
    assert bodies[0]["reasoning"] == {"effort": "high"} and "reasoning" not in bodies[1]


# --- the AI search's publisher maps onto the library's publisher by aliases and folded names ------------------

def test_ai_search_publisher_maps_like_the_library():
    from app import settings_store
    from app.models import Publisher
    from app.services import ai_search, publishers

    with session_scope() as db:
        pub = db.scalar(select(Publisher).where(Publisher.name == "Searchy045 Comics"))
        if pub is None:
            pub = Publisher(name="Searchy045 Comics")
            db.add(pub)
            db.flush()
        settings_store.set_setting(db, publishers.ALIASES, {"bigsearch045": "Searchy045 Comics"})
        for asked in ("Searchy045", "searchy045 comics", "Big Search 045"):
            out = ai_search.clean(db, {"series": "Batman", "publisher": asked}, "batman")
            assert out.get("publisher_id") == pub.id and out["publisher"] == "Searchy045 Comics", asked
        assert "publisher_id" not in ai_search.clean(db, {"series": "Batman", "publisher": "Nobody 045"}, "batman")
        settings_store.set_setting(db, publishers.ALIASES, {})


# --- web searches are priced; failed and unreadable web answers are counted with their usage -----------------

def test_web_search_costs_and_failed_calls_are_counted(monkeypatch):
    from app import settings_store
    from app.models import AiUsage
    from app.services import ai_prices, ai_usage, web_search
    from app.services.ai import AIError

    assert ai_usage.cost({"input_tokens": 1_000_000, "output_tokens": 0}, {"input": 2, "output": 8,
                                                                         "per_search": 0.01}, 3) == 2.03
    assert ai_usage.cost({"input_tokens": None, "output_tokens": None}, {"input": 2, "per_search": 0.01}, 2) == 0.02
    with session_scope() as db:
        before = settings_store.get_setting(db, "ai_prices")
        ai_prices.set_manual(db, "web045", {"currency": "USD", "input": 1, "output": 2, "per_search": 0.025})
        assert ai_prices.price_for(db, "web045", "openai")["per_search"] == 0.025
    settings = {"ai_provider": "openai", "ai_model": "m", "ai_api_key": "k", "_provider_id": "web045"}
    usage = {"input_tokens": 1000, "output_tokens": 10}

    def rows():
        with session_scope() as db:
            return [(r.ok, r.input_tokens, r.web_searches, r.cost) for r in
                    db.scalars(select(AiUsage).where(AiUsage.provider_id == "web045").order_by(AiUsage.id))]

    searched = {"output": [{"type": "web_search_call", "action": {"sources": []}},
                           {"type": "message", "content": [{"type": "output_text", "text": "not json"}]}],
                "usage": usage}
    monkeypatch.setattr(web_search.httpx, "post", _fake_post([], [(200, searched)]))
    with pytest.raises(AIError):
        web_search.ask(settings, "p", None, None)  # the answer cannot be read: counted as failed
    monkeypatch.setattr(web_search.httpx, "post", _fake_post([], [(500, {"error": "boom", "usage": usage})]))
    with pytest.raises(AIError):
        web_search.call(settings, "p", None, None)  # failed after the server reported usage: counted with it
    got = rows()
    assert got[0][:3] == (False, 1000, 1) and abs(got[0][3] - (1000 * 1 + 10 * 2) / 1e6 - 0.025) < 1e-9
    assert got[1][:2] == (False, 1000)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_prices", before)
        for r in db.scalars(select(AiUsage).where(AiUsage.provider_id == "web045")):
            db.delete(r)
