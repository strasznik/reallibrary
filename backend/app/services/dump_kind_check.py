"""1.4: the network sources of the Dump kind votes (services/kind_evidence.py): a ComicVine search for a
book-looking file and one short AI question, when the cheaper sources leave the kind open.

The job ``dump_kind_check`` (AI lane; tier 3 from the scheduler, in ``jobs.BACKGROUND_AI_JOBS``; tier 2 for the
user's "Ask the AI" on a Dump card) takes the Dump files whose votes may decide (``kind_evidence.applies``), whose
library and format the user did not choose, and that it has not looked at yet (``Comic.kind_checked``). Per file,
cheapest first, each source once:

1. Strong votes that agree already: nothing is asked.
2. **ComicVine** (``probe``), only when no strong vote decides and the proposal goes to Books (a book-looking file)
   or the strong votes argue, and only with "Use ComicVine automatically" and a key (``comicvine.ComicVine`` without
   ``manual``: the global switch, the hourly budget, the pauses and the cache apply). One volume search (cached three
   days), plus at most one issue lookup to confirm it, at most ``CV_PER_RUN`` files a run. A volume of the file's name
   is a strong vote only when the file's publisher or an issue of its number and year confirms it (novels and their
   comic adaptations share titles); nothing is applied to the file (no ``apply_cv``, no sidecar).
3. **The AI** (``ask``), by the setting ``ai_kind_vote``: "always" (every such file), "unsure" (default: only the
   doubtful ones, one question per series: the votes argue, the pages of a PDF or an EPUB do not say what it is, or a
   volume's grey pages may be a manga's, ``asks_when_unsure``), "click" (only the user's button on the card), "off";
   the setting alone decides, with a switched-on provider, the daily limit and "Pause background work". One question
   from what the database knows (names, folder, numbers, the catalogue's subjects, the text-layer measures, the
   ComicVine volume found): no file is read, no cover, no web search. At most ``AI_DAILY`` background questions a day;
   every call leaves its AI usage row (the job type and the file). Needs a switched-on provider.

The answers are stored on the file (``Comic.kind_votes_json``) and the file is proposed again (``organizer.propose``),
so the card shows the new vote and the decision follows it at once; when it goes to another library, the series' other
files in the Dump are proposed again too (``jobs.queue_dump_refresh``). Never a library file, never a file moved, never
over the user's choice.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, KIND_MANGA, AiFailure, Comic, Job, Library, OrganizeItem
from . import kind_evidence as ke

log = logging.getLogger(__name__)

JOB = "dump_kind_check"
SETTING = "ai_kind_vote"
MODES = ("always", "unsure", "click", "off")
DEFAULT_MODE = "unsure"
AT = "_dump_kind_check_at"  # when the scheduler last queued it
USED = "_kind_ai_used"  # {"day": iso date, "n": background AI questions that day}
EVERY = 3600
CV_PER_RUN = 25  # ComicVine searches per run (each one or two requests of the ~200 an hour)
AI_DAILY = 200  # background AI questions a day (the user's button is not counted)
WAITING = ("proposed", "error", "new")
NO_AI = "No AI configured or switched on (Admin -> Metadata and AI)"
NOT_IN_DUMP = "This file is not waiting in the Dump"


def ai_mode(db: Session) -> str:
    """The mode in effect: the setting alone decides (also with "AI fills new comics, manga and books" off); "off"
    when no AI provider is switched on."""
    from ..settings_store import get_setting
    from .ai_fill import providers_for

    mode = get_setting(db, SETTING)
    mode = mode if mode in MODES else DEFAULT_MODE
    return "off" if mode == "off" or not providers_for(db) else mode


_mode_cache: tuple[float, str] = (0.0, "off")


def ai_mode_cached(db: Session) -> str:
    """``ai_mode`` for the Dump list (one look per few seconds, not one per card)."""
    global _mode_cache
    if time.monotonic() - _mode_cache[0] > 5:
        _mode_cache = (time.monotonic(), ai_mode(db))
    return _mode_cache[1]


def forget_mode() -> None:
    global _mode_cache
    _mode_cache = (0.0, "off")


def comicvine_on(db: Session) -> bool:
    """ComicVine may be asked automatically: a key it did not reject and "Use ComicVine automatically"."""
    from ..settings_store import get_setting
    from .comicvine import automatic_allowed, key_rejected

    key = get_setting(db, "comicvine_api_key")
    return bool(key) and automatic_allowed(db) and not key_rejected(key)


def comicvine_ready(db: Session) -> bool:
    """... and it is not paused (a rate limit, a block) right now."""
    from .comicvine import paused_until

    return comicvine_on(db) and not paused_until()


# --- which files --------------------------------------------------------------------------------------------------

def _dump_rows(db: Session, *, unchecked: bool = True):
    dumps = select(Library.id).where(Library.is_dump.is_(True))
    q = (select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id)
         .where(OrganizeItem.status.in_(WAITING), Comic.library_id.in_(dumps), Comic.trashed.is_(False),
                Comic.missing.is_(False), Comic.file_role != "attachment"))
    if unchecked:
        q = q.where(Comic.kind_checked.is_(False))
    return db.execute(q.order_by(Comic.id)).all()


def candidates(db: Session, ctx=None) -> list[int]:
    """Dump files the job has not looked at whose votes may decide and whose library and format the user did not
    choose, without the ones the AI refused twice (services/ai_failures.py; database only)."""
    from .ai_failures import ready

    return ready(db, JOB, [c.id for item, c in _dump_rows(db) if ke.applies(c) and not ke.owner_chose(item)], ctx)


def reset(db: Session) -> int:
    """The sources allowed changed (a setting): every Dump file is looked at again (what was asked stays stored)."""
    dumps = select(Library.id).where(Library.is_dump.is_(True))
    result = db.execute(update(Comic).where(Comic.library_id.in_(dumps), Comic.kind_checked.is_(True))
                        .values(kind_checked=False).execution_options(synchronize_session=False))
    return result.rowcount or 0


def active(db: Session) -> bool:
    return db.scalar(select(Job.id).where(Job.type == JOB, Job.status.in_(("queued", "running"))).limit(1)) is not None


def _any_source(db: Session) -> bool:
    return comicvine_ready(db) or ai_mode(db) in ("always", "unsure")


def queue_if_due(now: float | None = None) -> int | None:
    """The scheduler (database only): Dump files wait, a source may be asked, no run is queued or running, the last
    one was queued more than EVERY ago."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import get_setting, set_setting

    now = time.time() if now is None else now
    with session_scope() as db:
        try:
            last = float(get_setting(db, AT) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if now - last < EVERY or active(db):
            return None
        set_setting(db, AT, now)  # looked at most once an hour, whatever it finds
        if not _any_source(db) or not candidates(db):
            return None
    return jobs.enqueue(JOB)


def queue_click(db: Session, comic_ids: list[int]) -> int:
    """The user's "Ask the AI" on Dump cards: tier 2, the AI asked again whatever the mode (not "off")."""
    from .. import jobs
    from .ai_fill import providers_for

    if not providers_for(db):
        raise ValueError(NO_AI)
    dumps = select(Library.id).where(Library.is_dump.is_(True))
    ids = list(db.scalars(select(Comic.id).where(Comic.id.in_(comic_ids), Comic.library_id.in_(dumps),
                                                  Comic.trashed.is_(False), Comic.missing.is_(False))))
    if not ids:
        raise LookupError(NOT_IN_DUMP)
    return jobs.enqueue(JOB, {"comic_ids": ids, "force_ai": True}, by_owner=True, dedupe=False)


def _used_today(db: Session) -> int:
    from ..settings_store import get_setting

    value = get_setting(db, USED) or {}
    if not isinstance(value, dict) or value.get("day") != date.today().isoformat():
        return 0
    try:
        return int(value.get("n") or 0)
    except (TypeError, ValueError):
        return 0


def _count_ai(db: Session) -> None:
    from ..settings_store import set_setting

    set_setting(db, USED, {"day": date.today().isoformat(), "n": _used_today(db) + 1})


# --- ComicVine ----------------------------------------------------------------------------------------------------

def _name(item: OrganizeItem | None, comic: Comic) -> str:
    return ((item.series if item else None) or comic.series_name or comic.title or Path(comic.file_name).stem).strip()


def _publisher_fits(publisher: str | None, volume: dict) -> bool:
    from .filename_parser import series_key

    theirs = series_key(((volume.get("publisher") or {}).get("name")) or "")
    ours = series_key(publisher or "")
    return bool(theirs and ours) and (theirs in ours or ours in theirs)


def probe(db: Session, cv, comic: Comic, item: OrganizeItem | None) -> dict:
    """The ComicVine search of a book-looking file: {"kind": comic|manga|None, "strong": bool, "volume": id,
    "name", "publisher", "year"} (``kind`` None: no volume of its name). Raises ComicVineError."""
    from .comicvine import _date_parts, _name_score, score_volume

    name = _name(item, comic)
    if not name:
        return {"kind": None}
    year = (item.year if item else None) or comic.year
    number = (item.number if item else None) or comic.number
    publisher = (item.publisher if item else None) or comic.publisher_name
    scored = sorted(((score_volume(v, series=name, year=year, publisher=publisher, number=number, collected=False), v)
                     for v in cv.search_volumes(name) or []), key=lambda t: -t[0])
    if not scored or scored[0][0] < 0.85 or _name_score(name, scored[0][1].get("name") or "") < 0.8:
        return {"kind": None, "name": name}
    volume = scored[0][1]
    strong = _publisher_fits(publisher, volume)
    if not strong and number and year and volume.get("id"):
        hit = cv.find_issue(volume["id"], number)
        if hit:
            issue_year, _month = _date_parts(hit.get("cover_date") or hit.get("store_date"))
            strong = issue_year is not None and abs(issue_year - int(year)) <= 1
    vol_publisher = (volume.get("publisher") or {}).get("name")
    kind = KIND_MANGA if ke.manga_publisher(db, vol_publisher) else "comic"
    return {"kind": kind, "strong": bool(strong), "volume": volume.get("id"), "name": volume.get("name"),
            "publisher": vol_publisher, "year": volume.get("start_year")}


# --- the AI -------------------------------------------------------------------------------------------------------

SYSTEM = (
    "You sort the files waiting in the inbox of a home library of comics, manga and books. From what is known about "
    "one file, say what it is: 'book' (prose: a novel, non-fiction, a textbook, a guide), 'comic' (a comic book, a "
    "graphic novel, a comic album, a collected edition), 'manga' (Japanese comics, also manhwa and manhua), "
    "'artbook' (a book of art or concept art) or 'magazine' (an issue of a periodical, or a special or "
    "bookazine a magazine publishes under its name). The file type says little: "
    "PDF and EPUB files hold all of them. 'confidence' 0..1 is how sure you are; null and a low confidence when "
    "you cannot tell. Answer with JSON matching the schema."
)
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "confidence"],
    "properties": {
        "kind": {"anyOf": [{"type": "string", "enum": list(ke.KINDS)}, {"type": "null"}]},
        "confidence": {"type": "number", "description": "0..1"},
    },
}


def facts(db: Session, comic: Comic, item: OrganizeItem | None) -> dict:
    """What the question sends: the database's knowledge of the file (no file read)."""
    from .books import file_ext
    from .isbn_lookup import SOURCES

    try:
        rel = Path(comic.path).relative_to(comic.library.path).parent.as_posix()
    except ValueError:
        rel = ""
    out: dict = {"file_name": comic.file_name, "folder": "" if rel == "." else rel,
                 "file_type": file_ext(comic.file_name).lstrip("."), "pages": comic.page_count or None}
    for key, value in (("title", (item.title if item else None) or comic.title),
                       ("series", (item.series if item else None) or comic.series_name),
                       ("number", (item.number if item else None) or comic.number),
                       ("year", (item.year if item else None) or comic.year),
                       ("publisher", (item.publisher if item else None) or comic.publisher_name)):
        if value not in (None, ""):
            out[key] = value
    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        creators = {}
    names = [n for role in ("author", "writer") for n in (creators.get(role) or [])] if isinstance(creators, dict) else []
    if names:
        out["authors"] = names[:4]
    if comic.pdf_page_chars is not None:
        out["pdf_text_characters_per_page"] = comic.pdf_page_chars
        out["pdf_pictures_per_page"] = comic.pdf_page_images
    if issn := comic.issn or ke.stored(comic).get("issn"):
        out["issn"] = issn
    if ke.grey_volume(comic):
        out["inside_pages"] = "black and white"
    if comic.isbn:
        out["isbn"] = comic.isbn
        from ..models import IsbnCache

        subjects: list[str] = []
        for source in SOURCES:
            row = db.get(IsbnCache, f"{source}:{comic.isbn}")
            try:
                payload = json.loads(row.payload) if row is not None else {}
            except ValueError:
                payload = {}
            if isinstance(payload, dict):
                subjects += [s for s in payload.get("subjects") or [] if isinstance(s, str)]
        if subjects:
            out["catalogue_subjects"] = list(dict.fromkeys(subjects))[:8]
    probe_answer = ke.stored(comic).get("comicvine")
    if isinstance(probe_answer, dict) and probe_answer.get("kind"):
        out["comicvine_volume_of_this_name"] = {k: probe_answer.get(k) for k in ("name", "publisher", "year")}
    return out


def ask(settings: dict, about: dict) -> dict:
    from .ai import _ask

    prompt = "What is this file?\n\n" + json.dumps(about, ensure_ascii=False, indent=1)
    return _ask(settings, prompt, None, SYSTEM, SCHEMA)


def answer_of(data) -> dict:
    kind = data.get("kind") if isinstance(data, dict) else None
    try:
        confidence = float(data.get("confidence") or 0) if isinstance(data, dict) else 0.0
    except (TypeError, ValueError):
        confidence = 0.0
    return {"kind": kind if kind in ke.KINDS else None, "confidence": round(max(0.0, min(1.0, confidence)), 2)}


# --- the job ------------------------------------------------------------------------------------------------------

def asks_when_unsure(db: Session, comic: Comic, decision: ke.Decision) -> bool:
    """The "unsure" mode asks the AI only where what is known leaves a doubt:

    * the votes argue: strong ones in conflict, weak ones of different kinds, a strong one with the file's own pages
      (``kind_evidence.argues``);
    * nothing strong speaks and the pages do not say what the file is (``pages_unclear``: a PDF or an EPUB of pictures);
    * a volume has the grey pages of a manga and is not on its way to Manga.

    One question per series: not when a file of the same name in the Dump was answered already (``_answered``). A
    novel full of text and a comic archive with nothing against it are not asked: they are their own evidence."""
    if decision.conflict:
        return True
    if decision.kind is not None:
        return ke.argues(comic, decision) and not _answered(db, comic)
    if ke.weak_disagree(ke.votes(db, comic)):
        return True
    if ke.pages_unclear(comic):
        return not _answered(db, comic)
    return ke.grey_volume(comic) and not _led(db, comic) and not _answered(db, comic)


def _led(db: Session, comic: Comic) -> bool:
    """The proposal goes to Manga already, or the series' other volumes lead it (the user's library or choice)."""
    from .organizer import series_lead

    item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
    library = db.get(Library, item.library_id) if item is not None and item.library_id else None
    if library is None:
        return False
    return library.kind == KIND_MANGA or series_lead(db, item, comic) is not None


def _answered(db: Session, comic: Comic) -> bool:
    """Another waiting file of the same series and type was asked about: this one is proposed for the kind the AI
    named, or the AI could not tell and would know no more about this one."""
    from .books import file_ext
    from .organizer import dump_series_mates

    item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
    library = db.get(Library, item.library_id) if item is not None and item.library_id else None
    if library is None:
        return False
    for mate in dump_series_mates(db, item, comic):
        vote = ke.ai_vote(mate) if file_ext(mate.file_name) == file_ext(comic.file_name) else None
        if vote is not None and (vote.strength != ke.STRONG or ke.family(vote.kind) == ke.family(library.kind)):
            return True
    return False


def awaiting(db: Session, comic: Comic, mode: str | None = None) -> bool:
    """A Dump file this job will still ask the AI about: what it is may change, so nothing reads its pages for a comic
    yet (``jobs.collected_ready``)."""
    if comic.kind_checked or comic.library is None or not comic.library.is_dump:
        return False
    from .ai_failures import resting

    mode = mode or ai_mode(db)
    if mode not in ("always", "unsure") or not ke.applies(comic):
        return False
    if ke.owner_chose(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))):
        return False
    if db.scalar(resting(JOB).where(AiFailure.item == str(comic.id))) is not None:
        return False  # refused twice: nothing waits a month for it
    return "ai" not in ke.stored(comic) and (mode == "always" or asks_when_unsure(db, comic, ke.decide(db, comic)))


def _book_looking(db: Session, item: OrganizeItem | None, comic: Comic) -> bool:
    library = db.get(Library, item.library_id) if item is not None and item.library_id else None
    return (library is not None and library.kind == KIND_BOOK) or comic.format == KIND_BOOK


def run(db: Session, ctx, params: dict | None = None) -> str:
    from .. import jobs
    from ..settings_store import get_setting
    from . import ai_failures, ai_usage
    from .ai import AIError, ProviderChain, ProviderUnavailable
    from .ai_fill import providers_for
    from .comicvine import ComicVine, ComicVineError, is_limit, is_off, is_unavailable
    from .organizer import propose

    params = params or {}
    clicked = bool(params.get("force_ai"))
    asked_ids = params.get("comic_ids")
    ids = jobs.rest_only(params, [int(i) for i in asked_ids] if asked_ids else candidates(db, ctx))
    mode = "always" if clicked else ai_mode(db)
    providers = providers_for(db) if mode in ("always", "unsure") else []
    if clicked and not providers:
        return NO_AI
    chain = ProviderChain(providers) if providers else None
    tries = ai_failures.Tries(db, JOB, chain)
    cv_on = comicvine_on(db)  # switched on: a file that wants it waits for the client when it cannot be asked now
    cv = ComicVine(get_setting(db, "comicvine_api_key")) if comicvine_ready(db) else None
    cv_left = CV_PER_RUN
    ai_left = None if clicked else max(0, AI_DAILY - _used_today(db))
    db.commit()
    ctx.update(total=len(ids), progress=0)
    decided = searched = ai_asked = changed = failed = 0
    moved: list[int] = []
    ai_stop = None

    def summary() -> str:
        n = jobs.tally(ctx, items=len(ids), decided=decided, searched=searched, asked=ai_asked, changed=changed,
                       failed=failed)
        text = (f"Dump kinds: {n['items']} files looked at, {n['decided']} decided already, {n['searched']} searched on "
                f"ComicVine, {n['asked']} asked the AI, {n['changed']} proposed again"
                + (f", {n['failed']} failed" if n["failed"] else ""))
        return text + (f"; the AI stopped: {ai_stop}" if ai_stop else "") + (chain.summary() if chain else "")

    def finish() -> None:
        """Also before the run steps aside: what follows the answers it got so far."""
        db.commit()  # enqueue() writes through its own connection
        jobs.queue_dump_refresh(moved)
        if jobs.collected_ready(db):  # comics that waited for this answer: their collected issues can be read now
            db.commit()
            jobs.enqueue("collected")

    for i, cid in enumerate(ids):
        if not clicked and jobs.held_by_pause(ctx):  # "Pause background work": the rest after the pause
            finish()
            jobs.enqueue(JOB)
            return f"{jobs.PAUSED_BACKGROUND}. {summary()}"
        jobs.yield_point(ctx, ids[i:], db, finish, {"items": i, "decided": decided, "searched": searched,
                                                    "asked": ai_asked, "changed": changed, "failed": failed})
        comic = db.get(Comic, cid)
        if comic is None or comic.trashed or comic.missing or comic.library is None or not comic.library.is_dump:
            continue
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
        if not clicked and (ke.owner_chose(item) or not ke.applies(comic)):
            continue
        ctx.update(progress=i, message=comic.file_name)
        stamp = jobs.file_stamp(db, comic, stat=False)  # nothing of the file is read: only its place counts
        decision = ke.decide(db, comic)
        found: dict = {}
        done = True
        has_cv = any(v.source == "comicvine" for v in ke.votes(db, comic))
        if cv_on and not has_cv and (decision.conflict or (decision.kind is None and _book_looking(db, item, comic))):
            if cv is not None and cv_left > 0:
                cv_left -= 1
                db.commit()  # ComicVine saves its cache through its own connection: nothing open here
                try:
                    found["comicvine"] = probe(db, cv, comic, item)
                    searched += 1
                except ComicVineError as exc:
                    db.rollback()
                    log.info("Dump kinds: ComicVine for %s: %s", comic.file_name, exc)
                    if is_off(exc) or is_limit(exc) or is_unavailable(exc) or "api key" in str(exc).lower():
                        cv = None  # the rest of this run asks nobody; these files are looked at again later
                        done = False
                    else:  # an answer about this search (not a passing state): not asked again
                        found["comicvine"] = {"kind": None}
            else:
                done = False  # paused, stopped or this run's searches used up: a later run
        if found.get("comicvine"):
            with db.no_autoflush:  # in memory for the decision below (no write open); written with the rest
                ke.store(comic, comicvine=found["comicvine"])
                decision = ke.decide(db, comic)
        if chain is not None and not clicked and get_setting(db, SETTING) in ("click", "off"):
            chain, ai_stop = None, "its switch was turned off"
        has_ai = "ai" in ke.stored(comic)
        want_ai = clicked or (mode == "always" and not has_ai) or (
            mode == "unsure" and not has_ai and asks_when_unsure(db, comic, decision))
        if want_ai and done and chain is not None:
            if ai_left is not None and ai_left <= 0:
                ai_stop = f"the daily limit of {AI_DAILY} AI questions is reached"
                done = False
            else:
                with db.no_autoflush:  # the ComicVine answer above is still only in memory
                    about = facts(db, comic, item)
                ai_usage.tag(comic_id=cid)
                chain.end_detour()
                db.rollback()  # nothing of this session stays open while the AI answers (the stored vote is redone)
                data, sent = None, False
                while True:
                    try:
                        data = ask(chain.settings, about)
                        chain.ok()
                        sent = True
                        break
                    except AIError as exc:
                        if isinstance(exc, ProviderUnavailable) and not chain.detouring and not chain.has_fallback():
                            chain.failed(exc)
                            ai_stop = f"{chain.label()} is unavailable ({exc})"
                            chain = None
                            break
                        action = chain.failed(exc)
                        if action == "retry":
                            continue
                        ctx.fail_item(cid, chain.item_error(exc))
                        sent = tries.failed(db, cid, exc)
                        chain.end_detour()
                        failed += 1
                        if action == "stop":
                            ai_stop = chain.stop_message(exc)
                            chain = None
                        break
                if sent and ai_left is not None:  # a question sent counts, whatever came back
                    ai_left -= 1
                    ai_failures.save(db, lambda: _count_ai(db), "Dump kinds: today's count")
                if data is None:
                    done = False
                else:
                    tries.answered(db, cid)
                    found["ai"] = answer_of(data) | {"at": int(time.time())}
                    ai_asked += 1
        elif want_ai and chain is None and mode in ("always", "unsure"):
            done = False  # the AI stopped for this run: asked next time
        elif not found and decision.kind is not None:
            decided += 1
        outcome: dict = {}

        def write(cid=cid, found=found, done=done, outcome=outcome) -> None:
            outcome.clear()
            row = db.get(Comic, cid)
            if row is None or row.trashed or row.missing or row.library is None or not row.library.is_dump:
                return
            before = db.scalar(select(OrganizeItem.library_id).where(OrganizeItem.comic_id == cid))
            if found:
                ke.store(row, **found)
            if done:
                row.kind_checked = True
            if found:
                with db.no_autoflush:
                    proposed = propose(db, row)
                outcome["moved"] = proposed.library_id != before
            db.flush()

        db.rollback()  # the in-memory vote above is written by ``write`` on a fresh read of the file
        try:
            with jobs.dump_write(db, comic, stamp) as current:
                if current:
                    jobs.write_retrying(db, write)
                db.commit()
        except OperationalError as exc:
            db.rollback()
            log.warning("Dump kinds: the answer for %s not saved: %s", cid, exc)
            ctx.fail_item(cid, str(exc))
            failed += 1
            continue
        if outcome.get("moved"):
            changed += 1
            moved.append(cid)
    ctx.update(progress=len(ids))
    finish()
    return summary()
