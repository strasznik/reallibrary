"""Corrections of what was kept under an id another item has now (services/corrections.py). Older versions let the
user's notes and variant covers keep the id of an item whose library was removed; the database gave the id to the next
one (services/left_behind.py lets go of them since).

* **Notes** written before the item they stand on was added, in the folder of another item (or in the data folder, whose
  names are only the id): they become notes without an entry. The next scan gives them back to the item they lie beside
  (``own_files.take_back``); in the data folder nothing says whose they were, so the user attaches them.
* **Variant covers** added before every comic of the series they stand in, their images in the folder of exactly one
  other series: they go to that series.

Never ticked when the list opens: the dates and the folders point at a mix-up, they do not prove it. Notes written, and
images moved, after the mix-up carry nothing that tells it and are not proposed. Files stay where they are."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Comic, OwnPlace, Series, VariantCover
from . import corrections, own_files, variants
from .correction_writes import newer_than

NOTES, COVERS = "own_notes", "variant_covers"
ENTITIES = {own_files.KIND_ITEM: "comic", own_files.KIND_SERIES: "series", own_files.KIND_VIDEO: "course"}
KINDS = {entity: kind for kind, entity in ENTITIES.items()}
OLDER_NOTES = "The notes are older than the item: it was given the number of a removed one"
OLDER_COVERS = "The images are older than this series and lie in the folder of another one: "
GIVEN = "The notes have another entry now"
NO_OWNER = "The images are no longer in the folder of exactly one other series"
MOVED = "The images were moved or deleted since"


# --- notes ------------------------------------------------------------------------------------------------------------

def _notes(db: Session) -> Iterator[corrections.Fix]:
    for row in db.scalars(select(OwnPlace).where(OwnPlace.kind.in_(list(ENTITIES))).order_by(OwnPlace.id)):
        try:
            obj = own_files.entity(db, row.kind, row.entity_id)
        except (LookupError, ValueError):
            continue
        if not newer_than(db, ENTITIES[row.kind], obj, row.updated_at):
            continue
        if own_files.computed_root(db, row.kind, obj) == Path(row.path) and not own_files.in_place_entity(obj):
            continue  # beside its own file
        yield corrections.Fix(ENTITIES[row.kind], obj.id, own_files.title_of(row.kind, obj), {NOTES: row.path},
                              {NOTES: None}, OLDER_NOTES, sure=False)


def _place(db: Session, fix: corrections.Fix) -> OwnPlace | None:
    return db.scalar(select(OwnPlace).where(OwnPlace.kind == KINDS[fix.entity], OwnPlace.entity_id == fix.entity_id))


def _notes_now(db: Session, fix: corrections.Fix) -> dict:
    row = _place(db, fix)
    return {NOTES: row.path if row is not None else None}


def _let_go(db: Session, fix: corrections.Fix) -> dict:
    row = _place(db, fix)
    written = row.updated_at
    own_files.orphan(db, row, known=False)
    return {"place": row.id, "written": written.isoformat()}


def _take_again(db: Session, fix: corrections.Fix) -> None:
    kept = fix.kept or {}
    row = db.get(OwnPlace, kept.get("place") or 0)
    if row is None or not own_files.is_orphan(row):
        raise ValueError(GIVEN)
    own_files.adopt(row, KINDS[fix.entity], fix.entity_id)
    row.updated_at = datetime.fromisoformat(kept["written"])


corrections.register(corrections.Kind(
    key="kept_notes", label="Notes of removed items",
    hint="Notes that a removed library left behind and that show on another item, which has the old one's number now. "
         "Corrected, they are notes without an entry: a scan returns them to the item they lie beside, or you attach "
         "them on the “My notes” page. Their files stay.",
    propose=_notes, current=_notes_now, apply=_let_go, undo=_take_again))


# --- variant covers ---------------------------------------------------------------------------------------------------

def _covers(db: Session) -> Iterator[corrections.Fix]:
    born = select(Comic.series_id, func.min(Comic.added_at).label("at")).group_by(Comic.series_id).subquery()
    older = defaultdict(list)
    for v in db.scalars(select(VariantCover).join(born, born.c.series_id == VariantCover.series_id)
                        .where(VariantCover.trashed.is_(False), VariantCover.added_at < born.c.at)
                        .order_by(VariantCover.series_id, VariantCover.id)):
        older[v.series_id, str(Path(v.path).parent)].append(v)
    for (series_id, folder), rows in older.items():
        series = db.get(Series, series_id)
        owner = _series_at(db, Path(folder)) if str(variants.variant_folder(db, series)) != folder else None
        if owner is not None and owner.id != series_id:
            names = _names(rows)
            yield corrections.Fix("series", series_id, series.name, {COVERS: names}, {COVERS: []},
                                  OLDER_COVERS + owner.name, sure=False)


def _names(rows: list[VariantCover]) -> list[str]:
    return sorted(v.path for v in rows)


def _series_at(db: Session, folder: Path) -> Series | None:
    """The one series whose variant covers belong into ``folder``."""
    ids = db.scalars(select(Comic.series_id).where(Comic.path.startswith(f"{folder.parent}/", autoescape=True),
                                                   Comic.series_id.is_not(None)).distinct().limit(50)).all()
    found = [s for i in ids if variants.variant_folder(db, s := db.get(Series, i)) == folder]
    return found[0] if len(found) == 1 else None


def _covers_now(db: Session, fix: corrections.Fix) -> dict:
    paths = fix.old[COVERS]
    return {COVERS: _names(list(db.scalars(select(VariantCover).where(
        VariantCover.series_id == fix.entity_id, VariantCover.path.in_(paths)))))}


def _hand_over(db: Session, fix: corrections.Fix) -> dict:
    kept = []
    for v in db.scalars(select(VariantCover).where(VariantCover.path.in_(fix.old[COVERS]))):
        owner = _series_at(db, Path(v.path).parent)
        if owner is None:
            raise ValueError(NO_OWNER)
        kept.append([v.id, v.comic_id])
        v.series_id, v.comic_id = owner.id, None
    return {"covers": kept}


def _hand_back(db: Session, fix: corrections.Fix) -> None:
    for cover_id, comic_id in (fix.kept or {}).get("covers") or []:
        v = db.get(VariantCover, cover_id)
        if v is None or v.path not in fix.old[COVERS]:
            raise ValueError(MOVED)
        v.series_id, v.comic_id = fix.entity_id, comic_id


corrections.register(corrections.Kind(
    key="kept_covers", label="Variant covers of removed items",
    hint="Variant covers that a removed library left behind and that show on another series, which has the old one's "
         "number now, while their images lie in the folder of the right one. Corrected, they show on that series. The "
         "images stay.",
    propose=_covers, current=_covers_now, apply=_hand_over, undo=_hand_back))
