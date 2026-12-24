"""Files dated in the future (a device with a wrong clock or time zone): never "still being copied" for as long as the
date is ahead, in any library kind (``scanner.changed_lately``)."""

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Audiobook, Comic, Library, Podcast, TrashItem, VideoCourse
from app.services import audiobooks, podcasts, scanner, trash, videos
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402
import videofiles  # noqa: E402

NOW = 1_900_000_000.0
HOUR = 3600.0


def _stat(mtime: float, ctime: float, size: int = 5) -> SimpleNamespace:
    return SimpleNamespace(st_mtime=NOW + mtime, st_ctime=NOW + ctime, st_size=size)


@pytest.mark.parametrize("mtime, ctime, scan, move", [
    (-HOUR, -HOUR, False, False),   # at rest
    (-5, -5, True, True),           # written just now
    (-HOUR, -5, False, True),       # an old date on a new copy: read at once, moved once it is quiet
    (20, 20, True, True),           # written on a share whose clock runs ahead
    (2 * HOUR, -5, True, True),     # a date in the future, written just now
    (2 * HOUR, -HOUR, False, False),   # a date in the future, at rest
    (9999 * HOUR, -HOUR, False, False),
    (2 * HOUR, 2 * HOUR, False, False),  # copied while the server's own clock was wrong
])
def test_changed_lately(monkeypatch, mtime, ctime, scan, move):
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    st = _stat(mtime, ctime)
    assert scanner.changed_lately(st, NOW) is scan
    assert scanner.changed_lately(st, NOW, touched=True) is move
    assert scanner.still_being_written(st, NOW) is scan and scanner.still_being_written(st, NOW, empty=False) is scan


@pytest.mark.parametrize("mtime, ctime, one_file, many_files", [
    (-5, -5, True, True), (-HOUR, -HOUR, True, False), (2 * HOUR, -HOUR, True, False), (-HOUR, -5, True, True)])
def test_an_empty_file(monkeypatch, mtime, ctime, one_file, many_files):
    """An empty comic always waits; an empty track of an audiobook only while it is new."""
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    st = _stat(mtime, ctime, 0)
    assert scanner.still_being_written(st, NOW) is one_file
    assert scanner.still_being_written(st, NOW, empty=False) is many_files


@pytest.fixture
def future(libs, tmp_path, monkeypatch):  # noqa: F811
    """A library of each kind with one item whose files are dated two hours ahead and lie there for ten minutes."""
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    real = time.time
    makers = {"audiobook": audiofiles.make_mp3, "video": videofiles.make_video, "podcast": audiofiles.make_mp3}
    ids = {}
    with session_scope() as db:
        for kind, make in makers.items():
            lib = Library(name=f"Dates {kind}", path=str(tmp_path / kind), kind=kind, sort_order=70)
            db.add(lib)
            db.flush()
            ids[kind] = lib.id
            for name in ("1 One", "2 Two"):
                file = tmp_path / kind / "Zed Author" / "Zed Title" / (name + (".mp4" if kind == "video" else ".mp3"))
                make(file)
                os.utime(file, (real() + 2 * HOUR, real() + 2 * HOUR))
    monkeypatch.setattr(time, "time", lambda: real() + 600)
    yield ids
    monkeypatch.undo()
    with session_scope() as db:
        for lib_id in ids.values():
            db.delete(db.get(Library, lib_id))


@pytest.mark.parametrize("kind, module, model", [("audiobook", audiobooks, Audiobook), ("video", videos, VideoCourse),
                                                 ("podcast", podcasts, Podcast)])
def test_an_item_dated_in_the_future_is_filed_and_can_be_trashed(future, kind, module, model):
    with session_scope() as db:
        lib = db.get(Library, future[kind])
        stats = scanner.scan_library(db, lib)
        db.commit()
        row = db.scalar(select(model).where(model.library_id == lib.id))
        assert row is not None and not stats.get("copying")
        item = module.trash(db, row)
        assert row.trashed and Path(item.trash_path).exists()
        trash.restore_item(db, item)
        assert not row.missing and Path(row.path).exists()
        assert db.scalar(select(TrashItem).where(TrashItem.id == item.id)) is None


def test_a_broken_comic_dated_in_the_future_is_listed_and_jobs_do_not_wait(libs, monkeypatch):  # noqa: F811
    real = time.time
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    monkeypatch.setattr(jobs, "SETTLE_LIMIT", 0)
    path = libs / "Comics" / "Zed Broken 001.cbz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"PK\x03\x04 no archive")
    os.utime(path, (real() + 2 * HOUR, real() + 2 * HOUR))
    monkeypatch.setattr(time, "time", lambda: real() + 600)
    try:
        jobs._settled(path)  # does not raise "still changing"
        with session_scope() as db:
            lib = db.scalar(select(Library).where(Library.path == str(libs / "Comics")))
            scanner.scan_paths(db, [lib], [path])
            db.commit()
            row = db.scalar(select(Comic).where(Comic.path == str(path)))
            assert row is not None and row.read_failed_at is not None
            db.delete(row)
    finally:
        path.unlink()
