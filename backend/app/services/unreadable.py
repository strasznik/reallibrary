"""0.39: files that cannot be read are kept in one list, never forgotten and never read again on their own.

A read failure is stored on the comic's row (``Comic.error`` the message, ``read_reason`` a reason code the UI
explains, ``read_failed_at`` first seen, ``read_tried_at`` last tried, ``read_stamp`` the file it was: size +
mtime). Automatic reads (scans, language detection, OCR, previews, hashes, cover sizes) skip a row with an error
until the file changes (the scanner sees a new size or mtime and reads it again) or the user retries it
("Try again": job ``read_retry``). Diagnostics -> "Unreadable files" lists them all with what to do.

A file of which only some pages are damaged is not unreadable: the reader shows the others, every job goes on reading
it (it chooses other pages, ``pages.read_sample``) and the list names the pages (``Comic.damaged_pages``: the file's
stamp, their indexes, first seen, last tried).
"""

from __future__ import annotations

import errno
import json
import queue
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import select, union_all
from sqlalchemy.orm import aliased

from ..models import Comic, utcnow
from .archive import ArchiveError, DamagedPages

# reason codes (the frontend's UNREADABLE_REASONS explains each one)
EMPTY = "empty"  # 0 bytes: a copy or download that never wrote anything
ERROR_PAGE = "error_page"  # a web page (HTTP error) saved under the archive's name
NOT_ARCHIVE = "not_archive"  # no ZIP/RAR/7z structure: truncated, damaged, another format
RAR_UNSUPPORTED = "rar_unsupported"  # a RAR the installed tools cannot unpack (solid, old compression)
RAR_DAMAGED = "rar_damaged"  # unrar read it and found it damaged (CRC, missing volume)
PDF_DAMAGED = "pdf_damaged"
NO_PAGES = "no_pages"  # an archive without images (e.g. a RAR holding one PDF)
IMAGE = "image"  # a page no decoder knows
TOO_LARGE = "too_large"  # a page too large for a thumbnail (WebP 16383 px; scaled since 0.39)
PARTLY = "partly"  # some pages are damaged, the others can be read (``Comic.damaged_pages``)
OTHER = "other"

REASONS = (EMPTY, ERROR_PAGE, NOT_ARCHIVE, RAR_UNSUPPORTED, RAR_DAMAGED, PDF_DAMAGED, NO_PAGES, IMAGE, TOO_LARGE,
           PARTLY, OTHER)


def stamp_of(size: int | None, mtime: float | None) -> str:
    return f"{int(size or 0)}:{int(mtime or 0)}"


# where a read failed (``Comic.read_where``): the reader a retry runs again
SCAN, LANGUAGE, COLLECTED, PREVIEWS, ISBN, CONTENT_HASH, COVER_SIZE, READER, PAGES = (
    "scan", "language", "collected", "previews", "isbn", "content_hash", "cover_size", "reader", "pages")

# OSError numbers that mean the file could not be read (a bad sector, a vanished network share), not that this
# machine ran out of something (ENOSPC on the thumbnails disk, EMFILE, ENOMEM): only these count
_READ_ERRNOS = {errno.EIO, errno.ENXIO, errno.ESTALE} if hasattr(errno, "ESTALE") else {errno.EIO, errno.ENXIO}
# Pillow reports a damaged image as a plain OSError without a number
# EOFError of gzip/bz2/lzma/zlib streams (a cut-short member), py7zr's short reads
_EOF_TEXTS = ("end-of-stream marker", "compressed file ended", "end of stream", "ran out of input",
              "unexpected end of data", "incomplete")
_PIL_READ_TEXTS = ("image file is truncated", "broken data stream", "decoder error", "unrecognized data stream",
                   "cannot identify image")


def is_read_error(exc: BaseException) -> bool:
    """0.39: a failure of reading the file itself. Archive and e-book errors, a page no decoder knows, an
    I/O error of the disk; never a full disk, too many open files, no memory, a bad value in our own code or a
    failed write of a cache file (those would mark every touched comic broken)."""
    import zlib

    from PIL import UnidentifiedImageError

    from .books import BookError

    import lzma

    import py7zr.exceptions as sevenzip
    import rarfile

    if isinstance(exc.__cause__, FileNotFoundError):
        return False  # a file that is not there now (the e-book readers wrap it), not a broken one
    if isinstance(exc, rarfile.RarCannotExec):
        return False  # no RAR tool installed: a configuration problem (Diagnostics says so), not a broken file
    if isinstance(exc, EOFError):  # only a decoder's "the data ended too early" (not any EOFError)
        return any(text in str(exc).lower() for text in _EOF_TEXTS)
    from PIL import Image

    if isinstance(exc, Image.DecompressionBombError):
        return True  # 0.74: a page of more pixels than images.PIXEL_LIMIT: this file, not the machine
    if isinstance(exc, (ArchiveError, BookError, zipfile.BadZipFile, UnidentifiedImageError, zlib.error,
                        lzma.LZMAError, rarfile.Error, sevenzip.Bad7zFile, sevenzip.CrcError,
                        sevenzip.DecompressionError, sevenzip.UnsupportedCompressionMethodError,
                        sevenzip.PasswordRequired)):
        if isinstance(exc, (rarfile.RarWriteError, rarfile.RarCreateError, rarfile.RarMemoryError)):
            return False  # rarfile's tool could not write or ran out of memory: this machine, not the file
        return True
    if isinstance(exc, NotImplementedError) and "compression" in str(exc).lower():
        return True  # zipfile: "That compression method is not supported" (Deflate64 from Windows Explorer)
    try:
        from pypdfium2 import PdfiumError

        if isinstance(exc, PdfiumError):
            return True
    except ImportError:  # pragma: no cover
        pass
    if isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError):
        if exc.errno is not None:
            return exc.errno in _READ_ERRNOS
        return any(text in str(exc).lower() for text in _PIL_READ_TEXTS)
    return False


def classify(message: str, *, size: int | None = None, head: bytes | None = None) -> str:
    m = (message or "").lower()
    if size == 0:
        return EMPTY
    if head is not None and head.lstrip()[:1] == b"<" and ("not a rar" in m or "not a zip" in m
                                                           or "unrecognized" in m or "unsupported" in m):
        return ERROR_PAGE
    if "(unrar)" in m:
        return RAR_DAMAGED
    if "rar extraction failed" in m or "solid archive" in m or "prefix found" in m:
        return RAR_UNSUPPORTED
    if "not a rar" in m or "not a zip" in m or "corrupt zip" in m or "unsupported file format" in m \
            or "cannot open 7z" in m or "cannot open tar" in m or "bad7zfile" in m:
        return NOT_ARCHIVE
    if "cannot open pdf" in m or "pdfium" in m:
        return PDF_DAMAGED
    if "no pages" in m:
        return NO_PAGES
    if "webp limit" in m or "image size exceeds" in m:
        return TOO_LARGE
    if "cannot identify image" in m or "image file is truncated" in m:
        return IMAGE
    return OTHER


def _head(path: str) -> bytes | None:
    try:
        with open(path, "rb") as fh:
            return fh.read(16)
    except OSError:
        return None


def record(comic: Comic, error: BaseException | str, *, where: str, sniff: bool = False,
           set_error: bool = False) -> None:
    """Stores a read failure of ``comic``'s current file (first seen stays while it is the same file and the same
    reader). ``set_error`` only for the scanner: a file it cannot open gets ``Comic.error`` as before 0.39;
    a job's failure on a page leaves ``error`` alone (the comic stays listed, acceptable, in OPDS), it is only
    kept here so the automatic readers skip the file. ``sniff``: read the first 16 bytes to tell a saved web page
    (callers that hold the file anyway). ``DamagedPages``: only their numbers are kept, as long as others are good."""
    if isinstance(error, DamagedPages) and _record_damaged(comic, error.pages, all_known=where == PAGES):
        return
    message = str(error)[:500] or type(error).__name__
    stamp = stamp_of(comic.file_size, comic.file_mtime)
    now = utcnow()
    if comic.read_failed_at is None or comic.read_stamp != stamp:
        comic.read_failed_at = now
    comic.read_tried_at = now
    comic.read_stamp = stamp
    comic.read_where = where
    comic.read_message = message
    if set_error:
        comic.error = message
    head = _head(comic.path) if sniff and comic.file_size else None
    comic.read_reason = classify(message, size=comic.file_size, head=head)


def _record_damaged(comic: Comic, pages: list[int], *, all_known: bool) -> bool:
    """Keeps the damaged pages of the current file: with those known before (one reader sees a broken checksum,
    another a picture no decoder knows), or, ``all_known``, instead of them. An earlier failure of the whole file is
    settled: its pages were read. False when no page would be left: then the file is unreadable."""
    known = _damaged(comic)
    found = sorted(set(pages) | (set() if all_known else set(known.get("pages", []))))
    if not found or len(found) >= (comic.page_count or 0):
        return False
    now = utcnow().isoformat() + "Z"
    clear(comic)
    comic.damaged_pages = json.dumps({"file": stamp_of(comic.file_size, comic.file_mtime), "pages": found,
                                      "first_seen": known.get("first_seen") or now, "last_tried": now})
    return True


def _damaged(comic: Comic) -> dict:
    """What is known of the damaged pages of the current file ({}: none)."""
    try:
        known = json.loads(comic.damaged_pages or "{}")
    except ValueError:
        return {}
    return known if known.get("file") == stamp_of(comic.file_size, comic.file_mtime) else {}


def damaged_pages(comic: Comic) -> list[int]:
    """The pages of the current file known to be damaged (0-based)."""
    return list(_damaged(comic).get("pages", []))


def record_by_id(comic_id: int, error: BaseException, *, where: str) -> None:
    """From code that holds no session (the reader's extraction): a short write of its own, best effort. Only
    bookkeeping columns change, and only while the row still names the same file."""
    if not is_read_error(error):
        return
    try:
        from ..db import session_scope

        with session_scope() as db:
            comic = db.get(Comic, comic_id)
            if comic is not None and not comic.missing:
                record(comic, error, where=where)
    except Exception:  # noqa: BLE001 - never turn a read failure into a second one
        import logging

        logging.getLogger(__name__).warning("Could not store the read failure of comic %s", comic_id, exc_info=True)


_later: "queue.Queue[tuple[int, BaseException, str]]" = queue.Queue()
_later_worker: threading.Thread | None = None
_later_lock = threading.Lock()


LATER_IDLE_S = 30.0  # an idle recorder thread ends after this long (the next record starts one again)


def record_later(comic_id: int, error: BaseException, *, where: str) -> None:
    """0.39: ``record_by_id`` on a small background thread, for code that holds an extraction lock or the
    extraction gate (the reader): a busy database never makes other extractions wait. Read errors only.
    Queued and the thread checked under one lock: an idle thread ends only under it with the queue empty, so a
    record is never left without a thread to take it."""
    global _later_worker
    if not is_read_error(error):
        return
    with _later_lock:
        _later.put((comic_id, error, where))
        if _later_worker is None or not _later_worker.is_alive():
            _later_worker = threading.Thread(target=_record_loop, name="unreadable-record", daemon=True)
            _later_worker.start()


def _record_loop() -> None:
    global _later_worker
    while True:
        try:
            comic_id, error, where = _later.get(timeout=LATER_IDLE_S)
        except queue.Empty:
            with _later_lock:
                if _later.empty():
                    if _later_worker is threading.current_thread():
                        _later_worker = None
                    return  # idle: the next record_later starts a new thread
            continue  # something came in meanwhile
        try:
            record_by_id(comic_id, error, where=where)
        finally:
            _later.task_done()


def flush(timeout: float = 5.0) -> None:
    """Waits until the records handed to ``record_later`` are written (tests, shutdown)."""
    import time

    end = time.monotonic() + timeout
    while _later.unfinished_tasks and time.monotonic() < end:
        time.sleep(0.01)


def clear(comic: Comic) -> None:
    """The file was read: it leaves the list."""
    comic.read_reason = comic.read_failed_at = comic.read_tried_at = comic.read_stamp = None
    comic.read_where = comic.read_message = comic.damaged_pages = None


def drop_stale(comic: Comic) -> None:
    """A recorded failure whose stamp is not the file's current one (the file changed, or a moved file's row was
    re-attached) says nothing about this file: gone (a new failure is recorded on its own)."""
    known = comic.damaged_pages if _damaged(comic) else None
    if comic.read_stamp is not None and comic.read_stamp != stamp_of(comic.file_size, comic.file_mtime):
        clear(comic)
    comic.damaged_pages = known


def clear_after_scan(comic: Comic) -> None:
    """The scanner read a file. A failure of the scanner itself, or of an earlier version of the file, is gone;
    a page-level failure of the very same file stays (the scan reads the listing and the cover only): only a
    retry that reads every page (``check_pages``) clears it."""
    drop_stale(comic)
    if comic.read_where in (None, SCAN):
        known = comic.damaged_pages
        clear(comic)
        comic.damaged_pages = known


def same_pages(comic: Comic, size: int, mtime: float) -> None:
    """The app rewrote the file (its ComicInfo.xml) and copied the pages as they were: the damaged ones stay known.
    Called before the row gets the new size and date."""
    known = _damaged(comic)
    comic.damaged_pages = json.dumps({**known, "file": stamp_of(size, mtime)}) if known else None


def readable():
    """Automatic readers skip these: the scanner could not open the file (``error``), a reader failed on this
    very file (``read_stamp``) or the scan waits to be done again (0.40: ``read_pending``). Not a file with some
    damaged pages (``damaged_pages``)."""
    return (Comic.error.is_(None), Comic.read_stamp.is_(None), Comic.read_pending.is_not(True))


def listed() -> tuple:
    """The rows of "Unreadable files": a recorded read failure of a file that is there. Every listed row has a
    ``read_stamp`` or ``damaged_pages`` (partial indexes keep the badge count free). Not listed: a file
    still being copied (an error without a stamp, read again once the copy ends), a ZIP the unzip job could not
    unpack or not trash (not a read problem: its Dump card says what happened and offers "Try again")."""
    row = aliased(Comic)
    there = row.missing.is_(False), row.trashed.is_(False)
    return (Comic.id.in_(union_all(  # (an OR of the two would use neither index)
        select(row.id).where(row.read_stamp.is_not(None), *there),
        select(row.id).where(row.damaged_pages.is_not(None), *there))),
            Comic.unpack_status.is_(None) | Comic.unpack_status.not_in(["failed", "extracted"]))


def summary(comic: Comic) -> dict:
    known = _damaged(comic) if comic.read_stamp is None else {}
    return {
        "id": comic.id, "path": comic.path, "file_name": comic.file_name, "library": comic.library.name,
        "in_dump": bool(comic.library.is_dump), "size": comic.file_size,
        "error": comic.read_message or comic.error, "where": comic.read_where or (None if known else SCAN),
        "reason": PARTLY if known else
        comic.read_reason or classify(comic.read_message or comic.error or "", size=comic.file_size),
        "pages": [i + 1 for i in known.get("pages", [])],  # the damaged ones, as the reader counts them
        "first_seen": comic.read_failed_at.isoformat() + "Z" if comic.read_failed_at else known.get("first_seen"),
        "last_tried": comic.read_tried_at.isoformat() + "Z" if comic.read_tried_at else known.get("last_tried"),
        "folder": str(Path(comic.path).parent),
    }


def check_pages(comic: Comic) -> None:
    """0.39: "Try again" reads the whole file, not only what a scan reads (listing, ComicInfo, cover): every
    page is extracted (one pass for a solid RAR/7z, into a hidden temporary folder on the reader cache disk) and
    must be there, non-empty and decodable; every PDF page is rendered (small). Raises ``DamagedPages`` with every
    page that fails, or the failure of the whole file. E-books (no page images) are left to the scanner's read."""
    import io
    import tempfile

    from PIL import Image
    from pypdfium2 import PdfiumError

    from . import images  # noqa: F401 - registers the JPEG XL decoder
    from .archive import PdfContainer, open_container

    names = json_names(comic)
    path = Path(comic.path)
    if not names and comic.file_ext != ".pdf":
        return

    failed: dict[int, str] = {}

    def verify(index: int, read: Callable[[], bytes], name: str) -> None:
        try:
            data = read()
            if not data:
                raise ArchiveError(f"Page {name} is empty")
            try:
                Image.open(io.BytesIO(data)).verify()
            except Exception as exc:  # noqa: BLE001 - any decoder complaint is a page that cannot be shown
                raise ArchiveError(f"Page {name} cannot be decoded: {exc}") from exc
        except (ArchiveError, PdfiumError) as exc:
            failed[index] = str(exc)

    with open_container(path) as container:
        if isinstance(container, PdfContainer):
            for i in range(container.page_count()):
                verify(i, lambda i=i: container.render(i, target_width=200, quality=60), f"{i + 1}")
        elif not container.solid:
            for i, name in enumerate(names):
                verify(i, lambda name=name: container.read(name), name)
        else:
            with tempfile.TemporaryDirectory(prefix=".rc-check-", dir=_check_root_ready()) as tmp:
                container.extract_pages(Path(tmp), names, damaged=(damaged := {}))
                for i, name in enumerate(names):
                    if name in damaged or not (Path(tmp) / name).is_file():
                        failed[i] = str(damaged.get(name) or f"Page {name} did not come out of the archive")
                    else:
                        verify(i, (Path(tmp) / name).read_bytes, name)
    if failed:
        raise DamagedPages(list(failed), next(iter(failed.values())))


CHECK_DIR = ".rc-check"  # hidden, app-named: never a folder of the user's
CHECK_MARKER = ".reallibrary-check"


def check_root() -> Path:
    """Where ``check_pages`` unpacks a solid archive: a folder of its own in the reader cache (0.39: a
    check cut short by a restart left a folder of gigabytes behind). A hidden app-named folder with
    a marker the app writes, so a user's folder that happens to be called "check" is never emptied."""
    from ..config import get_config

    return get_config().reader_root / CHECK_DIR


def _check_root_ready() -> Path:
    root = check_root()
    root.mkdir(parents=True, exist_ok=True)
    marker = root / CHECK_MARKER
    if not marker.exists():
        marker.write_text("RealLibrary: temporary pages of 'Try again' full-page checks; removed at startup\n")
    return root


def remove_check_leftovers() -> int:
    """Removes what checks cut short left behind: at startup and when a retry job starts (checks run only in
    that job, one at a time on the main lane, so nothing in use is removed). Only inside the app's own folder
    (it carries the marker), and only the checks' own ``.rc-check-*`` folders."""
    import shutil

    root = check_root()
    if not (root / CHECK_MARKER).is_file():
        return 0
    removed = 0
    for entry in root.iterdir():
        if entry.name.startswith(".rc-check-") and entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    return removed


def json_names(comic: Comic) -> list[str]:
    try:
        return list(json.loads(comic.pages_json or "[]"))
    except ValueError:
        return []
