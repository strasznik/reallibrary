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
from collections.abc import Iterable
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


def find_comics(db: Session, documents: Iterable[str]) -> dict[str, Comic]:
    """The library files a sync client's document ids mean (those the library has). Hashes not known yet are taken
    now (12 reads of 1 KB per e-book, once; the scanner stores them for new files).

    Call it before the first write of a transaction: a document the library does not have costs a look at the name
    of every e-book, and nobody else could save anything meanwhile."""
    wanted = {d for d in ((document or "").strip().lower() for document in documents) if d}
    found: dict[str, int] = {}
    if not wanted:
        return {}

    def look(rows) -> None:
        for hashed, comic_id in rows:
            if hashed in wanted:
                found.setdefault(hashed, comic_id)

    # 0.45: candidates only (a trashed copy with the same bytes is not the book), the oldest row first
    candidates = _candidates(db).order_by(Comic.id)
    look(db.execute(candidates.with_only_columns(Comic.ko_hash, Comic.id).where(Comic.ko_hash.in_(wanted))))
    if len(found) < len(wanted):
        fresh = list(db.scalars(candidates.where(Comic.ko_hash.is_(None))))
        for comic in fresh:
            comic.ko_hash = partial_md5(comic.path)
        look((comic.ko_hash, comic.id) for comic in fresh)
        db.flush()
    if len(found) < len(wanted):  # "Filename" matching on the device: names only, not whole rows
        names = db.execute(candidates.with_only_columns(Comic.id, Comic.file_name, Comic.original_name)).all()
        look((name_md5(name), comic_id) for comic_id, name, _ in names)
        # a file the app renamed (Tidy up folders names book files after the book) is still found by the
        # name it arrived with, which a device that downloaded it earlier keeps
        look((name_md5(Path(original).name), comic_id) for comic_id, _, original in names if original is not None)
    return {document: db.get(Comic, comic_id) for document, comic_id in found.items()}


def find_comic(db: Session, document: str) -> Comic | None:
    """The library file a sync client means (``find_comics`` for one document)."""
    return next(iter(find_comics(db, [document]).values()), None)
