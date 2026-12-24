"""Tiny e-book writers for samples and tests: a real EPUB 3, a minimal MOBI (PalmDB + MOBI header + EXTH)
and an FB2 — no copyrighted content, generated text only.

Used by scripts/make_sample_library.py, dev/make_dev_library.py and backend/tests/test_books.py.
"""

import base64
import io
import struct
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

LOREM = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit. Sed do eiusmod tempor incididunt ut labore "
         "et dolore magna aliqua. Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris nisi ut "
         "aliquip ex ea commodo consequat. ")


def cover_jpeg(title: str, size=(480, 720)) -> bytes:
    from PIL import Image, ImageDraw

    h = sum(ord(c) for c in title)
    img = Image.new("RGB", size, (60 + h % 120, 80 + (h // 3) % 120, 100 + (h // 7) % 100))
    d = ImageDraw.Draw(img)
    d.rectangle((16, 16, size[0] - 16, size[1] - 16), outline=(255, 255, 255), width=4)
    d.text((32, 60), title[:40], fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def _chapter_xhtml(title: str, n: int, paragraphs: int, text: str | None = None) -> str:
    body = "".join(f"<p>{escape(LOREM * 3)}</p>" for _ in range(paragraphs)) if text is None else \
        "".join(f"<p>{escape(p)}</p>" for p in text.split("\n\n"))
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>'
        f"{escape(title)} — Chapter {n}</title></head><body><h1>Chapter {n}</h1>{body}</body></html>"
    )


def make_epub(path: Path, title: str, authors: list[str], *, series: str | None = None, index: str | None = None,
              publisher: str | None = None, year: int | None = None, language: str | list[str] = "en",
              description: str | None = None, chapters: int = 3, cover: bool = True, isbn: str | None = None,
              cover_in_xhtml: bool = False, texts: list[str] | None = None) -> Path:
    """A valid EPUB 3 (nav document, cover image, Calibre series meta) that epub.js and e-readers open.
    ``texts`` (0.56): the chapters' own text (paragraphs split by blank lines) instead of the filler."""
    if texts is not None:
        chapters = len(texts)
    path.parent.mkdir(parents=True, exist_ok=True)
    items = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>']
    spine = []
    files: dict[str, bytes | str] = {}
    if cover:
        files["OEBPS/images/cover.jpg"] = cover_jpeg(title)
        if cover_in_xhtml:
            # the "cover" meta points to a page that shows the image (common in older conversions)
            files["OEBPS/cover.xhtml"] = ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                                          '<head><title>Cover</title></head><body><img src="images/cover.jpg" alt="cover"/></body></html>')
            items.append('<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>')
            items.append('<item id="cover-img" href="images/cover.jpg" media-type="image/jpeg"/>')
            spine.append('<itemref idref="cover"/>')
        else:
            items.append('<item id="cover-image" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>')
    for n in range(1, chapters + 1):
        files[f"OEBPS/chapter{n}.xhtml"] = _chapter_xhtml(title, n, 6, texts[n - 1] if texts else None)
        items.append(f'<item id="ch{n}" href="chapter{n}.xhtml" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="ch{n}"/>')
    nav_items = "".join(f'<li><a href="chapter{n}.xhtml">Chapter {n}</a></li>' for n in range(1, chapters + 1))
    files["OEBPS/nav.xhtml"] = (
        '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Contents</title></head><body>'
        f'<nav epub:type="toc"><h1>Contents</h1><ol>{nav_items}</ol></nav></body></html>'
    )
    meta = [f"<dc:title>{escape(title)}</dc:title>"]
    meta += [f'<dc:creator id="c{i}">{escape(a)}</dc:creator>' for i, a in enumerate(authors)]
    meta += [f'<meta refines="#c{i}" property="role" scheme="marc:relators">aut</meta>' for i in range(len(authors))]
    meta += [f"<dc:language>{escape(lang)}</dc:language>" for lang in ([language] if isinstance(language, str) else language)]
    meta.append(f'<dc:identifier id="uid">urn:uuid:{abs(hash(title)) % 10**12:012d}-sample</dc:identifier>')
    meta.append(f'<meta property="dcterms:modified">{time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(0))}</meta>')
    if isbn:
        meta.append(f'<dc:identifier opf:scheme="ISBN">{escape(isbn)}</dc:identifier>')
    if publisher:
        meta.append(f"<dc:publisher>{escape(publisher)}</dc:publisher>")
    if year:
        meta.append(f"<dc:date>{year}-01-01</dc:date>")
    if description:
        meta.append(f"<dc:description>{escape(description)}</dc:description>")
    if series:
        meta.append(f'<meta name="calibre:series" content="{escape(series, {chr(34): "&quot;"})}"/>')
        meta.append(f'<meta name="calibre:series_index" content="{escape(index or "1")}"/>')
    if cover and cover_in_xhtml:
        meta.append('<meta name="cover" content="cover"/>')
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" xmlns:opf="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">{"".join(meta)}</metadata>'
        f'<manifest>{"".join(items)}</manifest><spine>{"".join(spine)}</spine></package>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml",
                    '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                    "</rootfiles></container>")
        zf.writestr("OEBPS/content.opf", opf)
        for name, data in files.items():
            zf.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
    return path


def make_text_pdf(path: Path, pages: list[str], *, title: str = "") -> Path:
    """0.56: a small PDF whose pages carry real text (a text layer, Helvetica, Latin-1 only), for the full-text index.
    An image-only PDF (a scan) is what Pillow writes: ``Image.save(path, "PDF")``."""
    path.parent.mkdir(parents=True, exist_ok=True)

    def esc(line: str) -> bytes:
        return line.encode("latin-1", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")

    objects: list[bytes] = []
    kids = []
    font_id = 3
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(b"")  # pages, filled in below
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    for text in pages:
        lines = [b"BT /F1 12 Tf 72 720 Td 14 TL"] + [b"(" + esc(line) + b") '" for line in text.split("\n")] + [b"ET"]
        stream = b"\n".join(lines)
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        content_id = len(objects)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                       b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (content_id, font_id))
        kids.append(len(objects))
    objects[1] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % k for k in kids) + b"] /Count %d >>" % len(kids)
    if title:
        objects.append(b"<< /Title (" + esc(title) + b") >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    info = b" /Info %d 0 R" % len(objects) if title else b""
    out += b"trailer\n<< /Size %d /Root 1 0 R" % (len(objects) + 1) + info + b" >>\nstartxref\n%d\n%%%%EOF\n" % xref
    path.write_bytes(bytes(out))
    return path


def _exth(records: list[tuple[int, bytes]]) -> bytes:
    body = b"".join(struct.pack(">II", rtype, 8 + len(data)) + data for rtype, data in records)
    out = b"EXTH" + struct.pack(">II", 12 + len(body), len(records)) + body
    return out + b"\0" * (-len(out) % 4)


def make_mobi(path: Path, title: str, author: str, *, publisher: str | None = None, year: int | None = None,
              description: str | None = None, language: str = "en", cover: bool = True, isbn: str | None = None,
              body: str | None = None) -> Path:
    """A minimal MOBI (KF7): uncompressed text records, EXTH metadata and a cover image record.
    Enough for metadata readers; real devices expect more, so it stays a placeholder. ``body``: the book's own text
    instead of the filler."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = f"<html><body><h1>{escape(title)}</h1><p>{escape(body or LOREM * 4)}</p></body></html>".encode()
    text_records = [text[i:i + 4096] for i in range(0, len(text), 4096)] or [b""]
    records: list[bytes] = []
    exth = [(100, author.encode()), (503, title.encode()), (524, language.encode())]
    if publisher:
        exth.append((101, publisher.encode()))
    if description:
        exth.append((103, description.encode()))
    if isbn:
        exth.append((104, isbn.encode()))
    if year:
        exth.append((106, f"{year}-01-01".encode()))
    first_image = 1 + len(text_records)
    if cover:
        exth.append((201, struct.pack(">I", 0)))
    exth_bytes = _exth(exth)
    header_len = 232
    full_name = title.encode()
    full_name_offset = 16 + header_len + len(exth_bytes)
    mobi = bytearray(header_len)
    mobi[0:4] = b"MOBI"
    struct.pack_into(">I", mobi, 4, header_len)
    struct.pack_into(">I", mobi, 8, 2)        # mobi type: book
    struct.pack_into(">I", mobi, 12, 65001)   # utf-8
    struct.pack_into(">I", mobi, 16, 0x1234)  # unique id
    struct.pack_into(">I", mobi, 20, 6)       # file version
    for off in range(24, 64, 4):               # index records: none
        struct.pack_into(">I", mobi, off, 0xFFFFFFFF)
    struct.pack_into(">I", mobi, 64, first_image)                  # first non-book record (offset 80 in rec0)
    struct.pack_into(">I", mobi, 68, full_name_offset)             # full name offset (84)
    struct.pack_into(">I", mobi, 72, len(full_name))               # full name length (88)
    struct.pack_into(">I", mobi, 76, 9)                            # locale: English (92)
    struct.pack_into(">I", mobi, 88, 6)                            # min version (104)
    struct.pack_into(">I", mobi, 92, first_image if cover else 0xFFFFFFFF)  # first image index (108)
    struct.pack_into(">I", mobi, 112, 0x40 if exth else 0)        # EXTH flags (128)
    for off in range(116, 148, 4):
        struct.pack_into(">I", mobi, off, 0xFFFFFFFF)
    palmdoc = struct.pack(">HHIHHHH", 1, 0, len(text), len(text_records), 4096, 0, 0)
    rec0 = palmdoc + bytes(mobi) + exth_bytes + full_name + b"\0" * 8
    rec0 += b"\0" * (-len(rec0) % 4)
    records.append(rec0)
    records.extend(text_records)
    if cover:
        records.append(cover_jpeg(title))
    records.append(b"\xe9\x8e\r\n")  # end-of-file record
    name = title.encode("ascii", "ignore")[:31].ljust(32, b"\0")
    now = int(time.time())
    header = name + struct.pack(">HHIIIIII", 0, 0, now, now, 0, 0, 0, 0) + b"BOOKMOBI" + struct.pack(">IIH", 0x2000, 0, len(records))
    offset = len(header) + 8 * len(records) + 2
    entries = b""
    for i, rec in enumerate(records):
        entries += struct.pack(">I", offset) + b"\0" + (2 * i).to_bytes(3, "big")
        offset += len(rec)
    path.write_bytes(header + entries + b"\0\0" + b"".join(records))
    return path


def make_fb2(path: Path, title: str, authors: list[tuple[str, str]], *, series: str | None = None,
             index: str | None = None, year: int | None = None, language: str = "ru", annotation: str | None = None,
             publisher: str | None = None, cover: bool = True) -> Path:
    """A FictionBook 2 file with the usual description block and an embedded (base64) cover."""
    path.parent.mkdir(parents=True, exist_ok=True)
    auth = "".join(f"<author><first-name>{escape(f)}</first-name><last-name>{escape(l)}</last-name></author>" for f, l in authors)
    seq = f'<sequence name="{escape(series, {chr(34): "&quot;"})}" number="{escape(index or "1")}"/>' if series else ""
    ann = f"<annotation><p>{escape(annotation)}</p></annotation>" if annotation else ""
    cov = '<coverpage><image l:href="#cover.jpg"/></coverpage>' if cover else ""
    pub = f"<publish-info><publisher>{escape(publisher)}</publisher>{f'<year>{year}</year>' if year else ''}</publish-info>" if publisher else ""
    date = f'<date value="{year}-01-01">{year}</date>' if year else ""
    body = "".join(f"<section><title><p>Chapter {n}</p></title><p>{escape(LOREM * 3)}</p></section>" for n in (1, 2, 3))
    binary = (f'<binary id="cover.jpg" content-type="image/jpeg">{base64.b64encode(cover_jpeg(title)).decode()}</binary>'
              if cover else "")
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">'
        f"<description><title-info>{auth}<book-title>{escape(title)}</book-title>{ann}"
        f"{date}<lang>{escape(language)}</lang>{seq}{cov}</title-info>"
        f"{pub}</description><body>{body}</body>{binary}</FictionBook>"
    )
    path.write_text(xml, encoding="utf-8")
    return path
