"""Library scanning.

Built for NAS hard drives: a scan only walks directories and ``stat``s files.
File contents are read solely for new or changed files (size/mtime differ),
and then only the bits needed: archive listing, ComicInfo.xml, the cover page
and 2 MiB for the quick hash.
"""

import errno
import json
import logging
import contextlib
import contextvars
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from pypdfium2 import PdfiumError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (COLLECTED_FORMATS, FMT_BOOK, FMT_STORY_ARC, FMT_TPB, FMT_UNKNOWN, FORMATS, KIND_AUDIOBOOK,
                     KIND_ARTICLE, KIND_BOOK, KIND_MANGA, KIND_PODCAST, KIND_VIDEO, KIND_WATCH, Comic, Library,
                     OrganizeItem, utcnow)
from . import (audiobooks, book_files, dump_strays, hashes, images, isbn_lookup, isbn_pages, kosync, library_disk, magazines,
               pages, podcasts, reading_places, sidecar, story_arc, unreadable, videos)
from . import isbn as isbn_svc
from . import issn as issn_svc
from . import kind_evidence, number_range, reading_direction, text_pdf, unzip
from .archive import COMIC_EXTS, ArchiveError, DamagedPages, MemberDamaged, PdfContainer, open_container
from .books import (ATTACHMENT_EXTS, BOOK_ARCHIVE_EXTS, BOOK_EXTS, BookError, BookInfo, bracket_year, file_ext, file_stem,
                    is_book_archive_name, normalize_isbn, palm_book,
                    placeholder_cover, read_book, strip_isbn)
from .comicinfo import parse_comicinfo
from .filename_parser import (ParsedName, bare_line, number_value, parse_filename, real_number, real_volume,
                              series_key, split_collection_line, split_omnibus, strip_omnibus)
from .formats import collection_line, detect_format, is_story_arc_name, manga_format
from .publishers import clean_name
from .library import (
    COMICINFO_MANGA,
    READ_AS_MANGA,
    assign_series,
    default_direction,
    detect_dump_manga,
    locked_fields,
    mark_unsure,
    save_sidecar,
    set_if_unlocked,
    set_tags,
    unsure_fields,
)

from .book_opf import with_record
from .book_readings import read_book_names
from .own_files import NAMES as OWN_NAMES
from .own_files import OWN_DIRS
from .person_names import no_person
from .volume_words import repeats_number

log = logging.getLogger(__name__)

# NAS housekeeping folders (Synology, QNAP, macOS, Windows) and our own trash.
SKIP_DIRS = {"@eaDir", "#recycle", "#snapshot", ".@__thumb", "@Recycle", "$RECYCLE.BIN",
             "System Volume Information", "__MACOSX", "_Trash", ".Trash", ".Trashes",
             "Variant covers",  # 0.29: a series' variant covers (services/variants.py), never comics
             # the users' own notes and files in every install language (services/own_files.py), never library content
             *OWN_DIRS}
# an in-place library is the user's own tree: the app made none of its folders, so a folder named like the app's own
# ("My notes", "Variant covers") is the user's content there; system and trash folders stay skipped
IN_PLACE_SKIP_DIRS = frozenset(SKIP_DIRS - OWN_DIRS - {"Variant covers"})


# at the top of the Dump the app makes none of its folders either: one of these names there ("Moje" is Polish for
# "mine") is the user's own, deeper it may have come along with a book or a series
DUMP_TOP_DIRS = SKIP_DIRS - IN_PLACE_SKIP_DIRS


def seen_folder(name: str) -> str:
    """The name for a folder the app makes for library files: never one the scans pass by, so a series called "My notes"
    or "Variant covers" does not vanish in a folder of that name."""
    return name + "_" if name in SKIP_DIRS else name


def skip_dirs_for(library) -> frozenset[str] | set[str]:
    return IN_PLACE_SKIP_DIRS if getattr(library, "in_place", False) else SKIP_DIRS


def passed_by(library, path: Path) -> bool:
    """A scan of the library never sees this path: it is in (or is) one of the folders above."""
    parts = path.parts[1:]
    if library is not None and library.is_dump:
        top = len(Path(library.path).parts) - 1
        if parts[top:top + 1] and parts[top] in DUMP_TOP_DIRS:
            parts = parts[:top] + parts[top + 1:]
    skip = skip_dirs_for(library)
    return any(part in skip for part in parts)


def _in_own_notes(library: Library, path: Path) -> bool:
    """A file in a folder at the top of the Dump that is named like the app's notes folder and holds notes of the app
    (moved there by hand): the files next to a note are its attachments."""
    top = Path(library.path)
    parts = path.parts[len(top.parts):]
    if len(parts) < 2 or parts[0] not in OWN_DIRS:
        return False
    folders = [top.joinpath(*parts[:i]) for i in range(1, len(parts))]
    return any((folder / names.note).is_file() for folder in folders for names in OWN_NAMES.values())


# the audiobook, video and podcast walks name folders without their library: the walk of an in-place library runs
# inside ``walk_rules`` so they skip only system and trash folders there (``walk_skip_dirs``)
_IN_PLACE_WALK: contextvars.ContextVar[bool] = contextvars.ContextVar("in_place_walk", default=False)


@contextlib.contextmanager
def walk_rules(library):
    token = _IN_PLACE_WALK.set(bool(getattr(library, "in_place", False)))
    try:
        yield
    finally:
        _IN_PLACE_WALK.reset(token)


def walk_skip_dirs() -> frozenset[str] | set[str]:
    return IN_PLACE_SKIP_DIRS if _IN_PLACE_WALK.get() else SKIP_DIRS


def own_place_dirs(library) -> frozenset[str]:
    """Own-notes folders the app wrote under an in-place library while it was still managed (``own_places``): never
    scanned as content (they hold the user's notes, now copied to the data folder on the next edit)."""
    if not getattr(library, "in_place", False):
        return frozenset()
    from sqlalchemy.orm import object_session

    from ..models import OwnPlace

    db = object_session(library)
    if db is None:
        return frozenset()
    root = library.path.rstrip("/") + "/"
    return frozenset(p for p in db.scalars(select(OwnPlace.path)) if p.startswith(root))


def is_comic_file(path: Path, exts: set[str] = COMIC_EXTS, library: Library | None = None) -> bool:
    """A file of one of ``exts`` (no hidden or macOS "._" files). With a library, its type is read the way
    that library reads it (``library_file_ext``); without one either reading counts (a quick pre-filter)."""
    if path.name.startswith((".", "._")):
        return False
    if library is not None:
        return library_file_ext(library, path.name) in exts
    return file_ext(path.name) in exts or path.suffix.lower() in exts


def library_file_ext(library: Library | None, name: str | Path) -> str:
    """The file type as a library sees it: e-book libraries and the Dump know double extensions ("Title.fb2.zip"
    is a zipped FB2 book); comic, manga and artbook libraries take the last suffix ("Title.fb2.zip" is a plain
    ZIP archive there, scanned as one)."""
    if library is None or library.is_dump or library.kind == KIND_BOOK:
        return file_ext(name)
    return Path(str(name)).suffix.lower()


# Plain documents count as books in the Dump only inside Dump/Books: elsewhere a "readme.txt" or an
# "info.html" next to a download is not a book.
DOC_EXTS = {".txt", ".rtf", ".docx", ".odt", ".html", ".htm"}

# Cover pictures that e-book managers keep next to the book (Calibre/Komga: Author/Title/Title.epub + cover.jpg +
# metadata.opf): part of the folder's layout, never an item of a Books library nor an attachment suggestion.
COVER_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
COVER_IMAGE_STEMS = {"cover", "folder", "thumb", "thumbnail", "poster"}


def is_cover_image(path: Path) -> bool:
    name = path.name.lower()
    if Path(name).suffix not in COVER_IMAGE_EXTS:
        return False
    return Path(name).stem in COVER_IMAGE_STEMS or name.startswith(("cover.", "cover-", "cover_"))


def library_exts(library: Library) -> set[str]:
    """File types a library holds: e-books (and the files that go with them) in a book library, comics
    elsewhere, both in the Dump."""
    if library.kind in (KIND_AUDIOBOOK, KIND_VIDEO, KIND_PODCAST, KIND_ARTICLE, KIND_WATCH) and not library.is_dump:
        # audiobooks, video courses, podcasts, articles and Watch later videos are rows of their own, never comic files
        return set()
    if library.is_dump:
        return COMIC_EXTS | BOOK_EXTS
    if library.kind == "magazine":  # issues as PDF, EPUB, comic archives or other e-book types
        return MAGAZINE_EXTS
    # 0.51: a Books library also holds books in comic archives (CBZ/CBR/CB7/CBT; a plain ZIP/RAR/7z is an attachment)
    return BOOK_EXTS | ATTACHMENT_EXTS | BOOK_ARCHIVE_EXTS if library.kind == KIND_BOOK else COMIC_EXTS


def is_library_file(library: Library, path: Path) -> bool:
    if not is_comic_file(path, library_exts(library), library):
        return False
    if library.is_dump and (audiobooks.in_area(library, path) or videos.in_area(library, path)
                            or podcasts.in_area(library, path)):
        return False  # a PDF booklet or a ZIP inside Dump/Audiobooks (or Dump/Videos) belongs to it, never a comic
    if library.is_dump and _in_own_notes(library, path):
        return False
    if library.kind == KIND_BOOK and not library.is_dump and is_cover_image(path):
        return False
    if library.is_dump and file_ext(path.name) in DOC_EXTS:
        try:
            parts = path.relative_to(library.path).parts
        except ValueError:
            return False
        return len(parts) > 1 and DUMP_KIND_FOLDERS.get(parts[0].lower()) == KIND_BOOK
    if library.is_dump and path.suffix.lower() == ".pdb":
        return palm_book(path)  # a program's debug symbols have the same file type
    return True


def library_files(library: Library, root: Path, unlisted: set[str] | None = None,
                  others: Callable[[Path], None] | None = None) -> Iterable[tuple[Path, os.stat_result]]:
    roots = [root]
    if library.is_dump and root == Path(library.path):
        roots += [top for name in sorted(DUMP_TOP_DIRS) if (top := root / name).is_dir() and not top.is_symlink()]
    skip, own = skip_dirs_for(library), own_place_dirs(library)
    return ((p, st) for start in roots
            for p, st in walk_comics(start, library_exts(library), skip=skip, skip_paths=own, unlisted=unlisted,
                                     others=others)
            if is_library_file(library, p))


def walk_comics(root: Path, exts: set[str] = COMIC_EXTS, *, skip=None,
                skip_paths: frozenset[str] = frozenset(),
                unlisted: set[str] | None = None,
                others: Callable[[Path], None] | None = None) -> Iterable[tuple[Path, os.stat_result]]:
    """``unlisted``: gets the folders and files that could not be looked at (no permission, an I/O error): what is there
    is unknown, not gone (``_shielded``). ``others`` is told the files of other types."""
    skip = SKIP_DIRS if skip is None else skip
    unlisted = set() if unlisted is None else unlisted
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.name.startswith(".") or entry.name in skip:
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.path not in skip_paths:
                                stack.append(Path(entry.path))
                        elif entry.is_file():
                            if is_comic_file(Path(entry.name), exts):
                                yield Path(entry.path), entry.stat()
                            elif others is not None:
                                others(Path(entry.path))
                    except OSError as exc:
                        if exc.errno not in (errno.ENOENT, errno.ELOOP):  # gone since the listing, a link to itself
                            log.debug("Cannot look at %s: %s", entry.path, exc)
                            unlisted.add(entry.path)
        except (FileNotFoundError, NotADirectoryError) as exc:
            log.warning("Cannot list %s: %s", current, exc)
        except OSError as exc:
            log.warning("Cannot list %s: %s", current, exc)
            unlisted.add(str(current))


def _shielded(path: str, unlisted: set[str]) -> bool:
    """``path`` or a folder above it could not be looked at: whether it is still there is unknown (the same rule as a
    library move's, ``library_move._shielded``)."""
    return bool(unlisted) and (path in unlisted or any(str(p) in unlisted for p in Path(path).parents))


def library_for_path(libraries: list[Library], path: Path) -> Library | None:
    best: Library | None = None
    for lib in libraries:
        root = Path(lib.path)
        if path == root or root in path.parents:
            if best is None or len(str(root)) > len(best.path):
                best = lib
    return best


ATTACHMENT_DIRS = {"attachments", "attachment", "extras"}  # services/dump_extras.py: a series folder's extras
DUMP_KIND_FOLDERS = {"manga": "manga", "artbooks": "artbook", "artbook": "artbook", "books": "book", "book": "book",
                     "comics": "comic", **{name: "magazine" for name in magazines.DUMP_FOLDERS}}
# what a Magazines library holds (plain documents and loose archives/pictures are no issue)
MAGAZINE_EXTS = (COMIC_EXTS | BOOK_EXTS) - {".txt", ".rtf", ".docx", ".odt", ".html", ".htm", ".zip", ".rar", ".7z",
                                             ".tar"}
# an issue number as comics write it ("#1", "001"): "Example's Art of War 001" is an issue, not a book of art
_ISSUE_MARK = re.compile(r"#\s?\d|(?<!\d)0(?!07)\d\d(?!\d)")
ARTBOOK_WORDS = re.compile(r"\bart\s*of\b|\bart\s*-?\s*books?\b|\bconcept\s+art\b|\bartworks?\b|\bthe\s+art\b", re.I)


def artbook_name(stem: str) -> bool:
    """Artbook words in a file name without an issue number."""
    return bool(ARTBOOK_WORDS.search(stem)) and not _ISSUE_MARK.search(stem)


def content_kind(library: Library, path: Path) -> str:
    """comic | manga | artbook | book | magazine — the library's kind, or for Dump the hint folder
    (Dump/Manga, Dump/Artbooks, Dump/Books, Dump/Comics, Dump/Magazines), e-book file types and artbook words in the
    file name."""
    if not library.is_dump:
        return library.kind
    try:
        parts = path.relative_to(library.path).parts
    except ValueError:
        parts = ()
    if len(parts) > 1 and parts[0].lower() in DUMP_KIND_FOLDERS:
        return DUMP_KIND_FOLDERS[parts[0].lower()]
    if file_ext(path.name) in BOOK_EXTS - {".pdf"}:  # an EPUB/MOBI/FB2 is a book; a PDF is a comic unless Dump/Books says so
        return KIND_BOOK
    if artbook_name(path.stem):
        return "artbook"
    return "comic"


def _in_dump_manga(library: Library, path: Path) -> bool:
    return library.is_dump and content_kind(library, path) == "manga"


# a file-name "series" that is only a number or a volume/chapter marker ("001", "Vol. 01", "v02", "Chapter 5")
_NUMBER_ONLY = re.compile(r"^\s*(?:vol(?:ume)?\.?|v|ch(?:apter)?\.?|#)?\s*\d+(?:\.\d+)?\s*$", re.IGNORECASE)


def _folder_hints(library: Library, path: Path) -> tuple[str | None, str | None, int | None]:
    """(publisher, series, year) guessed from 'Publisher/Series (Year)/file'."""
    try:
        parts = list(path.relative_to(library.path).parts[:-1])
    except ValueError:
        return None, None, None
    if library.is_dump and parts and parts[0].lower() in DUMP_KIND_FOLDERS:
        parts = parts[1:]
    if library.is_dump and parts and parts[-1].lower() in ATTACHMENT_DIRS:
        parts = parts[:-1]  # "Series/Attachments/file": the series folder names it (dump_extras.py)
    if not parts:
        return None, None, None
    parsed = parse_filename(parts[-1] + ".cbz", folder=True)  # a 2-4 letter dummy type, so it is stripped like a real one
    series = parsed.series or None
    publisher = parts[-2] if len(parts) >= 2 else None
    return publisher, series, parsed.year


# --- files still being copied ----------------------------------------------------------------------------------
# A big copy into the library or the Dump creates many files at once and fills them one by one (a scan must
# not read hundreds of still empty files and store "not a zip file" errors for them). Scans
# and watcher batches leave such files alone, without a row and without an error, and remember them; the
# scheduler hands each one to a scan_paths job once it has stayed the same for COPY_QUIET_SECONDS.
COPY_QUIET_SECONDS = 60
COPY_FORGET_SECONDS = 24 * 3600  # an empty file nobody fills: stop looking (the watcher still reports a change)
_copying: dict[str, tuple[float, tuple[int, float]]] = {}  # path -> (first seen, (size, mtime) at the last look)
_copying_lock = threading.Lock()


def changed_lately(st: os.stat_result, now: float | None = None, *, touched: bool = False,
                   within: float | None = None) -> bool:
    """The file was changed within the quiet period (``within`` seconds), by its date. A date in the future (a device
    with a wrong clock or time zone) says nothing about now: then the change time decides, which the file system sets
    itself at every write. ``touched``: the change time counts for every file (before a move: a copy tool may have set
    the source's old date already)."""
    now = time.time() if now is None else now
    within = COPY_QUIET_SECONDS if within is None else within
    # a little ahead of now is a write too: the clock of a network share is never exactly this machine's
    return abs(now - st.st_mtime) < within or ((touched or st.st_mtime > now) and abs(now - st.st_ctime) < within)


def still_being_written(st: os.stat_result, now: float | None = None, *, empty: bool = True) -> bool:
    """A file changed within the quiet period, or an empty one (created, its bytes not written yet). ``empty`` False:
    an empty file counts only while it is new, for the kinds of many files: a track whose copy never came is left out
    and never hides its audiobook, course or podcast."""
    return changed_lately(st, now) or (st.st_size == 0 and (empty or changed_lately(st, now, touched=True)))


def note_copying(path: Path, st: os.stat_result) -> None:
    with _copying_lock:
        first = _copying.get(str(path), (time.time(), None))[0]
        _copying[str(path)] = (first, (st.st_size, st.st_mtime))


def copies_done(now: float | None = None) -> list[str]:
    """Paths noted while being written that are complete now: not empty, unchanged since the last look and quiet
    for COPY_QUIET_SECONDS. They leave the list (gone files and long-empty ones too); the rest stay."""
    now = time.time() if now is None else now
    done: list[str] = []
    with _copying_lock:
        for path, (first, last) in list(_copying.items()):
            try:
                st = os.stat(path)
            except OSError:
                del _copying[path]
                continue
            look = (st.st_size, st.st_mtime)
            if not still_being_written(st, now) and look == last:
                done.append(path)
                del _copying[path]
            elif now - first > COPY_FORGET_SECONDS:
                del _copying[path]
            else:
                _copying[path] = (first, look)
    return sorted(done)


def process_file(db: Session, library: Library, path: Path, st: os.stat_result, *, force: bool = False,
                 regroup: bool = True, row: Comic | None = None) -> Comic:
    """Reads one new or changed file into its row. ``regroup=False``: the caller links the folder's book files
    (``book_files.regroup``) once after a batch, instead of once per file. ``row``: the comic this file is (a
    trash restore reviving its row with changes not written yet), instead of the row found by path.

    0.40: nothing is flushed before the file is read, the caller's pending changes included: the session's
    autoflush is off until ``_writing`` (after the read). A caller that already wrote in its transaction holds
    SQLite's write lock anyway, so callers flush nothing before calling this."""
    own = _AUTOFLUSH not in db.info
    if own:
        db.info[_AUTOFLUSH] = db.autoflush
        db.autoflush = False
    try:
        return _process_file(db, library, path, st, force=force, regroup=regroup, row=row)
    finally:
        if own and _AUTOFLUSH in db.info:
            db.autoflush = db.info.pop(_AUTOFLUSH)


def _process_file(db: Session, library: Library, path: Path, st: os.stat_result, *, force: bool, regroup: bool,
                  row: Comic | None) -> Comic:
    comic = row if row is not None else db.scalar(select(Comic).where(Comic.path == str(path)))
    if comic is not None and row is None and not db.is_modified(comic):
        # The row may be hours old in a long job: re-read it so edits made meanwhile
        # (locked fields, trash) are seen. Raises if the comic was deleted in between. (0.40: not over the
        # caller's own changes not written yet, e.g. refresh_comic's "pending": they were flushed here before.)
        db.refresh(comic)
    if comic is not None and row is None and comic.trashed:
        # a hidden item of an in-place library (its trash item holds the file's own place): it stays hidden, nothing
        # read, no second row for the same file (a normal trash item's row points into the trash folder instead)
        return comic
    if (
        comic is not None
        and not force
        and not comic.missing
        and comic.file_size == st.st_size
        and abs(comic.file_mtime - st.st_mtime) < 1
        and not comic.read_pending  # 0.40: the last read failed because of this machine: read again
        and not unzip.no_longer_to_unpack(db, comic)  # 0.32: a placeholder ZIP to read as a plain file now
    ):
        return comic

    qhash = images.quick_hash(path)
    if (comic is not None and not force and comic.missing and not comic.trashed
            and comic.file_size == st.st_size and abs(comic.file_mtime - st.st_mtime) < 1
            and comic.quick_hash == qhash and not comic.read_pending):
        # the same file is back (a share mounted again, a folder renamed back, a false "missing"): nothing in it
        # changed, so the row is found again without opening the archive or re-deriving its metadata
        comic.missing = False
        _writing(db)
        if regroup:
            book_files.regroup(db, library, path.parent)
        return comic
    if comic is None:
        # A file moved/renamed outside the app keeps its id, progress and metadata.
        comic = db.scalar(
            select(Comic).where(Comic.missing.is_(True), Comic.trashed.is_(False), Comic.quick_hash == qhash).limit(1)
        ) or _vanished_row(db, qhash, st.st_size)
        if comic is not None:
            log.info("Re-attached moved file %s -> %s", comic.path, path)
            if comic.book_id is not None and comic.library_id != library.id:
                book_files.detach(comic)  # its book stayed in the other library
            comic.path = str(path)
            if library.in_place and comic.file_size == st.st_size and not comic.read_pending:
                # an in-place library has no sidecar to carry the metadata along: the same bytes under a new name
                # keep everything the database holds (series, number, title, ComicVine match, the user's edits);
                # the new name is never parsed again
                comic.library_id, comic.library, comic.missing = library.id, library, False
                comic.file_name = path.name
                comic.file_ext = library_file_ext(library, path.name)
                comic.file_mtime = st.st_mtime
                _writing(db)
                if regroup:
                    book_files.regroup(db, library, path.parent)
                return comic
        else:
            comic = Comic(path=str(path), library_id=library.id, added_at=utcnow(), original_mtime=st.st_mtime)
            db.add(comic)
    comic.library_id = library.id
    comic.library = library
    comic.missing = False
    comic.file_name = path.name
    comic.file_ext = library_file_ext(library, path.name)
    comic.file_size = st.st_size
    comic.file_mtime = st.st_mtime
    # a library file changed outside the app (another tagger, a repack): the hashes of the version it replaced
    # stay in its history, so a copy of that version arriving in Dump is still recognised
    changed = comic.id is not None and comic.quick_hash != qhash and not library.is_dump
    previous = (comic.full_hash, comic.content_hash) if changed else None
    if comic.quick_hash != qhash:
        if comic.id is not None:
            pages.drop_caches(comic.id)  # other bytes, perhaps with the date of the old ones (which name the cache)
        comic.full_hash = None
        comic.ko_hash = None  # KOReader's id of the old bytes
    comic.quick_hash = qhash
    comic.ko_hash = comic.ko_hash or kosync.id_for(library, path)
    comic.error = None
    comic.read_pending = False
    if comic.preview_json:  # new or changed file: page previews are built again by the page_previews job
        from .previews import forget

        forget(comic)
    comic.content_hash = None  # set again while the contents are read
    # 0.40: no flush here. The row is written only once the file is read (_read_contents -> _writing): a flush
    # here took SQLite's write lock for the whole archive read (> 30 s for a solid CBR on a slow NAS HDD), and every
    # other writer (an accept, a user's edits, the other lanes) waited for it or failed with "database is locked"

    try:
        _read_contents(db, library, comic, path)
        unreadable.clear_after_scan(comic)  # 0.39: read: out of "Unreadable files" (a page-level failure stays)
    except (ArchiveError, BookError, OSError, IndexError, ValueError) as exc:
        unreadable.drop_stale(comic)  # a failure recorded for another version of the file is not this one's
        if isinstance(exc, OSError) and not unreadable.is_read_error(exc):
            # 0.40: this machine, not the file (no room for the cover on the thumbnails disk, too many open files,
            # no memory, no write permission on a cache, the file moved away by an accept meanwhile): no error kept
            # for good, nothing listed; the next scan reads it again (``read_pending``)
            comic.read_pending = True
            comic.page_count = comic.page_count or 0
            log.warning("Cannot read %s now (%s: %s); it is read again at the next scan", path,
                        type(exc).__name__, exc)
        else:
            _read_failed(comic, path, st, exc)
    except Exception as exc:  # noqa: BLE001 - one broken file must not stop the scan
        log.exception("Unexpected error reading %s", path)
        unreadable.drop_stale(comic)
        comic.error = f"{type(exc).__name__}: {exc}"[:500]
        if unreadable.is_read_error(exc) and not changed_lately(st, within=120):
            # 0.39: a decoder's own error (Deflate64, LZMA, a short 7z, a CRC) is a read failure too
            unreadable.record(comic, comic.error, where=unreadable.SCAN, set_error=True)
    _writing(db)  # after a read that failed before _writing: the row (and a new one's id) is written now
    if comic.content_hash is None:
        hashes.clear_content(comic)  # unreadable: no content hash until the file changes again
    if previous is not None:
        old_full, old_content = previous
        hashes.remember(db, comic.id, hashes.SHA256, old_full, "changed")
        if old_content != comic.content_hash:
            hashes.remember(db, comic.id, hashes.PAGES, old_content, "changed")
    assign_series(db, comic, library)
    db.flush()
    save_sidecar(db, comic)
    if regroup:
        book_files.regroup(db, library, path.parent)
    return comic


def _vanished_row(db: Session, qhash: str, size: int) -> Comic | None:
    """The row of a file that moved while its row was not marked missing yet - an accept
    cut short between the move and its commit (a container stop, a power loss), or a file moved by hand from one
    library to another that is scanned first. Without it the moved file got a new row (file-name metadata, no
    progress) and the old row went missing. Same strong match as the re-attach of a missing row (quick hash: size and
    the first and last MiB; the size again), and only a row whose file is gone from a library folder that is there
    and not empty: never the row of a copy that still exists, never one of a share that vanished (its rows stay as
    they are; the scan's unmounted guard keeps them from going missing)."""
    for comic in db.scalars(select(Comic).where(Comic.missing.is_(False), Comic.trashed.is_(False),
                                                Comic.quick_hash == qhash, Comic.file_size == size).limit(20)):
        old = Path(comic.path)
        library = db.get(Library, comic.library_id) if comic.library_id else None
        try:
            if old.exists() or library is None:
                continue
            root = Path(library.path)
            if root not in old.parents or not root.is_dir() or next(root.iterdir(), None) is None:
                continue  # outside its library, or the library folder is gone or empty (an unmounted share)
        except OSError:
            continue
        return comic
    return None


def _read_failed(comic: Comic, path: Path, st: os.stat_result, exc: BaseException) -> None:
    """The file itself could not be read (or is still being copied): ``error`` set, as before 0.39 (the comic
    is not offered until the file reads); a read error of a file at rest is listed with its stamp."""
    comic.error = str(exc)[:500]
    if changed_lately(st, within=120):  # most likely still being copied: its last write brings it back here
        log.info("Cannot read %s yet (changed moments ago, probably still being copied): %s", path, exc)
    else:
        log.warning("Cannot read %s: %s", path, exc)
        if unreadable.is_read_error(exc):  # 0.39: listed with its file stamp, not read again on its own
            unreadable.record(comic, exc, where=unreadable.SCAN, sniff=True, set_error=True)
    comic.page_count = comic.page_count or 0


def _restore_original_hash(db: Session, comic: Comic, side: dict | None) -> None:
    """The original SHA-256 kept in the sidecar comes back after a database loss."""
    value = (side or {}).get("original_sha256")
    if isinstance(value, str) and len(value) == 64 and comic.id is not None:
        hashes.remember(db, comic.id, hashes.SHA256, value, "import")


def _likely_cover(comic: Comic, side: dict | None, locked: set[str], count: int) -> int:
    """The cover page as far as it is known before ComicInfo.xml is read: the sidecar's, the user's (locked),
    else the first page. The rule itself is applied in ``_read_contents``."""
    if side and isinstance(side.get("cover_page"), int) and 0 <= side["cover_page"] < count:
        return side["cover_page"]
    if "cover_page" in locked and isinstance(comic.cover_page, int):
        return max(0, min(comic.cover_page, count - 1))
    return 0


def _read_together(container, names: list[str]) -> dict[str, bytes]:
    """Several members in one pass (``read_many``), without the damaged ones; empty when that fails, so each is read
    on its own instead."""
    try:
        return container.read_many(names, {})
    except ArchiveError as exc:
        log.debug("One-pass read of %s failed (%s), reading members one by one", container.path, exc)
        return {}


COVER_TRIES = 4


def _cover_data(container, names: list[str], cover: int, fetched: dict[str, bytes],
                broken: set[int] = frozenset()) -> tuple[int, bytes]:
    """(page, its bytes) for the cover picture: the cover page, or, when that one is damaged, the next page that can be
    read and is not ``broken``. A file with one damaged page is no unreadable file. Of a solid archive only the pages
    read already are tried (every other one costs a whole pass)."""
    if isinstance(container, PdfContainer):
        nearby = range(container.page_count())
    else:
        nearby = [i for i, name in enumerate(names) if name in fetched] if container.solid else range(len(names))
    failure: Exception | None = None
    for i in [j for j in dict.fromkeys((cover, *nearby)) if j not in broken][:COVER_TRIES]:
        try:
            if isinstance(container, PdfContainer):
                return i, container.render(i, 900)
            return i, fetched.get(names[i]) or container.read(names[i])
        except (ArchiveError, PdfiumError) as exc:
            failure = failure or exc
    raise failure or ArchiveError("None of the pages can be read")


def _store_cover(comic: Comic, path: Path, names: list[str], fetched: dict[str, bytes], shown: int,
                 data: bytes) -> bytes:
    """Stores the cover picture made of page ``shown``; when its picture is broken (cut short, no picture at all) the
    archive is opened once more for the next page. Returns the bytes used."""
    broken: set[int] = set()
    while True:
        try:
            pages.store_cover(comic, data)
            break
        except Exception as exc:
            if isinstance(exc, images.ImageTooLarge) or not unreadable.is_read_error(exc) or len(broken) + 1 >= COVER_TRIES:
                raise
            broken.add(shown)
            try:
                with open_container(path) as container:
                    shown, data = _cover_data(container, names, comic.cover_page, fetched, broken)
            except ArchiveError:
                raise exc from None
    if shown != comic.cover_page:
        unreadable.record(comic, DamagedPages([comic.cover_page, *broken]), where=unreadable.SCAN)
    return data


def _read_member(container, name: str) -> bytes | None:
    """A member the comic can do without: None when it is damaged."""
    try:
        return container.read(name)
    except MemberDamaged as exc:
        log.warning("%s: %s", container.path, exc)
        return None


def _renumber_without_first(db: Session, comic: Comic, side: dict | None, locked) -> None:
    """Indexes saved while an XML page 0 still counted as a page move down by one (never below 0)."""
    from ..models import ReadProgress

    if "cover_page" in locked and comic.cover_page > 0:
        comic.cover_page -= 1
    if side and isinstance(side.get("cover_page"), int) and side["cover_page"] > 0:
        side["cover_page"] -= 1
    # 0.40: changed on the rows (written with the comic after the read), not by an UPDATE in the middle of it
    for progress in db.scalars(select(ReadProgress).where(ReadProgress.comic_id == comic.id, ReadProgress.page > 0)):
        progress.page -= 1
    log.info("%s: page numbers saved with the XML page 0 moved by one (cover, reading progress)", comic.path)


_AUTOFLUSH = "_scan_autoflush"  # Session.info key: the session's autoflush while _read_contents reads the file


def _read_contents(db: Session, library: Library, comic: Comic, path: Path) -> None:
    """0.40: reads the file BEFORE anything is written. The session does not flush while the sidecar, the archive
    (page list, ComicInfo.xml, the cover) or the e-book is read; ``_writing`` ends that, right after the slow part,
    and the rest (cover file, metadata, tags, series) is one short write the caller commits."""
    own = _AUTOFLUSH not in db.info  # process_file turned it off already
    if own:
        db.info[_AUTOFLUSH] = db.autoflush
        db.autoflush = False
    try:
        _read_contents_now(db, library, comic, path)
    finally:
        if own and _AUTOFLUSH in db.info:
            db.autoflush = db.info.pop(_AUTOFLUSH)


def _writing(db: Session) -> None:
    """The file is read: from here on the row is written (a new row gets its id, the cover file needs it)."""
    if _AUTOFLUSH in db.info:
        db.autoflush = db.info.pop(_AUTOFLUSH)
    db.flush()


def _read_contents_now(db: Session, library: Library, comic: Comic, path: Path) -> None:
    locked = locked_fields(comic)
    pages_before = comic.page_count or 0
    # a file already in a library (a row before this read) keeps the name forms it came in with: newer file-name
    # forms apply to new files and to the Dump only (filename_parser ``new_forms``, magazines ``stored_reading``)
    new_forms = library.is_dump or comic.id is None
    try:  # the page list this row had: an XML page 0 kept in it means indexes stored by 0.38 or older
        previous_names = json.loads(comic.pages_json or "[]") if comic.id is not None else []
    except ValueError:
        previous_names = []
    # The sidecar (a small JSON next to the file) is read first, so the cover it names is the
    # one rendered now — otherwise the archive would be opened a second time for the cover.
    # An in-place library has no sidecar of the app's: the database is its sidecar. A row read before (a file changed,
    # renamed or moved outside the app) keeps what a sidecar would have kept, from its own stored values.
    side = sidecar.build(comic, library.kind) if library.in_place and comic.id is not None else sidecar.read(path)
    # 0.31: a ZIP in the Dump holding comics or books waits for the dump_unzip job instead (services/unzip.py)
    if unzip.wants_unpack(db, library, comic, path, side):
        _writing(db)  # the ZIP's directory is read: its placeholder cover is stored under the row's id
        unzip.mark_pending(comic, path)
        return
    if comic.unpack_status in ("pending", "failed"):  # no longer to unpack (setting off, linked to a book): a file
        comic.unpack_status = comic.unpack_note = None
    # 0.51: a book in a comic archive (CBZ/CBR/CB7/CBT) is read page by page like a comic, below
    magazine = magazines.applies(library, path)  # an EPUB/MOBI issue is read like an e-book
    kept = magazines.stored_reading(comic, library) if magazine else None
    if (content_kind(library, path) == KIND_BOOK and not is_book_archive_name(path.name)) \
            or (magazine and file_ext(path.name) in BOOK_EXTS - {".pdf"}):
        hashes.clear_content(comic)  # e-books and attachments have no pages to compare
        if (book_files.is_attachment_type(path.name) or book_files.marker_attachment(db, library, path)) \
                and (book_files.applies(library) or library.is_dump):
            # in Dump/Books too: a ZIP there is a book's attachment, never an e-book to open
            # (services/dump_attachments.py)
            _read_attachment(db, comic, path, side)
        else:
            _read_book(db, library, comic, path, side, new_forms=new_forms)
        book_files.apply_sidecar(comic, side)
        _restore_original_hash(db, comic, side)
        if magazine:
            magazines.apply_scan(comic, library, path, side, locked_fields(comic), kept)
            # the magazine's ISSN from the EPUB's identifiers / masthead (services/issn.py)
            issn_svc.apply(comic, issn_svc.epub(path) if file_ext(path.name) in (".epub", ".kepub") else [])
        return
    with open_container(path) as container:
        pdf_meta: dict[str, str] = {}
        pdf_text = ""
        pdf_pages: list[str] = []  # the text of its first and last pages
        fetched: dict[str, bytes] = {}
        if isinstance(container, PdfContainer):
            names: list[str] = []
            count = container.page_count()
            info = None
            pdf_meta = container.metadata()
            pdf_pages = isbn_svc.pdf_pages(container)
            pdf_text = " ".join(pdf_pages[:4])
            hashes.clear_content(comic)
            if text_pdf.wants_sample(library, path):  # 1.3: a lone Dump PDF may be a book (services/text_pdf.py)
                sample = text_pdf.sample(container)
                comic.pdf_page_chars, comic.pdf_page_images = sample.chars, sample.images
                kind_evidence.store(comic, look=text_pdf.look(container, path.name, sample))
        else:
            names = container.page_names()
            count = len(names)
            hashes.set_content(comic, container, names)  # from the directory already read: no extra access
            info_name = container.find_member_ci("ComicInfo.xml")
            # three inside pages of a volume that may be a manga (services/kind_evidence.py)
            inside = [names[i] for i in text_pdf.sample_pages(count)] \
                if kind_evidence.wants_look(library, path, count) else []
            # a manga made of webtoon strips reads left to right: one inside page tells (reading_direction.py)
            strips = library.kind == KIND_MANGA and comic.page_width is None and "reading_direction" not in locked
            if container.solid and count:
                # A RAR/7z is decompressed from the start for every read: ComicInfo.xml and the likely cover
                # come out of one pass. Only a ComicInfo.xml naming another front cover costs a second one.
                guess = _likely_cover(comic, side, locked, count)
                # 0.39: page 0 comes along in the same pass (an XML "page" 0 is left out below), and so does
                # the page after the guess (a stored cover index counts without that XML page)
                wanted = (info_name, names[0], names[guess], names[min(guess + 1, count - 1)], *inside,
                          pages.middle_sample(names) if strips else None)
                fetched = _read_together(container, list(dict.fromkeys(n for n in wanted if n)))
            raw = (fetched.get(info_name) or _read_member(container, info_name)) if info_name else None
            info = parse_comicinfo(raw) if raw else None
            if strips and count and not (info and (info.rtl or info.manga is False)) \
                    and (size := pages.strip_size(container, names, fetched)) is not None:
                comic.page_width, comic.page_height = size
            if library.is_dump:  # "None" also forgets what an earlier version of the file looked like
                kind_evidence.store(comic, look=kind_evidence.inside_look(container, inside, fetched)
                                    if inside and not (info and info.rtl) else None)
        dropped_first = False
        if names and not isinstance(container, PdfContainer):
            # 0.39: an XML/HTML document stored as page 0 is no page. Decided BEFORE any stored cover index
            # is applied: the user's (locked) and the sidecar's cover index count without it (that is how they
            # were saved), only ComicInfo's FrontCover counts the archive's own list and is translated below.
            first = fetched.get(names[0]) if container.solid else _read_member(container, names[0])
            if first is not None:
                fetched[names[0]] = first
                if images.looks_like_text(first):
                    log.info("%s: %s is not an image but text; not counted as a page", path, names[0])
                    if info is None and b"<comicinfo" in first[:512].lower():
                        info = parse_comicinfo(first)
                    if previous_names == names:
                        # The same file read by 0.38 or older, with this XML page counted: the
                        # user's cover, the sidecar's and the reading progress count it too. Moved once to the
                        # new numbering (the same images); the sidecar is rewritten below with the new index.
                        _renumber_without_first(db, comic, side, locked)
                        pages_before -= 1
                    names = names[1:]
                    count = len(names)
                    dropped_first = True
                    hashes.set_content(comic, container, names)
        for _attempt in range(4):
            if count == 0:
                raise ArchiveError("No pages (images) in the file")
            comic.pages_json = json.dumps(names)
            comic.page_count = count
            if "cover_page" not in locked:
                front = info.cover_index if info and info.cover_index is not None else None
                if front is not None and dropped_first:
                    front = max(0, front - 1)  # ComicInfo numbers the archive's pages, the XML one included
                comic.cover_page = front if front is not None and front < count else 0
            if side and isinstance(side.get("cover_page"), int) and 0 <= side["cover_page"] < count:
                comic.cover_page = side["cover_page"]
            comic.cover_page = min(comic.cover_page, count - 1)
            shown, cover_data = _cover_data(container, names, comic.cover_page, fetched)
            if isinstance(container, PdfContainer) or not images.looks_like_text(cover_data):
                break
            # 0.39: an XML/HTML document named like an image is no page: it leaves the page list (a ComicInfo.xml
            # stored that way is the file's metadata), and the next page is the cover
            log.info("%s: %s is not an image but text; not counted as a page", path, names[shown])
            if info is None and b"<comicinfo" in cover_data[:512].lower():
                info = parse_comicinfo(cover_data)
            names = [n for n in names if n != names[shown]]
            count = len(names)
            hashes.set_content(comic, container, names)
    _writing(db)  # the archive is closed: the short write starts here
    reading_places.fit_pages(db, comic, pages_before)  # another file on disk, with fewer pages
    cover_data = _store_cover(comic, path, names, fetched, shown, cover_data)
    comic.cover_hash = images.dhash(cover_data)
    try:
        comic.cover_width, comic.cover_height = images.open_image(cover_data).size  # file quality, free here
    except Exception:  # noqa: BLE001
        comic.cover_width = comic.cover_height = None

    parsed = parse_filename(path.name, new_forms=new_forms)
    f_publisher, f_series, f_year = _folder_hints(library, path)
    if magazine:
        f_publisher = None  # "<Title>/<Year>/file": a magazine's folders never name its publisher

    # Priority (lowest -> highest): folders, file name, ComicInfo.xml, sidecar.
    # set_if_unlocked never touches fields the user corrected by hand.
    series = parsed.series
    if f_series and (not series or _NUMBER_ONLY.match(series)):
        # "Batman (2016)/001.cbz", "Berserk/Vol. 01.cbz": the folder names the series, the file only the number
        parsed = parse_filename(f"{f_series} {path.name}", new_forms=new_forms)
        series = parsed.series if parsed.series and not _NUMBER_ONLY.match(parsed.series) else f_series
    values = {
        "series_name": series or path.stem,
        "number": parsed.number,
        "volume": parsed.volume,
        "year": parsed.year or f_year,
        "title": parsed.title,
        # a publisher folder first; else "(Publisher, 1951)" in the name. An in-place library is the user's own
        # tree, not the app's {publisher}/{series} layout: its folders never name the publisher
        "publisher_name": parsed.publisher if library.in_place else (f_publisher or parsed.publisher),
    }
    if parsed.month:  # "Title_001_195211": the cover month (only a name that says one sets it)
        values["month"] = parsed.month
    kind = content_kind(library, path)
    if kind in ("comic", "artbook") and text_pdf.scanned_as_book(db, library, path, comic, pdf_text):
        kind = KIND_BOOK  # 1.3: a Dump PDF with text on its pages, or a catalogue's book (services/text_pdf.py)
    book_author = None
    if kind == KIND_BOOK:  # 0.51: a book in a comic archive is named like a book (author, title), not like an issue
        from .book_authors import KnownPeople

        reading = read_book_names(with_record(BookInfo(source="filename"), path), file_stem(path.name),
                                  folders=_book_folder_hints(library, path), known=KnownPeople(db, but=comic.id))
        named = reading.named
        values = {"series_name": reading.series or reading.title or path.stem, "number": reading.number, "volume": None,
                  "year": named["year"], "title": reading.title, "publisher_name": named["publisher"]}
        book_author = reading.authors or None
    if info:
        values.update({k: v for k, v in {
            "series_name": info.series, "number": info.number, "volume": info.volume,
            "year": info.year, "month": info.month, "title": info.title,
            "publisher_name": info.publisher, "summary": info.summary,
        }.items() if v not in (None, "")})
    if side:
        values.update({k: v for k, v in {
            "series_name": side.get("series"), "number": real_number(side.get("number")),
            "volume": real_volume(side.get("volume")),
            "year": side.get("year"), "month": side.get("month"), "title": side.get("title"),
            "publisher_name": side.get("publisher"), "summary": side.get("summary"),
        }.items() if v not in (None, "")})
        if isinstance(side.get("edition_line"), str) and side["edition_line"].strip() and not comic.edition_line:
            comic.edition_line = side["edition_line"].strip()[:512]  # filed in its run under the run's name
    if pdf_meta:
        _pdf_hints(values, pdf_meta, artbook=kind == "artbook", dated=not magazine)
    if kind not in ("artbook", KIND_BOOK) and values.get("series_name"):
        if bare_line(values["series_name"]) and parsed.series and not bare_line(parsed.series) \
                and series_key(parsed.series).startswith(series_key(values["series_name"])):
            # 0.56: ComicInfo "Marvel Masterworks" alone is no series; the file name has the character
            values["series_name"] = parsed.series
        # 0.52: "X Epic Collection: <subtitle>" from ComicInfo or a sidecar: the line is the series, the subtitle
        # the book's title (the file name is split by parse_filename already); 0.56: "Daredevil Masterworks" is
        # "Marvel Masterworks: Daredevil" (unless the publisher is known and is not Marvel)
        line, number, title = split_collection_line(values["series_name"], values.get("publisher_name"))
        if line and line != values["series_name"]:
            values["series_name"] = line
            values["number"] = values.get("number") or number
            values["title"] = values.get("title") or title
        # 0.67: "Omnibus" from ComicInfo or a sidecar ("X Omnibus", "X Omnibus Vol. 2") is the format, not
        # part of the series name: the omnibus joins the series of its TPBs, as the file-name parser does
        name, number, omnibus_name = split_omnibus(values["series_name"])
        if omnibus_name:
            values["series_name"] = name
            values["number"] = values.get("number") or number
    else:
        omnibus_name = False
    if not library.is_dump and comic.series_id and comic.series_name and values.get("series_name") \
            and values["series_name"] != comic.series_name \
            and (split_collection_line(comic.series_name)[0] == values["series_name"] or bare_line(comic.series_name)
                 or strip_omnibus(comic.series_name) == values["series_name"]):
        # 0.52: a library comic filed under the old, unsplit name stays in its series on a rescan (no automatic
        # move between series); Admin -> Libraries -> Tidy series names proposes the merge (0.56: or the split of a
        # series named only "Marvel Masterworks"; 0.67: or the rename of an "X Omnibus" series)
        values["series_name"] = comic.series_name
    if library.is_dump or not comic.series_id:  # a library comic's series stays as it is filed (no move on a rescan)
        _drop_year_tail(values)
    if kind in ("comic", "manga") and repeats_number(values["title"], values["number"], values["series_name"]):
        values["title"] = comic.title  # "v01", "Volume 4": nothing the number does not say
    filed = (comic.number, comic.number_kind) if not new_forms else (None, None)
    for field, value in values.items():
        if field not in locked:
            setattr(comic, field, value)
    if "number" not in locked:
        comic.number_value = number_value(comic.number)
    if kind == KIND_BOOK:
        comic.number_kind = "issue" if comic.number else "none"
    elif comic.number and comic.number == filed[0] and filed[1] in ("vol", "chapter"):
        comic.number_kind = filed[1]  # the older name forms may not know the word that said so ("Tome 05")
    else:
        comic.number_kind = parsed.number_kind if parsed.number else ("issue" if comic.number else "none")
    if new_forms and "number" not in locked:  # a rescan keeps the range the file came in with
        comic.number_last = _range_end(comic.number, parsed, side) if kind != KIND_BOOK else None

    if library.is_dump:  # read anew: what an earlier read or proposal said is forgotten
        kind_evidence.store(comic, **{READ_AS_MANGA: None, COMICINFO_MANGA: True if info and info.manga else None})
    comic.file_direction = reading_direction.of_file(info, file_stem(path.name), parsed.series,
                                                     comic.page_width, comic.page_height)
    if "reading_direction" not in locked:
        comic.reading_direction = "rtl" if (info and info.rtl) else default_direction(library, comic)
        # the sidecar only records the direction the comic had where it was scanned (Dump, a comics folder);
        # it wins only when the user chose it, so manga moved into a manga library read right to left
        if side and side.get("reading_direction") in ("ltr", "rtl") and "reading_direction" in (side.get("locked_fields") or []):
            comic.reading_direction = side["reading_direction"]

    if "format" not in locked and kind in ("artbook", KIND_BOOK):
        comic.format = FMT_BOOK  # 0.28: an artbook's format is "book", like an e-book's (0.51: a CBZ book's)
    elif "format" not in locked and kind == "comic" and is_story_arc_name(path.name):
        comic.format = FMT_STORY_ARC  # only the name makes a story arc
    elif "format" not in locked:
        # "unknown" in a sidecar is no choice: it was written while the file could not be read (a partial copy);
        # a story arc is the name's (or the user's, locked) choice, never a sidecar's
        side_format = (side or {}).get("format")
        if side_format not in FORMATS or side_format in (FMT_UNKNOWN, FMT_STORY_ARC):
            side_format = None
        if side_format == FMT_TPB and "format" not in ((side or {}).get("locked_fields") or []) \
                and (parsed.format_hint == "omnibus" or omnibus_name):
            side_format = "omnibus"  # 0.70: a sidecar written while the app took the series' TPB format for it
        comic.format = manga_format(side_format, kind == "manga") or detect_format(
            page_count=comic.page_count,
            # 0.67: "Omnibus" taken off the ComicInfo / sidecar series name still says the format
            filename_hint=parsed.format_hint or ("omnibus" if omnibus_name else None),
            comicinfo_format=info.format if info else None,
            number=comic.number,
            number_kind=comic.number_kind,
            manga=kind == "manga",
            line=collection_line(path.name),
            pack=bool(comic.number_last),
        )

    if info:
        if info.creators and "creators" not in locked:
            comic.creators_json = json.dumps(info.creators, ensure_ascii=False)
        set_tags(db, comic, info.tags)
    if book_author and "creators" not in locked and not (info and info.creators):
        comic.creators_json = json.dumps({"author": book_author}, ensure_ascii=False)
    # 0.31: ComicInfo.xml <GTIN> / Notes / Summary, a PDF's first and last pages (text read above)
    printed = isbn_pages.own(pdf_pages, comic.number_value)
    isbn_svc.apply(comic, [(i, "comicinfo") for i in isbn_svc.comicinfo(info)] + [(i, "pdf") for i in printed.isbns],
                   others=printed.others)
    comic.isbn_checked = True
    if "language" not in locked:
        _detect_language(comic, library, path, side, comicinfo=info.language if info else None, pdf_text=pdf_text)

    if side:
        _apply_sidecar(db, comic, side)
    else:
        if comic.meta_status not in ("matched", "volume"):
            # ComicVine does not catalogue artbooks — match them by hand if needed; a book (0.51: in a comic
            # archive) waits for the book fill like an e-book (library.settle_book_meta)
            comic.meta_status = "skipped" if kind == "artbook" else "pending"
            comic.meta_source = "comicinfo" if info else ("pdf" if pdf_meta else "filename")
        if info and info.cv_issue_id and not comic.cv_issue_id:
            comic.cv_issue_id = info.cv_issue_id

    detect_dump_manga(db, comic, library)
    if comic.format == FMT_STORY_ARC:
        story_arc.read_list(comic, force=True)  # the .txt next to it lists the issues inside

    # manga volumes collect chapters and artbooks collect nothing — only comics get the OCR pass
    if comic.format in COLLECTED_FORMATS and kind == "comic":
        if comic.collected_status in ("na", None):
            comic.collected_status = "pending"
    elif "collected" not in locked:
        comic.collected_status = "na"
    if kind == KIND_BOOK:  # 0.51: a CBZ book's link to another book (a format linked by hand) waits in book_ref
        book_files.apply_sidecar(comic, side)
    if magazine:  # title, issue number, cover date and specials (services/magazines.py)
        book_files.apply_sidecar(comic, side)
        magazines.apply_scan(comic, library, path, side, locked_fields(comic), kept)
        # the magazine's ISSN from the PDF info and the first pages read above (XMP only when they name
        # none); a comic archive has none (services/issn.py)
        issn_svc.apply(comic, issn_svc.from_pdf_scan(pdf_meta, pdf_text, path) if pdf_meta or pdf_text
                       or path.suffix.lower() == ".pdf" else [])
    elif library.is_dump:
        _dump_magazine(db, comic, path, pdf_meta, pdf_text)


def _range_end(number: str | None, parsed: ParsedName, side: dict | None) -> str | None:
    """The last number of a file that holds a range ("c001-010") and whose first one is ``number``: the sidecar's,
    else the file name's. A number the user typed says it all: the name adds no range to it."""
    if side and number and real_number(side.get("number")) == number:
        kept = number_range.parse(f"{number}-{side.get('number_last')}")
        if kept or "number" in (side.get("locked_fields") or []):
            return kept[1] if kept else None
    return parsed.last if parsed.number == number else None


def _dump_magazine(db: Session, comic: Comic, path: Path, pdf_meta: dict[str, str], pdf_text: str) -> None:
    """A Dump file outside Dump/Magazines that is a magazine by its name is an issue from the first read (no list of
    collected issues, no ComicVine: services/magazines.py). An ISSN in the text read above is kept as a hint of the
    kind (services/kind_evidence.py)."""
    from .kind_evidence import owner_chose, store

    if pdf_text or pdf_meta:
        store(comic, issn=next((i for text in [*pdf_meta.values(), pdf_text] for i in issn_svc.find_all(text)), None))
    if magazines.magazine_library(db) is None:
        return
    item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)) if comic.id is not None else None
    guess = None if owner_chose(item) else magazines.hint(db, comic)
    if guess is not None and magazines.decides(guess, comic):
        magazines.read_as_issue(comic)
        issn_svc.apply(comic, issn_svc.from_pdf_scan(pdf_meta, pdf_text, path) if path.suffix.lower() == ".pdf" else [])


def _drop_year_tail(values: dict) -> None:
    """E.g. "Doodle Diary Vol. 2 (2019).pdf" with that name as its PDF title: a series name ending
    in its own year "(2019)" loses it; the year is the series' start year already (else the Dump would show "(2019) (2019)")."""
    name, year = values.get("series_name"), values.get("year")
    if isinstance(name, str) and year and (m := re.search(r"\s*\(\s*(\d{4})\s*\)\s*$", name)) \
            and str(year) == m.group(1) and name[:m.start()].strip():
        values["series_name"] = name[:m.start()].strip()


def _book_folder_hints(library: Library, path: Path) -> tuple[str | None, str | None]:
    """(author, series) from the folders: 'Books/Author/Series/file' or 'Books/Author/file'."""
    try:
        parts = list(path.relative_to(library.path).parts[:-1])
    except ValueError:
        return None, None
    if library.is_dump and parts and parts[0].lower() in DUMP_KIND_FOLDERS:
        parts = parts[1:]
    if parts and parts[-1].lower() in ATTACHMENT_DIRS:
        parts = parts[:-1]  # "Book/Attachments/x.pdf": an attachments folder is no series
    if not parts:
        return None, None
    if len(parts) == 1:
        return parts[0], None
    return parts[-2], parts[-1]


def _read_attachment(db: Session, comic: Comic, path: Path, side: dict | None) -> None:
    """A file that goes with a book (ZIP, MP3, JPG, ...): never opened, a placeholder cover with its type."""
    _writing(db)
    book_files.prepare_attachment(comic, path)
    if side:
        if side.get("locked_fields"):
            comic.locked_fields_json = json.dumps(sorted(set(side["locked_fields"])))
        if isinstance(side.get("original_mtime"), (int, float)) and side["original_mtime"] > 0:
            comic.original_mtime = float(side["original_mtime"])  # the date it first came in, kept in the sidecar
        if side.get("original_name") and not comic.original_name:
            comic.original_name = str(side["original_name"])[:512]
    cover = placeholder_cover(file_stem(path.name), file_ext(path.name).lstrip(".").upper())
    pages.store_cover(comic, cover)
    comic.cover_hash = images.dhash(cover)
    comic.cover_width, comic.cover_height = 480, 720


def _read_book(db: Session, library: Library, comic: Comic, path: Path, side: dict | None, *,
               new_forms: bool = True) -> None:
    """An e-book: metadata and the cover come from the file (books.py), never from ComicVine.
    A book without a series is its own series (named after the title), like a one-shot.
    ``new_forms`` (a new file, the Dump): a year in brackets in the file name wins over the dates inside the file
    (a PDF's creation date, an EPUB's edition date), and an EPUB's original-publication date over its edition
    date; a file already in a library keeps the order it was read with."""
    locked = locked_fields(comic)
    pages_before = comic.page_count or 0
    info = with_record(read_book(path), path)
    comic.pages_json = json.dumps(info.spine)
    comic.page_count = max(info.page_count, 1)
    comic.text_chars = info.text_chars  # an e-book's estimated pages (services/book_pages.py)
    from . import book_cover_images

    if book_cover_images.chosen(comic) is not None:  # the picture the user chose from the EPUB stays its cover
        info.cover = book_cover_images.file_cover(comic, info.cover)
    else:
        comic.cover_page = 0
    magazine = magazines.applies(library, path)
    if magazines.is_site_tag(info.title):
        info.title = None  # "downmagaz.net" is no title
    # a magazine's folder is its title, no author or cycle ("Magazines/Linux Magazine/2024")
    folders = _book_folder_hints(library, path) if not magazine else (None, None)
    from .book_authors import KnownPeople, book_names, clean_names

    # the names of the metadata, the file name and the folders, read together (services/book_readings.py)
    reading = read_book_names(info, file_stem(path.name), folders=folders, known=KnownPeople(db, but=comic.id))
    named, title, guesses = reading.named, reading.title, reading.unsure - locked
    # 0.79: never one entry holding several people; the one rule for every source of authors
    authors = clean_names(db, reading.authors, publisher=info.publisher or named["publisher"],
                          hint=" ".join(x for x in (path.name, title) if x))
    if "creators" in guesses - unsure_fields(comic) and not all(map(no_person, book_names(comic))):
        authors = book_names(comic)  # a row read before knows its authors (the AI, a catalogue): no guess replaces them
        title = comic.title if "title" in guesses - unsure_fields(comic) and comic.title else title
        guesses = set()
    cover = info.cover or placeholder_cover(title, ", ".join(authors) or None)

    # Priority (lowest -> highest): folders, file name, the book's own metadata, metadata.opf beside it, sidecar.
    values: dict = {
        "series_name": reading.series or title,
        "number": reading.number,
        "volume": None,
        "year": (bracket_year(file_stem(path.name)) or info.original_year or info.year or named["year"])
        if new_forms else (info.year or named["year"]),
        "title": title,
        # Anna's Archive names carry it; no quotes, contact data or legal form
        "publisher_name": clean_name(info.publisher or named["publisher"]) or None,
    }
    if info.description:
        values["summary"] = info.description
    if side:
        values.update({k: v for k, v in {
            "series_name": side.get("series"), "number": real_number(side.get("number")),
            "volume": real_volume(side.get("volume")),
            "year": side.get("year"), "month": side.get("month"), "title": side.get("title"),
            "publisher_name": side.get("publisher"), "summary": side.get("summary"),
        }.items() if v not in (None, "")})
    # a shop slug or junk metadata title gets a real one, Helion's ". eBook. Pdf" goes, the edition and a
    # cycle the title or name shows come out (services/book_titles.py); never a field locked here or in the sidecar
    from .book_titles import scan_fix

    side_locked = set(locked) | set((side or {}).get("locked_fields") or [])
    # a magazine issue is named by magazines.apply_scan, never as a book
    edition = scan_fix(db, comic, path.name, values, authors, side_locked) or named.get("edition") if not magazine else None
    if edition and not comic.edition and "edition" not in side_locked:  # 0.77: the user's edit (also "none") stays
        comic.edition = edition
    # 0.30: an ISBN in a name ("Title (9780000000019)") is the book's ISBN, not part of its title or series
    name_isbn = named.get("isbn")
    for key in ("series_name", "title"):
        if isinstance(values.get(key), str):
            values[key], found = strip_isbn(values[key])
            name_isbn = name_isbn or found
    # 0.31: the book's metadata first, then its name, then its copyright pages (services/isbn.py)
    candidates = isbn_svc.book_candidates(file_ext(path.name), info, name_isbn)
    _writing(db)  # 0.40: the book is read (metadata, cover, copyright pages): the short write starts here
    reading_places.fit_pages(db, comic, pages_before)
    online, comic.cover_source = isbn_lookup.cover_for_scan(comic, info.cover)  # 0.56
    if online is not None:
        pages.store_cover(comic, online)  # the file's cover stays the file's (width/height/hash below)
    else:
        pages.store_cover(comic, cover)
    comic.cover_hash = images.dhash(cover)
    try:
        comic.cover_width, comic.cover_height = images.open_image(cover).size
    except Exception:  # noqa: BLE001
        comic.cover_width = comic.cover_height = None
    isbn_svc.apply(comic, candidates, others=isbn_svc.printed_others(info))
    comic.isbn_checked = True
    if library.is_dump or not comic.series_id:  # a library comic's series stays as it is filed (no move on a rescan)
        _drop_year_tail(values)
    for field, value in values.items():
        if field not in locked:
            setattr(comic, field, value)
    if "number" not in locked:
        comic.number_value = number_value(comic.number)
    comic.number_kind = "issue" if comic.number else "none"

    if "language" not in locked:  # a user's language ("manual") is locked: never read again
        # 0.79: several declared languages, or one the body text clearly contradicts: the text decides
        _detect_language(comic, library, path, side, declared=info.languages or [info.language],
                         kind=info.source, text=info.text_language, title=info.title)
    if "reading_direction" not in locked:
        comic.reading_direction = "ltr"
        if side and side.get("reading_direction") in ("ltr", "rtl") and "reading_direction" in (side.get("locked_fields") or []):
            comic.reading_direction = side["reading_direction"]
    if "format" not in locked:
        comic.format = FMT_BOOK
    if authors and "creators" not in locked:
        comic.creators_json = json.dumps({"author": authors}, ensure_ascii=False)
    elif "creators" not in locked and all(map(no_person, book_names(comic))):
        comic.creators_json = "{}"  # "Unknown author" of an older reading
    else:
        guesses |= unsure_fields(comic) & {"creators"}
    if values["title"] != title:
        guesses.discard("title")  # a better name than the guess (``scan_fix``, the sidecar)
    mark_unsure(comic, guesses)
    if side:
        _apply_sidecar(db, comic, side)
    else:
        # ComicVine does not catalogue books: the file name and the AI fill them in (0.29), or nothing more is
        # asked ("skipped"); library.settle_book_meta decides for the Books library
        comic.meta_status = "pending" if library.kind == KIND_BOOK or library.is_dump else "skipped"
        comic.meta_source = info.source
    if "collected" not in locked:
        comic.collected_status = "na"


def _detect_language(comic: Comic, library: Library, path: Path, side: dict | None, **found) -> None:
    """The language by what this read found (``language.decide``: no extra disk reads); OCR is a separate job for the
    rest. The sidecar's and the row's own value count as earlier evidence, one the user locked in the sidecar as his."""
    from .language import MANUAL, decide

    try:
        folders = list(path.relative_to(library.path).parts[:-1])
    except ValueError:
        folders = []
    side = side or {}
    source = MANUAL if "language" in (side.get("locked_fields") or []) else side.get("language_source") or "sidecar"
    language = decide(name=path.stem, folders=folders, library=library.name, isbn=comic.isbn,
                      publisher=comic.publisher_name,
                      earlier=[(side.get("language"), source), (comic.language, comic.language_source)], **found)
    if language:
        comic.language, comic.language_source = language


_JUNK_TITLE = re.compile(r"^(untitled|microsoft word|document|\d+|[\w-]+\.(indd|docx?|pdf))", re.I)


def _pdf_date_year(value: str | None) -> int | None:
    m = re.match(r"^D?:?(\d{4})", value or "")
    year = int(m.group(1)) if m else None
    return year if year and 1950 <= year <= 2100 else None


def _pdf_hints(values: dict, meta: dict[str, str], *, artbook: bool, dated: bool = True) -> None:
    """PDF document info fills gaps: a real Title (artbooks: becomes the series name),
    Author as publisher for artbooks, the creation year (``dated``; never a magazine's: it is no cover date)."""
    title = meta.get("Title", "")
    good_title = title and len(title) > 3 and not _JUNK_TITLE.match(title)
    if good_title:
        if artbook:
            values["series_name"] = title
        elif not values.get("title"):
            values["title"] = title
    if artbook and meta.get("Author") and not values.get("publisher_name"):
        values["publisher_name"] = meta["Author"][:255]
    if dated and not values.get("year"):
        values["year"] = _pdf_date_year(meta.get("CreationDate"))


def _apply_sidecar(db: Session, comic: Comic, side: dict) -> None:
    cv = side.get("comicvine") or {}
    comic.cv_issue_id = cv.get("issue_id")
    comic.cv_volume_id = cv.get("volume_id")
    comic.cv_url = cv.get("url")
    comic.meta_status = side.get("match") or ("matched" if cv else "pending")
    comic.meta_source = "sidecar"
    if side.get("creators"):
        creators = side["creators"]
        # a book's sidecar of an older build ("Surname", "Given", ...) read with the one rule, unless a
        # user locked the names
        if comic.format == FMT_BOOK and isinstance(creators, dict) and "creators" not in (side.get("locked_fields") or []):
            from .book_authors import clean_names

            for role in ("author", "writer"):
                if isinstance(creators.get(role), list) and creators[role]:
                    creators = {**creators, role: clean_names(db, creators[role], publisher=comic.publisher_name,
                                                              hint=comic.file_name) or creators[role]}
        comic.creators_json = json.dumps(creators, ensure_ascii=False)
    if isinstance(side.get("tags"), dict):
        # the app's own record: tags as the user kept them, each with who added it (services/tag_links.py); a sidecar
        # of an older version does not say: the same guess as the migration of a database (tag_links.legacy_manual)
        from .tag_links import SIDECAR_KEY, legacy_manual
        from .tags import tag_key

        names = [n for n in side["tags"].get("tag") or [] if isinstance(n, str)]
        recorded = side.get(SIDECAR_KEY)
        if isinstance(recorded, list):
            auto = {tag_key(n) for n in recorded if isinstance(n, str)}
        else:
            locks = side.get("locked_fields") if isinstance(side.get("locked_fields"), list) else []
            books = comic.library is not None and comic.library.kind == "book"
            auto = {tag_key(n) for n in names if not legacy_manual(n, locks, books=books)}
        set_tags(db, comic, side["tags"], curated=True, auto_keys=auto, recorded=isinstance(recorded, list))
    col = side.get("collected") or None
    if col and col.get("status") in ("found", "manual"):
        comic.collected_status = col["status"]
        comic.collected_json = json.dumps(col.get("issues") or [], ensure_ascii=False)
        comic.collected_source = col.get("source")
        comic.collected_raw = col.get("text")
        if isinstance(col.get("sources"), list) and col["sources"]:  # 0.46: an AI web search's pages
            comic.collected_sources_json = json.dumps(col["sources"], ensure_ascii=False)
    given = {field for field in ("title", "creators") if side.get(field)}
    marked = side.get("unsure_fields") if isinstance(side.get("unsure_fields"), list) else []
    mark_unsure(comic, (unsure_fields(comic) - given) | (given & set(marked)))  # a guess stays one, its own values do not
    if side.get("locked_fields"):
        comic.locked_fields_json = json.dumps(sorted(set(side["locked_fields"])))
    if isinstance(side.get("original_mtime"), (int, float)) and side["original_mtime"] > 0:
        comic.original_mtime = float(side["original_mtime"])  # the date it first came in, kept in the sidecar
    if side.get("original_name") and not comic.original_name:
        comic.original_name = str(side["original_name"])[:512]
    side_isbn = side.get("isbn") if isinstance(side.get("isbn"), dict) else None
    if side_isbn and normalize_isbn(side_isbn.get("value")):  # 0.31: the ISBN kept next to the file
        comic.isbn = normalize_isbn(side_isbn["value"])
        source = side_isbn.get("source")
        comic.isbn_source = source if source in isbn_svc.SOURCES else None
        others = [normalize_isbn(v) for v in side_isbn.get("alternates") or [] if isinstance(v, str)]
        others = [o for o in dict.fromkeys(others) if o and o != comic.isbn][:isbn_svc.MAX_ALTERNATES]
        comic.isbn_alternates = json.dumps(others) if others else None
    if isinstance(side.get("book_type"), str) and not comic.book_type:  # 0.53: still a type of the admin's list
        from .book_types import sidecar_value, type_list

        comic.book_type = sidecar_value(side, type_list(db))
    side_quality = side.get("quality") if isinstance(side.get("quality"), dict) else None
    if side_quality:  # 0.59: the user's quality label and default version (services/book_versions.py)
        from .book_versions import OWNER_LABELS

        if side_quality.get("label") in OWNER_LABELS and not comic.quality_owner:
            comic.quality_owner = side_quality["label"]
        if side_quality.get("default") is True:
            comic.version_default = True
    if side.get("special") is True and not comic.special:
        comic.special = True  # 0.29: marked a special by a user (a rescan after a database loss keeps it)
    if isinstance(side.get("cover_page"), int) and 0 <= side["cover_page"] < comic.page_count:
        if comic.cover_page != side["cover_page"]:
            comic.cover_page = side["cover_page"]
    _restore_original_hash(db, comic, side)


# A forced scan saves where it is after this many re-read files (one small DB write), so a restart resumes there
FORCE_CHECKPOINT_EVERY = 25


def scan_library(db: Session, library: Library, *, progress: Callable[[str], None] | None = None,
                 force: bool = False, resume_after: str | None = None,
                 checkpoint: Callable[[str], None] | None = None) -> dict:
    """Reads new and changed files (``force``: every file again). Files are walked in path order, so a forced
    scan cut short by a restart goes on after ``resume_after`` (the last path it finished): files up to it are
    only checked for changes, like a normal scan. ``checkpoint(path)`` is told the last finished path every
    ``FORCE_CHECKPOINT_EVERY`` re-read files and at the end."""
    audiobooks.retry_moves(db)  # an interrupted move that waited for its library: finished before the folders are read
    root = Path(library.path)
    stats = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    if not root.is_dir() or library_disk.away(db, library):
        log.warning("Library %s: the disk of its folder %s is not there — skipped", library.name, root)
        stats["skipped"] = True
        return stats
    stats = _scan_kind(db, library, root, stats, progress=progress, force=force, resume_after=resume_after,
                       checkpoint=checkpoint)
    library_disk.remember(db, library)
    db.commit()
    return stats


def _let_through(exc: Exception) -> None:
    """The scan job stepping aside (the app stops) is no failure of what it was reading."""
    from ..jobs import JobStopped, JobYielded

    if isinstance(exc, (JobYielded, JobStopped)):
        raise exc


def _scan_kind(db: Session, library: Library, root: Path, stats: dict, *, progress, force: bool,
               resume_after: str | None, checkpoint) -> dict:
    """``scan_library`` by the library's kind: files, or whole folders (audiobooks, courses, podcasts, ...)."""
    if library.kind == KIND_AUDIOBOOK and not library.is_dump:
        return _units(audiobooks.scan_library(db, library, progress=progress, force=force), "audiobooks")
    if library.kind == KIND_VIDEO and not library.is_dump:  # video courses
        return _units(videos.scan_library(db, library, progress=progress, force=force), "videos")
    if library.kind == KIND_PODCAST and not library.is_dump:  # podcasts
        return _units(podcasts.scan_library(db, library, progress=progress, force=force), "podcasts")
    if library.kind == KIND_ARTICLE and not library.is_dump:  # saved articles (folders; the inbox goes to a job)
        from . import articles

        got = articles.scan_library(db, library, progress=progress, force=force)
        got["articles"] = got.get("new_or_changed", 0)
        return got
    if library.kind == KIND_WATCH and not library.is_dump:  # Watch later videos (folders with watch.json)
        from . import watch_later

        got = watch_later.scan_library(db, library, progress=progress, force=force)
        got["watch_later"] = got.get("new_or_changed", 0)  # not "videos": that key counts video courses
        return got
    stats = _scan_files(db, library, root, stats, progress=progress, force=force, resume_after=resume_after,
                        checkpoint=checkpoint)
    # Dump/Audiobooks, whole books at a time. Also when the comic part looked unmounted but the
    # Audiobooks folder is there (the share is mounted then; scan_root keeps its own unmounted guard)
    if library.is_dump and (not stats.get("skipped") or audiobooks.dump_folder(library) is not None):
        try:
            got = audiobooks.scan_dump(db, library, progress=progress)
            stats["audiobooks"] = got.get("new_or_changed", 0)
            stats["copying_audiobooks"] = got.get("copying_units", 0)
        except Exception as exc:  # noqa: BLE001 - the comic part of the Dump scan is done; log and go on
            _let_through(exc)
            db.rollback()
            log.warning("Dump audiobooks not scanned: %s", exc)
    if library.is_dump and (not stats.get("skipped") or videos.dump_folder(library) is not None):
        try:  # Dump/Videos, whole courses at a time (the same guard as the audiobooks')
            got = videos.scan_dump(db, library, progress=progress)
            stats["videos"] = got.get("new_or_changed", 0)
            stats["copying_videos"] = got.get("copying_units", 0)
        except Exception as exc:  # noqa: BLE001
            _let_through(exc)
            db.rollback()
            log.warning("Dump video courses not scanned: %s", exc)
    if library.is_dump and (not stats.get("skipped") or podcasts.dump_folder(library) is not None):
        try:  # Dump/Podcasts, whole podcasts at a time (the same guard)
            got = podcasts.scan_dump(db, library, progress=progress)
            stats["podcasts"] = got.get("new_or_changed", 0)
            stats["copying_podcasts"] = got.get("copying_units", 0)
        except Exception as exc:  # noqa: BLE001
            _let_through(exc)
            db.rollback()
            log.warning("Dump podcasts not scanned: %s", exc)
    return stats


def _units(stats: dict, kind: str) -> dict:
    """A library of audiobooks, courses or podcasts: what it added and what still waits for a copy to end, under the
    keys the scan job names per kind ("audiobooks", "copying_audiobooks", ...)."""
    stats[kind] = stats.get("new_or_changed", 0)
    stats["copying_" + kind] = stats.pop("copying_units", 0)
    return stats


# what a scan needs to know of every file of a library (``_scan_files``): a few hundred bytes per file. The rows
# themselves hold every text of the item (20 KB and more), so only the ones it changes are loaded
_KNOWN = (Comic.id, Comic.path, Comic.missing, Comic.trashed, Comic.file_size, Comic.file_mtime, Comic.read_pending,
          Comic.unpack_status, Comic.format, Comic.companion_mtime)
MARK_CHUNK = 200  # rows marked missing per transaction


def _set_missing(db: Session, ids: list[int]) -> int:
    """These rows are missing from now on. Commits every ``MARK_CHUNK`` rows."""
    marked = 0
    for i in range(0, len(ids), MARK_CHUNK):
        for comic in db.scalars(select(Comic).where(Comic.id.in_(ids[i:i + MARK_CHUNK]), Comic.missing.is_(False))):
            comic.missing = True
            marked += 1
        db.commit()
    return marked


def _scan_files(db: Session, library: Library, root: Path, stats: dict, *, progress, force: bool,
                resume_after: str | None, checkpoint) -> dict:
    known = {row.path: row for row in db.execute(select(*_KNOWN).where(Comic.library_id == library.id)
                                                 .execution_options(yield_per=2000))}
    unlisted: set[str] = set()
    strays = dump_strays.Strays(library) if library.is_dump else None
    found: list[tuple[str, int, float]] = sorted(
        (str(p), st.st_size, st.st_mtime)
        for p, st in library_files(library, root, unlisted, strays.see if strays else None))
    # only rows that point at a file now count (trashed and missing ones have none
    # here): trashed Dump rows must not make an emptied Dump look unmounted and skip its scan
    live = sum(1 for row in known.values() if not row.trashed and not row.missing)
    if not found and live > library_disk.FEW_KNOWN:
        # An empty mount point (NAS share not mounted yet) must not wipe the library.
        log.warning("Library %s looks unmounted (no files, %d known) — skipped", library.name, live)
        stats["skipped"] = True
        return stats
    found_paths = {path for path, _size, _mtime in found}
    if unlisted:  # a permission, a share answering with errors: unknown is not missing
        stats["errors"] += len(unlisted)
        log.warning("Library %s: %d folder(s) or file(s) could not be read, the files known there are not marked "
                    "missing: %s", library.name, len(unlisted), ", ".join(sorted(unlisted)[:5]))
    gone = [row.id for path, row in known.items()
            if path not in found_paths and not row.missing and not _shielded(path, unlisted)]
    if gone and library_disk.away(db, library):  # the disk went away while its folders were read
        log.warning("Library %s: its disk went away during the scan — skipped", library.name)
        stats["skipped"] = True
        return stats
    stats["missing"] += _set_missing(db, gone)
    if strays:
        strays.save(db)
    db.commit()
    del found_paths, gone

    folders: set[Path] = set()  # Books library: folders whose files are linked once, after the loop
    since_checkpoint, last_done = 0, None
    for i, (path_str, size, mtime) in enumerate(found, 1):
        stats["seen"] += 1
        # re-read in this forced scan already (before a restart): only a changed file is read again
        force_this = force and (resume_after is None or path_str > resume_after)
        before = known.get(path_str)
        unchanged = before is not None and not before.missing and before.file_size == size \
            and abs(before.file_mtime - mtime) < 1 and not before.read_pending \
            and not (before.unpack_status and unzip.no_longer_to_unpack(db, db.get(Comic, before.id)))
        if unchanged and not force_this:
            if story_arc.list_changed(before):  # one stat per story arc: its .txt list changed on its own
                try:
                    comic = db.get(Comic, before.id)
                    if comic is not None and story_arc.read_list(comic):
                        save_sidecar(db, comic)
                    db.commit()
                except Exception as exc:  # noqa: BLE001
                    log.warning("Cannot read the story arc list of %s: %s", path_str, exc)
                    db.rollback()
            continue
        path = Path(path_str)
        try:
            st = path.stat()  # as it is now: the folders were read before the first file
        except OSError as exc:  # moved or deleted since: the next scan knows
            log.warning("Skipping %s: %s", path, exc)
            stats["errors"] += 1
            continue
        if still_being_written(st):  # read once the copy is complete (copies_done -> scan_paths)
            note_copying(path, st)
            stats["copying"] = stats.get("copying", 0) + 1
            continue
        if progress:
            progress(f"{library.name}: {path.name} ({i}/{len(found)})")
        if force_this and checkpoint and last_done and since_checkpoint >= FORCE_CHECKPOINT_EVERY:
            checkpoint(last_done)
            since_checkpoint = 0
        try:
            comic = process_file(db, library, path, st, force=force_this, regroup=False)
        except Exception as exc:  # noqa: BLE001 - vanished file, undecodable name, deleted row: skip, never stop the scan
            log.warning("Skipping %s: %s", path, exc)
            db.rollback()
            stats["errors"] += 1
            continue
        stats["new_or_changed"] += 1
        if comic.error or comic.read_pending:
            stats["errors"] += 1
        if book_files.applies(library):
            folders.add(path.parent)
        db.commit()
        if force_this:
            last_done, since_checkpoint = path_str, since_checkpoint + 1
    if force and checkpoint and found:
        checkpoint(found[-1][0])
    _regroup_folders(db, library, folders)
    if book_files.repair(db, library):  # formats/attachments of a book that went missing take its place
        db.commit()
    return stats


def _regroup_folders(db: Session, library: Library, folders: Iterable[Path]) -> None:
    """``book_files.regroup`` once per folder a batch touched (database only); one failing folder is logged."""
    for folder in sorted(folders):
        try:
            book_files.regroup(db, library, folder)
            db.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning("Cannot link the book files in %s: %s", folder, exc)
            db.rollback()


class DatabaseLocked(RuntimeError):
    """SQLite answered "database is locked" (another writer held it past the busy timeout): not a problem of the
    file, so a batch stops and its remaining paths are queued again (0.32: before, a file whose
    busy timeout ran out was dropped from a watcher batch while a long write held the database)."""


def is_locked_error(exc: BaseException) -> bool:
    from sqlalchemy.exc import OperationalError

    text = str(getattr(exc, "orig", exc)).lower()
    return isinstance(exc, OperationalError) and ("locked" in text or "busy" in text)


def _process_quietly(db: Session, library: Library, path: Path, st: os.stat_result,
                     folders: dict[int, tuple[Library, set[Path]]], ids: list[int] | None = None) -> bool:
    """process_file for the watcher: one bad file is logged and skipped, the batch goes on. The file's folder is
    noted in ``folders`` (Books libraries) for one regroup after the batch. A locked database is not the file's
    fault: DatabaseLocked (the caller stops and queues the rest again). ``ids``: the comic's id is added to it."""
    if still_being_written(st):  # still being copied: read once it is complete (copies_done -> scan_paths)
        note_copying(path, st)
        return False
    try:
        comic = process_file(db, library, path, st, regroup=False)
        if ids is not None and comic is not None and comic.id is not None:
            ids.append(comic.id)
        if book_files.applies(library):
            folders.setdefault(library.id, (library, set()))[1].add(path.parent)
        return True
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        if is_locked_error(exc):
            raise DatabaseLocked(str(exc)) from exc
        log.warning("Skipping %s: %s", path, exc)
        return False


def _is_gone(path: Path) -> bool:
    """Nothing is at ``path``. A path that cannot be looked at (its folder cannot be read) is not gone."""
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass
    return False


def _known_at(db: Session, paths: list[Path]) -> list[int]:
    """The rows not marked missing that point at one of these paths or into them (a gone folder). By the index of
    the paths (LIKE would read the whole table, and ignores case: "batman/" is not "Batman/")."""
    texts = list(dict.fromkeys(str(p).rstrip("/") for p in paths))
    ids: dict[int, None] = {}
    files: set[str] = set()
    for i in range(0, len(texts), 500):
        for row in db.execute(select(Comic.id, Comic.path, Comic.missing).where(Comic.path.in_(texts[i:i + 500]))):
            files.add(row.path)
            if not row.missing:
                ids[row.id] = None
    for text in texts:
        if text not in files:  # no file of that name: a folder
            inside = Comic.path > text + "/", Comic.path < text + chr(ord("/") + 1)
            ids.update(dict.fromkeys(db.scalars(select(Comic.id).where(*inside, Comic.missing.is_(False)))))
    return list(ids)


def _mark_gone(db: Session, library: Library, paths: list[Path], stats: dict) -> None:
    """The files and folders of one library that are gone, in one pass. Commits."""
    if library_disk.away(db, library):  # the watcher must not mark a vanished share's rows missing either
        log.warning("Library %s: its disk is not there, %d path(s) not marked missing", library.name, len(paths))
        stats["unmounted"] = True
        return
    ids = _known_at(db, paths)
    stats["missing"] += _set_missing(db, ids)
    stats.setdefault("ids", []).extend(ids)
    if ids and book_files.repair(db, library):
        db.commit()


def scan_paths(db: Session, libraries: list[Library], paths: Iterable[Path], *,
               progress: Callable[[int, int, str], None] | None = None,
               hold: Callable[[], AbstractContextManager] = nullcontext,
               reading: Callable[[Library, Path], None] | None = None) -> dict:
    """Incremental scan of paths reported by the filesystem watcher (files, folders, gone paths).
    0.32: one commit per file (a folder of hundreds of files held the write lock for minutes: an unpacked ZIP, a
    folder copied over SMB), each file under ``hold()`` (the job passes ``locks.background_hold``: DUMP_LOCK per
    file, not for the whole batch), ``progress(done, total, name)`` per file. A locked database stops the batch:
    ``stats["busy"]`` lists the paths not done (the job queues them again). ``stats["ids"]``: the
    comics read or marked gone, so the follow-up proposes again only the Dump files they may change. ``reading`` is
    told every file before it is read."""
    stats: dict = {"processed": 0, "missing": 0, "busy": [], "ids": []}
    folders: dict[int, tuple[Library, set[Path]]] = {}
    paths = list(paths)
    if audiobooks.moves_waiting():
        with hold():
            audiobooks.retry_moves(db)
    # paths in an audiobook library or Dump/Audiobooks: their area is scanned once, as whole books
    audio = [p for p in paths if audiobooks.in_area(library_for_path(libraries, p), p)]
    if audio:
        audio_set = set(audio)
        paths = [p for p in paths if p not in audio_set]
        try:
            with hold():
                got = audiobooks.scan_paths(db, libraries, audio)
            stats["processed"] += got["new_or_changed"]
            stats["missing"] += got["missing"]
        except Exception as exc:
            db.rollback()
            if is_locked_error(exc):
                stats["busy"] += [str(p) for p in audio]
            else:
                log.warning("Audiobooks not scanned: %s", exc)
    # the same for video libraries and Dump/Videos (whole courses)
    video = [p for p in paths if videos.in_area(library_for_path(libraries, p), p)]
    if video:
        video_set = set(video)
        paths = [p for p in paths if p not in video_set]
        try:
            with hold():
                got = videos.scan_paths(db, libraries, video)
            stats["processed"] += got["new_or_changed"]
            stats["missing"] += got["missing"]
        except Exception as exc:
            db.rollback()
            if is_locked_error(exc):
                stats["busy"] += [str(p) for p in video]
            else:
                log.warning("Video courses not scanned: %s", exc)
    # the Articles library: its folders and its inbox (services/articles.py)
    from . import articles

    arts = [p for p in paths if articles.in_area(library_for_path(libraries, p), p)]
    if arts:
        art_set = set(arts)
        paths = [p for p in paths if p not in art_set]
        try:
            with hold():
                got = articles.scan_paths(db, libraries, arts)
            stats["processed"] += got["new_or_changed"]
            stats["missing"] += got["missing"]
        except Exception as exc:
            db.rollback()
            if is_locked_error(exc):
                stats["busy"] += [str(p) for p in arts]
            else:
                log.warning("Articles not scanned: %s", exc)
    # the Watch later library: its video folders (services/watch_later.py)
    from . import watch_later

    later = [p for p in paths if watch_later.in_area(library_for_path(libraries, p), p)]
    if later:
        later_set = set(later)
        paths = [p for p in paths if p not in later_set]
        try:
            with hold():
                got = watch_later.scan_paths(db, libraries, later)
            stats["processed"] += got["new_or_changed"]
            stats["missing"] += got["missing"]
        except Exception as exc:
            db.rollback()
            if is_locked_error(exc):
                stats["busy"] += [str(p) for p in later]
            else:
                log.warning("YouTube videos not scanned: %s", exc)
    # and for podcast libraries and Dump/Podcasts (whole podcasts)
    pods = [p for p in paths if podcasts.in_area(library_for_path(libraries, p), p)]
    if pods:
        pod_set = set(pods)
        paths = [p for p in paths if p not in pod_set]
        try:
            with hold():
                got = podcasts.scan_paths(db, libraries, pods)
            stats["processed"] += got["new_or_changed"]
            stats["missing"] += got["missing"]
        except Exception as exc:
            db.rollback()
            if is_locked_error(exc):
                stats["busy"] += [str(p) for p in pods]
            else:
                log.warning("Podcasts not scanned: %s", exc)
    # Gone paths first, whatever the batch order: a renamed or moved file ("Saga 002" -> "Saga #002", a folder
    # moved from Marvel to Image) is re-attached to its old row by quick hash only once that row is missing.
    gone = [p for p in paths if _is_gone(p)]
    gone_set = set(gone)
    paths = gone + [p for p in paths if p not in gone_set]
    # what is gone goes in one pass per library: a deleted folder reported file by file is thousands of paths
    lost: dict[int, tuple[Library, list[Path]]] = {}
    work: list[tuple[Library, Path]] = []
    for path in paths:
        if sidecar.is_sidecar(path):
            continue
        library = library_for_path(libraries, path)
        if library is None:
            continue
        try:
            if path.is_dir():
                work += [(library, file_path) for file_path, _st in library_files(library, path)]
            elif path.is_file() and is_library_file(library, path):
                work.append((library, path))
            elif _is_gone(path):
                lost.setdefault(library.id, (library, []))[1].append(path)
        except OSError as exc:  # a folder above it cannot be read: this path is left as it is, the others go on
            log.warning("Cannot look at %s: %s", path, exc)
    first = sum(len(vanished) for _library, vanished in lost.values())
    total = first + len(work)
    try:
        for library, vanished in lost.values():
            with hold():
                _mark_gone(db, library, vanished, stats)
    except Exception as exc:
        if not (isinstance(exc, DatabaseLocked) or is_locked_error(exc)):
            raise
        db.rollback()
        stats["busy"] = [str(p) for _library, vanished in lost.values() for p in vanished] + [str(p) for _, p in work]
        log.warning("Database busy: %d path(s) of this batch are scanned again later (%s)", total, exc)
        work = []
    for i, (library, path) in enumerate(work, first):
        if progress is not None:
            progress(i, total, path.name)
        try:
            with hold():
                try:
                    st = path.stat()  # now, under the lock: an accept may have moved it meanwhile
                except FileNotFoundError:
                    _mark_gone(db, library, [path], stats)
                else:
                    if reading is not None:
                        reading(library, path)
                    if _process_quietly(db, library, path, st, folders, stats["ids"]):
                        stats["processed"] += 1
                db.commit()
        except Exception as exc:
            if not (isinstance(exc, DatabaseLocked) or is_locked_error(exc)):
                raise
            db.rollback()
            stats["busy"] = [str(p) for _, p in work[i - first:]]
            log.warning("Database busy: %d path(s) of this batch are scanned again later (%s)", total - i, exc)
            break
    if progress is not None:
        progress(total if not stats["busy"] else total - len(stats["busy"]), total, "")
    for library, touched in folders.values():
        with hold():
            _regroup_folders(db, library, touched)
    for library in {library.id: library for library, _path in work}.values():
        if library.folder_ino is None:  # the first files of a new library
            library_disk.remember(db, library)
            db.commit()
    return stats
