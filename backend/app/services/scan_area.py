"""The watcher's changes in a library of audiobooks, video courses or podcasts: a scan of the folders they lie in, not
of the whole library (one changed track among thousands of files). The Dump's own folder of a kind is always scanned
whole.

A limited scan may only say something about what it looked at: the folders at the top of the library named by the
changes (an author's folder is looked at whole, so its files are grouped as in a full scan) and the loose files next to
them. Rows elsewhere stay as they are, but for those whose folder is gone, or back: their top folders are looked at too,
so an item moved to another author's folder is still found at both ends and keeps its row. When nothing at all is found
the whole library is asked, as it alone tells an emptied folder from a disk that is away. A change nobody reported waits
for the next full scan."""

from __future__ import annotations

import os
from collections.abc import Callable, Container, Iterable
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Library
from .out_of_sight import GONE


def _top(root: str, path: str) -> str | None:
    """The first name of ``path`` below ``root``; None when it does not lie there."""
    prefix = root.rstrip("/") + "/"
    return path[len(prefix):].split("/", 1)[0] or None if path.startswith(prefix) else None


def _other_state(path: str, missing: bool) -> bool:
    """The disk does not say what the row says (one look). A folder that cannot be looked at says nothing."""
    try:
        os.stat(path)
    except OSError as exc:
        return exc.errno in GONE and not missing
    return missing


def top_folders(db: Session, model, library: Library, changed: Iterable[Path]) -> set[str] | None:
    """The names at the top of the library a scan of ``changed`` has to look at; None: the whole library."""
    root = str(Path(library.path))
    names = {_top(root, str(path)) for path in changed}
    for path, missing in db.execute(select(model.path, model.missing).where(
            model.library_id == library.id, model.trashed.is_(False))):
        if (top := _top(root, path)) not in names and _other_state(path, missing):
            names.add(top)
    return None if None in names else names


def rows_in(rows: dict, root: Path, only: set[str] | None, found: Container[str]) -> dict:
    """The ``rows`` (by path) a scan of ``only`` can say something about: those below these names and those it found
    (the loose files at the top are always listed)."""
    if only is None:
        return rows
    return {path: row for path, row in rows.items() if path in found or _top(str(root), path) in only}


def scan_changed(db: Session, libraries: list[Library], paths: Iterable[Path], model, *,
                 in_area: Callable[[Library | None, Path], bool], scan_dump: Callable[..., dict],
                 scan_library: Callable[..., dict]) -> dict:
    """The areas ``paths`` lie in, each scanned once (listings + stat; only changed items are read)."""
    from .scanner import library_for_path

    touched: dict[int, tuple[Library, list[Path]]] = {}
    for path in map(Path, paths):
        library = library_for_path(libraries, path)
        if library is not None and library.enabled and in_area(library, path):
            touched.setdefault(library.id, (library, []))[1].append(path)
    total = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0}
    for library, changed in touched.values():
        stats = scan_dump(db, library) if library.is_dump \
            else scan_library(db, library, only=top_folders(db, model, library, changed))
        for k in total:
            total[k] += stats.get(k, 0)
    return total
