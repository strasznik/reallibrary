"""``metadata.opf`` beside a book: the catalogue record Calibre and other library managers write into each book's folder
(title, authors, cycle and volume, ISBN, publisher, date, language), the best source there is for a PDF or MOBI.

Read once with the book itself, when the scan reads a new or changed book file (``scanner._read_book``): one small file,
no folder listing, never on its own. Its values go before the ones embedded in the file; the app's own sidecar and the
user's locks go before both. A folder may hold several books, a cycle's folder all of its volumes, so the record counts
only when it is this book's (``_same_book``): its title is the one of the file's name or of its metadata, and a record
that is called like its cycle or folder ("Valdor", volume 1 of "Valdor") is not the one of every "Valdor 02 - ...".

The record and the ``cover.jpg`` beside it go along when their book moves to another folder (Tidy up folders, the accept
from the Dump: ``follow``), but only from a folder of that one book, when nothing else is left in it, into a folder that
is only this book's too. Else they stay where they are: never over a file, never deleted."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable
from pathlib import Path
from xml.etree import ElementTree as ET

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..models import Comic
from . import book_xml
from .book_readings import Seen, cut_known_cycle, junk_title, part_cycle
from .books import (BookInfo, _epub_metadata, _index, clean_info, file_stem, fold_words, parse_book_filename, people,
                    slug_like)

log = logging.getLogger(__name__)

FILE = "metadata.opf"
FILES = (FILE, "cover.jpg")  # what goes along with its book
MAX_BYTES = 1024 * 1024
CUT = 30  # as many letters of a name cut short are enough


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


def _same_book(record: BookInfo, info: BookInfo, folder: Path, stem: str) -> bool:
    """The record is the one of the file ``stem`` in ``folder``: its title is the title the file has inside (``info``), or
    the one its name says without author and volume, or its first words are in the name (a library manager cuts long
    names). A name that says another volume of the record's cycle is another book, and so is another title inside. When
    the record is titled like its cycle (or the folder, when it knows no cycle), every volume there may have these words
    in its name: they alone say nothing then."""
    number = _index(record.series_index)
    if not (wanted := fold_words(cut_known_cycle(record.title or "", record.series, number))):
        return False
    line = fold_words(record.series or folder.name)
    named = parse_book_filename(stem, seen=Seen(tuple(people(record.authors))))
    title = fold_words(cut_known_cycle(named["title"], record.series, number))
    cycle, volume = line, named.get("volume")  # "02 - Title"
    if not volume and wanted == line == fold_words(info.series or ""):
        volume = info.series_index
    said = [part[:2] for part in map(part_cycle, re.split(r"\s[-–—]\s", stem.replace("_", " "))) if part]
    for name, count in (*said, (named["series"] or "", named["number"])):
        if count and fold_words(name) in (wanted, line):  # "Valdor 02 - Title", "Valdor 1 - Jane Roe"
            cycle, volume = fold_words(name), count
            break
    if cycle == wanted:
        line, number = wanted, number or "1"
        title = wanted if (tail := part_cycle(named["title"])) and fold_words(tail[0]) == wanted else title
    if number and volume and _index(volume) != number:
        return False
    inside = info.title if not junk_title(info.title, stem) and not slug_like(info.title, stem) else None
    inside = fold_words(cut_known_cycle(inside or "", record.series, number))
    if inside == wanted or not named.get("unsure") and (title == wanted or len(title) >= CUT and wanted.startswith(title)):
        return True
    if wanted == line or inside:
        return False
    name = f" {fold_words(stem)} "
    return f" {wanted} " in name or len(wanted) > CUT and f" {wanted[:CUT]}" in name


def with_record(info: BookInfo, path: Path) -> BookInfo:
    """``info`` (what the file says about itself) with the values of the ``metadata.opf`` beside it, when that is this
    book's; ``source`` is "opf" then."""
    record = _read(path.parent / FILE)
    if record is None or not _same_book(record, info, path.parent, file_stem(path.name)):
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
    record, stem = _read(folder / FILE), file_stem(old_name)
    if record is None or not any(_same_book(record, BookInfo(title=t), folder, stem) for t in (None, comic.title)):
        return []
    target, book_id = Path(comic.path).parent, comic.book_id or comic.id
    others = db.scalars(select(Comic.path).where(
        Comic.path > f"{target}/", Comic.path < f"{target}0",  # what lies below the folder ("0" comes after "/")
        Comic.missing.is_(False), Comic.trashed.is_(False), func.coalesce(Comic.book_id, Comic.id) != book_id))
    if any(Path(path).parent == target for path in others):
        return []
    return follow(folder, target, comic.id)
