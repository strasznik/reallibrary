"""0.67 (a series name should never be proposed with "Omnibus" in it): "Omnibus" is the format, never
part of a series name. An omnibus joins the series of its TPBs (``filename_parser.split_omnibus``: the file name,
ComicInfo, sidecars, the Dump's proposals and the AI answers lose it).

Library series named "X Omnibus" before 0.67 are never renamed by themselves (no automatic renames, files and
folders stay). Admin -> Libraries -> Tidy series names proposes, per series, one click each:

* ``merge``: into the library's "X" series the omnibus would join on accept (``library._pick_run`` with the
  series' first comic): the Merge series path (the target is pinned, Undo on its page);
* ``rename``: no "X" series it would join: the series becomes "X" under the key of "X" (so the Dump's next "X"
  omnibus finds it), its comics' series names with it; logged (``SeriesRename``) and undone once by ``undo``.

Never a series a user named or merged into (a pin), never "Venomnibus" / "Marvel Zomnibus" (a word of the title).
Database and sidecars only: no file moves."""

from __future__ import annotations

import json
import logging
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Comic, Series, SeriesRename, utcnow
from . import series_rules
from .filename_parser import parse_filename, series_key, split_omnibus

log = logging.getLogger(__name__)

CHANGED = "This series changed since the list was shown: show the proposals again"
PINNED = "You named or merged this series: it keeps its name"
ALREADY_UNDONE = "This rename was undone already"
KEY_TAKEN = "A series with the old name was created since: the rename cannot be undone"
RENAMED_SINCE = "The series was renamed since: the rename cannot be undone"


def _suffix(key: str) -> str:
    return key.split("@", 1)[1] if "@" in (key or "") else ""


def _free_key(db: Session, series: Series, base: str) -> str:
    """The key of "X" for ``series``: its own run suffix kept ("xomnibus@2024" -> "x@2024"); when another series
    of the library has it, ``x@<year>`` (``-2``, ...)."""
    def taken(key: str) -> bool:
        return db.scalar(select(Series.id).where(Series.library_id == series.library_id, Series.key == key,
                                                 Series.id != series.id).limit(1)) is not None

    suffix = _suffix(series.key)
    first = f"{base}@{suffix}" if suffix else base
    if not taken(first):
        return first
    year = series.year or 0
    n = 1
    while True:
        candidate = f"{base}@{year}" if n == 1 else f"{base}@{year}-{n}"
        if not taken(candidate):
            return candidate
        n += 1


def _first_comic(db: Session, series: Series) -> Comic | None:
    return db.scalar(select(Comic).where(Comic.series_id == series.id, Comic.missing.is_(False),
                                         Comic.trashed.is_(False), Comic.book_id.is_(None))
                     .order_by(Comic.number_value.is_(None), Comic.number_value, Comic.id).limit(1))


_PART_TAIL = re.compile(r"^(?P<name>.*\S)\s+part\.?$", re.I)


def part_name(db: Session, series: Series) -> str | None:
    """0.70 (so that "X Omnibus Part 01" is not filed as series "X Part"): "X" for a series named
    "X Part" whose every comic's file name now reads as "X" with a format word and a part number (the parser of
    0.70: "X Omnibus Part 01" = X, volume 1, omnibus); else None."""
    m = _PART_TAIL.match(series.name or "")
    if not m:
        return None
    base = m["name"]
    names = db.scalars(select(func.coalesce(Comic.original_name, Comic.file_name)).where(
        Comic.series_id == series.id, Comic.missing.is_(False), Comic.book_id.is_(None))).all()
    if not names:
        return None
    for file_name in names:
        parsed = parse_filename(file_name or "")
        if parsed.format_hint not in ("omnibus", "tpb") or not parsed.number \
                or series_key(parsed.series) != series_key(base):
            return None
    return base


def stripped_name(db: Session, series: Series) -> str | None:
    """The name ``series`` has without "Omnibus" (0.67) or a "Part" left by an "X Omnibus Part NN" file (0.70)."""
    name, _number, found = split_omnibus(series.name or "")
    return name if found else part_name(db, series)


def proposal(db: Session, series: Series) -> dict | None:
    """What Tidy series names offers for one library series: {"kind": "merge", "target": Series, "name"} or
    {"kind": "rename", "name", "key"}; None when its name has no "Omnibus" to take off or a user named it."""
    from .library import _pick_run

    name = stripped_name(db, series)
    if not name or series_rules.name_by(series) in (series_rules.OWNER, series_rules.MERGE):
        return None
    base = series_key(name)
    if not base or base == (series.key or "").split("@", 1)[0]:
        return None
    comic = _first_comic(db, series)
    if comic is not None and series.library is not None:
        target = _pick_run(db, comic, series.library, base)
        if target is not None and target.id != series.id:
            return {"kind": "merge", "target": target, "name": name}
    return {"kind": "rename", "name": name, "key": _free_key(db, series, base)}


def plan(db: Session, rows, taken: set[int], brief) -> tuple[list[dict], list[dict]]:
    """(renames, merges) for ``series_names.library_plan``: ``rows`` its library series with comics, ``taken``
    the ids another merge of the list already holds, ``brief`` its row maker."""
    renames, merges = [], []
    for s in rows:
        if s.id in taken or not (split_omnibus(s.name or "")[2] or _PART_TAIL.match(s.name or "")):
            continue
        found = proposal(db, s)
        if found is None:
            continue
        if found["kind"] == "merge":
            merges.append({"target": brief(found["target"]), "sources": [brief(s)], "why": "omnibus",
                           "name": found["target"].name})
        else:
            renames.append({**brief(s), "to": found["name"]})
    renames.sort(key=lambda r: (r["library"], r["to"].casefold(), r["year"] or 0))
    return renames, merges


def rename(db: Session, series_id: int, name: str, *, by: str | None = None) -> dict:
    """The user's click: ``series_id`` becomes ``name`` (what the list showed; another proposal now: ValueError
    409), under the key of the new name, with its comics' series names (not a comic whose name a user typed: it
    stays in the series anyway, ``series_rules.comic_held``). Not pinned: a tidy is no decision about the series."""
    from .library import locked_fields

    series = db.get(Series, series_id)
    if series is None:
        raise LookupError("Series not found")
    if series_rules.name_by(series) in (series_rules.OWNER, series_rules.MERGE):
        raise ValueError(PINNED)
    found = proposal(db, series)
    if found is None or found["kind"] != "rename" or found["name"] != name:
        error = ValueError(CHANGED)
        error.status = 409  # type: ignore[attr-defined]
        raise error
    old_name, old_key = series.name, series.key
    moved = []
    for comic in db.scalars(select(Comic).where(Comic.series_id == series.id).order_by(Comic.id)):
        if "series_name" in locked_fields(comic) or comic.series_name == name:
            continue
        moved.append([comic.id, comic.series_name])
        comic.series_name = name
    series.name, series.key = name, found["key"]
    row = SeriesRename(series_id=series.id, library_id=series.library_id, old_name=old_name, old_key=old_key,
                       new_name=name, new_key=found["key"], comics_json=json.dumps(moved, ensure_ascii=False), by=by)
    db.add(row)
    db.flush()
    log.info("Series %s renamed %r -> %r (key %s -> %s, %d comics), by %s", series.id, old_name, name, old_key,
             found["key"], len(moved), by)
    return {"rename_id": row.id, "series_id": series.id, "name": name, "comic_ids": [cid for cid, _ in moved],
            "keys": [old_key.split("@", 1)[0], found["key"].split("@", 1)[0]]}


def undo(db: Session, rename_id: int, *, by: str | None = None) -> dict:
    """Takes one rename back: the old name and key, the comics' old series names (those still in the series under
    the new name). ValueError with the reason."""
    row = db.get(SeriesRename, rename_id)
    if row is None:
        raise LookupError("Rename not found")
    if row.undone_at is not None:
        raise ValueError(ALREADY_UNDONE)
    series = db.get(Series, row.series_id)
    if series is None:
        raise LookupError("Series not found")
    if series.name != row.new_name or series.key != row.new_key:
        raise ValueError(RENAMED_SINCE)
    if db.scalar(select(Series.id).where(Series.library_id == row.library_id, Series.key == row.old_key,
                                         Series.id != series.id).limit(1)) is not None:
        raise ValueError(KEY_TAKEN)
    back = []
    for cid, old in json.loads(row.comics_json or "[]"):
        comic = db.get(Comic, cid)
        if comic is not None and comic.series_id == series.id and comic.series_name == row.new_name:
            comic.series_name = old
            back.append(cid)
    series.name, series.key = row.old_name, row.old_key
    row.undone_at = utcnow()
    db.flush()
    log.info("Series rename %s undone: %s back to %r, by %s", row.id, series.id, row.old_name, by)
    return {"rename_id": row.id, "series_id": series.id, "name": series.name, "comic_ids": back,
            "keys": [row.old_key.split("@", 1)[0], row.new_key.split("@", 1)[0]]}
