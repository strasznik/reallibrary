"""0.51: a book can be a comic archive. A CBZ/CBR/CB7/CBT in a Books
library is a book of its own read page by page like a comic (pages, cover, content hash, the page reader, OPDS with
page streaming), named like a book; a plain ZIP/RAR/7z there stays a book's attachment. Next to an EPUB of the same
name it is one of the book's formats, never an attachment. The Dump accept and "move to library" file it into Books
(no WRONG_LIBRARY_KIND); ComicInfo.xml follows the artbook rule. Made-up names only."""

from pathlib import Path

from sqlalchemy import select

from app.api.opds import _comic_entry
from app.db import session_scope
from app.models import FMT_ATTACHMENT, FMT_BOOK, ROLE_FORMAT, Comic, Library
from app.services import book_files, books, organizer, pages, replace, scanner
from app.services.comicinfo_writer import is_comic_archive
from tests.test_book_files import _books, _file, _scan
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

import bookfiles  # noqa: E402,I001 (scripts/ on the path through test_book_files)


def _comics(db, root: Path) -> Library:
    return db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))


def test_the_types_a_books_library_holds():
    lib = Library(name="Books", path="/nowhere/Books", kind="book")
    exts = scanner.library_exts(lib)
    assert {".cbz", ".cbr", ".cb7", ".cbt"} <= exts  # books in comic archives
    assert {".zip", ".rar", ".7z", ".epub", ".pdf"} <= exts  # attachments and e-books as before
    assert ".tar" not in exts
    assert books.is_book_archive_name("Title.CBZ") and not books.is_book_archive_name("Title.zip")
    in_books = Comic(file_ext=".cbz", format=FMT_BOOK, library=lib)
    assert books.is_page_archive(in_books) and not books.is_ebook(in_books)
    assert not books.is_page_archive(Comic(file_ext=".zip", format=FMT_ATTACHMENT, library=lib))  # an attachment


def test_a_cbz_in_books_is_a_book_read_page_by_page(libs):  # noqa: F811
    path = make_cbz(libs / "Books" / "Jane Ztest" / "Sekretna Ksiega Ztest.cbz", pages=4)
    extras = _file(libs / "Books" / "Jane Ztest" / "Sekretna Ksiega Ztest - maps.zip")
    with session_scope() as db:
        lib = _books(db, libs)
        assert {path, extras} <= {p for p, _ in scanner.library_files(lib, Path(lib.path))}
        book, att = _scan(db, lib, path, extras)
        db.commit()
        assert book.format == FMT_BOOK and book.page_count == 4 and len(book.pages_json) > 2
        assert book.content_hash  # pages compared for duplicates, like a comic
        assert book.cover_width and pages.cover_path(book).exists()
        assert book.series_name == "Sekretna Ksiega Ztest" and book.title == "Sekretna Ksiega Ztest"
        assert "Jane Ztest" in (book.creators_json or "")  # the author folder, like an e-book
        assert book.book_id is None and book.file_role in ("", None)  # a book of its own
        assert book.meta_status != "skipped"  # waits for the book fill, never ComicVine
        assert att.format == FMT_ATTACHMENT  # the plain ZIP stays an attachment
        # the page reader opens it
        data, ext = pages.read_page(book, 0)
        assert data and ext in (".jpg", ".jpeg")
        # what may replace it: another comic archive (it has pages)
        assert replace.replace_kind(book) == "comic"
        # ComicInfo.xml follows the artbook rule (opt-in like any comic archive); the ZIP never
        assert is_comic_archive(book) and not is_comic_archive(att)


def test_next_to_an_epub_of_the_same_name_it_is_a_format_never_an_attachment(libs):  # noqa: F811
    folder = libs / "Books" / "John Ztest"
    epub = bookfiles.make_epub(folder / "Ztest Saga.epub", "Ztest Saga", ["John Ztest"])
    cbz = make_cbz(folder / "Ztest Saga.cbz")
    other = make_cbz(folder / "Ztest Saga - Artbook.cbz")  # starts with the book's name: still a book of its own
    with session_scope() as db:
        lib = _books(db, libs)
        e, c, o = _scan(db, lib, epub, cbz, other)
        book_files.regroup(db, lib, folder)
        db.commit()
        for row in (e, c, o):
            db.refresh(row)
        assert e.book_id is None  # the EPUB is the book (the browser's first choice)
        assert c.book_id == e.id and c.file_role == ROLE_FORMAT  # the CBZ one of its formats
        assert o.book_id is None and o.suggested_book_id is None  # never suggested as an attachment
        assert book_files.PREFERRED.index(".cbz") > book_files.PREFERRED.index(".pdf")


def test_the_dump_accept_files_a_cbz_book_into_books(libs):  # noqa: F811
    src = make_cbz(libs / "Dump" / "Sekretna Ztest Karlow.cbz", pages=3)
    with session_scope() as db:
        lib = _books(db, libs)
        comic = import_file(db, src)
        item = organizer.propose(db, comic)
        item.library_id, item.format = lib.id, FMT_BOOK  # chosen by the user: Books, format Book
        item.edited_json = '["library_id", "format"]'
        organizer.refresh_destination(db, item)
        organizer.apply_item(db, item, allow_duplicate=True)
        db.commit()
        dest = Path(comic.path)
        assert dest.is_file() and lib.path in str(dest) and not src.exists()
        assert comic.library_id == lib.id and comic.format == FMT_BOOK
        assert books.is_page_archive(comic) and pages.read_page(comic, 0)[0]
        # a rescan of its new place keeps it a book with pages
        again = scanner.process_file(db, lib, dest, dest.stat())
        assert again.id == comic.id and again.format == FMT_BOOK and again.page_count == 3


def test_a_cbz_in_dump_books_is_an_evident_book(libs):  # noqa: F811
    src = make_cbz(libs / "Dump" / "Books" / "Ztest Author - Ztest Tale.cbz", pages=2)
    with session_scope() as db:
        lib = _books(db, libs)
        comic = import_file(db, src)
        assert comic.format == FMT_BOOK and comic.page_count == 2  # read with its pages, not as an e-book
        assert organizer.evident_book(db, comic)
        item = organizer.propose(db, comic)
        assert item.library_id == lib.id and item.format == FMT_BOOK
        db.rollback()


def test_move_to_library_takes_a_cbz_into_books(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Ztest Moved" / "Ztest Moved Book.cbz")
    with session_scope() as db:
        lib = _books(db, libs)
        comic = import_file(db, path)
        assert comic.library_id == _comics(db, libs).id
        organizer.move_to_library(db, comic, lib)  # was WRONG_LIBRARY_KIND before 0.51
        db.commit()
        assert comic.library_id == lib.id and comic.format == FMT_BOOK and Path(comic.path).is_file()


def test_opds_offers_a_cbz_book_whole_and_page_by_page(libs):  # noqa: F811
    path = make_cbz(libs / "Books" / "Ztest Opds" / "Ztest Opds Book.cbz")
    extras = _file(libs / "Books" / "Ztest Opds" / "Ztest Opds Book.zip")
    with session_scope() as db:
        lib = _books(db, libs)
        book, att = _scan(db, lib, path, extras)
        book_files.regroup(db, lib, path.parent)
        db.commit()
        entry = _comic_entry(book, "/opds", None)
        assert f"/comics/{book.id}/file" in entry and "opds-pse/stream" in entry
        assert "opds-pse/stream" not in _comic_entry(book, "/opds", None, exts={".cbz"})  # a typed key: whole files
        from app.api.opds import _visible

        visible = set(db.scalars(_visible(select(Comic.id).where(Comic.library_id == lib.id))))
        assert book.id in visible and att.id not in visible
