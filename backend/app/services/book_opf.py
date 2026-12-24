"""``metadata.opf`` beside a book: the catalogue record Calibre and other library managers write into each book's folder
(title, authors, cycle and volume, ISBN, publisher, date, language), the best source there is for a PDF or MOBI.

Read once with the book itself, when the scan reads a new or changed book file (``scanner._read_book``): one small file,
no folder listing, never on its own. Its values go before the ones embedded in the file; the app's own sidecar and the
user's locks go before both. A folder may hold several books, so the record counts only when it is this book's: its
title is the one of the file's name or of its metadata."""

from __future__ import annotations

import logging
from pathlib import Path
from xml.etree import ElementTree as ET

from .. import iostats
from . import book_xml
from .books import BookInfo, _epub_metadata, clean_info, file_stem, fold_words

log = logging.getLogger(__name__)

FILE = "metadata.opf"
MAX_BYTES = 1024 * 1024


def _read(path: Path) -> BookInfo | None:
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError:
        return None  # no such file, the usual case
    iostats.record("file_read", read=len(data))
    if len(data) > MAX_BYTES or b"<!ENTITY" in data:
        return None
    try:
        meta = book_xml.parse(data).find("{*}metadata")
    except ET.ParseError:
        log.info("Unreadable %s in %s", FILE, path.parent.name)
        return None
    if meta is None:
        return None
    info = BookInfo(source="opf")
    _epub_metadata(meta, info)
    return clean_info(info)


def _same_book(title: str, info: BookInfo, stem: str) -> bool:
    """The record's title is the title inside the book, or its first words are in the file name (a library manager cuts
    long names)."""
    wanted, inside, name = fold_words(title), fold_words(info.title or ""), f" {fold_words(stem)} "
    if not wanted:
        return False
    return wanted == inside or f" {wanted} " in name or (len(wanted) > 30 and f" {wanted[:30]}" in name)


def with_record(info: BookInfo, path: Path) -> BookInfo:
    """``info`` (what the file says about itself) with the values of the ``metadata.opf`` beside it, when that is this
    book's; ``source`` is "opf" then."""
    record = _read(path.parent / FILE)
    if record is None or not record.title or not _same_book(record.title, info, file_stem(path.name)):
        return info
    for name in ("title", "authors", "publisher", "year", "original_year", "language", "languages", "description"):
        setattr(info, name, getattr(record, name) or getattr(info, name))
    if record.series:
        info.series, info.series_index = record.series, record.series_index
    if record.isbns:
        info.isbn, info.isbns = record.isbns[0], [*record.isbns, *(i for i in info.isbns if i not in record.isbns)]
    info.source = "opf"
    return info
