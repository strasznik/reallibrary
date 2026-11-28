"""A new audiobook, course or podcast folder copied into the Dump: the scan says it waits for it ("1 audiobook(s)
still being copied") instead of reporting nothing, counts the audiobooks, courses and podcasts it added, and the
follow-up for finished copies reads it without a second manual scan."""

import os
import re
import shutil
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Audiobook, Library, Podcast, VideoCourse
from app.services import scanner
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402
import videofiles  # noqa: E402

OLD = time.time() - 3600


def _age(folder: Path, when: float) -> None:
    for p in folder.rglob("*"):
        if p.is_file():
            os.utime(p, (when, when))


def _audiobook(dump: Path, name: str) -> Path:
    folder = dump / "Audiobooks" / name
    for i in (1, 2):
        audiofiles.make_mp3(folder / f"{i:02d}.mp3", 0.5)
    return folder


def _course(dump: Path, name: str) -> Path:
    folder = dump / "Videos" / name
    for n in (1, 2):
        videofiles.make_video(folder / f"{n} Lesson {n}.mp4")
    return folder


def _podcast(dump: Path, name: str) -> Path:
    folder = dump / "Podcasts" / name
    for i in (1, 2):
        audiofiles.make_mp3(folder / f"Episode {i:02d}.mp3", 0.5)
    return folder


KINDS = {
    "audiobook": (_audiobook, Audiobook, "audiobook(s) still being copied", "Audiobooks new/changed"),
    "video": (_course, VideoCourse, "video course(s) still being copied", "Video courses new/changed"),
    "podcast": (_podcast, Podcast, "podcast(s) still being copied", "Podcasts new/changed"),
}


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    monkeypatch.setattr(jobs, "_follow_up", lambda *a, **kw: None)
    scanner._copying.clear()
    yield
    scanner._copying.clear()


def _podcast_library(db, libs):  # noqa: F811
    if db.scalar(select(Library).where(Library.kind == "podcast")) is None:
        db.add(Library(name="Podcasts", path=str(libs / "Podcasts"), kind="podcast", sort_order=9))
        (libs / "Podcasts").mkdir(parents=True, exist_ok=True)
        db.commit()


@pytest.mark.parametrize("kind", list(KINDS))
def test_a_folder_still_being_copied_is_named_and_read_once_complete(libs, quiet, kind):  # noqa: F811
    make, model, waiting, added = KINDS[kind]
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        dump_id, dump_path = dump.id, Path(dump.path)
        if kind == "podcast":
            _podcast_library(db, libs)
    folder = make(dump_path, f"Zz Copying {kind}")
    try:
        msg = jobs.HANDLERS["scan"](jobs.JobContext(0), {"library_id": dump_id})
        m = re.search(rf"\. (\d+) {re.escape(waiting)}", msg)
        assert m and int(m.group(1)) >= 1, msg  # the scan says what it waits for
        with session_scope() as db:
            assert db.scalar(select(model).where(model.path == str(folder))) is None
        # the copy ends: the follow-up for finished copies (scheduler -> scan_paths) covers these files too
        _age(folder, OLD)
        noted = {str(p) for p in folder.rglob("*") if p.is_file() and p.suffix in (".mp3", ".mp4")}
        later = time.time() + 120
        done = set(scanner.copies_done(now=later))  # changed since the scan's look: one more quiet look
        done |= set(scanner.copies_done(now=later))
        assert noted <= done  # the scan noted every file it waited for
        jobs.HANDLERS["scan_paths"](jobs.JobContext(0), {"paths": sorted(done & noted)})
        with session_scope() as db:
            assert db.scalar(select(model).where(model.path == str(folder))) is not None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@pytest.mark.parametrize("kind", list(KINDS))
def test_the_scan_counts_what_it_added(libs, quiet, kind):  # noqa: F811
    make, model, waiting, added = KINDS[kind]
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        dump_id, dump_path = dump.id, Path(dump.path)
        if kind == "podcast":
            _podcast_library(db, libs)
    folder = make(dump_path, f"Zz Counted {kind}")
    _age(folder, OLD - 7200)  # other dates than the folder of the test above (a missing row with the same files
    # would be re-attached, not added)
    try:
        msg = jobs.HANDLERS["scan"](jobs.JobContext(0), {"library_id": dump_id})
        m = re.search(rf"\. {re.escape(added)}: (\d+)", msg)
        assert m and int(m.group(1)) >= 1, msg
        with session_scope() as db:
            assert db.scalar(select(model).where(model.path == str(folder))) is not None
    finally:
        shutil.rmtree(folder, ignore_errors=True)
