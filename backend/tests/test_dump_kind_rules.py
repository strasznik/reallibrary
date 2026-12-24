"""What the pages and the name of a Dump file say about its kind, one test per rule: a PDF with some text, a PDF
without text named by a shop or an archive, a scanned book's white pages, a grey volume that may be a manga, "art of" in
a name, a thick paperback of a collection line, a series of omnibuses beside a thin volume, and a ``.pdb`` that is no
e-book (services/text_pdf.py, kind_evidence.py, formats.py, organizer.py, books.py). All files and names are invented."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import func, select

from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import books, dump_kind_check, kind_evidence as ke, magazines, organizer, scanner, text_pdf
from app.services.archive import PdfContainer
from app.services.formats import collection_line, detect_format
from tests.test_dump_format_evidence import make_issue
from tests.test_dump_text_pdf import _dump, _kind, _novel, _pdf, _propose, _scanned
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _forget_rows(libs):  # noqa: F811
    """The rows and files these tests made go again (the test database is shared)."""
    with session_scope() as db:
        last = db.scalar(select(func.max(Comic.id))) or 0
        last_library = db.scalar(select(func.max(Library.id))) or 0
    yield
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.id > last)):
            for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)):
                db.delete(item)
            Path(comic.path).unlink(missing_ok=True)
            db.delete(comic)
        db.flush()
        for lib in db.scalars(select(Library).where(Library.id > last_library, Library.kind == "manga")):
            for series in db.scalars(select(Series).where(Series.library_id == lib.id)):
                db.delete(series)
            db.flush()
            db.delete(lib)


def _manga_lib(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "manga"))
    if lib is None:
        lib = Library(name="Manga", path=str(root / "Manga"), kind="manga", sort_order=1)
        db.add(lib)
        db.flush()
    return lib


def _paper(path: Path, colour=(255, 255, 255), pages: int = 8) -> Path:
    """A scanned book: every page is one picture of printed lines on paper of this colour, no text layer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    images = []
    for number in range(pages):
        page = Image.new("RGB", (300, 420), colour)
        draw = ImageDraw.Draw(page)
        for y in range(40, 380, 12):
            draw.line((40, y, 220 + number, y), fill=(40, 40, 40), width=2)
        images.append(page)
    images[0].save(path, "PDF", save_all=True, append_images=images[1:])
    return path


def _volume(path: Path, colour: tuple[int, int, int], pages: int = 180) -> Path:
    """A comic archive with a coloured cover and inside pages of one colour."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(pages):
            buf = io.BytesIO()
            Image.new("RGB", (16, 24), colour if i else (220, 20, 20)).save(buf, "JPEG", comment=f"{path}{i}".encode())
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
    return path


# --- 1. a PDF with some text ----------------------------------------------------------------------------------------

def test_some_text_on_the_pages_makes_a_book(libs):  # noqa: F811
    path = _novel(_dump(libs, "Jane Doe - Pale Lanterns.pdf"), lines=6)
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert text_pdf.SOME_TEXT <= comic.pdf_page_chars < text_pdf.TEXT_PAGE_CHARS
        assert _kind(db, item) == "book" and comic.format == "book"
        assert text_pdf.card(db, item, comic) == text_pdf.REASON_TEXT


def test_some_text_over_a_picture_of_the_page_stays_a_comic(libs):  # noqa: F811
    """A scanned comic with recognised lettering."""
    path = _pdf(_dump(libs, "Starfall Rangers Reunion.pdf"), [(6, 0)] * 12, marker="reunion", full=True)
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert text_pdf.SOME_TEXT <= comic.pdf_page_chars < text_pdf.TEXT_PAGE_CHARS
        assert ke.stored(comic)["look"]["picture"] == 100
        assert _kind(db, item) == "comic" and comic.format != "book"


def test_some_text_without_a_measured_picture_decides_nothing():
    """A file read by an older version: nothing is known about its pictures."""
    assert text_pdf.book_sign(Comic(pdf_page_chars=500, pdf_page_images=0), "Pale Lanterns.pdf") is None


# --- 2. a PDF without text, named by a shop or an archive -------------------------------------------------------------

@pytest.mark.parametrize("name, store", [
    ("ciche-latarnie-jan-przyklad-ebookpoint.pdf", True),
    ("ciche-latarnie-jan-przyklad-Ebookpoint.pl (2).pdf", True),
    ("Pale Lanterns -- Jane Doe -- 2001 -- Invented Press -- 9780306406157 -- Anna’s Archive.pdf", True),
    ("Pale Lanterns (Jane Doe) (z-lib.org).pdf", True),
    ("Pale Lanterns.pdf", False),
    ("pale-lanterns-jane-doe.pdf", False),  # words with dashes alone are no shop's name
    ("Starfall Rangers #3 -- Jane Doe -- 2001 -- Anna’s Archive.pdf", False),  # archives keep comics too
    ("Starfall Rangers v02 (z-lib.org).pdf", False),
])
def test_store_names(name, store):
    assert text_pdf.store_name(name) is store


def test_a_scan_named_by_a_shop_is_a_book(libs):  # noqa: F811
    path = _scanned(_dump(libs, "ciche-latarnie-jan-przyklad-ebookpoint.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert comic.pdf_page_chars == 0 and "white" not in ke.stored(comic)["look"]  # the name was enough
        assert _kind(db, item) == "book" and text_pdf.card(db, item, comic) == text_pdf.REASON_STORE
        assert ke.Vote("file", "book", ke.WEAK, ke.FILE_STORE) in ke.votes(db, comic)


# --- 3. a PDF without text, white pages -------------------------------------------------------------------------------

def test_a_scan_with_white_colourless_pages_is_a_book(libs):  # noqa: F811
    path = _paper(_dump(libs, "Pale Lanterns Again.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        look = ke.stored(comic)["look"]
        assert look["white"] >= text_pdf.PAPER_WHITE and look["colour"] <= text_pdf.PAPER_COLOUR
        assert _kind(db, item) == "book" and text_pdf.card(db, item, comic) == text_pdf.REASON_PAPER
        assert ke.Vote("file", "book", ke.WEAK, ke.FILE_PAPER) in ke.votes(db, comic)


@pytest.mark.parametrize("name, colour", [("Starfall Rangers Dawn.pdf", (240, 180, 40)),  # a comic page
                                          ("Starfall Rangers Dusk.pdf", (150, 150, 150))])  # a grey one
def test_a_scan_with_coloured_or_grey_pages_stays_a_comic(libs, name, colour):  # noqa: F811
    path = _paper(_dump(libs, name), colour)
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert ke.stored(comic)["look"]["white"] < text_pdf.PAPER_WHITE
        assert _kind(db, item) == "comic" and comic.format != "book"


def test_a_scan_with_recognised_text_is_asked_for_its_name_and_its_paper_too(libs):  # noqa: F811
    """Some text over a picture of the whole page: a scanned book as often as a scanned comic."""
    shop = _pdf(_dump(libs, "ciche-latarnie-jan-inny-ebookpoint.pdf"), [(6, 0)] * 12, marker="shop", full=True)
    paper = _pdf(_dump(libs, "Pale Lanterns Once More.pdf"), [(6, 0)] * 12, marker="paper", full=True, shade=0xFF)
    with session_scope() as db:
        for path, reason in ((shop, text_pdf.REASON_STORE), (paper, text_pdf.REASON_PAPER)):
            comic, item = _propose(db, path)
            assert text_pdf.SOME_TEXT <= comic.pdf_page_chars < text_pdf.TEXT_PAGE_CHARS
            assert ke.stored(comic)["look"]["picture"] == 100
            assert _kind(db, item) == "book" and text_pdf.card(db, item, comic) == reason


def test_white_pages_of_a_file_named_like_an_issue_of_a_magazine_decide_nothing(tmp_path):
    with PdfContainer(_paper(tmp_path / "a.pdf")) as pdf:
        assert "white" not in text_pdf.look(pdf, "Northwind Weekly nr 12 (2023).pdf", text_pdf.sample(pdf))


def test_a_text_pdf_named_like_an_issue_of_an_unknown_title_is_a_book(libs):  # noqa: F811
    """Not a comic: nothing else claims it, and whether it is a magazine is asked on the card. A scan of that name stays
    what it was, and a title of the user's Magazines library goes there."""
    from tests.test_publisher_of_the_run import _library

    text, scan = _novel(_dump(libs, "Zq Southwind nr 12 (2023).pdf")), _paper(_dump(libs, "Zq Southwind nr 13 (2023).pdf"))
    with session_scope() as db:
        mags = _library(db, libs, "magazine")
        comic, _item = _propose(db, text)
        assert text_pdf.book_sign(comic, comic.file_name) == text_pdf.REASON_TEXT
        assert organizer.proposed_kind(db, comic) == "book"
        assert ke.Vote("name", "magazine", ke.WEAK, ke.NAME_MAGAZINE) in ke.votes(db, comic)
        comic, _item = _propose(db, scan)
        assert text_pdf.book_sign(comic, comic.file_name) is None and organizer.proposed_kind(db, comic) == "comic"

        db.add(series := Series(library_id=mags.id, name="Zq Southwind", key="zq southwind"))
        db.flush()
        magazines.forget_titles(db)
        comic, item = _propose(db, _novel(_dump(libs, "Zq Southwind nr 14 (2023).pdf")))
        assert text_pdf.book_sign(comic, comic.file_name) is None
        assert _kind(db, item) == "magazine" and item.series == "Zq Southwind"
        db.delete(series)


# --- a comic numbered like a magazine's issue ---------------------------------------------------------------------------

def _titled(path: Path, title: str, series: str) -> Path:
    """A comic archive whose ComicInfo.xml has this title and series."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (32, 48), (200, 40, 40)).save(buf, "JPEG", comment=path.name.encode())
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(24):
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        zf.writestr("ComicInfo.xml", f"<ComicInfo><Title>{title}</Title><Series>{series}</Series></ComicInfo>")
    return path


@pytest.mark.parametrize("name, title", [
    ("Starfall Rangers 056 (1999).cbz", "Starfall Rangers #56"),
    ("Starfall Rangers 057 (1999).cbz", "Issue #57"),
    ("Starfall Rangers 058 (1999).cbz", "Chapter No. 58"),
    ("Starfall Rangers No.59 (1999).cbz", "Reunion"),
    ("Starfall Rangers #60 (1999).cbz", ""),
])
def test_a_numbered_comic_is_no_magazine_and_costs_no_question(libs, name, title):  # noqa: F811
    path = _titled(_dump(libs, name), title, "Starfall Rangers")
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "comic" and item.series == "Starfall Rangers"
        assert {vote.kind for vote in ke.votes(db, comic)} == {"comic"}
        assert not dump_kind_check.asks_when_unsure(db, comic, ke.decide(db, comic))


def test_a_number_on_pages_of_pictures_is_a_comics(libs):  # noqa: F811
    scan = _paper(_dump(libs, "Starfall Rangers Weekly #61.pdf"), (240, 180, 40))
    text = _novel(_dump(libs, "Northwind Weekly #62.pdf"))
    with session_scope() as db:
        comic, _item = _propose(db, scan)
        assert text_pdf.pictures_only(comic) is True
        assert not any(vote.kind == "magazine" for vote in ke.votes(db, comic))
        comic, _item = _propose(db, text)
        assert text_pdf.pictures_only(comic) is False
        assert ke.Vote("name", "magazine", ke.WEAK, ke.NAME_MAGAZINE) in ke.votes(db, comic)


# --- 4. grey pages of a volume: perhaps a manga -----------------------------------------------------------------------

def test_a_grey_volume_is_only_a_hint_of_a_manga(libs):  # noqa: F811
    path = _volume(_dump(libs, "Paper Moon Courier v03 (2019).cbz"), (120, 120, 120))
    with session_scope() as db:
        _manga_lib(db, libs)
        comic, item = _propose(db, path)
        assert ke.stored(comic)["look"] == {"colour": 0.0}
        assert ke.Vote("file", "manga", ke.WEAK, ke.FILE_GREY) in ke.votes(db, comic)
        assert ke.decide(db, comic).kind is None
        assert _kind(db, item) == "comic"  # shown on the card, never decided alone


def test_a_grey_volume_and_another_sign_of_a_manga_decide(libs):  # noqa: F811
    path = _volume(_dump(libs, "Paper Moon Courier v04 (2019).cbz"), (120, 120, 120))
    with session_scope() as db:
        _manga_lib(db, libs)
        comic, item = _propose(db, path)
        ke.store(comic, ai={"kind": "manga", "confidence": 0.5})  # unsure: alone it decides nothing either
        organizer.propose(db, comic)
        db.flush()
        assert ke.decide(db, comic).kind == "manga" and _kind(db, item) == "manga"
        ke.store(comic, ai={"kind": "comic", "confidence": 0.5})
        assert ke.decide(db, comic).kind is None


def test_a_grey_volume_never_argues_with_a_comicvine_issue(libs):  # noqa: F811
    path = _volume(_dump(libs, "Paper Moon Courier v05 (2019).cbz"), (120, 120, 120))
    with session_scope() as db:
        comic, _item = _propose(db, path)
        comic.cv_issue_id = 990003
        ke.store(comic, ai={"kind": "manga", "confidence": 0.5})
        decision = ke.decide(db, comic)
        assert decision.kind == "comic" and not decision.conflict


@pytest.mark.parametrize("name, colour, pages", [
    ("Starfall Rangers v03 (2019).cbz", (220, 120, 30), 180),  # coloured pages
    ("Starfall Rangers v04 (2019).cbz", (120, 120, 120), 60),  # too short for a manga volume
    ("Starfall Rangers 005 (2019).cbz", (120, 120, 120), 180),  # an issue number
    ("Comics/Starfall Rangers v06 (2019).cbz", (120, 120, 120), 180),  # Dump/Comics says comic
])
def test_other_archives_get_no_manga_hint(libs, name, colour, pages):  # noqa: F811
    with session_scope() as db:
        comic, _item = _propose(db, _volume(_dump(libs, name), colour, pages))
        assert not any(vote.kind == "manga" for vote in ke.votes(db, comic))


# --- 5. thick paperbacks of a collection line ----------------------------------------------------------------------

def test_collection_lines():
    assert collection_line("Example Hero Epic Collection v03 - The Long Night (2020).cbz")
    assert collection_line("Example_Hero_-_Epic_Collection_03.cbz")
    assert not collection_line("Example Hero Epic Collection Omnibus v01 (2020).cbz")
    assert not collection_line("Example Hero v03 (2020).cbz")
    assert not collection_line("Example Hero Epic Collections.cbz")  # whole words
    assert not collection_line(None)


def test_a_thick_volume_of_a_collection_line_is_a_tpb():
    def fmt(pages, line, **over):
        return detect_format(**{"page_count": pages, "filename_hint": None, "comicinfo_format": None, "number": "3",
                                "number_kind": "vol", "line": line, **over})

    assert fmt(480, True) == "tpb" and fmt(480, False) == "omnibus"  # other thick books: as before
    assert fmt(900, True, filename_hint="tpb") == "tpb"
    assert fmt(480, True, filename_hint="omnibus") == "omnibus"  # the name says so
    assert fmt(480, True, comicinfo_format="Omnibus") == "omnibus"  # and so does ComicInfo.xml


def test_a_thick_epic_collection_in_the_dump_is_proposed_as_a_tpb(libs):  # noqa: F811
    with session_scope() as db:
        thick = import_file(db, make_issue(_dump(libs, "Lantern Hero Epic Collection v03 (2020).cbz"), 470))
        other = import_file(db, make_issue(_dump(libs, "Lantern Hero by Doe v03 (2020).cbz"), 470))
        assert organizer.propose(db, thick).format == "tpb"
        assert organizer.propose(db, other).format == "omnibus"


# --- 6. a series of omnibuses and a thin volume ----------------------------------------------------------------------

def _omnibus_series(db, root: Path) -> None:
    """The library series one thick book made a series of omnibuses."""
    for number in (1, 2):
        comic = import_file(db, make_issue(root / "Comics" / "Invented Press" / "Harbour Watch" /
                                           f"Harbour Watch v{number:02d} (2010).cbz", 12, fmt="Omnibus"))
        assert comic.format == "omnibus"


def test_a_series_of_omnibuses_does_not_make_a_thin_volume_one(libs):  # noqa: F811
    with session_scope() as db:
        _omnibus_series(db, libs)
        thin = import_file(db, make_issue(_dump(libs, "Harbour Watch v03 (2012).cbz"), 160))
        epic = import_file(db, make_issue(_dump(libs, "Harbour Watch Epic Collection v04 (2013).cbz"), 470))
        thick = import_file(db, make_issue(_dump(libs, "Harbour Watch v05 (2014).cbz"), 480))
        items = [organizer.propose(db, c) for c in (thin, epic, thick)]
        assert items[0].series == "Harbour Watch"  # the rest still follows the library
        assert [it.format for it in items] == ["tpb", "tpb", "omnibus"]
        organizer.apply_item(db, items[0])  # accepting it used to store "omnibus" for good
        db.flush()
        assert thin.format == "tpb"


def test_the_users_format_for_a_title_still_reaches_its_volumes(libs):  # noqa: F811
    with session_scope() as db:
        first, second = (import_file(db, make_issue(_dump(libs, f"Harbour Bell v0{n} (2012).cbz"), 160))
                         for n in (1, 2))
        one, two = organizer.propose(db, first), organizer.propose(db, second)
        assert (one.format, two.format) == ("tpb", "tpb")
        organizer.update_item(db, one, {"format": "omnibus"})
        db.flush()
        assert two.format == "omnibus"
        assert organizer.propose(db, second).format == "omnibus"  # and stays when proposed again


# --- 7. "art of" in a name ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("stem, artbook", [
    ("The Art of Lantern Keepers", True),
    ("Lantern Keepers Artbook (2007)", True),
    ("The Art of Agent 007", True),
    ("Lantern Keepers - Art of War 003 (2019)", False),
    ("Lantern Keepers - Art of War #3", False),
])
def test_an_issue_number_is_no_artbook(stem, artbook):
    assert scanner.artbook_name(stem) is artbook


def test_a_text_pdf_named_art_of_is_a_book(libs):  # noqa: F811
    with session_scope() as db:
        comic, item = _propose(db, _novel(_dump(libs, "Jane Doe - The Gentle Art of Harbours.pdf")))
        assert organizer.proposed_kind(db, comic) == "book" and _kind(db, item) == "book"
        assert json.loads(comic.creators_json)["author"] == ["Jane Doe"]
        # captions are not enough: a real artbook has some text too
        comic, _item = _propose(db, _novel(_dump(libs, "The Art of Harbours.pdf"), lines=6))
        assert organizer.proposed_kind(db, comic) == "artbook"


# --- 8. ".pdb" ------------------------------------------------------------------------------------------------------

def _pdb(path: Path, header: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + b"\0" * 100)
    return path


def test_a_pdb_needs_the_header_of_a_palm_book(libs, tmp_path):  # noqa: F811
    palm = _pdb(_dump(libs, "Pale Lanterns.pdb"), b"Pale Lanterns".ljust(60, b"\0") + b"TEXtREAd")
    symbols = _pdb(_dump(libs, "example-tool.pdb"), b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\0\0\0".ljust(68, b"\0"))
    try:
        with session_scope() as db:
            dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
            assert scanner.is_library_file(dump, palm)
            assert not scanner.is_library_file(dump, symbols)
        assert books.palm_book(tmp_path / "gone.pdb")  # unknown is not "no"
    finally:
        palm.unlink()
        symbols.unlink()
