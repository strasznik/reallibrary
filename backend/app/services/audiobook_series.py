"""An audiobook's series (an item in a folder may take the folder's name as its series; the example:
``Dump/Audiobooks/Wiedźmin/Wiedźmin - Tom I - Ostatnie zyczenie/1..6``).

``Audiobook.series`` (a name) and ``Audiobook.series_index`` (the volume, a number) are proposed in the Dump from the
folders only (no tags are read; ``propose_dump`` works on the database rows after every Dump scan, a merge and a
split, so a row that did not change on disk gets them too):

* the audiobook's own folder is its unit folder, or, for a part folder that is only a number or a disc ("1", "CD2":
  the parts of one audiobook before a merge), the folder above it; a single file counts by its name;
* the series folder is the folder right above the own folder, below the intake folder (``Dump/Audiobooks`` itself is
  never a series);
* it is a series when the own folder's name starts with the series folder's name ("Wiedźmin - Tom I - ..." in
  "Wiedźmin"), or the own folder's name says a volume ("Tom 2", "Vol. 3", "Part IV", "02 - ..."), or the series folder
  holds two or more audiobooks' own folders; never when the series folder's name is the audiobook's author
  (``authors.author_key``: "Author/Title" is the library's layout, "Author/Author - Title" a common one), unless the own
  folder starts with it AND says a volume ("Cycle/Cycle - Tom I": a scan without tags takes the top folder as the
  author);
* the volume comes from the own folder's name ("Tom I" -> 1, "Tom1", "02 - Title"), else from the title.

The user's edit locks the fields (``locked_fields_json``, like the title); an accept locks them too, so a library
scan never changes them. For library rows without a series the corrections review proposes one, from the linked book or
the title (``from_title``, services/audiobook_corrections.py); nothing is written without the administrator. The accept
keeps the Author/Title layout (the library has no series folder level today).
"""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Audiobook, Library

FIELDS = ("series", "series_index")
# a part of one audiobook (before a merge): only a number ("1", "02.") or a disc ("CD1")
_PART = re.compile(r"^\s*\d{1,3}\s*[.)]?\s*$")


def _fold(text: str) -> str:
    from .dump_search import fold

    return re.sub(r"[\W_]+", " ", fold(text or "")).strip()


def _is_part(name: str) -> bool:
    from .audiobooks import DISC_DIR

    return bool(_PART.match(name) or DISC_DIR.match(name))


def own_index(rel_parts: list[str]) -> int | None:
    """The index of the audiobook's own folder in its path parts below the intake folder (a single file: its name
    without the type), when a series folder is above it; else None."""
    i = len(rel_parts) - 1
    while i > 0 and _is_part(rel_parts[i]):
        i -= 1
    return i if i >= 1 else None


def own_and_series(rel_parts: list[str]) -> tuple[str, str] | None:
    """(own folder name, series folder name), or None."""
    i = own_index(rel_parts)
    return (rel_parts[i], rel_parts[i - 1]) if i is not None else None


def _starts_with(own: str, series: str) -> bool:
    o, s = _fold(own), _fold(series)
    return bool(s) and o.startswith(s + " ")


def volume(own: str, series: str, title: str | None = None) -> float | None:
    from .dump_book_folders import volume_in_name

    for text, folder in ((own, series), (title or "", series)):
        n, _ = volume_in_name(text, folder, counted=True) if text else (None, None)
        if n is not None:
            return float(n)
    return None


def from_title(title: str | None) -> tuple[str, float] | None:
    """(series, volume) a title says itself: "Cycle - Tom 4", "Cycle. Vol. 2. Title", "Title (Cycle, Book 3)". Only a
    proposal for a person: the parts of one novel are written the same way."""
    from .books import roman_or_int
    from .dump_book_folders import _MARKED, MAX_VOLUME

    text = (title or "").strip()
    for m in _MARKED.finditer(text):
        number, series = roman_or_int(m.group(1)), text[:m.start()]
        if "(" in series and ")" not in series:
            series = series.rpartition("(")[2]
        series = series.strip(" -–.,:;([")
        if number and 0 < number <= MAX_VOLUME and len(_fold(series)) > 2:
            return series, float(number)
    return None


def hint(rel_parts: list[str], *, author: str | None, title: str | None, mates: int) -> tuple[str, float | None] | None:
    """(series, volume) the folders propose, or None. ``rel_parts``: the path below the intake folder (a single file
    by its name without the type); ``mates``: how many audiobooks' own folders the series folder holds (this one
    included)."""
    from .audiobooks import clean_name
    from .authors import author_key

    found = own_and_series(rel_parts)
    if found is None:
        return None
    own, folder = found
    series = clean_name(folder)
    if not _fold(series):
        return None
    starts = _starts_with(clean_name(own), series)
    number = volume(clean_name(own), series, title)
    if author and author_key(series) == author_key(author) and not (starts and number is not None):
        return None  # "<Author>/<Title>", "<Author>/<Author> - <Title>"
    if not (starts or number is not None or mates >= 2):
        return None
    return series, number


def _intake(a: Audiobook, folders: list[Path]) -> Path | None:
    path = Path(a.path)
    return next((f for f in folders if path != f and f in path.parents), None)


def propose_dump(db: Session, dump: Library | None = None) -> int:
    """Proposes series and volume for every waiting Dump audiobook whose fields are not locked (database only).
    Returns how many rows changed; commits when any did."""
    from .audiobooks import DUMP_FOLDERS, locked
    from .organizer import dump_library

    dump = dump or dump_library(db)
    if dump is None:
        return 0
    rows = list(db.scalars(select(Audiobook).where(Audiobook.library_id == dump.id, Audiobook.missing.is_(False),
                                                   Audiobook.trashed.is_(False))))
    root = Path(dump.path)
    intakes = sorted({root / Path(a.path).relative_to(root).parts[0] for a in rows
                      if Path(a.path).is_relative_to(root) and len(Path(a.path).relative_to(root).parts) > 1
                      and Path(a.path).relative_to(root).parts[0].lower() in DUMP_FOLDERS})
    rels: dict[int, list[str]] = {}
    mates: dict[str, set[str]] = {}
    for a in rows:
        intake = _intake(a, intakes)
        if intake is None:
            continue
        parts = list(Path(a.path).relative_to(intake).parts)
        if not a.is_folder and parts:
            parts[-1] = Path(parts[-1]).stem
        rels[a.id] = parts
        i = own_index(parts)
        if i is not None:
            mates.setdefault("/".join(parts[:i]), set()).add(parts[i])  # by the series folder's path
    changed = 0
    for a in rows:
        keep = locked(a)
        if keep >= set(FIELDS) or a.id not in rels:
            continue
        parts = rels[a.id]
        i = own_index(parts)
        n = len(mates.get("/".join(parts[:i]), ())) if i is not None else 0
        got = hint(parts, author=a.author, title=a.title, mates=n)
        series, number = got if got else (None, None)
        if "series" not in keep and a.series != series:
            a.series = series
            changed += 1
        if "series_index" not in keep and a.series_index != number:
            a.series_index = number
            changed += 1
    if changed:
        db.commit()
    return changed
