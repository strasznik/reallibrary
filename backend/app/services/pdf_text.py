"""The text of a PDF as lines with their place and type style, and its pictures: the input of the PDF -> EPUB
conversion (services/pdf_epub.py, services/pdf_reflow.py).

PDFium's text page gives every character with its box, baseline, font size and font; it also marks a hyphen it
found at a line end (``FPDFText_IsHyphen``; such a line runs on into the next without a line break). Lines are cut
where PDFium starts a new line or the baseline moves; a smaller character raised above the baseline stays in its line
as a superscript (a note reference). Bold and italic come from the font's name ("Minion-BoldIt", "Times-Italic"), its
weight and its flags, since PDFs do not say "this word is in italics" anywhere else.

Pictures: every image object of a page that is not tiny is kept with its place (a figure in the text); a first page
that is one picture (a cover) is reported as such. Nothing is OCRed: a PDF of page pictures has no text here.

PDFium is not thread-safe: every call runs under ``archive.PDF_LOCK``, taken per page (the reader and the covers
share it), never for the whole book.
"""

from __future__ import annotations

import ctypes
import io
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

TINY_IMAGE = 36.0  # points: smaller pictures are ornaments (a dot, a rule, a dingbat)
COVER_SHARE = 0.8  # a picture covering this share of the first page, with little text on it, is the cover
IMAGE_MAX_PX = 1600  # long side of a picture kept in the EPUB
SUP_SHARE = 0.85  # a character at most this share of the line's size, raised above its baseline: a superscript

_BOLD = re.compile(r"bold|black|heavy|semibold|demibold|[-,_ ](bd|sb|db)$|[-,_ ](bd|sb|db)[-,_ ]", re.I)
_ITALIC = re.compile(r"italic|oblique|kursiv|slanted|[-,_ ](it|ital|bdit|boldit|sbit|semiboldit|bi|i)$", re.I)
FLAG_ITALIC = 0x40
FLAG_FORCE_BOLD = 0x40000


@dataclass
class Span:
    text: str
    bold: bool = False
    italic: bool = False
    sup: bool = False
    note: int | None = None  # set by the reflow: the end note a raised marker points at


@dataclass
class Line:
    page: int
    x0: float
    x1: float
    top: float  # from the top of the page (points)
    bottom: float
    size: float  # the line's main font size
    spans: list[Span] = field(default_factory=list)
    hyphen: bool = False  # ends with a hyphen PDFium found at the line end (the word goes on in the next line)

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)


@dataclass
class Picture:
    page: int
    x0: float
    x1: float
    top: float
    bottom: float
    name: str  # file name in the picture folder
    width: int
    height: int


@dataclass
class PageText:
    index: int
    width: float
    height: float
    lines: list[Line] = field(default_factory=list)
    pictures: list[Picture] = field(default_factory=list)
    chars: int = 0


def style_of(name: str, flags: int = 0, weight: int = 0) -> tuple[bool, bool]:
    """(bold, italic) from a font's name ("ABCDEF+Minion-BoldIt" -> both), flags and weight."""
    base = name.split("+", 1)[-1]
    bold = bool(_BOLD.search(base)) or weight >= 600 or bool(flags & FLAG_FORCE_BOLD)
    italic = bool(_ITALIC.search(base)) or bool(flags & FLAG_ITALIC)
    if not italic and re.search(r"(bold|semibold|medium|regular|roman)?it$", base, re.I) \
            and re.search(r"[a-z](It|BoldIt|BdIt)$", base):
        italic = True  # "MinionPro-BoldIt", "GaramondIt"
    return bold, italic


def _clean(ch: str) -> str:
    """Ligatures as their letters; invisible or private characters dropped."""
    return {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st", "­": "",
            "​": "", "﻿": "", "￾": "", "￿": "", "\x00": ""}.get(ch, ch)


def page_text(pdf, index: int, pictures_dir: Path | None = None, *, keep_pictures: bool = True) -> PageText:
    """One page: its lines (top to bottom as PDFium reads them) and pictures. Holds ``PDF_LOCK`` while it reads."""
    import pypdfium2.raw as raw

    from .archive import PDF_LOCK

    with PDF_LOCK:
        page = pdf[index]
        try:
            width, height = page.get_width(), page.get_height()
            out = PageText(index=index, width=width, height=height)
            textpage = page.get_textpage()
            try:
                out.lines, out.chars = _lines(raw, textpage.raw, index, height)
            finally:
                textpage.close()
            if keep_pictures and pictures_dir is not None:
                out.pictures = _pictures(page, index, height, pictures_dir)
        finally:
            page.close()
    return out


def _lines(raw, tp, index: int, height: float) -> tuple[list[Line], int]:
    count = raw.FPDFText_CountChars(tp)
    left, right, bottom, top = (ctypes.c_double() for _ in range(4))
    ox, oy = ctypes.c_double(), ctypes.c_double()
    name_buf = ctypes.create_string_buffer(256)
    flags = ctypes.c_int()
    fonts: dict[int, tuple[bool, bool]] = {}
    lines: list[Line] = []
    cur: dict | None = None
    chars = 0
    broke = False  # PDFium put a line break here; the next character decides whether the line really ends

    def close() -> None:
        nonlocal cur
        if cur is None:
            return
        spans: list[Span] = []
        for ch, bold, italic, sup in cur["chars"]:
            if spans and (spans[-1].bold, spans[-1].italic, spans[-1].sup) == (bold, italic, sup):
                spans[-1].text += ch
            else:
                spans.append(Span(ch, bold, italic, sup))
        if spans and "".join(s.text for s in spans).strip():
            sizes = cur["sizes"] or Counter([cur["size"]])
            lines.append(Line(page=index, x0=round(cur["x0"], 2), x1=round(cur["x1"], 2),
                              top=round(height - cur["top"], 2), bottom=round(height - cur["bottom"], 2),
                              size=sizes.most_common(1)[0][0], spans=spans, hyphen=cur["hyphen"]))
        cur = None

    for i in range(count):
        code = raw.FPDFText_GetUnicode(tp, i)
        if code in (0x0D, 0x0A):
            broke = True  # PDFium also breaks at a raised note reference: the next character decides
            continue
        if 0xD800 <= code < 0xE000:  # half of a character above U+FFFF (a formula's letters): PDFium gives them apart
            low = raw.FPDFText_GetUnicode(tp, i + 1) if code < 0xDC00 and i + 1 < count else 0
            if not 0xDC00 <= low < 0xE000:
                continue  # the second half, read with the first, or a lone one
            code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
        # PDFium's own line-end hyphen (0x02), or a soft hyphen the typesetter left in the text
        hyphen = code in (0x02, 0xAD) or bool(raw.FPDFText_IsHyphen(tp, i))
        ch = "-" if hyphen else _clean(chr(code)) if code else ""
        if not ch:
            continue
        generated = bool(raw.FPDFText_IsGenerated(tp, i))
        size = raw.FPDFText_GetFontSize(tp, i) or 0.0
        raw.FPDFText_GetCharBox(tp, i, left, right, bottom, top)
        raw.FPDFText_GetCharOrigin(tp, i, ox, oy)
        if generated and ch == " ":
            if cur is not None:
                cur["chars"].append((" ", False, False, False))
            continue
        obj = raw.FPDFText_GetTextObject(tp, i)
        key = ctypes.cast(obj, ctypes.c_void_p).value or 0
        style = fonts.get(key)
        if style is None:
            got = raw.FPDFText_GetFontInfo(tp, i, name_buf, len(name_buf), ctypes.byref(flags))
            name = name_buf.value.decode("latin-1", "replace") if got else ""
            style = style_of(name, flags.value, raw.FPDFText_GetFontWeight(tp, i))
            fonts[key] = style
        base = oy.value
        if cur is not None and broke and ch != " ":
            # the same baseline, further right: one line (PDFium broke it around a superscript)
            if abs(base - cur["base"]) < 0.3 * (cur["size"] or size or 1) and ox.value >= cur["x1"] - 1:
                # a word space only where there is a gap ("sztandar¹," stays one word with its marker)
                if cur["chars"] and cur["chars"][-1][0] != " " and ox.value - cur["x1"] > 0.15 * (cur["size"] or 1):
                    cur["chars"].append((" ", False, False, False))
            elif not (size and size <= SUP_SHARE * (cur["size"] or size) and 0 < base - cur["base"] < cur["size"]
                      and ox.value >= cur["x1"] - 1):
                close()
        if ch != " ":
            broke = False
        if cur is not None and ch != " ":
            line_size = cur["size"] or size
            raised = base - cur["base"]
            if size and size <= SUP_SHARE * line_size and 0 < raised < line_size and ox.value >= cur["x1"] - 1:
                if cur["chars"] and cur["chars"][-1][0] == " " and not cur["chars"][-1][3] \
                        and ox.value - cur["x1"] < 0.45 * line_size:
                    cur["chars"].pop()  # PDFium's space before the raised marker: it hugs the word
                cur["chars"].append((ch, False, False, True))  # a note reference above the baseline
                cur["x1"] = max(cur["x1"], right.value)
                chars += 1
                continue
            if abs(raised) > 0.5 * max(line_size, size) or ox.value < cur["x1"] - 3 * max(line_size, 1):
                close()
        if cur is None:
            if ch == " ":
                continue
            cur = {"chars": [], "sizes": Counter(), "x0": left.value, "x1": right.value, "top": top.value,
                   "bottom": bottom.value, "base": base, "size": size, "hyphen": False}
        if ch != " ":
            cur["sizes"][round(size * 2) / 2] += 1
            cur["size"] = max(cur["sizes"], key=cur["sizes"].get)  # the size of most of the line
            cur["x0"] = min(cur["x0"], left.value)
            cur["x1"] = max(cur["x1"], right.value)
            cur["top"] = max(cur["top"], top.value)
            cur["bottom"] = min(cur["bottom"], bottom.value)
            chars += 1
        cur["chars"].append((ch, *style, False))
        cur["hyphen"] = hyphen
    close()
    return lines, chars


def _pictures(page, index: int, height: float, folder: Path) -> list[Picture]:
    import pypdfium2.raw as raw

    out: list[Picture] = []
    try:
        objects = list(page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=3))
    except Exception:  # noqa: BLE001 - a broken page keeps its text
        return out
    for n, obj in enumerate(objects):
        try:
            x0, y0, x1, y1 = obj.get_bounds()
        except Exception:  # noqa: BLE001
            continue
        if x1 - x0 < TINY_IMAGE or y1 - y0 < TINY_IMAGE:
            continue
        try:
            image = obj.get_bitmap(render=True).to_pil()
        except Exception:  # noqa: BLE001 - an image PDFium cannot decode is left out
            try:
                image = obj.get_bitmap(render=False).to_pil()
            except Exception:  # noqa: BLE001
                continue
        data, w, h = _jpeg(image)
        if not data:
            continue
        name = f"p{index + 1:04d}-{n + 1:02d}.jpg"
        (folder / name).write_bytes(data)
        out.append(Picture(page=index, x0=round(x0, 2), x1=round(x1, 2), top=round(height - y1, 2),
                           bottom=round(height - y0, 2), name=name, width=w, height=h))
    return out


def _jpeg(image) -> tuple[bytes, int, int]:
    from PIL import Image

    try:
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            flat = Image.new("RGB", image.size, (255, 255, 255))
            flat.paste(image, mask=image.split()[-1])
            image = flat
        elif image.mode != "RGB":
            image = image.convert("RGB")
        if max(image.size) > IMAGE_MAX_PX:
            image.thumbnail((IMAGE_MAX_PX, IMAGE_MAX_PX))
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=85, optimize=True)
        return buf.getvalue(), image.size[0], image.size[1]
    except Exception:  # noqa: BLE001
        return b"", 0, 0


def render_jpeg(pdf, index: int, width: int = 1200) -> bytes:
    """A page as a JPEG (the cover)."""
    from .archive import PDF_LOCK, render_scale

    with PDF_LOCK:
        page = pdf[index]
        try:
            scale = render_scale(page.get_width() or 1, page.get_height() or 1, width)
            image = page.render(scale=scale).to_pil().convert("RGB")
        finally:
            page.close()
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=85, optimize=True)
    return buf.getvalue()


def is_cover_page(page: PageText) -> bool:
    """A first page that is one big picture with little or no text: the book's cover, not a figure."""
    area = page.width * page.height or 1
    big = any((p.x1 - p.x0) * (p.bottom - p.top) >= COVER_SHARE * area for p in page.pictures)
    return big and page.chars < 200


def to_json(pages: list[PageText]) -> list[dict]:
    return [asdict(p) for p in pages]


def from_json(data: list[dict]) -> list[PageText]:
    out = []
    for p in data:
        lines = [Line(**{**ln, "spans": [Span(**s) for s in ln["spans"]]}) for ln in p.get("lines", [])]
        pictures = [Picture(**pic) for pic in p.get("pictures", [])]
        out.append(PageText(index=p["index"], width=p["width"], height=p["height"], lines=lines,
                            pictures=pictures, chars=p.get("chars", 0)))
    return out
