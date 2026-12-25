"""0.31: a ZIP that lands in the Dump holding comics or books is unpacked there.

Which ZIPs: a plain ``.zip`` (never a ``.cbz``) in the Dump, once it is complete (the scanner leaves files that are
still being copied alone, scanner.still_being_written), when the setting ``unpack_zips`` is on (default) and:

* it is not a book's attachment: no book or e-book of the same name next to it, not linked to a book
  (``book_files``), no ``book`` reference in its sidecar (one book = up to 3 formats + attachments);
* it is not a comic itself: a ZIP of page images (and anything else without a comic, manga or e-book file inside)
  stays as it is and is read like a CBZ, never renamed;
* it holds comic archives or e-books (CBZ, CBR, CB7, PDF, EPUB, MOBI, ...), in subfolders or not, mixed with
  images, .txt or .nfo files: unpacked;
* it is not nested deeper than MAX_DEPTH (a ZIP unpacked from a ZIP unpacked from a ZIP stays a ZIP).

How (job ``dump_unzip``, main lane): the members are checked first (no absolute paths, no "..", no symbolic links,
no password, member count, total size, compression ratio, 10 GB always stay free), then written into a hidden
folder next to the ZIP (``.rc-unzip-*``; the scanner and the watcher skip hidden names), every member read through
its CRC check. Then, under DUMP_LOCK only for the short write (0.25 pattern), the folder takes its place under the
ZIP's name (" (2)" when taken; a single top folder inside the ZIP is not nested twice), the ZIP goes to the app's
trash (reason "extracted", restorable) and the new files are scanned into the Dump like any others. Any failure
leaves the ZIP untouched with the reason on its Dump card. A marker in the new folder (``.rc-unzip.json``) lets an
interrupted job finish instead of unpacking twice. A ZIP restored from the trash is never unpacked again.
"""

import json
import logging
import os
import re
import shutil
import stat
import time
import uuid
import zipfile
from contextlib import suppress
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats, settings_store
from ..models import Comic, Library, OrganizeItem
from .archive import COMIC_EXTS
from .books import BOOK_EXTS, file_ext, file_stem
from .db_statistics import of_libraries

log = logging.getLogger(__name__)

SETTING = "unpack_zips"
DEPTHS = "_unzip_depth"  # {path of a ZIP unpacked from another ZIP: its depth}
MARKER = ".rc-unzip.json"
TEMP_PREFIX = ".rc-unzip-"
MAX_DEPTH = 2
MAX_MEMBERS = 5000
MAX_TOTAL = 200 * 1024 ** 3  # uncompressed bytes of one ZIP
MAX_RATIO = 100  # uncompressed / compressed, for the whole ZIP and for a big member
RATIO_FROM = 64 * 1024 ** 2  # ratios count only from this size (small text files compress a lot)
JUNK = {"__macosx", ".ds_store", "thumbs.db", "desktop.ini"}
DOC_EXTS = {".txt", ".rtf", ".docx", ".odt", ".html", ".htm", ".nfo"}
# what makes a ZIP a package to unpack: comic archives, e-books, and ZIPs inside it (handled on the next pass)
CONTENT_EXTS = (COMIC_EXTS | BOOK_EXTS | {".zip", ".kepub", ".fb2.zip"}) - DOC_EXTS


class UnzipError(Exception):
    """Why a ZIP is not unpacked (shown on its Dump card)."""


def enabled(db: Session) -> bool:
    return bool(settings_store.get_setting(db, SETTING))


def is_plain_zip(path: str | Path) -> bool:
    return file_ext(Path(path).name) == ".zip"


def _member_parts(name: str) -> list[str]:
    return [p for p in PurePosixPath(name.replace("\\", "/")).parts if p not in ("", ".", "/")]


def _junk(parts: list[str]) -> bool:
    return any(p.lower() in JUNK or p.startswith("._") for p in parts)


def classify(path: Path) -> str:
    """"extract" (comics or books inside) | "keep" (a ZIP of images or other files: read like a CBZ) | "unreadable"
    (not a ZIP the app can list: the usual read reports it). Reads the ZIP's directory only."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = [i.filename for i in zf.infolist() if not i.is_dir()]
    except (OSError, zipfile.BadZipFile, ValueError):
        return "unreadable"
    iostats.record("archive_open")
    for name in names:
        parts = _member_parts(name)
        if parts and not _junk(parts) and file_ext(parts[-1]) in CONTENT_EXTS:
            return "extract"
    return "keep"


def _depth(db: Session, path: Path) -> int:
    return int((settings_store.get_setting(db, DEPTHS) or {}).get(str(path), 0))


def is_attachment(db: Session, comic: Comic, path: Path, side: dict | None) -> bool:
    """A book's attachment: linked to a book, named in its sidecar as one, or a book / e-book / comic of the same
    name in the same folder ("Title.epub" + "Title.zip")."""
    if comic.book_id or comic.suggested_book_id or (side and side.get("book")):
        return True
    from .book_files import _key, has_marker, match_key, own_key

    if has_marker(path.name):  # "X-dodatek.zip", "X - kody.zip": an attachment, never unpacked
        return True
    stem = file_stem(path.name).casefold()
    names: list[str] = []
    try:
        with os.scandir(path.parent) as it:
            for entry in it:
                if entry.name == path.name or not entry.is_file():
                    continue
                ext = file_ext(entry.name)
                if ext != ".zip" and ext in (BOOK_EXTS | COMIC_EXTS) and file_stem(entry.name).casefold() == stem:
                    return True
                if ext != ".zip" and ext in BOOK_EXTS:
                    names.append(_key(entry.name))
    except OSError:
        return False
    # a book whose name the ZIP's names by the attachment rules ("X.zip" next to "X-ebookpoint.epub"), in
    # its folder or in a Books library (the book accepted before its ZIP)
    if match_key(own_key(path.name), names) is not None:
        return True
    from .dump_attachments import library_book_for_name

    return library_book_for_name(db, path.name) is not None


def wants_unpack(db: Session, library: Library, comic: Comic, path: Path, side: dict | None) -> bool:
    """Called by the scanner before it reads a file's contents: should this Dump ZIP be unpacked?"""
    if not library.is_dump or not is_plain_zip(path) or not enabled(db):
        return False
    if comic.unpack_status == "extracted":  # restored from the trash after an unpack: the user wants the ZIP
        return False
    if _depth(db, path) >= MAX_DEPTH:
        return False
    if is_attachment(db, comic, path, side):
        return False
    return classify(path) == "extract"


def no_longer_to_unpack(db: Session, comic: Comic) -> bool:
    """0.32: a ZIP marked to unpack (pending, or failed) that is not to be unpacked any more: an admin switched
    unpacking off, or the ZIP became a book's attachment. Its row is still the placeholder, so the scanner reads
    it again as a plain file even though the file did not change (it read only new or changed files before, so
    such a ZIP stayed "waiting to be unpacked" for good)."""
    if comic.unpack_status not in ("pending", "failed"):
        return False
    if not enabled(db) or comic.library is None or not comic.library.is_dump:
        return True  # switched off, or filed out of the Dump: only Dump ZIPs are unpacked
    path = Path(comic.path)
    from . import sidecar

    return is_attachment(db, comic, path, sidecar.read(path))


def stale_ids(db: Session) -> list[int]:
    """Dump ZIPs marked to unpack while unpacking is switched off (the setting was turned off)."""
    if enabled(db):
        return []
    return list(db.scalars(select(Comic.id).where(Comic.unpack_status.in_(["pending", "failed"]),
                                                  Comic.missing.is_(False), Comic.trashed.is_(False))))


def ask_again(db: Session, ids: list[int]) -> None:
    """Dump ZIPs that could not be unpacked wait for the job once more ("Try again", a retry of the job's failed
    items). Commits."""
    from .organizer import refresh_destination

    for comic in db.scalars(select(Comic).where(Comic.id.in_(ids), Comic.unpack_status.in_(["pending", "failed"]),
                                                Comic.missing.is_(False), Comic.trashed.is_(False))).all():
        comic.unpack_status, comic.unpack_note, comic.error = "pending", None, None
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
        if item is not None and item.status == "error":
            item.status = "proposed"
        if item is not None:
            refresh_destination(db, item)
    db.commit()


def mark_pending(comic: Comic, path: Path) -> None:
    """The ZIP's row while it waits for the job: no pages read, a placeholder cover, nothing to match."""
    from . import hashes, images, pages
    from .books import placeholder_cover

    comic.unpack_status, comic.unpack_note, comic.error = "pending", None, None
    comic.pages_json, comic.page_count, comic.cover_page = "[]", 0, 0
    comic.format = "unknown"
    comic.meta_status, comic.meta_source = "skipped", "filename"
    comic.collected_status = "na"
    comic.series_name = comic.series_name or file_stem(path.name)
    hashes.clear_content(comic)
    cover = placeholder_cover(file_stem(path.name), "ZIP")
    pages.store_cover(comic, cover)
    comic.cover_hash = images.dhash(cover)
    comic.cover_width, comic.cover_height = 480, 720


def pending(db: Session, ids: list[int] | None = None) -> list[Comic]:
    dump = select(Library.id).where(Library.is_dump.is_(True))
    q = select(Comic).where(Comic.unpack_status == "pending", Comic.missing.is_(False), Comic.trashed.is_(False),
                            of_libraries(db, dump))
    if ids:
        q = q.where(Comic.id.in_(ids))
    return list(db.scalars(q.order_by(Comic.path)))


def waiting(db: Session) -> bool:
    """Whether the unzip job has something to do: a ZIP that is gone (deleted outside the app while nothing watches the
    Dump, or its disk is not there) waits for its file; the job would find nothing, once a minute."""
    return enabled(db) and any(os.path.exists(comic.path) for comic in pending(db))


# --- unpacking ---------------------------------------------------------------------------------------------------

def _plan(zf: zipfile.ZipFile, folder: Path) -> tuple[list[tuple[zipfile.ZipInfo, list[str]]], int]:
    """The members to write and their place inside the new folder; UnzipError when the ZIP must not be unpacked."""
    from .scanner import seen_folder
    from .upload_guard import MIN_FREE, free_bytes

    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise UnzipError(f"Too many files in the ZIP ({len(infos)}, at most {MAX_MEMBERS})")
    members: list[tuple[zipfile.ZipInfo, list[str]]] = []
    for info in infos:
        name = info.filename.replace("\\", "/")
        if info.flag_bits & 0x1:
            raise UnzipError("The ZIP is password-protected")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise UnzipError(f"The ZIP holds a symbolic link ({name}): not unpacked")
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or ".." in PurePosixPath(name).parts:
            raise UnzipError(f"Unsafe path inside the ZIP ({name}): not unpacked")
        parts = _member_parts(name)
        if not parts or info.is_dir() or _junk(parts):
            continue
        if any(p.startswith(".") for p in parts):  # hidden files would never be scanned anyway
            continue
        members.append((info, [*(seen_folder(p) for p in parts[:-1]), parts[-1]]))
    if not members:
        raise UnzipError("Nothing to unpack")
    total = sum(i.file_size for i, _ in members)
    packed = sum(i.compress_size for i, _ in members)
    if total > MAX_TOTAL:
        raise UnzipError(f"The ZIP unpacks to {total // 1024 ** 3} GB, more than {MAX_TOTAL // 1024 ** 3} GB")
    if total > RATIO_FROM and total > MAX_RATIO * max(packed, 1):
        raise UnzipError("The ZIP unpacks to far more than its size (a ZIP bomb?): not unpacked")
    for info, _ in members:
        if info.file_size > RATIO_FROM and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            raise UnzipError(f"{info.filename} unpacks to far more than its size (a ZIP bomb?): not unpacked")
    if free_bytes(folder) - total < MIN_FREE:
        raise UnzipError("Not enough free space on the disk to unpack it (10 GB always stay free)")
    # a single folder at the top of the ZIP becomes the new folder itself (not "Name/Name/...")
    tops = {parts[0] for _, parts in members}
    if len(tops) == 1 and all(len(parts) > 1 for _, parts in members):
        members = [(info, parts[1:]) for info, parts in members]
    return members, total


def extract(path: Path, comic_id: int | None = None) -> Path:
    """Unpacks the ZIP into a hidden folder next to it and returns that folder (every member read through its CRC
    check, written with its own date). UnzipError (or OSError) when anything is wrong; nothing is left behind."""
    folder = path.parent
    st = path.stat()
    temp = folder / f"{TEMP_PREFIX}{uuid.uuid4().hex[:12]}"
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise UnzipError(f"The ZIP cannot be read: {exc}") from None
    with zf:
        members, total = _plan(zf, folder)
        temp.mkdir()
        try:
            written = 0
            for info, parts in members:
                dest = temp.joinpath(*parts)
                if temp not in dest.parents:  # belt and braces after the checks in _plan
                    raise UnzipError(f"Unsafe path inside the ZIP ({info.filename}): not unpacked")
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    out = open(dest, "xb")  # noqa: SIM115 - closed by the "with" below, after the clash check
                except FileExistsError:
                    raise UnzipError(f"The ZIP holds {'/'.join(parts)} twice: not unpacked") from None
                with zf.open(info) as src, out:
                    while chunk := src.read(1024 * 1024):  # zipfile checks the CRC at the end of each member
                        written += len(chunk)
                        if written > total:
                            raise UnzipError("The ZIP holds more than its directory says: not unpacked")
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                stamp = time.mktime((*info.date_time, 0, 0, -1))
                with suppress(OSError):  # a share of another user refuses dates
                    os.utime(dest, (stamp, stamp))
            iostats.record("extract")
            (temp / MARKER).write_text(json.dumps({"zip": str(path), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                                                   "comic_id": comic_id}), encoding="utf-8")
        except zipfile.BadZipFile as exc:
            shutil.rmtree(temp, ignore_errors=True)
            raise UnzipError(f"The ZIP is damaged: {exc}") from None
        except BaseException:
            shutil.rmtree(temp, ignore_errors=True)
            raise
    return temp


def publish(temp: Path, path: Path) -> Path:
    """The unpacked folder takes the ZIP's name next to it, never over anything: the name is claimed by creating
    an empty folder (atomic), then the hidden folder is renamed over that empty one; " (2)", " (3)" ... when
    taken."""
    from .safe_move import NAME_MAX_BYTES, fit_name
    from .scanner import seen_folder

    stem = seen_folder(file_stem(path.name).strip() or "ZIP")
    for i in range(1, 1000):
        name = fit_name(stem, "", f" ({i})" if i > 1 else "", limit=NAME_MAX_BYTES)
        target = path.parent / name
        try:
            target.mkdir()
        except FileExistsError:
            continue
        try:
            os.rename(temp, target)
        except OSError:
            try:
                target.rmdir()
            except OSError:
                pass
            raise
        return target
    raise UnzipError("No free folder name for the unpacked files")


def find_published(path: Path, st: os.stat_result) -> Path | None:
    """A folder an interrupted job already unpacked this very ZIP into (its marker names the ZIP and its bytes)."""
    try:
        entries = list(os.scandir(path.parent))
    except OSError:
        return None
    for entry in entries:
        if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
            continue
        try:
            marker = json.loads((Path(entry.path) / MARKER).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if marker.get("zip") == str(path) and (marker.get("size"), marker.get("mtime_ns")) == (st.st_size,
                                                                                               st.st_mtime_ns):
            return Path(entry.path)
    return None


def leftover_temps(folder: Path) -> list[Path]:
    try:
        return [Path(e.path) for e in os.scandir(folder) if e.name.startswith(TEMP_PREFIX)]
    except OSError:
        return []


def remove_leftover_temps(folders: list[Path]) -> int:
    """0.32: hidden ``.rc-unzip-*`` folders an interrupted unpacking left next to its ZIP (up to MAX_TOTAL of
    data). Called at the start of the ``dump_unzip`` job, the only writer of such folders (one main worker): none
    of them is in use then. A finished unpacking never leaves one (its folder took the ZIP's name, the marker
    inside lets an interrupted job finish it: ``find_published``)."""
    removed = 0
    for folder in sorted(set(folders)):
        for temp in leftover_temps(folder):
            if temp.is_dir() and not temp.is_symlink():
                shutil.rmtree(temp, ignore_errors=True)
                removed += 1
                log.info("Removed what an interrupted unpacking left: %s", temp)
    return removed


def files_in(folder: Path) -> list[Path]:
    out = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        out += [Path(root) / f for f in files if not f.startswith(".")]
    return sorted(out)


def finish(db: Session, comic: Comic, target: Path) -> list[Path]:
    """Under DUMP_LOCK: the ZIP goes to the trash (restorable, committed at once), its row remembers the folder,
    nested ZIPs are one level deeper. Returns the new files (to be scanned). The caller commits the rest."""
    from .trash import move_to_trash

    path = Path(comic.path)
    files = files_in(target)
    comic.unpack_status, comic.unpack_note, comic.error = "extracted", str(target), None
    audit.record("extract", comic.id, path.name, path, target, files=len(files))
    # 0.45: committed here (with the row's unpack state): a failed commit puts the ZIP back (verified), so it is
    # never in the trash folder without its trash item
    move_to_trash(db, comic, reason="extracted", commit=True)
    (target / MARKER).unlink(missing_ok=True)
    depth = _depth(db, path) + 1
    nested = [f for f in files if is_plain_zip(f)]
    known = {k: v for k, v in (settings_store.get_setting(db, DEPTHS) or {}).items() if Path(k).exists()}
    if nested or known != (settings_store.get_setting(db, DEPTHS) or {}):
        settings_store.set_setting(db, DEPTHS, known | {str(f): depth for f in nested})
    return files


def fail(comic: Comic, reason: str) -> None:
    comic.unpack_status, comic.unpack_note = "failed", reason[:1000]
    comic.error = f"Not unpacked: {reason}"[:500]
