"""Back to the Dump: a library item filed into the wrong place goes back to the Dump, is analysed again and waits
for the user's accept of a new proposal (``POST /comics/back-to-dump``, the job ``back_to_dump``).

What it does, per item (one book or one magazine issue = all its files, ``group``):

* the file(s) move into the Dump's hint folder of the item's kind (``hint_folder``: ``Dump/Comics``, ``Dump/Manga``,
  ``Dump/Artbooks``, ``Dump/Books``, ``Dump/Magazines``; a folder of that kind that exists under another name is
  used as it is), so the kind stays known. Flat, by file name only: the old ``Publisher/Series (Year)/`` folders are
  not rebuilt there, because the Dump reads folders as hints and would propose the old series and year again. A
  book or an issue of several files gets a folder of its own named after its main file (a title folder, never read
  as a cycle: ``dump_book_folders``), so its formats, quality versions and attachments come back as one Dump frame;
* every move goes through ``safe_move`` (never over a file, " (n)" on a taken name, remembered by ``note_rename``),
  the sidecar follows, the watcher is told (``watcher.expect``); a failure before the commit moves every file of
  the item back (``safe_move.commit_or_move_back``);
* the row keeps its id: reading progress, highlights, lists, shelves and the user's own notes stay
  attached (the notes stay in their remembered folder, ``own_places``, until a later move settles them). The
  comic's own metadata and its locked fields stay too: the new proposal starts from them as it does for any Dump
  file (``organizer.propose`` reads the comic's values; a series name the user typed stays their spelling);
* the series link, the book links (formats, versions and attachments stand on their own in the Dump, as every Dump
  file does: ``dump_book_frames`` joins them again) and the old proposal (``OrganizeItem``: its edits, the
  run year, the AI's run, the book type and author picked then) are cleared, so nothing of the wrong filing is
  proposed again; ``dump_analyze`` is queued for the files;
* a series the item leaves empty goes as after a trash (``cleanup_empty_series``: its notes follow its comics or are
  orphaned, listed on the notes page), the emptied folders of the library are pruned.

Refused (``refusal``): an item of an in-place library (nothing moves there), a missing file (also one file of the
book), a trashed item, an item already in the Dump, a library being moved, an item a queued or running job that
changes files still lists, and kinds that do not go through the Dump as comics rows (audiobooks, videos, podcasts,
articles have rows of their own and never reach this).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..models import KIND_BOOK, KIND_MANGA, Comic, Job, Library, OrganizeItem
from . import safe_move

log = logging.getLogger(__name__)

JOB = "back_to_dump"

GONE = "Not found (deleted meanwhile)"
ALREADY = "Already in the Dump"
IN_TRASH = "This item is in the trash; restore it first"
MISSING = "The file is missing from the disk"
MISSING_PART = "A file of this book is missing from the disk: every file of a book goes back together"
IN_PLACE = "This library keeps its files in place: nothing can be moved out of it"
NO_DUMP = "There is no Dump folder"
WRONG_KIND = "Only comics, manga, artbooks, books and magazines go back to the Dump"
IN_JOB = "A job that changes files still has this item in its list; try again when it has finished"
MOVED = "Back in the Dump"

# the library kinds whose items are comics rows going through the Dump, and the Dump folder of each:
# (the name made when none exists, the names that already count as it; scanner.DUMP_KIND_FOLDERS knows them all)
HINTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "comic": ("Comics", ("comics",)),
    KIND_MANGA: ("Manga", ("manga",)),
    "artbook": ("Artbooks", ("artbooks", "artbook")),
    KIND_BOOK: ("Books", ("books", "book")),
}


def _hints() -> dict[str, tuple[str, tuple[str, ...]]]:
    from . import magazines

    return HINTS | {"magazine": ("Magazines", tuple(sorted(magazines.DUMP_FOLDERS)))}


def hint_folder(dump: Library, kind: str) -> Path:
    """The Dump folder that tells the item's kind: an existing one of any of its names (any case), else a new one
    under its English name (made by the move)."""
    from .library import existing_folder

    name, aliases = _hints()[kind]
    return existing_folder(Path(dump.path), name, *aliases) or Path(dump.path) / name


def group(db: Session, comic: Comic) -> list[Comic]:
    """The rows that go together: a book's (or a magazine issue's) own row first, then its other formats, quality
    versions and attachments (``book_files.children``); else the comic alone. A format or an attachment picked on
    its own takes its whole book along."""
    from .book_files import applies, children

    library = comic.library
    if library is None or not applies(library):
        return [comic]
    main = db.get(Comic, comic.book_id) if comic.book_id else comic
    if main is None:
        return [comic]
    return [main, *children(db, main)]


def job_named(db: Session, exclude_job: int | None = None) -> set[int]:
    """The comic ids that queued or running jobs changing files name in their parameters (read once per request or
    item: the jobs table is small)."""
    from ..jobs import FILE_CHANGING, STOPPABLE

    types = sorted(FILE_CHANGING | STOPPABLE)
    named: set[int] = set()
    for job in db.scalars(select(Job).where(Job.status.in_(("queued", "running")), Job.type.in_(types),
                                            Job.id != (exclude_job or 0))):
        try:
            params = json.loads(job.params_json or "{}")
        except ValueError:
            continue
        if not isinstance(params, dict):
            continue
        for key in ("comic_id", "book_id"):
            if isinstance(params.get(key), int):
                named.add(params[key])
        for key in ("comic_ids", "rest_ids"):
            if isinstance(params.get(key), list):
                named.update(i for i in params[key] if isinstance(i, int))
        for g in params.get("groups") or []:
            if isinstance(g, dict) and isinstance(g.get("comic_ids"), list):
                named.update(i for i in g["comic_ids"] if isinstance(i, int))
    return named


def refusal(db: Session, comic: Comic | None, *, job_id: int | None = None, named: set[int] | None = None,
            disk: bool = True) -> tuple[int, str] | None:
    """Why this item cannot go back to the Dump now, as (HTTP status, message), or None. The whole group counts.
    ``named``: ``job_named`` read once by the caller (else read here). ``disk``: also look whether the files are on
    the disk (the job always does; a request for many items answers from the database, the job names what is gone)."""
    from . import library_move
    from .organizer import dump_library

    if comic is None:
        return 404, GONE
    if comic.trashed:
        return 400, IN_TRASH
    library = comic.library
    if library is None:
        return 404, GONE
    if library.is_dump:
        return 400, ALREADY
    if library.kind not in _hints():
        return 400, WRONG_KIND
    if library.in_place:
        return 400, IN_PLACE
    dump = dump_library(db)
    if dump is None or dump.in_place:
        return 400, NO_DUMP
    if library_move.library_busy(library.id) or library_move.library_busy(dump.id):
        return 409, library_move.LOCKED
    members = group(db, comic)
    main = members[0]
    if comic.missing or (disk and not Path(comic.path).is_file()):
        return 400, MISSING
    with db.no_autoflush:
        lost = db.scalar(select(Comic.id).where(or_(Comic.id == main.id, Comic.book_id == main.id),
                                                Comic.trashed.is_(False), Comic.missing.is_(True)).limit(1))
    if lost is not None or (disk and any(not Path(m.path).is_file() for m in members)):
        return 400, MISSING_PART if len(members) > 1 or (lost is not None and lost != comic.id) else MISSING
    if named is None:
        named = job_named(db, job_id)
    if named & {m.id for m in members}:
        return 409, IN_JOB
    return None


def _free_folder(folder: Path) -> Path:
    """``folder``, or "<name> (n)" next to it when a folder or file of that name is there already."""
    if not folder.exists():
        return folder
    for i in range(2, 1000):
        candidate = folder.with_name(f"{folder.name} ({i})")
        if not candidate.exists():
            return candidate
    raise OSError("Cannot find a free folder name in the Dump")


def destination(db: Session, members: list[Comic], dump: Library) -> Path:
    """The folder the item's files go to (see the module's text)."""
    from .books import file_stem
    from .organizer import _safe_component

    main = members[0]
    folder = hint_folder(dump, main.library.kind)
    if len(members) > 1:
        folder = _free_folder(folder / (_safe_component(file_stem(main.file_name)) or "Book"))
    return folder


def send_back(db: Session, comic: Comic) -> list[int]:
    """Moves the item (its whole group) into the Dump; returns the comic ids moved. Commits. The caller holds
    FILES_LOCK and DUMP_LOCK (the job ``back_to_dump``) and checked ``refusal`` first. Whatever fails before the
    commit moves every file back where the database still says it is (verified) and raises."""
    from .. import watcher
    from ..models import ROLE_ATTACHMENT
    from .book_files import LOCK as BOOK_LOCK
    from .book_files import loose_role
    from .folders import prune_empty
    from .library import cleanup_empty_series, locked_fields, note_rename, save_sidecar
    from .organizer import dump_library

    dump = dump_library(db)
    assert dump is not None
    members = group(db, comic)
    library = members[0].library
    folder = destination(db, members, dump)
    moves: list[tuple[Path, Path, safe_move.Stamp | None]] = []
    moved_ids: list[int] = []
    left: set[Path] = set()
    try:
        for member in members:
            src = Path(member.path)
            before = safe_move.stamp(src)
            watcher.expect([src, folder / member.file_name])
            dest = safe_move.move_file(src, folder / member.file_name, db=db)
            moves.append((src, dest, before))
            watcher.expect([dest])
            iostats.record("file_move")
            safe_move.move_sidecar(src, dest)
            left.add(src.parent)
            note_rename(member, src.name, dest.name)
            member.path, member.file_name = str(dest), dest.name
            member.library_id, member.library = dump.id, dump
            try:
                member.file_mtime = dest.stat().st_mtime
            except OSError:
                pass
            member.series_id = None
            if member.edition_line:  # filed in its run under the run's name: back under its own line's name
                member.series_name, member.edition_line = member.edition_line, None
            # in the Dump every file stands on its own; dump_book_frames joins one book's files into one frame
            member.book_id = None
            member.book_ref = None
            member.version_default = False
            member.suggested_book_id = None
            member.file_role = ROLE_ATTACHMENT if member.file_role == ROLE_ATTACHMENT else loose_role(member)
            if len(members) > 1 and BOOK_LOCK in locked_fields(member):
                # the user's link of these files (book_files.link) is what sends them back together: kept as a
                # lock it would read as "a book of its own" in the Dump and split the book's frame
                member.locked_fields_json = json.dumps(sorted(locked_fields(member) - {BOOK_LOCK}))
            for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == member.id)):
                db.delete(item)  # the old proposal (edits, run year, AI run, type, author): a new one is made
            moved_ids.append(member.id)
        db.flush()
        cleanup_empty_series(db)
        db.flush()
    except BaseException:
        db.rollback()
        for original, moved_to, before in reversed(moves):
            safe_move.move_back(original, moved_to, before)
        raise
    safe_move.commit_or_move_back(db, moves)
    for cid, (src, dest, _) in zip(moved_ids, moves):  # appended together, one per member
        audit.record("back to dump", cid, src.name, src, dest)
    for parent in left:
        try:
            prune_empty(parent, Path(library.path))
        except OSError:
            pass
    for cid in moved_ids:
        row = db.get(Comic, cid)
        if row is None:
            continue
        try:
            save_sidecar(db, row)  # the sidecar says what the row says now: no series, no book link
        except OSError as exc:
            log.warning("Back to the Dump: the sidecar of %s was not rewritten: %s", row.file_name, exc)
    log.info("Back to the Dump: %s (%d file(s)) from %s", members[0].file_name if members else comic.file_name,
             len(moved_ids), library.name)
    return moved_ids


def queue(comic_ids: list[int], *, by: str | None) -> int | None:
    from .. import jobs

    return jobs.enqueue(JOB, {"comic_ids": list(comic_ids), "by": by}, dedupe=False, by_owner=True)


def run(db: Session, comic_ids: list[int], *, ctx=None) -> dict:
    """The job's work: each item (its group) on its own, each committed on its own. {moved: items, files,
    skipped: [{comic_id, reason}], comic_ids}."""
    items = files = 0
    skipped: list[dict] = []
    done: set[int] = set()
    moved: list[int] = []
    ids = list(dict.fromkeys(int(i) for i in comic_ids))
    if ctx is not None:
        ctx.update(total=len(ids))
    for n, cid in enumerate(ids):
        if ctx is not None:
            ctx.update(progress=n)
        if cid in done:
            continue  # went with its book earlier in the list
        comic = db.get(Comic, cid)
        if comic is not None:
            db.refresh(comic)
        why = refusal(db, comic, job_id=getattr(ctx, "job_id", None))
        if why is not None:
            skipped.append({"comic_id": cid, "reason": why[1]})
            if ctx is not None:
                ctx.fail_item(cid, why[1])
            continue
        if ctx is not None:
            ctx.update(message=comic.file_name)
        try:
            ids_moved = send_back(db, comic)
        except Exception as exc:  # noqa: BLE001 - one item never stops the others
            db.rollback()
            log.exception("Back to the Dump of %s failed", cid)
            skipped.append({"comic_id": cid, "reason": str(exc)})
            if ctx is not None:
                ctx.fail_item(cid, str(exc))
            continue
        done.update(ids_moved)
        moved.extend(ids_moved)
        items += 1
        files += len(ids_moved)
    if ctx is not None:
        ctx.update(progress=len(ids))
    return {"moved": items, "files": files, "skipped": skipped, "comic_ids": moved}
