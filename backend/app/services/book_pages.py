"""Pages of an e-book (an EPUB novel must not be shown as "19 pages").

What ``Comic.page_count`` holds depends on the file type (``kind_of``):

* ``pages``    - real pages: PDF, DJVU, comic archives. Shown and compared as pages, as before.
* ``chapters`` - EPUB / KEPUB: the number of spine documents. The reader and the reading position use it as the
                 chapter index, so it stays; it is never shown as pages.
* ``none``     - MOBI, AZW3, FB2, TXT, ...: always 1, it says nothing.

A reflowable e-book (``chapters`` and ``none``) has no pages of its own. Its pages are ESTIMATED from the length
of its text: ``Comic.text_chars`` / ``STANDARD_PAGE`` (1800 characters, the Polish "strona znormalizowana", the same
unit the reading statistics use). The text is counted when the scanner reads the file, in the same open:

* EPUB / KEPUB - the text of every spine document, extracted like the full-text index does (``fulltext.xhtml_text``);
* MOBI / AZW / AZW3 / PRC - the text records are decoded (PalmDOC, or stored) and their markup stripped. The length
  in the PalmDOC header is not used on its own: it counts markup and UTF-8 bytes, and the share of real text in
  it differs widely from book to book, so no single factor fits. Up to ``MOBI_SAMPLE`` records are decoded:
  a book with more gets the header's length scaled by the text share of records spread evenly over it. Huffman
  compressed (HUFF/CDIC) or DRM-protected text is not decoded: no estimate rather than a wrong one;
  the same open gives a sample for the language check and the text of the first and the last ``MOBI_ENDS`` records, where
  the imprint page is (``MobiText``);
* FB2 / FB2.ZIP - the text of the ``<body>`` elements.

``text_chars``: None = not counted yet (a row read before this existed: the ``book_pages`` job fills it), 0 =
counted, nothing usable. An EPUB with almost no text per spine document (a picture book: one image per "chapter")
gets no estimate either: its chapter count is shown, as chapters.

Calibration: one book in four formats (PDF, EPUB, MOBI, AZW3) gets estimates within a few percent of the PDF's real
page count.
"""

import html
import logging
import re
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .archive import ArchiveError, zip_read_capped

log = logging.getLogger(__name__)

PAGES, CHAPTERS, NONE = "pages", "chapters", "none"
CHAPTER_EXTS = (".epub", ".kepub")
NO_PAGE_EXTS = (".mobi", ".azw", ".azw3", ".prc", ".pdb", ".fb2", ".fb2.zip", ".txt", ".rtf", ".docx", ".odt",
                ".html", ".htm")
REFLOWABLE_EXTS = CHAPTER_EXTS + NO_PAGE_EXTS
# the types whose text this module can count (the others stay without an estimate)
COUNTED_EXTS = CHAPTER_EXTS + (".mobi", ".azw", ".azw3", ".prc", ".pdb", ".fb2", ".fb2.zip")
# an EPUB with less text than this per spine document is a picture book: no estimate
PICTURE_CHARS = 200
MOBI_SAMPLE = 128  # text records decoded at most (4096 bytes of text each)
MOBI_ENDS = 12  # text records read at the beginning and at the end for the imprint page
MOBI_RECORD_MAX = 1024 * 1024  # a text record larger than this is not one
MOBI_RECORD_TEXT = 64 * 1024  # bytes of text kept of one: a real one holds 4096
JOB = "book_pages"
STARTUP_KEY = "book_pages_text"


# --- what the stored numbers mean --------------------------------------------------------------------------------

def kind_of_ext(ext: str | None) -> str:
    ext = (ext or "").lower()
    return CHAPTERS if ext in CHAPTER_EXTS else NONE if ext in NO_PAGE_EXTS else PAGES


def kind_of(comic) -> str:
    """What ``comic.page_count`` counts: "pages", "chapters" (EPUB) or "none" (nothing: MOBI, FB2, an attachment)."""
    if getattr(comic, "format", None) == "attachment":
        return NONE
    return kind_of_ext(comic.file_ext)


def is_reflowable(comic) -> bool:
    return (comic.file_ext or "").lower() in REFLOWABLE_EXTS


def pages_of_chars(chars: int | None) -> int | None:
    from .fulltext import STANDARD_PAGE

    return max(1, round(chars / STANDARD_PAGE)) if chars and chars > 0 else None


def estimated_pages(comic) -> int | None:
    """The estimated pages of a reflowable e-book; None for real pages, an unknown text length or a picture book."""
    kind = kind_of_ext(comic.file_ext)
    chars = getattr(comic, "text_chars", None)
    if kind == PAGES or not chars or chars <= 0:
        return None
    if kind == CHAPTERS and chars < PICTURE_CHARS * max(comic.page_count or 0, 1):
        return None
    return pages_of_chars(chars)


def facts(comic) -> dict:
    """What a payload carries next to ``page_count``: ``pages_kind`` and ``est_pages`` (None when unknown)."""
    return {"pages_kind": kind_of(comic), "est_pages": estimated_pages(comic)}


def comparable_pages(comic) -> tuple[str, int] | None:
    """(unit, count) for comparing two files: ("pages", real pages) or ("text", estimated pages); None when the
    file has no count that means anything (an e-book without an estimate). Only equal units compare."""
    kind = kind_of(comic)
    if kind == PAGES:
        return (PAGES, comic.page_count) if comic.page_count else None
    est = estimated_pages(comic)
    return ("text", est) if est else None


def sort_expr():
    """SQL: the number a list sorts "by pages" with: an e-book's estimate (0 when unknown), else its pages."""
    from sqlalchemy import case, func

    from ..models import Comic
    from .fulltext import STANDARD_PAGE

    return case((func.lower(Comic.file_ext).in_(REFLOWABLE_EXTS), func.coalesce(Comic.text_chars, 0) / STANDARD_PAGE),
                else_=func.coalesce(Comic.page_count, 0))


# --- counting the text -------------------------------------------------------------------------------------------

LANGUAGE_SAMPLE = 60_000  # 0.79: characters of body text kept for the language check (``language.from_book_text``)


_ISBN_HINT = re.compile(r"[il1|]sbn|97[89]", re.IGNORECASE)


def epub_chars(zf: zipfile.ZipFile, spine: list[str], sample: list[str] | None = None,
               imprint: list[str] | None = None) -> int:
    """Characters of text in the spine documents of an EPUB already open (``books.read_epub``: the same open).
    0 when the content is encrypted (DRM) or cannot be read. ``sample`` (0.79): gets up to ``LANGUAGE_SAMPLE``
    characters of the body text for the language check, past the first two documents of a longer book (title and
    copyright pages are often in another language) while the rest is long enough for a verdict, from text already
    decoded here (no extra read). ``imprint``: gets the text of the documents that may name an ISBN, wherever they stand
    in the book (``isbn_pages.own`` judges them)."""
    from .fulltext import MAX_CHARS, MAX_MEMBER, xhtml_text
    from .language import BOOK_MIN_WORDS, book_words

    try:
        if "META-INF/encryption.xml" in zf.namelist():
            protected = zip_read_capped(zf, "META-INF/encryption.xml").decode("utf-8", "replace")
            if any(Path(name).name in protected for name in spine):
                return 0  # the text itself is encrypted (fonts alone are not: they are no spine documents)
        total = 0
        docs = list(dict.fromkeys(spine))
        skip = 2 if len(docs) > 4 else 0
        kept = 0
        front: list[str] = []
        try:
            for index, name in enumerate(docs):
                try:
                    info = zf.getinfo(name)
                except KeyError:
                    continue
                if info.file_size > MAX_MEMBER:
                    continue
                text = xhtml_text(zf.read(info))[0]
                total += len(text)
                if imprint is not None and _ISBN_HINT.search(text):
                    imprint.append(text)
                if sample is not None and index < skip:
                    front.append(text[:LANGUAGE_SAMPLE])
                elif sample is not None and kept < LANGUAGE_SAMPLE:
                    sample.append(text[:LANGUAGE_SAMPLE - kept])
                    kept += len(sample[-1])
                if total >= MAX_CHARS:
                    return MAX_CHARS
            return total
        finally:
            # a magazine of short documents (de/en/pl declared) must not be read as German: the body past
            # the first two documents too short for a verdict (``language.BOOK_MIN_WORDS``): they count after all
            if sample is not None and front and len(book_words(" ".join(sample))) < BOOK_MIN_WORDS:
                sample[:0] = front
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError, NotImplementedError, ArchiveError):
        return 0


def _palmdoc(data: bytes) -> bytes:
    """PalmDOC (LZ77) decompression of one text record."""
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        c = data[i]
        i += 1
        if c == 0 or 9 <= c <= 0x7F:
            out.append(c)
        elif c <= 8:
            out += data[i:i + c]
            i += c
        elif c >= 0xC0:
            out.append(32)
            out.append(c ^ 0x80)
        else:
            if i >= n:
                break
            c = (c << 8) | data[i]
            i += 1
            distance, length = (c >> 3) & 0x7FF, (c & 7) + 3
            if distance == 0 or distance > len(out):
                break  # a broken record: what was decoded so far
            for _ in range(length):
                out.append(out[-distance])
    return bytes(out)


def _trailing_size(data: bytes) -> int:
    """The size of a record's trailing entry: a variable-width integer read backwards from its end."""
    size, shift, pos = 0, 0, len(data) - 1
    while pos >= 0:
        v = data[pos]
        size |= (v & 0x7F) << shift
        shift += 7
        pos -= 1
        if v & 0x80 or shift >= 28:
            break
    return size


def _trim(data: bytes, flags: int) -> bytes:
    """A text record without its trailing entries (the MOBI header's "extra data flags")."""
    for bit in range(15, 0, -1):
        if flags & (1 << bit) and data:
            size = _trailing_size(data)
            if 0 < size <= len(data):
                data = data[:-size]
    if flags & 1 and data:
        data = data[:-((data[-1] & 3) + 1)]  # the bytes of a character cut by the record boundary
    return data


@dataclass
class MobiText:
    """What the text records of a MOBI say: ``chars``, the length of its text (0: cannot be decoded), ``sample``, up to
    ``LANGUAGE_SAMPLE`` characters of the body for the language check, ``ends``, the text of its first and of its last
    records."""

    chars: int = 0
    sample: str = ""
    ends: list[str] = field(default_factory=list)


def _markup_text(raw: bytes, codec: str) -> str:
    from .fulltext import xhtml_text

    if codec != "utf-8":
        raw = raw.decode(codec, "replace").encode("utf-8")
    return xhtml_text(raw)[0]


def mobi_text(record, rec0: bytes, count: int) -> MobiText:
    """The text of a MOBI / AZW3 (``books.read_mobi``: the same open). ``record(i)`` reads PalmDB record ``i``, ``rec0`` is
    record 0, ``count`` the number of records. At most ``MOBI_SAMPLE`` records spread over the book and the ``MOBI_ENDS``
    first and last ones are read, whatever the header claims."""
    if len(rec0) < 16:
        return MobiText()
    compression, _unused, text_length, records, _size, encryption = struct.unpack(">HHIHHH", rec0[:14])
    if encryption or compression not in (1, 2) or not text_length or not records or records >= count:
        return MobiText()  # DRM, Huffman (HUFF/CDIC) or a header that makes no sense
    codec, flags = "utf-8", 0
    if rec0[16:20] == b"MOBI" and len(rec0) >= 40:
        header_len = struct.unpack(">I", rec0[20:24])[0]
        if struct.unpack(">I", rec0[28:32])[0] == 1252:
            codec = "cp1252"
        if header_len >= 0xE4 and struct.unpack(">I", rec0[36:40])[0] >= 5 and len(rec0) >= 0xF4:
            flags = struct.unpack(">H", rec0[0xF2:0xF4])[0]
    if records <= MOBI_SAMPLE:
        picked = list(range(1, records + 1))
    else:
        picked = sorted({1 + round(i * (records - 1) / (MOBI_SAMPLE - 1)) for i in range(MOBI_SAMPLE)})
    head = range(1, min(records, MOBI_ENDS) + 1)
    tail = range(max(head.stop, records - MOBI_ENDS + 1), records + 1)
    decoded: dict[int, bytes] = {}
    for index in sorted({*picked, *head, *tail}):
        data = record(index)
        if not data or len(data) > MOBI_RECORD_MAX:
            continue
        data = _trim(data, flags)
        decoded[index] = (_palmdoc(data) if compression == 2 else data)[:MOBI_RECORD_TEXT]
    parts = [decoded[i] for i in picked if decoded.get(i)]
    raw_bytes = sum(len(p) for p in parts)
    if not raw_bytes:
        return MobiText()
    ends = [_markup_text(b"".join(decoded.get(i, b"") for i in part), codec) for part in (head, tail) if part]
    if len(picked) == records:
        text = _markup_text(b"".join(parts), codec)
        # past the title and copyright pages of a longer book, as in an EPUB
        front = MOBI_ENDS * 1000 if len(text) > 2 * LANGUAGE_SAMPLE else 0
        return MobiText(len(text), text[front:front + LANGUAGE_SAMPLE], ends)
    # a long book: the header's length (markup and bytes) scaled by the share of text in the sampled records
    texts = [_markup_text(p, codec) for p in parts]
    share = LANGUAGE_SAMPLE // len(texts)
    return MobiText(round(text_length * sum(map(len, texts)) / raw_bytes), " ".join(t[:share] for t in texts), ends)


class TextLength:
    """The length of a text that comes in pieces (``.chars``): runs of white space count as one character, none at the
    ends; a new element (``split``) parts two words."""

    def __init__(self) -> None:
        self.chars = 0
        self.node: list[str] = []
        self.held = 0
        self.open = False  # the last word may go on

    def add(self, text: str) -> None:
        self.node.append(text)
        self.held += len(text)
        if self.held > 65_536:
            self._take()

    def split(self) -> None:
        self._take()
        self.open = False

    def _take(self) -> None:
        if not self.held:
            return
        text = html.unescape("".join(self.node))
        self.node, self.held = [], 0
        words = text.split()
        if words:
            joined = self.open and not text[0].isspace()
            self.chars += sum(map(len, words)) + len(words) - (joined or not self.chars)
        self.open = bool(text) and not text[-1].isspace()


def count(path: Path | str, ext: str | None = None) -> int | None:
    """The text length of an e-book file, for a row read before the scanner counted it. Opens the file once and
    reads what the scanner reads (``books.read_book``). None: a type this module does not count."""
    from .books import file_ext, read_book

    ext = (ext or file_ext(path)).lower()
    if ext not in COUNTED_EXTS:
        return None
    return read_book(Path(path)).text_chars or 0


# --- rows read before the text was counted -----------------------------------------------------------------------

def pending_ids(db) -> list[int]:
    """E-books whose text was never counted: live files (not missing, not in the trash), the Dump included."""
    from sqlalchemy import func, select

    from ..models import Comic

    return list(db.scalars(select(Comic.id).where(
        Comic.text_chars.is_(None), Comic.missing.is_(False), Comic.trashed.is_(False),
        func.lower(Comic.file_ext).in_(COUNTED_EXTS)).order_by(Comic.id)))


def queue_once() -> int | None:
    """Once after the update: the ``book_pages`` job for the e-books read by older versions. Later files are
    counted by the scanner."""
    from .. import jobs, settings_store
    from ..db import session_scope

    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        if STARTUP_KEY in done:
            return None
        settings_store.set_setting(db, "_startup_passes_done", done + [STARTUP_KEY])
        ids = pending_ids(db)
    if not ids:
        return None
    log.info("%d e-books get their text length counted (estimated pages)", len(ids))
    return jobs.enqueue(JOB, {"comic_ids": ids})


def run(ctx, params: dict) -> str:
    """The ``book_pages`` job: one file at a time, read only (no lock: nothing is changed), nothing open in the
    database while a file is read; a missing or unreadable file is skipped (failed item) and stays uncounted until
    the scanner reads it again. Steps aside for urgent jobs between two files."""
    from sqlalchemy.exc import OperationalError

    from .. import iostats
    from ..db import session_scope
    from ..jobs import rest_only, tally, write_retrying, yield_point
    from ..models import Comic

    counted = empty = 0
    with session_scope() as db:
        ids = rest_only(params, params.get("comic_ids") or pending_ids(db))
        ctx.update(total=len(ids))
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"counted": counted, "empty": empty})
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing or comic.trashed or comic.text_chars is not None \
                    or (comic.file_ext or "").lower() not in COUNTED_EXTS:
                continue
            ctx.update(progress=i, message=comic.file_name)
            path, ext, before = comic.path, comic.file_ext, (comic.file_size, comic.file_mtime)
            db.commit()  # nothing open while the file is read
            iostats.record("archive_open")
            try:
                chars = count(path, ext)
            except Exception as exc:  # noqa: BLE001 - one unreadable file stops nothing
                ctx.fail_item(comic_id, str(exc)[:300])
                continue
            db.refresh(comic)
            if (comic.file_size, comic.file_mtime) != before or comic.missing or comic.trashed:
                continue  # the file changed meanwhile: the scanner counts the new one

            def write(comic=comic, chars=chars) -> None:
                comic.text_chars = chars or 0

            try:
                write_retrying(db, write)
            except OperationalError as exc:
                ctx.fail_item(comic_id, str(exc))
                continue
            if chars:
                counted += 1
            else:
                empty += 1
        ctx.update(progress=len(ids))
    n = tally(ctx, counted=counted, empty=empty)
    return f"Counted the text of {n['counted']} e-book(s), {n['empty']} without countable text"
