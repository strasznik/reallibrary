"""The books waiting in the Dump can have their type checked once more and updated: the
user-started job ``dump_book_types`` asks the AI for the book type of every book waiting in the Dump.

* What it asks about: Dump files on their way to Books (a Books target library, or format Book and no Artbooks
  target: the files whose card shows "Book type", ``dumpBookType.showsBookType``), still waiting in the Dump.
* One question per book: the files of one Dump folder with the same name and another type ("Title.epub",
  "Title.pdf", "Title.zip") are one book, as in the Books library (``book_files``); an attachment-type file whose name
  starts with a book's name ("Title - maps.zip") goes with that book. The question is ``book_classify``'s
  (``ask_book``: its SYSTEM with ``book_types.ORDER_RULE``) about the book's best file, described like a library book
  (``book_types.describe``) plus what the Dump card proposes (title, author(s), series, year, publisher).
* The answer is the AI's proposal on every file of the book (``organizer.BOOK_TYPE_AI``: the card shows the "AI"
  hint, the accept applies it as today, ``organizer._apply_book_type``). Never over the user's pick ("book_type" in
  ``edited_json``: a book with such a file is not asked at all), never over a type the card took from the library
  book it joins (set without either marker). An earlier AI type is asked again and replaced: that is the "check
  again". No answer, ``null``, a name not on the list or an unsure one (confidence under ``MIN_CONFIDENCE``) changes
  nothing (an untyped file stays untyped, an earlier AI type stays).
* A user-started job: tier 2 on the AI lane (``jobs.OWNER_AI_TYPES``), steps aside for the user's other AI requests
  (``coverage_recalc.owner_ai_waiting``: queued again behind them). Resumable: every file is stamped when its book was
  answered (``OrganizeItem.book_type_asked_at``) and a run skips files stamped since it was queued (``since`` in its
  params), so a restart (``jobs.AUTO_RESUME``) or a step aside goes on where it was; a new run asks every book again.
"""

import json
import logging
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import FMT_ATTACHMENT, FMT_BOOK, KIND_ARTBOOK, KIND_BOOK, Comic, Job, Library, OrganizeItem, utcnow

log = logging.getLogger(__name__)

JOB = "dump_book_types"
SINCE = "since"
MIN_CONFIDENCE = 0.4  # book_classify's own threshold
WAITING = ("proposed", "error", "new")  # organizer: the statuses of a file still in the Dump
YIELDED = "Stepped aside for the owner's AI request; continues right after it"


def _since(params: dict) -> datetime:
    try:
        return datetime.fromisoformat(str(params.get(SINCE)))
    except (TypeError, ValueError):
        return datetime(1970, 1, 1)


def _goes_to_books(item: OrganizeItem, libraries: dict[int, Library]) -> bool:
    library = libraries.get(item.library_id) if item.library_id else None
    if library is not None and library.kind == KIND_BOOK:
        return True
    return item.format == FMT_BOOK and (library is None or library.kind != KIND_ARTBOOK)


def _is_attachment(item: OrganizeItem, comic: Comic) -> bool:
    from .book_files import is_attachment_type

    return item.format == FMT_ATTACHMENT or comic.format == FMT_ATTACHMENT or is_attachment_type(comic.file_name)


def candidates(db: Session) -> list[OrganizeItem]:
    dumps = select(Library.id).where(Library.is_dump.is_(True))
    rows = db.scalars(select(OrganizeItem).join(Comic, Comic.id == OrganizeItem.comic_id)
                      .where(OrganizeItem.status.in_(WAITING), Comic.library_id.in_(dumps),
                             Comic.trashed.is_(False), Comic.missing.is_(False)).order_by(OrganizeItem.id))
    libraries = {lib.id: lib for lib in db.scalars(select(Library))}
    return [it for it in rows if _goes_to_books(it, libraries)]


def groups(items: list[OrganizeItem]) -> list[list[OrganizeItem]]:
    """The Dump's books: files of one folder with the same name (case ignored) are one book; an attachment-type file
    whose name goes with a book of its folder (``book_files.attachment_key``) joins that book. Groups without a book
    file (an attachment alone) are left out. In the order of their first file."""
    from .book_files import _key, _rank, match_key

    by_key: dict[tuple[str, str], list[OrganizeItem]] = {}
    for it in items:
        by_key.setdefault((str(Path(it.comic.path).parent), _key(it.comic.file_name)), []).append(it)
    books = {k: v for k, v in by_key.items() if any(not _is_attachment(m, m.comic) for m in v)}
    for key, members in by_key.items():
        if key in books:
            continue
        folder, name = key
        # the Books rule (book_files.attachment_key): "Title - maps" goes with "Title", and "X" with the
        # one book "X-ebookpoint"
        found = match_key(name, [k[1] for k in books if k[0] == folder])
        if found is not None:
            books[(folder, found)].extend(members)
    out = [sorted(v, key=lambda m: (_is_attachment(m, m.comic), _rank(m.comic), m.id)) for v in books.values()]
    return sorted(out, key=lambda v: min(m.id for m in v))


def pending(db: Session, since: datetime) -> list[list[OrganizeItem]]:
    """The books with a file not asked about since ``since``."""
    return [g for g in groups(candidates(db))
            if any(m.book_type_asked_at is None or m.book_type_asked_at < since for m in g)]


def _edited(item: OrganizeItem) -> set[str]:
    try:
        return set(json.loads(item.edited_json or "[]"))
    except ValueError:
        return set()


def owners(item: OrganizeItem) -> bool:
    return "book_type" in _edited(item)


def refreshable(item: OrganizeItem) -> bool:
    """The AI may (re)write this file's type: none yet, or the AI's own (not the user's, not the library book's)."""
    from .organizer import BOOK_TYPE_AI

    edited = _edited(item)
    return "book_type" not in edited and (not item.book_type or BOOK_TYPE_AI in edited)


def describe(item: OrganizeItem) -> dict:
    """``book_types.describe`` of the file, with what the Dump card proposes over the file's own values."""
    from .book_types import describe as describe_book
    from .organizer import UNKNOWN_PUBLISHER

    out = describe_book(item.comic)
    if item.title:
        out["title"] = item.title
    if item.author:
        from .book_authors import split_names

        out["authors"] = split_names(item.author)[:4]
    if item.series and item.series != out.get("title"):
        out["series"] = item.series
    if item.number:
        out["number"] = item.number
    if item.year:
        out["year"] = item.year
    if item.publisher and item.publisher != UNKNOWN_PUBLISHER:
        out["publisher"] = item.publisher
    return out


def active(db: Session) -> str | None:
    return db.scalar(select(Job.status).where(Job.type == JOB, Job.status.in_(("queued", "running")))
                     .order_by(Job.id.desc()).limit(1))


def status(db: Session) -> dict:
    return {"job": active(db)}


def queue(db: Session) -> int:
    """The admin's "Check the types of Dump books": a run already queued or running is the one; else a new run that
    asks every Dump book (files asked before it started are asked again)."""
    from .. import jobs

    running = db.scalar(select(Job.id).where(Job.type == JOB, Job.status.in_(("queued", "running")))
                        .order_by(Job.id.desc()).limit(1))
    if running is not None:
        return running
    return jobs.enqueue(JOB, {SINCE: utcnow().isoformat()}, by_owner=True)


def run(db: Session, ctx, params: dict | None = None) -> str:
    from .. import jobs, locks
    from . import ai_usage, book_classify, book_types
    from .ai import AIError, ProviderChain, ProviderUnavailable
    from .ai_fill import providers_for
    from .coverage_recalc import owner_ai_waiting
    from .organizer import BOOK_TYPE_AI

    params = params or {}
    since = _since(params)
    providers = providers_for(db)
    if not providers:
        return "No AI configured or switched on (Admin -> Metadata and AI)"
    types = book_types.type_list(db)
    if not types:
        return "No book types yet (Admin -> Libraries -> Book types)"
    chain = ProviderChain(providers)
    todo = [[m.id for m in g] for g in pending(db, since)]
    db.commit()
    ctx.update(total=len(todo), progress=0)
    asked = typed = changed = nothing = owner = kept = failed = 0

    def counts() -> dict:
        return jobs.tally(ctx, asked=asked, typed=typed, changed=changed, nothing=nothing, owner=owner, kept=kept,
                          failed=failed)

    def summary() -> str:
        c = counts()
        return (f"Dump book types: {c['asked']} books asked, {c['typed']} got a type from the AI"
                + (f" ({c['changed']} replaced an earlier AI type)" if c["changed"] else "")
                + (f", {c['nothing']} without a fitting type" if c["nothing"] else "")
                + (f", {c['owner']} typed by the owner (not asked)" if c["owner"] else "")
                + (f", {c['kept']} with the library book's type (not asked)" if c["kept"] else "")
                + (f", {c['failed']} failed" if c["failed"] else "") + chain.summary())

    def stamp(ids: list[int], answer: str | None = None) -> tuple[int, int]:
        """Marks the book's files asked; ``answer``: the AI's type on every file it may write. (set, changed)."""
        result = [0, 0]

        def write() -> None:
            result[0] = result[1] = 0
            now = utcnow()
            rows = [item for item in (db.get(OrganizeItem, iid) for iid in ids)
                    if item is not None and jobs._fresh(db, item) and item.status in WAITING]
            # the user picked this book's type while the AI answered: that pick decides, the answer is dropped
            mine = answer if not any(owners(item) for item in rows) else None
            for item in rows:
                if mine and refreshable(item):
                    result[1] += bool(item.book_type) and item.book_type != mine  # an earlier AI type
                    item.book_type = mine
                    item.edited_json = json.dumps(sorted(_edited(item) | {BOOK_TYPE_AI}))
                    result[0] += 1
                item.book_type_asked_at = now
            db.flush()

        db.commit()  # never wait for the lock with a write open
        with locks.background_hold():
            jobs.write_retrying(db, write)
            db.commit()
        return result[0], result[1]

    for i, ids in enumerate(todo):
        if owner_ai_waiting(db):  # the user's other AI request goes first; this run follows it
            jobs.enqueue(JOB, {SINCE: params.get(SINCE) or since.isoformat(), jobs.DONE_BEFORE: counts()},
                         by_owner=True, dedupe=False)
            return f"{YIELDED}. {summary()}"
        # an application stop: back to the queue (the stamps tell the next run what is done)
        jobs.yield_point(ctx, [x[0] for x in todo[i:]], db,
                         done={"asked": asked, "typed": typed, "changed": changed, "nothing": nothing,
                               "owner": owner, "kept": kept, "failed": failed})
        members = [m for m in (db.get(OrganizeItem, iid) for iid in ids) if m is not None and jobs._fresh(db, m)]
        members = [m for m in members if m.status in WAITING]
        if not members:
            continue
        ctx.update(progress=i, message=members[0].comic.file_name)
        if any(owners(m) for m in members):  # the user decided this book's type: never asked
            stamp(ids)
            owner += 1
            continue
        if not any(refreshable(m) for m in members):  # every file shows the library book's type
            stamp(ids)
            kept += 1
            continue
        book = describe(members[0])
        first_id = members[0].comic_id
        ai_usage.tag(comic_id=first_id)
        chain.end_detour()
        db.commit()  # nothing of this session stays open while the AI answers
        data = None
        while True:
            try:
                data = book_classify.ask_book(chain.settings, book, types, [])
                chain.ok()
                break
            except AIError as exc:
                if isinstance(exc, ProviderUnavailable) and not chain.detouring \
                        and not chain.has_fallback():
                    chain.failed(exc)
                    return f"Stopped: {chain.label()} is unavailable ({exc}). {summary()}"
                action = chain.failed(exc)
                if action == "retry":
                    continue
                ctx.fail_item(first_id, chain.item_error(exc))
                chain.end_detour()
                failed += 1
                if action == "stop":
                    return f"{chain.stop_message(exc)}. {summary()}"
                break
        if data is None:
            continue
        asked += 1
        try:
            confidence = float(data.get("confidence") or 0) if isinstance(data, dict) else 0.0
        except (TypeError, ValueError):
            confidence = 0.0
        answer = book_types.pick(types, data.get("book_type")) if confidence >= MIN_CONFIDENCE else None
        try:
            done, moved = stamp(ids, answer)
        except OperationalError as exc:
            db.rollback()
            log.warning("Dump book types: the answer for %s not saved: %s", ids, exc)
            ctx.fail_item(first_id, str(exc))
            failed += 1
            continue
        if done:
            typed += 1
            changed += bool(moved)
        else:
            nothing += 1
    ctx.update(progress=len(todo))
    return summary()
