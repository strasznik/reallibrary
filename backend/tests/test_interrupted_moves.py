"""The journals of interrupted folder moves (services/audiobooks.py: audiobooks, video courses, podcasts, articles and
saved videos share them): a journal goes only when every file is at its end, waits while the library is not
mounted, and is set aside, never dropped, when nothing can be done. Made-up names only."""

import errno
import json
import logging
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import Library
from app.services import articles, audiobooks, library_move, podcasts, safe_move, scanner, videos, watch_later
from app.services.replace import LEFTOVERS
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

RECOVER = {"audiobook": audiobooks.recover_moves, "video": videos.recover_moves, "podcast": podcasts.recover_moves,
           articles.JOURNAL: articles.recover_moves, watch_later.JOURNAL: watch_later.recover_moves}


@pytest.fixture(autouse=True)
def _no_journals():
    """Nothing of this file's journals is left for other tests."""
    from app.config import get_config

    def clear():
        audiobooks._unsettled.clear()
        for folder in [*get_config().data_dir.glob("*-moves"), get_config().data_dir / "moves-set-aside"]:
            shutil.rmtree(folder, ignore_errors=True)

    clear()
    yield
    clear()
    with session_scope() as db:
        settings_store.set_setting(db, LEFTOVERS, [])


@pytest.fixture
def shelf(tmp_path):
    """A library of its own on a "share" the test can take away."""
    root = tmp_path / "share"
    root.mkdir()
    with session_scope() as db:
        lib = Library(name="Shelf", path=str(root), kind="audiobook", sort_order=40)
        db.add(lib)
        db.flush()
        lib_id = lib.id
    yield root
    with session_scope() as db:
        db.delete(db.get(Library, lib_id))


def _files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _half_done(root: Path, kind: str) -> tuple[Path, Path, Path]:
    """What a stop after two of four files leaves: (old folder, new folder, journal)."""
    old, new = root / "Old" / "Tidebook", root / "New" / "Tidebook"
    for folder, numbers in ((old, (3, 4)), (new, (1, 2))):
        folder.mkdir(parents=True)
        for n in numbers:
            (folder / f"0{n}.mp3").write_bytes(b"track %d" % n)
    plan = [(old / f"0{n}.mp3", new / f"0{n}.mp3") for n in (1, 2, 3, 4)]
    move = audiobooks.Move(new, plan, claimed=[new], kind=kind)
    move.write_journal(None)
    return old, new, move.journal


@pytest.mark.parametrize("kind", list(RECOVER))
def test_a_start_without_the_share_keeps_the_journal(shelf, tmp_path, kind):
    old, new, journal = _half_done(shelf, kind)
    shelf.rename(tmp_path / "away")
    shelf.mkdir()  # an empty mount point
    for _ in range(audiobooks.KEPT_STARTS + 2):  # however many starts the share stays away
        with session_scope() as db:
            assert RECOVER[kind](db) == 0
        audiobooks._unsettled.clear()  # a new process
    assert journal.is_file() and _files(shelf) == []
    shelf.rmdir()
    (tmp_path / "away").rename(shelf)
    with session_scope() as db:
        assert RECOVER[kind](db) == 1
    assert _files(old) == ["01.mp3", "02.mp3", "03.mp3", "04.mp3"] and not new.exists()
    assert not journal.exists()


def test_the_first_scan_after_the_share_returns_puts_the_book_together(shelf, tmp_path):
    old, new, journal = _half_done(shelf, "video")
    shelf.rename(tmp_path / "away")
    shelf.mkdir()
    with session_scope() as db:
        assert videos.recover_moves(db) == 0
    shelf.rmdir()
    (tmp_path / "away").rename(shelf)
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.path == str(shelf)))
        scanner.scan_library(db, lib)
    assert len(_files(old)) == 4 and not new.exists() and not journal.exists()


def test_an_undo_that_cannot_put_a_file_back_is_tried_again_by_the_next_scan(shelf, monkeypatch):
    src, dest = shelf / "Old" / "Reef", shelf / "New" / "Reef"
    for n in (1, 2, 3):
        (src / f"0{n}.mp3").parent.mkdir(parents=True, exist_ok=True)
        (src / f"0{n}.mp3").write_bytes(b"track %d" % n)
    move = audiobooks.move_folder(src, dest, files=sorted(src.iterdir()))
    journal, real = move.journal, safe_move.move_file

    def stuck(a, b, **kw):
        if Path(a) == dest / "02.mp3":
            raise OSError(errno.EIO, "Input/output error")
        return real(a, b, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(safe_move, "move_file", stuck)
        move.undo()  # the caller's commit failed
    assert _files(src) == ["01.mp3", "03.mp3"] and _files(dest) == ["02.mp3"]
    assert journal.is_file()
    with session_scope() as db:
        scanner.scan_paths(db, list(db.scalars(select(Library))), [])
    assert _files(src) == ["01.mp3", "02.mp3", "03.mp3"] and not dest.exists() and not journal.exists()


def test_an_undo_of_a_single_file_that_cannot_go_back_gets_a_journal(shelf, monkeypatch):
    src = shelf / "Reef lesson.pdf"
    src.write_bytes(b"lesson")
    move = audiobooks.move_single(src, shelf / "Trash" / "Reef lesson.pdf")
    assert move.journal is None

    def stuck(*_a, **_kw):
        raise OSError(errno.EIO, "Input/output error")

    with monkeypatch.context() as mp:
        mp.setattr(safe_move, "move_file", stuck)
        move.undo()
    assert len(audiobooks.pending_moves()) == 1 and not src.exists()
    audiobooks._unsettled.clear()  # the app starts again
    with session_scope() as db:
        assert audiobooks.recover_moves(db) == 1
    assert src.read_bytes() == b"lesson" and audiobooks.pending_moves() == []


def test_a_move_that_never_settles_is_set_aside_and_its_file_listed(shelf, caplog):
    old, new, journal = _half_done(shelf, "audiobook")
    (old / "01.mp3").write_bytes(b"another file took the name")
    with caplog.at_level(logging.WARNING, logger="app.services.audiobooks"):
        for n in range(1, audiobooks.KEPT_STARTS + 1):
            assert journal.is_file()
            with session_scope() as db:
                assert audiobooks.recover_moves(db) == 0
                for _ in range(5):  # scans in between neither count nor fill the log
                    audiobooks.retry_moves(db)
            audiobooks._unsettled.clear()
    [aside] = (journal.parent.parent / audiobooks.SET_ASIDE).iterdir()
    assert not journal.exists() and len(json.loads(aside.read_text())["plan"]) == 4
    assert library_move._unfinished_journals() == []  # it does not hold a library move for ever
    lines = [r.levelno for r in caplog.records if r.name == "app.services.audiobooks"]
    assert lines == [logging.WARNING] * (audiobooks.KEPT_STARTS - 1) + [logging.ERROR]
    assert (new / "01.mp3").read_bytes() == b"track 1"  # nothing written over, nothing deleted
    assert _files(old) == ["01.mp3", "02.mp3", "03.mp3", "04.mp3"]
    with session_scope() as db:
        assert settings_store.get_setting(db, LEFTOVERS) == [str(new / "01.mp3")]


class Stopped(BaseException):
    """The app is gone: no handler runs."""


@pytest.fixture
def plain_disk(monkeypatch):
    """A disk without hard links and without a rename that never replaces (FAT, some shares). Returns the switch that
    stops the app between the name a move reserves and the file."""
    def no_link(*_a, **_kw):
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    def stopped(*_a, **_kw):
        raise Stopped

    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    monkeypatch.setattr(safe_move.os, "link", no_link)

    def stop(move):
        with monkeypatch.context() as mp:
            mp.setattr(safe_move.os, "rename", stopped)
            with pytest.raises(Stopped):
                move()

    return stop


@pytest.mark.parametrize("on_the_way_back", [False, True])
def test_a_name_reserved_when_the_app_stopped_is_free_again(shelf, plain_disk, on_the_way_back):
    old, new = shelf / "Old" / "Reef.m4b", shelf / "New" / "Reef.m4b"
    old.parent.mkdir()
    old.write_bytes(b"the whole book")
    move = audiobooks.Move(new, [(old, new)], claimed=[new.parent])
    move.write_journal(None)
    if on_the_way_back:
        move.run()
        plain_disk(move.undo)
        assert old.read_bytes() == b"" and new.read_bytes() == b"the whole book"
    else:
        plain_disk(lambda: audiobooks._put(old, new))
        assert old.read_bytes() == b"the whole book" and new.read_bytes() == b""
    with session_scope() as db:
        assert audiobooks.recover_moves(db) == 1
    assert old.read_bytes() == b"the whole book" and not new.parent.exists() and not audiobooks.pending_moves()


def test_only_an_empty_file_beside_the_whole_one_is_taken_for_a_reserved_name(shelf, tmp_path):
    old, new = shelf / "Reef.m4b", shelf / "New" / "Reef.m4b"
    new.parent.mkdir()
    outside = tmp_path / "Tide.m4b"

    def settled(at_old, at_new) -> list[str]:
        for path, what in ((old, at_old), (new, at_new)):
            path.unlink(missing_ok=True)
            if isinstance(what, Path):
                path.symlink_to(what)
            elif what is not None:
                path.write_bytes(what)
        audiobooks.Move(new, [(old, new)]).write_journal(None)
        with session_scope() as db:
            audiobooks.recover_moves(db)
        for journal in audiobooks.pending_moves():
            journal.unlink()
        return [str(p.relative_to(shelf)) for p in (old, new) if p.is_symlink() or p.exists()]

    outside.write_bytes(b"")
    assert settled(b"the whole book", outside) == ["Reef.m4b", "New/Reef.m4b"]  # a link: whose it is, nobody knows
    assert settled(outside, b"the whole book") == ["Reef.m4b", "New/Reef.m4b"]
    outside.write_bytes(b"another book")
    assert settled(b"", outside) == ["Reef.m4b", "New/Reef.m4b"] and outside.read_bytes() == b"another book"
    assert settled(b"one", b"another") == ["Reef.m4b", "New/Reef.m4b"]
    assert settled(b"", None) == ["Reef.m4b"] and settled(None, b"") == ["Reef.m4b"]  # the user's own empty file
