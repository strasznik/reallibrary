"""Alternate covers and attachments of a comic or manga series in the Dump.

A series folder in the Dump may hold, next to its issues or volumes:

* ``Covers/`` (any case): alternate (variant) cover images of the series. They are no Dump items (images are never
  scanned). When a file of that folder is accepted into a comic or manga library, the images move into the
  series' ``Variant covers`` folder and become its variant covers (``variants``, table ``variant_covers``). A name
  that says a volume ("01v12.jpg", "Gintama v12.jpg", "Vol. 12 cover.png", "12.jpg") links the cover to the series'
  comic of that number, now or when that comic is accepted later (``link_covers``); the rest of the name after
  the number ("alt") is the cover's label. Covers of no known number stay covers of the whole series.
* ``Attachments/`` (any case): extras of the series (a fanbook, a databook). A comic archive or PDF there is a Dump
  item like any other, proposed into the series of the folder's other files (``folder_series``) and marked a
  special (``Comic.special``): it joins that series' frame and, once accepted, is listed with the series' specials,
  outside the numbering (gaps, coverage, runs, "next", same-issue duplicates, run checks, quality versions).

Books and Artbooks are not touched (books have their own attachments, ``services/book_files.py``).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..models import KIND_BOOK, Comic, Library, OrganizeItem, Series, VariantCover, utcnow
from .db_statistics import of_libraries
from .scanner import ATTACHMENT_DIRS  # one list for the scanner's folder hints and this module

log = logging.getLogger(__name__)

COVER_DIRS = {"covers", "cover", "alternate covers", "variant covers"}
KINDS = ("comic", "manga")  # ``scanner.content_kind`` values this applies to
COUNT_TTL = 120.0  # seconds a folder's cover count is remembered (a proposal pass asks once per folder)

_counts: dict[str, tuple[float, int]] = {}
_counts_lock = threading.Lock()


# --- where things are ------------------------------------------------------------------------------------------

def _dump_root(db: Session) -> Path | None:
    from .organizer import dump_library

    dump = dump_library(db)
    return Path(dump.path) if dump is not None else None


def _series_folder_ok(root: Path, folder: Path) -> bool:
    """A folder of one series: inside the Dump, never the Dump itself nor one of its kind hint folders."""
    from .scanner import DUMP_KIND_FOLDERS

    try:
        parts = folder.relative_to(root).parts
    except ValueError:
        return False
    if not parts:
        return False
    return not (len(parts) == 1 and parts[0].lower() in DUMP_KIND_FOLDERS)


def _kind_ok(library: Library | None, path: Path) -> bool:
    from .scanner import content_kind

    return library is not None and library.is_dump and content_kind(library, path) in KINDS


def attachment_series_folder(library: Library | None, path: str | Path) -> Path | None:
    """The series folder of a Dump file kept in an ``Attachments`` folder (comics/manga only), else None."""
    path = Path(path)
    if library is None or not library.is_dump or path.parent.name.lower() not in ATTACHMENT_DIRS:
        return None
    folder = path.parent.parent
    if not _series_folder_ok(Path(library.path), folder) or not _kind_ok(library, path):
        return None
    return folder


def is_attachment(comic: Comic) -> bool:
    return attachment_series_folder(comic.library, comic.path) is not None


def series_folder(library: Library | None, path: str | Path) -> Path | None:
    """The Dump series folder a file belongs to: its own folder, or the one above its ``Attachments`` folder."""
    path = Path(path)
    if library is None or not library.is_dump:
        return None
    folder = attachment_series_folder(library, path) or path.parent
    if not _series_folder_ok(Path(library.path), folder) or not _kind_ok(library, path):
        return None
    return folder


def covers_dir(folder: Path) -> Path | None:
    """The ``Covers`` subfolder of ``folder`` (any case), or None. One directory listing."""
    try:
        for entry in sorted(folder.iterdir()):
            if entry.name.lower() in COVER_DIRS and entry.is_dir() and not entry.is_symlink():
                return entry
    except OSError:
        return None
    return None


def cover_files(folder: Path) -> list[Path]:
    """The images of ``folder`` in volume order (then by name); no hidden or AppleDouble files."""
    from .variants import VARIANT_EXTS

    try:
        files = [p for p in folder.iterdir() if p.is_file() and not p.is_symlink()
                 and not p.name.startswith(".") and p.suffix.lower() in VARIANT_EXTS]
    except OSError:
        return []
    return sorted(files, key=lambda p: (cover_number(p.name)[0] is None, cover_number(p.name)[0] or 0,
                                        p.name.lower()))


_VOLUME = re.compile(r"(?:^|[^a-z])(v|vol\.?|volume|tome|#)\s*0*(\d{1,4})(?!\d)(.*)$", re.I)
# a bare leading number: only "12.jpg", "012.jpg", "12 dvd.jpg" (the number and at most one short word, no digits);
# "20th Century Boys 05", "100 Bullets cover", "7 Seeds 03" are titles
_DIGITS = re.compile(r"^\s*0*(\d{1,4})(?![\da-z])[\s._\-()\[\]]*([^\W\d_]{1,12})?[\s._\-()\[\]]*$", re.I)


def _is_year(number: int, digits: str) -> bool:
    return len(digits.lstrip("0")) == 4 and 1900 <= number <= 2099


def cover_kind(name: str) -> str | None:
    """How a cover's name says its number: "volume" (v12, Vol. 12), "issue" (#12), "number" (12.jpg), else None."""
    m = _VOLUME.search(Path(name).stem)
    if m:
        return "issue" if m.group(1) == "#" else "volume"
    return "number" if _DIGITS.match(Path(name).stem) else None


def cover_number(name: str) -> tuple[int | None, str | None]:
    """(volume number, label) a cover's file name says: "01v58alt.png" -> (58, "alt"), "01v0.jpg" -> (0, None),
    "Gintama v12 cover.jpg" -> (12, "cover"), "07.jpg" -> (7, None); (None, None) when it names no number (a year
    like "2004.jpg" is none either)."""
    stem = Path(name).stem
    m = _VOLUME.search(stem)
    if m:
        digits, rest = m.group(2), m.group(3)
    else:
        m = _DIGITS.match(stem)
        if not m:
            return None, None
        digits, rest = m.group(1), m.group(2)
    number = int(digits)
    if _is_year(number, digits):
        return None, None
    label = re.sub(r"^[\s._\-()\[\]]+|[\s._\-()\[\]]+$", "", rest or "")
    return number, (label[:200] or None)


def covers_count(db: Session, comic: Comic) -> int | None:
    """How many alternate covers wait in the ``Covers`` folder of a Dump file's series folder (None: none, or not a
    comic/manga file). Remembered COUNT_TTL seconds per folder: a proposal pass lists each folder once."""
    folder = series_folder(comic.library, comic.path)
    if folder is None:
        return None
    key = str(folder)
    now = time.monotonic()
    with _counts_lock:
        hit = _counts.get(key)
        if hit is not None and now - hit[0] < COUNT_TTL:
            return hit[1] or None
    found = covers_dir(folder)
    n = len(cover_files(found)) if found is not None else 0
    with _counts_lock:
        if len(_counts) > 5000:
            _counts.clear()
        _counts[key] = (now, n)
    return n or None


def forget_count(folder: Path) -> None:
    with _counts_lock:
        _counts.pop(str(folder), None)


# --- proposals -------------------------------------------------------------------------------------------------

def folder_series(db: Session, comic: Comic, folder: Path) -> tuple[str | None, str | None]:
    """(series, publisher) of the other files of ``folder`` (not its subfolders): the most common proposal, else
    their own names; the series falls back to the folder's name, the publisher to None."""
    from .filename_parser import parse_filename

    prefix = str(folder).rstrip("/") + "/"
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = db.execute(select(Comic, OrganizeItem.series, OrganizeItem.publisher)
                      .outerjoin(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                      .where(Comic.library_id == comic.library_id, Comic.id != comic.id, Comic.missing.is_(False),
                             Comic.trashed.is_(False), Comic.path.like(escaped + "%", escape="\\"))).all()
    direct = [row for row in rows if "/" not in row[0].path[len(prefix):]]

    def most(values) -> str | None:
        counted = Counter(v for v in values if v)
        return counted.most_common(1)[0][0] if counted else None

    series = most(s for _, s, _ in direct) or most(c.series_name for c, _, _ in direct) \
        or parse_filename(folder.name + ".cbz", folder=True).series or folder.name or None
    publisher = most(p for _, _, p in direct) or most(c.publisher_name for c, _, _ in direct)
    return series, publisher


def propose_extras(db: Session, item: OrganizeItem, comic: Comic, auto: dict) -> bool:
    """Called by ``organizer.propose`` before it writes the automatic values: an attachment is proposed into the
    series (and publisher) of its folder, marked a special, with its own name as its title. Returns whether it is
    an attachment."""
    folder = attachment_series_folder(comic.library, comic.path)
    if folder is None:
        return False
    series, publisher = folder_series(db, comic, folder)
    own = auto.get("series")
    if series:
        auto["series"] = series
        if own and own != series and not auto.get("title"):
            auto["title"] = own  # "Gintama, Bonus Artbook Extra" in the series "Gintama"
    if publisher:
        from .publishers import canonical

        auto["publisher"] = canonical(db, publisher) or ""  # the folder's, never "Attachments"' parent hint
    elif comic.publisher_name and comic.publisher_name == folder.name:
        auto["publisher"] = ""  # the series folder's name read as a publisher by an older build's scan
    if not comic.special:
        comic.special = True
    return True


# --- on accept -------------------------------------------------------------------------------------------------

def _comic_of_number(db: Session, series_id: int, number: int, *, volume: bool | None = None) -> Comic | None:
    """The series' comic of that number; ``volume`` True ("v20") prefers a volume (TPB, omnibus, manga volume) over
    an issue #20, False ("#20") the other way round."""
    from sqlalchemy import case

    from ..models import COLLECTED_FORMATS

    q = select(Comic).where(Comic.series_id == series_id, Comic.number_value == float(number),
                            Comic.special.is_(False), Comic.missing.is_(False), Comic.trashed.is_(False),
                            Comic.book_id.is_(None))
    if volume is not None:
        is_volume = case((Comic.format.in_((*COLLECTED_FORMATS, "manga")), 0), else_=1)
        q = q.order_by(is_volume if volume else -is_volume)
    return db.scalar(q.order_by(Comic.id).limit(1))


def _prefers_volume(name: str) -> bool | None:
    kind = cover_kind(name)
    return True if kind == "volume" else False if kind == "issue" else None


def import_covers(db: Session, comic: Comic, folder: Path) -> int:
    """Moves the images of ``folder``'s ``Covers`` subfolder into ``comic``'s series as variant covers (one commit
    per file; a failed commit moves the file back). Returns how many moved."""
    from . import images, safe_move, variants

    series = db.get(Series, comic.series_id) if comic.series_id else None
    if not variants.allowed(series):
        return 0
    found = covers_dir(folder)
    if found is None:
        return 0
    files = cover_files(found)
    if not files:
        return 0
    target_dir = variants.variant_folder(db, series)
    moved = 0
    for src in files:
        try:
            data = src.read_bytes()
            iostats.record("variant_read")
            width, height = images.open_image(data).size
        except Exception as exc:  # noqa: BLE001 - not an image the app can show: left where it is
            log.warning("Dump cover %s is not a readable image, left in the Dump: %s", src, exc)
            continue
        number, label = cover_number(src.name)
        target = _comic_of_number(db, series.id, number, volume=_prefers_volume(src.name)) \
            if number is not None else None
        before = safe_move.stamp(src)
        try:
            dest = safe_move.move_file(src, target_dir / src.name, db=db)
        except OSError as exc:
            log.warning("Dump cover %s not moved to %s: %s", src, target_dir, exc)
            continue
        iostats.record("file_move")
        try:
            st = dest.stat()
            v = VariantCover(series_id=series.id, comic_id=target.id if target else None, path=str(dest),
                             file_name=dest.name, label=label, file_size=st.st_size, file_mtime=st.st_mtime,
                             width=width, height=height, added_at=utcnow(), origin="dump")
            db.add(v)
            safe_move.commit_or_move_back(db, [(src, dest, before)])
        except Exception as exc:  # noqa: BLE001 - moved back; the next accept from this folder tries again
            log.warning("Dump cover %s: not recorded (%s); moved back", src, exc)
            continue
        audit.record("accept variant cover", v.comic_id, dest.name, src, dest, series=series.id, variant=v.id)
        moved += 1
        try:
            variants.store_thumb(v, data)
        except Exception as exc:  # noqa: BLE001 - built again when asked for
            log.warning("Variant cover %s: no thumbnail yet: %s", dest, exc)
    try:
        if not any(found.iterdir()):
            found.rmdir()
    except OSError:
        pass
    forget_count(folder)
    if moved:
        log.info("Accept: %d alternate cover(s) from %s added to series %s", moved, found, series.id)
    return moved


def link_covers(db: Session, comic: Comic) -> int:
    """Variant covers imported from a Dump ``Covers`` folder (``origin`` "dump": never one the user added by hand)
    that belong to no comic yet and whose file name says this comic's number get linked to it (a cover imported
    before its volume was accepted), unless another comic of that number fits the name better (a "v20" cover and
    a TPB v20 next to issue #20). Returns how many; flushes, no commit."""
    if not comic.series_id or comic.special or comic.number_value is None or comic.book_id is not None:
        return 0
    linked = 0
    for v in db.scalars(select(VariantCover).where(VariantCover.series_id == comic.series_id,
                                                   VariantCover.comic_id.is_(None), VariantCover.origin == "dump",
                                                   VariantCover.trashed.is_(False))):
        number, _label = cover_number(v.file_name)
        if number is None or float(number) != comic.number_value:
            continue
        best = _comic_of_number(db, comic.series_id, number, volume=_prefers_volume(v.file_name))
        if best is None or best.id == comic.id:
            v.comic_id = comic.id
            linked += 1
    if linked:
        db.flush()
    return linked


DUMP_COVERS_SINCE = datetime(2026, 11, 16)  # 0.72, the first version importing Dump Covers folders


def mark_dump_covers(db: Session) -> int:
    """One-time pass: variant covers 0.72/0.73 imported from Dump Covers folders (added since that release; hand-added
    covers of older versions stay unmarked and are never linked by name). Returns how many."""
    from sqlalchemy import update

    n = db.execute(update(VariantCover).where(VariantCover.origin.is_(None),
                                              VariantCover.added_at >= DUMP_COVERS_SINCE).values(origin="dump")
                   .execution_options(synchronize_session=False)).rowcount
    db.commit()
    return n or 0


def after_accept(db: Session, comic_id: int, source: str | Path | None) -> int:
    """After a Dump file was filed (committed): the alternate covers of the Dump series folder it came from join
    its series, and covers waiting for its number get linked. Never fails the accept. Returns covers moved."""
    comic = db.get(Comic, comic_id)
    if comic is None or source is None or comic.library is None or comic.library.is_dump \
            or comic.library.kind == KIND_BOOK:
        return 0
    moved = 0
    try:
        root = _dump_root(db)
        src = Path(source)
        folder = src.parent.parent if src.parent.name.lower() in ATTACHMENT_DIRS else src.parent
        if root is not None and _series_folder_ok(root, folder):
            moved = import_covers(db, comic, folder)
            if moved:
                from .organizer import _remove_empty_parents

                _remove_empty_parents(db, folder)
        if link_covers(db, comic):
            db.commit()
    except Exception:  # noqa: BLE001 - the comic is filed; the covers stay in the Dump for the next accept
        db.rollback()
        log.exception("Accept of comic %s: the alternate covers could not be added", comic_id)
    return moved


def unmarked_attachments(db: Session) -> list[int]:
    """Dump files in an ``Attachments`` folder not marked a special yet (filed by a version before this one):
    the startup re-proposes them. Database only."""
    from sqlalchemy import or_

    dump_ids = select(Library.id).where(Library.is_dump.is_(True))
    in_folder = or_(*(Comic.path.like(f"%/{name}/%") for name in sorted(ATTACHMENT_DIRS)))  # LIKE ignores case
    out = []
    for comic in db.scalars(select(Comic).where(of_libraries(db, dump_ids), Comic.special.is_(False),
                                                Comic.missing.is_(False), Comic.trashed.is_(False), in_folder)):
        if is_attachment(comic):
            out.append(comic.id)
    return out
