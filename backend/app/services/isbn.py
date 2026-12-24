"""0.31: ISBNs read from the files themselves (no online lookup).

Every ISBN is checksum-verified and stored as its ISBN-13 (``books.normalize_isbn``). Where one comes from, in the
order a book's own identifier is preferred:

* metadata of the file: the EPUB package's ``dc:identifier`` (``opf:scheme="ISBN"``, ``urn:isbn:``, a plain number),
  MOBI EXTH / FB2 ``<isbn>``, PDF document info and XMP, ComicInfo.xml ``<GTIN>`` (a 978/979 EAN-13 only);
* the book's file name ("Title (9781234567897)", 0.30);
* the printed pages: every document of an EPUB that shows an ISBN, the first and last records of a MOBI, the first and
  last pages of a PDF, ComicInfo Notes/Summary, and for collected editions the page texts the collected-issues
  detection reads anyway (``indicia``; no second OCR pass). A file prints other books' ISBNs too (adverts, lists):
  ``isbn_pages.own`` tells which are its own.

The first ISBN found is the primary one (``Comic.isbn``), the others are kept as alternates (``isbn_alternates``,
a print and an e-book ISBN of the same book, the print ones first). ``Comic.isbn_source`` says where the primary one came
from: filename | epub | pdf | mobi | fb2 | comicinfo | indicia | ai | manual. A user's edit locks the field ("isbn").
The AI never brings an ISBN of its own: ``accept_ai`` takes only one the app found in the file. A new primary ISBN is
looked up again, and what the old one's catalogue record filled goes (``isbn_lookup.isbn_changed``).
"""

import json
import re
from pathlib import Path

from sqlalchemy import or_

from ..models import Comic
from .books import normalize_isbn

SOURCES = ("filename", "epub", "pdf", "mobi", "fb2", "comicinfo", "indicia", "ai", "manual")
# sources a reading of the file itself gives again: a new reading may replace a primary ISBN from one of them
FILE_SOURCES = frozenset({"filename", "epub", "pdf", "mobi", "fb2", "comicinfo", "indicia"})
MAX_ALTERNATES = 5

# "ISBN 978-83-240-1234-5", "ISBN: 83-7000-123-4", "ISBN-13: ...", "ISBN 10 ...", "ISBN No. ...", "ISBN # ...",
# "e-ISBN ...", "ISBN (ebook) ...", "SBN ..." (before 1970), "lSBN ..." (a misread I); every part has a length limit
_LABEL = re.compile(r"(?:ISBN|(?<![^\W_])[l1|!]?SBN)(?P<ten>[\s\-\u2010-\u2015]{0,2}1[03](?![0-9]{2}))?"
                    r"\s{0,4}(?:\([^)\n]{0,60}\)\s{0,4})?(?:n(?:o|r|um(?:ber|er))\b\.?|[#№=])?\s{0,4}[:：]?\s{0,4}",
                    re.IGNORECASE)
# the characters that may stand between two digits of a number: spaces, a dot, a soft hyphen, hyphens and dashes
_JOINT = r" \t\u00a0\u2000-\u200b\u202f.\u00ad\-\u2010-\u2015\u2212"
_JOINTS = re.compile(f"[{_JOINT}]")
_HYPHENS = re.compile(r"[\u00ad\-\u2010-\u2015\u2212]")
# a bare EAN-13 of a book (978/979): a barcode's number printed on a copyright page
_BARE13 = re.compile(rf"(?<![\d-])97[89](?:(?:[{_JOINT}]|[\u00ad\-\u2010-\u2015]\s?\n\s?)?\d){{10}}(?!\d)")
_LONGEST = 48  # characters an ISBN takes with its hyphens, at most


def _after_label(text: str, start: int) -> tuple[str, int] | None:
    """The ISBN right after an "ISBN" label and where it ends: digits (and a final X) joined over spaces, dots and
    hyphens, over a line's end only after a hyphen; the longest valid reading (13 digits, else 10) wins, so a year or a
    page number after it does not spoil it. A number that begins as an ISBN-13 and is damaged (a digit missing, misread or
    replaced by a letter) is no ISBN-10: one of ten digits that begins with 978 or 979 needs its last digit apart."""
    digits, ends = "", []
    last = min(len(text), start + _LONGEST)
    for i in range(start, last):
        ch = text[i]
        if ch.isdecimal():
            digits += str(int(ch))
            ends.append(i + 1)
            if len(digits) == 13:
                break
        elif ch in "Xx" and len(digits) == 9:
            digits += "X"
            ends.append(i + 1)
            break
        elif _JOINTS.match(ch) or ch in "\r\n" and _HYPHENS.search(text[max(start, i - 3):i]):
            continue
        else:
            break
    if len(digits) == 13 and (isbn := normalize_isbn(digits)):
        return isbn, ends[12]
    if len(digits) >= 10 and (digits[:3] not in ("978", "979")
                              or len(digits) == 10 and _JOINTS.match(text[ends[9] - 2])
                              ) and (isbn := normalize_isbn(digits[:10])):
        return isbn, ends[9]
    return None


def occurrences(text: str | None) -> list[tuple[int, int, str]]:
    """Every valid ISBN in a text with its place, (start with its label, end, ISBN-13), in order of appearance: numbers
    after an "ISBN" label (ISBN-10 or -13), and bare 978/979 numbers (an ISBN-10 without its label is never taken: too many numbers
    look like one)."""
    if not text:
        return []
    found: dict[int, tuple[int, int, str]] = {}  # by the end of the number: a labelled one is found twice
    for m in _BARE13.finditer(text):
        if (isbn := normalize_isbn(m.group(0).replace(".", ""))) is not None:
            found[m.end()] = (m.start(), m.end(), isbn)
    for m in _LABEL.finditer(text):
        # "ISBN 10 ..." may also be the beginning of the number itself
        got = _after_label(text, m.end()) or (_after_label(text, m.start("ten")) if m.group("ten") else None)
        if got is not None:
            found[got[1]] = (m.start(), got[1], got[0])
    return sorted(found.values())


def find_all(text: str | None) -> list[str]:
    """The ISBNs of ``occurrences`` in order of appearance, each once. Which of them are the book's own is not said:
    ``isbn_pages.own`` tells."""
    return list(dict.fromkeys(isbn for _, _, isbn in occurrences(text)))


def area(isbn: str) -> str:
    """The registration group of an ISBN-13 as a short code: "en" for the groups of the English-speaking countries
    (978-0, 978-1, 979-8), else the group's digits ("9783" German, "9784" Japan, "97883" Poland, "97910" France)."""
    if isbn.startswith(("9780", "9781", "9798")):
        return "en"
    if isbn.startswith("979"):
        return isbn[:5]
    if isbn[3] in "23457":
        return isbn[:4]
    return isbn[:5] if isbn[3:5] < "95" and isbn[3] in "89" else isbn[:6]


def alternates(comic: Comic) -> list[str]:
    try:
        values = json.loads(comic.isbn_alternates or "[]")
    except ValueError:
        return []
    return [v for v in values if isinstance(v, str)]


def page_texts(comic: Comic) -> list[str]:
    """What is stored of the text of a collected edition's pages: all pages the collected-issues detection read, else the
    passage with its list."""
    from sqlalchemy.orm import object_session

    from ..models import ContentsText
    from .contents_text import kept

    session = object_session(comic)
    texts = kept(session.get(ContentsText, comic.id)) if session is not None and comic.id is not None else []
    return texts or [comic.collected_raw or ""]


def evidence(comic: Comic) -> list[str]:
    """ISBNs the app itself found for this comic: primary + alternates, and its own in the stored page texts, without
    those of the other books its pages advertise."""
    from .isbn_pages import own

    printed = own(page_texts(comic), comic.number_value)
    return [i for i in dict.fromkeys([comic.isbn, *alternates(comic), *printed.isbns])
            if i and (i == comic.isbn or i not in printed.others)]


def own_alternates(comic: Comic) -> list[str]:
    """The item's other ISBNs a catalogue may know better than its primary one (``isbn_lookup.ask``), best first: those of
    its imprint page in the stored page texts (print editions first), then the alternates (``book_candidates`` puts the
    print ones first too). Not the numbers of other books, nor those of another country (a translation's original)."""
    from .isbn_pages import own

    def country(isbn: str) -> str:
        return "en" if (group := area(isbn)) == "9784" else group  # Japanese publishers print English books

    printed = own(page_texts(comic), comic.number_value)
    return [i for i in dict.fromkeys([*printed.ranked(), *alternates(comic)])
            if i != comic.isbn and i not in printed.others and country(i) == country(comic.isbn or i)]


def _set(comic: Comic, primary: str | None, source: str | None, others: list[str], *, by_owner: bool = False) -> bool:
    from .isbn_lookup import isbn_changed

    others = [o for o in dict.fromkeys(others) if o and o != primary][:MAX_ALTERNATES]
    encoded = json.dumps(others) if others else None
    changed = (comic.isbn, comic.isbn_source, comic.isbn_alternates) != (primary, source, encoded)
    moved, more = primary != comic.isbn, set(others) - set(alternates(comic))
    comic.isbn, comic.isbn_source, comic.isbn_alternates = primary, source, encoded
    if moved:
        isbn_changed(comic, by_owner=by_owner)
    elif more and comic.isbn_lookup == "none":
        comic.isbn_lookup = None  # no catalogue knew the primary one: the new ones are asked as well
    return changed


def apply(comic: Comic, found: list[tuple[str, str]], *, replace: bool = True, others=()) -> bool:
    """Stores what a reading of the file found: ``found`` = [(isbn, source)] in order of preference (invalid
    values are dropped). The first becomes the primary ISBN when the comic has none, or (``replace``) when its
    current one came from the file too (a new reading of the same file); one from the AI or the user stays.
    The rest, and a primary that was replaced, are kept as alternates, except ``others``: the ISBNs the file prints of other
    books (``isbn_pages.Own.others``). A primary the file gave that is one of those goes also when nothing better was found.
    Never when the user edited the ISBN (locked). Returns whether anything changed."""
    from .fan_made import fan_made
    from .library import locked_fields

    if "isbn" in locked_fields(comic) or fan_made(comic):
        return False  # an ISBN on a fan-made collection's pages is of a book they were taken from
    clean: list[tuple[str, str]] = []
    for value, source in found:
        if (isbn := normalize_isbn(value)) and isbn not in [c[0] for c in clean]:
            clean.append((isbn, source))
    current, current_source = comic.isbn, comic.isbn_source
    keep = current is not None and not (replace and (current_source in FILE_SOURCES or current_source is None))
    if not clean and (keep or current not in others):
        return False
    primary, source = (current, current_source) if keep else clean[0] if clean else (None, None)
    known = [i for i, _ in clean]
    kept = [i for i in [*alternates(comic), *([current] if current else [])] if i in known or i not in others]
    return _set(comic, primary, source, known + kept)


def apply_indicia(comic: Comic, texts: list[str]) -> bool:
    """``apply`` for the page texts the collected-issues detection read. An ISBN from ComicInfo.xml or the file name stays
    the primary one; the indicia's own join it."""
    from .isbn_pages import own

    printed = own(texts, comic.number_value)
    return apply(comic, [(i, "indicia") for i in printed.isbns], replace=comic.isbn_source == "indicia",
                 others=printed.others)


def set_by_owner(comic: Comic, value: str | None, source: str = "manual") -> None:
    """The user's edit (validated by the caller): the old primary ISBN stays among the alternates."""
    old = comic.isbn
    _set(comic, value, source if value else None, ([old] if old and old != value else []) + alternates(comic),
         by_owner=True)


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

_XMP_OPEN, _XMP_CLOSE = b"<x:xmpmeta", b"</x:xmpmeta>"
_XMP_ISBN = re.compile(r"<[^<>]{0,200}isbn[^<>]{0,200}>\s{0,20}([^<]{10,40})<|"
                       r"isbn[\w:]{0,40}\s{0,10}=\s{0,10}\"([^\"]{10,40})\"|urn:isbn:([\dXx\-]{10,20})", re.IGNORECASE)
_XMP_WINDOW = 1024 * 1024


def _xmp_packets(data: bytes):
    pos = 0
    while (start := data.find(_XMP_OPEN, pos)) >= 0 and (end := data.find(_XMP_CLOSE, start)) >= 0:
        yield data[start:end]
        pos = end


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
    for packet in (*_xmp_packets(head), *_xmp_packets(tail)):
        text = packet.decode("utf-8", "ignore")
        for m in _XMP_ISBN.finditer(text):
            value = next(g for g in m.groups() if g)
            out += [isbn for isbn in [normalize_isbn(value), *find_all(value)] if isbn]
        out += find_all(text)
    return list(dict.fromkeys(out))


# the pages of a PDF read for its ISBNs: the copyright page is on one of the first ten, in art books near the end
PDF_FIRST, PDF_LAST = 10, 8


def pdf_pages(container) -> list[str]:
    """The text layer of the first ``PDF_FIRST`` and the last ``PDF_LAST`` pages of an open PDF (no OCR). A page that
    cannot be read counts as empty."""
    try:
        count = container.page_count()
    except Exception:  # noqa: BLE001 - PDFium errors, OSError: no text
        return []
    out: list[str] = []
    for i in (*range(min(PDF_FIRST, count)), *range(max(PDF_FIRST, count - PDF_LAST), count)):
        try:
            out.append(container.page_text(i) or "")
        except Exception:  # noqa: BLE001
            out.append("")
    return out


def pdf(path: Path):
    """(metadata ISBNs, the ISBNs its pages print: ``isbn_pages.Own``) of a PDF."""
    from .archive import ArchiveError, PdfContainer
    from .isbn_pages import Own

    try:
        with PdfContainer(path) as container:
            return pdf_in(container, path)
    except (ArchiveError, OSError, IndexError, ValueError):
        return _xmp_isbns(path), Own()


def pdf_in(container, path: Path):
    """``pdf`` on a PdfContainer already open (0.32: ``books.read_pdf`` reads it in the same open): the document info
    (Subject, Keywords, ...), without one there the XMP packet (raw bytes of the file's first and last MB: PDFium has no XMP
    reader), and the text layer of its first and last pages."""
    from .isbn_pages import own

    meta: list[str] = []
    try:
        for value in container.metadata().values():
            meta += find_all(value)
    except (OSError, ValueError):
        pass
    return list(dict.fromkeys(meta or _xmp_isbns(path))), own(pdf_pages(container))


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


def _known(ext: str, info, name_isbn: str | None) -> list[tuple[str, str]]:
    meta = list(getattr(info, "isbns", None) or [])
    if not meta and getattr(info, "isbn", None) and (one := normalize_isbn(info.isbn)):
        meta = [one]
    return [(i, EBOOK_META_SOURCE.get(ext) or "epub") for i in meta] + ([(name_isbn, "filename")] if name_isbn else [])


def _on_pages(ext: str, info, known: list[tuple[str, str]]) -> list[tuple[str, str]]:
    printed = getattr(info, "printed", None)
    if not printed or known and not printed.sure:
        return []
    return [(i, EBOOK_META_SOURCE.get(ext) or "epub") for i in (printed.ranked() if known else printed.isbns)]


def book_candidates(ext: str, info, name_isbn: str | None) -> list[tuple[str, str]]:
    """What an e-book says, best first: its metadata, its file name, then its pages (``BookInfo.printed``): beside a known ISBN
    only the ones of an imprint page, a print edition's first (a catalogue knows those far better)."""
    known = _known(ext, info, name_isbn)
    return known + _on_pages(ext, info, known)


def printed_others(info) -> frozenset[str]:
    """The ISBNs of other books an e-book's pages show (for ``apply``)."""
    printed = getattr(info, "printed", None)
    return printed.others if printed else frozenset()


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


def read_file(db, comic: Comic) -> tuple[list[tuple[str, str]], set[str]]:
    """The backfill's reading of one comic's file(s), read only, without any lock (Admin -> Updates, job
    ``isbn_read``): an e-book's metadata, name and pages (and those of its other formats: the metadata of every format goes
    before a page of any); a comic archive's ComicInfo.xml; a PDF's info, XMP and first/last pages; the page texts the
    collected-issues detection stored. Never OCR. Returns what ``apply`` takes: (the ISBNs found, those of other books)."""
    from sqlalchemy import select

    from .. import iostats
    from .archive import PdfContainer, open_container
    from .books import file_ext, file_stem, find_isbn, is_ebook, read_book
    from .comicinfo import parse_comicinfo
    from .isbn_pages import own

    found: list[tuple[str, str]] = []
    others: set[str] = set()
    path = Path(comic.path)
    if is_ebook(comic):
        files = [comic] + list(db.scalars(select(Comic).where(Comic.book_id == comic.id, Comic.file_role == "format",
                                                               Comic.missing.is_(False), Comic.trashed.is_(False))))
        read = []
        for f in files:
            iostats.record("archive_open")
            info, ext = read_book(Path(f.path)), file_ext(f.file_name)
            read.append((ext, info))
            found += _known(ext, info, find_isbn(file_stem(f.file_name)))
            others |= printed_others(info)
        found += [c for ext, info in read for c in _on_pages(ext, info, found)]
    elif comic.file_ext == ".pdf":
        iostats.record("archive_open")
        meta, pages = pdf(path)
        found += [(i, "pdf") for i in (*meta, *pages.isbns)]
        others |= pages.others
    else:
        iostats.record("archive_open")
        with open_container(path) as container:
            if not isinstance(container, PdfContainer):
                name = container.find_member_ci("ComicInfo.xml")
                raw = container.read(name) if name else None
                found += [(i, "comicinfo") for i in comicinfo(parse_comicinfo(raw) if raw else None)]
    pages = own(page_texts(comic), comic.number_value)
    return found + [(i, "indicia") for i in pages.isbns], others | pages.others
