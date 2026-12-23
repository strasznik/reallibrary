"""0.31: ISBNs read from the files themselves (no online lookup).

Every ISBN is checksum-verified and stored as its ISBN-13 (``books.normalize_isbn``). Where one comes from, in the
order a book's own identifier is preferred:

* metadata of the file: the EPUB package's ``dc:identifier`` (``opf:scheme="ISBN"``, ``urn:isbn:``, a plain number),
  MOBI EXTH / FB2 ``<isbn>``, PDF document info and XMP, ComicInfo.xml ``<GTIN>`` (a 978/979 EAN-13 only);
* the book's file name ("Title (9781234567897)", 0.30);
* text inside the file: EPUB copyright / title pages, the first and last pages of a PDF, ComicInfo Notes/Summary,
  and for collected editions the indicia page text the collected-issues detection reads anyway (``indicia``; no
  second OCR pass).

The first ISBN found is the primary one (``Comic.isbn``), the others are kept as alternates (``isbn_alternates``,
a print and an e-book ISBN of the same book). ``Comic.isbn_source`` says where the primary one came from:
filename | epub | pdf | mobi | fb2 | comicinfo | indicia | ai | manual. A user's edit locks the field ("isbn").
The AI never brings an ISBN of its own: ``accept_ai`` takes only one the app found in the file.
"""

import json
import re
import zipfile
from pathlib import Path

from sqlalchemy import or_

from ..models import Comic
from .books import _TAGS, normalize_isbn

SOURCES = ("filename", "epub", "pdf", "mobi", "fb2", "comicinfo", "indicia", "ai", "manual")
# sources a reading of the file itself gives again: a new reading may replace a primary ISBN from one of them
FILE_SOURCES = frozenset({"filename", "epub", "pdf", "mobi", "fb2", "comicinfo", "indicia"})
MAX_ALTERNATES = 5

# "ISBN 978-83-240-1234-5", "ISBN: 83-7000-123-4", "ISBN-13: ...", "e-ISBN ...", "ISBN (ebook) ..."
_LABEL = re.compile(r"ISBN(?:-?1[03])?(?:\s*\([^)\n]{0,24}\))?\s*[:：]?\s*", re.IGNORECASE)
# a bare EAN-13 of a book (978/979): a barcode's number printed on a copyright page
_BARE13 = re.compile(r"(?<![\d-])97[89](?:[ \-‐-–]?\d){10}(?![\d])")
_SEPARATORS = " - ‐‑‒–"


def _after_label(text: str) -> str | None:
    """The ISBN right after an "ISBN" label: digits (and a final X) joined over spaces and hyphens; the longest
    valid reading (13 digits, else 10) wins, so a year or a page number after it does not spoil it."""
    digits = ""
    for ch in text[:40]:
        if ch.isdigit():
            digits += ch
        elif ch in "Xx" and len(digits) == 9:
            digits += "X"
            break
        elif ch in _SEPARATORS:
            continue
        else:
            break
        if len(digits) >= 13:
            break
    for length in (13, 10):
        if len(digits) >= length and (isbn := normalize_isbn(digits[:length])):
            return isbn
    return None


def find_all(text: str | None) -> list[str]:
    """Every valid ISBN in a text, as ISBN-13, in order of appearance (no repeats): numbers after an "ISBN" label
    (ISBN-10 or -13), and bare 978/979 numbers (an ISBN-10 without its label is never taken: too many numbers look
    like one)."""
    if not text:
        return []
    found: list[tuple[int, str]] = []
    for m in _LABEL.finditer(text):
        if (isbn := _after_label(text[m.end():])) is not None:
            found.append((m.start(), isbn))
    for m in _BARE13.finditer(text):
        if (isbn := normalize_isbn(m.group(0))) is not None:
            found.append((m.start(), isbn))
    out: list[str] = []
    for _, isbn in sorted(found):
        if isbn not in out:
            out.append(isbn)
    return out


def alternates(comic: Comic) -> list[str]:
    try:
        values = json.loads(comic.isbn_alternates or "[]")
    except ValueError:
        return []
    return [v for v in values if isinstance(v, str)]


def evidence(comic: Comic) -> list[str]:
    """ISBNs the app itself found for this comic (primary + alternates, and any in its stored indicia text)."""
    out = [i for i in [comic.isbn, *alternates(comic)] if i]
    for isbn in find_all(comic.collected_raw):
        if isbn not in out:
            out.append(isbn)
    return out


def _set(comic: Comic, primary: str | None, source: str | None, others: list[str]) -> bool:
    others = [o for o in dict.fromkeys(others) if o and o != primary][:MAX_ALTERNATES]
    encoded = json.dumps(others) if others else None
    changed = (comic.isbn, comic.isbn_source, comic.isbn_alternates) != (primary, source, encoded)
    comic.isbn, comic.isbn_source, comic.isbn_alternates = primary, source, encoded
    return changed


def apply(comic: Comic, found: list[tuple[str, str]], *, replace: bool = True) -> bool:
    """Stores what a reading of the file found: ``found`` = [(isbn, source)] in order of preference (invalid
    values are dropped). The first becomes the primary ISBN when the comic has none, or (``replace``) when its
    current one came from the file too (a new reading of the same file); one from the AI or the user stays.
    The rest, and a primary that was replaced, are kept as alternates. Never when the user edited the ISBN
    (locked). Returns whether anything changed."""
    from .fan_made import fan_made
    from .library import locked_fields

    if "isbn" in locked_fields(comic) or fan_made(comic):
        return False  # an ISBN on a fan-made collection's pages is of a book they were taken from
    clean: list[tuple[str, str]] = []
    for value, source in found:
        if (isbn := normalize_isbn(value)) and isbn not in [c[0] for c in clean]:
            clean.append((isbn, source))
    if not clean:
        return False
    current, current_source = comic.isbn, comic.isbn_source
    keep = current is not None and not (replace and (current_source in FILE_SOURCES or current_source is None))
    primary, source = (current, current_source) if keep else clean[0]
    others = [i for i, _ in clean] + alternates(comic) + ([current] if current else [])
    return _set(comic, primary, source, others)


def set_by_owner(comic: Comic, value: str | None, source: str = "manual") -> None:
    """The user's edit (validated by the caller): the old primary ISBN stays among the alternates."""
    old = comic.isbn
    _set(comic, value, source if value else None, ([old] if old and old != value else []) + alternates(comic))


def accept_ai(comic: Comic, value) -> str | None:
    """An ISBN the AI named, only when it passes the checksum AND the app found it in this comic's file (primary,
    alternates, indicia text): never one the AI made up."""
    isbn = normalize_isbn(str(value)) if value not in (None, "") else None
    return isbn if isbn is not None and isbn in evidence(comic) else None


def apply_ai(comic: Comic, value) -> bool:
    """The AI picked one of the file's ISBNs as the book's: it becomes the primary one with source "ai" (only when
    it differs from the current primary and the user did not edit the field)."""
    from .library import locked_fields

    isbn = accept_ai(comic, value)
    if isbn is None or isbn == comic.isbn or "isbn" in locked_fields(comic):
        return False
    return _set(comic, isbn, "ai", [comic.isbn] + alternates(comic) if comic.isbn else alternates(comic))


# --- reading the files ------------------------------------------------------------------------------------------

_EPUB_TEXT_NAMES = re.compile(r"copyright|colophon|imprint|legal|title|info|isbn|stopka|metryk|redakc|wydawc|"
                              r"credits|front|cover", re.IGNORECASE)
_MAX_MEMBER = 512 * 1024  # never read more of one EPUB page than this


def epub_text(path: Path, spine: list[str]) -> list[str]:
    """ISBNs in the text of an EPUB's copyright / title pages: spine documents named like those, then the first
    and the last three of the spine (one open of the zip, small members only)."""
    try:
        with zipfile.ZipFile(path) as zf:
            return epub_text_in(zf, spine)
    except (OSError, zipfile.BadZipFile):
        return []


def epub_text_in(zf: zipfile.ZipFile, spine: list[str]) -> list[str]:
    """``epub_text`` on a zip already open (0.32: ``books.read_epub`` reads it in the same open)."""
    named = [s for s in spine if _EPUB_TEXT_NAMES.search(Path(s).name)]
    picked = list(dict.fromkeys(named + spine[:3] + spine[-3:]))
    out: list[str] = []
    try:
        for name in picked:
            try:
                info = zf.getinfo(name)
            except KeyError:
                continue
            if info.file_size > _MAX_MEMBER:
                continue
            text = _TAGS.sub(" ", zf.read(info).decode("utf-8", "ignore"))
            for isbn in find_all(text):
                if isbn not in out:
                    out.append(isbn)
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError):
        return out
    return out


_XMP = re.compile(rb"<x:xmpmeta.*?</x:xmpmeta>", re.DOTALL)
_XMP_ISBN = re.compile(r"<[^>]*isbn[^>]*>\s*([^<]{10,40})<|isbn[\w:]*\s*=\s*\"([^\"]{10,40})\"|urn:isbn:([\dXx\-]+)",
                       re.IGNORECASE)
_XMP_WINDOW = 1024 * 1024


def _xmp_isbns(path: Path) -> list[str]:
    """ISBNs in the PDF's XMP packet (prism:isbn, dc:identifier urn:isbn:, pdfx ISBN), searched in the first and the
    last MB of the file only (the packet is plain text; no full read)."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            head = fh.read(_XMP_WINDOW)
            tail = b""
            if size > _XMP_WINDOW:
                fh.seek(max(_XMP_WINDOW, size - _XMP_WINDOW))
                tail = fh.read(_XMP_WINDOW)
    except OSError:
        return []
    out: list[str] = []
    for packet in _XMP.findall(head) + _XMP.findall(tail):
        text = packet.decode("utf-8", "ignore")
        for m in _XMP_ISBN.finditer(text):
            value = next(g for g in m.groups() if g)
            for isbn in [normalize_isbn(value)] + find_all(value):
                if isbn and isbn not in out:
                    out.append(isbn)
        for isbn in find_all(text):
            if isbn not in out:
                out.append(isbn)
    return out


PDF_TEXT_PAGES = 4  # the first and the last few pages: copyright page, back cover


def pdf(path: Path) -> tuple[list[str], list[str]]:
    """(metadata ISBNs, text ISBNs) of a PDF: document info (Subject, Keywords, ...) and XMP; the text layer of
    the first and the last PDF_TEXT_PAGES pages (no OCR)."""
    from .archive import ArchiveError, PdfContainer

    try:
        with PdfContainer(path) as container:
            return pdf_in(container, path, text_always=True)
    except (ArchiveError, OSError, IndexError, ValueError):
        return [i for i in _xmp_isbns(path)], []


def pdf_in(container, path: Path, *, text_always: bool = False) -> tuple[list[str], list[str]]:
    """``pdf`` on a PdfContainer already open (0.32: ``books.read_pdf`` reads it in the same open). The XMP packet
    (raw bytes of the file's first and last MB: PDFium has no XMP reader) and the text pages are read only when the
    document info gave no ISBN, unless ``text_always`` (the backfill wants every ISBN the file shows)."""
    meta: list[str] = []
    text: list[str] = []
    try:
        for value in container.metadata().values():
            for isbn in find_all(value):
                if isbn not in meta:
                    meta.append(isbn)
    except (OSError, ValueError):
        pass
    if text_always or not meta:
        for isbn in _xmp_isbns(path):
            if isbn not in meta:
                meta.append(isbn)
    if text_always or not meta:
        try:
            count = container.page_count()
            pages = list(range(min(PDF_TEXT_PAGES, count)))
            pages += [i for i in range(max(0, count - PDF_TEXT_PAGES), count) if i not in pages]
            for i in pages:
                for isbn in find_all(container.page_text(i)):
                    if isbn not in text:
                        text.append(isbn)
        except Exception:  # noqa: BLE001 - a broken text layer (PDFium errors, OSError): no ISBN from the text
            pass
    return meta, [i for i in text if i not in meta]


def comicinfo(info) -> list[str]:
    """ComicInfo.xml: <GTIN> (a book's EAN-13 is its ISBN; a UPC of a single issue is not), then an ISBN in the
    Notes or the Summary."""
    if info is None:
        return []
    out: list[str] = []
    gtin = normalize_isbn(info.gtin) if getattr(info, "gtin", None) else None
    if gtin and len(re.sub(r"\D", "", info.gtin or "")) == 13:
        out.append(gtin)
    for text in (info.notes, info.summary):
        for isbn in find_all(text):
            if isbn not in out:
                out.append(isbn)
    return out


EBOOK_META_SOURCE = {".epub": "epub", ".kepub": "epub", ".pdf": "pdf", ".mobi": "mobi", ".azw": "mobi",
                     ".azw3": "mobi", ".prc": "mobi", ".pdb": "mobi", ".fb2": "fb2", ".fb2.zip": "fb2"}


def book_candidates(path: Path, ext: str, info, name_isbn: str | None) -> list[tuple[str, str]]:
    """What an e-book says, best first: its metadata, its file name, then the text of its copyright pages (only
    read when the metadata has none: one more small read)."""
    source = EBOOK_META_SOURCE.get(ext)
    found: list[tuple[str, str]] = []
    meta = list(getattr(info, "isbns", None) or [])
    if not meta and getattr(info, "isbn", None) and (one := normalize_isbn(info.isbn)):
        meta = [one]
    text: list[str] = []
    read_already = getattr(info, "text_isbns", None)  # 0.32: read in the same open as the metadata
    if ext == ".pdf":
        if read_already is not None:
            text = list(read_already)
        else:
            pdf_meta, text = pdf(path)
            meta += [i for i in pdf_meta if i not in meta]
    found += [(i, source or "epub") for i in meta]
    if name_isbn:
        found.append((name_isbn, "filename"))
    if ext in (".epub", ".kepub") and not meta:
        text = list(read_already) if read_already is not None else \
            epub_text(path, list(getattr(info, "spine", None) or []))
    found += [(i, source or "epub") for i in text if i not in meta]
    return found


def search_clause(q: str):
    """The search box matches an ISBN typed with or without hyphens (an ISBN-10 finds its ISBN-13 too); None when
    the text is not an ISBN-like number."""
    compact = re.sub(r"[\s\-]", "", q or "").upper()
    if compact.upper().startswith("ISBN"):
        compact = re.sub(r"^ISBN(?:-?1[03])?:?", "", compact)
    if not re.fullmatch(r"\d{5,12}[\dX]", compact):
        return None
    full = normalize_isbn(compact)
    if full is not None:
        return or_(Comic.isbn == full, Comic.isbn_alternates.like(f'%"{full}"%'))
    return or_(Comic.isbn.like(f"%{compact}%"), Comic.isbn_alternates.like(f"%{compact}%"))


def read_file(db, comic: Comic) -> list[tuple[str, str]]:
    """The backfill's reading of one comic's file(s), read only, without any lock (Admin -> Updates, job
    ``isbn_read``): an e-book's metadata, name and copyright pages (and those of its other formats); a comic
    archive's ComicInfo.xml; a PDF's info, XMP and first/last pages; the indicia text the collected-issues detection
    stored. Never OCR."""
    from sqlalchemy import select

    from .. import iostats
    from .archive import PdfContainer, open_container
    from .books import file_ext, file_stem, find_isbn, is_ebook, read_book
    from .comicinfo import parse_comicinfo

    found: list[tuple[str, str]] = []
    path = Path(comic.path)
    if is_ebook(comic):
        files = [comic] + list(db.scalars(select(Comic).where(Comic.book_id == comic.id, Comic.file_role == "format",
                                                               Comic.missing.is_(False), Comic.trashed.is_(False))))
        for f in files:
            iostats.record("archive_open")
            info = read_book(Path(f.path))
            found += book_candidates(Path(f.path), file_ext(f.file_name), info, find_isbn(file_stem(f.file_name)))
    elif comic.file_ext == ".pdf":
        iostats.record("archive_open")
        meta, text = pdf(path)
        found += [(i, "pdf") for i in meta + text]
    else:
        iostats.record("archive_open")
        with open_container(path) as container:
            if not isinstance(container, PdfContainer):
                name = container.find_member_ci("ComicInfo.xml")
                raw = container.read(name) if name else None
                found += [(i, "comicinfo") for i in comicinfo(parse_comicinfo(raw) if raw else None)]
    found += [(i, "indicia") for i in find_all(comic.collected_raw)]
    return found
