"""A folder the scan cannot read (no permission, a share answering with I/O errors) holds unknown files, not missing
ones: the rows keep their state, the scan reports an error, and a book's files linked by hand stay linked.
Made-up names only."""

import errno
import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import ROLE_ATTACHMENT, Comic, Library
from app.services import book_files, scanner
from tests.test_file_safety_0_26 import _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _unreadable(monkeypatch, *folders: Path):
    """Listing these folders fails the way a share with a problem does (also for root, who ignores modes)."""
    real = os.scandir

    def scandir(path="."):
        if Path(path) in folders:
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


def _missing(comic_id: int) -> bool:
    with session_scope() as db:
        return db.get(Comic, comic_id).missing


def test_comics_in_an_unreadable_folder_are_not_marked_missing(libs, monkeypatch):  # noqa: F811
    hidden = make_cbz(libs / "Comics" / "Shieldpub" / "Shielded" / "Shielded 001.cbz")
    gone = make_cbz(libs / "Comics" / "Shieldpub" / "Vanished" / "Vanished 001.cbz")
    with session_scope() as db:
        hidden_id, gone_id = import_file(db, hidden).id, import_file(db, gone).id
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        errors = scanner.scan_library(db, lib)["errors"]
    gone.unlink()
    with monkeypatch.context() as mp, session_scope() as db:
        _unreadable(mp, hidden.parent)
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        stats = scanner.scan_library(db, lib)
        assert stats["errors"] == errors + 1 and stats["missing"] == 1
    assert not _missing(hidden_id) and _missing(gone_id)  # a file really gone is still found out
    shutil.rmtree(hidden.parent)
    with session_scope() as db:
        scanner.scan_library(db, db.scalar(select(Library).where(Library.name == "Comics")))
    assert _missing(hidden_id)  # a folder really gone too


def test_a_hand_made_link_survives_an_unreadable_folder(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        main = import_file(db, _pdf(Path(lib.path) / "Shieldnovel" / "Shieldnovel.pdf"))
        extra = import_file(db, _pdf(Path(lib.path) / "Elsewhere" / "Maps of the coast.pdf"))
        book_files.link(db, extra, main, ROLE_ATTACHMENT)
        db.commit()
        main_id, extra_id, folder = main.id, extra.id, Path(main.path).parent
    with monkeypatch.context() as mp, session_scope() as db:
        _unreadable(mp, folder)
        scanner.scan_library(db, _books_lib(db, libs))
    with session_scope() as db:
        scanner.scan_library(db, _books_lib(db, libs))
        assert not db.get(Comic, main_id).missing
        assert db.get(Comic, extra_id).book_id == main_id


def test_a_symlink_to_itself_is_no_error(libs):  # noqa: F811
    folder = libs / "Comics" / "Shieldloop"
    folder.mkdir(parents=True)
    (folder / "loop.cbz").symlink_to(folder / "loop.cbz")
    unlisted: set[str] = set()
    assert list(scanner.walk_comics(folder, unlisted=unlisted)) == [] and unlisted == set()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the mode")
def test_an_unreadable_path_neither_goes_missing_nor_stops_a_watcher_batch(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Shieldwatch" / "Shieldwatch 001.cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
    fresh = make_cbz(libs / "Comics" / "Shieldfresh" / "Shieldfresh 001.cbz")
    path.parent.chmod(0)
    try:
        with session_scope() as db:
            stats = scanner.scan_paths(db, list(db.scalars(select(Library))), [path, fresh])
        assert stats["missing"] == 0 and stats["processed"] == 1  # the rest of the batch is read
        assert not _missing(comic_id)
    finally:
        path.parent.chmod(0o755)
    path.unlink()
    with session_scope() as db:
        assert scanner.scan_paths(db, list(db.scalars(select(Library))), [path])["missing"] == 1
