"""0.59: the automatic quality label of one file of a book, measured cheaply from the file itself.

Only files that are quality versions (two or more files of one format family in one book, services/book_versions.py)
are measured, by the ``book_quality`` job (main lane: it reads files). What is measured and why:

PDF (up to ``SAMPLES`` pages spread over the book, PDFium):
* a page is an *image page* when one picture covers at least ``IMAGE_COVER`` of it (a scanned page; an OCR text
  layer under the picture does not change that, it is recorded as ``ocr_text``);
* most sampled pages image pages -> a scan. Its resolution is the median DPI of those pictures (the PDF's own
  scale: picture pixels over the page's printed size): ``scan_hd`` from ``SCAN_HD_DPI`` (300), else ``scan``;
* else, pages with a text layer (``TEXT_CHARS`` characters or more) -> ``digital`` (made from the text, sharp at
  any zoom);
* neither (vector drawings only, or nothing readable) -> no label.

EPUB (the package document and up to ``TEXT_SAMPLE`` characters of the text):
* ``ocr``: an OCR program's marker (ABBYY FineReader, Tesseract, ...) in the package or the text, or OCR error
  patterns in the text above their thresholds: words broken by a hyphen and a space ("frag- ment"), letters mixed
  with digits inside a word ("l0ve", "c1ean"), paragraphs cut in the middle of a sentence (one ending without
  punctuation and the next starting in lower case: page lines turned into paragraphs);
* ``converted``: conversion marks (calibre's split files "index_split_000.html", ``page_styles.css``, its
  ``class="calibre..."`` styling, the generator mark of the app's own EPUB copy of a PDF) or a thin structure (no cover, or a table of contents of fewer than 2 entries
  in a book of 4 or more content documents);
* ``retail``: everything else (cover, contents, own styling, as a publisher's file comes);
* a picture book (fixed layout, or at least as many pictures as content documents with little text) is labelled
  by its pictures' resolution instead, like a CBZ.
Embedded fonts, the number of stylesheets, filled metadata and pictures are recorded in the basis for the user.

CBZ/CBR/CB7/CBT (comic-style archive books): the median long side of up to 5 sampled inside pages: ``4k`` from
``RES_4K`` (3600 px), ``hd`` from ``RES_HD`` (1600 px), else ``sd``.

MOBI, AZW3, FB2, DJVU, ...: nothing cheap tells their quality apart: no label (the user sets one).
"""

import io
import json
import logging
import re
import statistics
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from . import book_xml
from .archive import ArchiveError, zip_read_capped

log = logging.getLogger(__name__)

SAMPLES = 5
IMAGE_COVER = 0.7
TEXT_CHARS = 40
SCAN_HD_DPI = 300
RES_HD = 1600
RES_4K = 3600
TEXT_SAMPLE = 150_000
MAX_MEMBER = 4_000_000
# OCR error thresholds, per 1000 words / share of paragraphs
OCR_HYPHEN_BREAKS = 2.0
OCR_DIGIT_MIX = 2.0
OCR_CUT_PARAGRAPHS = 0.2
OCR_MIN_WORDS = 300

_NS = {"c": "urn:oasis:names:tc:opendocument:xmlns:container", "opf": "http://www.idpf.org/2007/opf",
       "dc": "http://purl.org/dc/elements/1.1/"}
_OCR_MARK = re.compile(rb"abbyy|finereader|tesseract|omnipage|readiris|ocrmypdf", re.I)
_SPLIT_FILE = re.compile(r"_split_\d+\.x?html?$", re.I)
_CALIBRE_CLASS = re.compile(rb"class=\"calibre\d*\b", re.I)
_PDF_COPY = re.compile(rb'<meta name="generator" content="RealLibrary PDF to EPUB"')
_TAGS = re.compile(r"<[^<>]+>")
_PARA_TAG = re.compile(rb"<(/?)p\b[^<>]*>", re.I)
_WORD = re.compile(r"\w+", re.U)
_HYPHEN_BREAK = re.compile(r"(?<![a-ząćęłńóśźż])[a-ząćęłńóśźż]{2,}- [a-ząćęłńóśźż]{2,}")
_DIGIT_MIX = re.compile(r"\b(?=\w*\d)(?=\w*[^\W\d_])[^\W_]{3,}\b", re.U)
_ORDINAL = re.compile(r"^\d+(st|nd|rd|th|s|d|x|p|k|m|km|kg|cm|mm|ml|mp3|mp4|r|v|b)?$|^[a-z]{1,3}\d{1,4}$", re.I)
_SENTENCE_END = tuple('.!?…:;"”»)\'’—–-')
_FONT_TYPES = ("font/", "application/font", "application/x-font", "application/vnd.ms-opentype")
_FONT_EXTS = (".ttf", ".otf", ".woff", ".woff2")



def measure(path: str | Path, ext: str) -> tuple[str | None, dict]:
    """(automatic label, what it was measured from). Raises OSError / an archive error for an unreadable file."""
    ext = (ext or "").lower()
    if ext == ".pdf":
        return measure_pdf(Path(path))
    if ext in (".epub", ".kepub"):
        return measure_epub(Path(path))
    return None, {"kind": "none"}


def resolution_label(long_side: int) -> str | None:
    if long_side <= 0:
        return None
    return "4k" if long_side >= RES_4K else "hd" if long_side >= RES_HD else "sd"


# --- PDF ------------------------------------------------------------------------------------------------------------

def _spread(count: int, k: int = SAMPLES) -> list[int]:
    if count <= k:
        return list(range(count))
    return sorted({round(i * (count - 1) / (k - 1)) for i in range(k)})


def measure_pdf(path: Path) -> tuple[str | None, dict]:
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    from .archive import PDF_LOCK

    image_pages, text_pages, dpis, chars = 0, 0, [], []
    with PDF_LOCK:
        try:
            pdf = pdfium.PdfDocument(str(path))
        except pdfium.PdfiumError as exc:
            raise OSError(f"Cannot open PDF: {exc}") from exc
        try:
            count = len(pdf)
            sampled = _spread(count)
            for index in sampled:
                page = pdf[index]
                try:
                    width, height = page.get_size()
                    area = max(width * height, 1.0)
                    textpage = page.get_textpage()
                    try:
                        n = textpage.count_chars()
                    finally:
                        textpage.close()
                    chars.append(n)
                    best_cover, best_dpi = 0.0, 0.0
                    for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=2):
                        left, bottom, right, top = obj.get_bounds()
                        cover = max(0.0, right - left) * max(0.0, top - bottom) / area
                        if cover > best_cover:
                            best_cover = cover
                            px_w, _px_h = obj.get_px_size()
                            shown = max(right - left, 1e-6) / 72.0
                            best_dpi = px_w / shown if px_w else 0.0
                    if best_cover >= IMAGE_COVER:
                        image_pages += 1
                        if best_dpi:
                            dpis.append(best_dpi)
                    if n >= TEXT_CHARS:
                        text_pages += 1
                finally:
                    page.close()
        finally:
            pdf.close()
    basis = {"kind": "pdf", "pages": count, "sampled": len(sampled), "image_pages": image_pages,
             "text_pages": text_pages, "chars": int(statistics.median(chars)) if chars else 0}
    if sampled and image_pages * 2 > len(sampled):
        dpi = int(round(statistics.median(dpis))) if dpis else 0
        basis |= {"dpi": dpi, "ocr_text": text_pages > 0}
        return ("scan_hd" if dpi >= SCAN_HD_DPI else "scan"), basis
    if sampled and text_pages * 2 >= len(sampled):
        return "digital", basis
    return None, basis


# --- EPUB -----------------------------------------------------------------------------------------------------------

def ocr_signals(paragraphs: list[str]) -> dict:
    """OCR error patterns in a text sample: per 1000 words, and the share of paragraphs cut mid-sentence."""
    text = "\n".join(paragraphs)
    words = len(_WORD.findall(text))
    per_k = 1000.0 / words if words else 0.0
    hyphen = len(_HYPHEN_BREAK.findall(text))
    mixed = sum(1 for w in _DIGIT_MIX.findall(text) if not _ORDINAL.match(w))
    cut = 0
    pairs = 0
    for a, b in zip(paragraphs, paragraphs[1:]):
        a, b = a.strip(), b.strip()
        if len(a) < 20 or not b:
            continue
        pairs += 1
        if not a.endswith(_SENTENCE_END) and b[0].islower():
            cut += 1
    return {"words": words, "hyphen_breaks": round(hyphen * per_k, 2), "digit_mix": round(mixed * per_k, 2),
            "cut_paragraphs": round(cut / pairs, 3) if pairs else 0.0}


def looks_ocr(signals: dict) -> bool:
    if signals.get("words", 0) < OCR_MIN_WORDS:
        return False
    return (signals["hyphen_breaks"] >= OCR_HYPHEN_BREAKS or signals["digit_mix"] >= OCR_DIGIT_MIX
            or signals["cut_paragraphs"] >= OCR_CUT_PARAGRAPHS)


def _image_size(data: bytes) -> tuple[int, int] | None:
    from PIL import Image

    try:
        return Image.open(io.BytesIO(data)).size
    except Exception:
        return None


def _paragraphs(raw: bytes):
    """The paragraphs of a document as they are written, tags and all; one that is never closed ends at the next."""
    start = None
    for tag in _PARA_TAG.finditer(raw):
        if start is not None:
            yield raw[start:tag.start()]
        start = None if tag.group(1) else tag.end()


def measure_epub(path: Path) -> tuple[str | None, dict]:
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise OSError(f"Cannot open EPUB: {exc}") from exc
    with zf:
        names = zf.namelist()
        name_set = set(names)
        try:
            container = book_xml.parse(zip_read_capped(zf, "META-INF/container.xml"))
            rootfile = container.find(".//c:rootfile", _NS)
            opf_path = rootfile.get("full-path") if rootfile is not None else None
            raw_opf = zip_read_capped(zf, opf_path) if opf_path in name_set else b""
            opf = book_xml.parse(raw_opf) if raw_opf else None
        except (KeyError, ET.ParseError, ArchiveError) as exc:
            raise OSError(f"EPUB without a readable package document: {exc}") from exc
        if opf is None:
            raise OSError("EPUB without a package document (OPF)")
        base = PurePosixPath(opf_path).parent

        def member(href: str | None) -> str | None:
            if not href:
                return None
            full = str(PurePosixPath(str(base / unquote(href)) if str(base) != "." else unquote(href)))
            return full if full in name_set else None

        items = opf.findall("opf:manifest/opf:item", _NS)
        manifest = {i.get("id"): i for i in items}
        spine = [member(manifest[r.get("idref")].get("href")) for r in opf.findall("opf:spine/opf:itemref", _NS)
                 if r.get("idref") in manifest]
        spine = [s for s in spine if s]
        fonts = sum(1 for i in items if (i.get("media-type") or "").startswith(_FONT_TYPES)
                    or (i.get("href") or "").lower().endswith(_FONT_EXTS))
        styles = [i for i in items if (i.get("media-type") or "") == "text/css"]
        image_items = [i for i in items if (i.get("media-type") or "").startswith("image/")]
        meta = opf.find("opf:metadata", _NS)
        cover = any("cover-image" in (i.get("properties") or "").split() for i in items) or (
            meta is not None and any((m.get("name") or "").lower() == "cover" for m in meta.findall("opf:meta", _NS)))
        filled = 0
        fixed = False
        if meta is not None:
            for tag in ("title", "creator", "language", "publisher", "identifier", "date", "description", "subject"):
                if any((e.text or "").strip() for e in meta.findall(f"dc:{tag}", _NS)):
                    filled += 1
            fixed = any((m.get("property") or "") == "rendition:layout" and (m.text or "").strip() == "pre-paginated"
                        for m in meta.findall("opf:meta", _NS))
        toc = _toc_entries(zf, items, member)
        markers = []
        if any(_SPLIT_FILE.search(n) for n in names):
            markers.append("split_files")
        if any(PurePosixPath(n).name.lower() == "page_styles.css" for n in names):
            markers.append("page_styles")
        if _PDF_COPY.search(raw_opf):
            markers.append("pdf_copy")  # 1.4: RealLibrary's own EPUB copy of a PDF (services/pdf_epub.py)
        ocr_marker = bool(_OCR_MARK.search(raw_opf))
        paragraphs: list[str] = []
        total = 0
        calibre_classes = False
        text_chars = 0
        for name in spine:
            info = zf.getinfo(name)
            if info.file_size > MAX_MEMBER:
                continue
            text = book_xml.decode(zf.read(info))
            raw = text.encode("utf-8", "replace")
            if not calibre_classes and _CALIBRE_CLASS.search(raw):
                calibre_classes = True
            if not ocr_marker and _OCR_MARK.search(raw[:4000]):
                ocr_marker = True
            if total < TEXT_SAMPLE:
                for p in _paragraphs(raw):
                    text = re.sub(r"\s+", " ", _TAGS.sub(" ", p.decode("utf-8", "replace"))).strip()
                    if text:
                        paragraphs.append(text)
                        total += len(text)
            text_chars += len(_TAGS.sub("", text).strip())
        if calibre_classes:
            markers.append("calibre_classes")
        sizes = []
        for item in image_items[:: max(1, len(image_items) // SAMPLES)][:SAMPLES]:
            name = member(item.get("href"))
            if name and zf.getinfo(name).file_size <= MAX_MEMBER * 4:
                size = _image_size(zf.read(name))
                if size:
                    sizes.append(size)
    long_side = int(statistics.median(max(s) for s in sizes)) if sizes else 0
    signals = ocr_signals(paragraphs)
    basis = {"kind": "epub", "spine": len(spine), "toc": toc, "fonts": fonts, "styles": len(styles), "cover": cover,
             "metadata": filled, "images": len(image_items), "image_px": long_side, "markers": markers,
             "ocr_marker": ocr_marker, **{k: signals[k] for k in ("words", "hyphen_breaks", "digit_mix",
                                                                  "cut_paragraphs")}}
    pictures = fixed or (len(image_items) >= max(len(spine), 1) and text_chars < 200 * max(len(spine), 1))
    if pictures and long_side:
        basis["picture_book"] = True
        return resolution_label(long_side), basis
    if ocr_marker or looks_ocr(signals):
        return "ocr", basis
    thin = not cover or (len(spine) >= 4 and toc < 2)
    if markers or thin:
        return "converted", basis
    return "retail", basis


def _toc_entries(zf: zipfile.ZipFile, items, member) -> int:
    """Entries of the table of contents: the EPUB 3 nav document's links, else the NCX's navPoints."""
    nav = next((i for i in items if "nav" in (i.get("properties") or "").split()), None)
    ncx = next((i for i in items if (i.get("media-type") or "") == "application/x-dtbncx+xml"), None)
    for item, pattern in ((nav, rb"<a\b"), (ncx, rb"<navPoint\b")):
        name = member(item.get("href")) if item is not None else None
        if name:
            try:
                count = len(re.findall(pattern, zip_read_capped(zf, name), re.I))
            except (KeyError, ArchiveError):
                continue
            if count:
                return count
    return 0


# --- comic-style archive books ----------------------------------------------------------------------------------------

def measure_archive(comic) -> tuple[str | None, dict]:
    from .pages import read_page_size_or_error

    (width, height), failure = read_page_size_or_error(comic)
    if failure is not None:
        raise OSError(str(failure))
    long_side = max(width, height)
    return resolution_label(long_side), {"kind": "pages", "px": [width, height]}


def measure_comic(comic) -> tuple[str | None, str]:
    """(label, basis JSON) of a book's file. Reads the file."""
    from .books import BOOK_ARCHIVE_EXTS

    if comic.file_ext in BOOK_ARCHIVE_EXTS:
        label, basis = measure_archive(comic)
    else:
        label, basis = measure(comic.path, comic.file_ext)
    return label, json.dumps(basis, sort_keys=True)
