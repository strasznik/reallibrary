"""What happens to the user's files when a step after a move fails: the disk and the database must agree again, a
committed move is never undone, and a file that cannot go back is kept where the user finds it. Made-up names only."""

import errno
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic
from app.services import book_files, organizer
from tests.test_file_safety_0_26 import H, _admin, _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _boom(*_a, **_kw):
    raise RuntimeError("database is locked")


def _comics(libs, *names: str) -> list[int]:  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        return [import_file(db, _pdf(libs / "Comics" / name / f"{name} 001.pdf")).id for name in names]


def _paths(ids: list[int]) -> list[Path]:
    with session_scope() as db:
        return [Path(p) for p in db.scalars(select(Comic.path).where(Comic.id.in_(ids)).order_by(Comic.id))]


# --- a committed move stays ---------------------------------------------------------------------------------------

def test_an_edit_that_moved_the_file_keeps_it_when_a_follow_up_fails(libs, monkeypatch):  # noqa: F811
    ids = _comics(libs, "Undoheron")
    client = _admin()
    try:
        monkeypatch.setattr(jobs, "queue_comicinfo", _boom)
        with pytest.raises(RuntimeError):
            client.patch(f"/api/comics/{ids[0]}", json={"format": "book"}, headers=H)
    finally:
        client.__exit__(None, None, None)
    [path] = _paths(ids)
    assert path.is_relative_to(libs / "Books") and path.is_file()


def test_a_bulk_edit_that_moved_files_keeps_them_when_a_follow_up_fails(libs, monkeypatch):  # noqa: F811
    ids = _comics(libs, "Undoibis", "Undokite", "Undolark")
    client = _admin()
    try:
        with monkeypatch.context() as mp:
            mp.setattr(jobs, "link_book_authors", _boom)
            with pytest.raises(RuntimeError):
                client.post("/api/comics/bulk", json={"comic_ids": ids, "format": "book"}, headers=H)
        paths = _paths(ids)
        assert all(p.is_relative_to(libs / "Books") and p.is_file() for p in paths)
        more = _comics(libs, "Undomerle", "Undonene")
        res = client.post("/api/comics/bulk", json={"comic_ids": more, "format": "book"}, headers=H)
        assert res.status_code == 200 and res.json()["moved_to_books"] == 2  # still says how many moved
    finally:
        client.__exit__(None, None, None)


def test_a_bulk_edit_whose_commit_fails_still_moves_the_files_back(libs, monkeypatch):  # noqa: F811
    from app.api import comics as api

    ids = _comics(libs, "Undoowl", "Undopipit")
    before = _paths(ids)
    client = _admin()
    try:
        monkeypatch.setattr(api, "save_sidecar", _boom)  # after the moves, before the commit
        with pytest.raises(RuntimeError):
            client.post("/api/comics/bulk", json={"comic_ids": ids, "format": "book"}, headers=H)
    finally:
        client.__exit__(None, None, None)
    assert _paths(ids) == before and all(p.is_file() for p in before)


# --- a book moved to Books, whatever fails afterwards ----------------------------------------------------------------

def test_a_book_goes_back_when_linking_its_files_fails(libs, monkeypatch):  # noqa: F811
    ids = _comics(libs, "Undoquail")
    [before] = _paths(ids)
    monkeypatch.setattr(book_files, "regroup", _boom)
    with session_scope() as db:
        with pytest.raises(RuntimeError):
            organizer.move_book_to_books(db, db.get(Comic, ids[0]))
        db.rollback()
    assert _paths(ids) == [before] and before.is_file()
    assert not list((libs / "Books").rglob("Undoquail*.pdf"))


# --- a publisher merge and a tidy-up, file by file ---------------------------------------------------------------------

def _published(libs, publisher: str, *names: str, folder: str | None = None) -> list[int]:  # noqa: F811
    from app.services.library import assign_series, save_sidecar

    ids = []
    with session_scope() as db:
        for name in names:
            c = import_file(db, make_cbz(libs / "Comics" / (folder or publisher) / name / f"{name} 001.cbz"))
            c.publisher_name = publisher
            assign_series(db, c, c.library)
            db.flush()
            save_sidecar(db, c)
            ids.append(c.id)
    return ids


def test_a_publisher_merge_goes_on_past_a_file_that_cannot_move(libs, monkeypatch):  # noqa: F811
    from app.models import Publisher
    from app.services import safe_move
    from tests.test_publishers_merge import Ctx

    ids = _published(libs, "Undopress Old", "Undoalpha", "Undobeta", "Undogamma")
    before, real = _paths(ids), safe_move.move_file

    def refused(src, dest, **kw):
        if Path(src) == before[1]:
            raise PermissionError(errno.EACCES, "Permission denied", str(src))
        return real(src, dest, **kw)

    monkeypatch.setattr(safe_move, "move_file", refused)
    message = jobs.HANDLERS["merge_publishers"](Ctx(), {"target": "Undopress", "sources": ["Undopress Old"]})
    assert "3 comics" in message and "2 files moved" in message and message.endswith(", 1 failed")
    after = _paths(ids)
    assert after[1] == before[1] and all(p.is_file() for p in after)
    assert [p.is_relative_to(libs / "Comics" / "Undopress") for p in after] == [True, False, True]
    with session_scope() as db:
        assert {db.get(Comic, i).publisher_name for i in ids} == {"Undopress"}
        assert db.scalar(select(Publisher).where(Publisher.name == "Undopress Old")) is None  # the merge is finished


def test_a_publisher_merge_whose_sidecar_fails_leaves_disk_and_database_alike(libs, monkeypatch):  # noqa: F811
    from app.services import library, publishers

    ids = _published(libs, "Undohouse Old", "Undodelta", "Undoeta")
    monkeypatch.setattr(library, "save_sidecar", _boom)
    with session_scope() as db:
        with pytest.raises(RuntimeError):
            publishers.merge(db, "Undohouse", ["Undohouse Old"])
        db.rollback()
    assert all(p.is_file() for p in _paths(ids))


def test_a_tidy_up_moves_the_file_back_when_recording_it_fails(libs, monkeypatch):  # noqa: F811
    from app import iostats
    from app.services import reorganize

    [comic_id] = _published(libs, "Undotidy", "Undotheta", folder="Unknown Publisher")
    [before] = _paths([comic_id])
    with session_scope() as db:
        lib_id = db.get(Comic, comic_id).library_id
        assert comic_id in [item["comic_id"] for item in reorganize.plan(db, lib_id)]
    monkeypatch.setattr(iostats, "record", _boom)  # right after the file moved
    with session_scope() as db:
        assert reorganize.apply(db, lib_id)["failed"] >= 1
    assert _paths([comic_id]) == [before] and before.is_file()
