"""KOReader sync for e-paper readers (e.g. CrossPoint firmware on an Xteink X4, KOReader): RealLibrary answers the KOSync API
(api/kosync.py), so reading on the device and in the browser follow each other.

A sync client names a book by a document id, chosen on the device ("Document matching"):
- Binary: KOReader's partial MD5 of the file, 1 KB at offsets 0, 1 KB, 4 KB, 16 KB ... 1 GB (``partial_md5``);
  an OPDS download is the same bytes as the library file, so this always matches;
- Filename: the MD5 of the file name on the device (matches when the device keeps the library's file name).
Progress travels as a percentage (0..1) plus the device's own position (an XPath), which goes back to devices as
it is; the browser's reader uses the percentage.

``Comic.ko_hash`` is the binary id: read by the scanner with a new or changed file, whose other parts it reads anyway
(``id_for``). The e-books that were there before get theirs from the job ``reader_ids`` (``run``), queued once when a
device signs in (``queue_if_due``); a request reads a few files at most. A file that was edited or replaced has another
id than the copy on the device: the book that document meant before still counts (``find_comics``).
"""

import hashlib
import logging
import time
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .. import iostats
from ..models import KIND_BOOK, Comic, KoSyncProgress, Library, SyncDocument
from .db_statistics import of_libraries

log = logging.getLogger(__name__)

CHUNK = 1024
SYNC_EXTS = (".epub", ".txt", ".pdf", ".fb2", ".mobi", ".azw3", ".cbz")  # what a sync client may have opened
AT_ONCE = 20  # e-books without an id a request reads, the newest first: a device waits for its answer
PORTION = 50  # e-books the job reads between two short writes
UNREAD_REST = 3600  # seconds a request leaves an e-book alone that it could not read (a broken disk, no access)
LOOK_EVERY = 24 * 3600  # seconds between two looks for e-books without an id (one that cannot be read never gets one)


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


def file_id(path: str | Path) -> str | None:
    """``partial_md5`` of a library file."""
    iostats.record("quick_hash", read=12 * CHUNK)
    return partial_md5(path)


def id_for(library: Library, path: Path) -> str | None:
    """The id of a file the scanner is reading, when a device may ask for it: an e-book of a Books library or one in the
    Dump, which may go there (there a CBZ is a comic nearly always)."""
    ext = path.suffix.lower()
    if ext not in SYNC_EXTS or (ext == ".cbz" if library.is_dump else library.kind != KIND_BOOK):
        return None
    return file_id(path)


def name_md5(file_name: str) -> str:
    return hashlib.md5(file_name.encode()).hexdigest()


def _candidates(db: Session):
    books = select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False))
    books = books.where(Library.enabled.is_not(False))  # 0.45: a switched-off library syncs nothing
    return select(Comic).where(Comic.missing.is_(False), Comic.trashed.is_(False), Comic.file_ext.in_(SYNC_EXTS),
                               of_libraries(db, books))


def usable(db: Session, comic_id: int | None) -> Comic | None:
    """0.45: the comic a stored sync record names, only while it is still a sync candidate (not trashed, missing,
    moved out of an e-book library or switched off)."""
    if not comic_id:
        return None
    return db.scalar(_candidates(db).where(Comic.id == comic_id))


def _meant_before(db: Session, user_id: int, documents: set[str]) -> dict[str, int]:
    """The books these documents of the user were matched to: while they are there, else the file that stands for them
    now (``Comic.book_id``)."""
    named: dict[str, int] = {}
    for model in (SyncDocument, KoSyncProgress):  # the later one, the newest progress, decides
        named.update(db.execute(select(model.document, model.comic_id).where(
            model.user_id == user_id, model.document.in_(documents), model.comic_id.is_not(None))).all())
    found: dict[str, int] = {}
    for document, comic_id in named.items():
        comic = usable(db, comic_id)
        if comic is None and (gone := db.get(Comic, comic_id)) is not None:
            comic = usable(db, gone.book_id)
        if comic is not None:
            found[document] = comic.id
    return found


_unread: dict[str, float] = {}  # path of an e-book no request could read -> when it may be tried again


def _read_fresh(db: Session) -> list[Comic]:
    """Gives some e-books without an id theirs (``AT_ONCE``, the newest first). One that cannot be read never gets one:
    it rests, or every question about an unknown document would open the same files again."""
    now = time.monotonic()
    for path in [path for path, until in list(_unread.items()) if until <= now]:
        _unread.pop(path, None)
    fresh = db.scalars(_waiting(db).where(Comic.path.not_in(list(_unread))).order_by(Comic.id.desc()).limit(AT_ONCE)).all()
    for comic in fresh:
        comic.ko_hash = file_id(comic.path)
        if comic.ko_hash is None:
            _unread[comic.path] = now + UNREAD_REST
    db.flush()
    return [comic for comic in reversed(fresh) if comic.ko_hash]


def find_comics(db: Session, documents: Iterable[str], user_id: int | None = None) -> dict[str, Comic]:
    """The library files a sync client's document ids mean (those the library has): the file with that id; else the book
    the same document of the user (``user_id``) meant before, whose file was edited or replaced since; else the file of
    that name. A few files whose id is not known yet are read now (``AT_ONCE``).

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
    if user_id is not None and len(found) < len(wanted):
        look(_meant_before(db, user_id, wanted - set(found)).items())
    if len(found) < len(wanted):
        look((comic.ko_hash, comic.id) for comic in _read_fresh(db))
    if len(found) < len(wanted):  # "Filename" matching on the device: names only, not whole rows
        names = db.execute(candidates.with_only_columns(Comic.id, Comic.file_name, Comic.original_name)).all()
        look((name_md5(name), comic_id) for comic_id, name, _ in names)
        # a file the app renamed (Tidy up folders names book files after the book) is still found by the
        # name it arrived with, which a device that downloaded it earlier keeps
        look((name_md5(Path(original).name), comic_id) for comic_id, _, original in names if original is not None)
    return {document: db.get(Comic, comic_id) for document, comic_id in found.items()}


def find_comic(db: Session, document: str, user_id: int | None = None) -> Comic | None:
    """The library file a sync client means (``find_comics`` for one document)."""
    return next(iter(find_comics(db, [document], user_id).values()), None)


# --- the e-books that were there before their ids were kept -----------------------------------------------------------

_looked: float | None = None


def _waiting(db: Session):
    return _candidates(db).where(Comic.ko_hash.is_(None))


def queue_if_due(db: Session) -> int | None:
    """A device signed in: queues ``reader_ids`` when e-books have no id yet (at most once a day). Nothing of the
    caller's may be waiting to be written."""
    global _looked
    if _looked is not None and time.monotonic() - _looked < LOOK_EVERY:
        return None
    _looked = time.monotonic()
    if db.scalar(_waiting(db).with_only_columns(func.count(Comic.id))) <= AT_ONCE:
        return None  # a request does it
    from .. import jobs

    return jobs.enqueue("reader_ids")


def run(ctx, params: dict) -> str:
    """The ``reader_ids`` job: 12 small reads per e-book, folder by folder, each file once. The database is written in
    portions, never while a file is read; what a device sent for a book found now goes to that book."""
    from .. import jobs
    from ..db import session_scope
    from .crosspoint import link_found

    with session_scope() as db:
        paths = dict(db.execute(_waiting(db).with_only_columns(Comic.id, Comic.path).order_by(Comic.path)).all())
    ids = jobs.rest_only(params, list(paths))
    ctx.update(total=len(ids))
    read = failed = 0
    for i in range(0, len(ids), PORTION):
        jobs.yield_point(ctx, ids[i:], None, None, {"read": read, "failed": failed})
        part = {comic_id: file_id(paths[comic_id]) for comic_id in ids[i:i + PORTION]}
        found = {comic_id: hashed for comic_id, hashed in part.items() if hashed}
        with session_scope() as db:
            for comic_id, hashed in found.items():
                db.execute(update(Comic).where(Comic.id == comic_id, Comic.path == paths[comic_id],
                                               Comic.ko_hash.is_(None)).values(ko_hash=hashed))
            link_found(db, found)
        read += len(found)
        failed += len(part) - len(found)
        ctx.update(progress=min(i + PORTION, len(ids)))
    n = jobs.tally(ctx, read=read, failed=failed)
    return f"E-books e-readers can sync: {n['read']}" + (f", failed: {n['failed']}" if n["failed"] else "")
