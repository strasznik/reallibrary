"""Folders at the top of the Dump whose name is one the app gives folders of its own ("Moje", "My notes", "Variant
covers"): the user's, and the files in them get cards like any others. Deeper, and where notes of the app are, they
stay what they are."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app import watcher
from app.db import session_scope
from app.models import Comic, Library
from app.services import dump_strays, scanner
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)

NAMES = ("Moje", "My notes", "Variant covers")


@pytest.fixture
def dump(libs, tmp_path):  # noqa: F811
    """The Dump, for this test in a folder of its own."""
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        before = lib.path, lib.folder_ino
        lib.path, lib.folder_ino = str(tmp_path / "Dump"), None  # as the panel does: a new folder, not a disk that is away
    (tmp_path / "Dump").mkdir()
    yield tmp_path / "Dump"
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.path.startswith(str(tmp_path)))):
            db.delete(comic)
        lib = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        lib.path, lib.folder_ino = before


def _scanned(dump: Path) -> set[str]:
    with session_scope() as db:
        scanner.scan_library(db, db.scalar(select(Library).where(Library.is_dump.is_(True))))
        return {Path(p).relative_to(dump).as_posix() for p in db.scalars(select(Comic.path).where(
            Comic.path.startswith(str(dump)), Comic.missing.is_(False)))}


def test_the_users_folders_at_the_top_are_read(dump):
    files = {f"{name}/Topfold Hero 00{n} (2015).cbz" for n, name in enumerate(NAMES, 1)}
    files |= {"Moje/Topfold Saga/Topfold Saga 001 (2016).cbz", "Topfold Team 001 (2015).cbz"}
    for rel in files:
        make_cbz(dump / rel)
    (dump / "Variant covers" / "cover.jpg").write_bytes(b"x")
    (dump / "Moje" / "song.mp3").write_bytes(b"x")
    assert _scanned(dump) == files
    with session_scope() as db:
        assert dump_strays.summary(db)["audio"] == 1  # and the page's hint about other files counts there too


def test_deeper_and_with_notes_they_stay_what_they_are(dump):
    make_cbz(dump / "Topbook" / "Topbook Hero 001.cbz")
    for name in NAMES:  # came along with a book or a series
        make_cbz(dump / "Topbook" / name / "Files" / "Attached 001.cbz")
    make_cbz(dump / "My notes" / "Topbook Hero 002" / "Files" / "Attached 002.cbz")
    (dump / "My notes" / "Topbook Hero 002" / "Note.md").write_text("read it again")  # notes moved here by hand
    make_cbz(dump / "My notes" / "Topbook Hero 003.cbz")
    assert _scanned(dump) == {"Topbook/Topbook Hero 001.cbz", "My notes/Topbook Hero 003.cbz"}


def test_the_watcher_sees_them_too(dump):
    with session_scope() as db:
        rows = [watcher._snapshot(lib) for lib in db.scalars(select(Library))]
        comics = next(lib.path for lib in rows if lib.name == "Comics")
        make_cbz(dump / "Moje" / "Topwatch 001 (2015).cbz")
        assert scanner.scan_paths(db, list(db.scalars(select(Library))), [dump / "Moje"])["processed"] == 1
    for name in NAMES:
        assert watcher._interesting(None, str(dump / name), rows)
        assert watcher._interesting(None, str(dump / name / "Topwatch 001 (2015).cbz"), rows)
        assert not watcher._interesting(None, str(dump / "Topwatch" / name / "Topwatch 001.cbz"), rows)
        assert not watcher._interesting(None, str(dump / name / name / "Topwatch 001.cbz"), rows)
        assert not watcher._interesting(None, f"{comics}/{name}/Topwatch 001.cbz", rows)
        assert not watcher._interesting(None, f"/elsewhere/{name}/Topwatch 001.cbz", rows)
    assert not watcher._interesting(None, str(dump / "@eaDir" / "Topwatch 001.cbz"), rows)
