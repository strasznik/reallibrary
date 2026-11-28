"""0.70 (so that an omnibus is not suggested as a better version of the TPB: it is another format):
comics whose file name says "Omnibus" but that were filed as TPBs.

Before 0.70 a Dump proposal took the format of the series' other volumes (``organizer.series_lead``: a library
series of TPBs, or a sibling the user edited) whenever both were collected editions, so "X Omnibus v01" landed as a
TPB beside the TPBs and the Dump and the series page called it a better version of "X v01". 0.70 keeps the file
name's format (``organizer.keeps_own_format``, ``formats.own_format``); this module repairs the comics stored before.

``fix`` runs at every start (``main._omnibus_formats``): library comics of a comics library, format "tpb", "Omnibus"
in the file name (``formats.name_format`` of the name it arrived with), the format not locked (the user's edit, a
Dump edit of the format, an earlier Undo here all lock it). Each change is logged in the setting
``_omnibus_format_fixes`` ({comic id: {"from", "at"}}) and listed in Admin -> Libraries -> Naming with an Undo
(``undo``: the old format back and locked, so no later start changes it again). Database and sidecars only: no file
moves, no ComicInfo.xml write. Dump proposals of such files (not edited by the user) get the format too; they are
the app's proposals, so they need no Undo."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import FMT_OMNIBUS, FMT_TPB, KIND_COMIC, Comic, Library, OrganizeItem, utcnow
from ..settings_store import get_setting, set_setting
from .formats import name_format
from .library import lock, locked_fields

log = logging.getLogger(__name__)

SETTING = "_omnibus_format_fixes"
CHANGED = "This comic's format changed since: nothing to undo"


def _log(db: Session) -> dict[str, dict]:
    value = get_setting(db, SETTING)
    return value if isinstance(value, dict) else {}


def _named_omnibus(comic: Comic) -> bool:
    return name_format(comic.original_name or comic.file_name) == FMT_OMNIBUS


def candidates(db: Session) -> list[Comic]:
    """Library comics (comics libraries, not the Dump) stored as TPBs whose file name says "Omnibus", format not
    locked. One query; the name test runs in Python on rows whose name holds the word."""
    rows = db.scalars(
        select(Comic).join(Library, Library.id == Comic.library_id)
        .where(Library.is_dump.is_(False), Library.kind == KIND_COMIC, Comic.format == FMT_TPB,
               Comic.missing.is_(False), Comic.book_id.is_(None),
               (Comic.file_name.ilike("%omnibus%") | Comic.original_name.ilike("%omnibus%")))
        .order_by(Comic.id))
    return [c for c in rows if "format" not in locked_fields(c) and _named_omnibus(c)]


def dump_candidates(db: Session) -> list[OrganizeItem]:
    """Dump proposals (not accepted yet) saying TPB for a file named "Omnibus", the format not the user's edit."""
    import json

    rows = db.execute(
        select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id)
        .join(Library, Library.id == OrganizeItem.library_id)
        .where(OrganizeItem.status.in_(("proposed", "error")), OrganizeItem.format == FMT_TPB,
               Library.kind == KIND_COMIC,
               (Comic.file_name.ilike("%omnibus%") | Comic.original_name.ilike("%omnibus%")))
        .order_by(OrganizeItem.id)).all()
    return [it for it, c in rows if "format" not in set(json.loads(it.edited_json or "[]"))
            and "format" not in locked_fields(c) and _named_omnibus(c)]


def plan(db: Session) -> dict:
    """What ``fix`` would change now (read only): {"comics": [...], "dump": [...]}."""
    return {"comics": [{"id": c.id, "file_name": c.file_name, "series": c.series_name, "number": c.number,
                        "series_id": c.series_id, "from": c.format, "to": FMT_OMNIBUS} for c in candidates(db)],
            "dump": [{"item_id": it.id, "comic_id": it.comic_id, "series": it.series, "number": it.number,
                      "from": it.format, "to": FMT_OMNIBUS} for it in dump_candidates(db)]}


def fix(db: Session) -> dict:
    """Sets the omnibus format on ``candidates`` (logged for Undo) and ``dump_candidates``; the caller commits and
    rewrites the comics' sidecars. {"comic_ids", "item_ids"}."""
    fixed = _log(db)
    now = utcnow().isoformat(timespec="seconds")
    comic_ids = []
    for comic in candidates(db):
        fixed[str(comic.id)] = {"from": comic.format, "at": now, "file_name": comic.file_name}
        comic.format = FMT_OMNIBUS
        comic_ids.append(comic.id)
    item_ids = []
    for item in dump_candidates(db):
        item.format = FMT_OMNIBUS
        item_ids.append(item.id)
    if comic_ids:
        set_setting(db, SETTING, fixed)
    return {"comic_ids": comic_ids, "item_ids": item_ids}


def listing(db: Session) -> list[dict]:
    """The logged fixes, newest first, with the comic as it is now (``undone`` once taken back)."""
    out = []
    for key, entry in _log(db).items():
        comic = db.get(Comic, int(key))
        out.append({"id": int(key), "file_name": comic.file_name if comic else entry.get("file_name"),
                    "series": comic.series_name if comic else None, "series_id": comic.series_id if comic else None,
                    "number": comic.number if comic else None, "from": entry.get("from"), "at": entry.get("at"),
                    "format": comic.format if comic else None, "undone": bool(entry.get("undone")),
                    "gone": comic is None or bool(comic.missing)})
    out.sort(key=lambda r: (r["at"] or "", r["id"]), reverse=True)
    return out


def undo(db: Session, comic_id: int) -> Comic:
    """The user's Undo of one fix: the old format back, locked (the user's decision now). LookupError when the
    fix is not logged, ValueError when the comic's format changed since."""
    fixed = _log(db)
    entry = fixed.get(str(comic_id))
    comic = db.get(Comic, comic_id)
    if entry is None or comic is None or entry.get("undone"):
        raise LookupError("No such format fix")
    if comic.format != FMT_OMNIBUS:
        raise ValueError(CHANGED)
    comic.format = entry.get("from") or FMT_TPB
    lock(comic, "format")
    fixed[str(comic_id)] = entry | {"undone": True}
    set_setting(db, SETTING, fixed)
    log.info("Omnibus format fix undone: comic %s back to %s (locked)", comic_id, comic.format)
    return comic
