"""0.79: two Anna's Archive files of one book (an EPUB and a PDF, names differing in the md5 and the metadata) must not
become two books in two author folders. The author field is read as people (";", "Family, Given", role tags, a cut
last name) and the formats share one name, author and destination."""

from pathlib import Path

from PIL import Image

from app.db import session_scope
from app.models import Comic
from app.services import books, dump_books, organizer
from app.services.book_authors import book_names
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

MD5_A, MD5_B = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"
ISBN = "9780000000071"
EPUB_NAME = (f"The glass zqharbour _ a tale of Zqmori Haruto -- Zqhiro Moreland (auth_); Jules Hale Zqogawa "
             f"(tran_) -- New York, 2021 -- Zqmoto USA -- {ISBN} -- {MD5_A} -- Anna’s Archive.epub")
PDF_NAME = (f"The glass zqharbour _ a tale of Zqmori Haruto -- Zqogawa, Jules Hale; Moreland, Zqhirō; Zqmori, "
            f"-- New York, New York State, 1997 -- Zqmoto -- {ISBN} -- {MD5_B} -- Anna’s Archive.pdf")


def test_annas_author_field_is_read_as_people():
    assert books.split_authors("Zqhiro Moreland (auth_); Jules Hale Zqogawa (tran_)") == ["Zqhiro Moreland"]
    # "Family, Given" turned round; the cut last name ("Zqmori,") goes
    assert books.split_authors("Zqogawa, Jules Hale; Moreland, Zqhirō; Zqmori,") == \
        ["Jules Hale Zqogawa", "Zqhirō Moreland"]
    assert books.parse_book_filename(Path(PDF_NAME).stem)["authors"] == ["Jules Hale Zqogawa", "Zqhirō Moreland"]
    # never one stored name holding several people
    assert books.people(["Zqogawa, Jules Hale; Moreland, Zqhirō", "Zqhiro Moreland"]) == \
        ["Jules Hale Zqogawa", "Zqhirō Moreland"]
    assert all(";" not in n for n in books.people(["A Zq; B Zq;", "Jan Zorn"]))


def test_pdf_author_metadata_is_people_not_words(libs):  # noqa: F811
    path = libs / "Dump" / "Books" / "zq-pdf-author.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (300, 420), (200, 200, 200)).save(path, "PDF", title="Zq Title",
                                                       author="Zqogawa, Jules Hale; Moreland, Zqhirō")
    assert books.read_book(path).authors == ["Jules Hale Zqogawa", "Zqhirō Moreland"]


def _files(libs):  # noqa: F811
    e = bookfiles.make_epub(libs / "Dump" / "Books" / EPUB_NAME, "The Glass Zqharbour", ["Zqhiro Moreland"],
                            publisher="Zqmoto USA", year=2021, isbn="9780000000088")
    p = libs / "Dump" / "Books" / PDF_NAME
    Image.new("RGB", (300, 420), (210, 210, 210)).save(p, "PDF", title="The glass zqharbour")
    return e, p


def test_two_annas_formats_of_one_book_share_name_author_and_folder(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        e, p = _files(libs)
        cp = import_file(db, p)
        ce = import_file(db, e)
        assert book_names(cp) == ["Jules Hale Zqogawa", "Zqhirō Moreland"]  # from the name: no ";" string
        assert dump_books.same_book_formats(ce, cp)
        ip = organizer.propose(db, cp)
        ie = organizer.propose(db, ce)
        organizer.propose(db, cp)
        db.flush()
        assert (ip.title, ip.series, ip.author) == ("The Glass Zqharbour", "The Glass Zqharbour", "Zqhiro Moreland")
        assert Path(ip.dest_path).parent == Path(ie.dest_path).parent  # one folder, under the EPUB's author
        assert Path(ie.dest_path).parent.parent.name == "Zqhiro Moreland"
        # an Anna's Archive name is no file name: both formats get the book's cleaned name
        assert Path(ip.dest_path).stem == Path(ie.dest_path).stem == "The Glass Zqharbour"
        db.commit()
        organizer.apply_item(db, ip)  # the PDF first
        db.commit()
        db.refresh(ie)
        organizer.apply_item(db, ie)
        db.commit()
        db.refresh(ce)
        db.refresh(cp)
        assert Path(ce.path).parent == Path(cp.path).parent
        assert ce.book_id == cp.id or cp.book_id == ce.id  # one book, two formats
        assert Path(cp.file_name).stem == Path(ce.file_name).stem == "The Glass Zqharbour"
        assert book_names(cp) == book_names(ce) == ["Zqhiro Moreland"]  # the translator is no author of the book


def test_a_shared_isbn_without_the_same_title_is_no_format(libs):  # noqa: F811
    a = Comic(id=1, file_name=f"Zq Box Set -- Zq Author -- 2020 -- {ISBN} -- {MD5_A} -- Anna’s Archive.epub",
              file_ext=".epub", title="Zq Box Set", isbn=ISBN, creators_json='{"author": ["Zq Author"]}')
    b = Comic(id=2, file_name=f"Zq Volume One -- Zq Author -- 2020 -- {ISBN} -- {MD5_B} -- Anna’s Archive.pdf",
              file_ext=".pdf", title="Zq Volume One", isbn=ISBN, creators_json='{"author": ["Zq Author"]}')
    assert not dump_books.same_book_formats(a, b)
    c = Comic(id=3, file_name="Zq Box Set.pdf", file_ext=".pdf", title="Zq box set",
              creators_json='{"author": ["Other Zq"]}')
    assert not dump_books.same_book_formats(a, c)  # the same title, another author, no ISBN in common
    c.creators_json = '{"author": ["Zq Author"]}'
    assert dump_books.same_book_formats(a, c)
    c.file_ext = ".epub"
    assert not dump_books.same_book_formats(a, c)  # the same type: a duplicate's business, not a format
