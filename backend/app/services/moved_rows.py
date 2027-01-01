"""The rows of video courses and podcasts whose folder was moved or renamed outside the app: a missing row and a folder
without one that hold the same files are the same item, so the row goes there with its id, progress, notes and links.
(Audiobooks have ``audiobook_known.moved``: their files must also be grouped as the row holds them.)

The evidence is the files: all of them as they were (``stamp``), or most of the row's by relative path, size and date
when one was added or taken away on the same occasion. Two rows that fit one folder, or two folders that fit one row (a
copy), decide nothing: a new row is better than somebody's progress on the wrong item."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Library
from . import library_disk
from .out_of_sight import really_gone

File = tuple[str, int, int]  # path from the item's folder, size, date


def may_go(db: Session, row, library: Library) -> bool:
    """The row may go to a place found in ``library``. A Dump scan takes a row out of another library only when its files
    are gone from there: while that library's disk is away (its mount point may hold something else), the same files in
    the Dump are a copy."""
    return not library.is_dump or row.library.is_dump \
        or (really_gone(Path(row.path), Path(row.library.path)) and not library_disk.away(db, row.library))


def same_item(row: Collection[File], place: Collection[File], shared: int) -> bool:
    """``shared`` files of a row found again make the place its new one: more than half of them, at least two. One
    file is enough only when neither has another."""
    return (shared >= 2 and shared * 2 > len(row)) or (shared == len(row) == len(place) == 1)


def by_files(places: Mapping[str, Collection[File]], rows: Mapping[int, Collection[File]],
             allowed: Callable[[int], bool] = lambda _row: True) -> dict[str, int]:
    """Place -> the one row that fits it and no other place."""
    holders: dict[File, list[int]] = {}
    for row_id, files in rows.items():
        for f in files:
            holders.setdefault(f, []).append(row_id)
    fits: dict[str, list[int]] = {}
    for place, files in places.items():
        shared = Counter(r for f in files for r in holders.get(f, ()))
        fits[place] = [r for r, n in shared.items() if same_item(rows[r], files, n) and allowed(r)]
    claims = Counter(r for found in fits.values() for r in found)
    return {place: found[0] for place, found in fits.items() if len(found) == 1 and claims[found[0]] == 1}


def rows_at(db: Session, model, library: Library, found: Iterable, look: Callable[[object], tuple[str, Collection[File]]],
            files_of: Callable[[Session, Collection[int]], Mapping[int, Collection[File]]]) -> dict[str, object]:
    """Path -> the missing row whose files are there now. ``found``: what a scan found without a row, ``look`` its stamp
    and files; ``files_of``: the stored files of these rows. Database reads only, but for ``may_go``."""
    places: dict[str, tuple[str, Collection[File]]] = {}
    for item in found:
        try:
            places[str(item.path)] = look(item)
        except Exception:  # noqa: BLE001 - an odd name: the scan says so when it comes to it
            continue
    if not places:
        return {}
    lost = {r.id: r for r in db.scalars(select(model).where(model.missing.is_(True), model.trashed.is_(False))
                                        .order_by(model.id))}
    out: dict[str, object] = {}
    for path, (stamp, _files) in places.items():
        row = next((r for r in lost.values() if stamp and r.stamp == stamp and may_go(db, r, library)), None)
        if row is not None:
            out[path] = lost.pop(row.id)
    rest = {path: files for path, (_stamp, files) in places.items() if path not in out and files}
    if rest and lost:
        out.update({path: lost[row_id] for path, row_id in by_files(
            rest, files_of(db, lost), lambda row_id: may_go(db, lost[row_id], library)).items()})
    return out
