"""0.56 (books part 1): a short bio of a book author, written by the AI.

Job ``author_bio`` (AI lane). Two ways in:
* the user's click on the author page ("Write with AI": ``queue(db, [id])``, tier 2, may use the provider's web
  search like the other user-started AI questions; it writes over an AI bio, never runs for nothing);
* the background (``queue_if_due``, the scheduler at most every ``EVERY`` while the automatic AI fill is on): authors
  of books with no bio and never asked (``bio_source`` NULL), at most ``author_bios_daily`` questions a day (setting,
  0 = off), tier 3: in ``jobs.BACKGROUND_AI_JOBS`` ("Pause background work" holds it, checked between authors),
  steps aside for the user's AI requests waiting on the lane (``jobs.yield_point``), no web search (it has no share
  of the day's searches).

The question: what the database knows (name, spellings, the author's books: titles, cycles, years, languages) ->
``{"bio": text or null, "confidence"}``; a bio only with confidence >= MIN_CONFIDENCE, else the author is marked
"none" (not asked again in the background; the user's click still asks). A question refused or answered with nothing
usable: twice, then the author is left alone for a month (services/ai_failures.py). Never over the user's own text
(re-read before the write). Written in the language of the AI descriptions (setting ``auto_ai_language``).
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import Author, AuthorAlias, BookAuthor, Comic, Job, Series

log = logging.getLogger(__name__)

JOB = "author_bio"
DAILY = "author_bios_daily"
AT = "_author_bio_at"  # epoch seconds the scheduler last queued it
USED = "_author_bio_used"  # {"day": "YYYY-MM-DD", "n": background questions that day}
EVERY = 3600
MIN_CONFIDENCE = 0.6
NONE = "none"

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["bio", "confidence"],
    "properties": {
        "bio": {"anyOf": [{"type": "string"}, {"type": "null"}],
                "description": "2-4 sentences about the author, or null when you do not know this person"},
        "confidence": {"type": "number", "description": "0..1: how sure you are this is the right person"},
    },
}

SYSTEM = (
    "You write short author notes for the books of a private library. From what is known about one author (the "
    "name as the books write it and the books in the library), write 2-4 plain sentences in {language}: who the "
    "person is (nationality, what they are known for, main works or cycles), no praise, no spoilers, no markdown. "
    "Only facts you reliably know about THIS person: the books listed must fit them. When you do not know the person "
    "or two people share the name and the books do not tell which, answer null with a low confidence. "
    "Answer with JSON matching the schema."
)


def candidates_query():
    has_books = select(BookAuthor.author_id).distinct()
    return select(Author.id).where(Author.bio_source.is_(None), Author.id.in_(has_books)).order_by(Author.id)


def waiting_count(db: Session) -> int:
    from .ai_failures import resting_ids

    query = candidates_query().where(Author.id.not_in(resting_ids(JOB)))
    return db.scalar(select(func.count()).select_from(query.subquery())) or 0


def daily_cap(db: Session) -> int:
    from ..settings_store import get_setting

    try:
        return max(0, int(get_setting(db, DAILY) or 0))
    except (TypeError, ValueError):
        return 0


def used_today(db: Session) -> int:
    from ..settings_store import get_setting

    value = get_setting(db, USED)
    return int(value.get("n") or 0) if isinstance(value, dict) and value.get("day") == date.today().isoformat() else 0


def _count_one(db: Session) -> None:
    from ..settings_store import set_setting

    set_setting(db, USED, {"day": date.today().isoformat(), "n": used_today(db) + 1})


def active(db: Session) -> str | None:
    return db.scalar(select(Job.status).where(Job.type == JOB, Job.status.in_(("queued", "running")))
                     .order_by(Job.id.desc()).limit(1))


def queue(db: Session, author_ids: list[int]) -> int:
    """The user's "Write with AI" for these authors (tier 2)."""
    from .. import jobs

    return jobs.enqueue(JOB, {"author_ids": list(author_ids), "owner": True}, by_owner=True)


def queue_if_due(now: float | None = None) -> int | None:
    """The scheduler (database only): the automatic AI fill is on, the daily cap is not 0 and not used up, authors
    wait, nothing queued or running, the last run queued more than EVERY ago."""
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
        if now - last < EVERY or not ai_available(db) or used_today(db) >= daily_cap(db) or active(db) \
                or not waiting_count(db):
            return None
        set_setting(db, AT, now)
    return jobs.enqueue(JOB)


def context(db: Session, author: Author) -> dict:
    spellings = sorted(set(db.scalars(select(AuthorAlias.spelling).where(AuthorAlias.author_id == author.id))))
    books = list(db.execute(
        select(Comic.title, Comic.year, Comic.language, Comic.number, Series.name)
        .join(BookAuthor, BookAuthor.comic_id == Comic.id).join(Series, Series.id == Comic.series_id, isouter=True)
        .where(BookAuthor.author_id == author.id).order_by(Comic.year).limit(25)).all())
    return {"author": author.name, "spellings": spellings,
            "books": [{k: v for k, v in {"title": t, "year": y, "language": lang,
                                         "cycle": s if s and s != t else None, "volume": n}.items() if v}
                      for t, y, lang, n, s in books]}


def ask(settings: dict, info: dict, web: bool) -> dict:
    from .ai import _ask, _ask_web

    system = SYSTEM.format(language=settings.get("_language", "English"))
    prompt = "Write the author note.\n\n" + json.dumps(info, ensure_ascii=False, indent=1)
    if web:
        from .web_search import WebPlan

        return _ask_web(settings, prompt, None, system, SCHEMA, WebPlan(("bio",), min_confidence=MIN_CONFIDENCE))
    return _ask(settings, prompt, None, system, SCHEMA)


def run(db: Session, ctx, params: dict | None = None) -> str:
    from .. import jobs
    from . import ai_failures, ai_usage
    from .ai import AIError, ProviderChain, ProviderUnavailable
    from .ai_fill import TURNED_OFF, providers_for, turned_off

    params = params or {}
    owner = bool(params.get("owner"))
    providers = providers_for(db)
    if not providers:
        return "No AI configured or switched on (Admin -> Metadata and AI)"
    chain = ProviderChain(providers)
    if owner:
        ids = [int(i) for i in params.get("author_ids") or [] if isinstance(i, int)]
    else:
        ids = ai_failures.ready(db, JOB, jobs.rest_only(params, list(db.scalars(candidates_query()))), ctx)
    tries = ai_failures.Tries(db, JOB, chain)
    off = turned_off(db, ctx)
    db.commit()
    ctx.update(total=len(ids), progress=0)
    written = unknown = failed = 0

    def summary() -> str:
        n = jobs.tally(ctx, written=written, unknown=unknown, failed=failed, items=len(ids))  # all runs together
        return (f"Author notes: {n['written']} written, {n['unknown']} the AI did not know"
                + (f", {n['failed']} failed" if n["failed"] else "") + f" (of {n['items']})" + chain.summary())

    for i, aid in enumerate(ids):
        if not owner:
            if jobs.held_by_pause(ctx):  # the user paused background work: the rest after the pause
                db.commit()
                jobs.enqueue(JOB)
                return f"{jobs.PAUSED_BACKGROUND}. {summary()}"
            if off():
                return f"{TURNED_OFF}. {summary()}"
            jobs.yield_point(ctx, ids[i:], db, done={"written": written, "unknown": unknown, "failed": failed,
                                                         "items": i})
            if used_today(db) >= daily_cap(db):
                return f"Waiting: today's {daily_cap(db)} author notes are written; it continues tomorrow. {summary()}"
        author = db.get(Author, aid)
        if author is None or author.bio_source == "owner" or (not owner and author.bio_source):
            continue
        ctx.update(progress=i, message=author.name)
        info = context(db, author)
        ai_usage.tag()
        chain.end_detour()
        db.commit()
        data = None
        while True:
            settings = chain.settings
            try:
                data = ask(settings, info, web=owner)
                chain.ok()
                break
            except AIError as exc:
                db.rollback()
                if isinstance(exc, ProviderUnavailable) and not chain.detouring \
                        and not chain.has_fallback():
                    chain.failed(exc)
                    return f"Stopped: {chain.label()} is unavailable ({exc}). {summary()}"
                action = chain.failed(exc)
                if action == "retry":
                    continue
                ctx.fail_item(aid, chain.item_error(exc))
                if tries.failed(db, aid, exc) and not owner:
                    # a question sent counts, whatever came back
                    ai_failures.save(db, lambda: _count_one(db), "Author notes: today's count")
                chain.end_detour()
                failed += 1
                if action == "stop":
                    return f"{chain.stop_message(exc)}. {summary()}"
                break
        if data is None:
            continue
        try:
            confidence = float(data.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        text = data.get("bio") if isinstance(data.get("bio"), str) else None
        text = text.strip()[:2000] if text and text.strip() and confidence >= MIN_CONFIDENCE else None
        outcome: list[bool] = []

        def write(aid=aid, text=text, source=f"ai:{settings.get('_provider_id')}"[:32]) -> None:
            outcome.clear()
            row = db.get(Author, aid)
            if row is None or not jobs._fresh(db, row) or row.bio_source == "owner" or (not owner and row.bio_source):
                return  # the user wrote one meanwhile: never over it
            if text:
                row.bio, row.bio_source = text, source
            elif not owner or not row.bio:
                row.bio_source = NONE  # not known: not asked again in the background
            row.bio_at = datetime.now(UTC).replace(tzinfo=None)
            if not owner:
                _count_one(db)
            db.flush()
            outcome.append(bool(text))

        try:
            jobs.write_retrying(db, write)
        except OperationalError as exc:
            db.rollback()
            log.warning("Author notes: the answer for %s not saved: %s", aid, exc)
            ctx.fail_item(aid, str(exc))
            failed += 1
            continue
        tries.answered(db, aid)
        if outcome:
            written += outcome[0]
            unknown += not outcome[0]
    ctx.update(progress=len(ids))
    return summary()
