"""A marker word after a separator in the
name makes an archive or a document a book's attachment (never unpacked, never a book of its own); the name without the
marker matches the book in the Dump or, accepted before, in a Books library, and the accept files it next to that book
under its name + the marker, linked as an attachment. A shop written with its domain ("-Ebookpoint.pl") is the shop.
Made-up names only."""

import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select, update

from app import settings_store
from app.db import session_scope
from app.models import ROLE_ATTACHMENT, Comic, DuplicateGroup, OrganizeItem
from app.services import book_files, dump_attachments, dump_book_frames, dump_books, organizer, unzip
from app.services.book_files import has_marker, is_attachment_type, marker_split, own_key
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

SLUG = "zz1123-prosty-start-jan-zorn-ola-zorn"


@pytest.fixture(autouse=True)
def _clean(libs):  # noqa: F811
    dump_books.forget()
    with session_scope() as db:
        settings_store.set_setting(db, "unpack_zips", True)
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.status == "pending").values(status="resolved"))
        for c in db.scalars(select(Comic).where(Comic.file_name.ilike("%zz1123%"))):
            c.missing = True


def _zip(path: Path, files=("Book.epub", "b.txt")) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name in files:
            zf.writestr(name, b"x" * 50 + name.encode() + str(path).encode())
    return path


def _pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (300, 420), (200, 200, 200)).save(path, "PDF", title=path.stem)
    return path


def _library_book(db, libs, slug=SLUG, folder="Zz1123 Writer/Zz1123 Start"):  # noqa: F811
    lib = _books_lib(db, libs)
    epub = bookfiles.make_epub(Path(lib.path) / folder / f"{slug}-ebookpoint.epub", f"Zz1123 {slug[-8:]}",
                               ["Zz1123 Writer"])
    book = import_file(db, epub)
    db.flush()
    return lib, book


def _dump(db, path: Path) -> tuple[Comic, OrganizeItem]:
    comic = import_file(db, path)
    item = organizer.propose(db, comic)
    db.flush()
    return comic, item


def test_the_marker_rule():
    assert marker_split("X-dodatek.zip") == ("X", "dodatek")
    assert marker_split("Python - kody źródłowe.zip") == ("Python", "kody źródłowe")
    assert marker_split("X (extras).zip") == ("X", "extras") and marker_split("X_kody.zip") == ("X", "kody")
    assert marker_split("x-Ebookpoint.pl-notatki.txt") == ("x-Ebookpoint.pl", "notatki")
    assert marker_split("Tytuł - Materiały - cz1.zip") is None  # only at the end
    assert marker_split("Notes from Underground.txt") is None  # the first word is no marker
    assert marker_split("Robert C. Martin - Clean Code.pdf") is None  # a bare space is no separator
    assert marker_split("Fiodor Dostojewski - Notes from Underground.pdf") is None
    assert marker_split("Kodowanie.zip") is None  # a whole word only
    assert marker_split("Clean-Code.pdf") == ("Clean", "Code")  # a marker tail: a document still needs a book
    assert has_marker("x_ściąga.pdf") and has_marker("x (errata).pdf") and not has_marker("x-dodatek.epub")
    assert is_attachment_type("x.zip") and not is_attachment_type("x-notatki.txt")  # documents: decided with a book
    assert own_key("ZZ-Book-Dodatek.zip") == "zz-book" and own_key("zz-book.zip") == "zz-book"
    # the shop with its domain is the shop
    assert dump_book_frames.name_info("x-Ebookpoint.pl.mobi").norm == dump_book_frames.name_info("x-ebookpoint.epub").norm
    assert dump_book_frames.name_info("x_helion.pl.pdf").norm == "x"


@pytest.mark.parametrize("name", ["Robert C. Martin - Clean Code.pdf", "Clean-Code.pdf",
                                  "Fiodor Dostojewski - Notes from Underground.pdf"])
def test_documents_without_a_book_of_their_name_stay_books(libs, name):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        path = _pdf(libs / "Dump" / "Books" / "Zz1123 titles" / name)
        c, item = _dump(db, path)
        assert c.format == "book" and dump_attachments.card(db, item, c) is None
        c.missing = True  # the next case's file has another name: no row of this one in its way


def test_an_archive_with_a_two_word_marker_tail_is_never_unpacked(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        c, _ = _dump(db, _zip(libs / "Dump" / "Books" / "Zz1123 py" / "Python - kody źródłowe.zip"))
        assert c.unpack_status is None and c.format == "attachment"


def test_notes_next_to_their_book_are_its_attachment(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zz1123 clean"
        book, ib = _dump(db, _pdf(base / "Clean Code.pdf"))
        notes = base / "Clean Code - notatki.txt"
        notes.write_text("notatki", encoding="utf-8")
        c, item = _dump(db, notes)
        assert c.format == "attachment" and dump_attachments.card(db, item, c)["comic_id"] == book.id
        assert book.format == "book"


def test_a_marker_zip_is_never_unpacked_and_a_plain_bundle_still_is(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        marked, _ = _dump(db, _zip(libs / "Dump" / "Books" / "Zz1123 m" / "zz1123-something-dodatek.zip"))
        assert marked.unpack_status is None and marked.format == "attachment"
        plain, _ = _dump(db, _zip(libs / "Dump" / "Zz1123 bundle.zip"))
        assert plain.unpack_status == "pending"  # an e-book bundle without a marker or a book of its name: as before
        plain.missing = True  # not left in the Dump for another test's unpacking
        Path(plain.path).unlink()


def test_a_marker_zip_goes_with_the_library_book_and_lands_next_to_it(libs):  # noqa: F811
    with session_scope() as db:
        lib, book = _library_book(db, libs)
        att, item = _dump(db, _zip(libs / "Dump" / "Books" / f"{SLUG}-dodatek.zip"))
        assert att.unpack_status is None and att.format == "attachment"
        card = dump_attachments.card(db, item, att)
        assert card["in_library"] and card["library_book"]["id"] == book.id and card["comic_id"] is None
        dest = dump_attachments.destination(db, item, att)
        assert dest == Path(book.path).parent / f"{SLUG}-ebookpoint-dodatek.zip"
        organizer.apply_item(db, item)
        db.commit()
        att = db.get(Comic, att.id)
        assert Path(att.path) == dest and dest.exists()
        assert att.book_id == book.id and att.file_role == ROLE_ATTACHMENT


def test_a_zip_without_a_marker_named_after_a_library_book_is_not_unpacked(libs):  # noqa: F811
    with session_scope() as db:
        _library_book(db, libs, slug=SLUG + "-b")
        att, _ = _dump(db, _zip(libs / "Dump" / "Books" / f"{SLUG}-b.zip"))
        assert att.unpack_status is None


def test_an_ambiguous_library_match_gives_nothing(libs):  # noqa: F811
    with session_scope() as db:
        _library_book(db, libs, slug=SLUG + "-c-tom-1", folder="Zz1123 W/One")
        _library_book(db, libs, slug=SLUG + "-c-tom-2", folder="Zz1123 W/Two")
        att, item = _dump(db, _zip(libs / "Dump" / "Books" / f"{SLUG}-c-dodatek.zip"))
        assert att.unpack_status is None  # still never unpacked: the marker says so
        assert dump_attachments.card(db, item, att) is None and dump_attachments.destination(db, item, att) is None


def test_a_failed_unpack_row_is_settled_once_it_qualifies(libs):  # noqa: F811
    with session_scope() as db:
        _library_book(db, libs, slug=SLUG + "-d")
        z = _zip(libs / "Dump" / "Books" / f"{SLUG}-d-kody.zip")
        att = import_file(db, z)
        unzip.mark_pending(att, z)
        unzip.fail(att, "Too many files in the ZIP (12814, at most 5000)")
        db.flush()
        assert att.id in dump_attachments.misread(db)
        item = organizer.propose(db, att)
        db.flush()
        assert att.unpack_status is None and att.error is None and att.format == "attachment"
        assert dump_attachments.card(db, item, att)["in_library"]


def test_notes_txt_with_a_pl_shop_spelling_go_with_the_library_book(libs):  # noqa: F811
    slug = SLUG + "-mozg"
    with session_scope() as db:
        _, book = _library_book(db, libs, slug=slug)
        notes = libs / "Dump" / "Books" / f"{slug}-Ebookpoint.pl-notatki.txt"
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_text("notatki do książki", encoding="utf-8")
        att, item = _dump(db, notes)
        assert att.format == "attachment" and item.format != "book"
        assert dump_attachments.card(db, item, att)["library_book"]["id"] == book.id
        organizer.apply_item(db, item)
        db.commit()
        att = db.get(Comic, att.id)
        assert att.file_name == f"{slug}-ebookpoint-notatki.txt" and att.book_id == book.id


def test_a_plain_txt_book_stays_a_book(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        txt = libs / "Dump" / "Books" / "Zz1123 Plain Story.txt"
        txt.parent.mkdir(parents=True, exist_ok=True)
        txt.write_text("Once upon a time. " * 50, encoding="utf-8")
        c, item = _dump(db, txt)
        assert c.format == "book" and dump_attachments.card(db, item, c) is None


def test_a_marker_zip_next_to_its_dump_book_keeps_the_marker_on_accept(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zz1123 pair"
        pdf = _pdf(base / f"{SLUG}-e-ebookpoint.pdf")
        cz, iz = _dump(db, _zip(base / f"{SLUG}-e-dodatek.zip"))
        cp, ip = _dump(db, pdf)
        assert dump_attachments.card(db, iz, cz)["comic_id"] == cp.id
        organizer.apply_item(db, ip)
        db.commit()
        cz = db.get(Comic, cz.id)
        assert cz.file_name.endswith("-dodatek.zip") and cz.book_id == book_files.book_of(db, cz).id
