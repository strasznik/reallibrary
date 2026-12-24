"""Replacing a file when the app is stopped between its three moves: the next start puts both files back, or keeps the
replace the database already has. Made-up names only."""

from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import settings_store
from app.db import session_scope
from app.models import Comic, OrganizeItem, TrashItem
from app.services import audiobooks, disk_cleanup, replace, safe_move
from tests.disks import another_disk
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_45_file_races import _shelf_comic


class Killed(BaseException):
    pass


def _killed_at(monkeypatch, step: int, run) -> None:
    """``run()``, stopped right after move number ``step``: nothing of the app runs any more, no undo either."""
    real, left = safe_move.move_file, [step]

    def move_file(*args, **kw):
        out = real(*args, **kw)
        left[0] -= 1
        if not left[0]:
            raise Killed
        return out

    with monkeypatch.context() as mp:
        mp.setattr(replace.safe_move, "move_file", move_file)
        mp.setattr(replace, "_undo", lambda *_a: True)
        mp.setattr(audiobooks.Move, "finish", lambda self: None)
        with pytest.raises(Killed):
            run()


def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()
                  and not p.name.endswith(".comicvine.json"))


def _from_dump(libs, name: str, ext: str = ".cbz") -> tuple[int, int, Path, Path, bytes, bytes]:  # noqa: F811
    shelf = _shelf_comic(libs, name, f"{name} 001.cbz")
    with session_scope() as db:
        old = Path(db.get(Comic, shelf).path)
        new = make_cbz(libs / "Dump" / f"{name} 001 (better){ext}", pages=7)
        dump = import_file(db, new)
        db.commit()
        return shelf, dump.id, old, new, old.read_bytes(), new.read_bytes()


def _replace(shelf: int, dump: int) -> None:
    with session_scope() as db:
        replace.replace_from_dump(db, db.get(Comic, dump), db.get(Comic, shelf))


@pytest.mark.parametrize("ext", [".cbz", ".zip"])
@pytest.mark.parametrize("step", [1, 2, 3])
def test_a_stop_between_the_moves_is_undone_at_the_next_start(libs, monkeypatch, step, ext):  # noqa: F811
    name = f"Slow Ferry {step}{ext[1:]}"
    shelf, dump, old, new, was, better = _from_dump(libs, name, ext)
    _killed_at(monkeypatch, step, lambda: _replace(shelf, dump))
    assert len(audiobooks.pending_moves(replace.JOURNAL)) == 1
    with session_scope() as db:
        assert replace.recover(db) == 1
        assert old.read_bytes() == was and new.read_bytes() == better
        assert _files(old.parent) == [old.name] and not audiobooks.pending_moves(replace.JOURNAL)
        assert not [p for p in _files(settings_store.trash_dir(db)) if name in p]
        assert db.get(Comic, shelf).path == str(old) and db.get(Comic, dump).path == str(new)
        assert not db.scalar(select(TrashItem.id).where(TrashItem.original_path == str(old)))
    _replace(shelf, dump)  # and it can be asked for again
    with session_scope() as db:
        assert Path(db.get(Comic, shelf).path).read_bytes() == better and db.get(Comic, dump) is None


def test_a_replace_the_database_has_stays(libs, monkeypatch):  # noqa: F811
    shelf, dump, old, new, was, better = _from_dump(libs, "Last Ferry")
    with monkeypatch.context() as mp:  # stopped right after the commit: only the journal is left
        mp.setattr(audiobooks.Move, "finish", lambda self: None)
        _replace(shelf, dump)
    assert len(audiobooks.pending_moves(replace.JOURNAL)) == 1
    with session_scope() as db:
        assert replace.recover(db) == 1
        item = db.scalar(select(TrashItem).where(TrashItem.original_path == str(old)))
        assert old.read_bytes() == better and Path(item.trash_path).read_bytes() == was and not new.exists()
    assert not audiobooks.pending_moves(replace.JOURNAL)


def test_a_missing_files_replace_is_undone_or_kept(libs, monkeypatch):  # noqa: F811
    for step in (1, 2):
        shelf, dump, old, new, _was, better = _from_dump(libs, f"Lost Ferry {step}")
        old.unlink()
        with session_scope() as db:
            db.get(Comic, shelf).missing = True
        _killed_at(monkeypatch, step, lambda ids=(shelf, dump): _replace(*ids))
        with session_scope() as db:
            assert replace.recover(db) == 1
        # stopped before the file got its name: back in the Dump; after: the missing comic has its file
        assert (new if step == 1 else old).read_bytes() == better and not (old if step == 1 else new).exists()
        assert not audiobooks.pending_moves(replace.JOURNAL)


def test_a_stop_between_a_copy_and_the_end_of_its_source(libs, monkeypatch):  # noqa: F811
    shelf, dump, old, new, was, better = _from_dump(libs, "Two Ferries")
    another_disk(monkeypatch, libs / "Comics")

    def killed(*_a):
        raise Killed

    with monkeypatch.context() as mp:
        mp.setattr(safe_move, "_drop_source", killed)
        mp.setattr(replace, "_undo", lambda *_a: True)
        mp.setattr(audiobooks.Move, "finish", lambda self: None)
        with pytest.raises(Killed):
            _replace(shelf, dump)
    assert len(_files(old.parent)) == 2 and new.exists()  # one file twice
    with session_scope() as db:
        assert replace.recover(db) == 1
    assert _files(old.parent) == [old.name] and new.read_bytes() == better and old.read_bytes() == was


def test_a_dump_that_is_not_there_yet_waits(libs, monkeypatch):  # noqa: F811
    shelf, dump, old, new, was, better = _from_dump(libs, "Late Ferry")
    _killed_at(monkeypatch, 3, lambda: _replace(shelf, dump))
    real = audiobooks._put

    def put(src, dest, along=None):
        if dest == new:
            raise OSError(30, "Read-only file system")
        real(src, dest, along)

    with monkeypatch.context() as mp:
        mp.setattr(audiobooks, "_put", put)
        with session_scope() as db:
            assert replace.recover(db) == 0
    assert old.read_bytes() == was and not new.exists()  # the shelf is as it was
    for _scan in range(2):
        with session_scope() as db:
            audiobooks.retry_moves(db)
        assert old.read_bytes() == was and new.read_bytes() == better and _files(old.parent) == [old.name]
    assert not audiobooks.moves_waiting() and disk_cleanup.is_review(f".rc-new-{shelf}.cbz")
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(OrganizeItem).where(OrganizeItem.comic_id == dump)) <= 1
