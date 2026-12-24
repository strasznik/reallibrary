"""``metadata.opf`` beside a book: the catalogue record Calibre and other library managers write into each book's folder
(title, authors, cycle and volume, ISBN, publisher, date, language), the best source there is for a PDF or MOBI.

Read once with the book itself, when the scan reads a new or changed book file (``scanner._read_book``): one small file,
no folder listing, never on its own. Its values go before the ones embedded in the file; the app's own sidecar and the
user's locks go before both. A folder may hold several books, so the record counts only when it is this book's: its
title is the one of the file's name or of its metadata.

The record and the ``cover.jpg`` beside it go along when their book moves to another folder (Tidy up folders, the accept
from the Dump: ``follow``), but only from a folder of that one book, when nothing else is left in it, into a folder that
is only this book's too. Else they stay where they are: never over a file, never deleted."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from pathlib import Path
from xml.etree import ElementTree as ET

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..models import Comic
from . import book_xml
from .books import BookInfo, _epub_metadata, clean_info, file_stem, fold_words

log = logging.getLogger(__name__)

FILE = "metadata.opf"
FILES = (FILE, "cover.jpg")  # what goes along with its book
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


def beside(folder: Path, leaving: Iterable[str] = ()) -> tuple[list[str], bool]:
    """Which of ``FILES`` lie in ``folder``, and whether nothing else is left there once the entries named in
    ``leaving`` are gone (macOS and Windows junk does not count). One listing."""
    from .folders import is_junk_file

    try:
        entries = [entry.name for entry in os.scandir(folder)]
    except OSError:
        return [], False
    known = {*FILES, *leaving}
    return ([name for name in FILES if name in entries],
            all(name in known or is_junk_file(folder / name) for name in entries))


def follow(folder: Path, target: Path, comic_id: int) -> list[str]:
    """Moves the record and the cover of a book that has left ``folder`` to its new one, when nothing else is left there
    and the new folder has neither of them. The names that moved; never fails the book's move."""
    from . import safe_move

    # a new folder inside the old one ("Author" -> "Author/Title") is no other file in it
    inside = target.relative_to(folder).parts[:1] if folder in target.parents else ()
    found, alone = beside(folder, inside)
    if folder == target or not alone or any(os.path.lexists(target / name) for name in found):
        return []
    moved = []
    for name in found:
        try:
            safe_move.move_file(folder / name, target / name, unique=False)
        except OSError as exc:
            log.warning("%s stays in %s: %s", name, folder, exc)
            continue
        iostats.record("file_move")
        audit.record("moved with its book", comic_id, name, folder / name, target / name)
        moved.append(name)
    return moved


def follow_accepted(db: Session, comic: Comic, folder: Path, old_name: str) -> list[str]:
    """``follow`` for a book accepted from the Dump folder ``folder`` (its name there: ``old_name``). Other books may have
    lain in that folder, so the record has to be this book's; the new folder must hold no other book."""
    record = _read(folder / FILE)
    if record is None or not record.title or not _same_book(record.title, BookInfo(title=comic.title), file_stem(old_name)):
        return []
    target, book_id = Path(comic.path).parent, comic.book_id or comic.id
    others = db.scalars(select(Comic.path).where(
        Comic.path > f"{target}/", Comic.path < f"{target}0",  # what lies below the folder ("0" comes after "/")
        Comic.missing.is_(False), Comic.trashed.is_(False), func.coalesce(Comic.book_id, Comic.id) != book_id))
    if any(Path(path).parent == target for path in others):
        return []
    return follow(folder, target, comic.id)
