"""1.7 (an annual is a format of its own, not a special and not a regular issue): comics whose file name says
"Annual" but that were stored before the format existed, as issues, one-shots or unknown.

Since 1.7 a file named "X Annual 001" or "X Annual 1995" gets the annual format when it is read (``parse_filename``'s
``format_hint`` "annual", ``formats.detect_format``); this module moves the comics stored before. Like
``omnibus_formats`` (whose shape it follows): ``fix`` runs at every start (``main._annual_formats``) over library
comics of a comics library, a single format ("issue", "one_shot", "unknown"), "Annual" in the file name it arrived
with (``formats.name_format``: not "Annuals", not a numbered volume, not a word in brackets), the format not locked.
Each change is logged in the setting ``_annual_format_fixes`` ({comic id: {"from", "at"}}) and listed in Admin ->
Libraries -> Naming with an Undo (``undo``: the old format back and locked, so no later start changes it again).
Database and sidecars only: no file moves, no ComicInfo.xml write, the series and the special marker stay. Dump
proposals of such files (not edited by the user) get the format too; they are the app's proposals, so they need no
Undo."""

from __future__ import annotations

import json
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import FMT_ANNUAL, FMT_ISSUE, FMT_ONE_SHOT, FMT_UNKNOWN, KIND_COMIC, Comic, Library, OrganizeItem, utcnow
from ..settings_store import get_setting, set_setting
from .formats import name_format
from .library import lock, locked_fields

log = logging.getLogger(__name__)

SETTING = "_annual_format_fixes"
CHANGED = "This comic's format changed since: nothing to undo"
FROM_FORMATS = (FMT_ISSUE, FMT_ONE_SHOT, FMT_UNKNOWN)


def _log(db: Session) -> dict[str, dict]:
    value = get_setting(db, SETTING)
    return value if isinstance(value, dict) else {}


def _named_annual(comic: Comic) -> bool:
    return name_format(comic.original_name or comic.file_name) == FMT_ANNUAL


def candidates(db: Session) -> list[Comic]:
    """Library comics (comics libraries, not the Dump) of a single format whose file name says "Annual", format not
    locked. One query; the name test runs in Python on rows whose name holds the word."""
    rows = db.scalars(
        select(Comic).join(Library, Library.id == Comic.library_id)
        .where(Library.is_dump.is_(False), Library.kind == KIND_COMIC, Comic.format.in_(FROM_FORMATS),
               Comic.missing.is_(False), Comic.book_id.is_(None),
               (Comic.file_name.ilike("%annual%") | Comic.original_name.ilike("%annual%")))
        .order_by(Comic.id))
    return [c for c in rows if "format" not in locked_fields(c) and _named_annual(c)]


def dump_candidates(db: Session) -> list[OrganizeItem]:
    """Dump proposals (not accepted yet) of a single format for a file named "Annual", the format not the user's
    edit."""
    rows = db.execute(
        select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id)
        .join(Library, Library.id == OrganizeItem.library_id)
        .where(OrganizeItem.status.in_(("proposed", "error")), OrganizeItem.format.in_(FROM_FORMATS),
               Library.kind == KIND_COMIC,
               (Comic.file_name.ilike("%annual%") | Comic.original_name.ilike("%annual%")))
        .order_by(OrganizeItem.id)).all()
    return [it for it, c in rows if "format" not in set(json.loads(it.edited_json or "[]"))
            and "format" not in locked_fields(c) and _named_annual(c)]


def plan(db: Session) -> dict:
    """What ``fix`` would change now (read only): {"comics": [...], "dump": [...]}."""
    return {"comics": [{"id": c.id, "file_name": c.file_name, "series": c.series_name, "number": c.number,
                        "series_id": c.series_id, "from": c.format, "to": FMT_ANNUAL} for c in candidates(db)],
            "dump": [{"item_id": it.id, "comic_id": it.comic_id, "series": it.series, "number": it.number,
                      "from": it.format, "to": FMT_ANNUAL} for it in dump_candidates(db)]}


def fix(db: Session) -> dict:
    """Sets the annual format on ``candidates`` (logged for Undo) and ``dump_candidates``; the caller commits and
    rewrites the comics' sidecars. {"comic_ids", "item_ids"}."""
    fixed = _log(db)
    now = utcnow().isoformat(timespec="seconds")
    comic_ids = []
    for comic in candidates(db):
        fixed[str(comic.id)] = {"from": comic.format, "at": now, "file_name": comic.file_name}
        comic.format = FMT_ANNUAL
        comic_ids.append(comic.id)
    item_ids = []
    for item in dump_candidates(db):
        item.format = FMT_ANNUAL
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
    if comic.format != FMT_ANNUAL:
        raise ValueError(CHANGED)
    comic.format = entry.get("from") or FMT_ISSUE
    lock(comic, "format")
    fixed[str(comic_id)] = entry | {"undone": True}
    set_setting(db, SETTING, fixed)
    log.info("Annual format fix undone: comic %s back to %s (locked)", comic_id, comic.format)
    return comic
