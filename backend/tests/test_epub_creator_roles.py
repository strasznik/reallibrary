"""EPUB creators with several roles: a creator is an author when any of its roles is "aut" (or it has no role).

Packages such as Standard Ebooks refine the author with several MARC relator roles ("aut" plus "ann", "dto"...);
only one role per creator used to be kept, the last one won and the author was dropped."""

import zipfile
from pathlib import Path

from app.services import books

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

CHAPTER = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title></head>
<body><p>It was a dark and stormy night, and the rain fell in torrents.</p></body></html>"""


def _epub(path: Path, metadata: str, version: str = "3.0") -> Path:
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="{version}" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier id="uid">urn:uuid:00000000-0000-0000-0000-000000000001</dc:identifier>
    <dc:title>The Time Machine</dc:title>
    <dc:language>en</dc:language>
    {metadata}
  </metadata>
  <manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="c1"/></spine>
</package>"""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", CONTAINER)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/c1.xhtml", CHAPTER)
    return path


def test_author_with_several_refined_roles_is_kept(tmp_path):
    meta = """
    <dc:creator id="author">H. G. Wells</dc:creator>
    <meta property="file-as" refines="#author">Wells, H. G.</meta>
    <meta property="role" refines="#author" scheme="marc:relators">aut</meta>
    <meta property="role" refines="#author" scheme="marc:relators">ann</meta>
    <meta property="role" refines="#author" scheme="marc:relators">dto</meta>"""
    info = books.read_epub(_epub(tmp_path / "a.epub", meta))
    assert info.authors == ["H. G. Wells"]


def test_aut_role_listed_last_or_in_the_middle(tmp_path):
    meta = """
    <dc:creator id="c1">Mary Shelley</dc:creator>
    <meta property="role" refines="#c1" scheme="marc:relators">dto</meta>
    <meta property="role" refines="#c1" scheme="marc:relators">aut</meta>
    <meta property="role" refines="#c1" scheme="marc:relators">ann</meta>"""
    assert books.read_epub(_epub(tmp_path / "b.epub", meta)).authors == ["Mary Shelley"]


def test_other_roles_stay_out_also_when_a_person_has_several(tmp_path):
    meta = """
    <dc:creator id="c1">Jules Verne</dc:creator>
    <meta property="role" refines="#c1" scheme="marc:relators">aut</meta>
    <dc:creator id="c2">George Makepeace Towle</dc:creator>
    <meta property="role" refines="#c2" scheme="marc:relators">trl</meta>
    <meta property="role" refines="#c2" scheme="marc:relators">edt</meta>
    <dc:creator id="c3">Alphonse de Neuville</dc:creator>
    <meta property="role" refines="#c3" scheme="marc:relators">ill</meta>
    <dc:creator id="c4">Ann Example</dc:creator>
    <meta property="role" refines="#c4" scheme="marc:relators">trl</meta>
    <meta property="role" refines="#c4" scheme="marc:relators">aut</meta>"""
    info = books.read_epub(_epub(tmp_path / "c.epub", meta))
    # the translator-editor and the illustrator are no authors; one who also wrote the book is
    assert info.authors == ["Jules Verne", "Ann Example"]


def test_creator_without_any_role_is_an_author(tmp_path):
    meta = """
    <dc:creator id="c1">Mark Twain</dc:creator>
    <dc:creator>Oscar Wilde</dc:creator>"""
    assert books.read_epub(_epub(tmp_path / "d.epub", meta)).authors == ["Mark Twain", "Oscar Wilde"]


def test_epub2_opf_role_attribute(tmp_path):
    meta = """
    <dc:creator opf:role="aut" opf:file-as="Austen, Jane">Jane Austen</dc:creator>
    <dc:creator opf:role="trl">Jan Example</dc:creator>
    <dc:creator opf:role="ill">Hugh Thomson</dc:creator>"""
    info = books.read_epub(_epub(tmp_path / "e.epub", meta, version="2.0"))
    assert info.authors == ["Jane Austen"]


def test_epub2_attribute_and_refined_roles_together(tmp_path):
    # an attribute role and refinements on one creator: any "aut" makes the author
    meta = """
    <dc:creator id="c1" opf:role="ann">Herman Melville</dc:creator>
    <meta property="role" refines="#c1" scheme="marc:relators">aut</meta>
    <dc:creator id="c2" opf:role="trl">Jan Example</dc:creator>"""
    assert books.read_epub(_epub(tmp_path / "f.epub", meta)).authors == ["Herman Melville"]
