"""What is left to clean up after a move the database has (the journal, a leftover sidecar) never turns the move into an
error: it answers as done, the clean-up is logged as a warning and made up for later. Made-up names only."""

import errno
import logging
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_config
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, TrashItem
from app.services import atomic, audiobooks, organizer, replace, scanner, sidecar, trash
from tests.test_file_safety_0_26 import _dump_item
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _no_journals():
    def clear():
        audiobooks._unsettled.clear()
        for folder in get_config().data_dir.glob("*-moves"):
            shutil.rmtree(folder, ignore_errors=True)

    clear()
    yield
    clear()


@pytest.fixture(params=["it stays", "nor written to"])
def stuck(request, monkeypatch):
    """The journals cannot be removed; in the second case not written to either, once their move is made."""
    with monkeypatch.context() as patch:
        unlink, write = Path.unlink, audiobooks._write_journal

        def gone(path, *args, **kw):
            if path.parent.name.endswith("-moves"):
                raise OSError(errno.EROFS, "Read-only file system", str(path))
            return unlink(path, *args, **kw)

        def written(journal, data):
            if request.param == "nor written to":
                raise OSError(errno.EROFS, "Read-only file system", str(journal))
            return write(journal, data)

        patch.setattr(Path, "unlink", gone)
        patch.setattr(audiobooks, "_write_journal", written)
        yield patch


def _journals() -> list[Path]:
    return list(get_config().data_dir.glob("*-moves/*.json"))


def _start() -> None:
    """A new process, and a scan."""
    audiobooks._unsettled.clear()
    with session_scope() as db:
        organizer.recover_accepts(db)
        trash.recover(db)
        scanner.scan_paths(db, list(db.scalars(select(Library))), [])


def _warned(caplog) -> bool:
    told = [r.levelno for r in caplog.records if r.name == audiobooks.log.name]
    return bool(told) and set(told) == {logging.WARNING}


def test_into_the_trash_and_back(libs, stuck, caplog):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Qztidy" / "Qztidy 001.cbz")
    with session_scope() as db:
        cid = import_file(db, path).id
        db.commit()
        item = trash.move_to_trash(db, db.get(Comic, cid), commit=True)
        item_id, kept = item.id, Path(item.trash_path)
    assert kept.is_file() and not path.exists() and _journals() and _warned(caplog)
    with session_scope() as db:  # the next scan does not take the finished move back
        scanner.scan_paths(db, list(db.scalars(select(Library))), [])
    assert kept.is_file() and not path.exists()
    with session_scope() as db:
        trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
    assert path.is_file() and not kept.exists()
    _start()
    assert path.is_file()
    stuck.undo()
    _start()
    assert path.is_file() and not _journals()
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.path == str(path) and not comic.trashed


def test_an_accepted_dump_file(libs, stuck, caplog, request):  # noqa: F811
    with session_scope() as db:
        comic, item = _dump_item(db, libs, f"Qzharbour {'12'['nor' in request.node.name]}01")
        cid, item_id = comic.id, item.id
        organizer.apply_item(db, item)
        db.commit()
    with session_scope() as db:
        comic, item = db.get(Comic, cid), db.get(OrganizeItem, item_id)
        place = Path(comic.path)
        assert item.status == "applied" and item.message is None and place.is_file() and not comic.library.is_dump
    assert _journals() and _warned(caplog)
    stuck.undo()
    _start()
    assert place.is_file() and not _journals()


def test_a_dump_file_that_replaced_a_comic(libs, monkeypatch, caplog):  # noqa: F811
    with session_scope() as db:
        target = import_file(db, make_cbz(libs / "Comics" / "Qzreef" / "Qzreef 001.cbz"))
        dumped, _item = _dump_item(db, libs, "Qzreef 001 better")
        source = Path(dumped.path)
        beside = sidecar.sidecar_path(source)
        unlink = Path.unlink

        def gone(path, *args, **kw):
            if path == beside:
                raise OSError(errno.EACCES, "Permission denied", str(path))
            return unlink(path, *args, **kw)

        monkeypatch.setattr(Path, "unlink", gone)
        assert replace.replace_from_dump(db, dumped, target).id == target.id
        assert Path(target.path).is_file() and not source.exists()
    assert [r.levelno for r in caplog.records if r.name == replace.log.name] == [logging.WARNING]


def test_a_finished_move_that_lost_its_record_twice_is_judged_by_a_start_only(tmp_path, monkeypatch):
    """Neither removed nor written to: a scan in this process leaves it alone."""
    (tmp_path / "a").write_bytes(b"a")
    move = audiobooks.Move(tmp_path / "b", [(tmp_path / "a", tmp_path / "b")])
    move.write_journal(None)
    move.run()

    def refused(*_a, **_kw):
        raise OSError(errno.EROFS, "Read-only file system")

    with monkeypatch.context() as patch:
        patch.setattr(audiobooks.Move, "_forget_journal", refused)
        patch.setattr(atomic, "write_bytes", refused)
        move.finish()
    assert not audiobooks.moves_waiting() and (tmp_path / "b").is_file() and _journals()
