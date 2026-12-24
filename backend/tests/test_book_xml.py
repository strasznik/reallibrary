"""The XML and XHTML inside e-books as books hold it (services/book_xml.py): other encodings than UTF-8, a blank line before
the declaration, HTML entities. Made-up names only."""

import time
import xml.etree.ElementTree as ET
import zipfile

import pytest

from app.services import book_cover_images, book_quality, book_xml, books, fulltext

PACKAGE = ('<package xmlns="http://www.idpf.org/2007/opf" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           '<dc:title>{title}</dc:title><dc:creator>Zed Quill</dc:creator></metadata><manifest>'
           '<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
           '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest>'
           '<spine toc="ncx"><itemref idref="a"/></spine></package>')
NCX = ('<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap><navPoint><navLabel><text>{label}</text></navLabel>'
       '<content src="a.xhtml"/></navPoint></navMap></ncx>')
CONTAINER = ('<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
             '<rootfile full-path="c.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
TEXTS = [("utf-8", "Żółta łódź"), ("windows-1250", "Żółta łódź"), ("iso-8859-2", "Żółta łódź"), ("windows-1251", "Жёлтая лодка"),
         ("gb2312", "黄色的船"), ("shift_jis", "黄色い船"), ("euc-kr", "노란 배"), ("utf-16", "Żółta łódź")]


def _epub(path, encoding, title, *, opf=None, head='<?xml version="1.0" encoding="{0}"?>\n', charset=None):
    def write(markup):
        return (head.format(encoding) + markup).encode(encoding)

    page = f"<html><head>{charset or ''}</head><body><p>{title}, {'słowo ' if 'ł' in title else ''}{title}</p></body></html>"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml", write(CONTAINER))
        z.writestr("c.opf", opf if opf is not None else write(PACKAGE.format(title=title)))
        z.writestr("toc.ncx", write(NCX.format(label=title)))
        z.writestr("a.xhtml", write(page))
    return path


@pytest.mark.parametrize(("encoding", "title"), TEXTS)
def test_a_book_in_another_encoding_is_read(tmp_path, encoding, title):
    path = _epub(tmp_path / "book.epub", encoding, title)
    info = books.read_epub(path)
    assert (info.title, info.authors, info.page_count) == (title, ["Zed Quill"], 1)
    ((_index, chapter, text),) = fulltext.read_epub(path)
    assert chapter == title and text.count(title) == 2 and "�" not in text
    assert book_quality.measure_epub(path)[1]["spine"] == 1
    with zipfile.ZipFile(path) as zf:
        assert book_cover_images._package(zf, set(zf.namelist()))[0] is not None


def test_the_encoding_a_page_names_in_its_head_counts(tmp_path):
    path = _epub(tmp_path / "book.epub", "windows-1250", "Żółta łódź", head="",
                 opf=PACKAGE.format(title="Boat").encode(), charset='<meta http-equiv="Content-Type" content="text/html; charset=windows-1250"/>')
    ((_index, _chapter, text),) = fulltext.read_epub(path)
    assert "Żółta łódź" in text


@pytest.mark.parametrize(("data", "text"), [
    ('<?xml version="1.0" encoding="iso-8859-1"?><p>łódź</p>'.encode(), "łódź"),  # says one thing, is UTF-8
    (b"\xef\xbb\xbf<p>\xc5\x82</p>", "<p>ł</p>"),
    (b"<p>one \xc5 cut</p>", "<p>one � cut</p>"),
    (b'<?xml version="1.0" encoding="x-no-such"?><p>\xb3</p>', "�"),
    (b"", ""),
])
def test_decode(data, text):
    assert text in book_xml.decode(data)


@pytest.mark.parametrize(("package", "title"), [
    ('\n<?xml version="1.0"?>' + PACKAGE.format(title="Late Start"), "Late Start"),
    ('<?xml version="1.0"?>' + PACKAGE.format(title="Quill&nbsp;&amp;&#160;Sons &ndash; Boats"), "Quill & Sons – Boats"),
    (PACKAGE.format(title="Tide & Oar &lt;3&nosuch;"), "Tide & Oar <3&nosuch;"),
    ('<?xml version="1.0" encoding="x-no-such"?>' + PACKAGE.format(title="Plain"), "Plain"),
])
def test_a_package_that_is_nearly_xml(tmp_path, package, title):
    assert books.read_epub(_epub(tmp_path / "book.epub", "utf-8", "x", opf=package.encode())).title == title


def test_what_is_no_xml_is_refused_at_once():
    entities = "".join(f'<!ENTITY a{i} "{(f"&a{i - 1};" if i else "x" * 1000) * 10}">' for i in range(9))
    bomb = f'<?xml version="1.0"?><!DOCTYPE l [{entities}]><package>&a8;</package>'
    for data in (bomb.encode(), b"", b"<package>", b"PK\x03\x04" * 1000, b" " * 1_000_000 + b"<", b"&" * 1_000_000,
                 b"<?xml " * 200_000):
        began = time.monotonic()
        with pytest.raises(ET.ParseError):
            book_xml.parse(data)
        assert time.monotonic() - began < 5
