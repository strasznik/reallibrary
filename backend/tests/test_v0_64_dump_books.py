"""0.64: a Dump e-book that is a library book in another format (or another quality
of the same format) is proposed as the library shows the book, joins its series' frame and, accepted, becomes the
book's other format (services/dump_books.py). Made-up names only. The shape: an EPUB in Books, a PDF
of it in the Dump whose only author is in its file name, as a single word that does not look like a person's name."""

import json
import sys
from pathlib import Path

import pytest
from app.api.manage import _item_dict
from app.db import session_scope
from app.models import Comic, DuplicateGroup, OrganizeItem, Series
from app.services import book_versions, dump_books, organizer, scanner
from PIL import Image
from sqlalchemy import func, select, update
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

AUTHOR = "Zz064morrow"  # one word: books.looks_like_name says no, as for some real pen names
TITLE = "Zz064 Quiet Harbour"
PUBLISHER = "Zz064 Press"


@pytest.fixture(autouse=True)
def _clean(libs):
    dump_books.forget()
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.status == "pending").values(status="resolved"))
        for c in db.scalars(select(Comic).where(Comic.file_name.like("%Zz064%"))):
            c.missing = True  # out of the shared Books library's lists and duplicate passes of other modules


def _image_pdf(path: Path, pages: int = 3) -> Path:
    """A scan-like PDF without a title or author of its own (a typical Dump file)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    images = [Image.new("L", (300, 420), 200 - 10 * i) for i in range(pages)]
    images[0].save(path, "PDF", save_all=True, append_images=images[1:])
    return path


def _library_book(db, libs, title=TITLE, *, folder="Zz064 Press", chapters=4, isbn=None, language="pl"):
    # the Books library the Dump proposes (the first switched-on one in the libraries' order): other modules of the
    # suite may leave a second Books library behind
    lib = organizer.books_library(db) or _books_lib(db, libs)
    path = bookfiles.make_epub(Path(lib.path) / folder / title / f"{AUTHOR} - {title}.epub", title, [AUTHOR],
                               publisher=PUBLISHER, year=2025, language=language, chapters=chapters, isbn=isbn)
    book = scanner.process_file(db, lib, path, path.stat())
    book.book_type = "Zz064 Fiction"
    db.flush()
    assert book.series_id is not None and book.book_id is None
    return lib, book


def _dump(db, libs, path: Path) -> tuple[Comic, OrganizeItem]:
    comic = import_file(db, path)
    item = organizer.propose(db, comic)
    db.flush()
    return comic, item


def test_another_format_is_proposed_and_filed_as_the_library_book(libs):
    with session_scope() as db:
        lib, book = _library_book(db, libs)
        series = db.get(Series, book.series_id)
        series.year = 2025
        series_count = db.scalar(select(func.count(Series.id)).where(Series.library_id == lib.id))
        comic, item = _dump(db, libs, _image_pdf(libs / "Dump" / "Books" / f"{AUTHOR} - {TITLE}.pdf"))
        assert comic.library.is_dump and comic.format == "book" and comic.book_id is None
        assert json.loads(comic.creators_json or "{}") == {}  # no author but the file name's
        assert comic.file_size != book.file_size

        # the proposal: the library book's values
        assert item.library_id == lib.id
        assert (item.series, item.title, item.year, item.publisher, item.author, item.book_type) == \
            (series.name, TITLE, 2025, PUBLISHER, AUTHOR, "Zz064 Fiction")
        assert json.loads(item.edited_json or "[]") == []  # proposed, not the owner's
        # next to the book, named after it, this file's type
        assert Path(item.dest_path) == Path(book.path).with_suffix(".pdf")
        assert item.message is None

        # the frame: the library series, never a new one
        existing = organizer.existing_series(db, item, comic)
        assert existing is not None and existing["id"] == series.id and existing["book"] and existing["joins"]
        assert (existing["name"], existing["year"]) == (series.name, 2025)

        # the card
        entry = _item_dict(item, comic, db)
        assert entry["library_book"] == {"book_id": book.id, "title": TITLE, "book_format": "EPUB", "format": "PDF",
                                         "joins": "format", "room": True, "how": "title"}
        assert entry["book_version"] is None  # another format: no quality version box
        assert entry["replace_candidate"] is None and entry["library_match"] is None
        assert entry["file_authors"] == AUTHOR and entry["author"] is None
        assert entry["existing_series"]["id"] == series.id and entry["new_run_year"] is None

        # accepted: another format of the book, nothing new in the library's lists
        organizer.apply_item(db, item)
        db.commit()
        db.refresh(comic)
        assert (comic.book_id, comic.file_role, comic.series_id) == (book.id, "format", None)
        assert not comic.library.is_dump and Path(comic.path) == Path(book.path).with_suffix(".pdf")
        assert comic.language == "pl" and comic.language_source == book.language_source  # the book's: the file had none
        assert json.loads(comic.creators_json)["author"] == [AUTHOR]
        assert db.scalar(select(func.count(Series.id)).where(Series.library_id == lib.id)) == series_count
        assert db.get(Comic, book.id).series_id == series.id and db.get(Comic, book.id).book_id is None
        assert [c.id for c in book_versions.files_of(db, book)] == [book.id, comic.id]


def test_same_format_other_size_offers_a_quality_version_not_a_format(libs):
    with session_scope() as db:
        lib, book = _library_book(db, libs, "Zz064 Two Sizes", chapters=3)
        path = bookfiles.make_epub(libs / "Dump" / "Books" / "Zz064 Two Sizes (retail).epub", "Zz064 Two Sizes",
                                   [AUTHOR], chapters=9, language="pl")
        comic, item = _dump(db, libs, path)
        assert comic.file_size != book.file_size  # not the same bytes (those never leave the Dump)
        assert item.series == db.get(Series, book.series_id).name and item.year == 2025

        entry = _item_dict(item, comic, db)
        assert entry["library_book"]["joins"] == "version" and entry["library_book"]["room"]
        # the 0.59 box; 0.66 (the same book, another size, is a quality version): ticked by default
        sizes = {"size_label", "book_sizes"}  # the size options it would make (High / Low)
        assert {k: v for k, v in entry["book_version"].items() if k not in sizes} == {
            "book_id": book.id, "title": "Zz064 Two Sizes", "family": "epub", "format": "EPUB", "versions": 1,
            "room": True, "on_accept": True, "own": False}
        assert {entry["book_version"]["size_label"], entry["book_version"]["book_sizes"][0]["label"]} == {"high", "low"}
        assert entry["replace_candidate"] is None
        assert organizer.existing_series(db, item, comic)["id"] == book.series_id

        # 0.66: a plain accept joins it as another quality version of the book
        assert dump_books.joins_on_accept(db, item, comic).id == book.id
        organizer.apply_item(db, item)
        db.commit()
        db.refresh(comic)
        assert (comic.book_id, comic.file_role) == (book.id, "format") and not comic.library.is_dump
        assert [c.id for c in book_versions.versions_of(db, comic)] == [book.id, comic.id]


def test_an_unticked_version_is_accepted_as_a_book_of_its_own(libs):
    """0.66: the owner unticks "joins as another quality version" on the card (``own_book``): a book of its own."""
    with session_scope() as db:
        lib, book = _library_book(db, libs, "Zz064 Own Copy", chapters=3)
        path = bookfiles.make_epub(libs / "Dump" / "Books" / "Zz064 Own Copy (retail).epub", "Zz064 Own Copy",
                                   [AUTHOR], chapters=8, language="pl")
        comic, item = _dump(db, libs, path)
        organizer.update_item(db, item, {"own_book": True})
        db.flush()
        hint = _item_dict(item, comic, db)["book_version"]
        assert hint["own"] is True and hint["on_accept"] is False
        assert dump_books.joins_on_accept(db, item, comic) is None
        organizer.update_item(db, item, {"own_book": False})  # ticked again: joins
        db.flush()
        assert dump_books.joins_on_accept(db, item, comic).id == book.id
        organizer.update_item(db, item, {"own_book": True})
        db.flush()
        organizer.apply_item(db, item)
        db.commit()
        db.refresh(comic)
        assert comic.book_id is None and not comic.library.is_dump
        # the owner's choice is kept: the duplicate detection does not link it as a version afterwards
        assert book_versions.taken_out(comic)
        assert book_versions.other_bytes(comic, book) and book_versions.same_book(comic, book)  # else it would join
        from app.services import duplicates

        duplicates.detect(db)
        db.refresh(comic)
        assert comic.book_id is None


def test_a_title_the_owner_types_makes_it_a_book_of_its_own(libs):
    with session_scope() as db:
        lib, book = _library_book(db, libs, "Zz064 Renamed")
        comic, item = _dump(db, libs, _image_pdf(libs / "Dump" / "Books" / f"{AUTHOR} - Zz064 Renamed.pdf"))
        assert dump_books.match(db, item, comic) is not None and item.year == 2025

        organizer.update_item(db, item, {"title": "Zz064 Another Book"})
        db.flush()
        assert dump_books.match(db, item, comic) is None
        # proposed again from the file: none of the library book's values stay behind
        assert item.title == "Zz064 Another Book" and item.year is None and item.author is None
        assert item.book_type is None and item.publisher != PUBLISHER
        assert Path(item.dest_path).parent != Path(book.path).parent or \
            Path(item.dest_path).name != Path(book.path).with_suffix(".pdf").name
        entry = _item_dict(item, comic, db)
        assert entry["library_book"] is None and entry["book_version"] is None
        existing = entry["existing_series"]
        assert existing is None or not existing.get("book")

        # typing the same title back joins it again; the owner's edit stays his
        organizer.update_item(db, item, {"title": "Zz064 Renamed"})
        db.flush()
        organizer.propose(db, comic)
        assert dump_books.match(db, item, comic).book.id == book.id and item.year == 2025

        # an author the owner types that is not the book's: a book of its own too
        organizer.update_item(db, item, {"author": "Zz064 Someone Else"})
        db.flush()
        assert dump_books.match(db, item, comic) is None
        organizer.apply_item(db, item)
        db.commit()
        db.refresh(comic)
        assert comic.book_id is None


def test_isbn_joins_and_a_typed_title_or_language_keeps_it_apart(libs):
    isbn = "9780000000019"
    with session_scope() as db:
        lib, book = _library_book(db, libs, "Zz064 By Isbn", isbn=isbn)
        assert book.isbn == isbn
        # another name altogether, the same ISBN
        comic, item = _dump(db, libs, _image_pdf(libs / "Dump" / "Books" / "zz064 scan 0001.pdf"))
        comic.isbn = isbn
        organizer.propose(db, comic)
        found = dump_books.match(db, item, comic)
        assert found is not None and found.how == "isbn" and found.book.id == book.id
        assert item.title == "Zz064 By Isbn" and item.author == AUTHOR

        # the owner's title: the ISBN alone does not join
        organizer.update_item(db, item, {"title": "Zz064 Mine"})
        assert dump_books.match(db, item, comic) is None

        # another language is another book (a translation), whatever the name says
        other, other_item = _dump(db, libs, _image_pdf(libs / "Dump" / "Books" / f"{AUTHOR} - Zz064 By Isbn (en).pdf"))
        other.language, other.language_source = "en", "ocr"
        other.title = "Zz064 By Isbn"
        assert dump_books.match(db, other_item, other) is None
        # the language job's assumption for a file it could not read is no language (a scan without text: "en")
        other.language_source = "default"
        assert dump_books.match(db, other_item, other) is not None
        other.language = other.language_source = None
        assert dump_books.match(db, other_item, other) is not None


def test_comics_are_unchanged(libs):
    from tests.test_trash_and_dump import make_cbz

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / "Zz064 Comic v01 (2020).cbz"))
        item = organizer.propose(db, comic)
        assert item.format != "book" and dump_books.match(db, item, comic) is None
        assert _item_dict(item, comic, db)["library_book"] is None


def test_books_never_get_the_comics_another_run_note(libs, monkeypatch):
    """Rebased onto 0.64's run-aware Replace (replace.replacement_check): its "another run" note is about issues."""
    from app.api import manage
    from app.services import replace

    with session_scope() as db:
        lib, book = _library_book(db, libs, "Zz064 Run Note")
        comic, item = _dump(db, libs, bookfiles.make_epub(libs / "Dump" / "Books" / "Zz064 Lone Book.epub",
                                                          "Zz064 Lone Book", ["Zz064 Nobody"]))
        assert item.format == "book" and dump_books.match(db, item, comic) is None
        monkeypatch.setattr(replace, "replacement_check", lambda *a, **k: (None, [book]))
        entry = manage._item_dict(item, comic, db)
        assert entry["other_run_issues"] == [] and entry["replace_candidate"] is None
