"""What the automatic AI work could not get an answer about, so the same question is not paid for at every run.

A question can fail because of the item: the model or a content filter refuses it (``ai.Refused``), or its answer
cannot be used (no JSON, an error for this question only). One row per job and item (``AiFailure``) counts that:

* failed once: asked again, after the items that never failed (``ready``);
* failed ``TRIES`` times: left alone by automatic work for ``REST``, or until its data or the switched-on AI
  providers change (``recheck``, hourly, only the rows there are);
* three unusable answers in a row speak of the model, not of the items (``ProviderChain`` "stop"): those wait
  ``MODEL_REST`` only.

An answer forgets the item. A provider that cannot be reached is nobody's failure here. What the user starts by hand
always asks. Items are ids of the job's own rows (a comic, a series, an author) or a fingerprint (a Dump frame).
"""

import hashlib
import json
import logging
import time
from datetime import timedelta

from sqlalchemy import Integer, cast, delete, or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import AiFailure, Author, Comic, OrganizeItem, Series, utcnow

log = logging.getLogger(__name__)

TRIES = 2
REST = timedelta(days=30)
MODEL_REST = timedelta(days=1)
RECHECK_EVERY = 3600
_last_recheck = 0.0  # epoch seconds (memory: a start looks again)


def user_started(ctx) -> bool:
    """The user started this run by hand (a tier above background work): it asks about every item."""
    from .. import jobs

    return (getattr(ctx, "tier", None) or jobs.TIER_BACKGROUND) < jobs.TIER_BACKGROUND


def resting(job: str):
    """A query of the items ``job`` leaves alone now."""
    return select(AiFailure.item).where(AiFailure.job == job, AiFailure.until > utcnow())


def resting_ids(job: str):
    """``resting`` for the jobs whose items are row ids, for ``Model.id.not_in(...)``."""
    return select(cast(AiFailure.item, Integer)).where(AiFailure.job == job, AiFailure.until > utcnow())


def ready(db: Session, job: str, items: list, ctx=None, *, key=str) -> list:
    """The items of an automatic run: without the ones left alone, those that failed before at the end. A run the
    user started (``ctx``; also "retry failed items") asks about them all."""
    if user_started(ctx):
        return list(items)
    until = dict(db.execute(select(AiFailure.item, AiFailure.until).where(AiFailure.job == job)).all())
    now = utcnow()
    kept = [x for x in items if (until.get(key(x)) or now) <= now]
    return sorted(kept, key=lambda x: key(x) in until)


class Tries:
    """The failures of one run of ``job`` (its ``ProviderChain``). Call ``failed`` and ``answered`` with nothing of
    ``db`` pending: they commit."""

    def __init__(self, db: Session, job: str, chain):
        self.job, self.chain = job, chain
        self.known = set(db.scalars(select(AiFailure.item).where(AiFailure.job == job)))
        self.unusable: list[str] = []  # unusable answers since the last good one

    def failed(self, db: Session, item, exc: Exception) -> bool:
        """After ``chain.failed`` gave the item up, before ``chain.end_detour``. False: the provider could not be
        reached, so nothing was asked and nothing is counted."""
        from .ai import ProviderUnavailable

        if isinstance(exc, ProviderUnavailable) and not self.chain.refused:
            return False
        item, error = str(item), self.chain.item_error(exc)
        if not self.chain.refused:
            self.unusable.append(item)
        short = self.unusable if self.chain.stopped else []

        def write() -> None:
            now = utcnow()
            mark = _mark(db, self.job, item)
            row = db.get(AiFailure, (self.job, item), populate_existing=True)
            if row is None:
                row = AiFailure(job=self.job, item=item, times=0)
                db.add(row)
            elif row.mark != mark or row.at < now - REST:
                row.times = 0  # other data than the last time, or long ago
            row.times += 1
            row.mark, row.error, row.at = mark, error[:300], now
            row.until = now + REST if row.times >= TRIES else None
            db.flush()
            for other in db.scalars(select(AiFailure).where(AiFailure.job == self.job, AiFailure.item.in_(short),
                                                            AiFailure.until.is_not(None))):
                other.until = now + MODEL_REST
            db.flush()

        self.known.add(item)
        save(db, write, f"{self.job}: the failure of {item}")
        return True

    def answered(self, db: Session, item) -> None:
        """The item has an answer: nothing is held against it (a write only when something was)."""
        self.unusable.clear()
        item = str(item)
        if item in self.known:
            self.known.discard(item)
            save(db, lambda: db.execute(delete(AiFailure).where(AiFailure.job == self.job, AiFailure.item == item)),
                 f"{self.job}: the answer of {item}")


def save(db: Session, write, what: str) -> None:
    """A small bookkeeping write of an AI job: a database that stays locked costs this note, not the run."""
    from .. import jobs

    try:
        jobs.write_retrying(db, write)
    except OperationalError as exc:
        db.rollback()
        log.warning("%s not saved: %s", what, exc)


def forget(db: Session, job: str) -> None:
    """The user started the job by hand: every item is asked again. The caller commits."""
    db.execute(delete(AiFailure).where(AiFailure.job == job))


def recheck(now: float | None = None) -> int:
    """The scheduler (database only, hourly): forgets the items whose time is over, whose data changed or which are
    gone, and all of them when other AI providers are switched on. Returns how many."""
    global _last_recheck
    from ..db import session_scope

    now = time.time() if now is None else now
    if now - _last_recheck < RECHECK_EVERY:
        return 0
    _last_recheck = now
    with session_scope() as db:
        over = utcnow()
        gone = []
        for row in db.scalars(select(AiFailure)).all():
            if (row.until or row.at + REST) <= over or not (mark := _mark(db, row.job, row.item)) or mark != row.mark:
                gone.append(row)
        for row in gone:
            db.delete(row)
        return len(gone)


# --- what the question was made of -------------------------------------------------------------------------------

def _comic(db: Session, item: str):
    c = db.get(Comic, int(item))
    return c and [c.file_name, c.title, c.series_name, c.number, c.year, c.publisher_name, c.summary, c.creators_json,
                  c.language, c.format, c.isbn, c.page_count, c.book_type]


def _dump_file(db: Session, item: str):
    from .dump_kind_check import facts

    c = db.get(Comic, int(item))
    return c and facts(db, c, db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)))


def _series(db: Session, item: str):
    from .series_describe import context

    s = db.get(Series, int(item))
    return s and context(db, s)


def _author(db: Session, item: str):
    from .author_bio import context

    a = db.get(Author, int(item))
    return a and context(db, a)


FACTS = {"dump_kind_check": _dump_file, "series_describe": _series, "author_bio": _author, "ai_fill": _comic,
         "cv_pending_fill": _comic, "fill_after_ban": _comic, "book_classify": _comic}


def _mark(db: Session, job: str, item: str) -> str:
    """The item's data and the switched-on providers, as one short text (a fingerprint item is its own data); "" when
    the item is gone."""
    from .ai_fill import providers_for

    facts = FACTS[job](db, item) if job in FACTS else item
    if facts is None:
        return ""
    providers = [[p.get("_provider_id"), p.get("ai_model"), p.get("ai_base_url")] for p in providers_for(db)]
    text = json.dumps([facts, providers], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:32]
