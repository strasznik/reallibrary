"""What the app's audiobook rows say about the files on disk (used by ``services/audiobooks.py`` when it groups files
into audiobooks and by its scan).

A row carries a listener's progress, links and edits, so no newer grouping rule may ever take a row apart or put it into
another one. ``Known`` answers whose a file or a subfolder is: a row's of its own (``separate``), the row's of the folder
above (``joined``: it is one of that row's stored tracks, or holds some), or nobody's. Only what is nobody's is grouped
by the rules. Every row counts, also a missing one (a disk that comes back) and a hidden one (in-place libraries).

``moved`` finds the rows whose files were moved or renamed outside the app: the stored tracks (relative path, size, date)
of a missing row, all found again below one new folder. The row goes there before the files are grouped, so its discs
stay its discs whatever the new folder is called.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Audiobook, AudioTrack, Library
from .moved_rows import may_go

if TYPE_CHECKING:
    from .audiobooks import Unit


def rel_of(folder: Path, path: Path) -> str:
    """``path`` (below ``folder``) from there. Asked several times per track of a whole library at every scan:
    ``Path.relative_to`` was most of the time of a scan that finds nothing new."""
    prefix, whole = str(folder).rstrip("/") + "/", str(path)
    if not whole.startswith(prefix):
        raise ValueError(f"{whole} is not below {folder}")
    return whole[len(prefix):]


class Known:
    """The audiobooks the app has a row for, by path. ``Known()`` without a database knows none."""

    def __init__(self, db: Session | None = None):
        self._db = db
        self._rows: dict[str, tuple[int | None, bool]] = {}  # path -> (row id, its files were there at the last scan)
        self._merged: set[str] = set()  # the file in their folder names their parts, never the row
        self._tracks: dict[str, tuple[frozenset[str], frozenset[str]]] = {}  # path -> (tracks, subfolders with some)
        if db is None:
            return
        for row_id, path, missing, parts in db.execute(
                select(Audiobook.id, Audiobook.path, Audiobook.missing, Audiobook.parts_json)):
            self._rows[path] = (row_id, not missing)
            if parts:
                self._merged.add(path)

    def hold(self, path: Path, tracks: Iterable[str]) -> None:
        """From now on there is an audiobook at ``path`` with these tracks (paths relative to it)."""
        rels = frozenset(tracks)
        self._rows.setdefault(str(path), (None, True))
        self._tracks[str(path)] = (rels, frozenset(r.split("/", 1)[0] for r in rels if "/" in r))

    def own(self, path: Path) -> bool:
        return str(path) in self._rows

    def plays(self, folder: Path, path: Path) -> bool:
        """``path`` is a track of the audiobook at ``folder``, or a subfolder with some of its tracks."""
        key = str(folder)
        if key not in self._rows:
            return False
        if key not in self._tracks:
            row_id = self._rows[key][0]
            self.hold(folder, self._db.scalars(select(AudioTrack.rel_path).where(AudioTrack.audiobook_id == row_id)))
        tracks, subfolders = self._tracks[key]
        rel = rel_of(folder, path)
        return rel in tracks or rel in subfolders

    def _holds(self, folder: Path, path: Path) -> bool:
        return str(folder) not in self._merged and self.plays(folder, path)

    def separate(self, folder: Path, path: Path) -> bool:
        """``path`` (a file or subfolder of ``folder``) is an audiobook of its own. When both rows claim it (one is a
        leftover), the one whose files were there last wins."""
        if str(path) not in self._rows:
            return False
        return not (self._holds(folder, path) and (self._rows[str(folder)][1] or not self._rows[str(path)][1]))

    def joined(self, folder: Path, path: Path) -> bool:
        """``path`` belongs to the audiobook at ``folder``."""
        return self._holds(folder, path) and not self.separate(folder, path)


@dataclass(frozen=True)
class Moved:
    row: Audiobook
    path: Path
    is_folder: bool
    tracks: tuple[str, ...]

    def grouped(self, unit: Unit | None) -> bool:
        """The audiobook found at the new place plays all tracks of the row."""
        return unit is not None and set(self.tracks) <= {unit.rel(p) for p, _st in unit.tracks}


def moved(db: Session, library: Library, units: list[Unit], known: Known, roots: list[Path],
          fresh: set[int]) -> list[Moved]:
    """The missing rows whose files lie at a new place among ``units`` (this scan's of ``library``, of paths without a
    row). ``fresh``: the ids that went missing in this scan, asked first. Database reads only, but for ``may_go``."""
    new = [u for u in units if not known.own(u.path)]
    if not new:
        return []
    files: dict[str, tuple[int, int]] = {}
    unit_of: dict[str, Unit] = {}
    by_name: dict[tuple[str, int, int], list[str]] = {}
    for unit in new:
        for path, st in unit.tracks + unit.others:
            if st.st_size:
                files[str(path)] = (st.st_size, int(st.st_mtime))
                unit_of[str(path)] = unit
                by_name.setdefault((path.name, st.st_size, int(st.st_mtime)), []).append(str(path))
    lost = list(db.scalars(select(Audiobook).where(Audiobook.missing.is_(True), Audiobook.trashed.is_(False))))
    lost.sort(key=lambda a: (a.id not in fresh, a.id))
    tracks: dict[int, list[tuple[str, int, int]]] = {}
    for audiobook_id, rel, size, mtime in db.execute(
            select(AudioTrack.audiobook_id, AudioTrack.rel_path, AudioTrack.size, AudioTrack.mtime)
            .join(Audiobook, Audiobook.id == AudioTrack.audiobook_id)
            .where(Audiobook.missing.is_(True), Audiobook.trashed.is_(False)).order_by(AudioTrack.idx)):
        tracks.setdefault(audiobook_id, []).append((rel, size, int(mtime)))
    out: list[Moved] = []
    used: set[str] = set()
    singles: dict[str, list[Moved]] = {}  # single-file rows found in one folder that reads as one audiobook now
    for row in lost:
        mine = tracks.get(row.id)
        if not mine:
            continue
        rel, size, mtime = mine[0]
        if (rel.rsplit("/", 1)[-1], size, mtime) not in by_name or not may_go(db, row, library):
            continue
        for place in by_name.get((rel.rsplit("/", 1)[-1], size, mtime), ()):
            if not place.endswith("/" + rel):
                continue
            base = Path(place[:-len(rel) - 1])
            paths = [f"{base}/{r}" for r, _s, _m in mine]
            if any(files.get(p) != (s, m) or p in used for p, (_r, s, m) in zip(paths, mine)):
                continue
            target, is_folder = base, True
            if len(mine) == 1 and "/" not in rel:  # one file: a book of its own there too, not a track among others
                unit = unit_of[place]
                if sum(1 for _p, st in unit.tracks if st.st_size) == 1:
                    target, is_folder = unit.path, unit.is_folder
                elif not row.is_folder:
                    used.add(place)
                    singles.setdefault(str(unit.path), []).append(Moved(row, Path(place), False, (rel,)))
                    break
                elif base == unit.path or base.name != Path(row.path).name \
                        or sum(1 for p, _st in unit.tracks if base in p.parents) > 1:
                    continue
            if target == base and (base in roots or known.own(base)):
                continue
            used.update(paths)
            out.append(Moved(row, target, is_folder, tuple(r for r, _s, _m in mine)))
            break
    for unit in new:  # a folder whose every file was a book of its own: they stay that; one book among tracks does not
        mates = singles.get(str(unit.path), [])
        if mates and len(mates) == sum(1 for _p, st in unit.tracks if st.st_size):
            out += mates
    return out
