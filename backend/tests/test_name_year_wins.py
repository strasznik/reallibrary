"""A year the file name states wins over the dates found inside the file, for new files and Dump proposals: a
bracketed year before 1930 ("(1913)", "(1895)", "(1857-01-03)") is read, a PDF's creation date and an EPUB's
edition date never replace it, an EPUB's original-publication date beats its edition date, and the volumes of one
book cycle are one series whatever their years. Files already in a library keep the reading they came in with."""

import sys
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library
from app.services import magazines, organizer, scanner
from app.services.books import bracket_year, read_epub
from app.services.filename_parser import parse_filename, series_key
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _dated_pdf(path: Path, created: str) -> Path:
    """A one-page PDF whose document info says it was created on ``created`` (YYYY-MM-DD)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (60, 90), (10, 20, 30)).save(path, "PDF", title="x", creationDate=time.strptime(created, "%Y-%m-%d"))
    return path


# --- the file-name parser ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("name,series,number,year", [
    ("Zz Picture Book (1913).pdf", "Zz Picture Book", None, 1913),
    ("Zz Strip Kid 001 (1895).cbz", "Zz Strip Kid", "1", 1895),
    ("Zz Weekly 001 (1857-01-03).pdf", "Zz Weekly", "1", 1857),
    ("Zz Old Tales #nn (Zz Press, 1871).cbz", "Zz Old Tales", None, 1871),
    ("Zz Modern 012 (2019).cbz", "Zz Modern", "12", 2019),
])
def test_a_bracketed_year_before_1930_is_the_year(name, series, number, year):
    p = parse_filename(name)
    assert (p.series, p.number, p.year) == (series, number, year)
    assert str(year) not in p.tags  # it was a leftover "tag" before


def test_old_forms_keep_the_1930_floor_and_a_bare_number_is_no_year():
    assert parse_filename("Zz Picture Book (1913).pdf", new_forms=False).year is None
    assert parse_filename("Zz Strip Kid 001 (1895).cbz", new_forms=False).year is None
    bare = parse_filename("Zz Tale 1865.cbz")
    assert bare.year is None and bare.number == "1865"
    assert parse_filename("Zz Thing (1799).cbz").year is None  # older than any comic or magazine


def test_a_magazine_name_with_a_19th_century_date_beats_the_pdf_date():
    guess = magazines.parse("Zz Weekly 001 (1857-01-03)", generic=True, bare=True, meta_year=2024)
    assert (guess.title, guess.number, guess.year, guess.month) == ("Zz Weekly", "1", 1857, 1)
    old = magazines.parse("Zz Weekly 001 (1857-01-03)", generic=True, bare=True, meta_year=2024, new_forms=False)
    assert old.year == 2024  # a file already in a library: read as before
    modern = magazines.parse("Zz Weekly 001 (1957-01-03)", generic=True, bare=True, meta_year=2024)
    assert (modern.year, modern.month) == (1957, 1)


def test_book_file_names_state_a_year_only_in_brackets():
    assert bracket_year("Zz Author - Zz Title (1887)") == 1887
    assert bracket_year("Zz Author - Zz Title [1912]") == 1912
    assert bracket_year("Zz Author - 1984") is None
    assert bracket_year("2001 Zz Odyssey") is None


# --- scans ------------------------------------------------------------------------------------------------------

def test_a_new_pdf_comic_takes_the_name_year_not_the_creation_date(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, _dated_pdf(libs / "Comics" / "Zz Old House" / "Zz Picture Book (1913).pdf", "2009-05-01"))
        assert (comic.series_name, comic.year) == ("Zz Picture Book", 1913)
        undated = import_file(db, _dated_pdf(libs / "Comics" / "Zz Old House" / "Zz Undated Book.pdf", "2009-05-01"))
        assert undated.year == 2009  # no year in the name: the creation date fills it, as before
        db.rollback()


def test_a_new_cbz_issue_takes_its_19th_century_year(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Zz Strips" / "Zz Strip Kid" / "Zz Strip Kid 001 (1895).cbz"))
        assert (comic.series_name, comic.number, comic.year) == ("Zz Strip Kid", "1", 1895)
        db.rollback()


def test_a_dump_proposal_takes_the_name_year(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, _dated_pdf(libs / "Dump" / "Zz Rocket Primer (1912).pdf", "2013-02-02"))
        assert comic.year == 1912
        item = organizer.propose(db, comic)
        assert item.year == 1912
        db.rollback()


def test_a_library_file_already_read_keeps_its_year(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        path = _dated_pdf(libs / "Comics" / "Zz Old House" / "Zz Kept Book (1913).pdf", "2009-05-01")
        old = Comic(library_id=lib.id, path=str(path), file_name=path.name, file_ext=".pdf", file_size=1,
                    file_mtime=0.0, series_name="Zz Kept Book")
        db.add(old)
        db.flush()
        again = scanner.process_file(db, lib, path, path.stat())
        assert (again.id, again.year) == (old.id, 2009)  # the reading it had: no re-parse of an existing row
        db.rollback()


def test_a_new_epub_takes_the_name_year_over_its_edition_date(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        path = bookfiles.make_epub(Path(books.path) / "Zz Writer" / "Zz Writer - Zz Scarlet Case (1887).epub",
                                   "Zz Scarlet Case", ["Zz Writer"], year=2018)
        comic = import_file(db, path)
        assert comic.year == 1887
        plain = bookfiles.make_epub(Path(books.path) / "Zz Writer" / "Zz Writer - Zz Other Case.epub",
                                    "Zz Other Case", ["Zz Writer"], year=2018)
        assert import_file(db, plain).year == 2018  # only the edition date: kept as before
        db.rollback()


def _epub2(path: Path, dates: str) -> Path:
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
<dc:identifier id="id">x</dc:identifier><dc:title>Zz Old Novel</dc:title><dc:creator>Zz Writer</dc:creator>
<dc:language>en</dc:language>{dates}
</metadata>
<manifest><item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="ch1"/></spine></package>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile '
                    'full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        zf.writestr("content.opf", opf)
        zf.writestr("ch1.xhtml", "<html><body><p>x</p></body></html>")
    return path


def test_an_epub_original_publication_date_beats_the_edition_date(libs, tmp_path):  # noqa: F811
    dates = ('<dc:date opf:event="publication">2016-03-01</dc:date>'
             '<dc:date opf:event="original-publication">1851</dc:date>'
             '<dc:date opf:event="modification">2020-01-01</dc:date>')
    info = read_epub(_epub2(tmp_path / "a.epub", dates))
    assert (info.year, info.original_year) == (2016, 1851)
    assert read_epub(_epub2(tmp_path / "b.epub", "<dc:date>2016-03-01</dc:date>")).original_year is None
    with session_scope() as db:
        books = _books_lib(db, libs)
        comic = import_file(db, _epub2(Path(books.path) / "Zz Writer" / "Zz Old Novel.epub", dates))
        assert comic.year == 1851
        db.rollback()


# --- one book cycle, one series ------------------------------------------------------------------------------

def test_the_volumes_of_a_book_cycle_stay_one_series_whatever_their_years(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        folder = Path(books.path) / "Zz Cycle Writer" / "Zz Emerald"
        # the second volume's e-book edition is dated later and is scanned first
        two = import_file(db, bookfiles.make_epub(folder / "zz-emerald-two.epub", "Zz Emerald Two", ["Zz Cycle Writer"],
                                                  series="Zz Emerald Land", index="2", year=2020))
        one = import_file(db, bookfiles.make_epub(folder / "zz-emerald-one.epub", "Zz Emerald One", ["Zz Cycle Writer"],
                                                  series="Zz Emerald Land", index="1", year=2018))
        assert one.series_id == two.series_id
        assert one.series.year == 2018  # the series starts with its earliest known volume
        db.rollback()


def test_a_dump_book_of_a_cycle_joins_the_library_series_whatever_its_year(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        two = import_file(db, bookfiles.make_epub(
            Path(books.path) / "Zz Cycle Writer" / "Zz Amber" / "zz-amber-two.epub", "Zz Amber Two",
            ["Zz Cycle Writer"], series="Zz Amber Land", index="2", year=2020))
        dump = import_file(db, bookfiles.make_epub(libs / "Dump" / "Books" / "zz-amber-one.epub", "Zz Amber One",
                                                   ["Zz Cycle Writer"], series="Zz Amber Land", index="1", year=2018))
        item = organizer.propose(db, dump)
        db.flush()
        groups = organizer.dump_group_keys(db, [(item, dump)])
        assert groups[dump.id] == f"series|{item.library_id}|{series_key('Zz Amber Land')}|en"  # no run of a year
        organizer.apply_item(db, item)
        db.flush()
        assert db.get(Comic, dump.id).series_id == two.series_id
        db.rollback()
