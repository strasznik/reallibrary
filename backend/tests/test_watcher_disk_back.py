"""The watcher and the folders it watches: a library whose disk is mounted later, or connected again, is watched from
then on and scanned once (what is already on it made no event). Made-up names only."""

import shutil
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs, settings_store, watcher
from app.db import session_scope
from app.models import Library
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def watching(monkeypatch):
    """Starts the watcher over the given libraries only: (their ids) -> the jobs it queued."""
    queued: list[tuple[str, dict]] = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **_kw: queued.append((job_type, params)) or 1)
    monkeypatch.setattr(watcher, "LOOK_EVERY", 0.1)
    monkeypatch.setattr(watcher, "_wait", lambda stop, _seconds: stop.wait(0.1))
    stop, threads, off = threading.Event(), [], []
    before = {}
    with session_scope() as db:
        for key, value in (("watch_enabled", True), ("watch_debounce_seconds", 2)):
            before[key] = settings_store.get_setting(db, key)
            settings_store.set_setting(db, key, value)

    def start(*ids: int):
        with session_scope() as db:
            for lib in db.scalars(select(Library).where(Library.enabled.is_(True), Library.id.not_in(ids))):
                lib.enabled = False
                off.append(lib.id)
        threads.append(t := threading.Thread(target=watcher._loop, args=(stop,), daemon=True))
        t.start()
        return queued

    yield start
    stop.set()
    for t in threads:
        t.join(15)
        assert not t.is_alive()
    with session_scope() as db:
        for lib in db.scalars(select(Library).where(Library.id.in_(off))):
            lib.enabled = True
        for key, value in before.items():
            settings_store.set_setting(db, key, value)


def _until(condition, seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, watcher.status()
        time.sleep(0.05)


def _watched() -> set[str]:
    return set(watcher.status()["paths"]) if watcher.status()["state"] == "watching" else set()


def test_a_library_that_comes_later_is_watched_and_scanned(shelf, watching):  # noqa: F811
    here, late = shelf("Watch here", files=1), shelf("Watch late", files=1)
    late.unmount(folder=False)
    queued = watching(here.id, late.id)
    _until(lambda: _watched() == {str(here.root)})
    late.mount()
    _until(lambda: _watched() == {str(here.root), str(late.root)})
    _until(lambda: ("scan", {"library_id": late.id, "auto": True}) in queued)
    assert [q for q in queued if q[0] == "scan"] == [("scan", {"library_id": late.id, "auto": True})]
    new = make_cbz(late.root / "Pub" / "Late" / "Late 001 (2001).cbz")
    _until(lambda: any(kind == "scan_paths" and any(Path(p) in (new, *new.parents) for p in params["paths"])
                       for kind, params in queued))


@pytest.mark.parametrize("only", [True, False])
def test_another_disk_at_the_same_place(shelf, watching, only):  # noqa: F811
    """A remount: the same path, another folder; the watch of the old one says nothing about it."""
    s = shelf(f"Watch again {only}", files=1)
    others = [] if only else [shelf("Watch beside", files=1).id]
    queued = watching(s.id, *others)
    _until(lambda: str(s.root) in _watched())
    s.unmount(folder=False)
    _until(lambda: str(s.root) not in _watched())
    shutil.copytree(s.kept, s.root)
    try:
        _until(lambda: str(s.root) in _watched())
        _until(lambda: ("scan", {"library_id": s.id, "auto": True}) in queued)
        queued.clear()
        make_cbz(s.root / "Pub" / "After" / "After 001 (2001).cbz")
        _until(lambda: any(kind == "scan_paths" for kind, _params in queued))
    finally:
        s.mount()
