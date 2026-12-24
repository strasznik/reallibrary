"""Replacing a library comic with a Dump file: never beside a job moving files, no database write open while the files
are copied, and a new file that cannot go back is recorded for review. Made-up names only."""

import sqlite3
import threading
from pathlib import Path

import pytest

from app import locks, settings_store
from app.config import get_config
from app.db import session_scope
from app.models import Comic, OrganizeItem
from app.services import audiobooks, library_move, replace, safe_move
from tests.test_file_safety_0_26 import H, _admin, _dump_item
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _pair(libs, name: str) -> tuple[int, int, int]:  # noqa: F811
    """(library comic, Dump comic, the Dump's proposal)"""
    with session_scope() as db:
        target = import_file(db, make_cbz(libs / "Comics" / name / f"{name} 001.cbz"))
        db.commit()
        comic, item = _dump_item(db, libs, f"{name} 001 better")
        return target.id, comic.id, item.id


def _path(comic_id: int) -> Path:
    with session_scope() as db:
        return Path(db.get(Comic, comic_id).path)


def test_a_replace_waits_for_a_job_moving_files(libs, monkeypatch):  # noqa: F811
    target, dumped, _ = _pair(libs, "Lockswan")
    before = {p: p.read_bytes() for p in (_path(target), _path(dumped))}
    monkeypatch.setattr(locks, "FILES_REQUEST_WAIT", 0.05)
    held, done = threading.Event(), threading.Event()

    def job():
        with locks.FILES_LOCK:
            held.set()
            done.wait(20)

    thread = threading.Thread(target=job)
    client = _admin()
    try:
        thread.start()
        held.wait(5)
        res = client.post(f"/api/dump/items/{dumped}/replace", json={"target_id": target}, headers=H)
        assert res.status_code == 409 and res.json()["detail"] == locks.FILES_MOVING
    finally:
        done.set()
        thread.join()
        client.__exit__(None, None, None)
    assert all(p.read_bytes() == data for p, data in before.items())


def test_a_replace_is_refused_while_the_library_is_copied(libs):  # noqa: F811
    target, dumped, _ = _pair(libs, "Lockcrane")
    with session_scope() as db:
        library = db.get(Comic, target).library
        lib_id, root = library.id, library.path
    client = _admin()
    library_move._active[lib_id] = root
    try:
        res = client.post(f"/api/dump/items/{dumped}/replace", json={"target_id": target}, headers=H)
        assert res.status_code == 409 and res.json()["detail"] == library_move.LOCKED
        library_move._active.clear()
        res = client.post(f"/api/dump/items/{dumped}/replace", json={"target_id": target}, headers=H)
        assert res.status_code == 200
    finally:
        library_move._active.clear()
        client.__exit__(None, None, None)


def test_no_write_is_open_while_the_files_move(libs, monkeypatch):  # noqa: F811
    target, dumped, item = _pair(libs, "Lockgoose")
    real, seen = safe_move.move_file, []

    def move(src, dest, **kw):
        other = sqlite3.connect(get_config().db_path, timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")  # "database is locked" when the replace has a write open
            other.rollback()
        finally:
            other.close()
        seen.append(Path(src).name)
        return real(src, dest, **kw)

    monkeypatch.setattr(safe_move, "move_file", move)
    with session_scope() as db:
        replace.replace_from_dump(db, db.get(Comic, dumped), db.get(Comic, target))
    assert len(seen) >= 3  # the new file next to the old one, the old one to the trash, the new one in its place
    with session_scope() as db:
        assert db.get(Comic, dumped) is None and db.get(OrganizeItem, item) is None


def test_a_failed_replace_keeps_the_dump_file_in_the_dump(libs, monkeypatch):  # noqa: F811
    target, dumped, item = _pair(libs, "Locktern")
    paths = _path(target), _path(dumped)

    def fail(*_a, **_kw):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(replace, "_trash_old_file", fail)
    with session_scope() as db:
        with pytest.raises(OSError):
            replace.replace_from_dump(db, db.get(Comic, dumped), db.get(Comic, target))
        # no rollback here: the replace itself leaves nothing half recorded for the caller to commit
    assert all(p.is_file() for p in paths) and (_path(target), _path(dumped)) == paths
    with session_scope() as db:
        assert db.get(OrganizeItem, item) is not None


def test_a_new_file_that_cannot_go_back_is_recorded_at_once(libs, monkeypatch):  # noqa: F811
    target, dumped, _ = _pair(libs, "Lockstork")
    folder = _path(target).parent

    def fail(*_a, **_kw):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(replace, "_trash_old_file", fail)
    monkeypatch.setattr(safe_move, "move_back", lambda *a, **kw: False)
    with session_scope() as db:
        with pytest.raises(OSError):
            replace.replace_from_dump(db, db.get(Comic, dumped), db.get(Comic, target))
        db.rollback()
    [staged] = folder.glob(".rc-new-*")
    with session_scope() as db:
        assert str(staged) in settings_store.get_setting(db, replace.LEFTOVERS)
        settings_store.set_setting(db, replace.LEFTOVERS, [])
    assert len(audiobooks.pending_moves(replace.JOURNAL)) == 1
    with session_scope() as db:
        audiobooks.retry_moves(db)  # the next scan: it can go back now
    assert _path(dumped).is_file() and not staged.exists() and not audiobooks.pending_moves(replace.JOURNAL)
