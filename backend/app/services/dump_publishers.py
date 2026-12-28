"""Publishers of Dump frames, filled in the background (0.43): a Dump file whose proposal has no publisher
goes to "Unknown Publisher/<series>" on accept (often most Dump comics have none).

After ``dump_analyze`` has made its proposals, the job ``dump_publishers`` (AI lane) takes the frames whose
proposals still have no publisher, per target library, series key, language and run (``Frame``: the runs of one
name often have different publishers, so an answer is never used for another run or another language; one given
without the language or the run stays with the files it was given for, ``answer_for``):

1. the free sources once more: the publisher of the library series the files join (``organizer.run_publisher``), the
   publisher of the ComicVine volume the files are linked to (from the ComicVine cache only, never an API call);
2. then the AI, ``BATCH`` frames per call: series, year, format, language and a few file names; the answer is a
   publisher or null per frame ("null when unsure").

What it finds is written only into proposals with no publisher that the user did not edit, for every file of the
frame, canonicalised (``publishers.canonical``). It is remembered (``DumpPublisherAnswer``), so files that join
the frame later take it when they are proposed (``organizer.propose``), a re-analysis keeps it, and a frame the
AI was not sure about is not asked again until its series name (the key) changes. A publisher from the AI carries
``AI_PUBLISHER`` in the proposal's ``edited_json`` (like ``organizer.KEEP_LIBRARY``): the Dump card shows a small
"AI" hint; the user's own edit removes it. A frame whose question fails twice (the second time it is asked alone) is
left alone for a month (services/ai_failures.py). The job yields to the user's AI requests (``OWNER_AI_JOBS``) and does
nothing when the automatic AI is off or no provider is switched on.
"""

import hashlib
import json
import logging
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session, contains_eager

from ..models import (
    KIND_BOOK,
    KIND_COMIC,
    KIND_MANGA,
    Comic,
    DumpAction,
    DumpPublisherAnswer,
    Job,
    Library,
    OrganizeItem,
    Series,
    utcnow,
)
from . import ai_failures
from .publisher_list import is_non_publisher

log = logging.getLogger(__name__)

JOB = "dump_publishers"
AI_PUBLISHER = "publisher_ai"  # marker in OrganizeItem.edited_json: the publisher came from the AI
WEB_PUBLISHER = "publisher_web"  # 0.43: ... found by the AI's web search (with AI_PUBLISHER; sources kept on the answer)
BATCH = 30  # frames per AI call
FILES_SHOWN = 3  # file names per frame in the question
KINDS = (KIND_COMIC, KIND_MANGA)  # Books and Artbooks are filed by author, not by publisher
# 0.46: the AI step of "Recalculate coverage" is the user's request too (and steps aside for the others itself)
OWNER_AI_JOBS = ("dump_frame_ai", "reading_plan", "reading_plan_recalc", "tag_cleanup", "series_run_check_owner",
                 "plan_tie_ins")
AI_STEP_JOBS = OWNER_AI_JOBS + ("coverage_recalc_ai",
                                "story_dates_ai",  # "Date with AI" of an order by first publication
                                "audiobook_link_ai",  # "Find with AI" (book <-> audiobook)
                                "video_link_ai",  # the same for video courses
                                "dump_book_types",  # "Check the types of Dump books"
                                "pdf_epub_ai")  # 1.4: "Improve the structure with AI" of a PDF's EPUB copy
FREE_SOURCES = ("library", "comicvine")
NOT_AVAILABLE = "No AI configured or switched on, or the automatic AI is off (Admin -> Metadata and AI)"
YIELDED = "Paused for your AI request; continues after it"


# --- the frame and its fingerprint ------------------------------------------------------------------

def fingerprint(library_id: int | None, key: str, language: str | None, run_year: int | None = None) -> str:
    """``run_year``: the start year of the frame's run; None: one numbering (manga, collected editions) or no year
    known."""
    parts = [library_id, key, (language or "").lower()] + ([run_year] if run_year else [])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


Frame = tuple[int, str, str, int | None]  # target library, series key, language, start year of the run
Files = list[tuple[OrganizeItem, Comic]]


def frames_of(db: Session, pairs: list[tuple[OrganizeItem, Comic]]) -> dict[int, Frame]:
    """The frame of each proposal (comic id ->), as the Dump page groups them (``organizer.dump_group_keys``, asked once
    for all of them with the other files of their series). A file with no target library or no series yet has none."""
    from .organizer import _dump_siblings, _key_of, dump_group_keys, label_target, run_label

    pairs = [(it, c) for it, c in pairs if it.library_id and _key_of(it, c)]
    if not pairs:
        return {}
    rows = {c.id: (it, c) for it, c in _dump_siblings(db, pairs[0][1], {_key_of(it, c) for it, c in pairs})}
    rows |= {c.id: (it, c) for it, c in pairs}
    with db.no_autoflush:
        groups = dump_group_keys(db, list(rows.values()))
        out: dict[int, Frame] = {}
        for item, comic in pairs:
            group = groups[comic.id].split("|")
            target = label_target(run_label(groups[comic.id]))
            if target is not None and target[0] == "series":
                series = db.get(Series, target[1])
                year = series.year if series is not None else None
            else:
                year = target[1] if target is not None else None
            language = group[3] if len(group) > 3 else (comic.language or "").lower()
            out[comic.id] = (item.library_id, _key_of(item, comic), language, year)
    return out


def answer_for(rows: list[DumpPublisherAnswer], frame: Frame, comic: Comic) -> DumpPublisherAnswer | None:
    """The one of the kept answers of a series that is for this file of ``frame``, or None: to be asked.

    An answer that does not know the language, or the run of a frame that has one (as before answers were kept per run),
    is only for the files that were there when it was given: a later file may be another edition. A name goes before
    "not sure", the frame's own run before no run, the first answer before the later ones."""
    library_id, key, language, year = frame

    def meant(row: DumpPublisherAnswer) -> bool:
        if (row.library_id, row.series_key, row.language) != (library_id, key, language[:16]) \
                or row.run_year not in (year, None):
            return False
        return bool(row.language and row.run_year == year) or not comic.added_at or comic.added_at <= row.created_at

    return min((r for r in rows if meant(r)), default=None,
               key=lambda r: (not r.publisher, r.run_year != year, r.created_at))


def remembered(db: Session, item: OrganizeItem, comic: Comic) -> DumpPublisherAnswer | None:
    """The kept answer for this file (``answer_for``) when it names a publisher (organizer.propose), or None."""
    from .organizer import _key_of

    key = _key_of(item, comic)
    if not item.library_id or not key:
        return None
    with db.no_autoflush:
        rows = list(db.scalars(select(DumpPublisherAnswer).where(
            DumpPublisherAnswer.library_id == item.library_id, DumpPublisherAnswer.series_key == key,
            func.trim(DumpPublisherAnswer.publisher) != "")))
    if not rows:
        return None  # most files: no frame to work out
    return answer_for(rows, frames_of(db, [(item, comic)])[comic.id], comic)


def is_ai(source: str | None) -> bool:
    return bool(source) and source.startswith("ai:")


def edited_of(item: OrganizeItem) -> set[str]:
    return set(json.loads(item.edited_json or "[]"))


def mark(item: OrganizeItem, ai: bool, web: bool = False) -> None:
    """Sets or clears the "AI" hint of the proposal's publisher (``web``: it came from a web search)."""
    edited = edited_of(item)
    new = edited - {AI_PUBLISHER, WEB_PUBLISHER}
    if ai:
        new |= {AI_PUBLISHER} | ({WEB_PUBLISHER} if web else set())
    if new != edited:
        item.edited_json = json.dumps(sorted(new))


def sources_of(row: DumpPublisherAnswer | None) -> list[dict]:
    return json.loads(row.sources_json) if row is not None and row.sources_json else []


def publisher_sources(db: Session, item: OrganizeItem, comic: Comic) -> list[dict] | None:
    """0.43: the pages a web search cited for this proposal's publisher (the Dump card's hint), or None."""
    if WEB_PUBLISHER not in edited_of(item) or "publisher" in edited_of(item):
        return None
    return sources_of(remembered(db, item, comic))


def available(db: Session) -> bool:
    """"AI looks up Dump publishers" (``auto_ai_publishers``, 0.46: was the shared ``auto_ai``) is on and at
    least one provider is switched on."""
    from ..settings_store import get_setting
    from .ai_fill import providers_for

    return bool(get_setting(db, "auto_ai_publishers")) and bool(providers_for(db))


def _eligible(item: OrganizeItem, comic: Comic | None, trashing: set[int], waiting: set[int]) -> bool:
    return (comic is not None and item.status in ("proposed", "error") and not (item.publisher or "").strip()
            and "publisher" not in edited_of(item) and not comic.missing and not comic.trashed
            and comic.library is not None and comic.library.is_dump
            and comic.id not in trashing and comic.id not in waiting)


def frames(db: Session) -> dict[Frame, Files]:
    """The Dump proposals with no publisher the user did not edit, going to Comics or Manga, by frame.
    Not the accepted ones, nor the ones waiting for the trash or for a user's stored edit."""
    from .dump_actions import pending_trash

    trashing = pending_trash(db)
    waiting = set(db.scalars(select(DumpAction.comic_id)))
    targets = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True), Library.kind.in_(KINDS))
    dump = select(Library.id).where(Library.is_dump.is_(True))
    rows = db.execute(select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id)
                      .options(contains_eager(OrganizeItem.comic))  # one copy of the comic's columns (0.34)
                      .where(OrganizeItem.status.in_(("proposed", "error")),
                             (OrganizeItem.publisher == "") | OrganizeItem.publisher.is_(None),
                             OrganizeItem.library_id.in_(targets), Comic.library_id.in_(dump),
                             Comic.missing.is_(False), Comic.trashed.is_(False))
                      .order_by(OrganizeItem.id)).all()
    out: dict[Frame, Files] = {}
    open_ = [(item, comic) for item, comic in rows if _eligible(item, comic, trashing, waiting)]
    of = frames_of(db, open_)
    for item, comic in open_:
        if comic.id in of:
            out.setdefault(of[comic.id], []).append((item, comic))
    return out


def _answered(db: Session, found: dict[Frame, Files]) \
        -> tuple[list[tuple[Frame, DumpPublisherAnswer, Files]], dict[Frame, Files]]:
    """The files of these frames a kept answer is for (``answer_for``), by answer, and the others, still to be asked:
    one frame can hold both."""
    keys = sorted({key for _library, key, _language, _year in found})
    rows: dict[str, list[DumpPublisherAnswer]] = {}
    for i in range(0, len(keys), 500):
        for row in db.scalars(select(DumpPublisherAnswer).where(DumpPublisherAnswer.series_key.in_(keys[i:i + 500]))):
            rows.setdefault(row.series_key, []).append(row)
    answered: dict[tuple[Frame, int], tuple[Frame, DumpPublisherAnswer, Files]] = {}
    open_: dict[Frame, Files] = {}
    for frame, members in found.items():
        for item, comic in members:
            row = answer_for(rows.get(frame[1], []), frame, comic)
            files = open_.setdefault(frame, []) if row is None else \
                answered.setdefault((frame, row.id), (frame, row, []))[2]
            files.append((item, comic))
    return list(answered.values()), open_


def needs_work(db: Session) -> bool:
    """A frame with no publisher and no kept answer, or one whose kept publisher its files do not have yet, or
    (0.45) a null answer given without a web search, now that one is possible."""
    found = frames(db)
    if not found:
        return False
    answered, open_ = _answered(db, found)
    if any(row.publisher for _frame, row, _files in answered):
        return True
    resting = set(db.scalars(ai_failures.resting(JOB)))
    if any(fingerprint(*frame) not in resting for frame in open_):
        return True
    return any(row.unsure_reason and fingerprint(*frame) not in resting for frame, row, _files in answered) \
        and web_possible(db)


NO_WEB, NO_BUDGET = "no_web", "budget"  # DumpPublisherAnswer.unsure_reason


def web_possible(db: Session, chain: list[dict] | None = None) -> bool:
    """0.45: the provider the job asks first may search the web and this job's budget is not used up (never true
    for a chain that starts with a local model: such nulls are not asked again and again)."""
    from . import web_search
    from .ai_fill import providers_for

    chain = providers_for(db) if chain is None else chain
    return bool(chain) and web_search.allowed(chain[0]) and web_search.budget_left(db, job="dump_publishers")


def _why_no_web(settings: dict) -> str | None:
    """Why a null answer of this provider came without a search (None: it could search)."""
    from . import web_search

    if not web_search.allowed(settings):
        return NO_WEB
    return None if web_search.budget_left(job="dump_publishers") else NO_BUDGET


# --- the free sources -----------------------------------------------------------------------------------

def library_publisher(db: Session, members: list[tuple[OrganizeItem, Comic]]) -> str | None:
    """The publisher of the library series the frame's files join (``organizer.run_publisher``)."""
    from .organizer import run_publisher

    item, comic = members[0]
    return run_publisher(db, item, comic)


def comicvine_publisher(db: Session, members: list[tuple[OrganizeItem, Comic]]) -> str | None:
    """The publisher of the ComicVine volume(s) the frame's files are linked to, from the cache; None when the
    volumes are not cached or do not agree."""
    from .comicvine import cached_volume_publisher

    names = {cached_volume_publisher(db, v) for v in {c.cv_volume_id for _, c in members if c.cv_volume_id}}
    names.discard(None)
    return names.pop() if len(names) == 1 else None


def free_publisher(db: Session, members: list[tuple[OrganizeItem, Comic]]) -> tuple[str, str] | None:
    """(publisher, source) from the free sources, or None."""
    found = library_publisher(db, members)
    if found:
        return found, "library"
    found = comicvine_publisher(db, members)
    if found:
        return found, "comicvine"
    return None


# --- what the AI is told --------------------------------------------------------------------------------

def frame_context(n: int, members: list[tuple[OrganizeItem, Comic]], kinds: dict[int, str]) -> dict:
    item = members[0][0]
    years = [y for y in (it.year or c.year for it, c in members) if y]
    formats = Counter(it.format for it, _ in members if it.format and it.format != "unknown")
    out = {"id": n, "series": item.series or members[0][1].series_name,
           "library": kinds.get(item.library_id), "language": members[0][1].language,
           "year": min(years) if years else None,
           "format": formats.most_common(1)[0][0] if formats else None,
           "files": [c.file_name for _, c in members[:FILES_SHOWN]]}
    return {k: v for k, v in out.items() if v not in (None, "")}


def schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["frames"],
        "properties": {"frames": {"type": "array", "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "publisher", "source_url"],
            "properties": {
                "id": {"type": "integer"},
                "publisher": {"anyOf": [{"type": "string"}, {"type": "null"}],
                              "description": "The publisher of this edition, or null when unsure"},
                # 0.45: the page this entry's answer comes from (a web search's result), else null
                "source_url": {"anyOf": [{"type": "string"}, {"type": "null"}],
                               "description": "The web page that names this publisher, only one you searched; "
                                              "else null"},
            },
        }}},
    }


SYSTEM = (
    "You help catalogue a comic and manga collection. Each entry is one series of the user's unsorted Dump "
    "folder: its name, the target library (comic or manga), language, earliest year, format and a few file names. "
    "Name the publisher of that edition: the company that published these files in that language (a Polish "
    "edition is published by its Polish publisher, not the original one). 'known_publishers' lists the names the "
    "library already uses, most used first: when the publisher is one of them, answer with exactly that name. "
    "Otherwise use the publisher's usual short name. When you are not sure, answer null: a wrong publisher is "
    "worse than none. Answer for every id given, and only for them. Answer with JSON matching the schema."
)
KNOWN_SHOWN = 60  # 0.45: the library's publisher names in the question, most used first


def ask(settings: dict, entries: list[dict], known: list[str] | None = None) -> dict:
    """0.43: series the model answers null for may be looked up with a web search (one search call per batch,
    ``_web`` in the answer: the ids it filled). 0.45: ``known``: the library's publisher names to answer with."""
    from .ai import _ask_web
    from .web_search import ListPlan

    payload = {"series": entries} | ({"known_publishers": known[:KNOWN_SHOWN]} if known else {})
    prompt = "Name the publisher of each series.\n\n" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return _ask_web(settings, prompt, None, SYSTEM, schema(), ListPlan("frames", "publisher", ("source_url",)))


def entry_sources(data: dict, i: int, sources: list[dict]) -> list[dict]:
    """0.45: the pages behind entry ``i`` of a web-searched answer: its ``source_url`` when the search returned
    that page (like ``ai_frames.clean_runs``), else none. One search's pages are never put on every entry."""
    entries = data.get("frames") if isinstance(data, dict) else None
    url = next((e.get("source_url") for e in entries or [] if isinstance(e, dict) and e.get("id") == i), None)
    if not isinstance(url, str) or not url.strip():
        return []
    return [s for s in sources if isinstance(s, dict) and s.get("url") == url.strip()][:1]


def clean(db: Session, data: dict, ids: set[int], known: list[str] | None = None) -> dict[int, str | None]:
    """The answer per id asked: a canonical publisher name or None. Ids not asked are dropped; an id the AI left
    out counts as "not sure". 0.45: a name the library writes another way becomes the library's
    (``publishers.match_existing``: "IDW Publishing" -> "IDW", "Viz Media" -> "Viz")."""
    from .publishers import known_publishers, match_existing

    known = known_publishers(db) if known is None else known
    out: dict[int, str | None] = dict.fromkeys(ids)
    entries = data.get("frames") if isinstance(data, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), int) or entry["id"] not in ids:
            continue
        value = entry.get("publisher")
        value = " ".join(value.split())[:120] if isinstance(value, str) else ""
        if value and not is_non_publisher(value):  # "null", "Unknown", "n/a", "Self-published" (publisher_list)
            out[entry["id"]] = match_existing(db, value, known) or None
    return out


# --- writing --------------------------------------------------------------------------------------------

def remember(db: Session, frame: Frame, members: Files, publisher: str | None,
             source: str, sources: list[dict] | None = None, *, web: bool = False,
             unsure_reason: str | None = None) -> None:
    """Keeps a new answer. A name given while the language was unknown stays with its files: the answer for the files
    that came later is another row (its fingerprint only has to be free, ``answer_for`` reads the other columns)."""
    library_id, key, language, run_year = frame
    print_ = fingerprint(*frame)
    while (row := db.scalar(select(DumpPublisherAnswer).where(DumpPublisherAnswer.fingerprint == print_))) is not None \
            and row.publisher and not language:
        print_ = hashlib.sha256(print_.encode()).hexdigest()
    if row is None:
        row = DumpPublisherAnswer(fingerprint=print_)
        db.add(row)
    row.library_id, row.series_key, row.run_year = library_id, key, run_year
    row.language, row.series = language[:16], (members[0][0].series or "")[:255]
    row.created_at = utcnow()
    row.publisher, row.source = publisher, source
    # 0.43: a web answer keeps its pages (an empty list: searched, nothing cited); null: no web search
    row.sources_json = json.dumps(sources or [], ensure_ascii=False) if web else None
    row.unsure_reason = unsure_reason if publisher is None else None


def write(db: Session, frame: Frame, item_ids: list[int], publisher: str, source: str, web: bool = False) -> int:
    """The publisher into the frame's proposals that still have none and that the user did not edit (re-read
    under DUMP_LOCK: an accept, an edit or the trash may have come meanwhile). Returns how many changed."""
    from .dump_actions import pending_trash
    from .organizer import refresh_destination

    trashing = pending_trash(db)
    waiting = set(db.scalars(select(DumpAction.comic_id)))
    done = 0
    items = list(db.scalars(select(OrganizeItem).where(OrganizeItem.id.in_(item_ids))))
    for item in items:
        db.refresh(item)
    open_ = [(item, item.comic) for item in items if _eligible(item, item.comic, trashing, waiting)]
    of = frames_of(db, open_)
    for item, comic in open_:
        if of.get(comic.id) != frame:
            continue
        item.publisher = publisher
        target = db.get(Library, item.library_id) if item.library_id else None
        if target is not None and target.kind == KIND_BOOK:  # a book publisher, cleaned
            from .publishers import canonical

            item.publisher = canonical(db, publisher, book=True) or publisher
        mark(item, is_ai(source), web)
        refresh_destination(db, item)
        done += 1
    return done


def _write_frame(db: Session, frame: Frame, members: Files, publisher: str | None,
                 source: str, sources: list[dict] | None = None, *, web: bool = False,
                 unsure_reason: str | None = None, manga: list[int], kept: bool = False) -> int:
    """Remembers the answer (not a ``kept`` one: it stays as it was given) and writes it, in one short transaction
    under DUMP_LOCK (background work: a user's action waiting for the lock goes first). ``manga`` collects the comics
    of a frame on its way to Comics whose publisher publishes manga only: they are proposed again (``run``)."""
    from .. import locks
    from .kind_evidence import manga_publisher

    ids = [it.id for it, _ in members]
    target = db.get(Library, members[0][0].library_id)
    if target is not None and target.kind == KIND_COMIC and manga_publisher(db, publisher):
        manga.extend(comic.id for _, comic in members)
    db.commit()  # never wait for the lock with a write open
    with locks.background_hold():
        if not kept:
            remember(db, frame, members, publisher, source, sources, web=web, unsure_reason=unsure_reason)
        done = write(db, frame, ids, publisher, source, web) if publisher else 0
        db.commit()
    return done


def owner_ai_waiting(db: Session) -> bool:
    return db.scalar(select(Job.id).where(Job.type.in_(AI_STEP_JOBS), Job.status == "queued").limit(1)) is not None


# --- the job --------------------------------------------------------------------------------------------

def run(db: Session, ctx) -> str:
    """The ``dump_publishers`` job. A series whose publisher turns out to publish manga only is proposed again at the
    end (``organizer._found_manga_publisher`` moves it to Manga)."""
    from .. import jobs

    manga: list[int] = []
    message = _find(db, ctx, manga)
    db.commit()  # enqueue() writes through its own connection
    jobs.queue_dump_refresh(manga)
    return message


def _find(db: Session, ctx, manga: list[int]) -> str:
    """Database only; no write transaction is open while the AI answers."""
    from .. import jobs
    from .ai import AIError, ProviderChain
    from .ai_fill import TURNED_OFF, providers_for, turned_off

    if not available(db):
        return NOT_AVAILABLE
    off = turned_off(db, ctx, "auto_ai_publishers")
    answered, found = _answered(db, frames(db))
    filled = from_free = from_kept = asked = unsure = failed = 0
    retry_unsearched = web_possible(db)  # 0.45: nulls given without a web search are asked once more
    # kept answers whose files do not have them yet (proposed before the answer, a lost write): no call
    for frame, row, members in answered:
        if row.publisher:
            from_kept += _write_frame(db, frame, members, row.publisher, row.source, web=row.sources_json is not None,
                                      manga=manga, kept=True)
        elif row.unsure_reason and retry_unsearched:
            found.setdefault(frame, []).extend(members)
    # the free sources once more
    todo: list[str] = []
    asking = {fingerprint(*frame): frame for frame in found}
    for print_, frame in asking.items():
        free = free_publisher(db, found[frame])
        if free:
            from_free += _write_frame(db, frame, found[frame], free[0], free[1], manga=manga)
        else:
            todo.append(print_)
    db.commit()
    chain = ProviderChain(providers_for(db))
    todo = ai_failures.ready(db, JOB, todo, ctx)  # refused twice: left alone for a month
    tries = ai_failures.Tries(db, JOB, chain)
    kinds = dict(db.execute(select(Library.id, Library.kind)).all())
    from .publishers import known_publishers

    known = known_publishers(db)  # 0.45: the names the library uses, for the question and the answers
    # a frame whose question failed before is asked alone: one refused name does not cost the others their answer
    fresh = [p for p in todo if p not in tries.known]
    parts = [fresh[i:i + BATCH] for i in range(0, len(fresh), BATCH)] + [[p] for p in todo if p in tries.known]
    ctx.update(total=len(todo), progress=0)

    def summary() -> str:
        return (f"Publishers: {filled} files from the AI ({asked} series asked, {unsure} not sure), "
                f"{from_free} from the library or ComicVine, {from_kept} from earlier answers"
                + (f", {failed} AI calls failed" if failed else "") + chain.summary())

    for n, part in enumerate(parts):
        if owner_ai_waiting(db) or jobs.held_by_pause(ctx):  # the user's AI request goes first (0.51: or the
            db.commit()  # user paused background work); this job continues after it
            jobs.enqueue("dump_publishers")
            return f"{jobs.PAUSED_BACKGROUND if jobs.held_by_pause(ctx) else YIELDED}. {summary()}"
        if off():
            return f"{TURNED_OFF}. {summary()}"
        ctx.update(progress=sum(map(len, parts[:n])), message=found[asking[part[0]]][0][0].series)
        entries = [frame_context(i, found[asking[p]], kinds) for i, p in enumerate(part)]
        db.commit()  # reads only so far: nothing of this session stays open while the model thinks
        try:
            while True:
                settings = chain.settings
                no_web = _why_no_web(settings)  # 0.45: why a null of this call came without a search
                try:
                    data = ask(settings, entries, known)
                    chain.ok()
                    break
                except AIError as exc:
                    if chain.failed(exc) != "retry":
                        raise
        except AIError as exc:
            ctx.fail_item(n, chain.item_error(exc))
            for print_ in part:
                tries.failed(db, print_, exc)
            chain.end_detour()
            failed += 1
            if chain.stopped:
                return f"{chain.stop_message(exc)} ({summary()})"
            continue
        answers = clean(db, data, set(range(len(part))), known)
        source = f"ai:{settings.get('_provider_id') or settings.get('ai_provider')}"
        web = data.get("_web") if isinstance(data, dict) and isinstance(data.get("_web"), dict) else {}
        from_web = set(web.get("fields") or [])
        for i, print_ in enumerate(part):
            tries.answered(db, print_)
            asked += 1
            publisher = answers.get(i)
            unsure += publisher is None
            searched = str(i) in from_web and publisher is not None
            filled += _write_frame(db, asking[print_], found[asking[print_]], publisher, source,
                                   entry_sources(data, i, web.get("sources") or []) if searched else None,
                                   web=searched,
                                   unsure_reason=no_web if publisher is None else None, manga=manga)
    ctx.update(progress=len(todo))
    return summary()
