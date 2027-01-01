"""Dump workflow, uploads, duplicates, ComicVine search and jobs."""

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Annotated
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, lazyload, selectinload

from .. import audit, jobs, locks
from ..config import APP_VERSION, get_config
from ..db import get_db
from ..locks import (BEING_MOVED, DUMP_BUSY, DUMP_LOCK, DUMP_LOCK_WAIT, BeingMoved, DumpBusy, FilesBusy,
                     acquire_for_owner)
from ..models import (
    Comic, DuplicateGroup, DuplicateMember, Job, Library, OrganizeItem, series_page_load, TrashItem, User, utcnow,
)
from ..security import current_user, require_admin
from ..services.comicvine import ComicVine, ComicVineError
from ..services import book_pages, dump_actions, dump_attachments, dump_cache, dump_extras, hashes, magazines, run_match
from ..services.safe_move import file_name_limit, fit_name
from ..services.organizer import (
    BOOK_TYPE_AI,
    LibraryMatch,
    dump_group_keys,
    dump_library,
    existing_series,
    library_match,
    library_matches,
    pending_dump_comics,
    propose,
    regular_libraries,
    shown_stamp,
)
from ..services import trash as trash_service
from ..services import unreadable
from ..settings_store import get_setting, trash_dir
from .common import MAX_IDS, comic_summary, cover_url, DbId, IdList, original_date, PathId, quality_dict, Year

log = logging.getLogger(__name__)

# an install whose libraries are all in place has no Dump (nothing could be filed from it)
NO_DUMP = "There is no Dump: every library keeps its files in place. Add a managed library and a Dump in Admin -> Libraries"

router = APIRouter(prefix="/api", tags=["manage"])


# --- Dump ----------------------------------------------------------------------------

def _book_version_hint(db: Session | None, comic: Comic, item: OrganizeItem | None = None) -> dict | None:
    if db is None or comic.format != "book":
        return None
    from ..services import book_versions, dump_books

    # 0.64: also a library book of the same format found by ISBN / title and author (services/dump_books.py), without
    # waiting for the duplicate detection
    # 0.66: the Dump's own match first: it is what a plain accept does (``on_accept``)
    hint = dump_books.version_hint(db, item, comic) or book_versions.dump_hint(db, comic)
    book = db.get(Comic, hint["book_id"]) if hint else None
    # the size label this file would get among the book's versions of the format (High / Medium / Low)
    return hint | book_versions.size_preview(db, book, comic) if hint and book is not None else hint


def _library_book(db: Session | None, item: OrganizeItem | None, comic: Comic) -> dict | None:
    """0.64: the library book this Dump book is another format (or quality) of: "Joins the book ... as the PDF
    format" (services/dump_books.card; database only)."""
    if db is None or item is None or (item.format or comic.format) != "book":
        return None
    from ..services import dump_books

    return dump_books.card(db, item, comic)


def _item_dict(item: OrganizeItem | None, comic: Comic, db: Session | None = None, group: str | None = None,
               replacements: dict | None = None, matches: dict | None = None, snap=None) -> dict:
    """One Dump list entry. ``matches`` (``organizer.library_matches``) and ``snap`` (``dump_cache.Snapshot``):
    what the list computed for the whole page at once (0.34)."""
    from ..services import pages
    from ..services.replace import replacement_check

    if group is None:
        group = dump_group_keys(db, [(item, comic)])[comic.id] if db is not None else ""
    library_book = _library_book(db, item, comic)
    # 0.64: Replace only for the same run; an issue of the name and number in a run it may not belong to is a note
    twin, other_runs = replacement_check(db, comic, replacements, item=item, group=group) \
        if db is not None and library_book is None else (None, [])  # 0.64: another format of a book: never Replace
    if ((item.format if item else None) or comic.format) == "book":
        other_runs = []  # the comics' "another run" note is about issues of a run, never books (0.64)
    # the page polls this list: hashes computed by the Dump analysis job only, no file access here
    if matches is not None:
        match = matches.get(comic.id)
    else:
        match = library_match(db, comic, read=False) if db is not None else None
    if twin is not None:  # the user compares the two files: resolution and size per page (0.36: read by a job)
        pages.want_cover_sizes([comic, twin])
    return {
        "sha256": comic.full_hash,
        "library_match": _match_dict(comic, match) if match else None,
        "replace_candidate": {
            "id": twin.id, "file_name": twin.file_name, "path": twin.path, "file_size": twin.file_size,
            "page_count": twin.page_count, **book_pages.facts(twin),
            "library_name": twin.library.name, "quality": quality_dict(twin),
            "original_date": original_date(twin),
            **_twin_extra(comic, twin),
        } if twin else None,
        # 0.64: "A #1 of this series exists in another run (2019) - different run?": no action, the user decides
        "other_run_issues": [{"id": o.id, "file_name": o.file_name, "library_name": o.library.name,
                              "series": o.series.name if o.series else o.series_name,
                              "run_year": o.series.year if o.series else None, "year": o.year,
                              "file_size": o.file_size, "page_count": o.page_count, **book_pages.facts(o),
                              **_twin_extra(comic, o)}
                             for o in other_runs],
        "id": item.id if item else None,
        "status": item.status if item else "new",
        "library_id": item.library_id if item else None,
        "publisher": item.publisher if item else comic.publisher_name,
        "series": item.series if item else comic.series_name,
        "number": item.number if item else comic.number,
        # the file holds a range ("c001-010"), while the card has the file's own number (services/number_range.py)
        "number_last": comic.number_last if item is None or item.number == comic.number else None,
        "year": item.year if item else comic.year,
        "format": item.format if item else comic.format,
        "title": item.title if item else comic.title,
        "dest_path": item.dest_path if item else "",
        "shown": shown_stamp(item) if item else None,  # sent back with the accept (``ApplyIn.shown``)
        "message": item.message if item else None,
        "edited": json.loads(item.edited_json or "[]") if item else [],
        # an extra from the series folder's "Attachments" (a special: outside the numbering), and the
        # alternate covers in its "Covers" folder that join the series on accept (services/dump_extras.py)
        "attachment": bool(comic.special) and dump_extras.is_attachment(comic),
        # a ZIP/RAR/7Z in Dump/Books that goes with the Dump book of the same name: that book (and the
        # library book it joins), moved along on the book's accept (services/dump_attachments.py)
        "book_attachment": dump_attachments.card(db, item, comic) if db is not None else None,
        # a proposal going to Magazines: {hint (by its name only: confirmed on accept), special, month}
        "magazine": magazines.card(db, item, comic),
        # 1.4 (1.3's "book_reason"): what each source says the file is, the decision and its certainty, and whether
        # the card offers "Ask the AI" ({votes, decision, ask_ai}); None once the user chose the library or the
        # format (services/kind_evidence.py)
        "kind_evidence": _kind_evidence(db, item, comic) if db is not None else None,
        "covers": item.covers if item else None,
        # 0.43: the pages the AI's web search cited for the publisher (the card's hint), when it searched
        "publisher_sources": _publisher_sources(db, item, comic),
        "pending": False,  # edits waiting for the Dump to be free (dump_actions.overlay sets it)
        # 0.31: a ZIP holding comics or books: pending | failed | extracted, and the reason or the folder
        "unpack": {"status": comic.unpack_status, "note": comic.unpack_note} if comic.unpack_status else None,
        # 0.39: the file cannot be read: a badge on its card links to Diagnostics -> Unreadable files
        "unreadable": {"reason": comic.read_reason or "other", "error": comic.read_message or comic.error,
                       "where": comic.read_where}
        if comic.read_stamp and comic.unpack_status not in ("failed", "extracted") else None,
        # some pages are damaged, the others can be read: their numbers
        "damaged_pages": [i + 1 for i in unreadable.damaged_pages(comic)],
        # one series (current proposal), library, language and run: one frame on the Dump page (dump_group_keys)
        "group": group,
        # the library series this file joins on accept ("already 12 volumes, this one is added"), database only
        "existing_series": (existing := (snap.existing_series(db, item, comic) if snap is not None
                                         else existing_series(db, item, comic, target=_target_of(group))
                                         if db is not None else None)),
        # 0.44: the start year the user set (None = automatic), the year the app would use (the field's
        # suggestion) and, when the frame starts a series of its own, its start year ("New series X (2019)")
        "run_year": item.run_year if item else None,
        # 0.66: an applied AI split's information about the run (when its issues came out; services/run_info.py)
        "run_info": _run_info_of(item),
        # 0.55: the book type picked in the Dump (the user's: "book_type" in edited; the frame AI's: "book_type_ai")
        "book_type": item.book_type if item else None,
        # 0.79: a book's universe on the card (the user's: "universe" in edited) and the one of the library series it
        # joins (the field's placeholder; services/book_universes.py)
        "universe": item.universe if item else None,
        # 0.56: a book's author(s) and cycle: the user's typed authors ("author" in edited), else the file's own;
        # the cycle is the proposed series when it is more than the book's own title (services/book_cycles.py)
        **_book_fields(item, comic),
        # 0.59: an e-book the duplicate detection put next to a library book of the same format: "Add as another
        # quality version" (services/book_versions.dump_hint; database only)
        "book_version": _book_version_hint(db, comic, item),
        # 0.64: the library book this file joins on accept (another format), or the 0.59 version box above (same one)
        "library_book": library_book,
        **_run_info(db, item, group, existing),
        # a series is a run: the matcher's answer (the decided run with its reasons, or the candidates of an
        # uncertain one and the user's pick), and what speaks against the target run (services/run_match.py)
        "match": run_match.card(db, item),
        "series_universe": _series_universe(db, existing) if (item.format if item else comic.format) == "book" else None,
        "comic": comic_summary(comic) | {"file_size": comic.file_size, "path": comic.path, "quality": quality_dict(comic),
                                         "original_date": original_date(comic),
                                         "summary": comic.summary, "isbn": comic.isbn,  # 0.56: the Dump's ISBN field
                                         "edition": comic.edition},  # 0.77: the Dump card's Edition (books)
    }


def _twin_extra(comic: Comic, twin: Comic) -> dict:
    """0.64: the library copy's cover thumbnail and whether the two covers look alike (stored hashes only:
    ``replace.cover_compare``; "unknown" when a hash is missing)."""
    from ..services.replace import cover_compare

    compare = cover_compare(comic, twin)
    verdict = "different" if compare["verdict"] == "different_far" else compare["verdict"]
    return {"cover_url": cover_url(twin), "covers": {"verdict": verdict, "distance": compare["distance"]}}


def _run_info_of(item: OrganizeItem | None) -> dict | None:
    from ..services.run_info import loads

    return loads(item.run_info_json) if item is not None else None


def _target_of(group: str | None):
    from ..services.organizer import label_target, run_label

    return label_target(run_label(group))


def _run_info(db: Session | None, item: OrganizeItem | None, group: str | None, existing: dict | None) -> dict:
    from ..services.organizer import label_target, run_label

    target = label_target(run_label(group)) if group else None
    new_run = target[1] if target is not None and target[0] in ("year", "own_year") and existing is None else None
    hint = existing["year"] if existing else new_run
    if hint is None and item is not None and item.run_year:
        hint = item.run_year
    return {"run_year_hint": hint, "new_run_year": new_run}


def _publisher_sources(db: Session | None, item: OrganizeItem | None, comic: Comic) -> list[dict] | None:
    if db is None or item is None or "publisher_web" not in (item.edited_json or ""):
        return None  # the usual case: no query
    from ..services.dump_publishers import publisher_sources

    return publisher_sources(db, item, comic)


def _match_dict(comic: Comic, match: LibraryMatch) -> dict:
    """The library copy a Dump file duplicates, why, and what differs (stored values only)."""
    other = match.comic
    return {
        "id": other.id, "path": other.path, "file_name": other.file_name, "library_name": other.library.name,
        "match": match.kind,  # identical | original | pages
        "origin": match.origin,  # for "original"/"pages" from the history: import, before_write, replaced, ...
        "file_size": other.file_size, "page_count": other.page_count, **book_pages.facts(other),
        "quality": quality_dict(other),
        "original_date": original_date(other),
        "metadata": hashes.metadata_diff(comic, other) if match.kind != "identical" else None,
    }


# BEING_MOVED, DUMP_LOCK_WAIT, DUMP_BUSY: locks.py (shared with services.trash)


def _action_error(exc: Exception) -> HTTPException:
    """A Dump action that could not be applied: a real conflict (409: accepted, being moved), gone (404), else 400."""
    if isinstance(exc, BeingMoved):
        return HTTPException(409, str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc))
    return HTTPException(400, str(exc))


def _accepted_comic_ids(db: Session) -> set[int]:
    """Dump files accepted and waiting for their dump_apply job, and files waiting for the trash
    (services/dump_actions.py): no longer shown (they come back on a failure)."""
    return (set(db.scalars(select(OrganizeItem.comic_id).where(OrganizeItem.status == "queued")))
            | dump_actions.pending_trash(db))


def _refuse_accepted(item: OrganizeItem | None) -> None:
    if item is not None and item.status == "queued":
        raise HTTPException(409, BEING_MOVED)


def _dump_etag(db: Session, snap, stale: bool, user: User, params: tuple) -> str:
    """0.45: the version of ``GET /dump``'s answer: the Dump grouping's versions and fingerprint, the stored Dump
    actions, the newest change of any comic (hashes, cover sizes of a replacement candidate), the page asked for and
    the user. The page polls every 15 s; an unchanged list answers 304 instead of ~600 KB."""
    import hashlib

    from sqlalchemy import func

    from ..models import DumpAction

    actions = tuple(db.execute(select(func.count(DumpAction.id), func.max(DumpAction.id))).one())
    newest = db.scalar(select(func.max(Comic.updated_at)))
    from ..services import run_check

    # 0.50: an AI run check stored or updated shows its badge on the next poll
    # 0.59: a duplicates pass (new or resolved book groups) changes the cards' "Add as another quality version"
    groups = tuple(db.execute(select(func.count(DuplicateGroup.id), func.max(DuplicateGroup.id))
                              .where(DuplicateGroup.status == "pending")).one())
    raw = repr((APP_VERSION, dump_cache.state_key(snap), stale, actions, str(newest), params, getattr(user, "id", None),
                run_check.stamp(db), groups))
    return '"' + hashlib.sha1(raw.encode()).hexdigest() + '"'


@router.get("/dump")
def get_dump(page: int | None = None, per_page: int = 100, frames: int | None = None, q: str | None = None,
             no_publisher: bool = False, no_proposal: bool = False, in_library: str | None = None,
             lang: str | None = None, db: Session = Depends(get_db),
             user: User = Depends(require_admin), request: Request = None, response: Response = None):
    """The Dump list, newest first. ``page`` (1-based): about ``per_page`` files of it; a group (one frame on the
    page) is never cut, so a page ends after the group that reaches the limit. 0.39: ``frames`` given: a page is
    that many frames, however many files they hold (the page the user sees). Without ``page``: every file.
    0.34: which files are listed, their order and groups come from ``dump_cache`` (computed once until the Dump
    changes); only the files of the page asked for are loaded.
    0.46: ``q`` (file name, series, publisher, title; case and diacritics ignored) and the quick filters
    ``no_publisher``, ``no_proposal``, ``in_library`` (series | copy) and ``lang`` (a code, ``none`` = unknown)
    list only the frames that match, whole and paged the same way (``services/dump_search.py``, on the same
    snapshot: a search never regroups); ``match`` = frames and files found, ``total``/``frames`` stay the Dump's."""
    from ..services import dump_search

    query = dump_search.parse(q, no_publisher, no_proposal, in_library, lang)
    dump = dump_library(db)
    # 0.41: while background jobs write proposals, a slow grouping pass is not repeated on every poll: the previous
    # one is served ("regrouping") and a thread regroups at most every dump_cache.REBUILD_EVERY seconds
    snap, stale = dump_cache.snapshot_info(db, allow_stale=True)
    if snap.unproposed:  # files not analysed yet: the newest few right away, the rest by the dump_analyze job
        # (a served snapshot may be older than proposals made since: those files are not proposed again)
        missing = list(db.scalars(select(Comic).where(Comic.id.in_(snap.unproposed),
                                                      Comic.id.not_in(select(OrganizeItem.comic_id)))))
        order = {cid: n for n, cid in enumerate(snap.unproposed)}
        missing.sort(key=lambda c: order[c.id])
        if missing:
            with dump_cache.background_writes():  # proposals, like the dump_analyze job's
                _propose_some(db, missing, {})
            # groups from the proposals as they are now: a file analysed now joins its series on this very read
            # (a slow pass: on the next regrouping)
            snap, stale = dump_cache.snapshot_info(db, allow_stale=True)
    if request is not None and response is not None:  # 0.45: an unchanged list answers 304
        # 0.46: the search's "copy in the library" also reads hashes and duplicate groups
        copies = dump_search.copies_stamp(db) if query.in_library == "copy" else None
        etag = _dump_etag(db, snap, stale, user, (page, per_page, frames, query.key(), copies))
        cache = {"ETag": etag, "Cache-Control": "private, no-cache"}  # stored, always asked again
        # the gzip layer marks the validator weak (W/"..."): the same list either way
        if etag in [t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")]:
            return Response(status_code=304, headers=cache)
        response.headers.update(cache)
    from ..services.dump_books import library_at_rest
    from ..services.replace import replacement_index

    # one query, not one per file (the page polls this list); 0.45: kept while the grouping's versions hold
    replacements = replacement_index(db, dump_cache.state_key())
    total = len(snap.ids)
    if query.active:
        from ..services.dump_cache import dump_frame_pages, dump_pages

        ids = dump_search.search(db, snap, query)
        found_frames = len({snap.groups.get(cid) or f"comic|{cid}" for cid in ids})
        pages_of = (dump_frame_pages(ids, snap.groups, max(1, min(frames, 500))) if frames
                    else dump_pages(ids, snap.groups, max(1, min(per_page, 1000))))
    else:
        pages_of = snap.frame_pages(max(1, min(frames, 500))) if frames else snap.pages(max(1, min(per_page, 1000)))
        ids = list(snap.ids)
    ids_found = ids
    if page is not None:
        page = min(max(1, page), len(pages_of) or 1)
        ids = pages_of[page - 1] if pages_of else []
    loaded = {c.id: c for c in db.scalars(select(Comic).where(Comic.id.in_(ids)))}
    comics = [loaded[cid] for cid in ids if cid in loaded and not loaded[cid].missing]
    items = {i.comic_id: i for i in db.scalars(select(OrganizeItem).options(lazyload(OrganizeItem.comic))
                                                 .where(OrganizeItem.comic_id.in_([c.id for c in comics])))}
    waiting = dump_actions.pending_edits(db)  # edits stored while a job held the Dump: shown as they will be
    matches = library_matches(db, comics)  # stored hashes only, a few queries for the whole page
    with library_at_rest(db):  # the entries only read: whether the books changed is asked once, not per file
        entries = [dump_actions.overlay(_item_dict(items.get(c.id), c, db, snap.groups.get(c.id, ""), replacements,
                                                   matches, snap),
                                        waiting.get(items[c.id].id) if items.get(c.id) else None) for c in comics]
    out = {
        "total": total,
        "frames": snap.frame_count(),  # 0.39: frames in the whole list ("N groups · M files")
        "page": page or 1,
        "pages": len(pages_of) if page is not None else 1,
        "path": dump.path if dump else None,
        "regrouping": stale,  # 0.41: the groups are those of a moment ago; a new grouping pass is on its way
        # 0.46: what a search or quick filter found (None: the whole list), and the languages to filter by
        "match": {"frames": found_frames, "files": len(ids_found)} if query.active else None,
        "languages": dump_search.languages(db, snap),
        "libraries": [{"id": lib.id, "name": lib.name, "kind": lib.kind, "path": lib.path} for lib in regular_libraries(db)],
        "items": entries,
    }
    _mark_best_versions(out["items"], comics, items, snap.books)
    _series_briefs(db, out["items"])
    _run_checks(db, out, comics, items, snap)
    return out


def _run_checks(db: Session, out: dict, comics: list[Comic], items: dict, snap) -> None:
    """0.50: per frame of the page whether it needs the AI's run check and what the check said
    (``run_checks`` {frame key: {"needed", "check"}}), and whether the check can run at all (``run_check_available``:
    the accept asks before an unchecked frame only then). Stored data only."""
    from ..services import run_check

    groups: dict[str, list] = {}
    for c in comics:
        key = snap.groups.get(c.id) or ""
        item = items.get(c.id)
        if key.startswith("series|") and item is not None and item.status not in ("queued", "applied", "trashed"):
            groups.setdefault(key, []).append((item, c))
    out["run_checks"] = run_check.page_checks(db, {k: v for k, v in groups.items() if len(v) >= 2})
    out["run_check_available"] = run_check.available(db)


def _series_briefs(db: Session, entries: list[dict]) -> None:
    """0.45: the "already in the library" series of the listed files with "#id · N comics" and main authors, one
    lookup for the page (the cached ``existing_series`` dicts are replaced, not changed)."""
    from ..services import series_brief

    existing = [e.get("existing_series") for e in entries]
    series_brief.attach(db, existing)
    for e, s in zip(entries, existing):
        if s is not None:
            e["existing_series"] = s


def _mark_best_versions(entries: list[dict], comics: list[Comic], items: dict, books: dict | None = None) -> None:
    """0.43: inside each frame, files that are the same book (services/quality.version_key, by their proposals:
    number, title, format) get ``best`` / ``lower_quality`` / ``quality_reason``. Stored data only.
    A Dump e-book going to Books by its book (``books``: ``dump_cache.Snapshot.books``, the files of one
    book whatever their titles) and format family (``quality.book_version_key``)."""
    from collections import defaultdict

    from ..services import magazine_order, quality
    from ..services.filename_parser import number_value

    by_id = {c.id: c for c in comics}
    issues = {e["comic"]["id"] for e in entries if e.get("magazine")}  # files going to a Magazines library
    frames: dict[str, list[Comic]] = defaultdict(list)
    for entry in entries:
        comic = by_id.get(entry["comic"]["id"])
        if comic is not None:
            frames[entry.get("group") or f"alone:{comic.id}"].append(comic)

    def key(c: Comic):
        it = items.get(c.id)
        if books and c.id in books:
            return quality.book_version_key(c, books[c.id])
        if it is None:
            return quality.version_key(c)
        return quality.version_key(c, number_value=number_value(it.number), title=it.title, fmt=it.format,
                                   use_own=False)

    def year(c: Comic) -> int | None:  # 1.3: the proposal's year (the one the accept files it with)
        it = items.get(c.id)
        return (it.year if it is not None else None) or c.year

    marks: dict[int, dict] = {}
    for members in frames.values():
        if len(members) > 1:
            same = magazine_order.version_key(members, items) if members[0].id in issues else key
            marks.update(quality.mark_versions(members, same, year=year))
    for entry in entries:
        entry.update(marks.get(entry["comic"]["id"]) or {})


INLINE_PROPOSALS = 20  # files without a proposal the Dump list proposes itself (the newest); the rest: a job
INLINE_SECONDS = 1.0  # and for at most this long
INLINE_BUSY_MS = 500  # a write the list makes waits at most this long for another writer (else the job does it)


def _propose_some(db: Session, missing: list[Comic], items: dict) -> None:
    """Proposals for the newest Dump files that have none, each written at once (the write lock is held for
    milliseconds), for at most INLINE_PROPOSALS files and INLINE_SECONDS; every other one goes to the
    ``dump_analyze`` job and is listed as "analysing" meanwhile (``_item_dict`` without a proposal).
    A large Dump proposed in one transaction would hold the write lock for many minutes; the scan,
    the user's edits and accepts would fail with "database is locked". The writes go through a connection of their
    own whose busy timeout is INLINE_BUSY_MS: a list never waits 30 s for another writer."""
    import time

    from sqlalchemy.exc import IntegrityError, OperationalError

    from ..db import get_engine

    db.commit()  # nothing of this request is open while the proposals are written
    started = time.monotonic()
    done: list[int] = []
    with get_engine().connect() as conn:
        conn.exec_driver_sql(f"PRAGMA busy_timeout={INLINE_BUSY_MS}")
        conn.commit()
        try:
            with Session(bind=conn, expire_on_commit=False) as wdb:
                for comic in missing[:INLINE_PROPOSALS]:
                    if time.monotonic() - started > INLINE_SECONDS:
                        break
                    try:
                        with wdb.no_autoflush:  # no write until the proposal is complete
                            mine = wdb.get(Comic, comic.id)
                            if mine is None or mine.missing:
                                continue
                            propose(wdb, mine)
                        wdb.commit()
                    except IntegrityError:  # 0.45: the dump_analyze job proposed it at the same moment
                        wdb.rollback()  # (UNIQUE organize_items.comic_id): it has its proposal, read below
                    except OperationalError as exc:  # another writer holds the database: the job does it later
                        wdb.rollback()
                        log.info("Dump list: proposals left to the analysis job (%s)", exc.orig)
                        break
                    done.append(comic.id)
        finally:
            conn.rollback()
            conn.exec_driver_sql("PRAGMA busy_timeout=30000")
            conn.commit()
    if done:
        for comic in missing:
            if comic.id in done:
                db.expire(comic)  # propose may have changed it (reading direction)
        items.update({i.comic_id: i for i in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id.in_(done)))})
    rest = [c.id for c in missing if c.id not in set(done)]
    if rest:
        jobs.queue_dump_analysis(rest)


@router.get("/dump/count")
def dump_count(db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not user.is_admin:
        return {"count": 0}
    # 0.34: the cached grouping pass knows the list; 0.41: never waits for a regrouping caused by background work
    return {"count": len(dump_cache.snapshot_info(db, allow_stale=True)[0].ids)}


@router.get("/dump/strays")
def dump_strays(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Audio and video files in the Dump outside the folders for them, as the last scan counted them."""
    from ..services import dump_strays as svc

    return svc.summary(db)


RUN_FILES_LIMIT = 300


@router.get("/dump/run-files/{series_id}")
def run_files(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The files of a run a Dump card offers as a candidate ("Uncertain which run this belongs to: choose"), so the
    user can look into it before picking: per file its format, number, year, language and file name, in the
    series' reading order (at most ``RUN_FILES_LIMIT``; ``total`` says how many there are). Database only."""
    from ..models import Series
    from .common import series_order

    series = db.get(Series, series_id)
    if series is None:
        raise HTTPException(404, "Series not found")
    rows = list(db.scalars(select(Comic).options(lazyload("*")).where(
        Comic.series_id == series_id, Comic.trashed.is_(False), Comic.missing.is_(False), Comic.book_id.is_(None))))
    ordered = series_order(rows)
    return {"series_id": series.id, "name": series.name, "year": series.year, "total": len(ordered),
            "files": [{"id": c.id, "format": c.format, "number": c.number, "year": c.year, "language": c.language,
                       "special": bool(c.special), "file_name": c.file_name} for c in ordered[:RUN_FILES_LIMIT]]}


class ItemEdit(BaseModel):
    library_id: DbId | None = None
    publisher: str | None = None
    series: str | None = None
    number: str | None = None
    year: Year | None = None
    format: str | None = None
    title: str | None = None
    run_year: Year | None = None  # 0.44: the frame's start year (None = automatic)
    run_own: bool | None = None  # 0.44: an AI run split: this run is a series of its own (never joins by year)
    keep_library: bool | None = None  # 0.28: the user confirmed a book going to a library other than Books
    book_type: str | None = None  # 0.55: a type of the user's list for a book ("" or null = no pick)
    author: str | None = None  # 0.56: a book's author(s), ";" between people ("" = the file's own authors)
    own_book: bool | None = None  # 0.66: true = not joined as a quality version of the library book on accept
    universe: str | None = None  # 0.79: a book's universe ("" = none of the user's; services/book_universes.py)
    # the user's pick among the run matcher's candidates: "s:<series id>", "y:<start year>", "" = none
    run_choice: Annotated[str, Field(max_length=24, pattern=r"^(|c|s:\d{1,12}|y:\d{4})$")] | None = None


def _check_edit(db: Session, item: OrganizeItem, changes: dict) -> None:
    """Refused before it is stored: a format the target library does not hold (400), an evident book sent to
    another library than Books without the user's confirmation (428: the UI asks and sends keep_library)."""
    from ..services.organizer import BookNeedsConfirm, check_dump_edit

    try:
        check_dump_edit(db, item, changes)
    except BookNeedsConfirm as exc:
        raise HTTPException(428, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.patch("/dump/items/{item_id}")
def edit_item(item_id: PathId, body: ItemEdit, alone: bool = False, db: Session = Depends(get_db),
              user: User = Depends(require_admin)):
    """alone=true: this volume only (a group the user split); otherwise library, format, publisher and series
    carry over to the other volumes of the series waiting in Dump. Applied at once when the Dump is free within
    locks.OWNER_INLINE_WAIT; else stored and applied by the dump_actions job (202, the item with
    ``pending: true`` as it will be). Refused only when the file was accepted (409) or is gone (404)."""
    item = db.get(OrganizeItem, item_id)
    if item is None:
        raise HTTPException(404, "Proposal not found")
    _refuse_accepted(item)
    changes = _clean_changes(body.model_dump(exclude_unset=True), db, [item_id])
    _check_edit(db, item, changes)
    action = dump_actions.record(db, dump_actions.EDIT, item.comic_id, item.id, {"changes": changes, "alone": alone})
    applied, error, _ = dump_actions.run_now_or_queue(db, action)
    if error is not None:
        raise _action_error(error)
    db.expire_all()
    out = _item_dict(item, item.comic, db, _group_in_dump(db, item))
    if not applied:
        return JSONResponse(jsonable_encoder(dump_actions.overlay(out, dump_actions.pending_edits(db).get(item.id))),
                            status_code=202)
    return out


def _series_universe(db: Session | None, existing: dict | None) -> str | None:
    """0.79: the universe of the library series a Dump file joins (its "Universe" placeholder)."""
    from ..models import Series

    if db is None or not existing or not existing.get("id"):
        return None
    series = db.get(Series, existing["id"])
    return series.universe if series is not None else None


def _book_fields(item: OrganizeItem | None, comic: Comic) -> dict:
    """0.56: what the Dump card of a book shows in Author and Cycle + Volume."""
    from ..services import book_authors
    from ..services.book_cycles import stand_in

    edited = set(json.loads(item.edited_json or "[]")) if item else set()
    series = item.series if item else comic.series_name
    title = item.title if item else comic.title
    # 0.64: a proposal that took a library book's authors (services/dump_books.adopt) shows them as the file's
    adopted = item.author if item is not None and item.author and "author" not in edited else None
    return {"author": item.author if item and "author" in edited else None,
            "file_authors": adopted or book_authors.join_names(book_authors.book_names(comic)),
            "book_cycle": None if not series or (stand_in(series, title) and not (item.number if item else comic.number))
            else series}


def _clean_changes(changes: dict, db: Session | None = None, item_ids: list[int] = ()) -> dict:
    for key in ("publisher", "series", "number", "title"):
        if isinstance(changes.get(key), str):
            changes[key] = changes[key].strip() or None
    if "author" in changes:  # 0.56: one spelling per person; "," or ";" typed, "A, B" stored
        from ..services.book_authors import join_names, split_names

        changes["author"] = join_names(split_names(changes["author"]))[:512] or None
    if "universe" in changes:  # 0.79: one line, in the spelling the library already uses
        from ..services.book_universes import canonical

        changes["universe"] = canonical(db, changes["universe"], but_items=item_ids) if db is not None else \
            " ".join(str(changes["universe"] or "").split())[:120] or None
    if changes.get("series") is None and "series" in changes:
        raise HTTPException(400, "Series cannot be empty")
    if changes.get("run_year") is not None and not valid_run_year(changes["run_year"]):
        raise HTTPException(400, RUN_YEAR_INVALID)
    for key in ("book_type", BOOK_TYPE_AI):  # 0.55: only a name of the user's list, in its spelling
        if key in changes:
            changes[key] = _book_type_value(db, changes[key], strict=key == "book_type")
    return changes


def _book_type_value(db: Session | None, value, *, strict: bool) -> str | None:
    """0.55: the list's own spelling of a Dump book type; None for an empty one. Not on the list: 400 for the
    user's pick, None for the AI's."""
    from ..services import book_types

    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    chosen = book_types.pick(book_types.type_list(db), value) if isinstance(value, str) and db is not None else None
    if chosen is None and strict:
        raise HTTPException(400, book_types.NOT_ON_LIST)
    return chosen


RUN_YEAR_INVALID = "The start year must be a year from 1930 to next year, or empty"


def valid_run_year(value) -> bool:
    """0.44: four digits, 1930 to next year."""
    from datetime import date

    return isinstance(value, int) and not isinstance(value, bool) and 1930 <= value <= date.today().year + 1


class FrameEdit(BaseModel):
    item_ids: IdList
    changes: ItemEdit


@router.patch("/dump/frame")
def edit_frame(body: FrameEdit, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A shared field edited on a group frame of the Dump page: the change goes to exactly the files the frame
    showed (``item_ids``), each as the user's own edit, and nowhere else (a frame edit sent per
    member without ``alone`` carried over to the other-language copies of the series). Files accepted or gone
    meanwhile are skipped. Applied at once when the Dump is free within locks.OWNER_INLINE_WAIT, else stored for
    the dump_actions job (``applied`` false)."""
    changes = _clean_changes(body.changes.model_dump(exclude_unset=True), db, body.item_ids)
    if not changes:
        raise HTTPException(400, "Nothing to change")
    ids = list(dict.fromkeys(body.item_ids))
    items = {i.id: i for i in db.scalars(select(OrganizeItem).where(OrganizeItem.id.in_(ids)))}
    if not items:  # 0.46: no such files at all (not "being moved", which says a job has them)
        raise HTTPException(404, "Item not found")
    trashing = dump_actions.pending_trash(db)
    targets = [items[i] for i in ids if i in items and items[i].status not in ("queued", "applied", "trashed")
               and items[i].comic_id not in trashing]
    if not targets:
        raise HTTPException(409, BEING_MOVED)
    # a book's attachment in its book's frame (services/dump_book_frames.py) follows the book: only the
    # library reaches it (it goes where its book goes); never the book's series, format, author, type or universe
    per = {it.id: _frame_changes(it, changes) for it in targets}
    targets = [it for it in targets if per[it.id]]
    if not targets:
        return {"applied": True, "edited": 0, "skipped": len(ids), "errors": []}
    for it in targets:
        _check_edit(db, it, per[it.id])
    actions = [dump_actions.record(db, dump_actions.EDIT, it.comic_id, it.id, {"changes": per[it.id], "alone": True})
               for it in targets]
    applied, errors = dump_actions.run_many_now_or_queue(db, actions)
    failed = [str(e) for e in errors.values() if e is not None]
    return {"applied": applied, "edited": len(targets) - len(failed), "skipped": len(ids) - len(targets),
            "errors": failed}



ATTACHMENT_FRAME_FIELDS = ("library_id", "keep_library")


def _frame_changes(item: OrganizeItem, changes: dict) -> dict:
    """The part of a frame edit a member takes: a book attachment only the library (``ATTACHMENT_FRAME_FIELDS``)."""
    from ..models import FMT_ATTACHMENT

    if item.comic is not None and item.comic.format == FMT_ATTACHMENT:
        return {k: v for k, v in changes.items() if k in ATTACHMENT_FRAME_FIELDS}
    return changes


def _kind_evidence(db: Session, item: OrganizeItem | None, comic: Comic) -> dict | None:
    from ..services import dump_kind_check, kind_evidence

    out = kind_evidence.card(db, item, comic)
    if out is not None:  # the button: always in the "click" mode, else to settle a conflict
        mode = dump_kind_check.ai_mode_cached(db)
        out["ask_ai"] = mode == "click" or (mode != "off" and out["decision"]["conflict"])
    return out


@router.post("/dump/items/{comic_id}/kind-ai")
def kind_ai(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """1.4: "Ask the AI" on a Dump card: one short question about what the file is (job ``dump_kind_check``, the
    user's tier on the AI lane); the answer is a vote on the card and the file is proposed again."""
    from ..services import dump_kind_check

    try:
        return {"job_id": dump_kind_check.queue_click(db, [comic_id])}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


# --- 0.37: AI proposals for a whole frame (services/ai_frames.py) -------------------------------------

class FrameAiIn(BaseModel):
    item_ids: IdList
    provider: str | None = None
    lang: str = "en"
    force: bool = False  # ask again although a fresh answer is stored


@router.post("/dump/frame/ai")
def frame_ai(body: FrameAiIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """One AI call for the whole frame, as a job on the AI lane (``dump_frame_ai``). A fresh stored answer for the
    same frame is returned without a new call. 0.51: the answer is applied to the frame's proposals by itself
    (``apply_frame_answer(auto=True)``: the checks of a hand edit; never an accept into a library)."""
    from ..services import ai_frames

    try:
        row = ai_frames.request(db, body.item_ids, body.provider, body.lang, force=body.force, by=user.username,
                                auto_apply=True)
    except ai_frames.FrameError as exc:
        raise HTTPException(409 if str(exc) == ai_frames.NOT_ONE_FRAME else 400, str(exc)) from None
    # 0.51: the user's click needs no second confirmation: a stored answer that is still fresh (no new
    # call) is applied now, like a new answer is when its job ends (``jobs._dump_frame_ai``)
    if row.status == "ready" and ai_frames.wants_auto_apply(row):
        try:
            apply_frame_answer(db, row, frame=True, item_ids=[], edits=None, by=user.username, auto=True)
        except FrameApplyError as exc:
            log.info("Frame AI %s: not applied by itself: %s", row.id, exc.message)
        db.refresh(row)
    out = ai_frames.as_dict(row)
    ai_frames.run_names(db, [out])  # 0.66: the series name each run of a split gets
    return out


@router.get("/dump/ai-frames")
def frame_ai_list(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The AI answers waiting on Dump frames that did not change since (database only)."""
    from ..services import ai_frames

    return ai_frames.listing(db)


@router.post("/dump/ai-frames/{suggestion_id}/reject")
def frame_ai_reject(suggestion_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..models import AiFrameSuggestion

    row = db.get(AiFrameSuggestion, suggestion_id)
    if row is None:
        raise HTTPException(404, "Proposal not found")
    if row.status in ("pending", "ready", "failed"):
        row.status, row.decided_at = "rejected", utcnow()
        db.commit()
    return {"ok": True}


@router.post("/dump/ai-frames/{suggestion_id}/split")
def frame_ai_split(suggestion_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.44: "Split into N series": every run of the AI's answer becomes its own frame (series name = the run's,
    start year = the run's), each file as its own stored edit with the usual checks. Refused when the frame
    changed meanwhile. The previous values are kept for ``/undo-split``."""
    from ..models import AiFrameSuggestion
    from ..services import ai_frames

    row = db.get(AiFrameSuggestion, suggestion_id)
    if row is None or row.status != "ready":
        raise HTTPException(404, "This AI proposal was already decided or is not ready")
    if not ai_frames.is_fresh(db, row):
        raise HTTPException(409, ai_frames.FRAME_CHANGED)
    members = ai_frames.members_of(db, json.loads(row.item_ids_json))
    try:
        planned = ai_frames.split_changes(row, members)
    except ai_frames.FrameError as exc:
        raise HTTPException(400, str(exc)) from None
    by_id = {it.id: it for it, _ in members}
    errors: list[str] = []
    actions = []
    wrote: dict[int, dict] = {}
    for item_id, change in planned.items():
        item = by_id[item_id]
        try:
            change = _clean_changes(dict(change), db)
            _check_edit(db, item, change)
        except HTTPException as exc:
            errors.append(f"{item.comic.file_name}: {exc.detail}")
            continue
        wrote[item_id] = change
        actions.append(dump_actions.record(db, dump_actions.EDIT, item.comic_id, item.id,
                                           {"changes": change, "alone": True, "ai": ["series"]}))
    before = ai_frames.before_split(members, wrote)
    row = db.get(AiFrameSuggestion, suggestion_id)
    row.status, row.decided_at = "split", utcnow()
    payload = json.loads(row.payload_json or "{}")
    payload["_split"] = {"before": before, "planned": wrote, "by": user.username, "series": members[0][0].series if members else None}
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    db.commit()
    applied, failures = dump_actions.run_many_now_or_queue(db, actions) if actions else (True, {})
    errors += [str(e) for e in failures.values() if e is not None]
    return {"applied": applied, "edited": len(actions) - sum(1 for e in failures.values() if e is not None),
            "runs": len(payload.get("runs") or []), "errors": errors}


@router.post("/dump/ai-frames/{suggestion_id}/undo-split")
def frame_ai_undo_split(suggestion_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.44: puts the files of an applied AI split back as they were (files still waiting in the Dump)."""
    from ..models import AiFrameSuggestion
    from ..services import ai_frames

    row = db.get(AiFrameSuggestion, suggestion_id)
    if row is None:
        raise HTTPException(404, "Proposal not found")
    try:
        planned = ai_frames.undo_changes(db, row)
    except ai_frames.FrameError as exc:
        raise HTTPException(409, str(exc)) from None
    payload = json.loads(row.payload_json or "{}")
    before = (payload.get("_split") or {}).get("before") or {}
    # 0.45: the user's own edit marks as they were before the split travel with each stored edit, so they come
    # back also when the edit waits for the Dump lock (the dump_actions job; ``organizer.restore_marks``)
    action_of = {i: dump_actions.record(db, dump_actions.EDIT, db.get(OrganizeItem, i).comic_id, i,
                                        {"changes": change, "alone": True}
                                        | ({"edited": sorted((before.get(str(i)) or {}).get("edited") or [])}
                                           if str(i) in before else {}))
                 for i, change in planned.items()}
    actions = list(action_of.values())
    payload["_split"]["undone"] = True
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    row.status = "rejected"
    db.commit()
    applied, failures = dump_actions.run_many_now_or_queue(db, actions) if actions else (True, {})
    return {"applied": applied, "restored": len(actions), "errors": [str(e) for e in failures.values() if e]}


@router.get("/dump/ai-splits")
def frame_ai_splits(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.44: AI splits applied in the last day that can be undone."""
    from ..services import ai_frames

    return ai_frames.recent_splits(db)


class FrameAiApply(BaseModel):
    frame: bool = True  # the frame's series and publisher for every file
    item_ids: IdList = []  # files whose number, year and format are taken
    # 0.38: the user's own values typed into the proposal: {"series", "publisher", "files": {id: {number, year,
    # format}}}; checked like the AI's answer, then like any hand edit
    edits: dict | None = None


@router.post("/dump/ai-frames/{suggestion_id}/apply")
def frame_ai_apply(suggestion_id: PathId, body: FrameAiApply, db: Session = Depends(get_db),
                   user: User = Depends(require_admin)):
    """The user accepts the AI's proposal for a frame, whole or per file. Every file gets its own stored edit
    (``alone``: nothing travels past the frame) through the same checks as a hand edit (format per library, the
    book confirmation: such a file is skipped with the reason). Refused when the frame changed meanwhile."""
    from ..models import AiFrameSuggestion

    row = db.get(AiFrameSuggestion, suggestion_id)
    try:
        return apply_frame_answer(db, row, frame=body.frame, item_ids=body.item_ids, edits=body.edits,
                                  by=user.username)
    except FrameApplyError as exc:
        raise HTTPException(exc.status, exc.message) from None


class FrameApplyError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def apply_frame_answer(db: Session, row, *, frame: bool, item_ids: list[int], edits: dict | None, by: str | None,
                       auto: bool = False) -> dict:
    """The AI's answer for a frame applied to its proposals: the user's "Apply" (``frame_ai_apply``) and, 0.51
    (the Dump's AI Assist needs no confirmation after the click), the same path run by itself when the user's
    own "AI" click gets its answer (``auto``: the whole frame, every file, ``jobs._dump_frame_ai`` / ``frame_ai``).
    Every file its own stored edit (``alone``) through the hand edit's checks (``_check_edit``: format per library,
    the book confirmation); a file refused is skipped with the reason, the rest applied. Only Dump proposals change,
    nothing is accepted into a library. ``auto``: the answer stays "ready" with ``_auto`` (what changed, what was
    skipped and why, the values before for "Undo"), and is stamped to the frame as it is after the edits
    (``ai_frames.settle_auto``) so the panel keeps showing it; what the user typed before the click stays and is
    listed (``ai_frames.keep_typed``; their own "Apply" takes the AI's value). FrameApplyError: not ready (404), frame changed (409),
    a user value unusable (400)."""
    from ..models import AiFrameSuggestion
    from ..services import ai_frames

    if row is None or row.status != "ready":
        raise FrameApplyError(404, "This AI proposal was already decided or is not ready")
    if not ai_frames.is_fresh(db, row):
        raise FrameApplyError(409, ai_frames.FRAME_CHANGED)
    suggestion_id = row.id
    members = ai_frames.members_of(db, json.loads(row.item_ids_json))
    library = db.get(Library, members[0][0].library_id) if members and members[0][0].library_id else None
    try:
        overrides = ai_frames.clean_overrides(edits, members, ai_frames.allowed_formats(library))
    except ai_frames.FrameError as exc:
        raise FrameApplyError(400, str(exc)) from None
    if auto:
        item_ids = [it.id for it, _ in members]
    planned = ai_frames.changes_for(row, members, frame=frame, file_ids=set(item_ids), overrides=overrides,
                                    named=ai_frames.named_library(library))
    kept = ai_frames.keep_typed(planned, members) if auto else []
    by_id = {it.id: it for it, _ in members}
    errors: list[str] = []
    skipped: list[dict] = []
    actions: dict[int, int] = {}
    for item_id, change in planned.items():
        item = by_id[item_id]
        try:
            change = _clean_changes(dict(change), db)
            _check_edit(db, item, change)
        except HTTPException as exc:
            errors.append(f"{item.comic.file_name}: {exc.detail}")
            skipped.append({"item_id": item_id, "file": item.comic.file_name, "reason": str(exc.detail)})
            continue
        planned[item_id] = change
        # what the AI gave (not what the user typed over it) is marked as the AI's (organizer.AI_VALUE, YEAR_AI)
        ai = sorted(k for k in change if k not in overrides["files"].get(str(item_id), {}) and not overrides.get(k))
        actions[item_id] = dump_actions.record(db, dump_actions.EDIT, item.comic_id, item.id,
                                               {"changes": change, "alone": True, "ai": ai})
    row = db.get(AiFrameSuggestion, suggestion_id)
    payload = json.loads(row.payload_json or "{}")
    if auto:
        payload["_auto"] = ai_frames.auto_record(members, {i: planned[i] for i in actions}, skipped, by, kept)
    else:
        row.status, row.decided_at = "accepted", utcnow()
        # what the user typed over the AI's answer stays with the decision (AI answer vs user edit)
        payload["_accepted"] = {"frame": frame, "files": sorted(set(item_ids)),
                                "owner_edited": ai_frames.owner_edited(row, overrides), "by": by}
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    db.commit()
    applied, failures = dump_actions.run_many_now_or_queue(db, list(actions.values())) if actions else (True, {})
    failed = {i: e for i, e in ((i, failures.get(a)) for i, a in actions.items()) if e is not None}
    errors += [str(e) for e in failed.values()]
    if auto:
        row = db.get(AiFrameSuggestion, suggestion_id)
        payload = json.loads(row.payload_json or "{}")
        for item_id, exc in failed.items():
            payload["_auto"]["skipped"].append({"item_id": item_id, "file": by_id[item_id].comic.file_name,
                                                "reason": str(exc)})
            payload["_auto"]["planned"].pop(str(item_id), None)
        row.payload_json = json.dumps(payload, ensure_ascii=False)
        db.commit()
        ai_frames.settle_auto(db, row)  # the edits are in: the answer follows the frame (else at the next listing)
    return {"applied": applied, "edited": len(actions) - len(failed), "unchanged": len(members) - len(planned),
            "errors": errors, "skipped": skipped + [{"item_id": i, "file": by_id[i].comic.file_name,
                                                     "reason": str(e)} for i, e in failed.items()]}


@router.post("/dump/ai-frames/{suggestion_id}/undo-apply")
def frame_ai_undo_apply(suggestion_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.51: "Undo" of an answer applied by itself after the user's "AI" click: the files still waiting in the Dump
    get their values (and the user's edit marks) from before back, where the AI's value is still in place."""
    from ..models import AiFrameSuggestion
    from ..services import ai_frames

    row = db.get(AiFrameSuggestion, suggestion_id)
    if row is None:
        raise HTTPException(404, "Proposal not found")
    try:
        planned, before = ai_frames.undo_auto_changes(db, row)
    except ai_frames.FrameError as exc:
        raise HTTPException(409, str(exc)) from None
    actions = [dump_actions.record(db, dump_actions.EDIT, db.get(OrganizeItem, i).comic_id, i,
                                   {"changes": change, "alone": True}
                                   | ({"edited": sorted(before[str(i)].get("edited") or [])} if str(i) in before else {}))
               for i, change in planned.items()]
    row = db.get(AiFrameSuggestion, suggestion_id)
    payload = json.loads(row.payload_json or "{}")
    payload["_auto"]["undone"] = True
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    row.status, row.decided_at = "rejected", utcnow()
    db.commit()
    applied, failures = dump_actions.run_many_now_or_queue(db, actions) if actions else (True, {})
    return {"applied": applied, "restored": len(actions), "errors": [str(e) for e in failures.values() if e]}

def _group_in_dump(db: Session, item: OrganizeItem) -> str:
    """The edited file's group among the files listed in Dump now (its new series may join another group)."""
    groups = dump_cache.snapshot(db).groups
    if item.comic_id in groups:
        return groups[item.comic_id]
    accepted = _accepted_comic_ids(db)
    comics = [c for c in pending_dump_comics(db) if c.id not in accepted]
    items = {i.comic_id: i for i in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id.in_([c.id for c in comics])))}
    rows = [(items.get(c.id), c) for c in comics]
    if item.comic_id not in {c.id for c in comics}:
        rows.append((item, item.comic))
    return dump_group_keys(db, rows)[item.comic_id]


class ApplyIn(BaseModel):
    item_ids: IdList
    # items whose metadata is embedded into the file after moving (CBR/CB7 are converted to CBZ)
    write_comicinfo_items: IdList = []
    allow_duplicates: IdList = []  # item ids the user wants imported although the comic is already in the library
    # item ids accepted although the file cannot belong to the run of its target series ("accept anyway")
    allow_runs: IdList = []
    # 0.50: the user confirmed accepting frames the AI has not checked for series runs yet
    unchecked_ok: bool = False
    # 0.59: "item_id:book_id": the file joins that library book as another quality version of its format
    as_versions: Annotated[list[str], Field(max_length=MAX_IDS)] = []
    # item id -> ``shown`` of its card when the user accepted it (the list's; the page waits some seconds for an undo):
    # a file whose card says something else now is not filed. An item without one is not compared
    shown: Annotated[dict[DbId, Annotated[str, Field(max_length=64)]], Field(max_length=MAX_IDS)] = {}


@router.post("/dump/apply")
def apply_items(body: ApplyIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Queues the accept on the fast lane (jobs.FAST_LANE). The items leave the Dump list in the same transaction
    (status "queued"); a failure brings them back as "error" with the reason. ``changed`` in the answer: files left in
    the Dump because their proposal is not the one the card showed (the user looks at them again)."""
    from ..services import book_versions

    items = list(db.scalars(select(OrganizeItem).where(OrganizeItem.id.in_(body.item_ids))))
    trashing = dump_actions.pending_trash(db)  # waiting for the trash: not listed, never moved
    # a file in the trash (or gone) is never accepted: that would pull it out of the trash
    items = [i for i in items if i.status not in ("queued", "applied", "trashed") and i.comic_id not in trashing
             and i.comic is not None and not i.comic.trashed and not i.comic.missing]
    changed = sorted(i.id for i in items if i.id in body.shown and body.shown[i.id] != shown_stamp(i))
    items = [i for i in items if i.id not in changed]
    left_out = {"changed": changed} if changed else {}
    bad = [i for i in items if not i.dest_path]
    if bad:
        raise HTTPException(400, "Some items have no target library selected.")
    # a file whose run the matcher is uncertain about waits for the user's pick on its card: never accepted blind
    waiting = [i for i in items if run_match.uncertain(i)]
    items = [i for i in items if i not in waiting]
    if not items:
        return {"queued": 0} | ({"uncertain": len(waiting)} if waiting else {}) | left_out
    ids = {i.id for i in items}
    if not body.unchecked_ok:
        from ..services import run_check

        unchecked = run_check.unchecked_frames(db, sorted(ids))
        if unchecked:  # 0.50: an unchecked frame is accepted only after a confirm
            raise HTTPException(428, run_check.UNCHECKED)
    return {"queued": len(items), "uncertain": len(waiting), "job_id": jobs.enqueue("dump_apply", {
        "by": user.username,
        "item_ids": sorted(ids),
        "write_comicinfo_items": sorted(set(body.write_comicinfo_items) & ids),
        "allow_duplicates": sorted(set(body.allow_duplicates) & ids),
        "allow_runs": sorted(set(body.allow_runs) & ids),
        "as_versions": sorted(f"{i}:{b}" for i, b in book_versions.parse_pairs(body.as_versions).items() if i in ids),
    }, dedupe=False, by_owner=True)} | left_out


@router.post("/dump/analyze")
def analyze(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    dump = dump_library(db)
    if dump is None:
        raise HTTPException(409, NO_DUMP)
    scan_id = jobs.enqueue("scan", {"library_id": dump.id}, by_owner=True)
    return {"job_id": scan_id}


@router.post("/dump/items/{comic_id}/trash")
def trash_dump_comic(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Decided under DUMP_LOCK with the row re-read (an accept may be moving this very file); while a job holds
    the Dump the request is stored and applied by the dump_actions job (202, the file leaves the list at once)."""
    comic = db.get(Comic, comic_id)
    if comic is None or not comic.library.is_dump:
        raise HTTPException(404, "File not found in Dump")
    _refuse_accepted(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)))
    action = dump_actions.record(db, dump_actions.TRASH, comic.id, payload={"reason": "dump", "by": user.username})
    with audit.actor(user.username):
        applied, error, trash_id = dump_actions.run_now_or_queue(db, action)
    if error is not None:
        raise _action_error(error)
    if not applied:
        return JSONResponse({"ok": True, "queued": True}, status_code=202)
    return {"ok": True, "trash_id": trash_id}


# 0.42: "Trash all" of a Dump frame, "Trash selected" of the page: one request for many files
FRAME_CHANGED = "This frame changed since the page showed it: look at it again before trashing it"
ALREADY_TRASHING = "Already on its way to the trash"
NOT_IN_DUMP = "File not found in Dump"


class BulkTrashIn(BaseModel):
    comic_ids: IdList
    frame: str | None = None  # the frame (group key) the page showed: refused when its files changed meanwhile


@router.post("/dump/trash")
def trash_dump_comics(body: BulkTrashIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Moves the given Dump files to the trash (reason "dump") in one request: one stored action per file, applied
    under DUMP_LOCK like the single trash, or by the dump_actions job when a job holds the Dump (202, the files leave
    the list at once). Files accepted meanwhile, already on their way to the trash or gone are skipped with the
    reason. ``frame``: the files must still be exactly that frame of the list (a file that joined it, or left it
    for another one, is something the user did not see: 409)."""
    ids = list(dict.fromkeys(body.comic_ids))
    if not ids:
        raise HTTPException(400, "Nothing to trash")
    snap = dump_cache.snapshot(db)
    listed = set(snap.ids)
    if body.frame is not None:
        members = {cid for cid in snap.ids if snap.groups.get(cid) == body.frame}
        if not members or any(cid in listed and cid not in members for cid in ids) or members - set(ids):
            raise HTTPException(409, FRAME_CHANGED)
    comics = {c.id: c for c in db.scalars(select(Comic).where(Comic.id.in_(ids)))}
    items = {i.comic_id: i for i in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id.in_(ids)))}
    trashing = dump_actions.pending_trash(db)
    skipped: list[dict] = []
    targets: list[int] = []
    for cid in ids:
        comic, item = comics.get(cid), items.get(cid)
        if comic is None or comic.missing or comic.trashed or not comic.library.is_dump:
            skipped.append({"comic_id": cid, "reason": NOT_IN_DUMP})
        elif item is not None and item.status == "queued":
            skipped.append({"comic_id": cid, "reason": BEING_MOVED})
        elif cid in trashing:
            skipped.append({"comic_id": cid, "reason": ALREADY_TRASHING})
        else:
            targets.append(cid)
    if not targets:
        return {"trashed": 0, "queued": False, "skipped": skipped, "errors": []}
    actions = [dump_actions.record(db, dump_actions.TRASH, cid, items[cid].id if cid in items else None,
                                   {"reason": "dump", "by": user.username}) for cid in targets]
    with audit.actor(user.username):
        applied, errors = dump_actions.run_many_now_or_queue(db, actions)
    failed = [str(e) for e in errors.values() if e is not None]
    out = {"trashed": len(targets) - len(failed), "queued": not applied, "skipped": skipped, "errors": failed}
    return out if applied else JSONResponse(out, status_code=202)


@router.post("/dump/items/{comic_id}/unpack")
def unpack_again(comic_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.31: "Try again" on a Dump ZIP that could not be unpacked (a full disk, a copy that was cut short and is
    whole now). The job checks everything again; a ZIP that still fails keeps its reason."""
    from ..services import unzip

    comic = db.get(Comic, comic_id)
    if comic is None or comic.trashed or not comic.library.is_dump:
        raise HTTPException(404, "File not found in Dump")
    if comic.unpack_status not in ("failed", "pending"):
        raise HTTPException(400, "This file is not a ZIP waiting to be unpacked")
    if not unzip.enabled(db):
        raise HTTPException(400, "Unpacking ZIP files is switched off (Admin -> Technical settings)")
    unzip.ask_again(db, [comic.id])
    return {"job_id": jobs.enqueue("dump_unzip", {"comic_ids": [comic.id]}, by_owner=True)}


class ReplaceIn(BaseModel):
    target_id: DbId


@router.post("/dump/items/{comic_id}/replace")
def replace_with_dump_file(comic_id: PathId, body: ReplaceIn, db: Session = Depends(get_db),
                           user: User = Depends(require_admin)):
    """Use this Dump file as the new version of an existing library comic (keeps its progress)."""
    from ..services import library_move
    from ..services.archive import ArchiveError
    from ..services.replace import replace_from_dump

    source = db.get(Comic, comic_id)
    target = db.get(Comic, body.target_id)
    if source is None or not source.library.is_dump:
        raise HTTPException(404, "File not found in Dump")
    if target is None or target.library.is_dump:
        raise HTTPException(404, "Comic not found")
    _refuse_accepted(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == source.id)))
    if library_move.library_busy(target.library_id) or library_move.library_busy(source.library_id):
        raise HTTPException(409, library_move.LOCKED)
    try:
        with locks.files_for_request():  # never beside a job moving files (FILES_LOCK before DUMP_LOCK)
            # taken before the first write (locks.py); a scan holding it can take minutes: the request does not wait
            if not acquire_for_owner(DUMP_LOCK_WAIT):
                raise HTTPException(409, DUMP_BUSY)
            try:
                db.refresh(source)
                if not source.library.is_dump:  # accepted meanwhile
                    raise HTTPException(409, BEING_MOVED)
                try:
                    with audit.actor(user.username):
                        comic = replace_from_dump(db, source, target)
                except (ArchiveError, OSError) as exc:
                    db.rollback()
                    raise HTTPException(400, str(exc))
                db.commit()
            finally:
                DUMP_LOCK.release()
    except FilesBusy as exc:
        raise HTTPException(409, str(exc)) from None
    return {"ok": True, "comic_id": comic.id}


# --- Upload --------------------------------------------------------------------------

_SAFE_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


UPLOAD_FOLDERS = {"auto": "", "comic": "Comics", "manga": "Manga", "artbook": "Artbooks", "book": "Books",
                  "magazine": "Magazines"}  # Dump/Magazines


def upload_kind(filename: str, kind: str) -> tuple[str, str | None]:
    """The Dump folder kind an upload goes to, and why it differs from the one asked for (None: as asked).
    "auto" lets the app decide from the file type; a kind the file cannot be is corrected, never refused:
    documents and e-book-only formats are books; plain archives (ZIP/RAR/7z/TAR) are never books (0.51: a
    CBZ/CBR/CB7/CBT may be one: Dump/Books keeps it)."""
    from ..services.archive import COMIC_EXTS
    from ..services.books import BOOK_ARCHIVE_EXTS, BOOK_EXTS, file_ext
    from ..services.scanner import DOC_EXTS

    ext = file_ext(filename)
    if ext in DOC_EXTS:  # a plain document is a book only in Dump/Books (scanner.is_library_file)
        return "book", (None if kind in ("book", "auto") else "document")
    if ext in BOOK_EXTS - COMIC_EXTS and kind in ("comic", "manga", "artbook"):
        return "book", "ebook_only"
    if ext in COMIC_EXTS - BOOK_EXTS - BOOK_ARCHIVE_EXTS and kind == "book":
        return "auto", "comic_only"
    return kind, None


def publish_upload(part: Path, folder: Path, stem: str, ext: str) -> Path:
    """Gives the finished upload its name without ever replacing a file (services/upload_guard.publish_upload)."""
    from ..services.upload_guard import publish_upload as publish

    return publish(part, folder, stem, ext)


@router.put("/upload")
async def upload(request: Request, name: str, kind: str = "auto", mtime: float | None = None,
                 db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Streams the request body straight into the Dump folder (no temp copies). Admins only, like the rest of
    the Dump."""
    import uuid

    from ..services.archive import COMIC_EXTS
    from ..services.books import BOOK_EXTS, file_ext, file_stem

    allowed = COMIC_EXTS | BOOK_EXTS
    filename = _SAFE_NAME.sub("_", os.path.basename(name)).strip(" .")
    if not filename or file_ext(filename) not in allowed:
        raise HTTPException(400, "Unsupported file type. Allowed: " + ", ".join(sorted(allowed)))
    if kind not in UPLOAD_FOLDERS:
        raise HTTPException(400, "Unknown kind: " + ", ".join(UPLOAD_FOLDERS))
    asked = kind
    kind, reason = upload_kind(filename, kind)
    from ..services.upload_guard import UploadGuard, discard, keep_original_date, stream_to_file
    from ..services.write_guard import guard_write

    def start() -> tuple[Path, UploadGuard]:  # 0.36: database and disk steps in a worker thread, not on the loop
        dump = dump_library(db)
        if dump is None:
            raise HTTPException(409, NO_DUMP)
        folder = Path(dump.path) / UPLOAD_FOLDERS[kind]
        guard_write(folder, "upload a file")  # before the folder is made: the Dump's disk may be away
        folder.mkdir(parents=True, exist_ok=True)
        guard = UploadGuard(db, request, folder)  # too big or no room: refused before anything is written
        db.rollback()  # no read transaction kept open while the body streams in
        return folder, guard

    folder, guard = await run_in_threadpool(start)
    ext = filename[len(filename) - len(file_ext(filename)):]
    stem = file_stem(filename)
    # a short hidden name of its own per request: two uploads of one name never write into the same file, and a
    # long name cannot overflow the file-name limit with ".part"
    part = folder / f".rc-upload-{uuid.uuid4().hex}.part"
    size = 0
    try:
        await stream_to_file(request, part, guard)
        size = guard.size
        if size == 0:
            raise HTTPException(400, "Empty file")
        # the file's own date (File.lastModified), before the scan reads it
        await run_in_threadpool(keep_original_date, part, mtime)
        target = await run_in_threadpool(publish_upload, part, folder, stem, ext)
    except OSError as exc:
        await discard(part)
        log.warning("Upload of %s failed: %s", filename, exc)
        raise HTTPException(400, "The file could not be saved in the Dump folder")
    except BaseException:
        await discard(part)
        raise
    job_id = await run_in_threadpool(jobs.enqueue, "scan_paths", {"paths": [str(target)]})
    return {"ok": True, "path": str(target), "size": size, "job_id": job_id, "kind": kind, "asked": asked,
            "reason": reason}


# --- Trash -----------------------------------------------------------------------------

def _trash_dict(item: TrashItem, days: int) -> dict:
    expires = trash_service.expires_at(item, days)
    return {
        "id": item.id,
        "file_name": item.file_name,
        "original_path": item.original_path,
        "library_name": item.library_name,
        "file_size": item.file_size,
        "reason": item.reason,
        "trashed_at": item.trashed_at.isoformat() + "Z",
        "expires_at": expires.isoformat() + "Z" if expires else None,
        "snapshot": json.loads(item.snapshot_json or "{}"),
        # an item of an in-place library hidden in the app: its file never left its folder (restore only)
        "hidden": bool(item.hidden),
        # 0.49: the id alone came back after an emptied trash and the browser showed an older item's cached cover
        "cover_url": f"/api/trash/{item.id}/cover?v={trash_service.cover_version(item)}"
        if trash_service.cover_file(item.id).exists() else None,
    }


@router.get("/trash/summary")
def trash_summary(db: Session = Depends(get_db), user: User = Depends(current_user)):
    items = list(db.scalars(select(TrashItem))) if user.is_admin else []
    return {
        "count": len(items),
        "size": sum(i.file_size for i in items if not i.hidden),  # hidden items take no room in the trash
        "retention_days": trash_service.retention_days(db),
    }


@router.get("/trash")
def list_trash(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    days = trash_service.retention_days(db)
    items = db.scalars(select(TrashItem).order_by(TrashItem.trashed_at.desc()))
    return {"retention_days": days, "path": str(trash_dir(db)),
            "items": [_trash_dict(i, days) for i in items]}


@router.get("/trash/{item_id}/cover")
def trash_cover(item_id: PathId, request: Request, v: str | None = None, user: User = Depends(require_admin)):
    """0.49: the address the trash list gives (``?v=``, unique per item) is cached for good; one without it (an
    older page) is checked again every time. Both carry an ETag of the stored file."""
    path = trash_service.cover_file(item_id)
    try:
        st = path.stat()
    except OSError:
        raise HTTPException(404, "No cover") from None
    etag = f'"t{item_id}-{st.st_mtime_ns:x}-{st.st_size:x}"'
    cache = "private, max-age=31536000, immutable" if v else "private, no-cache"
    headers = {"Cache-Control": cache, "ETag": etag}
    if etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers=headers)
    try:
        data = path.read_bytes()
    except OSError:
        raise HTTPException(404, "No cover") from None
    return Response(data, media_type="image/webp", headers=headers)


@router.post("/trash/{item_id}/restore")
def restore_trash(item_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    item = db.get(TrashItem, item_id)
    if item is None:
        raise HTTPException(404, "Item not found in the trash")
    audiobook_id = item.audiobook_id  # an audiobook goes back to its folder and its own page
    video_id = item.video_id  # a video course (or one of its attachments): the course page
    podcast_id = item.podcast_id  # a podcast (or one episode's video): the podcast page
    article_id = item.article_id  # a saved article: its page
    watch_id = item.watch_id  # a Watch later video: its page
    gone = trash_service.owner_gone(db, item)
    try:
        with audit.actor(user.username):
            comic = trash_service.restore_item(db, item, commit=True)
    except (DumpBusy, FilesBusy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc))
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc))
    if comic is None:  # a variant cover (0.29): back in its series' folder; an audiobook: its own page
        if gone:  # only the files went back: a scan makes the new entry in a moment, no page to open yet
            audiobook_id = video_id = podcast_id = article_id = watch_id = None
        return {"ok": True, "comic_id": None, "path": None, "audiobook_id": audiobook_id, "video_id": video_id,
                "podcast_id": podcast_id, "article_id": article_id, "watch_id": watch_id}
    return {"ok": True, "comic_id": comic.id, "path": comic.path}


@router.delete("/trash/{item_id}")
def delete_trash(item_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    item = db.get(TrashItem, item_id)
    if item is None:
        raise HTTPException(404, "Item not found in the trash")
    from ..locks import DumpBusy, FilesBusy

    db.commit()  # reads only: no write open while DUMP_LOCK is waited for
    try:
        with audit.actor(user.username):
            freed = trash_service.delete_item(db, item)
    except trash_service.HiddenKept as exc:  # an in-place library's hidden item: restore only
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except LookupError as exc:  # 0.45: a restore took it back meanwhile
        db.rollback()
        raise HTTPException(404, str(exc)) from None
    except (DumpBusy, FilesBusy) as exc:  # FilesBusy while a job moves files (e.g. into the trash)
        raise HTTPException(409, str(exc)) from None
    except trash_service.TrashAway as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except OSError as exc:
        raise HTTPException(500, f"Cannot delete the file: {exc}")
    db.commit()
    return {"ok": True, "freed": freed}


@router.post("/trash/empty")
def empty_trash(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..locks import DumpBusy, FilesBusy

    try:
        with audit.actor(user.username):
            count, freed = trash_service.empty(db)
    except (DumpBusy, FilesBusy, trash_service.TrashAway) as exc:  # 0.45: item by item under the Dump lock; and FILES_LOCK
        raise HTTPException(409, str(exc)) from None
    return {"deleted": count, "freed": freed}


# --- Duplicates ------------------------------------------------------------------------

@router.get("/duplicates")
def list_duplicates(status: str = "pending", db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import pages
    from ..services.book_duplicates import children_counts
    from ..services.duplicates import ranked_members

    # every copy with its series and tags in a few queries, without the page lists: the groups decided so far only
    # add up
    groups = list(db.scalars(
        select(DuplicateGroup).where(DuplicateGroup.status == status).order_by(DuplicateGroup.created_at.desc())
        .options(selectinload(DuplicateGroup.members).selectinload(DuplicateMember.comic).options(
            *series_page_load(), selectinload(Comic.series)))))
    children = children_counts(db, [m.comic_id for g in groups for m in g.members])
    out = []
    for g in groups:
        # 0.43: the best version first (services/quality.py: pages, resolution, source, then file size, so
        # copies alike in everything else stay largest first as in 0.34); groups ordered by their largest file below.
        # 0.51: a full tie keeps a library copy before a Dump copy (``duplicates.ranked_members``, also "Keep the best")
        members = ranked_members(g, children)
        if len(members) < 2 and status == "pending":
            continue
        pages.want_cover_sizes(members)  # 0.36: sizes not known yet come from the cover_sizes job, not this GET
        from ..services.duplicates import guard_reason, marks as best_marks, protected_reason

        marks = best_marks(g, members, children)  # 0.56: the book rules for a group of books
        best = members[0] if members else None  # the default pick keeps it, the others are ticked
        # what "Select all" may not tick next to the copy it keeps (the best one): another format of a book,
        # an attachment, another language, 0.56: another edition; the bulk delete checks it again against what stays
        guard = {c.id: guard_reason(c, [best], g, children) if best and c.id != best.id else None for c in members}
        # what trash_selected refuses next to the best copy, also when it was ticked by hand ("Select smaller files")
        refused = {c.id: protected_reason(c, [best], g.reason, children) if best and c.id != best.id else None
                   for c in members}
        from ..services import book_versions
        from ..services.book_duplicates import is_book_reason

        # copies of a book in one format, by size (what they would be called as quality versions): High / Low
        sizes = book_versions.size_labels_of(members) if is_book_reason(g.reason) else {}

        out.append({
            "id": g.id,
            "reason": g.reason,
            "status": g.status,
            # 0.59: "Keep as quality versions" for a group of books (services/book_versions.versions_plan)
            "versions": book_versions.versions_plan(db, g) if is_book_reason(g.reason) and status == "pending"
            else None,
            "created_at": g.created_at.isoformat() + "Z",
            "best_id": best.id if best else None,
            "size": max((c.file_size or 0 for c in members), default=0),  # its largest file: the page's order
            "members": [
                comic_summary(c) | {
                    "path": c.path, "file_size": c.file_size, "file_ext": c.file_ext,
                    "library_id": c.library_id, "library_name": c.library.name, "is_dump": c.library.is_dump,
                    # an in-place library's copy is hidden in the app, never moved (services/write_guard.py)
                    "in_place": c.library.in_place,
                    "quality": quality_dict(c),
                    "original_date": original_date(c), "protected": guard.get(c.id), "refused": refused.get(c.id),
                    "size_label": sizes.get(c.id),
                } | {k: v for k, v in marks.get(c.id, {}).items() if k in ("lower_quality", "quality_reason")}
                | {"best": best is not None and c.id == best.id}
                for c in members
            ],
        })
    out.sort(key=lambda g: g["size"], reverse=True)  # stable: groups of one size stay newest first
    return out


class ResolveIn(BaseModel):
    trash: IdList = []
    ignore: bool = False
    # 0.34: the user chose "Delete all" for this group (the UI asks when every copy is ticked); without it the
    # group's last copy always stays
    allow_remove_all: bool = False


@router.post("/duplicates/{group_id}/resolve")
def resolve_duplicates(group_id: PathId, body: ResolveIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Remove selected" in one group: the same path as "Delete selected" over several groups
    (duplicates.trash_selected): protected files (another format of a book, an attachment, another or an unknown
    language) are refused, one live copy always stays, every file is committed on its own."""
    from ..services.duplicates import trash_selected

    group = db.get(DuplicateGroup, group_id)
    if group is None:
        raise HTTPException(404, "Group not found")
    member_ids = {m.comic_id for m in group.members}
    if body.ignore:
        group.status = "ignored"
        group.resolved_at = utcnow()
        db.commit()
        log.info("Duplicates group %s ignored by %s", group_id, user.username)
        return {"ok": True}
    wanted = list(dict.fromkeys(body.trash))
    if not set(wanted) <= member_ids:
        raise HTTPException(400, "Only files from this group can be removed")
    if len(set(wanted)) >= len(member_ids) and not body.allow_remove_all:
        raise HTTPException(400, "Keep at least one copy")
    if not wanted:  # nothing ticked: the group is resolved as it is
        group.status, group.resolved_at = "resolved", utcnow()
        db.commit()
        return {"ok": True, "trashed": 0, "skipped": []}
    with audit.actor(user.username):
        out = trash_selected(db, [{"group_id": group_id, "comic_ids": wanted,
                                   "allow_remove_all": body.allow_remove_all}], action="duplicates resolve")
    if not out["trashed"] and out["skipped"]:
        busy = [s for s in out["skipped"] if s["reason"] in (locks.BEING_MOVED, locks.DUMP_BUSY)]
        raise HTTPException(409, "; ".join(sorted({s["reason"] for s in (busy or out["skipped"])})))
    return {"ok": True, "trashed": out["trashed"], "skipped": out["skipped"]}


@router.post("/duplicates/{group_id}/versions")
def keep_as_versions(group_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.59: a group of books kept as quality versions of one book instead of trashing (at most 3 per
    format; nothing moves on disk: the copies are linked to the book that stays, by hand, so locked)."""
    from ..services import book_versions

    group = db.get(DuplicateGroup, group_id)
    if group is None:
        raise HTTPException(404, "Group not found")
    if group.status != "pending":
        raise HTTPException(409, "This group was resolved meanwhile")
    try:
        with audit.actor(user.username):
            plan = book_versions.keep_as_versions(db, group)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    accept = plan.get("accept") or []
    if not accept:
        group.status, group.resolved_at = "resolved", utcnow()
    book = db.get(Comic, plan["book_id"])
    wanted = [c.id for c in book_versions.versions_of(db, book) if book_versions.needs_measure(c)]
    db.commit()
    log.info("Duplicates group %s kept as quality versions of book %s by %s", group_id, plan["book_id"], user.username)
    job_id = book_versions.queue_measure(wanted, by_owner=True) if wanted else None
    accept_job = None
    if accept:
        # a copy still in the Dump is filed into the book as a version by the Dump's own accept
        # (the same checks, move and audit lines as "Add as another quality version" on the Dump card); the job
        # closes the group when the file is in (jobs._accept_as_version -> settle_groups)
        queued = apply_items(ApplyIn(item_ids=[a["item_id"] for a in accept],
                                     as_versions=[f"{a['item_id']}:{plan['book_id']}" for a in accept]), db, user)
        if queued.get("queued") != len(accept):
            raise HTTPException(409, book_versions.DUMP_BEING_ACCEPTED)
        accept_job = queued.get("job_id")
        log.info("Duplicates group %s: %d Dump copy(ies) accepted as quality versions of book %s (job %s)",
                 group_id, len(accept), plan["book_id"], accept_job)
    return {"ok": True, "book_id": plan["book_id"], "joined": plan["join"], "job_id": job_id,
            "accepting": [a["comic_id"] for a in accept], "accept_job_id": accept_job}


@router.post("/duplicates/{group_id}/reopen")
def reopen_duplicates(group_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A group marked "Not duplicates" is offered again ("To decide"): the user changed their mind, or a new action
    fits it (keeping the copies as quality versions). Only an ignored group that still has two live copies."""
    group = db.get(DuplicateGroup, group_id)
    if group is None:
        raise HTTPException(404, "Group not found")
    if group.status != "ignored":
        raise HTTPException(409, "This group is not marked as not duplicates")
    alive = [m for m in group.members if m.comic is not None and not m.comic.missing and not m.comic.trashed]
    if len(alive) < 2:
        raise HTTPException(409, "Fewer than two copies of this group are left")
    group.status, group.resolved_at = "pending", None
    db.commit()
    log.info("Duplicates group %s offered again by %s", group_id, user.username)
    return {"ok": True}


class TrashSelectedIn(BaseModel):
    # [{group_id, comic_ids, allow_remove_all?}]: the files ticked in each group; allow_remove_all (0.34) only for
    # a group whose every copy the user chose to delete ("Delete all"), else its last copy is skipped
    groups: Annotated[list[dict], Field(max_length=MAX_IDS)]


@router.post("/duplicates/trash-selected")
def trash_selected_duplicates(body: TrashSelectedIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Delete selected" over several groups: each file goes to the trash like a group's own "Remove selected",
    after the same checks again (protected files and a group's last copy are skipped, with the reason). A few
    files right away ({trashed, groups, skipped}); more run as the trash_duplicates job ({job_id, queued})."""
    from ..services.duplicates import INLINE_TRASH_MAX, trash_selected

    picks = [{"group_id": int(g.get("group_id") or 0), "comic_ids": [int(i) for i in g.get("comic_ids") or []],
              "allow_remove_all": g.get("allow_remove_all") is True}
             for g in body.groups if isinstance(g, dict)]
    picks = [p for p in picks if p["comic_ids"]]
    count = sum(len(p["comic_ids"]) for p in picks)
    if not count:
        raise HTTPException(400, "Nothing selected")
    if count > INLINE_TRASH_MAX:
        return {"job_id": jobs.enqueue("trash_duplicates", {"groups": picks, "by": user.username}, dedupe=False,
                                       by_owner=True),
                "queued": count}
    from .. import locks

    # 0.45: a main-lane job moving files (a tidy-up) holds FILES_LOCK: the few files go to the job too, which runs
    # right after it, instead of being moved between that job's move and its commit
    if not locks.FILES_LOCK.acquire(blocking=False):
        return {"job_id": jobs.enqueue("trash_duplicates", {"groups": picks, "by": user.username}, dedupe=False,
                                       by_owner=True),
                "queued": count}
    try:
        with audit.actor(user.username):
            return trash_selected(db, picks)
    finally:
        locks.FILES_LOCK.release()


class KeepBestPreviewIn(BaseModel):
    group_ids: IdList  # the groups the page shows (its filters applied)


@router.post("/duplicates/keep-best/preview")
def keep_best_preview(body: KeepBestPreviewIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.51: "Keep the best, trash the rest" over the shown groups, as a preview (nothing moves): per group
    the copy that stays (the best version, ``duplicates.ranked_members``), the protected ones that stay with them
    (``protected_reason``, as the single group's default pick) and the ones that would go to the trash."""
    from ..services.duplicates import keep_best_plans

    plans = keep_best_plans(db, body.group_ids)
    return {"groups": plans, "files": sum(len(p["trash"]) for p in plans), "size": sum(p["size"] for p in plans),
            "with_work": sum(1 for p in plans if p["trash"])}


class KeepBestIn(BaseModel):
    # [{group_id, comic_ids}]: the copies the preview showed going, for the groups the user left ticked
    groups: Annotated[list[dict], Field(max_length=MAX_IDS)]


@router.post("/duplicates/keep-best")
def keep_best(body: KeepBestIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.51: the user's yes on the preview. Checked against the plan as it is now (``duplicates.keep_best_picks``:
    only copies both send to the trash), then ONE ``trash_duplicates`` job (fast lane, progress in the jobs dock),
    which checks every file once more like "Delete selected" and moves it to the trash (restorable)."""
    from ..services.duplicates import keep_best_picks

    picks, dropped = keep_best_picks(db, body.groups)
    db.commit()  # reads only
    count = sum(len(p["comic_ids"]) for p in picks)
    if not count:
        raise HTTPException(409 if dropped else 400,
                            "Nothing to move: the groups changed since the preview" if dropped else "Nothing selected")
    job_id = jobs.enqueue("trash_duplicates", {"groups": picks, "by": user.username, "action": "keep best"},
                          dedupe=False, by_owner=True)
    log.info("Duplicates: keep the best in %d group(s), %d file(s) to the trash (job %s, by %s; %d dropped)",
             len(picks), count, job_id, user.username, len(dropped))
    return {"job_id": job_id, "queued": count, "groups": len(picks), "dropped": dropped}


@router.post("/duplicates/scan")
def scan_duplicates(user: User = Depends(require_admin)):
    return {"job_id": jobs.enqueue("duplicates", by_owner=True)}


# --- ComicVine search ------------------------------------------------------------------

def _cv(db: Session) -> ComicVine:
    """The match dialog's search, people and issue list: the user's own action (manual, 0.46)."""
    try:
        return ComicVine(get_setting(db, "comicvine_api_key"), manual=True)
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))


@router.get("/comicvine/search")
def cv_search(q: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    cv = _cv(db)
    try:
        results = cv.search_volumes(q.strip(), 30)
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))
    return [
        {
            "id": v.get("id"), "name": v.get("name"), "start_year": v.get("start_year"),
            "publisher": (v.get("publisher") or {}).get("name"), "count_of_issues": v.get("count_of_issues"),
            "deck": v.get("deck"), "image": (v.get("image") or {}).get("thumb_url"),
            "image_large": (v.get("image") or {}).get("super_url"),
            "image_full": (v.get("image") or {}).get("original_url"),
            "url": v.get("site_detail_url"),
        }
        for v in results
    ]


@router.get("/comicvine/volumes/{volume_id}/people")
def cv_volume_people(volume_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Who worked on a ComicVine volume most often (shown while matching, to tell same-name series apart)."""
    cv = _cv(db)
    try:
        volume = cv.volume(volume_id)
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))
    people = sorted(volume.get("people") or [], key=lambda p: -int(p.get("count") or 0))
    return {"people": [p.get("name") for p in people[:4] if p.get("name")]}


@router.get("/comicvine/volumes/{volume_id}/issues")
def cv_issues(volume_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    cv = _cv(db)
    try:
        issues = cv.volume_issues(volume_id)
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))

    def sort_key(i):
        try:
            return (0, float(i.get("issue_number") or 0))
        except ValueError:
            return (1, 0.0)

    return [
        {
            "id": i.get("id"), "issue_number": i.get("issue_number"), "name": i.get("name"),
            "cover_date": i.get("cover_date"), "image": (i.get("image") or {}).get("thumb_url"),
            "image_large": (i.get("image") or {}).get("super_url"),
            "image_full": (i.get("image") or {}).get("original_url"),
        }
        for i in sorted(issues, key=sort_key)
    ]


# --- Jobs ------------------------------------------------------------------------------

def _job_dict(job: Job, stats: dict | None = None) -> dict:
    live = jobs.live_state(job.id) or {}
    failed = json.loads(job.result_json or "{}").get("failed", [])
    timing: dict = {}
    if stats is not None and job.status in ("queued", "running"):  # 0.39: elapsed is the client's, from started_at
        from ..services import job_eta
        from ..models import utcnow

        try:
            params = json.loads(job.params_json or "{}")
        except ValueError:
            params = {}
        timing = job_eta.estimate(
            job_type=job.type, status=job.status, progress=live.get("progress", job.progress) or 0,
            total=live.get("total", job.total) or 0, samples=job_eta.samples_of(job.id), stats=stats,
            elapsed=job_eta.seconds_since(job.started_at, utcnow()), items=job_eta.items_of(params))
        timing["lane"] = jobs.lane_of(job.type)
    return {
        "failed_items": len(failed),
        "failed_examples": failed[:5],
        "retry_of": job.retry_of,
        "attempt": job.attempt or 1,
        "retryable": job.status in ("failed", "interrupted") or (job.status in ("done", "stopped") and bool(failed)),
        "id": job.id,
        "type": job.type,
        "label": jobs.JOB_LABELS.get(job.type, job.type),
        "status": job.status,
        "progress": live.get("progress", job.progress),
        "total": live.get("total", job.total),
        "message": live.get("message") or job.message,
        "created_at": job.created_at.isoformat() + "Z",
        "started_at": job.started_at.isoformat() + "Z" if job.started_at else None,
        "finished_at": job.finished_at.isoformat() + "Z" if job.finished_at else None,
        # 0.39: the server's clock (the dock's timers are right on a phone with a wrong clock) and the estimates
        "server_now": utcnow_iso(),
        # 0.51: queued background work the user's pause holds ("paused" in the jobs dock)
        "held": job.status == "queued" and jobs.is_held(job.id),
        # 0.90: "Stop" in the jobs dock (media-lane jobs: subtitles, video thumbnails), and whether it was asked
        "stoppable": job.status in ("queued", "running") and job.type in jobs.STOPPABLE,
        "stop_requested": jobs.stop_pending(job.id),
        **timing,
    }


def utcnow_iso() -> str:
    from ..models import utcnow

    return utcnow().isoformat() + "Z"


def _with_timing(rows: list[Job], db: Session) -> list[dict]:
    """Job dicts with estimates (``services/job_eta.py``; the history is cached, no query per poll) and, for queued
    jobs, when they start: what is left of the jobs ahead on the same lane."""
    from ..services import job_eta

    stats = job_eta.history(db)
    out = [_job_dict(j, stats) for j in rows]
    lanes: dict[str, list[dict]] = {}
    for d in sorted((d for d in out if d["status"] in ("queued", "running")),
                    key=lambda d: (d["status"] != "running", d["id"])):
        lanes.setdefault(d.get("lane", "main"), []).append(d)
    for members in lanes.values():
        for d, start in zip(members, job_eta.starts_in(members)):
            d["starts_in_s"] = start
    return out


def _for(user: User, job: dict, row: Job | None = None) -> dict:
    """0.46: what another user sees of a job (the jobs dock on every page, the plans page): type, label,
    status, progress and timing. Messages and failed items name the user's files and folders: admins only; so is
    a retry (``retryable`` false). A job the user started for themselves (``row``) keeps its message, without the
    folders of the server (services/own_jobs.py)."""
    from ..services import own_jobs

    if user is None or user.is_admin:  # None: called from the app itself
        return job
    own = row is not None and own_jobs.is_own(row, user)
    message = own_jobs.shown_message(row.status, job["message"]) if own else None
    return job | {"message": message, "failed_examples": [], "failed_items": 0, "retryable": False}


@router.get("/jobs")
def list_jobs(limit: Annotated[int, Query(ge=1, le=500)] = 40, db: Session = Depends(get_db),
              user: User = Depends(require_admin)):
    """Admin -> Jobs (0.46: admins only; other users get the active ones through ``/jobs/active``)."""
    rows = list(db.scalars(select(Job).order_by(Job.id.desc()).limit(min(limit, 200))))
    return _with_timing(rows, db)


@router.get("/jobs/active")
def active_jobs(type: Annotated[list[str] | None, Query(max_length=20)] = None, db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    """Every running and waiting job, or (without estimates) those of these types."""
    query = select(Job).where(Job.status.in_(["queued", "running"])).order_by(Job.id)
    if type:
        return [_for(user, _job_dict(j), j) for j in db.scalars(query.where(Job.type.in_(type)))]
    rows = list(db.scalars(query))
    return [_for(user, j, row) for j, row in zip(_with_timing(rows, db), rows)]


DOCK_WAITING = 5  # the next waiting jobs the dock names; the others are a number
DOCK_FINISHED = 4  # the newest ended jobs, with what they said
DOCK_ENDED = 500
# a job's end is written a moment after its time: an answer also names those that ended this long before the last one
DOCK_OVERLAP_S = 30


@router.get("/jobs/dock")
def dock_jobs(since: Annotated[int, Query(ge=0, le=4_102_444_800_000)] = 0, db: Session = Depends(get_db),
              user: User = Depends(current_user)):
    """What the jobs dock asks every 2 s on every open page while something runs, the same small answer however long the
    queue is: the running jobs, the next waiting ones and how many wait, and what ended ``since`` (``now`` of the answer
    before, milliseconds): [id, type] of each, for the pages to refresh, and the newest of them to show."""
    now = utcnow()
    active = select(Job).order_by(Job.id)
    running = list(db.scalars(active.where(Job.status == "running")))
    waiting = list(db.scalars(active.where(Job.status == "queued").limit(DOCK_WAITING)))
    named = running + waiting
    shown = [_for(user, j, row) for j, row in zip(_with_timing(named, db), named)]
    ended, finished = [], []
    if since:
        cut = datetime.fromtimestamp(since / 1000, timezone.utc).replace(tzinfo=None) - timedelta(seconds=DOCK_OVERLAP_S)
        newest = select(Job).where(Job.finished_at >= cut).order_by(Job.finished_at.desc(), Job.id.desc())
        ended = [[i, t] for i, t in db.execute(newest.with_only_columns(Job.id, Job.type).limit(DOCK_ENDED))]
        finished = [get_job(j.id, db, user) for j in db.scalars(newest.limit(DOCK_FINISHED))]
    return {"now": int(now.replace(tzinfo=timezone.utc).timestamp() * 1000),
            "running": shown[:len(running)], "waiting": shown[len(running):],
            "waiting_count": db.scalar(select(func.count(Job.id)).where(Job.status == "queued")) or 0,
            "ended": ended, "finished": finished}


# --- 0.51: "Pause background work" (services/background_pause.py; declared before /jobs/{job_id}) -------------

class PauseIn(BaseModel):
    minutes: Annotated[int, Field(ge=1, le=24 * 60)] = 60
    extend: bool = False  # add the minutes to a running pause ("+1 h") instead of starting from now


@router.get("/jobs/pause")
def pause_status(user: User = Depends(current_user)):
    """Whether background work is paused and how long for (memory; read by the jobs dock)."""
    from ..services import background_pause

    return background_pause.status()


@router.post("/jobs/pause")
def pause_background(body: PauseIn, user: User = Depends(require_admin)):
    """Holds background work (tier-3 main-lane jobs, the automatic AI jobs) for ``minutes``; the user's own jobs
    and the fast lane keep running. A running background job steps aside at its next item, nothing is lost."""
    from ..services import background_pause

    background_pause.pause(body.minutes, extend=body.extend)
    out = background_pause.status()
    log.info("Background work paused by %s for %d min%s (until %s)", user.username, body.minutes,
             " more" if body.extend else "", out["until"])
    return out


@router.post("/jobs/resume")
def resume_background(user: User = Depends(require_admin)):
    """Ends the pause now: the held jobs go back on their lanes, oldest first."""
    from ..services import background_pause

    background_pause.resume()
    released = jobs.release_held(force=True)
    log.info("Background work resumed by %s (%d held job(s))", user.username, released)
    return background_pause.status() | {"released": released}


@router.get("/jobs/{job_id}")
def get_job(job_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    out = _for(user, _job_dict(job), job)
    if job.type == "article_fetch" and out["message"]:  # the article it saved, for whoever may read what it did
        out["article_id"] = json.loads(job.result_json or "{}").get("article_id")
    return out


@router.get("/jobs/{job_id}/retry-check")
def retry_check(job_id: PathId, only_failed: bool = False, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    from ..services.retry import preflight

    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return preflight(db, job, only_failed)


class RetryIn(BaseModel):
    only_failed: bool = False


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: PathId, body: RetryIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Re-checks the preconditions right now and queues a new attempt with what still qualifies."""
    from ..services.retry import preflight

    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    check = preflight(db, job, body.only_failed)
    if not check["retryable"]:
        raise HTTPException(409, "; ".join(check["warnings"]) or "This job cannot be retried")
    new_id = jobs.enqueue(job.type, check["params"], dedupe=False, retry_of=job.id, attempt=(job.attempt or 1) + 1,
                          by_owner=True)
    return {"job_id": new_id, "skipped": check["skipped"]}


class JobIn(BaseModel):
    type: str
    params: dict = {}


ALLOWED_MANUAL_JOBS = {"scan", "metadata", "collected", "duplicates", "dump_analyze", "backup", "db_cleanup",
                       "write_comicinfo", "detect_language", "tag_suggestions",
                       "dump_repropose"}  # "Refresh Dump proposals" (services/dump_repropose.py)


@router.post("/jobs")
def start_job(body: JobIn, user: User = Depends(require_admin)):
    if body.type not in ALLOWED_MANUAL_JOBS:
        raise HTTPException(400, "This job cannot be started manually")
    params = {k: v for k, v in body.params.items() if k in ("library_id", "force", "comic_ids")}
    if body.type == "metadata":
        from ..services.comicvine import AUTO_OFF_MESSAGE, automatic_allowed

        if not automatic_allowed():  # 0.46: the ComicVine job is automatic work; the match dialog still asks
            raise HTTPException(400, AUTO_OFF_MESSAGE)
    if body.type == "metadata" and not params.get("comic_ids"):
        params["include_errors"] = True  # "Fetch metadata" also retries comics an earlier failure left as "error"
    return {"job_id": jobs.enqueue(body.type, params, by_owner=True)}
