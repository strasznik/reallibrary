"""What happens to the user's files when a step after a move fails: the disk and the database must agree again, a
committed move is never undone, and a file that cannot go back is kept where the user finds it. Made-up names only."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic
from app.services import book_files, organizer
from tests.test_file_safety_0_26 import H, _admin, _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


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
