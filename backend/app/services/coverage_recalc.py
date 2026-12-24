"""0.46: "Recalculate coverage" (series page, admin): the job ``coverage_recalc`` refreshes the "collects"
lists (``Comic.collected_json`` / ``collected_status``) of the series' collected editions (``COLLECTED_FORMATS``).

Per edition, the first source that names issues wins:

1. the indicia: the ``collected`` job's ``collected.find_in_file`` (PDF text layer, OCR of the first/last pages);
2. only when that found nothing: the AI, the 0.43/0.45 two-step ``ai._ask_web`` (the model, then its web search
   when it left the list empty or was unsure). Ranges of another title are kept: the coverage map leaves them out
   by itself (``coverage._belongs``), and they tell that the book belongs to another run (``contents``). Only a story
   arc keeps nothing but its own title's; the pages the search cited go to ``Comic.collected_sources_json``;
3. ComicVine last, only with the global switch "Use ComicVine automatically" (``comicvine.automatic``): the
   job runs over many editions, so it counts as automatic although a user clicked it, and its client is an
   automatic one (the ``ComicVineOff`` guard). Through the same path as the coverage editor's "From ComicVine"
   (``collected.from_comicvine``: the linked issue's text).

By default only editions without a list (status pending/failed, or an empty list); ``redo`` reads the others again
too. Never a list a user edited (status "manual", a lock on "collected", a story arc's own .txt list). With
``redo``, an edition whose sources find nothing keeps its old list.

Two jobs. Phase 1, ``coverage_recalc``: main lane, tier 2 (the user's request), the indicia
only; it reads pages for the OCR like ``collected`` and changes no file of the collection (the sidecar is rewritten,
as by every metadata change). The editions it left without a list go to phase 2, ``coverage_recalc_ai`` (AI lane,
queued at the end of phase 1 only when there are such editions and an AI provider is on): the AI step, then
ComicVine. Without an AI provider phase 1 asks ComicVine itself. Phase 2 steps aside for the user's own AI requests,
not for ``ai_fill`` (``owner_ai_waiting``). Both write one summary, ``Series.coverage_recalc_json``: phase 1 stores
it with ``ai_pending``, phase 2 adds its counts and ``ai_done`` (``last_run`` tells the page whether the AI step still
runs). Neither is in ``AUTO_RESUME``: a restart would ask the AI (and its paid web search) again for editions already
done; the user presses the button again instead.
"""

import json
import logging
from collections import Counter
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import COLLECTED_FORMATS, FMT_STORY_ARC, Comic, Job, Library, Series, utcnow
from .collected import AI, AI_WEB, IssueRange, from_comicvine, ranges_to_json
from .coverage import _belongs
from .filename_parser import number_value

log = logging.getLogger(__name__)

JOB = "coverage_recalc"
MIN_CONFIDENCE = 0.6  # an AI answer under it is "not known" (and asks for the web search, WebPlan)
MAX_RANGES = 40
OCR_SOURCES = ("ocr", "pdf_text", "pages")  # read from the file
OWNER_SOURCES = ("manual", "txt")  # typed by a user; a story arc's own .txt list (services/story_arc.py)
NO_LIST = ("pending", "failed", "na")


# --- which editions -------------------------------------------------------------------------------------------

def editions_query(series_id: int):
    """The series' collected editions the coverage map counts: library files (not the Dump, not a switched-off
    library), not missing or in the trash, not a special, not a book's other file."""
    return (select(Comic)
            .where(Comic.series_id == series_id, Comic.format.in_(COLLECTED_FORMATS), Comic.missing.is_(False),
                   Comic.trashed.is_not(True), Comic.special.is_not(True), Comic.book_id.is_(None),
                   Comic.library_id.in_(select(Library.id).where(Library.is_dump.is_(False),
                                                                 Library.enabled.is_not(False))))
            .order_by(Comic.number_value, Comic.id))


def owner_list(comic: Comic) -> bool:
    """A list a user made: never read again by an automatic source, not even with "redo"."""
    locked = json.loads(comic.locked_fields_json or "[]")
    return comic.collected_status == "manual" or comic.collected_source in OWNER_SOURCES or "collected" in locked


def has_list(comic: Comic) -> bool:
    return comic.collected_status not in NO_LIST and bool(json.loads(comic.collected_json or "[]"))


def wanted(comic: Comic, redo: bool) -> bool:
    return not owner_list(comic) and (redo or not has_list(comic))


def plan(db: Session, series: Series) -> dict:
    """What the button would do (the confirm dialog): editions without a list, with one ("redo" reads them again),
    and user-made lists (never touched). Database only."""
    out = {"editions": 0, "without": 0, "with": 0, "owner": 0}
    for c in db.scalars(editions_query(series.id)):
        out["editions"] += 1
        out["owner" if owner_list(c) else "with" if has_list(c) else "without"] += 1
    out["last"] = last_run(series, db)
    return out


# --- the AI -----------------------------------------------------------------------------------------------------

SYSTEM = (
    "You help catalogue a private comic collection. The entry is one collected edition (a TPB, an omnibus or a "
    "story arc) of the series named in 'series'. List the single issues it reprints as ranges: the title of the "
    "issues' series as printed on them (e.g. 'Saga'), the first and the last issue number, and the year that "
    "series started when you know it. One range per run of consecutive issues of one series. The edition's volume "
    "number, title, year, publisher, ISBN and file name tell which book it is. Include only issues you are sure "
    "this very edition collects; when you are not sure, answer an empty list: a wrong list is worse than none. "
    "Answer with JSON matching the schema."
)


def schema() -> dict:
    from .ai import _nullable

    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["ranges", "confidence"],
        "properties": {
            "ranges": {"type": "array", "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "start", "end", "year"],
                "properties": {
                    "title": {"type": "string", "description": "The issues' series title, e.g. 'Saga'"},
                    "start": {"type": "string", "description": "First issue number, e.g. '1'"},
                    "end": _nullable({"type": "string", "description": "Last issue number; null for one issue"}),
                    "year": _nullable({"type": "integer", "description": "Start year of the issues' series"}),
                },
            }},
            "confidence": {"type": "number", "description": "0..1: how sure you are of the whole list"},
        },
    }


def question(comic: Comic, series_name: str) -> str:
    from .ai import _context

    context = json.loads(_context(comic))
    context.get("known_metadata", {}).pop("collected", None)  # the list asked for: never the old one as a hint
    payload = {"series": series_name, "edition": context}
    return ("Which single issues does this collected edition reprint?\n\n"
            + json.dumps(payload, ensure_ascii=False, indent=1))


def ask(settings: dict, comic: Comic, series_name: str) -> dict:
    """One question (step 2 with the web search when step 1 left the list empty or was unsure)."""
    from .ai import _ask_web, _cover_jpeg, sends_cover
    from .web_search import WebPlan

    cover = _cover_jpeg(comic) if sends_cover(settings) else None  # 0.46: this provider's switch
    return _ask_web(settings, question(comic, series_name), cover, SYSTEM, schema(),
                    WebPlan(("ranges",), min_confidence=MIN_CONFIDENCE))


def _number(value) -> str | None:
    text = str(value if value is not None else "").strip().lstrip("#").strip()
    return text if text and number_value(text) is not None else None


def clean(data, series_name: str, story_arc: bool) -> tuple[list[IssueRange], int, int]:
    """The answer's ranges, how many were dropped (unusable, or a story arc's of another title) and how many of the kept
    ones are of another title than the series'. An answer under MIN_CONFIDENCE gives none."""
    if not isinstance(data, dict):
        return [], 0, 0
    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    items = data.get("ranges") if isinstance(data.get("ranges"), list) else []
    if confidence < MIN_CONFIDENCE:
        return [], len(items), 0
    out: list[IssueRange] = []
    dropped = other = 0
    seen = set()
    for r in items[:MAX_RANGES]:
        if not isinstance(r, dict):
            dropped += 1
            continue
        title = str(r.get("title") or "").strip()[:200] or series_name
        start, end = _number(r.get("start")), _number(r.get("end"))
        own = _belongs(title, series_name, exact=story_arc)
        if start is None or story_arc and not own:
            dropped += 1
            continue
        if end is not None and (end == start or number_value(end) < number_value(start)):
            end = None
        year = r.get("year") if isinstance(r.get("year"), int) and 1900 <= r.get("year") <= 2100 else None
        key = (title.casefold(), start, end)
        if key in seen:
            continue
        seen.add(key)
        other += not own
        out.append(IssueRange(title=title, start=start, end=end, year=year))
    return out, dropped + max(0, len(items) - MAX_RANGES), other


# --- the job ----------------------------------------------------------------------------------------------------

AI_JOB = "coverage_recalc_ai"  # phase 2 (AI lane): the AI + web step for the editions the indicia left without a list
YIELDED = "Paused for your AI request; continues after it"


def comicvine_on(settings: dict) -> bool:
    """ComicVine may be asked by this job: a key and the global switch "Use ComicVine automatically"
    (``comicvine.automatic``). A run over many editions is automatic work although a user started it; the client
    is an automatic one too (``ComicVine(key)``, not ``manual=True``), so its guard (``ComicVineOff``) also stops a
    request when the switch goes off while the job runs."""
    from .comicvine import automatic

    return bool(settings.get("comicvine_api_key") and automatic(settings))


class _Cv:
    """ComicVine for one run: the last source of an edition, only with ``comicvine_on``; stopped for the rest of the
    run by a ban, a rejected key, the daily limit or the switch going off."""

    def __init__(self, settings: dict):
        from .comicvine import ComicVine

        self.key = settings.get("comicvine_api_key")
        self.client = ComicVine(self.key) if comicvine_on(settings) else None
        self.note: str | None = None

    def ask(self, comic: Comic, ctx) -> tuple | None:
        from .comicvine import ComicVineError, ComicVineKeyRejected, ComicVineLimit, ComicVineOff, stopped
        from .library import comicvine_applies

        if self.client is None or not (comic.cv_issue_id or comic.cv_volume_id) or not comicvine_applies(comic):
            return None
        if stopped(self.key):
            self.client, self.note = None, "ComicVine is paused"
            return None
        try:
            ranges, sentence = from_comicvine(self.client, comic)
        except (ComicVineLimit, ComicVineKeyRejected, ComicVineOff) as exc:  # never asked again in this run
            self.client, self.note = None, str(exc)
            return None
        except ComicVineError as exc:
            ctx.fail_item(comic.id, f"ComicVine: {exc}")
            return None
        return ("comicvine", ranges, sentence, None) if ranges else None


def summary(counts: Counter) -> str:
    got = counts["ocr"] + counts["ai"] + counts["comicvine"]
    text = (f"{got} editions got a list: OCR {counts['ocr']}, AI {counts['ai']}, ComicVine {counts['comicvine']}; "
            f"still unknown {counts['unknown']}")
    if counts["kept"]:
        text += f"; {counts['kept']} kept their list"
    if counts["dropped"]:
        text += f"; {counts['dropped']} AI ranges dropped"
    if counts["other"]:
        text += f"; {counts['other']} AI ranges of other series"
    return text


COUNTS = ("ocr", "ai", "comicvine", "unknown", "kept", "dropped", "other")


def _save(db: Session, ctx, comic: Comic, stamp, found, *, redo: bool, final: bool, counts: Counter,
          error: BaseException | None = None, seen: list | None = None) -> None:
    """Writes one edition's outcome and counts it. ``found``: (source, ranges, sentence, cited pages) or None;
    ``final``: no later source will be asked (phase 1 hands the edition to the AI step otherwise: then only an
    unreadable file or an ISBN of the indicia is written, and nothing is counted)."""
    from .. import jobs
    from . import contents_text
    from . import isbn as isbn_svc
    from .library import save_sidecar

    if found is None and not final and error is None and not seen:
        return  # nothing to write yet: the AI step decides

    def write() -> None:
        if error is not None:
            jobs.note_unreadable(comic, error, "collected")
        elif seen:
            contents_text.keep(db, comic, seen)
        if found is not None:
            source, ranges, sentence, sources = found
            comic.collected_status = "found"
            comic.collected_json = json.dumps(ranges_to_json(ranges), ensure_ascii=False)
            comic.collected_raw, comic.collected_source = sentence, source
            comic.collected_sources_json = json.dumps(sources, ensure_ascii=False) if sources else None
        elif final and (comic.collected_status in NO_LIST or not has_list(comic)):
            comic.collected_status = "failed"
        isbn_svc.apply_indicia(comic, seen or [])
        db.flush()
        save_sidecar(db, comic)

    with jobs.dump_write(db, comic, stamp) as current:
        if not current or not wanted(comic, redo):
            return  # a user edited the list while the sources were asked: theirs stays
        had = has_list(comic)
        try:
            jobs.write_retrying(db, write)
        except Exception as exc:  # noqa: BLE001 - still locked after the waits: tried again on a retry
            log.warning("Coverage of %s not saved: %s", comic.path, exc)
            ctx.fail_item(comic.id, str(exc))
            return
    if found is not None:
        counts["ocr" if found[0] in OCR_SOURCES else "ai" if found[0] in (AI, AI_WEB) else found[0]] += 1
    elif final:
        counts["kept" if had else "unknown"] += 1


def _chain(db: Session, lang: str):
    from .. import settings_store
    from .ai import AIError, ProviderChain

    try:
        return ProviderChain(settings_store.provider_chain(db, None, lang))
    except AIError:
        return None  # no AI configured or every provider switched off: OCR and ComicVine only


def run(ctx, params: dict) -> str:
    """Phase 1, the job ``coverage_recalc`` (main lane, tier 2): the indicia (OCR) of every edition that needs a
    list. With an AI provider, the editions it left without a list go to phase 2 (``AI_JOB``, AI lane), queued at the
    end only when there are such editions; without one ComicVine is asked here, last."""
    from .. import jobs, settings_store
    from ..db import session_scope
    from .collected import find_in_file, own_name
    from .pages import page_names

    redo = bool(params.get("redo"))
    lang = params.get("lang") or "en"
    with session_scope() as db:
        series = db.get(Series, params.get("series_id"))
        if series is None:
            return "The series no longer exists"
        series_id = series.id
        s = settings_store.all_settings(db)
        rows = list(db.scalars(editions_query(series_id)))
        if params.get("comic_ids"):  # a retry of the failed ones
            only = set(params["comic_ids"])
            rows = [c for c in rows if c.id in only]
        ids = jobs.rest_only(params, [c.id for c in rows if wanted(c, redo)])
        ctx.update(total=len(ids), progress=0)
        ai_on = _chain(db, lang) is not None
        cv = _Cv(s)
        counts: Counter = Counter()
        for_ai: list[int] = list(params.get("for_ai") or [])  # of the run before a stop
        db.commit()
        for i, cid in enumerate(ids):
            try:  # tier 2: only when the app stops
                jobs.yield_point(ctx, ids[i:], db, done={**{k: counts[k] for k in COUNTS}, "editions": i})
            except jobs.JobYielded as exc:
                exc.params["for_ai"] = for_ai
                raise
            comic = db.get(Comic, cid)
            if comic is None or not jobs._fresh(db, comic) or not wanted(comic, redo):
                continue  # gone, or a user edited its list meanwhile
            ctx.update(progress=i, message=comic.file_name)
            stamp = jobs.file_stamp(db, comic)
            db.commit()  # nothing of this session stays open during the OCR or ComicVine

            found = error = None
            seen: list[str] = []
            # the indicia (never a file the app could not read before: unreadable.readable())
            if comic.error is None and comic.read_stamp is None and not comic.read_pending:
                if not jobs.file_there(ctx, db, comic):
                    continue  # its disk is away: nothing is said about it, and no AI is paid instead of the indicia
                try:
                    ranges, sentence, source = find_in_file(
                        Path(comic.path), page_names(comic), comic.page_count, s["ocr_langs"],
                        bool(s["ocr_enabled"]), seen, own=own_name(comic))
                except Exception as exc:  # noqa: BLE001 - one file; the other sources may still know it
                    error, ranges, sentence, source = exc, [], None, None
                    if not jobs.file_there(ctx, db, comic, exc):
                        continue
                if ranges:
                    found = (source or "ocr", ranges, sentence, None)
            if found is None and ai_on:
                for_ai.append(cid)  # phase 2 asks the AI, then ComicVine
            elif found is None:
                found = cv.ask(comic, ctx)  # no AI: ComicVine is the last source here
            _save(db, ctx, comic, stamp, found, redo=redo, final=found is not None or not ai_on, counts=counts,
                  error=error, seen=seen)
            if error is not None:
                log.warning("Coverage: reading %s failed: %s", comic.path, error)
        ctx.update(progress=len(ids))
        n = jobs.tally(ctx, **{k: counts[k] for k in COUNTS}, editions=len(ids))
        counts, ai_job = Counter({k: n[k] for k in COUNTS}), None
        series = db.get(Series, series_id)
        if series is not None:  # stored before phase 2 is queued: its counts join this summary when it ends
            series.coverage_recalc_json = json.dumps({
                "at": utcnow().isoformat() + "Z", "job_id": getattr(ctx, "job_id", None), "redo": redo,
                "editions": n["editions"], **{k: counts[k] for k in COUNTS}, "comicvine_on": comicvine_on(s),
                "ai_pending": len(for_ai), "ai_job_id": None,
            })
        db.commit()
        if for_ai:
            ai_job = jobs.enqueue(AI_JOB, {"series_id": series_id, "redo": redo, "lang": lang, "comic_ids": for_ai,
                                           "parent": getattr(ctx, "job_id", None)}, by_owner=True)  # the user's
            series = db.get(Series, series_id)
            last = last_run(series) if series is not None else None
            if last is not None and last.get("job_id") == getattr(ctx, "job_id", None) and not last.get("ai_job_id"):
                last["ai_job_id"] = ai_job
                series.coverage_recalc_json = json.dumps(last)
                db.commit()
    text = summary(counts) + (f" ({cv.note})" if cv.note else "")
    if for_ai:
        text += f"; the AI step for {len(for_ai)} editions follows (job {ai_job})"
    return text


def owner_ai_waiting(db: Session) -> bool:
    """The user's own AI requests go first (the rule of ``dump_publishers``). Not ``ai_fill``: the automatic fill of
    new comics can keep the lane for hours and queues itself again, and this step is the user's request for one
    series, which the series page shows as still running."""
    from .dump_publishers import OWNER_AI_JOBS

    return db.scalar(select(Job.id).where(Job.type.in_(OWNER_AI_JOBS), Job.status == "queued").limit(1)) is not None


def _note_ai(db: Session, series_id: int, parent, **values) -> None:
    """Updates the summary phase 1 stored, only when it is still the run this phase belongs to (pressing the button
    again starts a new summary)."""
    series = db.get(Series, series_id)
    last = last_run(series) if series is not None else None
    if last is None or last.get("job_id") != parent:
        return
    for k in COUNTS:
        last[k] = int(last.get(k) or 0) + int(values.pop(k, 0) or 0)
    last.update(values)
    series.coverage_recalc_json = json.dumps(last)
    db.commit()


def run_ai(ctx, params: dict) -> str:
    """Phase 2, the job ``coverage_recalc_ai`` (AI lane): per edition phase 1 handed over, the AI two-step
    ``_ask_web`` (the model, then its web search when it left the list empty or was unsure), then ComicVine last
    (``comicvine_on``). Steps aside for the user's own AI requests (``owner_ai_waiting``): queued again behind them
    with the editions left and the counts so far. At the end its counts join phase 1's summary."""
    from .. import jobs, settings_store
    from ..db import session_scope
    from . import ai_usage
    from .ai import AIError

    redo = bool(params.get("redo"))
    lang = params.get("lang") or "en"
    parent = params.get("parent")
    counts: Counter = Counter({k: int(v) for k, v in (params.get("done") or {}).items() if k in COUNTS})
    with session_scope() as db:
        series = db.get(Series, params.get("series_id"))
        if series is None:
            return "The series no longer exists"
        series_id, series_name = series.id, series.name
        s = settings_store.all_settings(db)
        ids = [int(x) for x in params.get("comic_ids") or []]
        chain = _chain(db, lang)
        cv = _Cv(s)
        db.commit()
        ctx.update(total=len(ids), progress=0)
        for i, cid in enumerate(ids):
            if owner_ai_waiting(db):
                again = jobs.enqueue(AI_JOB, {**{k: v for k, v in params.items() if k != "done"},
                                              "comic_ids": ids[i:], "done": dict(counts)}, by_owner=True)
                _note_ai(db, series_id, parent, ai_job_id=again)
                return f"{YIELDED}. {summary(counts)}"
            comic = db.get(Comic, cid)
            if comic is None or not jobs._fresh(db, comic) or comic.series_id != series_id or comic.trashed \
                    or comic.missing or not wanted(comic, redo):
                continue  # gone, moved to another series, or a user edited its list meanwhile
            ctx.update(progress=i, message=comic.file_name)
            stamp = jobs.file_stamp(db, comic, stat=False)  # the AI lane reads no file of the collection
            story_arc = comic.format == FMT_STORY_ARC
            db.commit()  # nothing of this session stays open while the AI answers

            found = None
            while chain is not None and not chain.stopped:
                settings = chain.settings
                try:
                    with ai_usage.context(job=AI_JOB, comic_id=cid):  # the usage rows name the edition
                        data = ask(settings, comic, series_name)
                    chain.ok()
                except AIError as exc:
                    if chain.failed(exc) == "retry":
                        continue
                    ctx.fail_item(cid, f"AI: {exc}")
                    break
                ranges, dropped, other = clean(data, series_name, story_arc)
                counts["dropped"] += dropped
                counts["other"] += other
                web = data.get("_web") if isinstance(data, dict) and isinstance(data.get("_web"), dict) else None
                if ranges:
                    searched = bool(web and "ranges" in (web.get("fields") or []))
                    provider = settings.get("_provider_label") or settings.get("ai_provider")
                    found = (AI_WEB if searched else AI, ranges, f"AI ({provider})",
                             (web.get("sources") or []) if searched else None)
                break
            if found is None:
                found = cv.ask(comic, ctx)  # ComicVine last, only with the switch on
            _save(db, ctx, comic, stamp, found, redo=redo, final=True, counts=counts)
        ctx.update(progress=len(ids))
        _note_ai(db, series_id, parent, **{k: counts[k] for k in COUNTS}, ai_pending=0, ai_done=True,
                 ai_at=utcnow().isoformat() + "Z")
    text = summary(counts) + (f" ({cv.note})" if cv.note else "") + (chain.summary() if chain else "")
    return f"AI step: {text}"


def active_job(db: Session, series_id: int) -> int | None:
    """A queued or running phase 1 or 2 of this series (the button does not start a second run meanwhile)."""
    for job_id, params_json in db.execute(select(Job.id, Job.params_json).where(
            Job.type.in_((JOB, AI_JOB)), Job.status.in_(("queued", "running")))):
        try:
            if json.loads(params_json or "{}").get("series_id") == series_id:
                return job_id
        except ValueError:
            continue
    return None


def last_run(series: Series, db: Session | None = None) -> dict | None:
    """The stored summary; with ``db``, also whether the AI step still runs (``ai_running``) or stopped before it
    ended (``ai_stopped``: cancelled, failed, or a restart; phase 2 is not resumed on its own)."""
    try:
        last = json.loads(series.coverage_recalc_json) if series.coverage_recalc_json else None
    except ValueError:
        return None
    if not isinstance(last, dict):
        return None
    if db is not None and last.get("ai_pending") and not last.get("ai_done"):
        status = db.scalar(select(Job.status).where(Job.id == last["ai_job_id"])) if last.get("ai_job_id") \
            else "queued"  # phase 1 is just queueing it
        last["ai_running"] = status in ("queued", "running")
        last["ai_stopped"] = not last["ai_running"]
    return last
