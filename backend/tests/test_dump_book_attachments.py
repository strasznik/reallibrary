"""A ZIP in Dump/Books named like a Dump book of its folder is that book's attachment
(services/dump_attachments.py), and the Books library suggests "X.zip" for "X-ebookpoint.pdf" (book_files.regroup).
The usual shape: a shop-slug PDF "...-ebookpoint.pdf" and a ZIP of code samples without the shop suffix.
Made-up names only."""

import logging
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select, update

from app.api.manage import _item_dict
from app.db import session_scope
from app.models import ROLE_ATTACHMENT, Comic, DuplicateGroup, OrganizeItem
from app.services import (
    book_files,
    dump_attachments,
    dump_book_types,
    dump_books,
    duplicates,
    organizer,
    scanner,
    sidecar,
)
from app.services.book_files import attachment_key
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

SLUG = "zz122-sposobow-na-cos-wydanie-ii-jan-zorn"  # the ZIP's name: the PDF's without the shop's suffix
AUTHOR = "Zz122 Writer"


@pytest.fixture(autouse=True)
def _clean(libs):  # noqa: F811
    dump_books.forget()
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.status == "pending").values(status="resolved"))
        for c in db.scalars(select(Comic).where(Comic.file_name.ilike("%zz122%"))):
            c.missing = True  # out of the shared libraries' lists and other modules' passes


def _pdf(path: Path, title: str | None = None, author: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {k: v for k, v in (("title", title), ("author", author)) if v}
    Image.new("RGB", (300, 420), (200, 200, 200)).save(path, "PDF", **meta)
    return path


def _zip(path: Path, files=("kody1.txt", "kody2.txt"), data: bytes = b"print('hello')\n") -> Path:
    """Bytes of its own per path (a copy of another test's ZIP would be re-attached to that row: same quick hash)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name in files:
            zf.writestr(name, data + name.encode() + str(path).encode())
    return path


def _dump(db, path: Path) -> tuple[Comic, OrganizeItem]:
    comic = import_file(db, path)
    item = organizer.propose(db, comic)
    db.flush()
    return comic, item


def _pair(db, libs, folder="Zz122 pair", slug=SLUG, title="Zz122 Sposoby na coś"):  # noqa: F811
    _books_lib(db, libs)
    base = libs / "Dump" / "Books" / folder
    pdf = _pdf(base / f"{slug}-ebookpoint.pdf", title, AUTHOR)
    zipped = _zip(base / f"{slug}.zip")
    cz, iz = _dump(db, zipped)  # the ZIP first: the order must not matter
    cp, ip = _dump(db, pdf)
    organizer.propose(db, cz)
    db.flush()
    return cp, ip, cz, iz


# --- the name rule -------------------------------------------------------------------------------------------------

def test_the_name_rule():
    book = "zz122-sposobow-na-cos-ebookpoint"
    assert attachment_key("ZZ122-Sposobow-na-cos-ebookpoint.zip", [book]) == book  # the same name, any case
    assert attachment_key("zz122-sposobow-na-cos.zip", [book]) == book  # the shop's suffix on the book only
    assert attachment_key("Title - kody.zip", ["title", "other"]) == "title"
    assert attachment_key("Title_extras.rar", ["title"]) == "title"
    # the most specific book a longer name starts with
    assert attachment_key("Title - Part 2 - maps.zip", ["title", "title - part 2"]) == "title - part 2"
    # two books the name could be the start of: no guessing
    assert attachment_key("Title.zip", ["title-ebookpoint", "title - tom 2"]) is None
    # a space alone is no separator: "Foundation and Empire" is another book
    assert attachment_key("Foundation.zip", ["foundation and empire"]) is None
    assert attachment_key("Foundation and Empire.zip", ["foundation"]) is None
    assert attachment_key("ab.zip", ["ab-c"]) is None  # too short to stand for a book's name
    assert attachment_key("Title.zip", []) is None


# --- the Dump --------------------------------------------------------------------------------------------------------

def test_a_zip_in_dump_books_is_read_as_an_attachment_never_as_an_ebook(libs, monkeypatch):  # noqa: F811
    zipped = _zip(libs / "Dump" / "Books" / "Zz122 read" / "Zz122 loose.zip")

    def boom(*a, **k):
        raise AssertionError("a ZIP must not be read as an e-book")

    monkeypatch.setattr(scanner, "read_book", boom)
    with session_scope() as db:
        _books_lib(db, libs)
        c = import_file(db, zipped)
        assert (c.format, c.file_role, c.error, c.read_stamp, c.page_count) == ("attachment", "attachment", None, None, 0)
        item = organizer.propose(db, c)
        assert not (item.message or "").startswith("Broken file")
        assert dump_attachments.card(db, item, c) is None  # no book of its name: as before, a file of its own


def test_the_zip_goes_with_the_book_of_its_name_and_moves_along(libs, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="app.audit")
    with session_scope() as db:
        cp, ip, cz, iz = _pair(db, libs)
        src_zip = Path(cz.path)
        assert cz.format == "attachment" and cz.error is None and iz.message is None
        card = _item_dict(iz, cz, db)["book_attachment"]
        assert card["comic_id"] == cp.id and card["file_name"] == cp.file_name and card["library_book"] is None
        # the ZIP goes where the book goes, under the book's name
        assert Path(iz.dest_path).parent == Path(ip.dest_path).parent
        assert Path(iz.dest_path).name == Path(ip.dest_path).stem + ".zip"
        assert _item_dict(ip, cp, db)["book_attachment"] is None  # the book's own card: no such note
        db.commit()

        organizer.apply_item(db, ip)
        db.commit()
        db.refresh(cz)
        db.refresh(iz)
        assert not src_zip.exists() and Path(cz.path).exists()
        assert Path(cz.path).parent == Path(cp.path).parent and Path(cz.path).stem == Path(cp.path).stem
        assert (cz.book_id, cz.file_role, cz.library_id) == (cp.id, ROLE_ATTACHMENT, cp.library_id)
        assert cz.series_id is None and iz.status == "applied" and iz.dest_path == cz.path
        assert cz.original_name == src_zip.name  # "Restore original name" knows where it came from
        assert (sidecar.read(Path(cz.path)) or {}).get("book", {}).get("of") == cp.file_name  # back after a DB loss
        assert not src_zip.parent.exists()  # the emptied Dump folder is gone
        assert any("FILE accept" in r.getMessage() and cz.file_name in r.getMessage() for r in caplog.records)
        # one book: the ZIP is no item of the lists and never a duplicate candidate
        assert duplicates.protected_reason(cz, [cp]) is not None


def test_the_zip_follows_the_library_book_its_book_joins(libs):  # noqa: F811
    title = "Zz122 Joined Book"
    with session_scope() as db:
        lib = organizer.books_library(db) or _books_lib(db, libs)
        epub = bookfiles.make_epub(Path(lib.path) / AUTHOR / title / f"{title}.epub", title, [AUTHOR], language="pl")
        book = scanner.process_file(db, lib, epub, epub.stat())
        db.flush()
        base = libs / "Dump" / "Books" / "Zz122 join"
        cp, ip = _dump(db, _pdf(base / "zz122-joined-book-zz122-writer-ebookpoint.pdf", title, AUTHOR))
        cz, iz = _dump(db, _zip(base / "zz122-joined-book-zz122-writer.zip"))
        assert dump_books.joins_on_accept(db, ip, cp) is not None and ip.dest_path  # the PDF joins the EPUB
        card = _item_dict(iz, cz, db)["book_attachment"]
        assert card["library_book"]["id"] == book.id
        assert Path(iz.dest_path).parent == epub.parent and Path(iz.dest_path).name == f"{title}.zip"
        db.commit()

        organizer.apply_item(db, ip)
        db.commit()
        db.refresh(cz)
        db.refresh(cp)
        assert cp.book_id == book.id  # another format of the library book
        assert (cz.book_id, cz.file_role) == (book.id, ROLE_ATTACHMENT)  # attached to the library book itself
        assert Path(cz.path) == epub.parent / f"{title}.zip"


def test_the_zip_accepted_alone_lands_next_to_its_book(libs):  # noqa: F811
    with session_scope() as db:
        cp, ip, cz, iz = _pair(db, libs, folder="Zz122 alone", slug="zz122-alone-first-ewa-zorn",
                               title="Zz122 Alone First")
        db.commit()
        organizer.apply_item(db, iz)
        db.commit()
        db.refresh(cz)
        assert cz.library_id == ip.library_id and cz.format == "attachment"
        assert Path(cz.path).parent == Path(ip.dest_path).parent  # not in "Unknown Author/..."
        assert Path(cz.path).stem == Path(ip.dest_path).stem
        db.refresh(ip)
        organizer.apply_item(db, ip)
        db.commit()
        db.refresh(cz)
        db.refresh(cp)
        assert (cz.book_id, cz.file_role) == (cp.id, ROLE_ATTACHMENT)  # linked once the book followed


def test_the_zip_accepted_alone_is_linked_to_the_library_book_at_once(libs):  # noqa: F811
    title = "Zz122 Alone Joined"
    with session_scope() as db:
        lib = organizer.books_library(db) or _books_lib(db, libs)
        epub = bookfiles.make_epub(Path(lib.path) / AUTHOR / title / f"{title}.epub", title, [AUTHOR], language="pl")
        book = scanner.process_file(db, lib, epub, epub.stat())
        base = libs / "Dump" / "Books" / "Zz122 alone join"
        _dump(db, _pdf(base / "zz122-alone-joined-zz122-writer-ebookpoint.pdf", title, AUTHOR))
        cz, iz = _dump(db, _zip(base / "zz122-alone-joined-zz122-writer.zip"))
        db.commit()
        organizer.apply_item(db, iz)
        db.commit()
        db.refresh(cz)
        assert (cz.book_id, cz.file_role) == (book.id, ROLE_ATTACHMENT)
        assert Path(cz.path) == epub.parent / f"{title}.zip"


def test_a_taken_name_gets_a_number_never_overwritten(libs):  # noqa: F811
    with session_scope() as db:
        cp, ip, cz, iz = _pair(db, libs, folder="Zz122 taken", slug="zz122-taken-name-ola-zorn", title="Zz122 Taken")
        taken = Path(iz.dest_path)
        _zip(taken, files=("other.txt",))
        before = taken.read_bytes()
        db.commit()
        organizer.apply_item(db, ip)
        db.commit()
        db.refresh(cz)
        assert taken.read_bytes() == before  # the file that was there is untouched
        assert Path(cz.path).name == f"{taken.stem} (2).zip" and cz.book_id == cp.id


def test_never_another_title_and_never_a_guess(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zz122 guess"
        c1, _ = _dump(db, _pdf(base / "zz122-guess-ebookpoint.pdf", "Zz122 Guess", AUTHOR))
        c2, _ = _dump(db, bookfiles.make_epub(base / "zz122-guess - tom 2.epub", "Zz122 Guess 2", [AUTHOR]))
        cz, iz = _dump(db, _zip(base / "zz122-guess.zip"))
        assert dump_attachments.book_for(db, cz) is None  # two books it could be: none
        assert _item_dict(iz, cz, db)["book_attachment"] is None
        assert dump_attachments.attachments_of(db, c1) == [] and dump_attachments.attachments_of(db, c2) == []
        # an e-book of another title is never an attachment, whatever its name
        assert c2.format == "book" and dump_attachments.book_for(db, c2) is None


def test_an_identical_zip_in_the_library_stays_in_the_dump(libs):  # noqa: F811
    with session_scope() as db:
        _cp, ip, cz, iz = _pair(db, libs, folder="Zz122 same", slug="zz122-same-bytes-ala-zorn", title="Zz122 Same")
        lib = organizer.books_library(db)
        twin = Path(lib.path) / "Zz122 elsewhere" / "zz122-same-bytes-copy.zip"
        twin.parent.mkdir(parents=True, exist_ok=True)
        twin.write_bytes(Path(cz.path).read_bytes())
        scanner.process_file(db, lib, twin, twin.stat())
        db.commit()
        organizer.apply_item(db, ip)
        db.commit()
        db.refresh(cz)
        db.refresh(iz)
        assert cz.library.is_dump and Path(cz.path).exists() and iz.status == "proposed"  # left for the user


def test_a_zip_read_as_a_broken_ebook_before_is_settled(libs):  # noqa: F811
    with session_scope() as db:
        _cp, ip, cz, iz = _pair(db, libs, folder="Zz122 old", slug="zz122-old-row-iza-zorn", title="Zz122 Old")
        # what an older version stored: read as an e-book and failed
        cz.format, cz.file_role, cz.error, cz.read_stamp = "unknown", "", "Not an e-book format: .zip", "1:1"
        iz.format, iz.message = "book", "Broken file: Not an e-book format: .zip"
        db.flush()
        assert cz.id in dump_attachments.misread(db)
        organizer.propose(db, cz)
        db.flush()
        assert (cz.format, cz.error, cz.read_stamp) == ("attachment", None, None)
        assert iz.format == "attachment" and iz.message is None
        assert Path(iz.dest_path).parent == Path(ip.dest_path).parent
        assert cz.id not in dump_attachments.misread(db)


def test_the_ai_book_type_question_counts_the_zip_with_its_book(libs):  # noqa: F811
    with session_scope() as db:
        cp, ip, cz, iz = _pair(db, libs, folder="Zz122 types", slug="zz122-types-eva-zorn", title="Zz122 Types")
        for it, c in ((ip, cp), (iz, cz)):
            it.comic = c
        grouped = dump_book_types.groups([iz, ip])
        assert [sorted(m.id for m in g) for g in grouped] == [sorted([ip.id, iz.id])]


# --- the Books library ----------------------------------------------------------------------------------------------

def test_books_suggest_the_zip_for_the_book_with_the_shop_suffix(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        root = Path(lib.path) / "Zz122 Shelf"
        pdf = _pdf(root / "zz122-shelf-book-ebookpoint.pdf", "Zz122 Shelf Book")
        other = bookfiles.make_epub(root / "Zz122 Other Book.epub", "Zz122 Other Book", [AUTHOR])
        zipped = _zip(root / "zz122-shelf-book.zip")
        cp, ce, cz = (scanner.process_file(db, lib, p, p.stat()) for p in (pdf, other, zipped))
        book_files.regroup(db, lib, root)
        db.flush()
        # two books in the folder: only the name points at the PDF; a suggestion, the user says yes
        assert cz.book_id is None and cz.suggested_book_id == cp.id
        assert ce.suggested_book_id is None


def test_books_do_not_guess_between_two_books(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        root = Path(lib.path) / "Zz122 Two"
        a = _pdf(root / "zz122-two-ebookpoint.pdf", "Zz122 Two")
        b = bookfiles.make_epub(root / "zz122-two - tom 2.epub", "Zz122 Two 2", [AUTHOR])
        zipped = _zip(root / "zz122-two.zip")
        _, _, cz = (scanner.process_file(db, lib, p, p.stat()) for p in (a, b, zipped))
        book_files.regroup(db, lib, root)
        db.flush()
        assert cz.book_id is None and cz.suggested_book_id is None


def test_book_and_zip_accepted_together(libs):  # noqa: F811
    """A frame accept queues both: the ZIP moves with the book, its own turn then finds it done."""
    with session_scope() as db:
        cp, ip, cz, iz = _pair(db, libs, folder="Zz122 both", slug="zz122-both-ida-zorn", title="Zz122 Both")
        ip.status = iz.status = "queued"
        db.commit()
        organizer.apply_item(db, ip)
        db.commit()
        db.refresh(iz)
        assert iz.status == "applied"
        organizer.apply_item(db, iz)  # nothing to do
        db.commit()
        db.refresh(cz)
        assert (cz.book_id, cz.file_role) == (cp.id, ROLE_ATTACHMENT) and Path(cz.path).exists()
