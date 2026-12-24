"""Put library files where the folder template says (Admin -> Naming -> "Tidy up folders").

Files land in ``<library>/<folder template>/`` when they are accepted from the Dump. Later changes leave them
behind: a publisher learned afterwards (comics filed in "Unknown Publisher"), a merged publisher, a renamed series.
``plan`` lists every library file whose folder differs from the one the template gives today (database only);
``apply`` (job ``reorganize_folders``) moves them, with their sidecars, keeping the file names, one by one, and
removes the folders left empty. A book's other formats and attachments go with the book. 0.70: Books libraries by
author (services/book_folders.py). Book files also get the book's name ("<Title>.<ext>",
"<Cycle> <NN> - <Title>.<ext>", services/book_file_names.py), logged for an undo; other libraries keep their names.
The ``metadata.opf`` and ``cover.jpg`` of a book alone in its folder go along (services/book_opf.py).
On a disk that ignores case a folder that is only spelled otherwise is spelled anew instead (services/folder_case.py).
"""

import logging
import os
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .. import audit, iostats, settings_store
from ..models import KIND_BOOK, KIND_MAGAZINE, Comic, Library, Series
from . import folder_case

log = logging.getLogger(__name__)


def _folder_parts(db: Session, comic: Comic, template: str) -> list[str]:
    from .organizer import UNKNOWN_PUBLISHER, _safe_component, render_template, safe_folder
    from .publishers import canonical

    series = comic.series.name if comic.series is not None else (comic.series_name or Path(comic.file_name).stem)
    # the series' publisher first: a series stays in one folder even when its files name different publishers
    series_pub = comic.series.publisher.name if comic.series is not None and comic.series.publisher else None
    if series_pub and series_pub.strip().lower() == UNKNOWN_PUBLISHER.lower():
        series_pub = None  # the placeholder folder name is no publisher
    publisher = series_pub or comic.publisher_name
    if publisher and publisher.strip().lower() == UNKNOWN_PUBLISHER.lower():
        publisher = None
    values = {
        # the stored name and the user's merges only: the shared list changes names on input and in Admin -> Tools ->
        # Publisher names, never through a folder move
        "publisher": _safe_component(canonical(db, publisher, listed=False) or UNKNOWN_PUBLISHER),
        "series": _safe_component(series or "Unknown Series"),
        "year": str(comic.year) if comic.year else "",
        "number": "",
        "format": "",
        "title": _safe_component(comic.title) if comic.title else "",
    }
    folder = render_template(template, values)
    return [safe_folder(p) for p in folder.split("/") if p.strip()]


class _Folders(NamedTuple):
    of: dict[int, Path]  # comic id -> the folder its file belongs in
    blind: set[int]  # libraries on a disk that ignores case


def _folders(db: Session, libs: dict[int, Library], comics: list[Comic], by_id: dict[int, Comic]) -> _Folders:
    """Where the template puts every file, spelled the way its disk can hold it."""
    from .book_folders import for_comic, linked_authors
    from .magazines import folder_parts

    template = settings_store.get_setting(db, "folder_template") or "{publisher}/{series}"
    authors = linked_authors(db) if any(lib.kind == KIND_BOOK for lib in libs.values()) else {}
    parts: dict[int, dict[int, tuple[str, ...]]] = {lib_id: {} for lib_id in libs}
    for c in comics:
        owner = by_id.get(c.book_id) if c.book_id else c  # a book's other formats follow the book's folder
        if owner is None:
            continue
        lib = libs[c.library_id]
        # 0.70: a Books library by author ("{author}/{series}", "{author}/{title}"); its other formats and
        # attachments follow the book's row
        if lib.kind == KIND_BOOK:
            found = for_comic(db, owner, authors)
        elif lib.kind == KIND_MAGAZINE:  # the magazine layout of the Dump accept, never the comic template
            found = folder_parts(owner)
        else:
            found = _folder_parts(db, owner, template)
        parts[lib.id][c.id] = tuple(found)
    of: dict[int, Path] = {}
    blind: set[int] = set()
    for lib_id, wanted in parts.items():
        root = Path(libs[lib_id].path)
        paths = [c.path for c in comics if c.library_id == lib_id]
        spelled: dict[tuple[str, ...], tuple[str, ...]] = {}
        if folder_case.ignored_by(paths):
            blind.add(lib_id)
            spelled = folder_case.agreed(root, paths, wanted.values())
        of.update((comic_id, Path(root, *spelled.get(p, p))) for comic_id, p in wanted.items())
    return _Folders(of, blind)


def plan(db: Session, library_id: int | None = None) -> list[dict]:
    """Files whose folder is not the template's, or book files whose name is not the book's
    (services/book_file_names.py): [{comic_id, library, from, to, rename}] (paths relative to the library), and at most
    one of "along" / "stay" on a book's first file: the names of the record and the cover that go with it or stay behind
    (``_records``). Reads the database, and the disk only for the names files would get and the folders books leave. The
    plan never sends two files to one path: a taken name gets " (n)" here already."""
    with settings_store.read_once(db):
        return _plan(db, library_id)


def _plan(db: Session, library_id: int | None) -> list[dict]:
    from . import book_file_names

    libs = {lib.id: lib for lib in db.scalars(select(Library).where(Library.is_dump.is_(False),
                                                                    Library.enabled.is_(True)))
            if not lib.in_place}  # an in-place library is never tidied (its files stay where they are)
    if library_id:
        libs = {k: v for k, v in libs.items() if k == library_id}
    q = select(Comic).where(Comic.library_id.in_(list(libs)), Comic.missing.is_(False), Comic.trashed.is_(False)) \
        .options(selectinload(Comic.series).joinedload(Series.publisher))
    comics = sorted(db.scalars(q), key=lambda c: c.id)
    by_id = {c.id: c for c in comics}
    # book files are named after the book; Books libraries only (never comics or magazines)
    book_lib = any(lib.kind == KIND_BOOK for lib in libs.values())
    pending = book_file_names.names_pending(db) if book_lib else False
    members: dict[int, list[Comic]] = {}
    for c in comics:
        if c.book_id and c.book_id in by_id:
            members.setdefault(c.book_id, []).append(c)
    old_stems = book_file_names.former_stems(
        db, [c.id for c in comics if c.book_id is None and libs[c.library_id].kind == KIND_BOOK]) if book_lib else {}
    folders = _folders(db, libs, comics, by_id)
    # every current path (a file moving away too: a swap takes two runs) and what the move itself would skip (a missing
    # row, a trash item; a file on the disk is seen by free_name)
    held = book_file_names.held_in_database(db)
    taken = {lib_id: folder_case.Names([*(c.path for c in comics if c.library_id == lib_id), *held],
                                       fold=lib_id in folders.blind) for lib_id in libs}
    names: dict[int, str] = {}
    out = []
    # 0.90: a book's own row first, then its files: they are named after the name the book's file really gets
    # (its " (n)" included), so a second book of one title never splits its formats over two stems
    for c in sorted(comics, key=lambda c: (c.book_id or c.id, c.book_id is not None, c.id)):
        target_dir = folders.of.get(c.id)
        if target_dir is None:
            continue
        lib = libs[c.library_id]
        main_book = c.book_id is None and lib.kind == KIND_BOOK
        current = Path(c.path)
        wanted = book_file_names.main_name(c, pending=pending) if main_book else names.get(c.id, current.name)
        if lib.id in folders.blind and folder_case.composed(wanted) == folder_case.composed(current.name):
            wanted = current.name  # the same name to this disk: it keeps the Unicode form it has
        name = current.name
        if current.parent != target_dir or wanted != current.name:
            name = book_file_names.free_name(target_dir, wanted, taken[lib.id], c.path)
        if main_book:
            names.update(book_file_names.member_names(c, members.get(c.id, []), book_file_names.stem_of(name),
                                                      old_stems=old_stems.get(c.id, ())))
        if target_dir / name == current:
            continue
        try:
            rel_from = current.relative_to(lib.path)
        except ValueError:
            continue
        taken[lib.id].add(str(target_dir / name))
        out.append({"comic_id": c.id, "library": lib.name, "from": str(rel_from),
                    "to": str((target_dir / name).relative_to(lib.path)), "rename": name != current.name})
    _records([lib for lib in libs.values() if lib.kind == KIND_BOOK], comics, folders, out)
    out.sort(key=lambda x: (x["library"], x["to"].lower()))
    return out


def _records(libs: list[Library], comics: list[Comic], folders: _Folders, out: list[dict]) -> None:
    """Marks the books whose ``metadata.opf`` and ``cover.jpg`` go along ("along"): both folders are this one book's and
    nothing else is left in the old one. Else the item says that they stay ("stay")."""
    from . import book_opf
    from .sidecar import sidecar_path

    roots = {lib.id: Path(lib.path) for lib in libs}
    now: dict[Path, list[Comic]] = {}
    later: dict[Path, set[int]] = {}  # folder -> the books in it after the moves
    for c in comics:
        if c.library_id in roots:
            here = Path(c.path).parent
            now.setdefault(here, []).append(c)
            later.setdefault(folders.of.get(c.id, here), set()).add(c.book_id or c.id)
    by_id = {c.id: c for c in comics}
    seen: set[Path] = set()
    for item in out:  # a book's own file first
        comic = by_id[item["comic_id"]]
        here = Path(comic.path).parent
        if comic.library_id not in roots or here in seen:
            continue
        target = Path(roots[comic.library_id], item["to"]).parent
        if target == here:
            continue
        seen.add(here)
        leaving = [Path(c.path) for c in now[here]]
        found, alone = book_opf.beside(here, {p.name for path in leaving for p in (path, sidecar_path(path))})
        if not found:
            continue
        book = {comic.book_id or comic.id}
        own = {c.book_id or c.id for c in now[here]} == book == later[target] and here not in later
        free = not any(os.path.lexists(target / name) for name in found)
        item["along" if own and alone and free else "stay"] = found


def _follow_stem(dest: Path, planned: str, got: str) -> Path:
    """A book file's planned destination with the stem its book's own file really got ("Title.pdf" -> "Title
    (2).pdf" when the book's EPUB became "Title (2).epub" at the move)."""
    from . import book_file_names

    rest = book_file_names._prefix_rest(book_file_names.stem_of(dest.name), planned)
    if rest is None:
        return dest
    return dest.with_name(book_file_names.beside(got, rest, book_file_names.real_ext(dest.name)))


def apply(db: Session, library_id: int | None = None, progress=None) -> dict:
    from . import book_file_names, book_opf, safe_move
    from .folders import prune_empty
    from .library import note_rename

    moved = failed = renamed = 0
    batch = book_file_names.new_batch()
    items = plan(db, library_id)
    # 0.90: a book's own file first; its other formats and attachments take the stem it really got (a " (n)" the
    # move added because a file took the name meanwhile) and stay where they are when it did not move
    rows = {item["comic_id"]: db.get(Comic, item["comic_id"]) for item in items}
    items.sort(key=lambda item: rows[item["comic_id"]] is not None and rows[item["comic_id"]].book_id is not None)
    planned_mains = {item["comic_id"] for item in items
                     if rows[item["comic_id"]] is not None and rows[item["comic_id"]].book_id is None}
    stems: dict[int, tuple[str, str]] = {}  # book id -> (planned stem, the stem its file got)
    stuck: set[int] = set()  # books whose own file did not move: their files wait for the next run
    records = {(item["library"], Path(item["from"]).parent) for item in items if item.get("along")}
    done: list[tuple[int, str, str]] = []
    renamed_rows: list[Comic] = []
    blind: dict[int, bool] = {}  # library id -> its disk ignores case
    spelled: dict[Path, Path] = {}  # its folders looked at in this run (folder_case.spell_way)
    for i, item in enumerate(items):
        if progress:
            progress(i, len(items), item["from"])
        comic = rows[item["comic_id"]]
        if comic is None or comic.missing:
            stuck.add(item["comic_id"])
            continue
        if comic.book_id is not None and comic.book_id in planned_mains and comic.book_id in stuck:
            continue
        lib = comic.library
        src = Path(comic.path)
        dest = Path(lib.path, item["to"])
        if comic.book_id in stems:
            dest = _follow_stem(dest, *stems[comic.book_id])
        moves: list[tuple] = []  # the file while its move is not committed: goes back on any failure
        try:
            if not src.exists():
                stuck.add(comic.id)
                continue
            if lib.id not in blind:
                blind[lib.id] = safe_move.ignores_case(src)
            if blind[lib.id]:
                dest = folder_case.spell_way(db, Path(lib.path), dest.parent, spelled) / dest.name
                src, was = Path(comic.path), Path(lib.path, item["from"])
                if src == dest:  # only a folder on the way was spelled otherwise (or could not be spelled anew)
                    moved += src != was
                    failed += src == was
                    done.append((comic.id, str(was), str(dest)))
                    continue
            before = safe_move.stamp(src)
            dest = safe_move.move_file(src, dest, db=db)  # never over a file that took the name meanwhile
            moves.append((src, dest, before))
            safe_move.move_sidecar(src, dest)
            iostats.record("file_move")
            comic.path, comic.file_name = str(dest), dest.name
            if dest.name != src.name:  # a book named after the book (or a " (n)"): never for good
                if book_file_names.library_book(comic):
                    book_file_names.remember(db, comic, comic.book_id or comic.id, src.name, dest.name, batch=batch)
                else:
                    note_rename(comic, src.name, dest.name)
            # file by file: a stop halfway leaves each moved file where the database says; a failure up to the
            # commit puts the file back (verified, below)
            db.commit()
            moves.clear()
            audit.record("tidy rename" if dest.name != src.name else "tidy up", comic.id, dest.name, src, dest)
            if (item["library"], Path(item["from"]).parent) in records:  # once the last file of the book has left
                book_opf.follow(src.parent, dest.parent, comic.id)
            prune_empty(src.parent, Path(lib.path))
            moved += 1
            done.append((comic.id, str(src), str(dest)))
            if comic.book_id is None:
                planned = Path(lib.path, item["to"]).name
                if dest.name != planned:
                    stems[comic.id] = (book_file_names.stem_of(planned), book_file_names.stem_of(dest.name))
            if dest.name != src.name:
                renamed += 1
                renamed_rows.append(comic)
        except Exception as exc:  # noqa: BLE001 - one file that cannot move must not stop the others
            db.rollback()
            for original, moved_to, stamp in moves:
                safe_move.move_back(original, moved_to, stamp)
            log.warning("Cannot move %s to %s: %s", src, dest, exc)
            failed += 1
            stuck.add(item["comic_id"])
    if done:
        book_file_names.follow_up(db, renamed_rows, done)
    from .variants import follow_all

    variants_moved = follow_all(db)  # 0.29: a series' variant covers follow its comics' folder
    return {"moved": moved, "failed": failed, "planned": len(items), "renamed": renamed,
            "variants_moved": variants_moved}
