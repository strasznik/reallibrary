"""KOReader sync for e-paper readers (e.g. CrossPoint firmware on an Xteink X4, KOReader): RealLibrary answers the KOSync API
(api/kosync.py), so reading on the device and in the browser follow each other.

A sync client names a book by a document id, chosen on the device ("Document matching"):
- Binary: KOReader's partial MD5 of the file, 1 KB at offsets 0, 1 KB, 4 KB, 16 KB ... 1 GB (``partial_md5``);
  an OPDS download is the same bytes as the library file, so this always matches;
- Filename: the MD5 of the file name on the device (matches when the device keeps the library's file name).
Progress travels as a percentage (0..1) plus the device's own position (an XPath), which goes back to devices as
it is; the browser's reader uses the percentage.
"""

import hashlib
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, Comic, Library

log = logging.getLogger(__name__)

CHUNK = 1024
SYNC_EXTS = (".epub", ".txt", ".pdf", ".fb2", ".mobi", ".azw3", ".cbz")  # what a sync client may have opened


def partial_md5(path: str | Path) -> str | None:
    """KOReader's document id ("binary" matching): MD5 over 1 KB chunks at 0 and 1024 << 2i for i in 0..10."""
    md5 = hashlib.md5()
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, 2)
            for i in range(-1, 11):
                offset = 0 if i < 0 else CHUNK << (2 * i)
                if offset >= size:
                    continue
                fh.seek(offset)
                md5.update(fh.read(CHUNK))
    except OSError:
        return None
    return md5.hexdigest()


def name_md5(file_name: str) -> str:
    return hashlib.md5(file_name.encode()).hexdigest()


def _candidates(db: Session):
    books = select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False))
    books = books.where(Library.enabled.is_not(False))  # 0.45: a switched-off library syncs nothing
    return select(Comic).where(Comic.missing.is_(False), Comic.trashed.is_(False), Comic.file_ext.in_(SYNC_EXTS),
                               Comic.library_id.in_(books))


def usable(db: Session, comic_id: int | None) -> Comic | None:
    """0.45: the comic a stored sync record names, only while it is still a sync candidate (not trashed, missing,
    moved out of an e-book library or switched off)."""
    if not comic_id:
        return None
    return db.scalar(_candidates(db).where(Comic.id == comic_id))


def find_comic(db: Session, document: str) -> Comic | None:
    """The library file a sync client means. Hashes not known yet are taken now (12 reads of 1 KB per e-book,
    once; the scanner stores them for new files)."""
    document = (document or "").strip().lower()
    if not document:
        return None
    # 0.45: candidates only (a trashed copy with the same bytes is not the book), the oldest row first
    hit = db.scalar(_candidates(db).where(Comic.ko_hash == document).order_by(Comic.id).limit(1))
    if hit is not None:
        return hit
    found = None
    for comic in db.scalars(_candidates(db).where(Comic.ko_hash.is_(None)).order_by(Comic.id)):
        comic.ko_hash = partial_md5(comic.path)
        if comic.ko_hash == document and found is None:
            found = comic
    db.flush()
    if found is not None:
        return found
    for comic in db.scalars(_candidates(db).order_by(Comic.id)):  # "Filename" matching on the device
        if name_md5(comic.file_name) == document:
            return comic
    # a file the app renamed (Tidy up folders names book files after the book) is still found by the
    # name it arrived with, which a device that downloaded it earlier keeps
    for comic in db.scalars(_candidates(db).where(Comic.original_name.is_not(None)).order_by(Comic.id)):
        if name_md5(Path(comic.original_name).name) == document:
            return comic
    return None
