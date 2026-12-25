"""0.53: existing books get a type from the admin's list and tags in the install language (services/book_types.py,
services/book_tags.py).

New books get both from their AI fill (``ai.suggest`` for books, ``jobs._ai_fill``); the books filed before 0.53, and
books the fill left unsure, get one short question each from the job ``book_classify`` (AI lane, tier 3 when the
scheduler queues it, AUTO_RESUME): what the database knows about the book (title, authors, series, year, publisher,
language, description, tags, file name; no file read, no cover, no web search) -> ``{"book_type": one of the list or
null, "tags": [...]}``. Written only into an empty, unlocked type and as AI tags (``book_types.add_ai_tags``); each
book is asked once (``Comic.book_classified``), also when the answer gives nothing. A book that needs nothing (a type
already, no room for tags) is marked without a question.

The scheduler queues it (``queue_if_due``, at most every ``EVERY``) while the automatic AI fill is on
(``ai_fill.ai_available``) and books wait; it is in ``jobs.BACKGROUND_AI_JOBS`` ("Pause background work" holds it,
checked between books), steps aside (0.52 AI lane, ``jobs.yield_point``) for the user's AI requests waiting on the lane, and
its calls carry its job type in the AI usage and cost list. The admin's "Ask the AI now" (Admin -> Libraries -> Book
types) queues it as a user job (tier 2); "again" first takes the mark off the books still without a type.
"""

import logging
import time

from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import Comic, Job, Library
from .book_types import ORDER_RULE

log = logging.getLogger(__name__)

JOB = "book_classify"
AT = "_book_classify_at"  # setting: epoch seconds the scheduler last queued it
EVERY = 3600

def schema() -> dict:
    """The answer's schema: the tags' description in the install language (services/book_tags.py)."""
    import copy

    from .book_tags import schema_description

    out = copy.deepcopy(SCHEMA)
    out["properties"]["tags"]["description"] = schema_description(proper_names=True)
    return out


def system() -> str:
    """The question's instructions: the tags sentence in the install language (services/book_tags.py)."""
    from .book_tags import classify_rule

    return SYSTEM_HEAD + classify_rule() + SYSTEM_TAIL


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["book_type", "tags", "confidence"],
    "properties": {
        "book_type": {"anyOf": [{"type": "string"}, {"type": "null"}],
                      "description": "Exactly one name of book_types, or null when none fits"},
        "tags": {"type": "array", "items": {"type": "string"},
                 "description": "At most 5 tags: genre and subjects; proper names unchanged"},
        "confidence": {"type": "number", "description": "0..1"},
    },
}

SYSTEM_HEAD = (
    "You catalogue the books of a private library. From what is known about one book, choose its type and a few "
    "tags. 'book_type': exactly one name from the list book_types, written as there, the one that fits the book "
    "best; null when none of them fits (never another name). " + ORDER_RULE + " "
)
SYSTEM_TAIL = (
    "no tags for the format or the language of the file. "
    "When you do not know the book, base the choice on its title, description and authors, or leave it out. "
    "Answer with JSON matching the schema."
)


def candidates_query():
    from .book_types import books_query

    libs = select(Library.id).where(Library.enabled.is_(True))
    return books_query().where(Comic.book_classified.is_(False), Comic.missing.is_(False), Comic.error.is_(None),
                               Comic.library_id.in_(libs), Comic.meta_status != "ai_wait").order_by(Comic.id)


def waiting_count(db: Session) -> int:
    from .book_types import books_in

    waiting = books_in(db, candidates_query()).with_only_columns(Comic.id)
    return db.scalar(select(func.count()).select_from(waiting.subquery())) or 0


def _something_to_ask(db: Session) -> bool:
    from .ai_failures import resting_ids

    return db.scalar(candidates_query().with_only_columns(Comic.id).where(Comic.id.not_in(resting_ids(JOB)))
                     .limit(1)) is not None


def active(db: Session) -> str | None:
    return db.scalar(select(Job.status).where(Job.type == JOB, Job.status.in_(("queued", "running")))
                     .order_by(Job.id.desc()).limit(1))


def status(db: Session) -> dict:
    from .ai_fill import ai_available

    return {"waiting": waiting_count(db), "job": active(db), "ai": ai_available(db)}


def queue_if_due(now: float | None = None) -> int | None:
    """The scheduler's check (database only): the automatic AI fill is on, books wait, no run is queued or running,
    and the last one was queued more than EVERY ago."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import get_setting, set_setting
    from .ai_fill import ai_available

    now = time.time() if now is None else now
    with session_scope() as db:
        try:
            last = float(get_setting(db, AT) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if now - last < EVERY or not ai_available(db) or active(db) or not _something_to_ask(db):
            return None
        set_setting(db, AT, now)
    return jobs.enqueue(JOB)


def queue(db: Session, *, again: bool = False) -> int:
    """The admin's "Ask the AI now": tier 2. ``again``: books still without a type are asked once more."""
    from .. import jobs
    from .book_types import books_query

    if again:
        ids = books_query().where(Comic.book_type.is_(None)).with_only_columns(Comic.id)
        db.execute(update(Comic).where(Comic.id.in_(ids)).values(book_classified=False))
        db.commit()
    return jobs.enqueue(JOB, by_owner=True)



def ask(settings: dict, comic: Comic, types: list[str], in_use: list[str]) -> dict:
    from .book_types import describe

    return ask_book(settings, describe(comic), types, in_use)


def ask_book(settings: dict, book: dict, types: list[str], in_use: list[str]) -> dict:
    """The question itself, for a book described by ``book_types.describe`` (or a Dump file's description:
    services/dump_book_types.py)."""
    import json

    from .ai import _ask

    from .book_tags import starter_tags

    prompt = ("Choose the type and the tags of this book.\n\n"
              + json.dumps({"book": book, "book_types": types, "tags_in_use": in_use, "starter_tags": starter_tags()},
                           ensure_ascii=False, indent=1))
    return _ask(settings, prompt, None, system(), schema())


def run(db: Session, ctx, params: dict | None = None) -> str:
    from .. import jobs
    from . import ai_failures, ai_usage, book_types
    from .ai import AIError, ProviderChain, ProviderUnavailable
    from .ai_fill import TURNED_OFF, providers_for, turned_off
    from .library import save_sidecar
    from .tag_merge import aliases
    from .tags import ignored_keys

    providers = providers_for(db)
    if not providers:
        return "No AI configured or switched on (Admin -> Metadata and AI)"
    chain = ProviderChain(providers)
    types = book_types.type_list(db)
    in_use = book_types.tags_in_use(db)
    vocab = book_types.vocabulary(db)
    # 0.53 on the 0.52 AI lane: a run that stepped aside (yield_point) goes on with the books it had left
    ids = jobs.rest_only(params or {}, list(db.scalars(candidates_query().with_only_columns(Comic.id))))
    ids = ai_failures.ready(db, JOB, ids, ctx)  # refused twice: left alone for a month
    tries = ai_failures.Tries(db, JOB, chain)
    off = turned_off(db, ctx)
    db.commit()
    ctx.update(total=len(ids), progress=0)
    typed = tagged = nothing = asked = failed = 0

    def summary() -> str:
        n = jobs.tally(ctx, asked=asked, typed=typed, tagged=tagged, nothing=nothing, failed=failed, items=len(ids))
        return (f"Book types and tags: {n['asked']} books asked, {n['typed']} got a type, {n['tagged']} got tags"
                + (f", {n['nothing']} needed nothing" if n["nothing"] else "")
                + (f", {n['failed']} failed" if n["failed"] else "")
                + f" (of {n['items']})" + chain.summary())

    def mark(cid: int) -> None:
        def write() -> None:
            row = db.get(Comic, cid)
            if row is not None:
                row.book_classified = True
                db.flush()

        jobs.write_retrying(db, write)

    for i, cid in enumerate(ids):
        if jobs.held_by_pause(ctx):  # the user paused background work: the rest after the pause
            db.commit()
            jobs.enqueue(JOB)
            return f"{jobs.PAUSED_BACKGROUND}. {summary()}"
        if off():
            return f"{TURNED_OFF}. {summary()}"
        # 0.52 AI lane: a background run (tier 3) steps aside for the user's AI request waiting on the lane and comes
        # back with the books left; the admin's own "Ask the AI now" (tier 2) never does
        jobs.yield_point(ctx, ids[i:], db, done={"typed": typed, "tagged": tagged, "asked": asked,
                                                 "nothing": nothing, "failed": failed, "items": i})
        comic = db.get(Comic, cid)
        if comic is None or comic.book_classified or comic.trashed or comic.missing:
            continue
        ctx.update(progress=i, message=comic.file_name)
        want_type, want_tags = book_types.wants(comic, types)
        if not want_type and not want_tags:
            mark(cid)
            nothing += 1
            continue
        ai_usage.tag(comic_id=cid)
        chain.end_detour()  # a content filter's detour was for the book before only
        db.commit()
        data = None
        while True:
            settings = chain.settings
            try:
                data = ask(settings, comic, types if want_type else [], in_use)
                chain.ok()
                break
            except AIError as exc:
                db.rollback()
                comic = db.get(Comic, cid)
                if isinstance(exc, ProviderUnavailable) and not chain.detouring \
                        and not chain.has_fallback():
                    chain.failed(exc)
                    return f"Stopped: {chain.label()} is unavailable ({exc}). {summary()}"
                action = chain.failed(exc)
                if action == "retry":
                    continue
                ctx.fail_item(cid, chain.item_error(exc))
                tries.failed(db, cid, exc)
                chain.end_detour()
                failed += 1
                if action == "stop":
                    return f"{chain.stop_message(exc)}. {summary()}"
                break
        if data is None or comic is None:
            continue
        asked += 1
        outcome: dict = {}

        def write(comic=comic, data=data, outcome=outcome) -> None:
            outcome.clear()
            if not jobs._fresh(db, comic) or comic.book_classified or comic.trashed:
                return
            try:
                confidence = float(data.get("confidence") or 0)
            except (TypeError, ValueError):
                confidence = 0.0
            if confidence >= 0.4:
                outcome["type"] = book_types.apply_ai_type(comic, data.get("book_type"), types)
                outcome["tags"] = book_types.add_ai_tags(db, comic, data.get("tags"), vocab=vocab,
                                                         ignored=ignored_keys(db), table=aliases(db, book_types.GENRE))
            comic.book_classified = True
            db.flush()
            if outcome.get("type") or outcome.get("tags"):
                save_sidecar(db, comic)

        try:
            jobs.write_retrying(db, write)
        except OperationalError as exc:
            db.rollback()
            log.warning("Book types: the answer for %s not saved: %s", cid, exc)
            ctx.fail_item(cid, str(exc))
            failed += 1
            continue
        tries.answered(db, cid)
        typed += bool(outcome.get("type"))
        tagged += bool(outcome.get("tags"))
    ctx.update(progress=len(ids))
    return summary()
