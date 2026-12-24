"""Own notes of two items whose files differ only in their extension: a folder each, and the notes that are there
already stay where they are. A book's formats go on sharing the book's folder."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, OwnPlace
from app.services import own_files
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

pytestmark = pytest.mark.usefixtures("polish_install")


def _file(db, libs: Path, name: str) -> Comic:  # noqa: F811
    return import_file(db, make_cbz(libs / "Comics" / "Stem House" / name))


def _write(db, comic: Comic, text: str) -> Path:
    own_files.settle(db, "comic", comic)
    level = own_files.level(db, "comic", comic)
    own_files.write_note(level, text, None)
    return level.path


def _read(db, comic: Comic) -> str:
    return own_files.read(own_files.level(db, "comic", comic))["text"]


def test_each_file_has_its_own_note(libs):  # noqa: F811
    with session_scope() as db:
        first, second = _file(db, libs, "Stem Hero 001.cbz"), _file(db, libs, "Stem Hero 001.zip")
        other = _file(db, libs, "Stem Hero 001.5.cbz")  # another stem
        here = Path(first.path).parent / "Moje"
        assert _write(db, first, "of the CBZ") == here / "Stem Hero 001"
        assert _read(db, second) == ""
        assert _write(db, second, "of the ZIP") == here / "Stem Hero 001.zip"
        assert _write(db, other, "of 1.5") == here / "Stem Hero 001.5"
        assert [_read(db, c) for c in (first, second, other)] == ["of the CBZ", "of the ZIP", "of 1.5"]
        own_files.follow_all(db)
        assert [_read(db, c) for c in (first, second, other)] == ["of the CBZ", "of the ZIP", "of 1.5"]
        first.trashed = True  # the first one goes: the other's note does not move into its folder
        db.flush()
        own_files.follow_all(db)
        assert _read(db, second) == "of the ZIP" and (here / "Stem Hero 001" / "Notatka.md").read_text() == "of the CBZ"


def test_notes_that_are_there_keep_their_folder(libs):  # noqa: F811
    with session_scope() as db:
        first, second = _file(db, libs, "Stem Moon 001.cbz"), _file(db, libs, "Stem Moon 001.zip")
        folder = Path(second.path).parent / "Moje" / "Stem Moon 001"
        db.add(OwnPlace(kind="comic", entity_id=second.id, path=str(folder)))  # written before the first had any
        folder.mkdir(parents=True)
        (folder / "Notatka.md").write_text("of the ZIP")
        db.flush()
        assert _read(db, second) == "of the ZIP" and _read(db, first) == ""
        assert _write(db, second, "more of the ZIP") == folder
        assert _write(db, first, "of the CBZ") == folder.with_name("Stem Moon 001.cbz")
        assert _read(db, second) == "more of the ZIP"


def test_the_formats_of_a_book_share_the_books_folder(libs):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Stem Books", path=str(libs / "StemBooks"), kind="book", sort_order=95)
        db.add(lib)
        db.flush()
        rows = []
        for n, (ext, role) in enumerate((("pdf", "attachment"), ("epub", ""), ("mobi", ""))):
            path = libs / "StemBooks" / f"Stem Garden.{ext}"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"x")
            rows.append(Comic(path=str(path), file_name=path.name, file_ext=f".{ext}", library_id=lib.id, format="book",
                              file_size=1, file_mtime=float(n), file_role=role))
            db.add(rows[-1])
            db.flush()
        extra, book, mobi = rows
        mobi.book_id = book.id
        db.flush()
        folder = libs / "StemBooks" / "Moje" / "Stem Garden"
        # an attachment that is not the book's yet has no say; a format's notes are the book's
        assert own_files.computed_root(db, "comic", book) == own_files.computed_root(db, "comic", extra) == folder
        assert own_files.computed_root(db, "comic", own_files.entity(db, "comic", mobi.id)) == folder
        lib_id = lib.id
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.library_id == lib_id).order_by(Comic.book_id.desc())):
            db.delete(comic)
        db.flush()
        db.delete(db.get(Library, lib_id))
