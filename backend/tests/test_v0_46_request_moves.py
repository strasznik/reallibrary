"""0.46: FILES_LOCK kept jobs apart from each other, but requests that move a file did not take it: a
restore from the trash (also a variant cover's), "Restore original name", the editor's library move and "Move to
Books" (single and bulk), "Fix books outside Books". With a job moving files (a tidy-up holding FILES_LOCK in a real
thread) they now answer 409 and move nothing; once it is done they work as before."""

from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import locks
from app.api import admin as admin_api
from app.api import comics as comics_api
from app.api import manage as manage_api
from app.db import session_scope
from app.models import Comic, Library, TrashItem, User
from app.services import trash
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_45_file_races import _shelf_comic, _TidyUp


def _409(call) -> None:
    with pytest.raises(HTTPException) as err:
        call()
    assert err.value.status_code == 409 and err.value.detail == locks.FILES_MOVING


def test_request_moves_wait_for_a_job_moving_files(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(locks, "FILES_REQUEST_WAIT", 0.1)
    busy = _shelf_comic(libs, "Reqmove Shelf", "Reqmove Tidy 001.cbz", series_name="Reqmove Tidy",
                        publisher_name="Reqmove Press")
    renamed = _shelf_comic(libs, "Reqmove Other", "Reqmove Name (2).cbz", original_name="Reqmove Name.cbz")
    trashed = _shelf_comic(libs, "Reqmove Other", "Reqmove Trashed 001.cbz")
    with session_scope() as db:
        user = db.scalar(select(User))
        comic = db.get(Comic, trashed)
        item = trash.move_to_trash(db, comic, commit=True)
        item_id, in_trash = item.id, Path(item.trash_path)
        lib_id = db.scalar(select(Library.id).where(Library.name == "Comics"))
        renamed_path = Path(db.get(Comic, renamed).path)
    tidy = _TidyUp(busy, monkeypatch)
    tidy.start()
    try:
        assert tidy.moved.wait(10)  # the tidy-up holds FILES_LOCK (and DUMP_LOCK) between its move and commit
        with session_scope() as db:
            _409(lambda: manage_api.restore_trash(item_id, db=db, user=user))
            _409(lambda: comics_api.restore_name(renamed, db=db, user=user))
            _409(lambda: comics_api.edit_comic(renamed, comics_api.ComicEdit(library_id=lib_id), db=db, user=user))
            _409(lambda: comics_api.edit_comic(renamed, comics_api.ComicEdit(format="book"), db=db, user=user))
            _409(lambda: comics_api.bulk_edit(comics_api.BulkEdit(comic_ids=[renamed], format="book"), db=db,
                                              user=user))
            _409(lambda: admin_api.move_books_outside(admin_api.BooksMove(comic_ids=[renamed]), db=db, user=user))
        assert in_trash.exists() and renamed_path.exists()  # nothing moved
        with session_scope() as db:
            assert db.get(TrashItem, item_id) is not None and db.get(Comic, trashed).trashed
    finally:
        tidy.go.set()
        tidy.join(10)
    assert tidy.error is None
    with session_scope() as db:  # the job is done: the same requests go through
        out = manage_api.restore_trash(item_id, db=db, user=user)
        assert out["ok"] and Path(out["path"]).exists() and not in_trash.exists()
        comics_api.restore_name(renamed, db=db, user=user)
        assert db.get(Comic, renamed).file_name == "Reqmove Name.cbz"


def test_the_same_thread_holding_files_lock_is_not_refused(libs):  # noqa: F811
    """FILES_LOCK is re-entrant: a job that holds it (a trash job's restore of its own) is never refused."""
    with locks.FILES_LOCK:
        with locks.files_for_request(wait=0):
            pass
