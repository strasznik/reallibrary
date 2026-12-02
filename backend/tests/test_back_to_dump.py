""""Back to the Dump" (services/back_to_dump.py, POST /api/comics/back-to-dump, the job ``back_to_dump``): a library
item goes back to the Dump's hint folder of its kind with its row id (progress, notes, locks kept), leaves its series
(an emptied series goes as after a trash), loses its old proposal and is analysed again; a book moves with every
format, quality version and attachment and comes back as one Dump frame; refusals for in-place libraries, missing
files, the trash, a library move and a job that still lists the item. Made-up names only."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select, update

from app import jobs
from app.db import session_scope
from app.models import (
    ROLE_ATTACHMENT,
    ROLE_FORMAT,
    Comic,
    DuplicateGroup,
    Job,
    Library,
    OrganizeItem,
    ReadProgress,
    Series,
    User,
)
from app.services import back_to_dump, book_files, dump_books, dump_cache, library_move, organizer, retry
from app.services.library import lock, locked_fields
from tests.test_dump_book_frames import _epub, _groups, _pdf, _zip
from tests.test_duplicates_bulk import H, _client
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _clean(libs):  # noqa: F811
    dump_books.forget()
    dump_cache.invalidate("test")
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.status == "pending").values(status="resolved"))
        for c in db.scalars(select(Comic).where(Comic.file_name.ilike("%zq7%"))):
            c.missing = True  # out of the shared libraries' lists and other modules' passes
        for job in db.scalars(select(Job).where(Job.status == "queued",
                                                Job.type.in_(("dump_analyze", "back_to_dump", "write_comicinfo")))):
            job.status = "done"  # the jobs these tests queue never run in another test
        # the in-place library of test_refusals: never seen by another test file
        for lib in db.scalars(select(Library).where(Library.name == "Zq7 In place")):
            for c in db.scalars(select(Comic).where(Comic.library_id == lib.id)):
                db.delete(c)
            db.delete(lib)
    from app.services import write_guard

    write_guard.invalidate()
    dump_cache.invalidate("test")


@pytest.fixture
def admin():
    from app.main import app

    client = _client(app, "backdump-admin", admin=True)
    yield client
    client.__exit__(None, None, None)


def _queue(client, ids, status=202):
    res = client.post("/api/comics/back-to-dump", json={"comic_ids": ids}, headers=H)
    assert res.status_code == status, res.text
    return res.json()


def _run(job_id: int) -> Job:
    jobs._run(job_id)
    with session_scope() as db:
        job = db.get(Job, job_id)
        db.expunge(job)
        return job


def _analysis_for(ids) -> Job:
    with session_scope() as db:
        job = db.scalar(select(Job).where(Job.type == "dump_analyze", Job.status == "queued").order_by(Job.id.desc()))
        assert job is not None and set(json.loads(job.params_json)["comic_ids"]) >= set(ids)
        db.expunge(job)
        return job


def test_registered_as_a_file_job_of_the_fast_lane():
    assert "back_to_dump" in jobs.FILE_CHANGING and "back_to_dump" not in jobs.AUTO_RESUME
    assert "back_to_dump" in jobs.FAST_LANE and "back_to_dump" in jobs.FILES_EXCLUSIVE
    assert "back_to_dump" in jobs.DUMP_EXCLUSIVE and "back_to_dump" in jobs.OWNER_JOBS
    assert "back_to_dump" in jobs.JOB_LABELS


def test_round_trip_keeps_the_row_its_progress_and_locks(libs, admin):  # noqa: F811
    folder = libs / "Comics" / "Zq7 Press" / "Zq7 Wrong Run (2021)"
    path = make_cbz(folder / "Zq7 Lantern Omnibus v01 (1974).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        comic.series_name = "Zq7 Lantern"
        lock(comic, "series_name")
        organizer.assign_series(db, comic, comic.library)
        user = db.scalar(select(User).where(User.username == "backdump-admin"))
        db.add(ReadProgress(user_id=user.id, comic_id=comic.id, page=2, completed=False))
        db.add(OrganizeItem(comic_id=comic.id, status="applied", series="Zq7 Lantern", run_year=2021,
                            edited_json=json.dumps(["run_year", "series"])))  # the accept that filed it wrongly
        db.flush()
        cid, series_id = comic.id, comic.series_id
        assert series_id is not None
    note = admin.put(f"/api/own/comic/{cid}/note", json={"text": "zq7 my note", "base": ""}, headers=H)
    assert note.status_code == 200, note.text

    out = _queue(admin, [cid])
    assert out["queued"] == 1 and out["skipped"] == []
    with session_scope() as db:
        assert db.get(Job, out["job_id"]).priority == jobs.TIER_FILES
    job = _run(out["job_id"])
    assert job.status == "done" and job.message.startswith("Back in the Dump: 1 item(s), 1 file(s)"), job.message
    dest = libs / "Dump" / "Comics" / path.name
    assert dest.is_file() and not path.exists()
    assert not folder.exists() or any(folder.iterdir())  # emptied folders pruned; the notes folder stays
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.library.is_dump and Path(comic.path) == dest and comic.series_id is None
        assert db.get(Series, series_id) is None  # an emptied series goes, as after a trash
        assert db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid)) is None  # the old proposal
        assert "series_name" in locked_fields(comic)  # the user's own values stay
        assert db.scalar(select(ReadProgress).where(ReadProgress.comic_id == cid)).page == 2
    analysis = _analysis_for([cid])
    jobs._run(analysis.id)
    with session_scope() as db:
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
        assert item.status == "proposed" and item.run_year is None and json.loads(item.edited_json) == []
        assert item.series == "Zq7 Lantern" and item.library_id is not None
        assert organizer.library_match(db, db.get(Comic, cid)) is None  # never its own duplicate
        organizer.apply_item(db, item)
        db.commit()
        comic = db.get(Comic, cid)
        assert not comic.library.is_dump and comic.series_id is not None and Path(comic.path).is_file()
        assert db.scalar(select(ReadProgress).where(ReadProgress.comic_id == cid)).page == 2
    assert admin.get(f"/api/own/comic/{cid}").json()["text"] == "zq7 my note"


def test_a_book_goes_with_its_formats_versions_and_attachment_and_comes_back_as_one(libs, admin):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        base = libs / "Books" / "Zq7 Author" / "Zq7 Harbour"
        epub = _epub(base / "Zq7 Harbour.epub", "Zq7 Harbour")
        pdf = _pdf(base / "Zq7 Harbour.pdf", "Zq7 Harbour")
        small = _epub(base / "zq7 harbour small.epub", "Zq7 Harbour")  # a quality version of another name
        extras = _zip(base / "Zq7 Harbour.zip")
        rows = [import_file(db, p) for p in (epub, pdf, small, extras)]
        db.flush()
        book_files.regroup(db, lib, base)
        db.flush()
        book, fmt, version, att = rows
        if version.book_id != book.id:
            book_files.link(db, version, book, ROLE_FORMAT)  # by hand (book_files.LOCK on it)
        for r in rows:
            db.refresh(r)
        assert fmt.book_id == book.id and att.book_id == book.id and att.file_role == ROLE_ATTACHMENT
        assert book_files.LOCK in locked_fields(version)
        ids = [r.id for r in rows]
        db.commit()
    out = _queue(admin, [ids[1]])  # a format picked alone: the whole book goes
    assert out["queued"] == 1
    job = _run(out["job_id"])
    assert job.status == "done" and "4 file(s)" in job.message, job.message
    folder = libs / "Dump" / "Books" / "Zq7 Harbour"
    with session_scope() as db:
        moved = [db.get(Comic, i) for i in ids]
        assert all(c.library.is_dump and Path(c.path).parent == folder and Path(c.path).is_file() for c in moved)
        assert all(c.book_id is None and c.series_id is None for c in moved)
        assert all(book_files.LOCK not in locked_fields(c) for c in moved)
        assert moved[3].file_role == ROLE_ATTACHMENT
    assert not base.exists()
    jobs._run(_analysis_for(ids).id)
    with session_scope() as db:
        for c in [db.get(Comic, i) for i in ids]:  # a second pass: proposed with its siblings there
            organizer.propose(db, c)
        db.commit()
    groups = _groups(ids)
    assert len(set(groups.values())) == 1, groups  # one Dump frame for the whole book
    with session_scope() as db:
        item_ids = [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == i)) for i in ids]
    accept = jobs.enqueue("dump_apply", {"item_ids": item_ids}, dedupe=False)
    jobs._run(accept)
    with session_scope() as db:
        back = [db.get(Comic, i) for i in ids]
        assert all(not c.library.is_dump for c in back)
        mains = {c.id for c in back if c.book_id is None}
        assert mains == {ids[0]}  # one book again, led by the same row (its highlights stay on the book)
        assert all(c.book_id in mains for c in back if c.book_id is not None)


def test_refusals(libs, admin, tmp_path, monkeypatch):  # noqa: F811
    with session_scope() as db:
        trashed = import_file(db, make_cbz(libs / "Comics" / "Zq7 Refuse" / "Zq7 Refuse 001 (2020).cbz"))
        trashed.trashed = True
        missing = import_file(db, make_cbz(libs / "Comics" / "Zq7 Refuse" / "Zq7 Refuse 002 (2020).cbz"))
        Path(missing.path).unlink()
        dumped = import_file(db, make_cbz(libs / "Dump" / "Zq7 Refuse 003 (2020).cbz"))
        busy = import_file(db, make_cbz(libs / "Comics" / "Zq7 Refuse" / "Zq7 Refuse 004 (2020).cbz"))
        place = Library(name="Zq7 In place", path=str(tmp_path / "inplace"), kind="comic", mode="in_place",
                        sort_order=90)
        db.add(place)
        db.flush()
        kept = make_cbz(tmp_path / "inplace" / "Zq7 Kept 001 (2020).cbz")
        in_place = Comic(path=str(kept), library_id=place.id, file_name=kept.name, file_ext=".cbz",
                         series_name="Zq7 Kept")
        db.add(in_place)
        db.flush()
        ids = {"trashed": trashed.id, "missing": missing.id, "dumped": dumped.id, "busy": busy.id,
               "in_place": in_place.id}
        db.add(Job(type="write_comicinfo", status="queued", params_json=json.dumps({"comic_ids": [busy.id]})))
    assert admin.post("/api/comics/back-to-dump", json={"comic_ids": [ids["in_place"]]},
                      headers=H).json()["detail"] == back_to_dump.IN_PLACE
    for key, status, reason in (("trashed", 400, back_to_dump.IN_TRASH), ("missing", 400, back_to_dump.MISSING),
                                ("dumped", 400, back_to_dump.ALREADY), ("busy", 409, back_to_dump.IN_JOB),
                                ("in_place", 400, back_to_dump.IN_PLACE)):
        res = admin.post("/api/comics/back-to-dump", json={"comic_ids": [ids[key]]}, headers=H)
        assert (res.status_code, res.json()["detail"]) == (status, reason), key
    assert admin.post("/api/comics/back-to-dump", json={"comic_ids": [987654321]}, headers=H).status_code == 404
    # a library being moved: read-only
    with session_scope() as db:
        free = import_file(db, make_cbz(libs / "Comics" / "Zq7 Refuse" / "Zq7 Refuse 005 (2020).cbz"))
        free_id, lib_id = free.id, free.library_id
    monkeypatch.setitem(library_move._active, lib_id, "x")
    res = admin.post("/api/comics/back-to-dump", json={"comic_ids": [free_id]}, headers=H)
    assert (res.status_code, res.json()["detail"]) == (409, library_move.LOCKED)
    monkeypatch.delitem(library_move._active, lib_id)
    # several at once (answered from the database): the ones that may go are queued, the others named
    out = _queue(admin, [ids["trashed"], ids["busy"], free_id])
    assert out["queued"] == 1
    assert {(s["comic_id"], s["reason"]) for s in out["skipped"]} == {(ids["trashed"], back_to_dump.IN_TRASH),
                                                                      (ids["busy"], back_to_dump.IN_JOB)}
    # a second click while that job waits: its own queued job names the item
    res = admin.post("/api/comics/back-to-dump", json={"comic_ids": [free_id]}, headers=H)
    assert (res.status_code, res.json()["detail"]) == (409, back_to_dump.IN_JOB)
    # the job checks again: the file vanished meanwhile, nothing moved, the item named
    with session_scope() as db:
        src = Path(db.get(Comic, free_id).path)
    src.rename(src.with_suffix(".gone"))
    job = _run(out["job_id"])
    assert "not moved 1" in job.message and job.status == "done"
    with session_scope() as db:
        assert not db.get(Comic, free_id).library.is_dump
        check = retry.preflight(db, db.get(Job, out["job_id"]))
        assert check["items"] == 0 and check["skipped"][0]["reason"] == back_to_dump.MISSING
    src.with_suffix(".gone").rename(src)
    with session_scope() as db:
        check = retry.preflight(db, db.get(Job, out["job_id"]), only_failed=True)
        assert check["retryable"] and check["params"]["comic_ids"] == [free_id]


def test_guests_cannot(libs):  # noqa: F811
    from app.main import app

    guest = _client(app, "backdump-guest", admin=False)
    try:
        assert guest.post("/api/comics/back-to-dump", json={"comic_ids": [1]}, headers=H).status_code == 403
    finally:
        guest.__exit__(None, None, None)


def test_kind_hint_folders(libs, tmp_path):  # noqa: F811
    dump = Library(name="D", path=str(tmp_path), kind="comic", is_dump=True)
    (tmp_path / "MANGA").mkdir()
    assert back_to_dump.hint_folder(dump, "manga") == tmp_path / "MANGA"  # an existing folder of any case
    assert back_to_dump.hint_folder(dump, "comic") == tmp_path / "Comics"
    assert back_to_dump.hint_folder(dump, "book") == tmp_path / "Books"
    (tmp_path / "Czasopisma").mkdir()
    assert back_to_dump.hint_folder(dump, "magazine") == tmp_path / "Czasopisma"
    from app.services.scanner import DUMP_KIND_FOLDERS

    for kind, (name, aliases) in back_to_dump._hints().items():
        assert DUMP_KIND_FOLDERS[name.lower()] == kind and all(DUMP_KIND_FOLDERS[a] == kind for a in aliases)
