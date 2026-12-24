"""The disk of the trash folder is away: nothing in the trash is forgotten, its files are still known when the disk is
back. Made-up names only."""

import os
import shutil
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import jobs, settings_store
from app.api import manage
from app.db import session_scope
from app.models import Comic, TrashItem, User, utcnow
from app.services import trash
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_45_file_races import _shelf_comic


@pytest.fixture
def trashed(libs, tmp_path):  # noqa: F811
    """(the disk of the trash folder, the id of an item 31 days in it); the retention is 30 days."""
    disk = tmp_path / "disk"
    (disk / "Bin").mkdir(parents=True)
    with session_scope() as db:
        before = {k: settings_store.get_setting(db, k) for k in ("trash_path", "trash_retention_days")}
        settings_store.set_setting(db, "trash_path", str(disk / "Bin"))
        settings_store.set_setting(db, "trash_retention_days", 30)
    comic_id = _shelf_comic(libs, "Grey Gull", f"Grey Gull {len(os.listdir(tmp_path.parent)):03}.cbz")
    with session_scope() as db:
        item = trash.move_to_trash(db, db.get(Comic, comic_id), commit=True)
        item.trashed_at = utcnow() - timedelta(days=31)
        item_id = item.id
    yield disk, item_id
    with session_scope() as db:
        for key, value in before.items():
            settings_store.set_setting(db, key, value)
        for item in db.scalars(select(TrashItem).where(TrashItem.id == item_id)):
            db.delete(item)


def _there(item_id: int) -> bool:
    with session_scope() as db:
        return db.get(TrashItem, item_id) is not None


def test_the_retention_waits_for_the_disk(trashed):
    disk, item_id = trashed
    away = disk.with_name("away")
    disk.rename(away)
    disk.mkdir()  # the folder the disk is mounted on
    (disk / "Bin").mkdir()  # and the trash folder the start of the app makes there
    assert jobs._trash_purge(None, {}) == "Not run: The trash folder is not there (is its disk connected?)"
    assert _there(item_id)
    shutil.rmtree(disk)
    away.rename(disk)
    assert jobs._trash_purge(None, {}).startswith("Deleted 1 file(s)")
    assert not _there(item_id) and not list(disk.rglob("*.cbz"))


def test_delete_forever_and_empty_trash_say_that_the_folder_is_gone(trashed):
    disk, item_id = trashed
    away = disk.with_name("away")
    disk.rename(away)
    with session_scope() as db:
        user = db.scalar(select(User))
        for call in (lambda: manage.delete_trash(item_id, db=db, user=user), lambda: manage.empty_trash(db=db, user=user)):
            with pytest.raises(HTTPException) as err:
                call()
            assert (err.value.status_code, err.value.detail) == (409, trash.AWAY)
    assert _there(item_id)
    away.rename(disk)


def test_a_trash_emptied_by_hand_can_still_be_forgotten(trashed):
    disk, item_id = trashed
    shutil.rmtree(disk / "Bin")
    (disk / "Bin").mkdir()
    with session_scope() as db:
        assert trash.purge_expired(db) == (0, 0)  # it may be a disk that is away
        assert trash.empty(db)[0] >= 1  # the user says it is not (other tests may have left items of theirs)
    assert not _there(item_id)


def test_a_file_deleted_from_a_trash_that_is_there_expires(trashed):
    disk, item_id = trashed
    next(disk.rglob("*.cbz")).unlink()
    (disk / "Bin" / "kept.txt").write_text("x", encoding="utf-8")
    with session_scope() as db:
        assert trash.purge_expired(db) == (1, 0)
    assert not _there(item_id)


def test_an_item_of_a_former_trash_folder_is_asked_about_there(trashed):
    disk, item_id = trashed
    (disk / "New bin").mkdir()
    (disk / "New bin" / "x.txt").write_text("x", encoding="utf-8")
    with session_scope() as db:
        settings_store.set_setting(db, "trash_path", str(disk / "New bin"))
    (disk / "Bin").rename(disk / "elsewhere")
    with session_scope() as db:
        assert trash.purge_expired(db) == (0, 0)
    (disk / "elsewhere").rename(disk / "Bin")
    with session_scope() as db:
        assert trash.purge_expired(db)[0] == 1
