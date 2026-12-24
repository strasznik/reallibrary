"""A folder the scan cannot read (no permission, a share answering with I/O errors) holds unknown files, not missing
ones: the rows keep their state, the scan reports an error, and a book's files linked by hand stay linked. The same for
audiobooks, video courses and podcasts (services/out_of_sight.py).
Made-up names only."""

import errno
import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import delete, select, update

from app.db import session_scope
from app.models import ROLE_ATTACHMENT, Audiobook, Comic, Library, Podcast, VideoCourse
from app.services import book_files, out_of_sight, scanner
from tests.test_file_safety_0_26 import _pdf
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def own_library(libs):  # noqa: F811
    """Libraries of this test alone: a scan of the shared ones would find the files other tests left and hid."""
    ids = []

    def make(kind: str) -> tuple[int, Path]:
        root = libs / f"Shield {kind}"
        root.mkdir(parents=True)
        with session_scope() as db:
            db.add(lib := Library(name=root.name, path=str(root), kind=kind))
            db.flush()
            ids.append(lib.id)
        return ids[-1], root

    yield make
    with session_scope() as db:
        for lib in db.scalars(select(Library).where(Library.id.in_(ids))).all():
            db.execute(update(Comic).where(Comic.library_id == lib.id).values(book_id=None))
            db.execute(delete(Comic).where(Comic.library_id == lib.id))
            shutil.rmtree(lib.path)
            db.delete(lib)


def _scan(lib_id: int) -> dict:
    with session_scope() as db:
        return scanner.scan_library(db, db.get(Library, lib_id))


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


def test_comics_in_an_unreadable_folder_are_not_marked_missing(own_library, monkeypatch):
    lib_id, root = own_library("comic")
    hidden = make_cbz(root / "Shieldpub" / "Shielded" / "Shielded 001.cbz")
    gone = make_cbz(root / "Shieldpub" / "Vanished" / "Vanished 001.cbz")
    with session_scope() as db:
        hidden_id, gone_id = import_file(db, hidden).id, import_file(db, gone).id
    assert _scan(lib_id)["errors"] == 0
    gone.unlink()
    with monkeypatch.context() as mp:
        _unreadable(mp, hidden.parent)
        stats = _scan(lib_id)
        assert stats["errors"] == 1 and stats["missing"] == 1
    assert not _missing(hidden_id) and _missing(gone_id)  # a file really gone is still found out
    shutil.rmtree(hidden.parent)
    make_cbz(root / "Shieldpub" / "Other" / "Other 001.cbz")
    _scan(lib_id)
    assert _missing(hidden_id)  # a folder really gone too


def test_a_hand_made_link_survives_an_unreadable_folder(own_library, monkeypatch):
    lib_id, root = own_library("book")
    with session_scope() as db:
        main = import_file(db, _pdf(root / "Shieldnovel" / "Shieldnovel.pdf"))
        extra = import_file(db, _pdf(root / "Elsewhere" / "Maps of the coast.pdf"))
        book_files.link(db, extra, main, ROLE_ATTACHMENT)
        db.commit()
        main_id, extra_id, folder = main.id, extra.id, Path(main.path).parent
    with monkeypatch.context() as mp:
        _unreadable(mp, folder)
        _scan(lib_id)
    _scan(lib_id)
    assert not _missing(main_id)
    with session_scope() as db:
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


# --- audiobooks, video courses, podcasts -----------------------------------------------------------------------------

MEDIA = {"audiobook": (Audiobook, "mp3", lambda row: [t.rel_path for t in row.tracks]),
         "video": (VideoCourse, "mp4", lambda row: [x.rel_path for x in row.lessons]),
         "podcast": (Podcast, "mp3", lambda row: [e.audio_rel for e in row.episodes])}


def _files(root: Path, *rels: str) -> None:
    for n, rel in enumerate(rels):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(bytes([n + 1]) * (500 + n))


@pytest.fixture
def media(own_library):
    made = []

    def make(kind: str):
        lib_id, root = own_library(kind)
        made.append(MEDIA[kind][0])

        def rows() -> dict[str, tuple[int, bool, list[str]]]:
            model, _ext, files = MEDIA[kind]
            with session_scope() as db:
                return {row.path[len(str(root)) + 1:]: (row.id, row.missing, files(row))
                        for row in db.scalars(select(model).where(model.library_id == lib_id))}
        return lib_id, root, rows

    yield make
    with session_scope() as db:
        for model in made:
            for row in db.scalars(select(model).join(Library).where(Library.name.startswith("Shield "))):
                db.delete(row)


@pytest.mark.parametrize("blind", ["North", "North/Harbour 1", ""])
@pytest.mark.parametrize("kind", MEDIA)
def test_media_in_an_unreadable_folder_are_not_marked_missing(media, monkeypatch, kind, blind):
    lib_id, root, rows = media(kind)
    ext = MEDIA[kind][1]
    _files(root, *(f"{area}/Harbour {n}/0{t} part.{ext}" for area in ("North", "South") for n in (1, 2) for t in (1, 2)))
    _scan(lib_id)
    before = rows()
    assert set(before) == {"North/Harbour 1", "North/Harbour 2", "South/Harbour 1", "South/Harbour 2"}
    shutil.rmtree(root / "South/Harbour 2")
    with monkeypatch.context() as patch:
        _unreadable(patch, root / blind if blind else root)
        stats = _scan(lib_id)
    assert stats["errors"] == 1 if blind else stats["skipped"]
    during = rows()
    if blind:  # what is really gone where the scan could look is still found out
        assert stats["missing"] == 1 and during.pop("South/Harbour 2")[1] is True
        del before["South/Harbour 2"]
    assert during == before
    _scan(lib_id)
    assert {k: v for k, v in rows().items() if k in before and k != "South/Harbour 2"} \
        == {k: v for k, v in before.items() if k != "South/Harbour 2"}


@pytest.mark.parametrize("kind", ["audiobook", "video"])
def test_one_unreadable_chapter_neither_empties_nor_splits_what_it_belongs_to(media, monkeypatch, kind):
    lib_id, root, rows = media(kind)
    ext = MEDIA[kind][1]
    _files(root, *(f"Ferry/CD{d}/0{t} part.{ext}" for d in (1, 2) for t in (1, 2)))
    _scan(lib_id)
    before = rows()
    assert set(before) == {"Ferry"} and len(before["Ferry"][2]) == 4
    _files(root, f"Ferry/CD2/03 part.{ext}")
    with monkeypatch.context() as patch:
        _unreadable(patch, root / "Ferry/CD1")
        assert _scan(lib_id)["errors"] == 1
        assert rows() == before
    _scan(lib_id)
    assert len(rows()["Ferry"][2]) == 5


def test_what_is_gone_is_not_out_of_sight():
    unlisted: set[str] = set()
    for number in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
        out_of_sight.note(OSError(number, "x"), "/shelf/Gone", unlisted)
    out_of_sight.note(PermissionError(errno.EACCES, "x"), "/shelf/Ferry/CD1", unlisted)
    assert unlisted == {"/shelf/Ferry/CD1"}
    assert out_of_sight.hides(unlisted, "/shelf/Ferry", ["CD1/01.mp3", "CD2/01.mp3"])
    assert out_of_sight.hides(unlisted, "/shelf/Ferry/CD1/Inner", [])
    assert not out_of_sight.hides(unlisted, "/shelf/Ferry", ["CD2/01.mp3", "CD10/01.mp3"])
    assert not out_of_sight.hides(unlisted, "/shelf/Ferry 2", ["CD1/01.mp3"])
    assert out_of_sight.beside("/shelf", {"/shelf/Ferry"}) and out_of_sight.beside("/shelf/Ferry/CD2", {"/shelf/Ferry"})
    assert not out_of_sight.beside("/shelf/Ferry", {"/shelf/Ferry 2"})
