"""0.46: the comics the AI fill marked ``cv_pending`` really wait for ComicVine.

``ai_fill`` with "AI first" asks ComicVine after the AI only for what the AI left open (``ai_fill.needs_comicvine``:
the AI was unsure, or year / publisher / writer is still empty and not locked). When ComicVine could not be asked
then (a ban, a pause, its budget, a rejected key, down), the comic is marked ``cv_pending`` and the run goes on with
the AI alone. Before this pass nothing ever read the mark again.

The job ``cv_pending_fill`` (AI lane, tier 3, resumable) asks ComicVine for those comics, at most ``BATCH`` per run
and one run per ``EVERY`` seconds (the scheduler's ``queue_if_due``), only while "Use ComicVine automatically" is
on with a key, ComicVine is not paused and its key not rejected, and the AI fill can run (the AI picks the book among
ComicVine's candidates, as in ai_fill: ``ai_comicvine.match``). Per comic:

* nothing left open (``needs_comicvine`` is empty: a user filled or locked the fields meanwhile): the mark is
  cleared, no request;
* else ``ai_comicvine.match(..., overwrite=False)``: fill-only (``apply_cv`` writes empty fields, never a locked
  one), then the mark is cleared, also when nothing fits (asked once, not forever);
* ComicVine refuses (``ComicVineLimit``/ban/rejected key/down) or the budgets run out: the run stops at once and the
  comic keeps its mark for a later run; the AI refuses it twice: left alone for a month (services/ai_failures.py).
  Every request goes through ``ComicVine._get``, so the hourly and 10-minute
  budgets and the pause apply.

With the switch off, no key, a pause or no AI the job is never queued and sends nothing. Diagnostics shows the count
(``status``). ``web_recheck`` comics (marked as 0.46 came in) are the web check's (``fill_after_ban``), never this one's.
"""

import logging
import time

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, KIND_MANGA, Comic, Job, Library

log = logging.getLogger(__name__)

JOB = "cv_pending_fill"
LAST = "_cv_pending_at"  # setting: epoch seconds the job was last queued (the scheduler's spacing)
EVERY = 3600  # one small run an hour at most
BATCH = 10  # comics per run: about 40 ComicVine requests, well inside the hourly budget (default 150)
NOTHING, OFF, PAUSED, NO_AI = "nothing", "off", "paused", "no_ai"
REASONS = {
    NOTHING: "No comic waits for ComicVine",
    OFF: "ComicVine is not used automatically (Admin → Technical settings) or has no key",
    PAUSED: "ComicVine is paused or its key was rejected",
    NO_AI: "The AI fill is off or no AI provider is switched on (the AI picks the book among ComicVine's results)",
}
YIELD_TO = ("ai_fill", "dump_frame_ai", "reading_plan", "reading_plan_recalc", "tag_cleanup", "coverage_recalc_ai",
            "fill_after_ban")
YIELDED = "Paused for another AI job; continues after it"


def waiting_query():
    libs = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True),
                                    Library.kind.in_((KIND_COMIC, KIND_MANGA)))
    return select(Comic.id).where(Comic.cv_pending.is_(True), Comic.web_recheck.is_not(True),
                                  Comic.missing.is_(False), Comic.trashed.is_(False), Comic.error.is_(None),
                                  Comic.library_id.in_(libs)).order_by(Comic.id)


def waiting_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(waiting_query().subquery())) or 0


def why_not(db: Session) -> str | None:
    """Why the job cannot ask now (NOTHING, OFF, PAUSED, NO_AI), or None. Database and memory only."""
    from .. import settings_store
    from . import comicvine
    from .ai_fill import ai_available

    if db.scalar(waiting_query().limit(1)) is None:
        return NOTHING
    key = settings_store.get_setting(db, "comicvine_api_key")
    if not key or not comicvine.automatic_allowed(db):
        return OFF
    if comicvine.key_rejected(key) or comicvine.paused_until():
        return PAUSED
    if not ai_available(db):
        return NO_AI
    return None


def _active(db: Session) -> bool:
    return db.scalar(select(Job.id).where(Job.type == JOB, Job.status.in_(("queued", "running"))).limit(1)) is not None


def queue_if_due(now: float | None = None) -> int | None:
    """The scheduler's check (every minute, database only): queued when it can ask, nothing of it is queued or
    running, and the last run was queued EVERY seconds ago or more."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import get_setting, set_setting
    from .ai_failures import resting_ids

    now = time.time() if now is None else now
    with session_scope() as db:
        try:
            last = float(get_setting(db, LAST) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if now - last < EVERY or _active(db) or why_not(db) is not None \
                or db.scalar(waiting_query().where(Comic.id.not_in(resting_ids(JOB))).limit(1)) is None:
            return None
        set_setting(db, LAST, now)
    return jobs.enqueue(JOB)


def status(db: Session) -> dict:
    """For Diagnostics: how many wait, whether the job is queued or running, and why it cannot ask now."""
    count = waiting_count(db)
    job = db.scalar(select(Job.status).where(Job.type == JOB, Job.status.in_(("queued", "running")))
                    .order_by(Job.id.desc()).limit(1))
    reason = why_not(db) if count else None
    return {"count": count, "job": job, "reason": REASONS[reason] if reason and reason != NOTHING else None}


def other_ai_waiting(db: Session) -> bool:
    return db.scalar(select(Job.id).where(Job.type.in_(YIELD_TO), Job.status == "queued").limit(1)) is not None


# --- the job --------------------------------------------------------------------------------------------

def run(db: Session, ctx) -> str:
    from . import ai_usage

    with ai_usage.context(job=JOB):
        return _run(db, ctx)


def _run(db: Session, ctx) -> str:
    from .. import jobs, settings_store
    from . import ai_comicvine, ai_failures, ai_fill, comicvine
    from .ai import AIError, ProviderChain
    from .comicvine import ComicVine, ComicVineError
    from .library import save_sidecar

    reason = why_not(db)
    if reason is not None:
        return f"Not run: {REASONS[reason]}"
    chain = ProviderChain(ai_fill.providers_for(db))
    cv_key = settings_store.get_setting(db, "comicvine_api_key")
    cv = ComicVine(cv_key)  # automatic: refuses (ComicVineOff) when the switch went off meanwhile
    ids = list(db.scalars(waiting_query()))
    if not ai_failures.user_started(ctx):
        ids = ai_failures.ready(db, JOB, ids)  # refused twice: left alone for a month
    ids = ids[:BATCH]
    tries = ai_failures.Tries(db, JOB, chain)
    off = ai_fill.turned_off(db, ctx)
    db.commit()
    ctx.update(total=len(ids), progress=0)
    matched = nothing = cleared = failed = 0

    def summary() -> str:
        return (f"ComicVine for comics the AI left open: {matched} matched, {nothing} not found, {cleared} with "
                f"nothing left open" + (f", {failed} failed" if failed else "") + f" (of {len(ids)})"
                + chain.summary())

    def clear(cid: int, sidecar: bool = False) -> None:
        def write() -> None:
            row = db.get(Comic, cid)
            if row is not None and row.cv_pending:
                row.cv_pending = False
                db.flush()
                if sidecar:
                    save_sidecar(db, row)

        jobs.write_retrying(db, write)

    for i, cid in enumerate(ids):
        if other_ai_waiting(db) or jobs.held_by_pause(ctx):  # 0.51: or a user paused background work
            # the scheduler queues it again within the hour (after the pause: its passes wait for the end)
            return f"{jobs.PAUSED_BACKGROUND if jobs.held_by_pause(ctx) else YIELDED}. {summary()}"
        if off():
            return f"{ai_fill.TURNED_OFF}. {summary()}"
        comic = db.get(Comic, cid)
        if comic is None or not jobs._fresh(db, comic) or not comic.cv_pending or comic.trashed or comic.missing:
            continue
        ctx.update(progress=i, message=comic.file_name)
        if not ai_fill.needs_comicvine(comic):  # filled or locked meanwhile: nothing to ask
            clear(cid)
            cleared += 1
            continue
        if comicvine.key_rejected(cv_key) or comicvine.paused_until():
            return f"Stopped: {REASONS[PAUSED]}. {summary()}"
        asked_at = comic.path
        chain.end_detour()  # a refusal's detour was for the comic before only
        db.commit()
        while True:
            try:
                found = ai_comicvine.match(db, cv, chain.settings, comic, still=lambda: jobs._still_at(cid, asked_at),
                                           overwrite=False)
                chain.ok()
                break
            except ComicVineError as exc:
                db.rollback()
                if comicvine.is_off(exc) or comicvine.is_limit(exc) or comicvine.is_key_rejected(exc) \
                        or comicvine.is_unavailable(exc):
                    return f"Stopped: ComicVine cannot be asked now ({exc}); the rest waits. {summary()}"
                log.info("ComicVine for %s: %s", comic.file_name, exc)  # answered: nothing to apply
                found = False
                break
            except AIError as exc:
                db.rollback()
                comic = db.get(Comic, cid)
                action = chain.failed(exc)
                if action == "retry" and comic is not None:
                    continue
                ctx.fail_item(cid, chain.item_error(exc))
                tries.failed(db, cid, exc)
                failed += 1
                if action == "stop":
                    return f"{chain.stop_message(exc)}. {summary()}"
                found = None
                break
            except OperationalError as exc:
                db.rollback()
                if "locked" not in str(exc).lower():
                    raise
                ctx.fail_item(cid, str(exc))
                failed += 1
                found = None
                break
        if found is None:
            continue  # the AI or the database failed: the mark stays for a later run
        if not jobs._still_at(cid, asked_at):
            continue  # moved or trashed meanwhile: nothing written, the mark stays
        try:
            clear(cid, sidecar=bool(found))
            tries.answered(db, cid)
        except OperationalError as exc:
            log.warning("ComicVine for %s: mark not cleared: %s", cid, exc)
            continue
        if found:
            matched += 1
        else:
            nothing += 1
    ctx.update(progress=len(ids))
    return summary()
