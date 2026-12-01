"""Typeset text PDFs for tests and samples: a book laid out like a printed one (justified lines, first-line indents,
words hyphenated at the line end, running headers, page numbers, chapter openings, footnotes, a figure, a cover),
written with the PDF base-14 fonts so no font file is needed. Polish letters are mapped through the fonts' encoding
(``/Differences``), so PDFium reads them back as real Unicode.

Generated text only: no real book is ever reproduced. Used by backend/tests/test_pdf_epub.py and
scripts/make_sample_library.py (needs pypdfium2 from the backend's requirements to measure the glyphs).

    from layoutpdf import typeset_book
    typeset_book(Path("x.pdf"), title="Zqkronika", author="Ada Zorn", chapters=[{"heading": "Rozdział 1",
                 "paragraphs": ["Pierwszy akapit _kursywą_ i dalej[1].", ...], "notes": {"1": "Przypis."}}])
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

FONTS = {"R": "Times-Roman", "B": "Times-Bold", "I": "Times-Italic", "BI": "Times-BoldItalic",
         "S": "Helvetica", "SB": "Helvetica-Bold"}
# Polish letters outside WinAnsi: put on unused codes of the encoding (0xAD, the soft hyphen, is left alone)
POLISH = {"ą": 0xA1, "Ą": 0xA2, "ć": 0xA3, "Ć": 0xA4, "ę": 0xA5, "Ę": 0xA6, "ł": 0xA7, "Ł": 0xA8, "ń": 0xA9,
          "Ń": 0xAA, "ś": 0xAB, "Ś": 0xAC, "ź": 0xAE, "Ź": 0xAF, "ż": 0xB0, "Ż": 0xB1}
DIFFERENCES = (b"/Differences [161 /aogonek /Aogonek /cacute /Cacute /eogonek /Eogonek /lslash /Lslash /nacute "
               b"/Nacute /sacute /Sacute 174 /zacute /Zacute /zdotaccent /Zdotaccent]")
_BASE = {"ą": "a", "Ą": "A", "ć": "c", "Ć": "C", "ę": "e", "Ę": "E", "ł": "l", "Ł": "L", "ń": "n", "Ń": "N",
         "ś": "s", "Ś": "S", "ź": "z", "Ź": "Z", "ż": "z", "Ż": "Z"}


def encode(text: str) -> bytes:
    out = bytearray()
    for ch in text:
        if ch in POLISH:
            out.append(POLISH[ch])
        else:
            out += ch.encode("cp1252", "replace")
    return bytes(out).replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


@lru_cache(maxsize=None)
def _ink(font: str, text: str) -> float:
    """The inked width of ``text`` at size 1 (PDFium lays the base-14 font out; Polish letters as their base letter)."""
    import ctypes

    import pypdfium2.raw as raw

    doc = _scratch()
    obj = raw.FPDFPageObj_NewTextObj(doc.raw, FONTS[font].encode(), ctypes.c_float(100.0))
    data = ("".join(_BASE.get(ch, ch) for ch in text) + "\0").encode("utf-16-le")
    buf = ctypes.create_string_buffer(data, len(data))
    raw.FPDFText_SetText(obj, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)))
    left, bottom, right, top = (ctypes.c_float() for _ in range(4))
    raw.FPDFPageObj_GetBounds(obj, left, bottom, right, top)
    raw.FPDFPageObj_Destroy(obj)
    return (right.value - left.value) / 100.0


@lru_cache(maxsize=None)
def _char_width(font: str, ch: str) -> float:
    """The advance width of one character at size 1: "x<ch>x" minus "xx" (the side bearings of the x cancel)."""
    return max(0.0, _ink(font, "x" + ch + "x") - _ink(font, "xx"))


_DOC = None


def _scratch():
    global _DOC
    if _DOC is None:
        import atexit

        import pypdfium2 as pdfium

        _DOC = pdfium.PdfDocument.new()
        atexit.register(_DOC.close)
    return _DOC


def width(font: str, size: float, text: str) -> float:
    return sum(_char_width(font, ch) for ch in text) * size


@dataclass
class Page:
    width: float = 420
    height: float = 595
    ops: list[bytes] = field(default_factory=list)
    images: list[bytes] = field(default_factory=list)

    def text(self, x: float, y: float, font: str, size: float, text: str, rise: float = 0) -> None:
        if text:
            self.ops.append(b"BT /%s %.2f Tf 0 Tw %.2f %.2f Td %.2f Ts (%s) Tj ET" % (
                font.encode(), size, x, y, rise, encode(text)))

    def image(self, x: float, y: float, w: float, h: float, jpeg: bytes) -> None:
        self.images.append(jpeg)
        self.ops.append(b"q %.2f 0 0 %.2f %.2f %.2f cm /Im%d Do Q" % (w, h, x, y, len(self.images)))


def write_pdf(path: Path, pages: list[Page], *, title: str = "", author: str = "") -> Path:
    """The pages as a PDF 1.4 file (base-14 fonts with the Polish encoding, JPEG images as DCT XObjects)."""
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    font_ids = {}
    for key, name in FONTS.items():
        objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /%s /Encoding << /Type /Encoding "
                    b"/BaseEncoding /WinAnsiEncoding %s >> >>" % (name.encode(), DIFFERENCES))
        font_ids[key] = len(objs)
    fonts = b" ".join(b"/%s %d 0 R" % (k.encode(), v) for k, v in font_ids.items())
    kids = []
    for page in pages:
        xobjects = []
        for n, jpeg in enumerate(page.images, start=1):
            w, h = Image.open(io.BytesIO(jpeg)).size
            objs.append(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceRGB "
                        b"/BitsPerComponent 8 /Filter /DCTDecode /Length %d >>\nstream\n" % (w, h, len(jpeg))
                        + jpeg + b"\nendstream")
            xobjects.append(b"/Im%d %d 0 R" % (n, len(objs)))
        stream = b"\n".join(page.ops)
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        content = len(objs)
        res = b"/Font << " + fonts + b" >>" + (b" /XObject << " + b" ".join(xobjects) + b" >>" if xobjects else b"")
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.0f %.0f] /Contents %d 0 R /Resources << %s >> >>"
                    % (page.width, page.height, content, res))
        kids.append(len(objs))
    objs[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
    info = None
    if title or author:
        def lit(s: str) -> bytes:  # UTF-16BE with BOM: any letter in the document info
            data = b"\xfe\xff" + s.encode("utf-16-be")
            return b"<" + data.hex().encode() + b">"
        objs.append(b"<< " + (b"/Title " + lit(title) if title else b"") + (b" /Author " + lit(author) if author else b"")
                    + b" >>")
        info = len(objs)
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R%s >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1, b" /Info %d 0 R" % info if info else b"", xref)
    path.write_bytes(bytes(out))
    return path


def picture(seed: int, size=(400, 280)) -> bytes:
    """A generated picture (a JPEG of coloured shapes) for figures and covers."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", size, (40 + seed * 37 % 150, 70 + seed * 53 % 120, 90 + seed * 29 % 110))
    d = ImageDraw.Draw(img)
    for i in range(6):
        x, y = (seed * 31 + i * 67) % size[0], (seed * 17 + i * 43) % size[1]
        d.ellipse((x - 40, y - 40, x + 40, y + 40), outline=(255, 255, 255), width=5)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


# --- a whole book ----------------------------------------------------------------------------------------------------

_TOKEN = re.compile(r"\[(\d+)\]|_([^_]+)_|\*\*([^*]+)\*\*|([^\s\[_]+)|(\s+)")


def _tokens(text: str) -> list[tuple[str, str, str | None]]:
    """(word, font, note marker) of a paragraph written with _italic_, **bold** and [1] note references."""
    out: list[tuple[str, str, str | None]] = []
    for m in _TOKEN.finditer(text):
        if m.group(1):
            if out:
                word, font, _ = out[-1]
                out[-1] = (word, font, m.group(1))  # the marker sits on the word before it
        elif m.group(2) or m.group(3):
            font = "I" if m.group(2) else "B"
            for word in (m.group(2) or m.group(3)).split():
                out.append((word, font, None))
        elif m.group(4):
            glued = bool(out) and m.start() > 0 and not text[m.start() - 1].isspace()
            if glued and out[-1][2]:
                word, font, marker = out[-1]
                out[-1] = (word, font, marker + "|" + m.group(4))  # "sztandar¹," : the comma after the marker
            elif glued:
                word, font, marker = out[-1]
                out[-1] = (word + m.group(4), font, marker)  # "_dlaczego_." : the full stop with the word
            else:
                out.append((m.group(4), "R", None))
    return out


def _marker_width(marker: str | None, size: float) -> float:
    """A note marker (raised, smaller) and what follows it without a space ("1|," -> "¹,")."""
    if not marker:
        return 0.0
    sup, _, tail = marker.partition("|")
    return width("R", size * 0.65, sup) + width("R", size, tail)


@dataclass
class Layout:
    width: float = 420
    height: float = 595
    margin_in: float = 50  # inner and outer margins swap on even pages (as in print)
    margin_out: float = 42
    top: float = 62
    bottom: float = 58
    size: float = 10.5
    leading: float = 13.5
    indent: float = 16
    header: bool = True
    numbers: bool = True
    hyphenate: bool = True
    justify: bool = True
    indents: bool = True  # False: block paragraphs separated by a blank line


class _Book:
    def __init__(self, title: str, layout: Layout):
        self.title = title
        self.l = layout
        self.pages: list[Page] = []
        self.running = ""
        self.page: Page | None = None
        self.y = 0.0
        self.notes: list[tuple[str, str]] = []
        self.chapter_start = False

    # page frame
    def left(self) -> float:
        return self.l.margin_out if len(self.pages) % 2 == 0 else self.l.margin_in

    def right(self) -> float:
        return self.l.width - (self.l.margin_in if len(self.pages) % 2 == 0 else self.l.margin_out)

    def new_page(self, chapter: bool = False) -> None:
        self.finish_page()
        self.page = Page(self.l.width, self.l.height)
        self.pages.append(self.page)
        self.chapter_start = chapter
        self.y = self.l.height - self.l.top - (80 if chapter else 0)

    def finish_page(self) -> None:
        if self.page is None:
            return
        page, number = self.page, len(self.pages)
        if self.notes:
            y = self.l.bottom + 4 + 11 * sum(len(lines) for _, lines in self._note_lines())
            page.ops.append(b"%.2f %.2f m %.2f %.2f l S" % (self.left(), y + 6, self.left() + 80, y + 6))
            for marker, lines in self._note_lines():
                for i, line in enumerate(lines):
                    page.text(self.left() + (0 if i == 0 else 8), y, "R", 8.5, (f"{marker} " if i == 0 else "") + line)
                    y -= 11
        if self.l.header and not self.chapter_start:
            text = self.title if number % 2 == 0 else self.running
            x = self.left() if number % 2 == 0 else self.right() - width("I", 8.5, text)
            page.text(x, self.l.height - 34, "I", 8.5, text)
        if self.l.numbers:
            label = str(number)
            page.text((self.l.width - width("R", 9, label)) / 2, 30, "R", 9, label)
        self.notes = []
        self.page = None

    def _note_lines(self) -> list[tuple[str, list[str]]]:
        out = []
        for marker, text in self.notes:
            lines, cur = [], ""
            for word in text.split():
                if width("R", 8.5, (cur + " " + word).strip()) > self.right() - self.left() - 12:
                    lines.append(cur)
                    cur = word
                else:
                    cur = (cur + " " + word).strip()
            lines.append(cur)
            out.append((marker, lines))
        return out

    def floor(self, extra_notes: int = 0) -> float:
        lines = sum(len(lines) for _, lines in self._note_lines()) + extra_notes
        return self.l.bottom + (lines * 11 + 14 if lines else 0)

    def room(self, height: float, extra_notes: int = 0) -> None:
        if self.page is None or self.y - height < self.floor(extra_notes):
            self.new_page()

    # content
    def heading(self, text: str, subtitle: str | None = None) -> None:
        self.new_page(chapter=True)
        self.running = text
        self.page.text(self.left(), self.y, "SB", 19, text)
        self.y -= 28
        if subtitle:
            self.page.text(self.left(), self.y, "SB", 13, subtitle)
            self.y -= 22
        self.y -= 18

    def scene_break(self) -> None:
        self.room(self.l.leading * 2)
        mark = "* * *"
        self.page.text((self.left() + self.right() - width("R", self.l.size, mark)) / 2, self.y - 4, "R", self.l.size,
                       mark)
        self.y -= self.l.leading * 2

    def section(self, text: str) -> None:
        """A section heading inside a chapter: bold, a little larger, with space above."""
        self.room(self.l.leading * 4)
        self.y -= self.l.leading * 0.9
        self.page.text(self.left(), self.y, "B", self.l.size + 1.5, text)
        self.y -= self.l.leading * 1.6

    def figure(self, jpeg: bytes, caption: str) -> None:
        w, h = 200, 140
        self.room(h + 30)
        x = (self.left() + self.right() - w) / 2
        self.page.image(x, self.y - h, w, h, jpeg)
        self.y -= h + 12
        self.page.text((self.left() + self.right() - width("I", 9, caption)) / 2, self.y, "I", 9, caption)
        self.y -= 20

    def paragraph(self, text: str, notes: dict[str, str], first: bool) -> None:
        l = self.l
        words = _tokens(text)
        indent = l.indent if l.indents and not first else 0
        i = 0
        line_no = 0
        if not l.indents and not first:
            self.y -= l.leading * 0.8
        while i < len(words):
            self.room(l.leading)
            x0 = self.left() + (indent if line_no == 0 else 0)
            avail = self.right() - x0
            line: list[tuple[str, str, str | None]] = []
            used = 0.0
            hyphen_rest: tuple[str, str, str | None] | None = None
            while i < len(words):
                word, font, marker = words[i]
                w = width(font, l.size, word) + _marker_width(marker, l.size)
                gap = width("R", l.size, " ") if line else 0
                if used + gap + w <= avail:
                    line.append(words[i])
                    used += gap + w
                    i += 1
                    continue
                # does not fit: split at a hyphen of the word, or hyphenate a long word
                if "-" in word.strip("-") and not marker:
                    head, tail = word.split("-", 1)
                    if used + gap + width(font, l.size, head + "-") <= avail:
                        line.append((head + "-", font, None))
                        hyphen_rest = (tail, font, marker)
                        i += 1
                elif l.hyphenate and len(word) >= 8 and not marker and word.isalpha():
                    cut = len(word) // 2
                    head, tail = word[:cut], word[cut:]
                    if used + gap + width(font, l.size, head + "-") <= avail:
                        line.append((head + "-", font, None))
                        hyphen_rest = (tail, font, marker)
                        i += 1
                break
            if hyphen_rest is not None:
                words.insert(i, hyphen_rest)
            last = i >= len(words)
            line_notes = [(m.partition("|")[0], notes[m.partition("|")[0]]) for _, _, m in line
                          if m and m.partition("|")[0] in notes]
            extra = sum(1 + len(n) // 70 for _, n in line_notes)
            if self.y - l.leading < self.floor(extra):
                self.new_page()
                x0 = self.left() + (indent if line_no == 0 else 0)
                avail = self.right() - x0
            space = width("R", l.size, " ")
            natural = sum(width(f, l.size, w) + _marker_width(m, l.size) for w, f, m in line) \
                + space * (len(line) - 1)
            extra = 0.0  # word spacing (Tw) of a justified line: real space characters, as typesetters write them
            if l.justify and not last and len(line) > 1:
                extra = max(0.0, (avail - natural) / (len(line) - 1))
            # runs of one font; the space after a run's last word belongs to that run
            runs: list[tuple[str, str, str | None]] = []
            for n, (word, font, marker) in enumerate(line):
                tail = " " if n < len(line) - 1 else ""
                if runs and runs[-1][1] == font and runs[-1][2] is None:
                    runs[-1] = (runs[-1][0] + word + tail, font, marker)
                else:
                    runs.append((word + tail, font, marker))
            x = x0
            for text, font, marker in runs:
                body = text.rstrip(" ") if marker else text
                spaces = body.count(" ")
                self.page.ops.append(b"BT /%s %.2f Tf %.3f Tw 0 Ts %.2f %.2f Td (%s) Tj ET" % (
                    font.encode(), l.size, extra, x, self.y, encode(body)))
                x += width(font, l.size, body) + spaces * extra
                if marker:
                    sup, _, after = marker.partition("|")
                    self.page.text(x, self.y, "R", l.size * 0.65, sup, rise=l.size * 0.38)
                    x += width("R", l.size * 0.65, sup)
                    if after:
                        self.page.text(x, self.y, "R", l.size, after)
                        x += width("R", l.size, after)
                    if text.endswith(" "):
                        x += space + extra
            self.notes += line_notes
            self.y -= l.leading
            line_no += 1


def typeset_book(path: Path, *, title: str, author: str, chapters: list[dict], layout: Layout | None = None,
                 cover: bool = True, title_page: bool = True) -> Path:
    """A book PDF. ``chapters``: {"heading", "subtitle"?, "paragraphs": [str | "***" | {"figure": caption} |
    {"section": heading}],
    "notes": {marker: text}}; paragraphs use _italic_, **bold** and [n] (a note reference to ``notes``)."""
    layout = layout or Layout()
    book = _Book(title, layout)
    if cover:
        page = Page(layout.width, layout.height)
        page.image(0, 0, layout.width, layout.height, picture(len(title), (420, 595)))
        book.pages.append(page)
    if title_page:
        book.new_page(chapter=True)
        book.page.text(book.left(), layout.height - 200, "SB", 22, title)
        book.page.text(book.left(), layout.height - 235, "S", 13, author)
        book.finish_page()
    for n, chapter in enumerate(chapters):
        book.heading(chapter["heading"], chapter.get("subtitle"))
        first = True
        for para in chapter.get("paragraphs", []):
            if para == "***":
                book.scene_break()
                first = True
            elif isinstance(para, dict) and "section" in para:
                book.section(para["section"])
                first = True
            elif isinstance(para, dict):
                book.figure(picture(n + 7), para["figure"])
            else:
                book.paragraph(para, chapter.get("notes") or {}, first)
                first = False
    book.finish_page()
    return write_pdf(path, book.pages, title=title, author=author)


def scanned_pdf(path: Path, pages: int = 3) -> Path:
    """A PDF of pictures only (no text layer), like a scan."""
    out = [Page() for _ in range(pages)]
    for n, page in enumerate(out):
        page.image(0, 0, page.width, page.height, picture(n, (420, 595)))
    return write_pdf(path, out)


WORDS = ("las rzeka droga miasto wiatr deszcz kamień okno światło cisza dom ogień ścieżka góra zamek list książka "
         "wieczór poranek morze statek pieśń drzewo ziemia niebo słońce gwiazda księżyc brzeg most wieża "
         "niespodziewanie przygotowanie rzeczywistość zastanawiała odpowiedzialność wędrowcy opowiadanie "
         "przeprowadzka nieprzerwanie krajobrazy").split()


def filler(seed: int, sentences: int = 6) -> str:
    """Invented Polish-looking sentences (no real text): deterministic per ``seed``."""
    out = []
    for s in range(sentences):
        n = 6 + (seed * 7 + s * 3) % 9
        words = [WORDS[(seed * 13 + s * 5 + k * 11) % len(WORDS)] for k in range(n)]
        sentence = " ".join(words)
        out.append(sentence[0].upper() + sentence[1:] + ("." if s % 4 else ","))
    return " ".join(out).rstrip(",.") + "."
