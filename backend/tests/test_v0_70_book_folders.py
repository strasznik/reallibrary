"""0.70: Books libraries are filed by author, not publisher: "{author}/{series}" for a book in a cycle,
"{author}/{title}" without one (first author, "Unknown Author" fallback, safe names), configurable in Admin ->
Libraries -> Naming. Tidy up folders moves existing books with their other formats and attachments; the Dump accept
files new ones there; a publisher merge never moves books."""

import json
import sys
from pathlib import Path

from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import Comic, Library
from app.services import book_files, book_folders, organizer, reorganize
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _books(db, libs):  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == "book"))
    if lib is None:
        lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        db.add(lib)
        db.flush()
    return lib


def test_folder_parts():
    with session_scope() as db:
        assert book_folders.folder_parts(db, author="Andrzej Sapkowski", series="Wiedźmin", title="Krew elfów") \
            == ["Andrzej Sapkowski", "Wiedźmin"]
        # no cycle: the stand-in series is only the title
        assert book_folders.folder_parts(db, author="Stanisław Lem", series="Solaris", title="Solaris") \
            == ["Stanisław Lem", "Solaris"]
        assert book_folders.folder_parts(db, author="", series=None, title="Bez autora: tom/1") \
            == ["Unknown Author", "Bez autora - tom-1"]
        settings_store.set_setting(db, "folder_template_book", "{author}/{series} ({year})")
        assert book_folders.folder_parts(db, author="A B", series="Cycle", title="One", year=None) == ["A B", "Cycle"]
        db.rollback()


def test_tidy_up_moves_a_book_with_its_formats_and_attachments_by_author(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books(db, libs)
        old = Path(lib.path) / "Unknown Publisher" / "Folderbook Novel"
        old.mkdir(parents=True, exist_ok=True)
        bookfiles.make_epub(old / "Folderbook Novel.epub", "Folderbook Novel", ["Folda Author"])
        epub = import_file(db, old / "Folderbook Novel.epub")
        bookfiles.make_text_pdf(old / "Folderbook Novel.pdf", ["page one"], title="Folderbook Novel")
        pdf = import_file(db, old / "Folderbook Novel.pdf")
        (old / "Folderbook Novel.zip").write_bytes(b"PK\x05\x06" + b"\0" * 18)
        att = import_file(db, old / "Folderbook Novel.zip")
        for c in (epub, pdf, att):
            assign_series(db, c, lib)
        db.flush()
        book_files.regroup(db, lib, old)
        db.flush()
        main = book_files.book_of(db, epub) or epub
        assert {c.id for c in book_files.children(db, main)} >= {pdf.id, att.id} - {main.id}
        epub.creators_json = json.dumps({"author": ["Folda Author"]})
        pdf.creators_json = att.creators_json = epub.creators_json
        db.commit()
        ids = {epub.id, pdf.id, att.id}
        items = {i["comic_id"]: i for i in reorganize.plan(db) if i["comic_id"] in ids}
        assert set(items) == ids
        assert {Path(i["to"]).parent.as_posix() for i in items.values()} == {"Folda Author/Folderbook Novel"}
        out = reorganize.apply(db)
        assert out["failed"] == 0
        for cid in ids:
            c = db.get(Comic, cid)
            assert Path(c.path).parent == Path(lib.path) / "Folda Author" / "Folderbook Novel" and Path(c.path).exists()
        assert not old.exists() and not [i for i in reorganize.plan(db) if i["comic_id"] in ids]


def test_a_book_in_a_cycle_goes_to_the_cycle_folder(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books(db, libs)
        folder = Path(lib.path) / "Some Publisher"
        folder.mkdir(parents=True, exist_ok=True)
        bookfiles.make_epub(folder / "Cyclebook Two.epub", "Cyclebook Two", ["Cyc Writer"], series="Cyclebook Saga",
                            index="2")
        book = import_file(db, folder / "Cyclebook Two.epub")
        book.series_name, book.title = "Cyclebook Saga", "Cyclebook Two"
        assign_series(db, book, lib)
        db.commit()
        item = next(i for i in reorganize.plan(db) if i["comic_id"] == book.id)
        assert Path(item["to"]).parent.as_posix() == "Cyc Writer/Cyclebook Saga"
        db.rollback()


def test_the_dump_files_a_book_by_author(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books(db, libs)
        dump = libs / "Dump" / "Books"
        dump.mkdir(parents=True, exist_ok=True)
        bookfiles.make_epub(dump / "Dumpbook Alone.epub", "Dumpbook Alone", ["Dumpy Writer"])
        comic = import_file(db, dump / "Dumpbook Alone.epub")
        item = organizer.propose(db, comic)
        db.flush()
        if item.library_id != lib.id:
            organizer.update_item(db, item, {"library_id": lib.id})
            db.flush()
        organizer.update_item(db, item, {"author": "Dumpy Writer"})
        db.flush()
        dest = organizer.build_destination(db, item, comic)
        assert dest.parent == Path(lib.path) / "Dumpy Writer" / (item.title or item.series)
        assert "Unknown Publisher" not in str(dest)
        db.rollback()
