"""A list of video categories, with the AI suggesting one per video, best already when the Dump proposal is
made: the AI proposes a category of the user's list for video courses.

* When: every NEW course read in Dump/Videos (``videos.scan_root`` -> ``queue_new``: no category, no user's lock, never
  asked before) is marked "queued" and one background job ``video_category_ai`` (AI lane, tier 3,
  ``jobs.BACKGROUND_AI_JOBS``: "Pause background work" holds it, it steps aside for the user's AI requests) asks the AI
  about each, one request at a time, through the provider chain of Admin -> Metadata and AI (``ai_fill.providers_for``).
  Only while the automatic AI fill is on (``ai_fill.ai_available``) and the list is not empty. The user's one-off
  "Propose categories with AI" (Admin -> Libraries -> Video course categories, ``queue_batch``) marks every course
  without a category that was never asked (``again``: also the ones the AI had nothing for or the user rejected) and
  queues the same job as the user's (tier 2). AUTO_RESUME: the rows stay "queued" until answered, so a restart or a
  step aside goes on where it was. A run that stopped (the AI unavailable, the switch turned off meanwhile) leaves them
  "queued" too: the scheduler queues another one within the hour (``queue_if_due``).
* The question (``context`` + ``SYSTEM``): names only, never the video content: the course title and folder name, the
  author or platform, chapter titles and folder names, the first ``MAX_LESSONS`` lesson titles, attachment names, the
  existing description (cut), the list. Answer ``{category, confidence, reason}``; ``category`` must be a name of the
  list (``video_categories.pick``: case and diacritics ignored) or null. A name outside the list, null, or confidence
  under ``MIN_CONFIDENCE`` gives no proposal (state "none"; "Other" only when the AI itself picks it).
* Stored as a PROPOSAL in ``VideoCourse.category_ai_json`` {"state", "category", "confidence", "reason", "at",
  "source"}; never written into ``category`` by the job. States: queued -> proposed | none | failed | skipped (the
  user chose meanwhile); proposed -> accepted | changed | rejected. Shown (``shown``) only while the course has no
  category and no user's lock and the name is still on the list.
* Where it is used: the Dump card pre-fills its Category select with it (marked "AI proposal") and the Dump accept
  applies it (``on_dump_accept``: not locked, the user did not pick it themselves) unless the user picked a category
  (that locks "category" and wins); the review list in Admin -> Libraries -> Video course categories and the course
  page accept (the user's choice: locked), change (another name: locked) or reject it ("rejected": never proposed
  again unless the user asks with ``again``). Renaming a category renames it in the proposals, deleting it moves them
  with the courses (``move_to``) or drops them (``on_rename`` / ``on_delete``).
"""

from __future__ import annotations

import json
import logging
import math
import time

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import Job, Library, VideoCourse, utcnow
from . import video_categories
from .video_categories import LOCK, fold, pick

log = logging.getLogger(__name__)

JOB = "video_category_ai"
AT = "_video_category_ai_at"  # when the scheduler queued the last run
EVERY = 3600
MIN_CONFIDENCE = 0.5  # under it: no proposal (the card stays empty)
MAX_LESSONS = 40  # lesson titles sent at most (a short question: local models can be slow)
MAX_CHAPTERS = 30
MAX_ATTACHMENTS = 30
DESCRIPTION_CHARS = 1200
REASON_CHARS = 300

QUEUED, PROPOSED, NONE, FAILED, SKIPPED = "queued", "proposed", "none", "failed", "skipped"
ACCEPTED, CHANGED, REJECTED = "accepted", "changed", "rejected"
NEVER_ASKED = (None, QUEUED, FAILED)  # what a plain batch asks about
ASK_AGAIN = (NONE, REJECTED, SKIPPED)  # what only the user's "ask again" adds
YIELDED = "Stepped aside for the owner's AI request; continues right after it"

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["category", "confidence", "reason"],
    "properties": {
        "category": {"anyOf": [{"type": "string"}, {"type": "null"}],
                     "description": "Exactly one name of video_categories, or null when none fits"},
        "confidence": {"type": "number", "description": "0..1"},
        "reason": {"type": "string", "description": "One short sentence: why this category"},
    },
}

SYSTEM = (
    "You sort the training video courses of a private library into the owner's categories. You get what is known "
    "about one course by name only (title, folder name, author or platform, chapter and lesson titles, attachment "
    "names, maybe a description); you never see the videos. 'category': exactly one name from video_categories, "
    "copied as written there, the one that fits the course's subject best; null when you cannot tell or none fits "
    "(never a name that is not on the list; choose a catch-all name like 'Other' only when the course clearly fits no "
    "other category, never because the names say too little). " + video_categories.ORDER_RULE + " 'confidence': "
    "0..1, how sure you are. 'reason': one short sentence in {language}. Answer with JSON matching the schema."
)


# --- the stored proposal --------------------------------------------------------------------------------------------

def proposal(c: VideoCourse) -> dict | None:
    try:
        data = json.loads(c.category_ai_json) if c.category_ai_json else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def state(c: VideoCourse) -> str | None:
    return (proposal(c) or {}).get("state")


def _store(c: VideoCourse, data: dict | None) -> None:
    c.category_ai_json = json.dumps(data, ensure_ascii=False) if data else None


def _set_state(c: VideoCourse, new: str, **extra) -> None:
    _store(c, {**(proposal(c) or {}), "state": new, **extra})


def owner_chose(c: VideoCourse) -> bool:
    from .videos import locked

    return bool(c.category) or LOCK in locked(c)


def wants(c: VideoCourse) -> bool:
    """The course may get a proposal: on disk, not in the trash, no category and no user's choice (lock)."""
    return not c.trashed and not c.missing and not owner_chose(c)


def shown(c: VideoCourse, names: list[str]) -> dict | None:
    """The proposal the UI shows (Dump card, course page, review list): state "proposed", the course still without a
    category or the user's lock, the name still on the list (its current spelling)."""
    data = proposal(c)
    if not data or data.get("state") != PROPOSED or not wants(c):
        return None
    name = pick(names, data.get("category"))
    if name is None:
        return None
    return {"category": name, "confidence": data.get("confidence"), "reason": data.get("reason") or "",
            "at": data.get("at")}


# --- queueing -------------------------------------------------------------------------------------------------------

def _usable(db: Session, *, automatic: bool) -> bool:
    from .ai_fill import ai_available, providers_for

    if not video_categories.category_list(db):
        return False
    return ai_available(db) if automatic else bool(providers_for(db))


def queue_new(db: Session, ids: list[int]) -> int:
    """After a Dump scan: the new courses (never asked, no category, no user's lock) are marked "queued" and one
    background run is queued. Only while the automatic AI fill is on and the list has categories. Commits."""
    from .. import jobs

    if not ids or not _usable(db, automatic=True):
        return 0
    marked = 0
    for c in db.scalars(select(VideoCourse).where(VideoCourse.id.in_(ids))):
        if proposal(c) is None and wants(c) and c.library.is_dump:
            _store(c, {"state": QUEUED, "source": "dump", "at": utcnow().isoformat()})
            marked += 1
    db.commit()
    if marked:
        jobs.enqueue(JOB)
    return marked


def _all_courses(db: Session):
    """Every course on disk of an enabled library or the Dump (trashed and missing ones never)."""
    libs = select(Library.id).where((Library.enabled.is_(True)) | (Library.is_dump.is_(True)))
    return db.scalars(select(VideoCourse).where(VideoCourse.trashed.is_(False), VideoCourse.missing.is_(False),
                                                VideoCourse.library_id.in_(libs)).order_by(VideoCourse.id))


def batch_candidates(db: Session, *, again: bool = False) -> list[VideoCourse]:
    """Courses without a category the user's batch asks about: never asked (or failed / still queued); ``again``:
    also the ones the AI had nothing for and the ones the user rejected. Never one with a proposal waiting."""
    allowed = NEVER_ASKED + (ASK_AGAIN if again else ())
    return [c for c in _all_courses(db) if wants(c) and state(c) in allowed]


def counts(db: Session) -> dict:
    """For the admin panel: courses a batch would ask, courses only "ask again" adds, proposals waiting."""
    names = video_categories.category_list(db)
    fresh = again = waiting = 0
    for c in _all_courses(db):
        if not wants(c):
            continue
        st = state(c)
        if st in NEVER_ASKED:
            fresh += 1
        elif st in ASK_AGAIN:
            again += 1
        elif shown(c, names):
            waiting += 1
    return {"eligible": fresh, "again": again, "proposals": waiting}


def queue_batch(db: Session, *, again: bool = False) -> tuple[int | None, int]:
    """The user's "Propose categories with AI for N courses": marks them "queued" and queues the user's run (tier 2;
    a run already waiting is the one and moves up). (job id or None when nothing to ask, courses marked). Commits."""
    from .. import jobs

    rows = batch_candidates(db, again=again)
    now = utcnow().isoformat()
    for c in rows:
        _store(c, {"state": QUEUED, "source": "batch", "at": now})
    db.commit()
    if not rows:
        return None, 0
    return jobs.enqueue(JOB, by_owner=True), len(rows)


def active(db: Session) -> str | None:
    return db.scalar(select(Job.status).where(Job.type == JOB, Job.status.in_(("queued", "running")))
                     .order_by(Job.id.desc()).limit(1))


def pending_ids(db: Session) -> list[int]:
    return [c.id for c in _all_courses(db) if state(c) == QUEUED]


def queue_if_due(now: float | None = None) -> int | None:
    """The scheduler's check (database only): courses are still marked "queued" with no run waiting or running (the
    last one stopped before them), the automatic AI fill is on, and the last look was more than EVERY ago."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import get_setting, set_setting

    now = time.time() if now is None else now
    with session_scope() as db:
        try:
            last = float(get_setting(db, AT) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if now - last < EVERY or not _usable(db, automatic=True) or active(db):
            return None
        set_setting(db, AT, now)
        if not pending_ids(db):
            return None
    return jobs.enqueue(JOB)


# --- the question ---------------------------------------------------------------------------------------------------

def context(db: Session, c: VideoCourse, names: list[str] | None = None) -> dict:
    """What the AI gets about one course: names only (no file is read)."""
    from pathlib import Path

    from . import videos

    chapters = videos.chapters_of(c)
    out: dict = {"title": c.title, "folder_name": Path(c.path).name}
    if c.author:
        out["author_or_platform"] = c.author
    ch = [{"title": x.get("title") or "", "folder": x.get("folder") or ""} for x in chapters[:MAX_CHAPTERS]
          if x.get("title") or x.get("folder")]
    if ch:
        out["chapters"] = ch
    out["lessons"] = [x.title for x in c.lessons[:MAX_LESSONS]]
    out["lesson_count"] = c.lesson_count
    if c.lesson_count > MAX_LESSONS:
        out["lessons_note"] = f"the first {MAX_LESSONS} of {c.lesson_count} lessons"
    attachments, _ = videos.attachments_of(c)
    if attachments:
        out["attachments"] = [Path(a["rel_path"]).name for a in attachments[:MAX_ATTACHMENTS]]
    if c.description:
        out["description"] = c.description[:DESCRIPTION_CHARS]
    out["video_categories"] = names if names is not None else video_categories.category_list(db)
    return out


def ask(settings: dict, data: dict) -> dict:
    from .ai import _ask

    system = SYSTEM.format(language=settings.get("_language", "English"))
    prompt = "Choose the category of this video course.\n\n" + json.dumps(data, ensure_ascii=False, indent=1)
    return _ask(settings, prompt, None, system, SCHEMA)


def _share(value) -> float:
    """A confidence of 0..1 whatever a model writes: 85 and "85%" are 0.85; no number, or one over 100, is 0."""
    text = str(value).strip()
    try:
        number = float(text.rstrip("%"))
    except ValueError:
        return 0.0
    if not math.isfinite(number) or not 0 <= number <= 100:
        return 0.0
    return round(number / 100 if number > 1 or text.endswith("%") else number, 2)


def judge(answer, names: list[str]) -> dict:
    """The stored outcome of one answer: "proposed" with a name of the list, else "none" (outside the list, null,
    unsure). The raw values are kept for the record either way."""
    data = answer if isinstance(answer, dict) else {}
    confidence = _share(data.get("confidence"))
    raw = data.get("category")
    name = pick(names, raw) or pick(names, raw.strip(" .,;:!?\"'“”„«»")) if isinstance(raw, str) else None
    reason = data.get("reason")
    reason = " ".join(reason.split())[:REASON_CHARS] if isinstance(reason, str) else ""
    out = {"category": name or (raw if isinstance(raw, str) else None), "confidence": confidence, "reason": reason,
           "at": utcnow().isoformat()}
    out["state"] = PROPOSED if name is not None and confidence >= MIN_CONFIDENCE else NONE
    return out


def run(db: Session, ctx, params: dict | None = None) -> str:
    from .. import jobs
    from .ai import AIError, ProviderChain, ProviderUnavailable
    from .ai_fill import TURNED_OFF, providers_for, turned_off
    from .coverage_recalc import owner_ai_waiting

    params = params or {}
    providers = providers_for(db)
    if not providers:
        return "No AI configured or switched on (Admin -> Metadata and AI)"
    names = video_categories.category_list(db)
    if not names:
        return "No video course categories yet (Admin -> Libraries -> Video course categories)"
    chain = ProviderChain(providers)
    owner_run = (getattr(ctx, "tier", None) or jobs.TIER_BACKGROUND) < jobs.TIER_BACKGROUND  # the user's batch
    done_ids: set[int] = set()
    proposed = nothing = skipped = failed = asked = 0

    def summary() -> str:
        c = jobs.tally(ctx, asked=asked, proposed=proposed, nothing=nothing, skipped=skipped, failed=failed)
        return (f"Video categories: {c['asked']} courses asked, {c['proposed']} got a proposal"
                + (f", {c['nothing']} without a fitting category" if c["nothing"] else "")
                + (f", {c['skipped']} chosen by the owner meanwhile" if c["skipped"] else "")
                + (f", {c['failed']} failed" if c["failed"] else "") + chain.summary())

    def save(cid: int, outcome: dict | None, failure: str | None = None) -> None:
        def write() -> None:
            c = db.get(VideoCourse, cid)
            if c is None or not jobs._fresh(db, c):
                return
            if state(c) != QUEUED:  # the user decided meanwhile (accept / reject from another screen)
                return
            source = (proposal(c) or {}).get("source")
            if not wants(c):
                _store(c, {"state": SKIPPED, "source": source, "at": utcnow().isoformat()})
            elif failure is not None:
                _store(c, {"state": FAILED, "source": source, "error": failure[:300], "at": utcnow().isoformat()})
            else:
                _store(c, {**(outcome or {}), "source": source})
            db.flush()

        jobs.write_retrying(db, write)

    for cid in params.get("course_ids") or []:  # "retry failed items": asked again
        c = db.get(VideoCourse, cid)
        if c is not None and state(c) == FAILED:
            _store(c, {"state": QUEUED, "source": "batch", "at": utcnow().isoformat()})
    todo = pending_ids(db)
    off = turned_off(db, ctx)
    db.commit()
    ctx.update(total=len(todo), progress=0)
    i = 0
    while todo:
        cid = todo.pop(0)
        if jobs.held_by_pause(ctx):  # the user paused background work: the rest after the pause
            db.commit()
            jobs.enqueue(JOB)
            return f"{jobs.PAUSED_BACKGROUND}. {summary()}"
        if off():  # the rest stays "queued" until the automatic AI is on again
            return f"{TURNED_OFF}. {summary()}"
        if owner_run and owner_ai_waiting(db):  # the user's other AI request goes first; this run follows it
            jobs.enqueue(JOB, {jobs.DONE_BEFORE: jobs.tally(ctx, asked=asked, proposed=proposed, nothing=nothing,
                                                             skipped=skipped, failed=failed)},
                         by_owner=True, dedupe=False)
            return f"{YIELDED}. {summary()}"
        # tier 3: steps aside for the user's AI request waiting on the lane; an application stop: back to the queue
        # (the "queued" marks tell the next run what is left)
        jobs.yield_point(ctx, [cid, *todo], db, done={"asked": asked, "proposed": proposed, "nothing": nothing,
                                                     "skipped": skipped, "failed": failed})
        done_ids.add(cid)
        c = db.get(VideoCourse, cid)
        if c is None or state(c) != QUEUED:
            continue
        ctx.update(progress=i, message=c.title)
        i += 1
        if not wants(c):
            save(cid, None)
            skipped += 1
            continue
        data = context(db, c, names)
        chain.end_detour()
        db.commit()  # nothing of this session stays open while the AI answers
        answer = None
        while True:
            try:
                answer = ask(chain.settings, data)
                chain.ok()
                break
            except AIError as exc:
                if isinstance(exc, ProviderUnavailable) and not chain.detouring and not chain.has_fallback():
                    chain.failed(exc)  # the course stays "queued": the next run asks it
                    return f"Stopped: {chain.label()} is unavailable ({exc}). {summary()}"
                action = chain.failed(exc)
                if action == "retry":
                    continue
                ctx.fail_item(cid, chain.item_error(exc))
                chain.end_detour()
                failed += 1
                try:
                    save(cid, None, failure=str(exc))
                except OperationalError:
                    db.rollback()
                if action == "stop":
                    return f"{chain.stop_message(exc)}. {summary()}"
                break
        if answer is None:
            continue
        asked += 1
        outcome = judge(answer, names)
        try:
            save(cid, outcome)
        except OperationalError as exc:
            db.rollback()
            log.warning("Video categories: the answer for course %s not saved: %s", cid, exc)
            ctx.fail_item(cid, str(exc))
            failed += 1
            continue
        if outcome["state"] == PROPOSED:
            proposed += 1
        else:
            nothing += 1
        if not todo:  # courses queued while this run worked (a Dump scan, the user's batch): asked in the same run
            todo = [x for x in pending_ids(db) if x not in done_ids]
            db.commit()
            if todo:
                ctx.update(total=i + len(todo))
    ctx.update(progress=i)
    return summary()


# --- the user's decisions ------------------------------------------------------------------------------------------

def accept(db: Session, c: VideoCourse, category: str | None = None) -> str:
    """The user accepts the proposal (``category`` None) or picks another name of the list instead ("change"). The
    user's choice: written and locked like the Edit dialog's. Returns the name written; ValueError when there is
    nothing to accept or the name is not on the list. The caller commits."""
    from .videos import lock

    names = video_categories.category_list(db)
    current = shown(c, names)
    if category is None:
        if current is None:
            raise ValueError("No AI proposal waiting for this course")
        name = current["category"]
    else:
        name = video_categories.owner_value(db, category)
        if name is None:
            raise ValueError(video_categories.NOT_ON_LIST)
    c.category = name
    lock(c, [LOCK])
    if proposal(c) is not None:
        _set_state(c, ACCEPTED if current and current["category"] == name else CHANGED, decided=utcnow().isoformat())
    c.updated_at = utcnow()
    return name


def reject(c: VideoCourse) -> None:
    """The user says no: never proposed again unless they ask with "again". The caller commits."""
    if proposal(c) is None:
        raise ValueError("No AI proposal for this course")
    _set_state(c, REJECTED, decided=utcnow().isoformat())


def accept_all(db: Session) -> int:
    names = video_categories.category_list(db)
    done = 0
    for c in _all_courses(db):
        if shown(c, names):
            accept(db, c)
            done += 1
    return done


def on_owner_choice(c: VideoCourse, value: str | None) -> None:
    """The user picked a category (Edit dialog, Dump card): a waiting proposal is decided by it (the lock keeps the
    AI out). A queued one is left to the job, which skips it."""
    data = proposal(c)
    if not data or data.get("state") != PROPOSED:
        return
    same = value is not None and fold(value) == fold(data.get("category") or "")
    _set_state(c, ACCEPTED if same else CHANGED, decided=utcnow().isoformat())


def on_dump_accept(db: Session, c: VideoCourse) -> str | None:
    """The Dump accept of a course without the user's pick takes the AI's proposal (not locked: the user did not
    choose it themselves). Returns the name written or None. The caller commits."""
    current = shown(c, video_categories.category_list(db))
    if current is None:
        return None
    c.category = current["category"]
    _set_state(c, ACCEPTED, decided=utcnow().isoformat())
    return c.category


def _with_proposals(db: Session):
    return db.scalars(select(VideoCourse).where(VideoCourse.category_ai_json.is_not(None)))


def on_rename(db: Session, old: str, new: str) -> int:
    """A category renamed on the list: proposals naming it follow."""
    key, n = fold(old), 0
    for c in _with_proposals(db):
        data = proposal(c)
        if data and isinstance(data.get("category"), str) and fold(data["category"]) == key:
            _store(c, {**data, "category": new})
            n += 1
    return n


def on_delete(db: Session, name: str, move_to: str | None) -> int:
    """A category taken off the list: proposals naming it follow the courses (``move_to``) or are dropped (the course
    may be asked again)."""
    key, n = fold(name), 0
    for c in _with_proposals(db):
        data = proposal(c)
        if data and isinstance(data.get("category"), str) and fold(data["category"]) == key:
            _store(c, {**data, "category": move_to} if move_to else None)
            n += 1
    return n


def review(db: Session) -> dict:
    """Admin -> Libraries -> Video course categories: the proposals waiting, newest Dump first, with the counts and the
    job's status."""
    from .ai_fill import providers_for

    names = video_categories.category_list(db)
    items = []
    for c in _all_courses(db):
        current = shown(c, names)
        if current:
            items.append({"id": c.id, "title": c.title, "author": c.author, "is_dump": c.library.is_dump, **current})
    items.sort(key=lambda x: (not x["is_dump"], (x["title"] or "").lower()))
    return {"items": items, **counts(db), "job": active(db), "ai": bool(providers_for(db))}

