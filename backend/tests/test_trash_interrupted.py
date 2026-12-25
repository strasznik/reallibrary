"""A comic on its way into the trash or back when the app was stopped (a crash, a power cut): the next start puts its
file back where the database says it is, before a scan or a job looks at it. The repair never deletes and never writes
over anything. Made-up names only."""

import json
import logging
import shutil
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import main
from app.config import get_config
from app.db import session_scope
from app.models import Comic, DumpAction, Library, ReadProgress, TrashItem, User
from app.services import audiobooks, dump_actions, library_disk, organizer, scanner, trash
from app.services.library import assign_series, save_sidecar
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


class Stopped(BaseException):
    """The app is gone: no handler runs."""


def _stopped(*_a, **_kw):
    raise Stopped


@pytest.fixture(autouse=True)
def _no_journals():
    def clear():
        audiobooks._unsettled.clear()
        for folder in [*get_config().data_dir.glob("*-moves"), get_config().data_dir / "moves-set-aside"]:
            shutil.rmtree(folder, ignore_errors=True)

    clear()
    yield
    clear()


def _journals() -> list[Path]:
    return audiobooks.pending_moves(trash.TRASHED) + audiobooks.pending_moves(trash.RESTORED)


def _comic(path: Path) -> int:
    with session_scope() as db:
        comic = import_file(db, make_cbz(path))
        organizer.ensure_full_hash(comic)
        db.add(ReadProgress(user_id=db.scalar(select(User.id)), comic_id=comic.id, page=2))
        assign_series(db, comic, comic.library)
        save_sidecar(db, comic)
        return comic.id


def _stop(monkeypatch, where: str, move) -> None:
    """``move(db)``; the app stops when it gets to ``trash.<where>``: the file has moved, the database knows nothing."""
    with monkeypatch.context() as m:
        m.setattr(trash, where, _stopped)
        m.setattr(trash.safe_move, "move_back", lambda *_a, **_kw: False)  # nothing runs after it
        with pytest.raises(Stopped), session_scope() as db:
            move(db)
    assert len(_journals()) == 1


def _trash(comic_id: int):
    return lambda db: trash.move_to_trash(db, db.get(Comic, comic_id), commit=True)


def _restore(item_id: int):
    return lambda db: trash.restore_item(db, db.get(TrashItem, item_id), commit=True)


def _in_trash(comic_id: int) -> tuple[int, Path]:
    with session_scope() as db:
        item = _trash(comic_id)(db)
        return item.id, Path(item.trash_path)


def _start() -> int:
    audiobooks._unsettled.clear()
    with session_scope() as db:
        return trash.recover(db)


def _target() -> Path:
    return Path(json.loads(_journals()[0].read_text())["target"])


def _scan(folder: Path) -> None:
    with session_scope() as db:
        scanner.scan_library(db, scanner.library_for_path(list(db.scalars(select(Library))), folder / "x"))


def _state(comic_id: int) -> tuple[str, bool, bool]:
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        return comic.path, comic.trashed, comic.missing


def test_stopped_on_the_way_into_the_trash(libs, monkeypatch):  # noqa: F811
    path = libs / "Comics" / "Pier Books" / "Quay Lights (2011)" / "Quay Lights Story Arc.cbz"
    comic_id = _comic(path)
    sidecar, arc_list = path.with_name(path.name + ".comicvine.json"), path.with_suffix(".txt")
    arc_list.write_text("1. Quay Lights #1\n")
    whole = path.read_bytes()
    assert sidecar.exists()
    _stop(monkeypatch, "_record_trash", _trash(comic_id))
    there = _target()
    assert not (path.exists() or sidecar.exists() or arc_list.exists()) and there.exists()
    assert _state(comic_id) == (str(path), False, False)
    assert _start() == 1
    assert path.read_bytes() == whole and sidecar.exists() and arc_list.exists() and not _journals()
    assert not there.parent.exists()  # the folders made for it
    _scan(path)
    assert _state(comic_id) == (str(path), False, False)
    _item_id, trash_path = _in_trash(comic_id)
    assert trash_path == there and trash_path.read_bytes() == whole and not _journals()


def test_stopped_on_the_way_back(libs, monkeypatch):  # noqa: F811
    path = libs / "Comics" / "Pier Books" / "Ferry Songs (2012)" / "Ferry Songs 001 (2012).cbz"
    comic_id = _comic(path)
    item_id, trash_path = _in_trash(comic_id)
    _stop(monkeypatch, "_revive", _restore(item_id))
    assert path.exists() and not trash_path.exists()
    assert _start() == 1
    assert trash_path.exists() and not path.exists() and not _journals()
    _scan(path)
    with session_scope() as db:
        assert _restore(item_id)(db).id == comic_id  # its own row, not a new one
        assert db.scalar(select(ReadProgress.page).where(ReadProgress.comic_id == comic_id)) == 2
        assert db.scalar(select(func.count(Comic.id)).where(Comic.file_name == path.name)) == 1
    assert path.exists() and _state(comic_id) == (str(path), False, False) and not _journals()


def test_a_dump_file_goes_to_the_trash_with_its_entry_after_the_restart(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Dump" / "Trash Halfway" / "Harbour Bell 001 (2013).cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
    with session_scope() as db:
        dump_actions.record(db, dump_actions.TRASH, comic_id, payload={"reason": "manual"})
    _stop(monkeypatch, "_record_trash", dump_actions.apply_pending)
    there = _target()
    started = []

    def jobs_start(**_kw):  # the job goes on by itself: the repair has to be before it
        started.append((path.exists(), there.exists()))

    monkeypatch.setattr(main.jobs, "start", jobs_start)
    audiobooks._unsettled.clear()
    main.bootstrap()
    assert started == [(True, False)] and not _journals()
    with session_scope() as db:
        dump_actions.apply_pending(db)
        assert not db.scalar(select(func.count(DumpAction.id)))
        [item] = db.scalars(select(TrashItem).where(TrashItem.comic_id == comic_id))
        assert item.trash_path == str(there) and trash.has_file(item)
    assert there.exists() and not path.exists()


def test_stopped_after_the_database_had_it(libs, monkeypatch, caplog):  # noqa: F811
    """Nothing is left to do then: a file that came to the old place since is another one, also with the same bytes."""
    path = libs / "Comics" / "Pier Books" / "Low Tide (2014)" / "Low Tide 001 (2014).cbz"
    comic_id = _comic(path)
    whole = path.read_bytes()
    with monkeypatch.context() as m:
        m.setattr(audiobooks.Move, "finish", _stopped)
        with pytest.raises(Stopped), session_scope() as db:
            _trash(comic_id)(db)
    there = _target()
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(whole)
    assert _start() == 1 and not _journals()
    assert path.read_bytes() == there.read_bytes() == whole and _state(comic_id)[1]
    path.unlink()
    with session_scope() as db:
        item_id = db.scalar(select(TrashItem.id).where(TrashItem.comic_id == comic_id))
    with monkeypatch.context() as m:
        m.setattr(audiobooks.Move, "finish", _stopped)
        with pytest.raises(Stopped), session_scope() as db:
            _restore(item_id)(db)
    assert _start() == 1 and not _journals() and path.exists() and _state(comic_id) == (str(path), False, False)


@pytest.mark.parametrize("same_bytes", [True, False])
def test_neither_file_is_touched_when_both_places_hold_one(libs, monkeypatch, caplog, same_bytes):  # noqa: F811
    path = libs / "Comics" / "Pier Books" / "Night Dock (2015)" / f"Night Dock {same_bytes:03d} (2015).cbz"
    comic_id = _comic(path)
    _stop(monkeypatch, "_record_trash", _trash(comic_id))
    there = _target()
    path.write_bytes(there.read_bytes() if same_bytes else b"another file took the name")
    before = path.read_bytes(), there.read_bytes()
    with caplog.at_level(logging.WARNING, logger="app.services.audiobooks"):
        assert _start() == 1
    assert (path.read_bytes(), there.read_bytes()) == before and not _journals()
    assert [r for r in caplog.records if str(path) in r.getMessage() and str(there) in r.getMessage()]
    _item_id, trash_path = _in_trash(comic_id)  # trashed later by the user: nothing brings a file back
    _start()
    _scan(path)
    assert trash_path != there and trash_path.exists() and there.exists() and not path.exists()


def test_a_disk_that_is_away_waits(shelf, monkeypatch):  # noqa: F811
    s = shelf("Lightship")
    path = s.root / "Pub" / "Lamplight (2001)" / "Lamplight 001 (2001).cbz"
    with session_scope() as db:
        comic_id = db.scalar(select(Comic.id).where(Comic.path == str(path)))
    item_id, trash_path = _in_trash(comic_id)
    _stop(monkeypatch, "_revive", _restore(item_id))
    s.unmount()
    library_disk._seen.clear()
    for _ in range(audiobooks.KEPT_STARTS + 1):
        assert _start() == 0
    assert len(_journals()) == 1 and not s.written()
    s.mount()
    _scan(s.root)  # first of all the file goes back into the trash
    assert trash_path.exists() and not path.exists() and not _journals()
    with session_scope() as db:
        assert _restore(item_id)(db).id == comic_id
    _stop(monkeypatch, "_record_trash", _trash(comic_id))  # the other way: nothing is written into the empty folder
    there = _target()
    s.unmount()
    library_disk._seen.clear()
    assert _start() == 0 and there.exists() and not s.written() and len(_journals()) == 1
    s.mount()
    _scan(s.root)
    assert path.exists() and not there.exists() and not _journals() and _state(comic_id) == (str(path), False, False)


def test_a_restored_file_stays_when_the_trash_is_away_or_a_scan_has_it(libs, monkeypatch, tmp_path):  # noqa: F811
    path = libs / "Comics" / "Pier Books" / "Slack Water (2016)" / "Slack Water 001 (2016).cbz"
    item_id, trash_path = _in_trash(_comic(path))
    with session_scope() as db:
        root = trash.settings_store.trash_dir(db)
    _stop(monkeypatch, "_revive", _restore(item_id))
    root.rename(tmp_path / "trash disk")
    root.mkdir()  # its mount point
    try:
        assert _start() == 1
        assert path.exists() and not list(root.iterdir()) and not _journals()
    finally:
        root.rmdir()
        (tmp_path / "trash disk").rename(root)
    trash.safe_move.move_back(trash_path, path, trash.safe_move.stamp(path))
    _stop(monkeypatch, "_revive", _restore(item_id))
    _scan(path)  # an older version in between: it knows nothing of the journal
    assert _start() == 1 and path.exists() and not trash_path.exists() and not _journals()


def test_a_failed_save_leaves_no_journal_unless_the_file_cannot_go_back(libs, monkeypatch):  # noqa: F811
    path = libs / "Comics" / "Pier Books" / "Spring Ebb (2017)" / "Spring Ebb 001 (2017).cbz"
    comic_id = _comic(path)

    def fails(*_a, **_kw):
        raise RuntimeError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(trash, "_record_trash", fails)
        with pytest.raises(RuntimeError), session_scope() as db:
            _trash(comic_id)(db)
        assert path.exists() and not _journals()
        m.setattr(trash.safe_move, "move_back", lambda *_a, **_kw: False)
        with pytest.raises(RuntimeError), session_scope() as db:
            _trash(comic_id)(db)
        assert not path.exists() and len(_journals()) == 1
    assert _start() == 1 and path.exists() and not _journals()


def test_a_journal_the_power_cut_left_empty_is_not_kept(libs):  # noqa: F811
    folder = get_config().data_dir / "trash-moves"
    folder.mkdir(exist_ok=True)
    (folder / "1.json").write_bytes(b"")
    (folder / "2.json").write_bytes(b"{broken")  # this one said something: left for a look
    assert _start() == 0 and [p.name for p in _journals()] == ["2.json"]
