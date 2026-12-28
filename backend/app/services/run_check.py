"""AI + web check of series runs (0.50: confirm such cases with the AI before they are
filed as a series). The run rule (``library.volume_runs``, ``out_of_order``) catches what dates and numbers show; the AI with a
web search is asked about what they cannot: are these collected editions ONE series run, and if not, which runs
(name, start year, files)?

Two kinds of checks, one table (``RunCheck``), one question (``ask``: the two-step ``ai._ask_web``, the 0.44
``ai_frames`` runs schema, its answer cleaned by ``ai_frames.clean_runs``: joins only with ComicVine or a cited web
page):

* Dump frames (job ``dump_run_check``, AI lane, background): every frame of collected editions (TPB, omnibus, manga
  volume; at least two) with a lower volume dated much later (``library.out_of_order``: the user's rule only flags),
  a year spread above ``SPREAD_YEARS``, an unnumbered edition, titles that suggest different runs, or groups of files
  with no writer in common (``need_info``). A frame whose files all carry a start year (the user's, an applied split) is
  decided already. The answer is kept per frame with a ``fingerprint`` of what was asked; the Dump page shows a
  badge ("AI: one run" / "AI: N runs", sources) and a split as the 0.44 AI split proposal (an ``AiFrameSuggestion``
  with ``runs`` only, one click). Accepting a frame that needs a check and has none asks the user first
  (``unchecked_frames``: 428 without ``unchecked_ok``).
* Library series (job ``series_run_check``, background, at most every ``SERIES_EVERY``; ``series_run_check_owner``
  for the series page's "AI Assist"): series of collected editions that need a check by the same test and were not
  checked with their comics as they are now. The background never takes a series the user pinned, merged or joined
  (``Series.name_locked``) or whose start year they set (``year_locked_by`` "owner"): those only on demand. A series
  whose collected editions all came from a Dump frame checked as "one run" takes that answer without a question.
  Several runs: the series page shows the proposal and "Split" (``apply_split`` -> ``run_split.apply_groups``, the
  user decides).

0.63: "AI Assist" on a series page is the user's decision: a split the AI answers is applied by itself
(``auto_apply``: the "Split" path with its checks, under the Dump lock) and logged in the check
(``payload["_applied"]``) so one "Undo" puts every comic and series field back (``undo_split``); a run that cannot
be applied is listed with the reason. The background checks keep proposing only.

Both background jobs ask only providers that can search the web, count against their share of the daily web
searches (``web_search.JOB_SHARES``: ``dump_run_check``, ``series_run_check``), stop before a question when the share
is used up and come back after midnight (setting ``DUE``, ``queue_if_due``), and step aside for the user's AI jobs
(``YIELD_TO``). Switch: setting ``auto_ai_run_check``. Nothing here changes a proposal or a series by itself, except
the user's own "AI Assist" click on a series (0.63, above).
"""

import calendar
import hashlib
import json
import logging
import re
import time
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (
    KIND_COMIC,
    KIND_MANGA,
    VOLUME_FORMATS,
    AiFrameSuggestion,
    Comic,
    Job,
    Library,
    OrganizeItem,
    RunCheck,
    Series,
)
from . import ai_failures
from .ai_fill import TURNED_OFF
from .filename_parser import number_value, series_key

log = logging.getLogger(__name__)

JOB_FRAMES = "dump_run_check"
JOB_SERIES = "series_run_check"
JOB_OWNER = "series_run_check_owner"
JOBS = (JOB_FRAMES, JOB_SERIES, JOB_OWNER)
SETTING = "auto_ai_run_check"
DUE = "_run_check_due"  # epoch seconds after which the scheduler queues the background checks again (budget wait)
SERIES_AT = "_series_run_check_at"  # epoch seconds of the last background series pass
SERIES_EVERY = 6 * 3600
SPREAD_YEARS = 3  # library.ORDER_SLACK: a wider year spread among one frame's editions asks the AI
KINDS = (KIND_COMIC, KIND_MANGA)
MAX_FILES = 60  # ai_frames.MAX_FILES: one call
YIELD_TO = ("ai_fill", "dump_frame_ai", "reading_plan", "reading_plan_recalc", "tag_cleanup", "coverage_recalc_ai",
            JOB_OWNER, "plan_tie_ins", "story_dates_ai")
YIELDED = "Paused for another AI job; continues after it"
NOT_ON = "The AI check of series runs is switched off (Admin -> Metadata and AI)"
NO_WEB = "No switched-on AI provider can search the web (Admin -> Metadata and AI: Web search, then Test web search)"
BUDGET = "Today's web searches for this job are used up; it continues after midnight"
NO_AI = "No AI configured or switched on (Admin -> Metadata and AI)"
STALE = "The series changed since the AI looked at it: ask the AI again"
NO_SPLIT = "This AI answer does not split the series"
DECIDED = "This proposal was already decided"
UNCHECKED = "Some of these frames were not checked by the AI for series runs yet"
# 0.63 (AI Assist on a series replaces the result at once instead of opening a review window): the user's click
# applies the answer by itself (``auto_apply``), "Undo" takes the whole change back (``undo_split``)
AUTO_WAIT = 60  # seconds the user's AI job waits for the Dump lock before it leaves the split to the user's click
BUSY = "The library was busy (a scan or an accept) when the answer came: split it here"
NOTHING_TO_UNDO = "There is no applied AI change to undo"
ALREADY_UNDONE = "This change was undone already"
# why a frame or series needs the AI's word, in the order they are shown; "order" (0.50: the rule only flags):
# a lower volume dated more than ORDER_SLACK years after a higher one; "writers": the editions fall
# into groups with no writer in common (a hint only: Epic Collections, Masterworks and long runs change writers)
REASONS = ("order", "spread", "unnumbered", "titles", "writers", "ai_years")
# 0.64: reasons only the user settles (the Dump's "Start year", or their "AI Assist" on the frame):
# the background check, written for collected editions, never asks about them, and an accept asks the user first
# whether or not the background check can run
OWNER_REASONS = ("ai_years",)
# a manga has one numbering whatever the years of its volumes (docs/DEVELOPMENT.md, "Series runs"): twenty volumes
# always span more than SPREAD_YEARS, so these two say something only next to another reason
WEAK_FOR_MANGA = ("spread", "writers")
WRITER_ROLES = ("writer", "author")


# --- which frames and series need a check ---------------------------------------------------------------------

def _name(text: str | None) -> str:
    return re.sub(r"[\W_]+", "", re.sub(r"^\s*the\s+", "", (text or "").casefold()))


def writers_of(creators_json: str | None) -> dict[str, str]:
    """The writers (a book's authors) of one file: compared like ``library.comic_writers`` (case, spaces), shown as
    first written."""
    try:
        creators = json.loads(creators_json or "{}")
    except ValueError:
        return {}
    out: dict[str, str] = {}
    for role in WRITER_ROLES:
        for name in (creators.get(role) or []) if isinstance(creators, dict) else []:
            if isinstance(name, str) and name.strip():
                out.setdefault(" ".join(name.lower().split()), name.strip())
    return out


def writer_groups(entries: list[dict]) -> list[str]:
    """Groups of files with no writer in common, each as its main writers ("Jason Aaron" / "Nathan Edmondson"); []
    when there is one group or none. Files without writers count neither way."""
    named = [e["writers"] for e in entries if e.get("writers")]
    parent = list(range(len(named)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, names in enumerate(named):
        for key in names:
            if key in owner:
                parent[root(i)] = root(owner[key])
            else:
                owner[key] = i
    groups: dict[int, list[dict]] = {}
    for i, names in enumerate(named):
        groups.setdefault(root(i), []).append(names)
    if len(groups) < 2:
        return []
    out = []
    for members in sorted(groups.values(), key=len, reverse=True):
        counts: dict[str, int] = {}
        shown: dict[str, str] = {}
        for names in members:
            for key, name in names.items():
                counts[key] = counts.get(key, 0) + 1
                shown.setdefault(key, name)
        top = sorted(counts, key=lambda k: (-counts[k], k))[:2]
        out.append(" & ".join(shown[k] for k in top))
    return out


def need_info(entries: list[dict]) -> dict:
    """Why these editions need the AI's word: {"reasons": [REASONS...], "writers": [groups]}. ``entries``: dicts
    with number (value), year, format, name (the file's own series name), volume (ComicInfo Volume), writers
    (``writers_of``). The edition reasons count collected editions only (VOLUME_FORMATS), two or more of them; the
    writers count every entry given (a series' issues too)."""
    collected = [e for e in entries if e.get("format") in VOLUME_FORMATS]
    found: list[str] = []
    groups: list[str] = []
    if len(collected) >= 2:
        from .library import out_of_order

        dated = [(e.get("number"), e.get("year")) for e in collected if e.get("number") is not None and e.get("year")]
        if any(out_of_order(me, dated) for me in dated):
            found.append("order")
        years = [e["year"] for e in collected if e.get("year")]
        if years and max(years) - min(years) > SPREAD_YEARS:
            found.append("spread")
        if any(e.get("number") is None for e in collected):
            found.append("unnumbered")
        names = {_name(e.get("name")) for e in collected if e.get("name")}
        volumes = {e["volume"] for e in collected if e.get("volume") and e["volume"] >= 1930}
        if len(names) > 1 or len(volumes) > 1:
            found.append("titles")
        groups = writer_groups(entries)
        if groups:
            found.append("writers")
    return {"reasons": found, "writers": groups}


def _weighed(info: dict, kind: str | None) -> dict:
    """``need_info`` for a library of that kind: a manga is not asked about for ``WEAK_FOR_MANGA`` alone."""
    if kind == KIND_MANGA and not set(info["reasons"]) - set(WEAK_FOR_MANGA):
        info["reasons"] = []
    return info


def need_reason(entries: list[dict]) -> str | None:
    """The first reason of ``need_info``, or None."""
    reasons = need_info(entries)["reasons"]
    return reasons[0] if reasons else None


def _frame_entries(members: list[tuple[OrganizeItem, Comic]]) -> list[dict]:
    return [{"number": number_value(it.number), "year": it.year, "format": it.format, "name": c.series_name,
             "volume": c.volume, "writers": writers_of(c.creators_json)} for it, c in members]


def frame_info(members: list[tuple[OrganizeItem, Comic]], kinds: dict[int, str]) -> dict:
    """``need_info`` for a Dump frame going to Comics or Manga; nothing when every file already carries a start year
    (the user's, or a split they applied). Specials (extras from "Attachments") are no editions."""
    members = [(it, c) for it, c in members if not c.special]
    if not members or kinds.get(members[0][0].library_id) not in KINDS or all(it.run_year for it, _ in members):
        return {"reasons": [], "writers": []}
    info = _weighed(need_info(_frame_entries(members)), kinds.get(members[0][0].library_id))
    from .organizer import ai_years_unsure

    if ai_years_unsure(members):  # 0.64: years only the AI gave, no run evidence: the user picks the run
        info["reasons"].append("ai_years")
    return info


def owner_only(reasons: list[str]) -> bool:
    """0.64: every reason is one only the user settles (``OWNER_REASONS``)."""
    return bool(reasons) and all(r in OWNER_REASONS for r in reasons)


def frame_reason(members: list[tuple[OrganizeItem, Comic]], kinds: dict[int, str]) -> str | None:
    reasons = frame_info(members, kinds)["reasons"]
    return reasons[0] if reasons else None


def series_info(series: Series, comics: list[Comic]) -> dict:
    """``need_info`` of the collected editions, plus 0.64 the single issues' mixed-run evidence
    (``mixed_runs.evidence``: "repeats", "minis", "issue_order", ...; ``strong`` when it is clear)."""
    if series.library is None or series.library.kind not in KINDS:
        return {"reasons": [], "writers": [], "strong": False}
    from .mixed_runs import evidence

    info = need_info([{"number": c.number_value, "year": c.year, "format": c.format, "name": None,
                       "volume": c.volume, "writers": writers_of(c.creators_json)} for c in comics])
    mixed = evidence(series, comics)
    info["reasons"] += [r for r in mixed["reasons"] if r not in info["reasons"]]
    info["strong"] = mixed["strong"]
    info["mixed"] = mixed
    return _weighed(info, series.library.kind)


def series_reason(series: Series, comics: list[Comic]) -> str | None:
    reasons = series_info(series, comics)["reasons"]
    return reasons[0] if reasons else None


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, default=str).encode()).hexdigest()


def frame_fingerprint(members: list[tuple[OrganizeItem, Comic]]) -> str:
    """What the question was about: the files and what decides their runs (not the publisher)."""
    return _digest(sorted((it.id, series_key(it.series or ""), it.number, it.year, it.format, c.language,
                           c.file_name) for it, c in members))


def series_comics(db: Session, series: Series) -> list[Comic]:
    return list(db.scalars(select(Comic).where(
        Comic.series_id == series.id, Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None),
        Comic.special.is_(False)).order_by(Comic.id)))


def series_fingerprint(comics: list[Comic]) -> str:
    return _digest(sorted((c.id, c.number, c.year, c.format, c.title, c.language) for c in comics))


def background_ok(series: Series) -> bool:
    """The user's decisions are never second-guessed by the background check: not a series they pinned, merged or
    joined into, not one whose start year they set (on demand only)."""
    from .series_rules import OWNER

    return not series.name_locked and not (series.year_locked and series.year_locked_by == OWNER)


# --- switches -----------------------------------------------------------------------------------------------

def web_providers(db: Session) -> list[dict]:
    from .fill_after_ban import providers

    return providers(db)


def owner_providers(db: Session) -> list[dict]:
    """The user's "AI Assist": every switched-on provider (the web step where the provider can search)."""
    from .ai_fill import providers_for

    return providers_for(db)


def switched_on(db: Session) -> bool:
    from ..settings_store import get_setting

    return bool(get_setting(db, SETTING))


def available(db: Session) -> bool:
    """The background checks can run: switched on and a provider that can search the web."""
    return switched_on(db) and bool(web_providers(db))


# --- the frames -----------------------------------------------------------------------------------------------

def _kinds(db: Session) -> dict[int, str]:
    return dict(db.execute(select(Library.id, Library.kind)).all())


def frames(db: Session) -> dict[str, list[tuple[OrganizeItem, Comic]]]:
    """Every Dump frame (snapshot of the Dump page) with its waiting files, two or more of them."""
    from . import dump_cache
    from .ai_frames import members_of

    snap = dump_cache.snapshot(db)
    by_key: dict[str, list[int]] = {}
    for cid, key in snap.groups.items():
        if key and key.startswith("series|"):
            by_key.setdefault(key, []).append(cid)
    by_key = {k: v for k, v in by_key.items() if len(v) >= 2}
    ids = [cid for v in by_key.values() for cid in v]
    items: dict[int, int] = {}
    for n in range(0, len(ids), 900):
        items.update(db.execute(select(OrganizeItem.comic_id, OrganizeItem.id).where(
            OrganizeItem.comic_id.in_(ids[n:n + 900]))).all())
    out = {}
    for key, cids in by_key.items():
        members = members_of(db, [items[c] for c in cids if c in items])
        if len(members) >= 2:
            out[key] = members
    return out


def frames_to_check(db: Session) -> list[tuple[str, list, str, str]]:
    """(key, members, fingerprint, reason) of the frames that need a check and have no answer for what they are now."""
    kinds = _kinds(db)
    out = []
    for key, members in frames(db).items():
        reasons = frame_info(members, kinds)["reasons"]
        reasons = [r for r in reasons if r not in OWNER_REASONS]  # 0.64: not the background AI's question
        reason = reasons[0] if reasons else None
        if reason is None or len(members) > MAX_FILES:
            continue
        print_ = frame_fingerprint(members)
        if _row(db, "frame", print_) is None:
            out.append((key, members, print_, reason))
    return out


def _row(db: Session, kind: str, print_: str) -> RunCheck | None:
    return db.scalar(select(RunCheck).where(RunCheck.kind == kind, RunCheck.fingerprint == print_,
                                            RunCheck.status.in_(("pending", "ready")))
                     .order_by(RunCheck.id.desc()).limit(1))


def _check_dict(row: RunCheck | None) -> dict | None:
    if row is None:
        return None
    payload = json.loads(row.payload_json or "{}")
    runs = payload.get("runs") or []
    return {"id": row.id, "status": row.status, "verdict": row.verdict, "runs": len(runs),
            "sources": ((payload.get("web") or {}).get("sources") or []), "notes": payload.get("notes"),
            "suggestion_id": row.suggestion_id, "error": row.error,
            "checked_at": row.updated_at.isoformat() if row.updated_at else None}


def page_checks(db: Session, groups: dict[str, list[tuple[OrganizeItem, Comic]]]) -> dict[str, dict]:
    """For the frames of a Dump page: {frame key: {"needed": reason or None, "check": stored answer or None}} for the
    frames that need a check or have an answer. Stored data only."""
    kinds = _kinds(db)
    prints = {key: frame_fingerprint(m) for key, m in groups.items() if m}
    rows: dict[str, RunCheck] = {}
    values = list(set(prints.values()))
    for n in range(0, len(values), 900):
        for row in db.scalars(select(RunCheck).where(RunCheck.kind == "frame",
                                                     RunCheck.fingerprint.in_(values[n:n + 900]))
                              .order_by(RunCheck.id)):
            rows[row.fingerprint] = row  # the newest wins
    out = {}
    for key, members in groups.items():
        info = frame_info(members, kinds)
        row = rows.get(prints.get(key))
        if info["reasons"] or row is not None:
            out[key] = {"needed": info["reasons"][0] if info["reasons"] else None, "reasons": info["reasons"],
                        "writers": info["writers"], "check": _check_dict(row)}
    return out


def stamp(db: Session) -> str:
    """Changes when a check is stored or updated (the Dump page's ETag)."""
    return repr(db.execute(select(func.count(RunCheck.id), func.max(RunCheck.updated_at))).one())


def unchecked_frames(db: Session, item_ids: list[int]) -> list[str]:
    """0.50: the frames of these accepted files that need a check and have no answer yet (only while the check can
    run at all; 0.64: a frame with a user-only reason, ``OWNER_REASONS``, always): the accept asks the user first."""
    from . import dump_cache
    from .ai_frames import members_of

    can_check = available(db)
    comic_ids = set(db.scalars(select(OrganizeItem.comic_id).where(OrganizeItem.id.in_(list(item_ids)))))
    snap = dump_cache.snapshot(db)
    keys = {snap.groups.get(cid) for cid in comic_ids} - {None, ""}
    keys = {k for k in keys if k.startswith("series|")}
    if not keys:
        return []
    by_key: dict[str, list[int]] = {}
    for cid, key in snap.groups.items():
        if key in keys:
            by_key.setdefault(key, []).append(cid)
    kinds = _kinds(db)
    out = []
    for key, cids in by_key.items():
        ids = list(db.scalars(select(OrganizeItem.id).where(OrganizeItem.comic_id.in_(cids))))
        members = members_of(db, ids)
        reasons = frame_info(members, kinds)["reasons"] if len(members) >= 2 else []
        # 0.64: a user-only reason asks whether or not the background check can run; the others only while it can
        if not reasons or not (can_check or any(r in OWNER_REASONS for r in reasons)):
            continue
        row = _row(db, "frame", frame_fingerprint(members))
        if row is None or row.status != "ready":
            out.append(key)
    return out


# --- the question ---------------------------------------------------------------------------------------------

SYSTEM = (
    "You help catalogue a private comic and manga collection. The files given are collected editions (trade "
    "paperbacks, omnibuses, manga volumes) the app would keep as ONE series. Decide whether they really are one "
    "series run (one numbering that started in one year) or belong to several runs of the same name (the volume "
    "numbering started again, e.g. 'Punisher v01 (2023)' next to 'The Punisher v02 (2015)': two different runs). "
    "Look at the titles, years, what the books collect and the writers; use the web (publisher pages, ComicVine, "
    "League of Comic Geeks, Wikipedia) for evidence. same_run: true when they are one run, false when several, "
    "null when you cannot tell. When several, list the runs: name, start_year (the year the run's first issue came "
    "out), file_ids (every file in exactly one run), what they collect, evidence_url (a page from your web search "
    "that says so), and same_run_as_library_series_id only when the issues they collect belong to that library "
    "series (same start year). Each file lists its writers: different writers often mean different runs, but reprint "
    "lines (Epic Collections, Masterworks) and long runs change writers; use the web to confirm. "
    "Library series may also hold single issues (0.64): issue numbers restart with each run, so the same issue "
    "number twice with another volume ('v3' / 'v4') or with years far apart means two runs, not one. The "
    "'evidence' object lists what the file names and dates show (numbers held twice, issues out of order, the year "
    "span against the number range); never answer one run against strong evidence unless a web page says so. "
    "Never put 'Omnibus' (or 'Omnibus Edition') into a run's name: an omnibus belongs to the series of its trade "
    "paperbacks and its format says omnibus; a title that only contains the letters ('Venomnibus') stays. "
    "Never invent ids or years. Answer with JSON matching the schema."
)


def schema() -> dict:
    from .ai_frames import _nullable
    from .ai_frames import schema as frame_schema

    return {"type": "object", "additionalProperties": False, "required": ["same_run", "runs", "notes"],
            "properties": {
                "same_run": _nullable({"type": "boolean", "description": "true: one series run; false: several"}),
                "runs": frame_schema([])["properties"]["runs"],
                "notes": _nullable({"type": "string", "description": "One sentence: what the answer is based on"}),
            }}


class RunPlan:
    """Step 2 (the web search) always runs after step 1: the check is about evidence. Its answer replaces step 1's
    when it says one run or several (the search is what makes it count)."""

    @staticmethod
    def missing(answer) -> bool:
        return isinstance(answer, dict)

    @staticmethod
    def merge(first: dict, second: dict) -> tuple[dict, list[str]]:
        out = dict(first)
        if isinstance(second, dict) and isinstance(second.get("same_run"), bool):
            out.update(same_run=second["same_run"], runs=second.get("runs"),
                       notes=second.get("notes") or first.get("notes"))
            return out, ["runs"]
        return out, []


def ask(settings: dict, context: dict) -> dict:
    from .ai import _ask_web

    prompt = ("Are these files one series run, or several runs of the same name?\n\n"
              + json.dumps(context, ensure_ascii=False, separators=(",", ":")))
    return _ask_web(settings, prompt, None, SYSTEM, schema(), RunPlan())


MAX_SERIES_FILES = 250  # 0.64: files of one series in one question (issues and editions)


def asked_comics(series: Series, comics: list[Comic]) -> list[Comic]:
    """0.64: the comics a series question is about: its collected editions and, when the series holds single
    issues with mixed-run evidence, those issues too (at most MAX_SERIES_FILES, number order)."""
    from .mixed_runs import evidence

    volumes = [c for c in comics if c.format in VOLUME_FORMATS]
    if not evidence(series, comics)["reasons"]:
        return volumes
    issues = sorted((c for c in comics if c.format not in VOLUME_FORMATS),
                    key=lambda c: (c.number_value is None, c.number_value or 0, c.year or 0, c.id))
    return (volumes + issues)[:MAX_SERIES_FILES]


def series_context(db: Session, series: Series, comics: list[Comic]) -> dict:
    from .ai_frames import _collects, comicvine_start
    from .mixed_runs import evidence, prompt_evidence

    return {"library": {"name": series.library.name, "kind": series.library.kind},
            "series": {"name": series.name, "start_year": series.year,
                       "publisher": series.publisher.name if series.publisher else None,
                       "comicvine_start_year": comicvine_start(db, series)},
            "files": [{k: v for k, v in {"id": c.id, "file": c.file_name, "number": c.number, "year": c.year,
                                         "volume": c.volume, "format": c.format, "title": c.title,
                                         "language": c.language,
                                         "writers": list(writers_of(c.creators_json).values()) or None,
                                         **_collects(c)}.items() if v not in (None, "")}
                      for c in asked_comics(series, comics)],
            "evidence": prompt_evidence(evidence(series, comics)),
            "library_series": []}


def outcome(data: dict, members: list, cands: list[dict]) -> tuple[str, dict]:
    """(verdict, payload) from the AI's answer: "several" when ``clean_runs`` keeps a split, "one" when the AI says
    one run, else "unsure"."""
    from .ai_frames import _text, clean_runs
    from .web_search import web_of

    data = data if isinstance(data, dict) else {}
    web = web_of(data)
    runs = clean_runs(data, members, cands, web)
    verdict = "several" if runs else "one" if data.get("same_run") is True else "unsure"
    by_id = {getattr(it, "id", None): c for it, c in members}
    for run in runs or []:  # the writers of each proposed run, shown next to it ("Punisher (2023) · Jason Aaron")
        counts: dict[str, int] = {}
        shown: dict[str, str] = {}
        for fid in run.get("file_ids") or []:
            c = by_id.get(fid)
            for key, name in (writers_of(c.creators_json) if c is not None else {}).items():
                counts[key] = counts.get(key, 0) + 1
                shown.setdefault(key, name)
        run["writers"] = [shown[k] for k in sorted(counts, key=lambda k: (-counts[k], k))[:2]]
    return verdict, {"runs": runs if verdict == "several" else None,
                     "web": {"sources": web.get("sources") or []} if web else None,
                     "notes": _text(data.get("notes"), 300)}


# --- the jobs -------------------------------------------------------------------------------------------------

def next_day() -> float:
    from .ai_usage import today_start

    return calendar.timegm((today_start() + timedelta(days=1)).timetuple()) + 60


def _wait(db: Session, until: float) -> None:
    from ..settings_store import set_setting

    set_setting(db, DUE, until)
    db.commit()


def _float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def queue_if_due(now: float | None = None) -> list[int]:
    """The scheduler's check (every minute, database only): after a budget wait the background checks are queued
    again; the series pass at most every SERIES_EVERY."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import get_setting, set_setting

    now = time.time() if now is None else now
    queued = []
    with session_scope() as db:
        if not available(db):
            return []
        due = _float(get_setting(db, DUE))
        if due is not None and due > now:
            return []
        if due is not None:
            set_setting(db, DUE, None)
            queued.append(JOB_FRAMES)
        last = _float(get_setting(db, SERIES_AT)) or 0
        if now - last >= SERIES_EVERY or due is not None:
            set_setting(db, SERIES_AT, now)
            queued.append(JOB_SERIES)
    return [jobs.enqueue(job) for job in queued]


def queue_frames(db: Session) -> int | None:
    """After the Dump proposals (``dump_analyze``): frames that need a check, when the check can run."""
    from .. import jobs
    from ..settings_store import get_setting

    try:
        due = _float(get_setting(db, DUE))
        if not available(db) or (due is not None and due > time.time()):
            return None
    finally:
        db.commit()
    return jobs.enqueue(JOB_FRAMES)


def other_ai_waiting(db: Session, me: str) -> bool:
    return db.scalar(select(Job.id).where(Job.type.in_([j for j in YIELD_TO if j != me]),
                                          Job.status == "queued").limit(1)) is not None


def _answer(db: Session, chain, context: dict, ctx, ref, tries, print_: str) -> tuple[dict | None, dict | None,
                                                                                   str | None]:
    """(answer, settings used, stop message) asking down the provider chain. ``tries``: what this job could not get an
    answer about before, by fingerprint."""
    from .ai import AIError

    while True:
        settings = chain.settings
        try:
            data = ask(settings, context)
            chain.ok()
            tries.answered(db, print_)
            return data, settings, None
        except AIError as exc:
            action = chain.failed(exc)
            if action == "retry":
                continue
            if ctx is not None:
                ctx.fail_item(ref, chain.item_error(exc))
            tries.failed(db, print_, exc)
            chain.end_detour()
            if action == "stop" or chain.stopped:
                return None, None, chain.stop_message(exc)
            return None, None, ""


def _split_suggestion(db: Session, key: str, members, payload: dict, source: str) -> int:
    """The split as the 0.44 AI split proposal of the frame (one click on the Dump page)."""
    from .ai_frames import fingerprint

    row = AiFrameSuggestion(frame_key=key, item_ids_json=json.dumps(sorted(it.id for it, _ in members)),
                            fingerprint=fingerprint(key, members), status="ready", source=source,
                            payload_json=json.dumps({"series": None, "publisher": None, "library_series": None,
                                                     "files": {}, "notes": payload.get("notes"),
                                                     "web": None, "runs": payload["runs"], "run_check": True},
                                                    ensure_ascii=False))
    db.add(row)
    db.flush()
    return row.id


def run_frames(db: Session, ctx) -> str:
    """The ``dump_run_check`` job (AI lane). Commits per frame; nothing of the session is open while the AI answers."""
    from . import ai_usage

    with ai_usage.context(job=JOB_FRAMES):
        return _run_frames(db, ctx)


def _run_frames(db: Session, ctx) -> str:
    from .. import jobs
    from . import web_search
    from .ai import ProviderChain
    from .ai_frames import context as frame_context
    from .ai_frames import members_of

    if not switched_on(db):
        return NOT_ON
    chain_settings = web_providers(db)
    if not chain_settings:
        return f"Not run: {NO_WEB}"
    # refused twice: left alone for a month
    todo = ai_failures.ready(db, JOB_FRAMES, frames_to_check(db), ctx, key=lambda f: f[2])
    db.commit()
    chain = ProviderChain(chain_settings)
    tries = ai_failures.Tries(db, JOB_FRAMES, chain)
    ctx.update(total=len(todo), progress=0)
    counts = {"one": 0, "several": 0, "unsure": 0, "changed": 0}

    def summary() -> str:
        return (f"Run check of Dump frames: {counts['one']} one run, {counts['several']} several runs, "
                f"{counts['unsure']} unsure" + (f", {counts['changed']} changed meanwhile" if counts["changed"] else "")
                + f" (of {len(todo)})" + chain.summary())

    for n, (key, members, print_, reason) in enumerate(todo):
        if other_ai_waiting(db, JOB_FRAMES) or jobs.held_by_pause(ctx):  # 0.51: or the user's pause
            db.commit()
            jobs.enqueue(JOB_FRAMES)
            return f"{jobs.PAUSED_BACKGROUND if jobs.held_by_pause(ctx) else YIELDED}. {summary()}"
        if not switched_on(db):
            return f"{TURNED_OFF}. {summary()}"
        if not web_search.budget_left(db, JOB_FRAMES):
            _wait(db, next_day())
            return f"Waiting: {BUDGET}. {summary()}"
        ctx.update(progress=n, message=members[0][0].series)
        item_ids = [it.id for it, _ in members]
        context = frame_context(db, members)
        db.commit()
        data, settings, stop = _answer(db, chain, context, ctx, n, tries, print_)
        if data is None:
            if stop:
                return f"{stop}. {summary()}"
            continue
        if web_search.skipped() == web_search.BUDGET_SKIP:
            _wait(db, next_day())
            return f"Waiting: {BUDGET}. {summary()}"
        db.expire_all()
        now = members_of(db, item_ids)
        if len(now) != len(item_ids) or frame_fingerprint(now) != print_:
            counts["changed"] += 1
            continue
        verdict, payload = outcome(data, now, context["library_series"])
        payload["reason"] = reason
        source = f"run_check:{settings.get('_provider_id') or settings.get('ai_provider')}"
        row = RunCheck(kind="frame", frame_key=key, item_ids_json=json.dumps(sorted(item_ids)),
                       comic_ids_json=json.dumps(sorted(c.id for _, c in now)), fingerprint=print_, status="ready",
                       verdict=verdict, payload_json=json.dumps(payload, ensure_ascii=False), source=source)
        db.add(row)
        if verdict == "several":
            row.suggestion_id = _split_suggestion(db, key, now, payload, source)
        db.commit()
        counts[verdict] += 1
    ctx.update(progress=len(todo))
    return summary()


# --- library series -------------------------------------------------------------------------------------------

def series_to_check(db: Session) -> list[tuple[Series, list[Comic], str, str]]:
    """(series, comics, fingerprint, reason) of the library series the background may check now."""
    libs = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True), Library.kind.in_(KINDS))
    ids = list(db.scalars(select(Comic.series_id).where(
        Comic.library_id.in_(libs), Comic.format.in_(VOLUME_FORMATS), Comic.missing.is_(False),
        Comic.trashed.is_(False), Comic.book_id.is_(None), Comic.special.is_(False), Comic.series_id.is_not(None))
        .group_by(Comic.series_id).having(func.count(Comic.id) >= 2)))
    from .mixed_runs import flagged

    seen = set(ids)
    ids += [s.id for s, _, _ in flagged(db) if s.id not in seen]  # 0.64: series of single issues with mixed runs
    out = []
    for n in range(0, len(ids), 900):
        for series in db.scalars(select(Series).where(Series.id.in_(ids[n:n + 900]))):
            if not background_ok(series):
                continue
            comics = series_comics(db, series)
            reason = series_reason(series, comics)
            if reason is None:
                continue
            print_ = series_fingerprint(comics)
            latest = db.scalar(select(RunCheck).where(RunCheck.kind == "series", RunCheck.series_id == series.id)
                               .order_by(RunCheck.id.desc()).limit(1))
            if latest is not None and latest.fingerprint == print_ and latest.status in ("pending", "ready"):
                continue
            out.append((series, comics, print_, reason))
    return out


def _from_frame(db: Session, comics: list[Comic], frames_ready: list[RunCheck]) -> RunCheck | None:
    """A Dump frame checked as one run that held every collected edition of the series: its answer stands."""
    wanted = {c.id for c in comics if c.format in VOLUME_FORMATS}
    for row in frames_ready:
        if wanted <= set(json.loads(row.comic_ids_json or "[]")):
            return row
    return None


def run_series(db: Session, ctx, params: dict | None = None) -> str:
    """``series_run_check`` (background) and ``series_run_check_owner`` (the series page's "AI Assist": one series,
    any switched-on provider, the user's request)."""
    from . import ai_usage

    params = params or {}
    job = JOB_OWNER if params.get("series_id") else JOB_SERIES
    with ai_usage.context(job=job):
        return _run_series(db, ctx, params, job)


def _run_series(db: Session, ctx, params: dict, job: str) -> str:
    from .. import jobs
    from . import web_search
    from .ai import ProviderChain

    owner = job == JOB_OWNER
    if owner:
        row = db.get(RunCheck, params.get("check_id")) if params.get("check_id") else None
        series = db.get(Series, params["series_id"])
        if series is None:
            return "The series is gone"
        comics = series_comics(db, series)
        todo = [(series, comics, series_fingerprint(comics), series_reason(series, comics) or "owner")]
        chain_settings = owner_providers(db)
        if not chain_settings:
            if row is not None:
                row.status, row.error = "failed", NO_AI
                db.commit()
            return f"Not run: {NO_AI}"
    else:
        if not switched_on(db):
            return NOT_ON
        chain_settings = web_providers(db)
        if not chain_settings:
            return f"Not run: {NO_WEB}"
        todo = ai_failures.ready(db, JOB_SERIES, series_to_check(db), ctx, key=lambda s: s[2])
        row = None
    frames_ready = list(db.scalars(select(RunCheck).where(RunCheck.kind == "frame", RunCheck.status == "ready",
                                                          RunCheck.verdict == "one")))
    db.commit()
    chain = ProviderChain(chain_settings)
    tries = ai_failures.Tries(db, JOB_SERIES, chain)  # the user's own check of a series tells the background too
    ctx.update(total=len(todo), progress=0)
    counts = {"one": 0, "several": 0, "unsure": 0, "from_frame": 0, "changed": 0, "applied": 0, "not_applied": 0}

    def summary() -> str:
        return (f"Run check of library series: {counts['one']} one run, {counts['several']} several runs, "
                f"{counts['unsure']} unsure, {counts['from_frame']} from their Dump frame's check"
                + (f", {counts['changed']} changed meanwhile" if counts["changed"] else "")
                + (", split applied" if counts["applied"] else "")
                + (", split not applied" if counts["not_applied"] else "")
                + f" (of {len(todo)})" + chain.summary())

    for n, (series, comics, print_, reason) in enumerate(todo):
        series_id = series.id
        if not owner:
            if other_ai_waiting(db, job) or jobs.held_by_pause(ctx):  # 0.51: or the user's pause
                db.commit()
                jobs.enqueue(job)
                return f"{jobs.PAUSED_BACKGROUND if jobs.held_by_pause(ctx) else YIELDED}. {summary()}"
            if not switched_on(db):
                return f"{TURNED_OFF}. {summary()}"
            frame = _from_frame(db, comics, frames_ready)
            if frame is not None:
                db.add(RunCheck(kind="series", series_id=series_id, comic_ids_json=json.dumps([c.id for c in comics]),
                                fingerprint=print_, status="ready", verdict="one", source=f"frame:{frame.id}",
                                payload_json=json.dumps({"runs": None, "web": json.loads(frame.payload_json or "{}")
                                                         .get("web"), "notes": None, "reason": reason})))
                db.commit()
                counts["from_frame"] += 1
                continue
            if not web_search.budget_left(db, job):
                _wait(db, next_day())
                return f"Waiting: {BUDGET}. {summary()}"
        if owner and params.get("batch") and not web_search.budget_left(db, JOB_SERIES):
            # 0.64: "Fix all with AI" keeps to the series check's share of today's web searches
            if row is not None:
                row = db.get(RunCheck, row.id)
                row.status, row.error = "failed", BUDGET
                db.commit()
            return f"Waiting: {BUDGET}. {summary()}"
        ctx.update(progress=n, message=series.name)
        context = series_context(db, series, comics)
        members = [(SimpleNamespace(id=c.id), c) for c in asked_comics(series, comics)]  # 0.64: issues too
        strong = series_info(series, comics).get("strong", False)
        db.commit()
        data, settings, stop = _answer(db, chain, context, ctx, series_id, tries, print_)
        if data is None:
            if row is not None:
                row = db.get(RunCheck, row.id)
                row.status, row.error = "failed", (stop or "The AI did not answer")[:300]
                db.commit()
            if stop:
                return f"{stop}. {summary()}"
            continue
        if not owner and web_search.skipped() == web_search.BUDGET_SKIP:
            _wait(db, next_day())
            return f"Waiting: {BUDGET}. {summary()}"
        db.expire_all()
        series = db.get(Series, series_id)
        now = series_comics(db, series) if series is not None else []
        if series is None or series_fingerprint(now) != print_:
            counts["changed"] += 1
            if row is not None:
                row = db.get(RunCheck, row.id)
                row.status, row.error = "failed", STALE
                db.commit()
            continue
        verdict, payload = outcome(data, members, [])
        payload["reason"] = reason
        if verdict == "one" and strong:  # 0.64: shown next to the evidence, the user decides
            payload["against_evidence"] = True
        source = f"run_check:{settings.get('_provider_id') or settings.get('ai_provider')}"
        if row is None:
            row = RunCheck(kind="series", series_id=series_id)
            db.add(row)
        else:
            row = db.get(RunCheck, row.id)
        row.comic_ids_json = json.dumps([c.id for c in now])
        row.fingerprint, row.status, row.verdict, row.source, row.error = print_, "ready", verdict, source, None
        row.payload_json = json.dumps(payload, ensure_ascii=False)
        db.commit()
        if owner and params.get("auto_apply") and verdict == "several":
            applied = auto_apply(db, series_id, row.id, params.get("by"))
            counts["applied" if applied.get("series") else "not_applied"] += 1
        row = None if not owner else row
        counts[verdict] += 1
    ctx.update(progress=len(todo))
    return summary()


def request_series(db: Session, series: Series, by: str | None, *, auto_apply: bool = False,
                   batch: bool = False) -> RunCheck:
    """The series page's "AI Assist": a pending check and its job (user's request: also a pinned or merged series).
    ``auto_apply`` (0.63): the user's click: the job applies a split by itself when the answer comes."""
    from .. import jobs

    comics = series_comics(db, series)
    print_ = series_fingerprint(comics)
    row = db.scalar(select(RunCheck).where(RunCheck.kind == "series", RunCheck.series_id == series.id,
                                           RunCheck.status == "pending").order_by(RunCheck.id.desc()).limit(1))
    if row is not None and row.fingerprint == print_:
        return row
    row = RunCheck(kind="series", series_id=series.id, comic_ids_json=json.dumps([c.id for c in comics]),
                   fingerprint=print_, status="pending", by=by)
    db.add(row)
    db.commit()
    params = {"series_id": series.id, "check_id": row.id, "by": by} | ({"auto_apply": True} if auto_apply else {}) \
        | ({"batch": True} if batch else {})
    jobs.enqueue(JOB_OWNER, params, dedupe=False, by_owner=True)
    return row


def series_view(db: Session, series: Series) -> dict | None:
    """``GET /series/{id}`` ``run_check``: the newest check of the series (stored data only); 0.63: ``applied``, the
    newest AI split applied to this series (one click or "Split") with what it changed and whether it can be
    undone, and ``not_applied`` (why the user's click left the split to them)."""
    from . import series_rules

    row = db.scalar(select(RunCheck).where(RunCheck.kind == "series", RunCheck.series_id == series.id)
                    .order_by(RunCheck.id.desc()).limit(1))
    if row is None:
        return None
    comics = series_comics(db, series)
    asked = set(json.loads(row.comic_ids_json or "[]"))
    if asked and comics and asked.isdisjoint(c.id for c in comics):
        return None  # asked about none of its comics: another series that had this id (``series_ids``)
    payload = json.loads(row.payload_json or "{}")
    by_id = {c.id: c for c in comics}
    runs = []
    for r in payload.get("runs") or []:
        books = [by_id[i] for i in r.get("file_ids") or [] if i in by_id]
        runs.append({"name": r.get("name"), "start_year": r.get("start_year"), "collects": r.get("collects"),
                     "writers": r.get("writers") or [],
                     "evidence_url": r.get("evidence_url"), "comic_ids": [c.id for c in books],
                     "books": [{"id": c.id, "number": c.number, "year": c.year, "title": c.title,
                                "format": c.format} for c in books]})
    applied_row = db.scalar(select(RunCheck).where(
        RunCheck.kind == "series", RunCheck.series_id == series.id,
        RunCheck.payload_json.contains('"_applied"')).order_by(RunCheck.id.desc()).limit(1))
    applied = applied_view(db, applied_row) if applied_row is not None else None
    if applied is not None and applied["undone"] and applied_row.id != row.id:
        applied = None  # an old undone change: nothing to show
    return {"id": row.id, "status": row.status, "verdict": row.verdict, "runs": runs,
            "against_evidence": bool(payload.get("against_evidence")),
            "sources": (payload.get("web") or {}).get("sources") or [], "notes": payload.get("notes"),
            "stale": row.fingerprint != series_fingerprint(comics), "decided": row.decided, "error": row.error,
            "checked_at": row.updated_at.isoformat() if row.updated_at else None, "by": row.by,
            "splittable": series_rules.splittable(series, True), "applied": applied,
            "not_applied": payload.get("_auto")}


def _series_label(s: Series | None, fields: dict | None) -> dict:
    """{"id", "name", "year"} as the series is now, else as the log knew it."""
    if s is not None:
        return {"id": s.id, "name": s.name, "year": s.year}
    fields = fields or {}
    return {"id": None, "name": fields.get("name"), "year": fields.get("year")}


def applied_view(db: Session, row: RunCheck) -> dict | None:
    """What one applied AI split changed, for the series page's "Edit": every moved comic (from -> to) and every
    series it made or changed (field before -> after); skipped runs with the reason; after an Undo, the comics that
    could not go back."""
    from .run_split import LOG_FIELDS

    applied = json.loads(row.payload_json or "{}").get("_applied")
    if not isinstance(applied, dict) or not isinstance(applied.get("log"), dict):
        return None
    split_log = applied["log"]
    src = split_log.get("source") or {}
    source = _series_label(db.get(Series, src.get("id")), src.get("before"))
    source["id"] = src.get("id")
    targets = {}
    series_changes = []
    for entry in split_log.get("targets") or []:
        target = db.get(Series, entry["id"])
        label = _series_label(target, entry.get("after"))
        targets[entry["id"]] = label
        before, after = entry.get("before") or {}, entry.get("after") or {}
        fields = [] if entry.get("created") else [
            {"field": f, "before": before.get(f), "after": after.get(f)} for f in LOG_FIELDS
            if f in before and f in after and before[f] != after[f]]
        series_changes.append(label | {"created": bool(entry.get("created")), "fields": fields,
                                       "year_locked_by": after.get("year_locked_by")})
    moves = split_log.get("moves") or []
    comics = {c.id: c for c in db.scalars(select(Comic).where(Comic.id.in_([m[0] for m in moves])))} if moves else {}
    moved = []
    for cid, _from, to in moves:
        c = comics.get(cid)
        moved.append({"id": cid, "number": c.number if c else None, "title": c.title if c else None,
                      "year": c.year if c else None, "format": c.format if c else None,
                      "from": source, "to": targets.get(to) or {"id": to, "name": None, "year": None},
                      "here": c is not None and c.series_id == to})
    stays = applied.get("stays") or split_log.get("stays") or {}
    return {"check_id": row.id, "auto": bool(applied.get("auto")), "by": applied.get("by"), "at": applied.get("at"),
            "undone": bool(applied.get("undone_at")), "undone_at": applied.get("undone_at"),
            "stays": source | {"count": stays.get("count")},
            "made": [targets.get(m["id"], {"id": m["id"], "name": m.get("name"), "year": m.get("year")})
                     | {"count": m.get("count")} for m in applied.get("made") or []],
            "moves": moved, "series": series_changes, "skipped": applied.get("skipped") or [],
            "not_back": applied.get("not_back") or []}


def apply_split(db: Session, series: Series, check_id: int, *, by: str | None = None, auto: bool = False,
                skipped: list[dict] | None = None) -> dict:
    """The user's "Split" of an AI answer (0.63: also the one click of "AI Assist", ``auto``): every run but the
    one that stays moves to its own series (``run_split.apply_groups``, the user as decider). ValueError /
    run_split.PlanChanged when it cannot. What it changed is logged in the check (``payload["_applied"]``) for
    ``undo_split``; runs it could not apply go to ``skipped`` with the reason."""
    from ..models import utcnow
    from .run_split import PlanChanged, apply_groups

    skipped = skipped if skipped is not None else []
    row = db.get(RunCheck, check_id)
    if row is None or row.kind != "series" or row.series_id != series.id:
        raise LookupError("Not found")
    if row.decided:
        raise ValueError(DECIDED)
    payload = json.loads(row.payload_json or "{}")
    raw = [r for r in payload.get("runs") or [] if isinstance(r, dict)]
    if row.status != "ready" or row.verdict != "several" or len(raw) < 2:
        raise ValueError(NO_SPLIT)
    if row.fingerprint != series_fingerprint(series_comics(db, series)):
        raise PlanChanged(STALE)
    groups = [{"year": r.get("start_year"), "name": r.get("name"), "collects": r.get("collects"),
               "comic_ids": [i for i in r.get("file_ids") or [] if isinstance(i, int)]} for r in raw]
    out = apply_groups(db, series, groups, skipped)
    split_log = out.pop("log")
    row = db.get(RunCheck, check_id)
    payload = json.loads(row.payload_json or "{}")
    payload.pop("_auto", None)
    payload["_applied"] = {"auto": auto, "by": by, "at": utcnow().isoformat(), "log": split_log,
                           "made": out["series"], "stays": split_log.get("stays"), "skipped": skipped,
                           "undone_at": None}
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    row.decided = "split"
    log.info("Run check %s: split of series %s (id %s) applied%s by %s: %d run(s) moved, %d skipped",
                  check_id, series.name, series.id, " (one click)" if auto else "", by, len(out["series"]),
                  len(skipped))
    return out | {"skipped": skipped}


def auto_apply(db: Session, series_id: int, check_id: int, by: str | None) -> dict:
    """0.63: the user's "AI Assist" click applies the AI's split by itself when the answer comes (the AI lane job):
    ``apply_split`` under the Dump lock as the user, sidecars and ComicInfo.xml like the "Split" button. When it
    cannot (the lock did not come within AUTO_WAIT, the series is pinned by the user, changed meanwhile, ...) the
    answer stays a proposal with ``payload["_auto"]`` {"error", "skipped"}: the page says why and offers "Split"."""
    from ..models import utcnow
    from .run_split import locked_write

    skipped: list[dict] = []

    def work(session: Session) -> dict:
        series = session.get(Series, series_id)
        if series is None:
            raise LookupError("The series is gone")
        return apply_split(session, series, check_id, by=by, auto=True, skipped=skipped)

    try:
        out = locked_write(db, work, AUTO_WAIT)
        error = None if out is not None else BUSY
    except (LookupError, ValueError) as exc:
        out, error = None, str(exc)
    if error is None:
        return out
    row = db.get(RunCheck, check_id)
    if row is not None:
        payload = json.loads(row.payload_json or "{}")
        payload["_auto"] = {"error": error, "skipped": skipped, "at": utcnow().isoformat()}
        row.payload_json = json.dumps(payload, ensure_ascii=False)
        db.commit()
    log.info("Run check %s: the one-click split of series %s was not applied: %s", check_id, series_id, error)
    return {"series": [], "error": error, "skipped": skipped}


def undo_split(db: Session, series_id: int, check_id: int, by: str | None = None) -> dict:
    """0.63: "Undo" of an applied AI split (one click or "Split"), as one step (``run_split.undo_groups``): the
    comics back in the series they left, the series' and targets' names, years and locks as they were, the series
    it made gone. The check can be split again afterwards (``decided`` cleared)."""
    from ..models import utcnow
    from .run_split import undo_groups

    row = db.get(RunCheck, check_id)
    if row is None or row.kind != "series" or row.series_id != series_id:
        raise LookupError("Not found")
    payload = json.loads(row.payload_json or "{}")
    applied = payload.get("_applied")
    if not isinstance(applied, dict) or not isinstance(applied.get("log"), dict):
        raise ValueError(NOTHING_TO_UNDO)
    if applied.get("undone_at"):
        raise ValueError(ALREADY_UNDONE)
    out = undo_groups(db, applied["log"])
    applied["undone_at"] = utcnow().isoformat()
    applied["not_back"] = out["not_back"]
    row = db.get(RunCheck, check_id)
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    row.decided = None
    log.info("Run check %s: split of series %s undone by %s: %d comic(s) back, %d not", check_id, series_id, by,
                  out["back"], len(out["not_back"]))
    return out


def dismiss(db: Session, series: Series, check_id: int) -> None:
    row = db.get(RunCheck, check_id)
    if row is None or row.kind != "series" or row.series_id != series.id:
        raise LookupError("Not found")
    row.decided = row.decided or "dismissed"


def counts(db: Session) -> dict:
    """For the report and Diagnostics: frames and series a check would look at now (database only)."""
    kinds = _kinds(db)
    found = frames(db)
    frames_needing = sum(1 for m in found.values() if frame_reason(m, kinds))
    return {"frames": frames_needing, "frames_unchecked": len(frames_to_check(db)),
            "series": len(series_to_check(db))}

