"""One AI + web search question for the comics the AI filled alone while ComicVine was unavailable (e.g. after ComicVine
refused the key). 0.46: it replaces their ComicVine pass (the 0.45 setting ``cv_pending_pass``, removed in 0.46).

The job ``fill_after_ban`` (AI lane, tier 3, resumable) takes library comics and manga marked ``web_recheck``
(``migrations._fill_after_ban``: the ``cv_pending`` rows as 0.46 came in; later ``cv_pending`` marks wait for
ComicVine, ``services/cv_pending.py``), not trashed, missing or unreadable, in a
switched-on library. Per comic:

* the fields it may fill are the EMPTY ones the user did not lock (``targets``: title, year, publisher, summary,
  writer, artist). None empty: nothing is asked, the marks are cleared;
* the question is ``ai.suggest`` (the AI fill's two steps, ``ai._ask_web``) with a ``WebPlan`` aimed at those
  fields: the web step fills only them and runs when the AI's first answer leaves the year, publisher or summary
  empty among them, or is unsure. The title alone never asks for a search (single issues often
  lack only a title, so this keeps the searches few), but it is still
  filled when the AI's answer or a web step that ran anyway gives it;
* the answer goes through ``ai_fill.apply`` with FIELDS only (empty, unlocked fields; no month, no ISBN, never the
  series, never ``assign_series``); an unsure answer or one that filled nothing leaves the comic's status and source as they
  were; ``note_web`` keeps the cited pages for fields the web step filled (``web_sources_json``);
* ``cv_pending`` and ``web_recheck`` are cleared after the answer, also after an "unsure" one, so no comic is asked
  forever.

Only providers that can search the web are asked (a question without the web would repeat what the AI said during
the ban). The job's searches count against its share of the daily budget (``web_search.job_shares``, setting
``web_search_job_shares``, default 10%: the AI-usage rows carry the job's type). When that share or the day's budget is used up, the job stops BEFORE the next question
and waits for the next day (``DUE``: the scheduler queues it again after local midnight, ``queue_if_due``); an answer
whose web step the budget skipped at the last moment is not written and the comic stays marked. No provider able to
search: the job waits too, and comes back as soon as one is switched on and tested. It steps aside for the user's
own AI requests and the automatic fill of new comics (re-queued behind them, like ``dump_publishers``). Comics still
waiting when a run ends (an AI error) get the next one ``AGAIN`` seconds later; one the AI refused twice is left alone
for a month (services/ai_failures.py).
"""

import calendar
import json
import logging
import time
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, KIND_MANGA, Comic, Job, Library

log = logging.getLogger(__name__)

JOB = "fill_after_ban"
DUE = "_fill_after_ban_due"  # setting: epoch seconds after which the scheduler queues the job again (None: not due)
AGAIN = 3600  # seconds until the next run when comics still wait after one
FIELDS = ("title", "year", "publisher", "summary", "writer", "artist")  # ai.SUGGEST_WEB_FIELDS
# what makes the web step run when the first answer leaves it empty: the AI fill's own trigger (not
# the title, which single issues often lack and which alone is not worth a search)
TRIGGER = ("year", "publisher", "summary")
LOCKS = {"title": "title", "year": "year", "publisher": "publisher_name", "summary": "summary", "writer": "creators",
         "artist": "creators"}
NO_WEB = "no_web"
BUDGET = "budget"
NOTHING = "nothing"
REASONS = {
    NO_WEB: "No switched-on AI provider can search the web (Admin → Metadata and AI: Web search, then Test web search)",
    BUDGET: "Today's web searches for this job are used up; it continues after midnight",
    NOTHING: "No comic waits for a web check",
}
YIELDED = "Paused for another AI job; continues after it"
YIELD_TO = ("ai_fill", "dump_frame_ai", "reading_plan", "reading_plan_recalc", "tag_cleanup", "coverage_recalc_ai",
            "series_run_check_owner", "plan_tie_ins")


def waiting_query():
    libs = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True),
                                    Library.kind.in_((KIND_COMIC, KIND_MANGA)))
    return select(Comic.id).where(Comic.web_recheck.is_(True), Comic.missing.is_(False), Comic.trashed.is_(False),
                                  Comic.error.is_(None), Comic.library_id.in_(libs)).order_by(Comic.id)


def waiting_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(waiting_query().subquery())) or 0


def providers(db: Session) -> list[dict]:
    """The switched-on providers (priority order) that may search the web."""
    from . import web_search
    from .ai_fill import providers_for

    return [p for p in providers_for(db) if web_search.allowed(p)]


def why_not(db: Session) -> str | None:
    """Why the job cannot ask now (NOTHING, NO_WEB, BUDGET), or None. Database only."""
    from . import web_search

    if db.scalar(waiting_query().limit(1)) is None:
        return NOTHING
    if not providers(db):
        return NO_WEB
    if not web_search.budget_left(db, JOB):
        return BUDGET
    return None


def _empty(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def targets(comic: Comic) -> list[str]:
    """The fields of FIELDS the comic has empty and the user did not lock."""
    from .library import locked_fields

    locked = locked_fields(comic)
    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        creators = {}
    creators = creators if isinstance(creators, dict) else {}
    empty = {"title": _empty(comic.title), "year": not comic.year, "publisher": _empty(comic.publisher_name),
             "summary": _empty(comic.summary), "writer": not (creators.get("writer") or creators.get("author")),
             "artist": not creators.get("artist")}
    return [f for f in FIELDS if empty[f] and LOCKS[f] not in locked]


def plan_for(fields: list[str]):
    """The web step aimed at the comic's empty fields: it fills only those, and runs when the first answer leaves
    one of TRIGGER among them empty (or is unsure)."""
    from .ai import suggest_web_plan

    return suggest_web_plan(tuple(fields), tuple(f for f in TRIGGER if f in fields))


def apply(db: Session, comic: Comic, data: dict, provider_id: str) -> list[str]:
    """The answer into the comic: ``ai_fill.apply`` (empty, unlocked fields only), the comic's status and source
    unchanged when nothing was filled (an unsure answer included), the publisher canonicalised only when this
    filled it; the marks cleared. Returns what it filled."""
    from . import ai_fill

    status, source = comic.meta_status, comic.meta_source
    # 0.46: only the documented FIELDS (ai_fill.apply would also take a month and an ISBN)
    data = {k: v for k, v in data.items() if k in FIELDS or k in ("confidence", "_web")}
    filled = ai_fill.apply(comic, data, provider_id)
    if not filled:
        comic.meta_status, comic.meta_source = status, source
    if "publisher_name" in filled:
        from .library import fill_series_publisher
        from .publishers import book_like, canonical

        comic.publisher_name = canonical(db, comic.publisher_name, book=book_like(db, comic))
        fill_series_publisher(db, comic)
    comic.cv_pending = False
    comic.web_recheck = False
    return filled


def clear(comic: Comic) -> None:
    comic.cv_pending = False
    comic.web_recheck = False


def next_day() -> float:
    """Epoch seconds of the next local midnight (the day the web-search budget counts), plus a minute."""
    from .ai_usage import today_start

    start = today_start()  # UTC, naive
    return calendar.timegm((start + timedelta(days=1)).timetuple()) + 60


def wait(db: Session, until: float) -> None:
    from ..settings_store import set_setting

    set_setting(db, DUE, until)
    db.commit()


def due_at(db: Session) -> float | None:
    from ..settings_store import get_setting

    value = get_setting(db, DUE)
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def queue_if_due(now: float | None = None) -> int | None:
    """The scheduler's check (every minute, database only): the job waits (``DUE``), its time has come and it can
    ask now: queued. Nothing waits any more: the wait is dropped."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import set_setting
    from .ai_failures import resting_ids

    now = time.time() if now is None else now
    with session_scope() as db:
        due = due_at(db)
        if due is None or due > now:
            return None
        reason = why_not(db)
        if reason == NOTHING:
            set_setting(db, DUE, None)
            return None
        if reason is not None or db.scalar(waiting_query().where(Comic.id.not_in(resting_ids(JOB))).limit(1)) is None:
            return None  # it cannot ask now, or the comics left are left alone for a while: the wait goes on
        set_setting(db, DUE, None)
    return jobs.enqueue(JOB)


def queue(by_owner: bool = False) -> int:
    """Queues the job now (the Diagnostics button, the first start of 0.46); a planned wait is dropped."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import set_setting

    with session_scope() as db:
        set_setting(db, DUE, None)
    return jobs.enqueue(JOB, by_owner=by_owner)


def other_ai_waiting(db: Session) -> bool:
    return db.scalar(select(Job.id).where(Job.type.in_(YIELD_TO), Job.status == "queued").limit(1)) is not None


def status(db: Session) -> dict:
    """For Diagnostics: how many wait, whether the job is queued or running, until when it waits and why."""
    count = waiting_count(db)
    job = db.scalar(select(Job.status).where(Job.type == JOB, Job.status.in_(("queued", "running")))
                    .order_by(Job.id.desc()).limit(1))
    reason = why_not(db) if count else NOTHING
    return {"count": count, "job": job, "due": due_at(db), "reason": reason if reason != NOTHING else None}


# --- the job --------------------------------------------------------------------------------------------

def run(db: Session, ctx) -> str:
    """The ``fill_after_ban`` job (AI lane). Commits per comic; nothing of the session is open while the AI
    answers. Its AI calls carry the job's type (its share of the web-search budget), also when called directly."""
    from . import ai_usage

    with ai_usage.context(job=JOB):
        return _run(db, ctx)


def _run(db: Session, ctx) -> str:
    from .. import jobs
    from . import ai, ai_failures, ai_fill, ai_usage, web_search
    from .ai import AIError, ProviderChain, ProviderUnavailable
    from .library import save_sidecar

    chain_settings = providers(db)
    if not chain_settings:
        wait(db, time.time())  # back as soon as a provider can search (queue_if_due)
        return f"Waiting: {REASONS[NO_WEB]}"
    chain = ProviderChain(chain_settings)
    ids = list(db.scalars(waiting_query()))
    if not ai_failures.user_started(ctx):
        ids = ai_failures.ready(db, JOB, ids)  # refused twice: left alone for a month
    tries = ai_failures.Tries(db, JOB, chain)
    db.commit()
    ctx.update(total=len(ids), progress=0)
    filled = unsure = nothing = failed = searched = 0

    def summary() -> str:
        return (f"Web check of comics filled without ComicVine: {filled} filled, {unsure} unsure or nothing new, "
                f"{nothing} with no empty field" + (f", {searched} with web sources" if searched else "")
                + (f", {failed} failed" if failed else "") + f" (of {len(ids)})" + chain.summary())

    for i, cid in enumerate(ids):
        if other_ai_waiting(db) or jobs.held_by_pause(ctx):  # the user's AI requests and new comics go first
            db.commit()  # (0.51: or a user paused background work); this one continues after them
            jobs.enqueue(JOB)
            return f"{jobs.PAUSED_BACKGROUND if jobs.held_by_pause(ctx) else YIELDED}. {summary()}"
        comic = db.get(Comic, cid)
        if comic is None or not jobs._fresh(db, comic) or not comic.web_recheck or comic.trashed or comic.missing:
            continue
        ctx.update(progress=i, message=comic.file_name)
        fields = targets(comic)
        if not fields:  # nothing empty that it may fill: no question
            def mark(comic=comic) -> None:
                if jobs._fresh(db, comic) and comic.web_recheck:
                    clear(comic)
                    db.flush()

            jobs.write_retrying(db, mark)
            nothing += 1
            continue
        if not web_search.budget_left(db, JOB):
            wait(db, next_day())
            return f"Waiting: {REASONS[BUDGET]}. {summary()}"
        asked_at = comic.path  # the AI takes a while: the comic may move, go to the trash or be edited meanwhile
        ai_usage.tag(comic_id=cid)  # inside the job's context(): undone when the job ends
        chain.end_detour()  # a refusal's detour was for the comic before only
        db.commit()
        data = None
        while True:
            settings = chain.settings
            try:
                data = ai.suggest(settings, comic, plan_for(fields))
                chain.ok()
                break
            except AIError as exc:
                db.rollback()
                comic = db.get(Comic, cid)
                if isinstance(exc, ProviderUnavailable) and not chain.detouring and not chain.has_fallback():
                    chain.failed(exc)
                    from .ai_fill import UNAVAILABLE_BACKOFF

                    wait(db, time.time() + UNAVAILABLE_BACKOFF)
                    return (f"Stopped: {chain.label()} is unavailable ({exc}); tried again in "
                            f"{int(UNAVAILABLE_BACKOFF // 60)} min. {summary()}")
                action = chain.failed(exc)
                if action == "retry":
                    continue
                ctx.fail_item(cid, chain.item_error(exc))
                tries.failed(db, cid, exc)
                failed += 1
                if action == "stop":
                    wait(db, time.time() + AGAIN)
                    return f"{chain.stop_message(exc)}. {summary()}"
                break
        if data is None:
            continue
        if web_search.skipped() == web_search.BUDGET_SKIP:
            # the budget ran out between the check and this answer: an answer without the web for fields only the
            # web could give is not written; the comic stays marked for tomorrow
            wait(db, next_day())
            return f"Waiting: {REASONS[BUDGET]}. {summary()}"
        outcome: dict = {}

        def write(comic=comic, data=data, settings=settings, outcome=outcome) -> None:
            outcome.clear()
            if not jobs._fresh(db, comic) or not jobs._still_at(cid, asked_at) or not comic.web_recheck:
                outcome["changed"] = True
                return
            outcome["filled"] = apply(db, comic, data, settings["_provider_id"])
            db.flush()
            save_sidecar(db, comic)

        try:
            jobs.write_retrying(db, write)
        except OperationalError as exc:  # still locked after the waits: the comic waits for the next run
            db.rollback()
            log.warning("Web check without ComicVine: the answer for %s not saved: %s", cid, exc)
            ctx.fail_item(cid, str(exc))
            failed += 1
            continue
        tries.answered(db, cid)
        if outcome.get("changed"):
            log.info("Web check without ComicVine: comic %s changed meanwhile; the answer is not written", cid)
            continue
        if outcome.get("filled"):
            filled += 1
            web = web_search.web_of(data) or {}
            searched += any(ai_fill.WEB_FILLED.get(f) in outcome["filled"] for f in web.get("fields") or [])
        else:
            unsure += 1
    ctx.update(progress=len(ids))
    if waiting_count(db):
        wait(db, time.time() + AGAIN)
    return summary()
