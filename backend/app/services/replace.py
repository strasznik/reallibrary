"""Replacing a comic's file with a better version (higher quality scan, CBR -> CBZ, ...).

The comic keeps its id, so reading progress, ComicVine links, tags and manual
edits survive. The old file goes to the trash (restorable). The new file takes
the old file's place and name stem; only the extension follows the new file.

What may replace what follows the kind of the file: a comic takes a comic archive or PDF with pages, an
e-book takes an e-book the app can read, a book's attachment (extras ZIP, audio, pictures) takes another
attachment-type file, never opened.

The three moves of a replace (the new file next to its place, the old one to the trash, the new one to its name) are
in a journal (audiobooks.Move) until the database has them: ``recover`` undoes a replace the app was stopped in.
"""

import json
import logging
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..locks import DUMP_LOCK
from ..models import FMT_ATTACHMENT, KIND_BOOK, Comic, Library, OrganizeItem, Series, TrashItem, utcnow
from . import fan_made, hashes, images, kosync, pages, reading_places, safe_move, sidecar
from .archive import COMIC_EXTS, ArchiveError, PdfContainer, open_container
from .audiobooks import Move, recover_moves
from .books import ATTACHMENT_EXTS, BOOK_ARCHIVE_EXTS, BOOK_EXTS, BookError, BookInfo, file_ext, file_stem, placeholder_cover, read_book
from .filename_parser import number_value, series_key
from .formats import NAME_DECIDES, own_format
from .magazines import numbers_start_again
from .number_range import last_value

log = logging.getLogger(__name__)


def validate_comic_file(path: Path) -> int:
    """Raises ArchiveError unless the file opens and has pages; returns the page count."""
    if path.suffix.lower() not in COMIC_EXTS:
        raise ArchiveError("Unsupported file format")
    with open_container(path) as container:
        count = container.page_count()
    if count == 0:
        raise ArchiveError("No pages (images) in the file")
    return count


def replace_kind(comic: Comic) -> str:
    """"attachment", "book" or "comic": what the file is, so what may replace it."""
    from .scanner import content_kind

    if comic.format == FMT_ATTACHMENT:
        return "attachment"
    if comic.library is not None and content_kind(comic.library, Path(comic.path)) == KIND_BOOK \
            and file_ext(comic.file_name) not in BOOK_ARCHIVE_EXTS:  # 0.51: a CBZ book has pages, like a comic
        return "book"
    return "comic"


def validate_replacement(comic: Comic, path: Path) -> BookInfo | None:
    """Raises ArchiveError (or BookError for an unreadable e-book) unless ``path`` can replace ``comic``'s file.
    For an e-book returns what was read from it (the file is read once)."""
    kind = replace_kind(comic)
    if kind == "comic":
        validate_comic_file(path)
        return None
    ext = file_ext(path.name)
    if kind == "attachment":
        if ext not in ATTACHMENT_EXTS:
            raise ArchiveError("An attachment can be replaced only by a file of an attachment type: "
                               + ", ".join(sorted(ATTACHMENT_EXTS)))
    elif kind == "book":
        if ext not in BOOK_EXTS:
            raise ArchiveError("An e-book can be replaced only by an e-book: " + ", ".join(sorted(BOOK_EXTS)))
    if path.stat().st_size == 0:
        raise ArchiveError("Empty file")
    if kind == "attachment":
        return None  # never opened
    try:
        return read_book(path)
    except BookError:
        raise
    except Exception as exc:  # noqa: BLE001 - a broken ZIP or XML: the file is not a readable e-book
        raise BookError(f"Cannot read the e-book: {exc}") from exc


JOURNAL = "replace"  # the kind of a replace's journals (audiobooks.Move)


def _step(move: Move, comic: Comic, src: Path, dests: Iterable[Path]) -> Path:
    """One move of a replace to the first free name, in the journal before it is made. Never over another file."""
    for dest in dests:
        move.plan.append((src, dest))
        move.write_journal(comic.id)
        try:
            safe_move.move_file(src, dest, unique=False)
        except FileExistsError:  # taken in this instant
            move.plan.pop()
            continue
        move.done.append((src, dest))
        return dest
    raise FileExistsError(f"No free name for {src}")


def _old_list_too(move: Move, comic: Comic, old_path: Path, trashed: Path) -> None:
    """The old file's story arc list stays with it. Best effort, like ``safe_move.move_companion``."""
    from .story_arc import companion_for, companion_txt

    src = companion_txt(old_path)
    if src is not None:
        try:
            _step(move, comic, src, [companion_for(trashed, src)])
        except OSError as exc:
            log.warning("Story arc list %s not moved to the trash: %s", src, exc)


def recover(db: Session) -> int:
    """At startup: a replace the app was stopped in. Its files go back where they were, unless the database has the
    replace already."""
    def undo(data: dict) -> bool | None:
        plan, staged = data["plan"], data["plan"][0][1]
        aside = [b for a, b in plan if staged not in (a, b)]  # the old file on its way to the trash
        if aside:
            recorded = db.scalar(select(TrashItem.id).where(TrashItem.trash_path.in_(aside)).limit(1)) is not None
        else:  # a missing file got a new one: nothing went to the trash
            comic = db.get(Comic, data.get("replace_id"))
            recorded = comic is not None and comic.path == plan[-1][1] and not Path(staged).exists()
        return None if recorded else False

    return recover_moves(db, kind=JOURNAL, done=undo)


def _trash_old_file(db: Session, comic: Comic, old_path: Path, reason: str, move: Move) -> Path:
    """Moves the old file into the trash and records it. Returns the trash path."""
    from .trash import _safe_component
    from .. import settings_store

    with db.no_autoflush:  # the hashes waiting in the session are written with the checkpoint, not before a long copy
        trash_root = settings_store.trash_dir(db)
        try:
            rel = old_path.relative_to(comic.library.path)
            dest = trash_root / _safe_component(comic.library.name) / rel
        except ValueError:
            dest = trash_root / old_path.name
        dest = _step(move, comic, old_path, safe_move.candidates(dest, db))  # never over a file already in the trash
    audit.record("trash", comic.id, old_path.name, old_path, dest, reason=reason)
    db.add(TrashItem(
        original_path=str(old_path), trash_path=str(dest), file_name=old_path.name,
        file_size=comic.file_size, library_name=comic.library.name, reason=reason,
        snapshot_json=json.dumps({"series": comic.series_name, "number": comic.number, "format": comic.format}),
        progress_json="[]", trashed_at=utcnow(),
    ))
    return dest


def _refresh_file_layer(comic: Comic, path: Path, kind: str = "comic", info: BookInfo | None = None) -> None:
    """New file, same comic: pages, cover, size and hashes change — metadata does not."""
    from ..services.library import locked_fields
    from .scanner import library_file_ext

    st = path.stat()
    comic.file_name = path.name
    comic.file_ext = library_file_ext(comic.library, path.name)
    comic.file_size = st.st_size
    comic.file_mtime = st.st_mtime
    comic.quick_hash = images.quick_hash(path)
    comic.full_hash = None
    comic.ko_hash = kosync.id_for(comic.library, path)  # another file: another id for e-readers
    comic.error = None
    from . import unreadable

    unreadable.clear(comic)  # 0.39: the new file was read before it took the place: out of "Unreadable files"
    comic.missing = False
    comic.preview_json = None  # the files went with drop_caches; the page_previews job builds new ones
    if kind != "comic":
        hashes.clear_content(comic)  # e-books and attachments have no pages to compare
    if kind == "attachment":  # never opened: a placeholder cover with its type, like the scanner makes
        comic.pages_json, comic.page_count, comic.cover_page = "[]", 0, 0
        cover = placeholder_cover(file_stem(path.name), file_ext(path.name).lstrip(".").upper())
        _store_cover(comic, cover)
        return
    if kind == "book":
        info = info or read_book(path)
        comic.pages_json = json.dumps(info.spine)
        comic.page_count = max(info.page_count, 1)
        comic.text_chars = info.text_chars
        comic.cover_page = 0
        try:
            authors = (json.loads(comic.creators_json or "{}") or {}).get("author") or info.authors
        except (ValueError, AttributeError):
            authors = info.authors
        _store_cover(comic, info.cover or placeholder_cover(comic.title or file_stem(path.name),
                                                            ", ".join(authors) or None))
        from .isbn_lookup import cover_for_scan

        online, comic.cover_source = cover_for_scan(comic, info.cover)  # 0.56: like a rescan
        if online is not None:
            pages.store_cover(comic, online)
        return
    with open_container(path) as container:
        if isinstance(container, PdfContainer):
            names: list[str] = []
            count = container.page_count()
            hashes.clear_content(comic)
        else:
            names = container.page_names()
            count = len(names)
            hashes.set_content(comic, container, names)
        comic.pages_json = json.dumps(names)
        comic.page_count = count
        if "cover_page" not in locked_fields(comic) or comic.cover_page >= count:
            comic.cover_page = 0
        cover = container.render(comic.cover_page, 900) if isinstance(container, PdfContainer) \
            else container.read(names[comic.cover_page])
    _store_cover(comic, cover)


def _store_cover(comic: Comic, cover: bytes) -> None:
    pages.store_cover(comic, cover)
    comic.cover_hash = images.dhash(cover)
    comic.cover_width, comic.cover_height = _dimensions(cover)


def _dimensions(image_data: bytes) -> tuple[int | None, int | None]:
    try:
        return images.open_image(image_data).size
    except Exception:  # noqa: BLE001
        return None, None


CHANGED_MEANWHILE = "The file was moved, trashed or changed meanwhile; nothing was replaced"


class ChangedMeanwhile(ArchiveError):
    """0.45: the comic's file is not what the replace started from (moved, trashed, gone or rewritten meanwhile)."""

    def __init__(self) -> None:
        super().__init__(CHANGED_MEANWHILE)


class FileState(NamedTuple):
    """Where a comic's file was and its size/mtime when a slow replace (a conversion, an upload) started."""
    path: str
    size: int | None  # None: no file there (a missing comic getting a new file)
    mtime_ns: int | None


def file_state(comic: Comic) -> FileState:
    try:
        st = Path(comic.path).stat()
    except OSError:
        return FileState(comic.path, None, None)
    return FileState(comic.path, st.st_size, st.st_mtime_ns)


def _check_unchanged(comic: Comic, expected: FileState | None) -> None:
    """Under DUMP_LOCK, right before the first write: the committed row (a session of its own, as
    comicinfo_writer.still_same does: a trash or a move meanwhile is committed by another thread) still points at
    the path the replace started from and is not trashed; a file that was there is still there with the size and
    mtime it had at the start. ChangedMeanwhile otherwise (a trash during a conversion still
    swapped). A row not committed yet is known to this session only: its own values count."""
    from ..db import session_scope

    want = expected or FileState(comic.path, None, None)
    with session_scope() as other:
        row = other.get(Comic, comic.id)
        path, trashed, missing = (row.path, row.trashed, row.missing) if row is not None \
            else (comic.path, comic.trashed, comic.missing)
    if path != want.path or trashed:
        raise ChangedMeanwhile()
    if want.size is None:  # no file (a missing comic): nothing more to compare
        return
    try:
        st = Path(want.path).stat()
    except OSError:
        raise ChangedMeanwhile() from None
    if missing or (st.st_size, st.st_mtime_ns) != (want.size, want.mtime_ns):
        raise ChangedMeanwhile()


def replace_file(db: Session, comic: Comic, new_file: Path, reason: str = "replaced",
                 new_sha256: str | None = None, new_list: Path | None = None,
                 expected: FileState | None = None, checkpoint: Callable[[], None] | None = None) -> Comic:
    """``new_sha256``: the SHA-256 of ``new_file`` when the caller knows it (a Dump file); the file is moved,
    not rewritten, so it stays true and is kept as the hash this version entered the library with.
    Holds DUMP_LOCK (locks.py): an accept from the Dump on the fast lane never takes the same new name in the
    same folder at the same moment. Callers have no write open when they call it (a conversion does its slow
    part before).
    A story arc's .txt list (0.28): with ``new_list`` (the new file brings its own) the old list goes to the trash
    with the old file and the new one takes its place; without (an upload, a conversion) the old list stays with
    the comic.
    0.45: ``expected`` (``file_state`` when the slow part started): refused with ChangedMeanwhile when the row or
    the file changed since (``_check_unchanged``, under the lock); without it the row is still checked (same path,
    not trashed).
    ``checkpoint``: the caller's own database changes that belong to the replace, made once the files are in place and
    committed with them (never before: a write open during a long copy keeps every other writer waiting)."""
    from .write_guard import NO_REWRITE, refuse_in_place

    refuse_in_place(getattr(comic, "library", None), NO_REWRITE)
    with DUMP_LOCK:
        return _replace_file(db, comic, new_file, reason, new_sha256, new_list, expected, checkpoint)


def _replace_file(db: Session, comic: Comic, new_file: Path, reason: str, new_sha256: str | None,
                  new_list: Path | None = None, expected: FileState | None = None,
                  checkpoint: Callable[[], None] | None = None) -> Comic:
    _check_unchanged(comic, expected)
    kind = replace_kind(comic)
    info = validate_replacement(comic, new_file)
    old_path = Path(comic.path)
    if kind == "comic":
        target = old_path.with_suffix(new_file.suffix.lower())
    else:  # e-books know double extensions: "Title.epub" -> "Title.fb2.zip", not "Title.fb2.zip.epub"
        target = old_path.with_name(file_stem(old_path.name) + file_ext(new_file.name))
    if target.exists() and not safe_move.same_entry(target, old_path):
        raise ArchiveError(f"A different file already uses that name: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Order matters on network storage: first bring the new file next to the target (the slow,
    # possibly cross-device copy), then trash the old one, then an atomic rename.
    # Nothing of the user's is touched until the new file is safely in place.
    # the version about to go stays recognisable: its known hashes are kept in the comic's history; a CBR being
    # converted is still the file that entered the library (RAR is never rewritten), so it is hashed if needed
    hashes.before_rewrite(comic, "converted" if reason == "converted" else "replaced",
                          first_version=reason == "converted")
    new_stamp = safe_move.stamp(new_file)
    old_stamp = safe_move.stamp(old_path)
    # a hidden working name next to the target ("(n)" when a stale one from a stop halfway is still there)
    move = Move(target, [], kind=JOURNAL)  # every step is written down first: a start after a crash undoes them
    try:
        staged = _step(move, comic, new_file,
                       safe_move.candidates(target.with_name(f".rc-new-{comic.id}{target.suffix}")))
    except BaseException:
        move.finish()  # the new file is where it was
        raise
    trashed = None
    try:
        if old_path.exists():
            trashed = _trash_old_file(db, comic, old_path, reason, move)
            if new_list is not None:
                _old_list_too(move, comic, old_path, trashed)
        _step(move, comic, staged, [target])  # never over a file that took the name meanwhile
        iostats.record("file_move")
    except BaseException:
        # Whatever stopped it (an OSError, a database error recording the trash item, a stop of the job): the new
        # file is the user's (a Dump file) or a temp file its caller cleans up, so it goes back where it came
        # from, never deleted here; the old file comes back from the trash; never over another file.
        db.rollback()  # first: a leftover is recorded in a session of its own (note_leftover)
        _undo(move, new_file, staged, new_stamp, old_path, trashed, old_stamp)
        raise
    audit.record("replace", comic.id, target.name, new_file, target, old=str(old_path),
                 old_in_trash=str(trashed) if trashed else None)
    # Checkpoint right after the move, like apply_item: the disk changed, so the database must say so now (the
    # comic at its new path, the old file's trash item), whatever fails below. Size and date are left to the
    # file layer below: if that fails, the next scan sees the file as changed and reads it again.
    try:
        from .scanner import library_file_ext

        comic.path = str(target)
        comic.file_name = target.name
        comic.file_ext = library_file_ext(comic.library, target.name)
        comic.full_hash = None
        if new_sha256:
            comic.full_hash = new_sha256
            hashes.remember(db, comic.id, hashes.SHA256, new_sha256, "replace")
        if checkpoint is not None:
            checkpoint()
        db.commit()
    except BaseException:
        db.rollback()
        # nothing was recorded: the disk goes back to what the database still says
        if _undo(move, new_file, target, new_stamp, old_path, trashed, old_stamp):
            audit.record("replace undone", comic.id, target.name, target, new_file)
        raise
    move.finish()
    _after_replace(db, comic, old_path, target, kind, info, reason, new_sha256, new_list,
                   came_with=new_stamp.mtime_ns / 1e9 if new_stamp else None)
    return comic


def _undo(move: Move, new_file: Path, at: Path, new_stamp, old_path: Path, trashed: Path | None, old_stamp) -> bool:
    """Puts both files back: the new one from ``at`` to where it came from, the old one out of the trash. Verified
    moves only (safe_move.move_back); a new file that cannot go back stays as a hidden ``.rc-new-*`` leftover
    that Diagnostics lists for review (never deleted on its own), and the journal stays, so a scan or a start tries
    again. True when everything went back."""
    ok = True
    try:
        if at.exists() and not safe_move.move_back(new_file, at, new_stamp, sidecar=False):
            ok = False
    except Exception:  # noqa: BLE001 - the old file must still get its chance below
        log.exception("Replace: the new file could not go back from %s", at)
        ok = False
    if not ok and at.name.startswith(".rc-new-"):
        note_leftover(at)
    if trashed is not None:
        try:
            ok = safe_move.move_back(old_path, trashed, old_stamp, sidecar=False, companion=True) and ok
        except Exception:  # noqa: BLE001
            log.exception("Replace: the old file could not come back from the trash: %s", trashed)
            ok = False
    stuck = [(old_path, trashed)] if trashed is not None and trashed.exists() else []
    if at.exists() and not new_file.exists():
        stuck.append((new_file, at))
    if stuck:
        move.keep_journal(stuck)
    else:
        move.finish()
    return ok


LEFTOVERS = "_leftovers_to_review"


def note_leftover(path: Path) -> None:
    """Remembers a working file the app could not put back (Admin -> Diagnostics, "Leftover files to review")."""
    from ..db import session_scope
    from .. import settings_store

    try:
        with session_scope() as other:
            known = list(settings_store.get_setting(other, LEFTOVERS) or [])
            if str(path) not in known:
                settings_store.set_setting(other, LEFTOVERS, known + [str(path)])
    except Exception:  # noqa: BLE001 - the log line is the fallback
        log.exception("Could not record the leftover %s", path)
    log.warning("Leftover file to review: %s", path)


def _after_replace(db: Session, comic: Comic, old_path: Path, target: Path, kind: str, info: BookInfo | None,
                   reason: str, new_sha256: str | None = None, new_list: Path | None = None,
                   came_with: float | None = None) -> None:
    """The steps after the checkpoint, each best effort and committed on its own: a failure is logged and never
    rolls back what the checkpoint recorded (the file is already in its new place). ``came_with``: the new file's own
    date, read before its move (the target's disk may not have taken it)."""
    from . import book_files
    from .library import save_sidecar

    def step(name: str, fn) -> bool:
        try:
            fn()
            db.commit()
            return True
        except Exception:  # noqa: BLE001
            db.rollback()
            log.exception("Replace of comic %s: %s failed (the file is replaced; a rescan finishes it)", comic.id, name)
            return False

    step("moving the sidecar", lambda: sidecar.move_with(old_path, target))  # metadata travels with the comic

    def story_list() -> None:
        from .story_arc import companion_for, read_list

        if new_list is not None and new_list.is_file():
            safe_move.move_file(new_list, companion_for(target, new_list), unique=False)
        read_list(comic, force=True)

    if new_list is not None or comic.format == "story_arc":
        step("reading the story arc list", story_list)
    step("dropping the page cache", lambda: pages.drop_caches(comic.id))

    def layer() -> None:
        pages_before = comic.page_count
        _refresh_file_layer(comic, target, kind, info)
        if new_sha256:  # moved, not rewritten: the known hash stays true (the layer clears it for others)
            comic.full_hash = new_sha256
        if reason != "converted":  # another file (moved, so its date is its own); a conversion keeps the original's
            comic.original_mtime = came_with or comic.file_mtime
        reading_places.fit_pages(db, comic, pages_before)
        db.flush()

    step("reading the new file", layer)
    step("writing the sidecar", lambda: save_sidecar(db, comic))
    library = db.get(Library, comic.library_id)

    def regroup() -> None:
        if book_files.applies(library):
            if target.name != old_path.name:  # the book's files name it in their sidecars ("book": its file name)
                for child in book_files.children(db, comic):
                    save_sidecar(db, child)
            book_files.regroup(db, library, target.parent)  # another type may change which file is the book

    step("regrouping the book's files", regroup)


class _Twin(NamedTuple):
    """0.45: what ``replacement_candidate`` compares of a library comic (the index holds no ORM rows). 0.64: and
    its run: series id, the series' start year and ComicVine volume, the library."""
    id: int
    language: str | None
    special: bool
    key: str
    year: int | None
    series_id: int | None = None
    run_year: int | None = None
    run_cv: int | None = None
    library_id: int | None = None
    fmt: str | None = None  # as stored; 0.70: ``formats.own_format`` with the name (one saying "Omnibus" is an omnibus)
    file_name: str | None = None  # kept only when it may say another format
    last: float | None = None  # a file with a range of numbers: its last one (services/number_range.py)


class TwinIndex(dict):
    """(number, format) -> library comics; 0.64: ``runs`` = how many series (runs) each (library id, name key) has."""

    runs: dict[tuple[int, str], int]


_index_lock = threading.Lock()
_index: tuple[object, dict] | None = None  # (cache key, index): kept while the Dump grouping's versions hold


def _run_counts(db: Session) -> dict[tuple[int, str], int]:
    out: dict[tuple[int, str], int] = {}
    for library_id, key in db.execute(select(Series.library_id, Series.key)):
        base = (key or "").split("@", 1)[0]
        out[library_id, base] = out.get((library_id, base), 0) + 1
    return out


def _twin_query():
    return (select(Comic.id, Comic.number_value, Comic.format, Comic.language, Comic.special, Comic.series_name,
                   Comic.year, Comic.series_id, Series.year, Series.cv_volume_id, Comic.library_id, Comic.file_name,
                   Comic.number_last)
            .join(Library, Library.id == Comic.library_id)
            .outerjoin(Series, Series.id == Comic.series_id)
            .where(Comic.missing.is_(False), Comic.number_value.is_not(None), Library.is_dump.is_(False))
            .order_by(Comic.id))


def _twin(row) -> _Twin:
    cid, _number, fmt, language, special, name, year, series_id, run_year, run_cv, library_id, file_name, last = row
    return _Twin(cid, language, bool(special), series_key(name or ""), year, series_id, run_year, run_cv, library_id,
                 fmt, file_name if fmt in NAME_DECIDES else None, number_value(last))


def replacement_index(db: Session, cache_key=None) -> TwinIndex:
    """Library comics (not the Dump) by (number, format), for `replacement_candidate` over the whole Dump list:
    one query per request instead of one per Dump file. 0.45: the columns it compares only, and kept between
    requests under ``cache_key`` (the Dump grouping's versions: every write of a comic's series, number, format,
    language, year or place changes them)."""
    global _index
    if cache_key is not None:
        with _index_lock:
            if _index is not None and _index[0] == cache_key:
                return _index[1]
    out = TwinIndex()
    for row in db.execute(_twin_query()):
        out.setdefault((row[1], row[2]), []).append(_twin(row))
    out.runs = _run_counts(db)
    if cache_key is not None:
        with _index_lock:
            _index = (cache_key, out)
    return out


class RunEvidence(NamedTuple):
    """0.64: what says which run a Dump file belongs to."""
    year: int | None  # the file's own year (the user's typed one wins; never an AI-only year)
    series_id: int | None  # the library run its Dump frame files it into (label ``run<id>``)
    new_run: bool  # its frame starts a run of its own (``y<year>`` / ``o<year>``): no library run is it
    run_year: int | None  # the user's start year
    cv_volume_id: int | None


def run_evidence(comic: Comic, item: OrganizeItem | None = None, group: str | None = None) -> RunEvidence:
    from .organizer import label_target, own_year, run_label

    target = label_target(run_label(group)) if group else None
    return RunEvidence(
        year=own_year(item, comic),
        series_id=target[1] if target is not None and target[0] == "series" else None,
        new_run=target is not None and target[0] in ("year", "own_year"),
        run_year=item.run_year if item is not None and item.run_year else None,
        cv_volume_id=comic.cv_volume_id)


SAME, OTHER, UNSURE = "same", "other", "unsure"


def run_verdict(twin: _Twin, ev: RunEvidence, runs: int) -> str | None:
    """0.64 (e.g. issues 01-81 without years vs a 2019 run's #1: two different runs): is the library issue
    of the same name and number the same issue as the Dump file? None = no (both dated, different years: as
    before); SAME = the same run (its frame's run, the user's start year, one ComicVine volume, the same year, or
    the only run of that name); OTHER = another run for sure; UNSURE = several runs and nothing tells which."""
    if ev.year and twin.year and ev.year != twin.year:
        return None
    if ev.run_year:
        return SAME if twin.run_year == ev.run_year else OTHER
    if ev.series_id is not None:
        return SAME if twin.series_id == ev.series_id else OTHER
    if ev.new_run:
        return OTHER
    if ev.cv_volume_id and twin.run_cv:
        return SAME if twin.run_cv == ev.cv_volume_id else OTHER
    if ev.year and twin.year:
        return SAME
    return SAME if runs <= 1 else UNSURE


def _candidates(db: Session, comic: Comic, index: dict | None, fmt: str | None = None) -> tuple[list[_Twin], dict]:
    # 0.70: an omnibus may be stored as "tpb" (a name saying "Omnibus" filed before 0.70): looked up under both
    stored = sorted({f for f in (comic.format, fmt, "tpb" if fmt == "omnibus" else None) if f}) or [comic.format]
    if index is not None and comic.library is not None and comic.library.is_dump:
        return [t for f in stored for t in index.get((comic.number_value, f), [])], \
            getattr(index, "runs", None) or {}
    rows = db.execute(_twin_query().where(Comic.id != comic.id, Comic.number_value == comic.number_value,
                                          Comic.format.in_(stored), Comic.library_id != comic.library_id))
    return [_twin(r) for r in rows], _run_counts(db)


def replacement_check(db: Session, comic: Comic, index: dict | None = None, *, item: OrganizeItem | None = None,
                      group: str | None = None) -> tuple[Comic | None, list[Comic]]:
    """(the library comic the Dump file `comic` replaces for sure, library issues of its name and number in runs it
    may or may not belong to). Same series name key, number (or range of numbers), format, language, not a special.
    0.64: the Replace action only for the same run (``run_verdict`` SAME); UNSURE ones are a note without an action ("A #1 of this
    series exists in another run (2019) - different run?"). A file whose bytes or pages are in the library is
    ``organizer.library_match``'s, whatever the run. `index` (replacement_index) answers from memory."""
    if comic.number_value is None:
        return None, []
    key = series_key(comic.series_name or "")
    fmt = own_format(comic.format, comic.file_name)
    twins, runs = _candidates(db, comic, index, fmt)
    ev = run_evidence(comic, item, group)
    unsure: list[int] = []
    fan = fan_made.fan_made(comic, fmt)
    for other in twins:
        if other.id == comic.id or (comic.language and other.language and comic.language != other.language):
            continue  # the same volume in another language is another book, not an upgrade
        if other.key != key:
            continue  # first: the format may have to be read from the name, and few twins are of this series
        if own_format(other.fmt, other.file_name) != fmt:
            continue  # 0.70: an omnibus is another format, never a better version of a TPB (or the reverse)
        if other.last != last_value(comic):
            continue  # "c001-010" replaces neither chapter 1 nor "c001-005" (a file with the same range it may)
        if other.special:
            continue  # a special (Annual #1) is not the numbered issue a Dump file of that number replaces (0.29)
        verdict = run_verdict(other, ev, runs.get((other.library_id, key), 1))
        if verdict == SAME and not (ev.year and other.year) and numbers_start_again(db, other.series_id):
            verdict = UNSURE  # "5" of a magazine that counts from 1 every year, and one of the two has no year
        if verdict is not None and fan != fan_made.fan_made(db.get(Comic, other.id)):
            continue  # a fan-made collection is no better version of a printed book (or the reverse)
        if verdict == SAME:
            found = db.get(Comic, other.id)
            if cover_compare(comic, found)["verdict"] != "different_far":
                return found, []
            verdict = UNSURE  # 0.64: another cover art altogether: a note, no Replace (see COVER_FAR)
        if verdict == UNSURE:
            unsure.append(other.id)
    return None, [c for c in (db.get(Comic, i) for i in unsure[:MAX_OTHER_RUNS]) if c is not None]


MAX_OTHER_RUNS = 5
# 0.64: the covers of a Dump file and its library twin, by the perceptual hash every comic keeps
# (``Comic.cover_hash``: ``images.dhash``, 64 bits; the duplicate scan calls 3 bits or fewer "similar covers").
# One cover scanned or encoded twice stays within about 10 bits; two unrelated pictures differ by 32 on average.
COVER_SIMILAR = 10  # up to this: "covers similar"
COVER_FAR = 24  # from this: other artwork altogether (another issue, or a variant cover): never a sure "same issue"


def cover_compare(a: Comic, b: Comic) -> dict:
    """{"verdict", "distance"}: "identical" (the same pages: content hash, or the same bytes), "similar" (cover hash
    within COVER_SIMILAR bits), "different" (more), "different_far" (COVER_FAR bits or more; shown as "different"),
    "unknown" (a hash is missing: no guess). Stored values only."""
    if (a.full_hash and a.full_hash == b.full_hash) or (a.content_hash and a.content_hash == b.content_hash):
        return {"verdict": "identical", "distance": 0}
    if not a.cover_hash or not b.cover_hash:
        return {"verdict": "unknown", "distance": None}
    try:
        distance = images.hamming(a.cover_hash, b.cover_hash)
    except ValueError:
        return {"verdict": "unknown", "distance": None}
    if distance <= COVER_SIMILAR:
        return {"verdict": "similar", "distance": distance}
    return {"verdict": "different_far" if distance >= COVER_FAR else "different", "distance": distance}


def replacement_candidate(db: Session, comic: Comic, index: dict | None = None, *, item: OrganizeItem | None = None,
                          group: str | None = None) -> Comic | None:
    """A library comic that the Dump file `comic` replaces (same series, number, format and run:
    ``replacement_check``)."""
    return replacement_check(db, comic, index, item=item, group=group)[0]


def replace_from_dump(db: Session, dump_comic: Comic, target: Comic) -> Comic:
    """Uses a Dump file as the new version of `target`; the Dump entry disappears. Holds DUMP_LOCK from before
    its first write (locks.py)."""
    with DUMP_LOCK:
        return _replace_from_dump(db, dump_comic, target)


def _replace_from_dump(db: Session, dump_comic: Comic, target: Comic) -> Comic:
    from .write_guard import NO_REWRITE, refuse_in_place

    refuse_in_place(target.library, NO_REWRITE)
    source, dump_id = Path(dump_comic.path), dump_comic.id
    dump_sha256 = dump_comic.full_hash  # the file is moved, not rewritten: its hash stays true

    def leave_dump() -> None:
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == dump_id))
        if item is not None:
            db.delete(item)
        db.delete(dump_comic)

    from .story_arc import companion_txt

    comic = replace_file(db, target, source, new_sha256=dump_sha256, new_list=companion_txt(source),
                         checkpoint=leave_dump)
    try:  # the file is replaced and the database has it: what stays behind is no reason to say it failed
        pages.drop_caches(dump_id)
        # the target keeps its own metadata; the Dump file's sidecar goes only once the file has really moved
        sidecar.sidecar_path(source).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("Replace of comic %s: done, but the Dump file's leftovers could not be removed: %s", comic.id, exc)
    return comic
