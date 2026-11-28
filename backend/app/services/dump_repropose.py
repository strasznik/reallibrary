"""Dump proposals made before a rule changed keep what the older rule said until something proposes them
again (e.g. after 0.77: a magazine EPUB still proposed for Books, made before the magazine hint existed;
book names the AI gave after the proposal was made). The job ``dump_repropose`` proposes again, the normal way
(``organizer.propose``), every Dump file still waiting as ``proposed`` whose library, series and title the user did not
edit. ``propose`` itself keeps every other user choice (each field in ``edited_json``: a book type the user picked,
"not a magazine" (the user's library), a frame's edited lead, a run of its own).

Queued once after the update (``main._dump_repropose_once``, marked done in ``_startup_passes_done`` when it ends) and
on the admin's "Refresh Dump proposals" (Admin -> Tools). Main lane, background tier, a yield point and one short write
per file under DUMP_LOCK (``jobs.dump_guard``), like ``dump_analyze``; database only, safe to run again."""

from __future__ import annotations

import json
import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import Comic, Library, OrganizeItem

log = logging.getLogger(__name__)

JOB = "dump_repropose"
# a new key = one more pass after the update (here: magazine names like "Zine Monthly 2025.12" = issue 12 of 2025,
# not number 2025)
PASS_KEY = "dump_repropose_2026_11_19"
# the user's own choices that keep a proposal out of this pass (the library, the name); ``keep_library`` comes with
# a user's library pick ("this book belongs in Comics")
OWNER_FIELDS = frozenset({"library_id", "series", "title", "keep_library"})
WATCHED = ("library_id", "series", "title", "number", "format", "year", "publisher", "book_type", "author")


def _edited(item: OrganizeItem) -> set[str]:
    try:
        return set(json.loads(item.edited_json or "[]"))
    except ValueError:
        return set(OWNER_FIELDS)  # unreadable: treated as the user's


def candidates(db: Session) -> list[int]:
    """Comic ids of the Dump files this pass proposes again: in a Dump library, not gone, not in the trash, their
    proposal ``proposed`` (not queued for an accept, not failed) and none of ``OWNER_FIELDS`` edited."""
    rows = db.execute(select(Comic.id, OrganizeItem.edited_json).join(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                      .join(Library, Library.id == Comic.library_id)
                      .where(Library.is_dump.is_(True), Comic.missing.is_(False), Comic.trashed.is_(False),
                             OrganizeItem.status == "proposed").order_by(Comic.id))
    return [cid for cid, edited in rows if not _edited(OrganizeItem(edited_json=edited)) & OWNER_FIELDS]


def snapshot(item: OrganizeItem | None) -> dict:
    return {k: getattr(item, k, None) for k in WATCHED} if item is not None else {}


def kind_of_change(before: dict, after: dict) -> str | None:
    """"library" (another target library), "name" (series or title), "other" (number, format, ...), None (same)."""
    if before == after:
        return None
    if before.get("library_id") != after.get("library_id"):
        return "library"
    if (before.get("series"), before.get("title")) != (after.get("series"), after.get("title")):
        return "name"
    return "other"


def run(db: Session, ctx, params: dict | None = None) -> str:
    """The job: ``candidates`` proposed again one by one (``organizer.propose``); counts what changed. Marks the
    one-time pass done at its end (``PASS_KEY``)."""
    from .. import jobs
    from . import organizer

    params = params or {}
    ids = jobs.rest_only(params, candidates(db))
    db.commit()
    ctx.update(total=len(ids), progress=0)
    checked = library = named = other = 0
    for i, cid in enumerate(ids):
        jobs.yield_point(ctx, ids[i:], db, done={"checked": checked, "library": library, "named": named,
                                                   "other": other})
        ctx.update(progress=i)
        comic = db.get(Comic, cid)
        if comic is None or comic.missing or comic.trashed:
            continue
        ctx.update(message=comic.file_name)
        try:
            with jobs.dump_guard(db, comic):  # an accept may have moved it meanwhile
                if not jobs._fresh(db, comic) or comic.missing or not comic.library.is_dump:
                    continue
                item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
                if item is None or item.status != "proposed" or _edited(item) & OWNER_FIELDS:
                    continue  # accepted, or the user edited it since the list was read
                before = snapshot(item)
                with db.no_autoflush:
                    organizer.propose(db, comic)
                change = kind_of_change(before, snapshot(item))
                db.commit()
        except IntegrityError:
            db.rollback()
            continue
        except Exception as exc:  # noqa: BLE001 - one file never stops the others (as dump_analyze)
            db.rollback()
            log.exception("Dump proposal of comic %s not refreshed", cid)
            ctx.fail_item(cid, str(exc))
            continue
        checked += 1
        if change == "library":
            library += 1
            log.info("Dump proposal of comic %s: library %s -> %s", cid, before.get("library_id"), item.library_id)
        elif change == "name":
            named += 1
        elif change == "other":
            other += 1
    ctx.update(progress=len(ids))
    done = settings_store.get_setting(db, "_startup_passes_done") or []
    if PASS_KEY not in done:
        settings_store.set_setting(db, "_startup_passes_done", done + [PASS_KEY])
    db.commit()
    n = jobs.tally(ctx, checked=checked, library=library, named=named, other=other)
    message = (f"Dump proposals refreshed: {n['checked']} checked, {n['library']} to another library, "
               f"{n['named']} with another name, {n['other']} with other changes")
    log.info(message)
    return message
