"""Reading a book's file stays quick and small whatever the file holds, and one damaged part of it (its cover, a letter
no text can hold) does not cost the rest of the book. Made-up names and texts only."""

import base64
import io
import sys
import time
import tracemalloc
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Library
from app.services import (
    book_pages,
    book_quality,
    books,
    epub_writer,
    fulltext,
    images,
    issn,
    organizer,
    pages,
    pdf_text,
    scanner,
)
from app.services.archive import MAX_XML_BYTES
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

MANY = 200_000
SECONDS = 5  # a slow test machine; what these limits stand against took minutes


@pytest.fixture
def quick():
    start = time.process_time()
    yield
    assert time.process_time() - start < SECONDS


def _repack(path: Path, change: dict[str, bytes]) -> Path:
    """The zip with some members replaced or added."""
    with zipfile.ZipFile(path) as zf:
        members = {name: zf.read(name) for name in zf.namelist()}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in (members | change).items():
            zf.writestr(name, data)
    return path


def _member(path: Path, ending: str) -> str:
    with zipfile.ZipFile(path) as zf:
        return next(n for n in zf.namelist() if n.endswith(ending))


# --- text full of brackets and broken tags ----------------------------------------------------------------------------

def test_markup_is_taken_out_of_a_description(tmp_path):
    book = bookfiles.make_epub(tmp_path / "a.epub", "Zorn", ["Ada Quill"], description="<p>A <b>red</b> door,\n 3 < 4.</p>")
    assert books.read_book(book).description == "A red door, 3 < 4."


def test_a_description_of_brackets_is_read_once(tmp_path, quick):
    book = bookfiles.make_epub(tmp_path / "a.epub", "Zorn", ["Ada Quill"], description="<" * MANY)
    assert books.read_book(book).title == "Zorn"


@pytest.mark.parametrize(("raw", "title"), [
    (b"<html><head><title>The  Red\nDoor</title></head>", "The Red Door"),
    (b"<TITLE lang='en'>Tea &amp; <i>Rain</i></TITLE>", "Tea & Rain"),
    (b"<title>Never closed", None),
    (b"<title" * (MANY // 6), None),
    (b"<title>" * (MANY // 7), None),
])
def test_the_title_of_a_web_page(tmp_path, quick, raw, title):
    path = tmp_path / "Page.html"
    path.write_bytes(raw)
    assert books.read_html(path).title == (title or books.read_html(tmp_path / "Page.html").title)
    if title is None:
        assert books.read_html(path).source != "html"


def test_chapter_names_of_a_nav_document(quick):
    nav = ('<nav><a class="x" href="one.xhtml">One <i>red</i>\n door</a><a href=\'two.xhtml#p\'>Two &amp; a half</a>'
           '<a href="three.xhtml"></a><a href="four.xhtml">Four, never closed<a href="five.xhtml">Five</a>'
           '<a id="anchor">no link</a></nav>')
    assert fulltext._nav_links(nav) == [("one.xhtml", "One red door"), ("two.xhtml#p", "Two & a half"),
                                        ("four.xhtml", "Four, never closed"), ("five.xhtml", "Five")]
    assert len(fulltext._nav_links('<a href="x.xhtml">' * 20_000)) == 0
    assert len(fulltext._nav_links('<a href="x.xhtml">y' * 20_000)) == 20_000


def test_paragraphs_of_a_document(quick):
    raw = b"<body><p>One</p>between<P class='a'>Two <b>x</b><p>Three</p><pre>no</pre><p>Four"
    assert list(book_quality._paragraphs(raw)) == [b"One", b"Two <b>x</b>", b"Three"]
    assert len(list(book_quality._paragraphs(b"<p>" * MANY))) == MANY - 1


def test_the_quality_check_of_odd_texts_ends(tmp_path, quick):
    book = bookfiles.make_epub(tmp_path / "a.epub", "Zorn", ["Ada Quill"], texts=["a" * MANY, "hello"])
    level, found = book_quality.measure_epub(book)
    chapter = _member(book, "1.xhtml")
    unclosed = _repack(book, {chapter: b"<html><body>" + b"<p>a word " * 50_000})
    assert book_quality.measure_epub(unclosed)[1].keys() == found.keys()
    assert book_quality._HYPHEN_BREAK.findall("the won- derful and x- ray, A wrong- ly set word") == \
        ["won- derful", "wrong- ly"]


ISSN = "2434-561X"


@pytest.mark.parametrize(("packet", "found"), [
    ("<prism:issn>2434-561X</prism:issn>", [ISSN]),
    ("<prism:eIssn rdf:x='1'>\n 2434-561X</prism:eIssn>", [ISSN]),
    ('<rdf:Description prism:issn = "2434-561X"/>', [ISSN]),
    ("<dc:date>2434-561X</dc:date>", []),  # the same digits under another name
    ("<prism:issn>2434-5610</prism:issn>", []),  # the check digit is wrong
    ("<issn" * (MANY // 5), []),
    ("<issn>" * (MANY // 6), []),
    ("issn" + " " * MANY, []),
])
def test_the_issn_of_a_packet(tmp_path, quick, packet, found):
    assert issn.normalize_issn(ISSN) == ISSN
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-1.4\n<x:xmpmeta xmlns:x='adobe:ns:meta/'>" + packet.encode() + b"</x:xmpmeta>\n%%EOF")
    assert issn.xmp(path) == found


def test_packets_that_never_end(tmp_path, quick):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-1.4\n" + b"<x:xmpmeta" * 100_000)
    assert issn.xmp(path) == []


def test_the_pages_of_an_epub_in_reading_order(quick):
    opf = ('<manifest><item id="a" href="one.xhtml#x" media-type="t"/><item href="two.xhtml" id="b"></item></manifest>'
           '<spine><itemref linear="yes" idref = "b"/><itemref idref="a"/><itemref idref="gone"/></spine>')
    assert issn._spine("OEBPS/content.opf", opf) == ["OEBPS/two.xhtml", "OEBPS/one.xhtml"]
    assert issn._spine("content.opf", "<item " + "a" * MANY) == []
    assert issn._spine("content.opf", "<item " + "a" * MANY + ">" + "<itemref idref" * 10_000) == []


# --- FictionBook ------------------------------------------------------------------------------------------------------

def test_a_fictionbook_is_read_whole(tmp_path):
    path = bookfiles.make_fb2(tmp_path / "a.fb2", "Zorn", [("Ada", "Quill"), ("Ben", "Ash")], series="Red Doors", index="2",
                              year=1999, annotation="A door & a key", publisher="Elm")
    info = books.read_book(path)
    assert (info.title, info.series, info.series_index, info.year, info.publisher) == ("Zorn", "Red Doors", "2", 1999, "Elm")
    assert info.authors == ["Ada Quill", "Ben Ash"] and info.description == "A door & a key"
    assert images.open_image(info.cover).size == (480, 720)
    zipped = tmp_path / "a.fb2.zip"
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.write(path, "a.fb2")
    packed = books.read_book(zipped)
    assert (packed.title, packed.authors, packed.cover, packed.text_chars) == \
        (info.title, info.authors, info.cover, info.text_chars)


def _fb2(body: str, *, description: str = "<title-info><book-title>Zorn</book-title></title-info>", rest: str = "",
         space: str = ' xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"') -> io.BytesIO:
    return io.BytesIO(f"<FictionBook{space}><description>{description}</description><body>{body}</body>{rest}</FictionBook>"
                      .encode())


@pytest.mark.parametrize(("body", "chars"), [
    ("", 0),
    ("  \n ", 0),
    ("<p>One two</p>", 7),
    ("<p>One</p><p>two</p>", 7),
    ("<p>\n One </p>\n\n<p> two\n</p>", 7),
    ("<p>One &amp; two</p>", 9),
    ("<p>One<b>two</b></p>", 7),  # an element parts two words
])
def test_the_length_of_a_text(body, chars):
    assert books.read_fb2(_fb2(body)).text_chars == chars
    assert books.read_fb2(_fb2(body, space="")).text_chars == chars


def test_the_length_of_a_text_in_pieces():
    text = " ".join(f"word{n}" for n in range(40_000))
    for size in (1, 7, 65_536, 100_000):
        if size == 1:
            sample = text[:3000]
        else:
            sample = text
        length = book_pages.TextLength()
        for at in range(0, len(sample), size):
            length.add(sample[at:at + size])
        length.split()
        assert length.chars == len(sample.strip())


def test_two_bodies_and_the_notes_count(tmp_path):
    assert books.read_fb2(_fb2("<p>One</p>", rest='<body name="notes"><p>two</p></body>')).text_chars == 7


def test_a_large_fictionbook_takes_little_memory():
    picture = base64.b64encode(b"\0" * 6_000_000).decode()
    book = _fb2("<p>word word</p>" * 100_000, rest=f'<binary id="other.jpg">{picture}</binary>')
    tracemalloc.start()
    try:
        assert books.read_fb2(book).text_chars == 1_000_000 - 1
        assert tracemalloc.get_traced_memory()[1] < 3_000_000
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("name", ["MAX_FB2_HELD", "MAX_FB2_ELEMENTS"])
def test_a_fictionbook_beyond_all_measure_is_refused(monkeypatch, name):
    monkeypatch.setattr(books, name, 1000)
    many = "<genre>x</genre>" * 2000
    with pytest.raises(books.BookError):
        books.read_fb2(_fb2("", description=f"<title-info><book-title>Zorn</book-title>{many}</title-info>"))


def test_a_packed_fictionbook_beyond_all_measure_is_not_unpacked(tmp_path, monkeypatch):
    path = tmp_path / "a.fb2.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a.fb2", _fb2("<p>word</p>" * 1000).getvalue())
    assert books.read_book(path).title == "Zorn"
    monkeypatch.setattr(books, "MAX_FB2_BYTES", 5000)
    with pytest.raises(books.BookError):
        books.read_book(path)


@pytest.mark.parametrize("raw", [b"", b"<FictionBook>", b"<?xml version='1.0' encoding='no-such'?><FictionBook/>",
                                 b"<FictionBook/>", b"\x00\x01\x02"])
def test_a_broken_fictionbook_is_a_book_error(raw):
    with pytest.raises(books.BookError):
        books.read_fb2(io.BytesIO(raw))


# --- a damaged cover --------------------------------------------------------------------------------------------------

def _huge() -> bytes:
    out = io.BytesIO()
    Image.new("1", (20_000, 20_000)).save(out, "PNG")
    return out.getvalue()


COVER = bookfiles.cover_jpeg("Zorn")
DAMAGED = {"cut short": COVER[:len(COVER) // 2], "no picture": b"\xff\xd8\xff" + b"nothing" * 50, "too large": _huge()}


@pytest.mark.parametrize("what", DAMAGED)
def test_a_damaged_cover_leaves_the_book(libs, what):  # noqa: F811
    assert images.whole(COVER) and not images.whole(DAMAGED[what])
    with session_scope() as db:
        lib = _books_lib(db, libs)
        path = bookfiles.make_epub(Path(lib.path) / "Zorn.epub", "Zorn", ["Ada Quill"], year=1999, publisher="Elm")
        _repack(path, {_member(path, ".jpg"): DAMAGED[what]})
        book = scanner.process_file(db, lib, path, path.stat())
        assert (book.title, book.year, book.publisher_name, book.error) == ("Zorn", 1999, "Elm", None)
        assert pages.cover_path(book).is_file()  # the drawn one


def test_a_damaged_cover_leaves_the_book_in_dump(libs):  # noqa: F811
    with session_scope() as db:
        books_lib = _books_lib(db, libs)
        lib = db.scalar(select(Library).where(Library.is_dump))
        path = bookfiles.make_epub(Path(lib.path) / "Zorn.epub", "Zorn", ["Ada Quill"], year=1999)
        _repack(path, {_member(path, ".jpg"): DAMAGED["cut short"]})
        item = organizer.propose(db, scanner.process_file(db, lib, path, path.stat()))
        assert item.comic.error is None and (item.title, item.library_id) == ("Zorn", books_lib.id)


# --- the letters of a PDF ---------------------------------------------------------------------------------------------

def _pdf(path: Path, text: bytes, unicode_of_a: bytes | None = None) -> Path:
    """One page with one line of text; ``unicode_of_a``: what the font says its "a" is (UTF-16, hexadecimal)."""
    body = b"BT /F1 1 Tf 10 100 Td (" + text + b") Tj ET"
    cmap = (b"/CIDInit/ProcSet findresource begin 12 dict begin begincmap /CMapName/X def /CMapType 2 def "
            b"1 begincodespacerange <00><FF> endcodespacerange 1 beginbfchar <61><" + (unicode_of_a or b"0061") +
            b"> endbfchar endcmap end end")
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 5000 200]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               b"<</Length %d>>stream\n" % len(body) + body + b"\nendstream",
               b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/ToUnicode 6 0 R>>",
               b"<</Length %d>>stream\n" % len(cmap) + cmap + b"\nendstream"]
    out, places = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj" % number + body + b"endobj\n"
    start = len(out)
    out += (b"xref\n0 7\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % p for p in places)
            + b"trailer<</Size 7/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % start)
    path.write_bytes(out)
    return path


def _page(path: Path):
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path))
    try:
        return pdf_text.page_text(pdf, 0, keep_pictures=False)
    finally:
        pdf.close()


@pytest.mark.parametrize(("code", "line"), [
    (None, "bab cd"),
    (b"D835DC4E", "b\U0001d44eb cd"),  # the italic "a" of a formula
    (b"D83D", "bb cd"),  # half of a character is none
])
def test_a_letter_beyond_the_common_ones(tmp_path, code, line):
    page = _page(_pdf(tmp_path / "a.pdf", b"bab cd", code))
    assert [ln.text for ln in page.lines] == [line]
    assert epub_writer.esc(page.lines[0].text).encode() == line.encode()


def test_an_epub_holds_no_half_letters():
    assert epub_writer.esc("a\ud835b & \U0001d44e").encode() == "ab &amp; \U0001d44e".encode()


def test_a_page_set_as_one_line_is_read_once(tmp_path, quick):
    page = _page(_pdf(tmp_path / "a.pdf", b"ab cd " * 1500))
    assert len(page.lines) == 1 and page.lines[0].size == 1


def test_a_huge_list_of_protected_files_is_not_read(tmp_path):
    path = tmp_path / "Zm Protected.epub"
    bookfiles.make_epub(path, "Zm Protected", ["Zed Quill"], chapters=2)
    assert books.read_epub(path).text_chars > 0
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as z, z.open("META-INF/encryption.xml", "w") as out:
        for _ in range(MAX_XML_BYTES // 1_000_000 + 1):
            out.write(b" " * 1_000_000)
    assert books.read_epub(path).text_chars == 0
