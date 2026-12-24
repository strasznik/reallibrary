"""Book file names on disk follow the names the app cleaned. A book filed as
"zqkowal-z-doliny-tom-2-...-ebookpoint.epub" keeps that name after its title and cycle were fixed in the app (Admin ->
Tools -> Book names); Tidy up folders (services/reorganize.py, also the daily cleanup with ``auto_tidy_folders``) now
renames it too:

* a book: ``<Title>.<ext>``; a volume of a cycle: ``<Cycle> <NN> - <Title>.<ext>`` (NN = the volume number, two
  digits); an edition the app knows is added as " (<edition>)"; every part path-safe and capped in bytes
  (``organizer.safe_file_name``, the Dump accept's helper for its other formats and magazines);
* one stem for the whole book: its other formats get the book's stem with their own type; an attachment keeps its
  relation to the book's name ("<old stem> - maps.pdf" -> "<new stem> - maps.pdf", "<old stem>.zip" ->
  "<new stem>.zip"); any other attachment and a second file of one type (a quality version whose name is no
  "<stem>" or "<stem> - ...") keep their names;
* Books libraries only: comics, manga, artbooks and magazines (named by their own rule on accept) are never renamed;
* never: a file whose name is locked (locked field ``file_name``: an undone rename, a "Restore original name"), a
  book without a real title (empty, still the shop slug, a working title of the PDF, an Anna's Archive name), and a
  slug-named file while the book names pass or the AI's book names job is still to run (the slug is what they read).

Every rename is remembered: ``Comic.original_name`` (the name it arrived with, as every app rename;
"Restore original name" in the editor) and a ``FileRename`` row per file (Admin -> Libraries -> Tidy up folders ->
"Renamed files", Undo per book). The move itself is ``reorganize.apply``'s (safe_move, sidecar along, a commit per
file); here: the names, the log, the undo and what follows a rename (sidecars naming the book's file, the full-text
index's stamp)."""

from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..models import KIND_BOOK, ROLE_ATTACHMENT, ROLE_FORMAT, Comic, FileRename, Job, utcnow

log = logging.getLogger(__name__)

LOCK = "file_name"  # locked field: the user took the app's file name back; tidy never renames the file again
ALREADY_UNDONE = "This rename was already undone"
NOT_FOUND = "Rename not found"
NAMES_JOBS = ("book_titles_pass", "book_titles_ai")


def new_batch() -> str:
    return uuid.uuid4().hex[:12]


def real_ext(name: str) -> str:
    """The file's type as its name spells it (".EPUB" stays upper case; ".fb2.zip" whole)."""
    from .books import file_ext

    ext = file_ext(name)
    return name[len(name) - len(ext):] if ext else ""


def stem_of(name: str) -> str:
    return name[:len(name) - len(real_ext(name))]


def volume_label(number: str | None) -> str:
    """"2" -> "02", "2.5" -> "02.5", "III" stays."""
    n = (number or "").strip()
    m = re.match(r"^0*(\d+)(.*)$", n)
    return f"{m.group(1).zfill(2)}{m.group(2)}" if m else n


def names_pending(db: Session) -> bool:
    """The book names pass has not run yet, or it or the AI's book names job waits or runs: a slug-named file keeps
    its name until they had their say (they read the slug)."""
    from .. import settings_store
    from .book_titles import PASS_KEY

    if PASS_KEY not in (settings_store.get_setting(db, "_startup_passes_done") or []):
        return True
    return db.scalar(select(Job.id).where(Job.type.in_(NAMES_JOBS), Job.status.in_(("queued", "running")))
                     .limit(1)) is not None


def real_title(comic: Comic) -> str | None:
    """The book's title when it is a real one (not the slug, not a working title, not an Anna's Archive name)."""
    from .book_titles import SEP, base_stem
    from .books import junk_meta_title, slug_like

    title = " ".join((comic.title or "").split())
    if not title:
        return None
    stem = base_stem(comic.file_name)
    if slug_like(title, stem) or junk_meta_title(title, stem) or SEP in title:
        return None
    return title


def book_stem(comic: Comic, *, pending: bool = False) -> str | None:
    """The stem a book's own row (and so every file of the book) should have; None: the name stays."""
    from .books import read_slug

    if comic.file_role == ROLE_ATTACHMENT:
        return None
    title = real_title(comic)
    if title is None:
        return None
    if pending and read_slug(stem_of(comic.file_name)) is not None:
        return None
    series = comic.series.name if comic.series is not None else comic.series_name
    return stem_for(title, series, comic.number, comic.edition)


def stem_for(title: str, series: str | None = None, number: str | None = None, edition: str | None = None) -> str:
    """"<Title>", "<Cycle> NN - <Title>" (a cycle that is not only the title, with a volume number), plus
    " (<edition>)"; path-safe and capped (``organizer._safe_component``). Also the Dump's shared stem of a book whose
    formats came with Anna's Archive or shop names (``dump_books.group_stem``)."""
    from .book_cycles import stand_in
    from .organizer import _safe_component

    title = " ".join((title or "").split())
    series = " ".join((series or "").split())
    stem = title
    if series and not stand_in(series, title) and (number or "").strip():
        stem = f"{series} {volume_label(number)} - {title}"
    if edition and edition.strip().casefold() not in stem.casefold():
        stem = f"{stem} ({edition.strip()})"
    return _safe_component(stem)


def _prefix_rest(stem: str, base: str) -> str | None:
    """What follows the book's stem in a file of the book ("Old - maps" -> " - maps"); None when it does not start
    with it followed by a separator (book_files._prefixed)."""
    from .book_files import _prefixed

    if stem.casefold() == base.casefold():
        return ""
    if base and _prefixed(stem.casefold(), base.casefold()):
        return stem[len(base):]
    return None


def main_name(main: Comic, *, pending: bool = False) -> str:
    """The file name a book's own row should have (its current one when it stays)."""
    from .library import locked_fields
    from .organizer import safe_file_name

    if LOCK in locked_fields(main):
        return main.file_name
    new_stem = book_stem(main, pending=pending)
    if new_stem and new_stem != stem_of(main.file_name):
        return safe_file_name(new_stem, real_ext(main.file_name))
    return main.file_name


def former_stems(db: Session, book_ids: list[int]) -> dict[int, list[str]]:
    """{book id: stems the book's own file had before}: the name it arrived with and the old name of its last rename
    that was not undone. A tidy-up that stopped halfway (the book renamed, an attachment not) still finds the
    attachment's relation to the book's name on the next run."""
    out: dict[int, list[str]] = {}
    ids = sorted(set(book_ids))
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for comic_id, old_name in db.execute(select(FileRename.comic_id, FileRename.old_name)
                                             .where(FileRename.comic_id.in_(chunk), FileRename.undone_at.is_(None))
                                             .order_by(FileRename.id)):
            out[comic_id] = [stem_of(old_name)]  # the last one wins
        for comic_id, original in db.execute(select(Comic.id, Comic.original_name)
                                             .where(Comic.id.in_(chunk), Comic.original_name.is_not(None))):
            stem = stem_of(original or "")
            if stem and stem not in out.setdefault(comic_id, []):
                out[comic_id].append(stem)
    return out


def beside(base: str, rest: str, ext: str) -> str:
    """The name of a file that goes with a book's file named ``base``, a stem as it is on the disk: whole, shortened only
    where the file system has no room for it (``organizer.safe_file_name`` caps the names made from a title)."""
    from .safe_move import file_name_limit, fit_name

    return fit_name(base + rest, ext, limit=file_name_limit())


def member_names(main: Comic, members: list[Comic], base: str, *, old_stems: list[str] | tuple = ()) -> dict[int, str]:
    """{comic id: file name} for a book's other formats and attachments, named after ``base``: the stem the book's own
    file gets (its final name, a " (n)" included). An attachment keeps what follows the book's name, matched against
    the book's current stem and the stems it had before (``old_stems``)."""
    from .books import file_ext
    from .library import locked_fields

    types: dict[str, int] = {}
    for c in [main, *members]:
        types[file_ext(c.file_name)] = types.get(file_ext(c.file_name), 0) + 1
    stems = sorted({s for s in (stem_of(main.file_name), *old_stems) if s}, key=len, reverse=True)
    out: dict[int, str] = {}
    for c in members:
        name = c.file_name
        out[c.id] = name
        if LOCK in locked_fields(c):
            continue
        ext = real_ext(name)
        stem = stem_of(name)
        rest = next((r for r in (_prefix_rest(stem, s) for s in stems) if r is not None), None)
        if rest is None and c.file_role == ROLE_FORMAT and types.get(file_ext(name)) == 1:
            rest = ""  # another format of the book named otherwise: one stem for the book
        if rest is None:
            continue  # an attachment of its own name, a second file of one type: its name stays
        wanted = beside(base, rest, ext)
        if wanted != name:
            out[c.id] = wanted
    return out


def wanted_names(main: Comic, members: list[Comic], *, pending: bool = False, base: str | None = None,
                 old_stems: list[str] | tuple = ()) -> dict[int, str]:
    """{comic id: file name} for a book's own row and its files (another format, an attachment). A name that stays is
    its current one. ``base``: the stem the book's file really gets (the plan's " (n)"); else its wanted stem."""
    name = main_name(main, pending=pending)
    out = {main.id: name}
    out.update(member_names(main, members, stem_of(name) if base is None else base, old_stems=old_stems))
    return out


def numbered(name: str, wanted: str) -> bool:
    """``name`` is ``wanted`` with a " (n)" (n >= 2) the way a taken name gets it (``safe_move.fit_name``)."""
    from .safe_move import file_name_limit, fit_name

    ext = real_ext(wanted)
    if real_ext(name) != ext:
        return False
    m = re.match(r"^(.*) \((\d+)\)$", stem_of(name))
    if not m or int(m.group(2)) < 2:
        return False
    return fit_name(stem_of(wanted), ext, f" ({int(m.group(2))})", limit=file_name_limit()) == name


def held_in_database(db: Session) -> list[str]:
    """The paths of no file in a library that ``safe_move.move_file`` skips all the same: missing and trashed comics,
    trash items, variant covers (``organizer.path_in_database``, read once for a whole plan)."""
    from ..models import TrashItem, VariantCover

    return [path for query in (select(Comic.path).where(or_(Comic.missing.is_(True), Comic.trashed.is_(True))),
                               select(TrashItem.trash_path), select(VariantCover.path))
            for path in db.scalars(query) if path]


def free_name(folder: Path, wanted: str, taken: set[str], own: str | None) -> str:
    """``wanted``, or "<stem> (n)<ext>" when another file holds it: a path in ``taken`` (what the plan gives already and
    what the database holds), a file on the disk or another file's sidecar. The file's own current path counts as free,
    also in another spelling on a disk that ignores case. A file already named "<wanted stem> (n)" in that folder keeps
    its name while the plain name is held (no "(2)" -> "(3)" -> "(2)" on every run)."""
    from .safe_move import file_name_limit, fit_name, same_entry
    from .sidecar import sidecar_path

    def free(name: str) -> bool:
        path = folder / name
        if own is not None and same_entry(own, path):
            return True
        return str(path) not in taken and not path.exists() and not sidecar_path(path).exists()

    if free(wanted):
        return wanted
    if own is not None and Path(own).parent == folder and numbered(Path(own).name, wanted):
        return Path(own).name
    ext = real_ext(wanted)
    stem = stem_of(wanted)
    for i in range(2, 1000):
        candidate = fit_name(stem, ext, f" ({i})", limit=file_name_limit())
        if free(candidate):
            return candidate
    return wanted


def library_book(comic: Comic) -> bool:
    return comic.library is not None and comic.library.kind == KIND_BOOK and not comic.library.is_dump


# --- the log and the undo --------------------------------------------------------------------------------------

def remember(db: Session, comic: Comic, book_id: int, old_name: str, new_name: str, *, batch: str,
             by: str | None = None) -> None:
    """In the move's own commit: ``Comic.original_name`` (once) and a ``FileRename`` row."""
    from .library import note_rename

    note_rename(comic, old_name, new_name)
    db.add(FileRename(comic_id=comic.id, book_id=book_id, old_name=old_name[:512], new_name=new_name[:512],
                      batch=batch, by=(by or audit.current_actor() or "")[:64] or None))


def follow_up(db: Session, comics: list[Comic], moved: list[tuple[int, str, str]]) -> None:
    """After renames are committed: the sidecars of the renamed files and of the files that name their book's file
    ("book": {"of": ...}), links waiting for a book under its old name (``book_ref``), the full-text index's stamps
    (a renamed file is not read again). Best effort."""
    from .library import save_sidecar

    seen: set[int] = set()
    try:
        for c in comics:
            if c.id in seen or c.missing or c.trashed:
                continue
            seen.add(c.id)
            save_sidecar(db, c)
            if c.book_id is None:
                for child in db.scalars(select(Comic).where(Comic.book_id == c.id, Comic.missing.is_(False),
                                                            Comic.trashed.is_(False))):
                    if child.id not in seen:
                        seen.add(child.id)
                        save_sidecar(db, child)
        for _cid, old, new in moved:
            old_name, new_name = Path(old).name, Path(new).name
            if old_name == new_name:
                continue
            folders = {str(Path(old).parent), str(Path(new).parent)}
            for waiting in db.scalars(select(Comic).where(Comic.book_ref == old_name)):
                if str(Path(waiting.path).parent) in folders:
                    waiting.book_ref = new_name[:512]
        db.commit()
    except Exception:  # noqa: BLE001 - the files are renamed and committed; the next write makes new sidecars
        db.rollback()
        log.exception("After renaming book files: sidecars or links not written")
    try:
        from . import fulltext

        fulltext.follow_moves(moved)
    except Exception:  # noqa: BLE001
        log.exception("After renaming book files: full-text stamps not carried over")
    try:  # the user's notes and files of a renamed item go with its new name
        from . import own_files

        own_files.follow_all(db)
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("After renaming book files: own notes and files did not follow")


def renames(db: Session, limit: int = 200) -> list[dict]:
    """The renames that can be undone, newest first, one entry per book and batch: {id, comic_id, book_id, files:
    [{comic_id, old_name, new_name}], at, by}."""
    rows = list(db.scalars(select(FileRename).where(FileRename.undone_at.is_(None))
                           .order_by(FileRename.id.desc()).limit(limit * 4)))
    groups: dict[tuple[str, int], dict] = {}
    for r in rows:
        key = (r.batch, r.book_id)
        if key not in groups:
            if len(groups) >= limit:
                continue
            groups[key] = {"id": r.id, "book_id": r.book_id, "comic_id": r.book_id, "files": [],
                           "at": r.created_at.isoformat() + "Z" if r.created_at else None, "by": r.by}
        groups[key]["files"].append({"comic_id": r.comic_id, "old_name": r.old_name, "new_name": r.new_name})
    for g in groups.values():
        g["files"].sort(key=lambda f: f["comic_id"] != g["book_id"])
    return list(groups.values())


def undo(db: Session, rename_id: int, *, by: str | None = None) -> dict:
    """Takes a book's renames of one tidy-up back (every file of that book renamed in the same batch): each file gets
    its old name in the folder it is in now (the folder stays the template's), never over another file, and its name
    is locked (tidy never renames it again). A file renamed or moved out since keeps its name ("skipped"); a file whose
    old name is taken right now stays in the list for another try (0.90). The caller
    holds FILES_LOCK and DUMP_LOCK (a request: api/admin.py); commits."""
    from . import safe_move
    from .library import lock

    row = db.get(FileRename, rename_id)
    if row is None:
        raise LookupError(NOT_FOUND)
    if row.undone_at is not None:
        raise ValueError(ALREADY_UNDONE)
    rows = list(db.scalars(select(FileRename).where(FileRename.batch == row.batch, FileRename.book_id == row.book_id,
                                                    FileRename.undone_at.is_(None))))
    moves: list[tuple[Path, Path, safe_move.Stamp | None]] = []
    done: list[Comic] = []
    pairs: list[tuple[int, str, str]] = []
    skipped = 0
    now = utcnow()
    for r in rows:
        comic = db.get(Comic, r.comic_id)
        if comic is None or comic.missing or comic.trashed or comic.file_name != r.new_name:
            r.undone_at = now  # 0.90: gone or renamed since: this rename can never be taken back
            skipped += 1
            continue
        src = Path(comic.path)
        dest = src.with_name(r.old_name)
        try:
            before = safe_move.stamp(src)
            safe_move.move_file(src, dest, db=db, unique=False)
        except FileExistsError:
            skipped += 1
            log.warning("Undo of a book file rename: %s is taken, %s keeps its name", dest, src.name)
            continue
        except OSError as exc:
            skipped += 1
            log.warning("Undo of a book file rename: cannot rename %s: %s", src, exc)
            continue
        r.undone_at = now  # 0.90: only a file that really got its old name back (a taken name can be tried again)
        moves.append((src, dest, before))
        safe_move.move_sidecar(src, dest)
        iostats.record("file_move")
        comic.path, comic.file_name = str(dest), dest.name
        if comic.original_name == dest.name:
            comic.original_name = None  # back at the name it arrived with
        lock(comic, LOCK)
        done.append(comic)
        pairs.append((comic.id, str(src), str(dest)))
    for comic in done:
        audit.record("rename undone", comic.id, comic.file_name, next(s for s, d, _ in moves if str(d) == comic.path),
                     comic.path)
    safe_move.commit_or_move_back(db, moves)
    follow_up(db, done, pairs)
    return {"undone": len(done), "skipped": skipped, "comic_ids": [c.id for c in done]}
