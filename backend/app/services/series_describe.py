"""0.53: series descriptions in bulk (most series of a large library have none).

The job ``series_describe`` (AI lane, tier 3: a background job, "Pause background work" holds it; it steps aside for
the user's AI requests waiting on the 0.52 priority AI lane, ``jobs.yield_point``) writes a description into series that have NONE:

1. a series linked to ComicVine (its own volume, else the volume most of its comics matched) takes the volume's text
   from the ComicVine cache (``comicvine.cached_series_summary``: a database read, never a request; source
   "comicvine"). The text is ComicVine's English, as the metadata job's "Series descriptions from ComicVine" writes it;
2. otherwise the AI writes one (``ai.describe``, the series page's "Describe with AI" question built from the
   database: name, publisher, years, formats, tags, creators, a few issue texts), in the language of the AI
   descriptions (setting ``auto_ai_language``, like the AI fill), with its web step only within the job's share of
   the day's web searches (``web_search.JOB_SHARES["series_describe"]``, 5%, taken from ai_fill). Nothing known: the
   series is marked (``description_source`` "none") and not asked again. A question refused or answered with nothing
   usable: twice, then the series is left alone for a month (services/ai_failures.py), or until the user's Start; a run
   with such a failure is followed by the next one an hour later at the earliest.

Never over a text: the description is written only while it is still empty (re-read right before the write), and
the user's own text is marked "owner" (``PATCH /series``). At most ``series_descriptions_daily`` AI questions a day
(setting, default 100; ComicVine texts do not count); then the job waits for the next day. Admin -> Jobs ->
"Series descriptions": Start (the scheduler then continues it every day until no series is left) and Stop.
"""

import json
import logging
import time
from collections import Counter
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import KIND_ARTBOOK, Comic, Job, Library, Series

log = logging.getLogger(__name__)

JOB = "series_describe"
DAILY = "series_descriptions_daily"
ON = "_series_describe_on"  # the user started it: the scheduler continues it day by day
USED = "_series_describe_used"  # {"day": "YYYY-MM-DD", "n": AI questions that day}
DUE = "_series_describe_due"  # epoch seconds after which the scheduler queues it again
FAILED_WAIT = 3600  # seconds until the next run after one with a question that got no usable answer
NONE, OWNER, COMICVINE = "none", "owner", "comicvine"


def candidates_query():
    libs = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True),
                                    Library.kind != KIND_ARTBOOK)
    has_comics = select(Comic.series_id).where(Comic.missing.is_(False), Comic.series_id.is_not(None))
    return select(Series).where(Series.library_id.in_(libs), or_(Series.description.is_(None),
                                                                 func.trim(Series.description) == ""),
                                Series.description_source.is_(None), Series.id.in_(has_comics)).order_by(Series.id)


def waiting_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(candidates_query().with_only_columns(Series.id).subquery())) or 0


def _something_to_ask(db: Session) -> bool:
    from .ai_failures import resting_ids

    return db.scalar(candidates_query().with_only_columns(Series.id).where(Series.id.not_in(resting_ids(JOB)))
                     .limit(1)) is not None


def daily_cap(db: Session) -> int:
    from ..settings_store import get_setting

    try:
        return max(0, int(get_setting(db, DAILY) or 0))
    except (TypeError, ValueError):
        return 100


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


def status(db: Session) -> dict:
    from ..settings_store import get_setting
    from .ai_fill import providers_for

    total = db.scalar(select(func.count(Series.id)).where(Series.library_id.in_(
        select(Library.id).where(Library.is_dump.is_(False))))) or 0
    by_source = dict(db.execute(select(Series.description_source, func.count()).group_by(Series.description_source)).all())
    return {"waiting": waiting_count(db), "series": total, "used_today": used_today(db), "daily": daily_cap(db),
            "on": bool(get_setting(db, ON)), "job": active(db), "due": get_setting(db, DUE),
            "ai": bool(providers_for(db)), "written": {k or "": v for k, v in by_source.items()}}


def start(db: Session) -> int:
    """The user's Start: on, queued now (tier 3: a background job the user's pause holds)."""
    from .. import jobs
    from ..settings_store import set_setting
    from .ai_failures import forget

    forget(db, JOB)
    set_setting(db, ON, True)
    set_setting(db, DUE, None)
    db.commit()
    return jobs.enqueue(JOB)


def stop(db: Session) -> int:
    """Off: a queued run ends at once ("Not run"), a running one before its next series. Returns 0."""
    from ..settings_store import set_setting

    set_setting(db, ON, False)
    set_setting(db, DUE, None)
    db.commit()
    return 0


def queue_if_due(now: float | None = None) -> int | None:
    """The scheduler (database only): on, its wait is over, series wait, nothing queued or running."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import get_setting, set_setting

    now = time.time() if now is None else now
    with session_scope() as db:
        if not get_setting(db, ON) or active(db):
            return None
        try:
            due = float(get_setting(db, DUE) or 0)
        except (TypeError, ValueError):
            due = 0.0
        if due > now:
            return None
        if not waiting_count(db):
            set_setting(db, ON, False)  # done: every series has a text or was tried
            return None
        if not _something_to_ask(db):  # only series left alone for now: the wait goes on
            return None
        set_setting(db, DUE, None)
    return jobs.enqueue(JOB)


def volume_of(db: Session, s: Series) -> int | None:
    if s.cv_volume_id:
        return s.cv_volume_id
    ids = [v for v in db.scalars(select(Comic.cv_volume_id).where(Comic.series_id == s.id,
                                                                  Comic.cv_volume_id.is_not(None)))]
    return Counter(ids).most_common(1)[0][0] if ids else None


def context(db: Session, s: Series) -> tuple[dict, str]:
    """What the AI is told about a series (database only) and what it describes."""
    comics = list(db.scalars(select(Comic).where(Comic.series_id == s.id, Comic.missing.is_(False),
                                                 Comic.book_id.is_(None))))
    tags: dict[str, Counter] = {}
    creators: Counter = Counter()
    for c in comics:
        for t in c.tags:
            tags.setdefault(t.kind, Counter())[t.name] += 1
        try:
            data = json.loads(c.creators_json or "{}")
        except ValueError:
            data = {}
        for role in ("writer", "author", "artist"):
            creators.update(n for n in (data.get(role) or []) if isinstance(n, str)) if isinstance(data, dict) else None
    kind = s.library.kind if s.library else "comic"
    ctx = {
        "series": s.name, "publisher": s.publisher.name if s.publisher else next(
            (c.publisher_name for c in comics if c.publisher_name), None),
        "library_type": kind, "years": sorted({c.year for c in comics if c.year}), "items": len(comics),
        "formats": sorted({c.format for c in comics}),
        "tags": {k: [n for n, _ in v.most_common(15)] for k, v in tags.items()},
        "creators": [n for n, _ in creators.most_common(6)],
        "issue_descriptions": [c.summary for c in comics if c.summary][:5],
    }
    what = "this book series as a whole" if kind == "book" else "this comic or manga series as a whole"
    return {k: v for k, v in ctx.items() if v not in (None, [], {})}, what



def _next_day() -> float:
    from .fill_after_ban import next_day

    return next_day()


def run(db: Session, ctx, params: dict | None = None) -> str:
    from .. import jobs, settings_store
    from . import ai_failures
    from .ai import AIError, ProviderChain, ProviderUnavailable, describe
    from .comicvine import cached_series_summary
    from .description_language import for_series

    if not settings_store.get_setting(db, ON):
        return "Not run: series descriptions are stopped (Admin → Tools → Series descriptions)"
    lang = settings_store.get_setting(db, "auto_ai_language") or "en"
    chain_settings = settings_store.provider_chain(db, None, lang) if settings_store.enabled_ai_providers(db) else []
    chain = ProviderChain(chain_settings) if chain_settings else None
    ids = jobs.rest_only(params or {}, list(db.scalars(candidates_query().with_only_columns(Series.id))))
    ids = ai_failures.ready(db, JOB, ids, ctx)
    tries = ai_failures.Tries(db, JOB, chain)
    db.commit()
    ctx.update(total=len(ids), progress=0)
    from_cv = from_ai = unknown = failed = 0

    def summary() -> str:
        n = jobs.tally(ctx, from_cv=from_cv, from_ai=from_ai, unknown=unknown, failed=failed, items=len(ids))
        return (f"Series descriptions: {n['from_cv']} from ComicVine, {n['from_ai']} by the AI, {n['unknown']} the AI "
                f"did not know" + (f", {n['failed']} failed" if n["failed"] else "") + f" (of {n['items']})"
                + (chain.summary() if chain else ""))

    def write(sid: int, text: str | None, source: str) -> bool:
        done: list[bool] = []

        def apply() -> None:
            done.clear()
            s = db.get(Series, sid)
            if s is None or not jobs._fresh(db, s) or (s.description or "").strip() or s.description_source:
                return  # written meanwhile (the user, another run): never over a text
            if text:
                s.description = text
            s.description_source = source
            db.flush()
            done.append(True)

        jobs.write_retrying(db, apply)
        return bool(done)

    def count() -> None:
        ai_failures.save(db, lambda: _count_one(db), "Series descriptions: today's count")

    for i, sid in enumerate(ids):
        if not settings_store.get_setting(db, ON):
            return f"Stopped by the owner. {summary()}"
        if jobs.held_by_pause(ctx):  # the user paused background work: the rest after the pause
            db.commit()
            jobs.enqueue(JOB)
            return f"{jobs.PAUSED_BACKGROUND}. {summary()}"
        # 0.52 AI lane: steps aside (tier 3, always: also after the user's Start, it runs for days) for the user's
        # AI request waiting on the lane; the same job comes back with the series left
        jobs.yield_point(ctx, ids[i:], db, done={"from_cv": from_cv, "from_ai": from_ai, "unknown": unknown,
                                                 "failed": failed, "items": i})
        s = db.get(Series, sid)
        if s is None or (s.description or "").strip() or s.description_source:
            continue
        ctx.update(progress=i, message=s.name)
        vol = volume_of(db, s) if not (s.library and s.library.kind == "book") else None
        text = cached_series_summary(db, vol) if vol else None
        if text:
            from_cv += write(sid, text.strip(), COMICVINE)
            continue
        if chain is None:
            continue  # no AI: only the ComicVine texts
        if used_today(db) >= daily_cap(db):
            settings_store.set_setting(db, DUE, _next_day())
            db.commit()
            return f"Waiting: today's {daily_cap(db)} AI descriptions are written; it continues tomorrow. {summary()}"
        info, what = context(db, s)
        chain.end_detour()
        db.commit()
        answer, gave_up = None, False
        while True:
            settings = for_series(db, chain.settings, sid)  # 0.74: the series' language, when chosen
            try:
                answer = describe(settings, info, what)
                chain.ok()
                break
            except AIError as exc:
                db.rollback()
                if isinstance(exc, ProviderUnavailable) and not chain.detouring \
                        and not chain.has_fallback():
                    chain.failed(exc)
                    from .ai_fill import UNAVAILABLE_BACKOFF

                    settings_store.set_setting(db, DUE, time.time() + UNAVAILABLE_BACKOFF)
                    db.commit()
                    return f"Stopped: {chain.label()} is unavailable ({exc}). {summary()}"
                action = chain.failed(exc)
                if action == "retry":
                    continue
                ctx.fail_item(sid, chain.item_error(exc))
                gave_up = True
                failed += 1
                if tries.failed(db, sid, exc):
                    count()  # a question sent counts, whatever came back
                settings_store.set_setting(db, DUE, time.time() + FAILED_WAIT)
                db.commit()
                if action == "stop":
                    return f"{chain.stop_message(exc)}. {summary()}"
                break
        if gave_up:
            continue
        count()
        try:
            if answer:
                from_ai += write(sid, answer, f"ai:{settings.get('_provider_id')}"[:32])
            else:
                unknown += write(sid, None, NONE)
            tries.answered(db, sid)
        except OperationalError as exc:
            db.rollback()
            log.warning("Series descriptions: %s not saved: %s", sid, exc)
            ctx.fail_item(sid, str(exc))
            failed += 1
    ctx.update(progress=len(ids))
    if not waiting_count(db):
        settings_store.set_setting(db, ON, False)
        db.commit()
    return summary()

