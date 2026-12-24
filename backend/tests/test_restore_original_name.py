""""Restore original name": the name of a missing file is not free, and a rename the database does not take
goes back. Made-up names only."""

from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import comics as comics_api
from app.db import session_scope
from app.models import Comic, User
from app.services import organizer
from app.services.sidecar import sidecar_path
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_45_file_races import _shelf_comic


def _restore(comic_id: int):
    with session_scope() as db:
        return comics_api.restore_name(comic_id, db=db, user=db.scalar(select(User)))


def _where(comic_id: int) -> Path:
    with session_scope() as db:
        return Path(db.get(Comic, comic_id).path)


def test_the_name_of_a_missing_file_is_not_given_away(libs):  # noqa: F811
    first = _shelf_comic(libs, "Quiet Reef", "Quiet Reef 001.cbz")
    with session_scope() as db:
        comic = db.get(Comic, first)
        Path(comic.path).unlink()
        comic.missing = True
    second = _shelf_comic(libs, "Quiet Reef", "Quiet Reef 001 (2).cbz", original_name="Quiet Reef 001.cbz")
    before = _where(second)
    with pytest.raises(HTTPException) as err:
        _restore(second)
    assert (err.value.status_code, err.value.detail) == (409, organizer.NAME_HELD)
    assert before.is_file() and _where(second) == before
    with session_scope() as db:
        assert db.get(Comic, second).original_name  # it can still be asked for later


def test_a_rename_the_database_does_not_take_goes_back(libs, monkeypatch):  # noqa: F811
    comic_id = _shelf_comic(libs, "Quiet Reef", "Quiet Reef 007 (2).cbz", original_name="Quiet Reef 007.cbz")
    before = _where(comic_id)
    sidecar_path(before).write_text("{}", encoding="utf-8")

    def full(_db, _comic):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as mp:
        mp.setattr(organizer, "save_sidecar", full)
        with pytest.raises(OSError):
            _restore(comic_id)
    assert before.is_file() and sidecar_path(before).is_file() and _where(comic_id) == before
    assert sorted(p.name for p in before.parent.glob("Quiet Reef 007*")) == [before.name, sidecar_path(before).name]
    _restore(comic_id)
    assert _where(comic_id).name == "Quiet Reef 007.cbz" and _where(comic_id).is_file()
