"""AI proposals for a whole Dump frame (0.37): one AI call per frame instead of one per file.

A frame is one ``organizer.dump_group_keys`` partition (target library + series key + language + run). The job
``dump_frame_ai`` (AI lane) sends the frame's file names, folders, what the files' own metadata says (ComicInfo,
file name) and the library series that could be this one, and gets back a frame-level series and publisher and
per-file number, year and format. The answer is stored (``AiFrameSuggestion``) until the frame changes (the
``fingerprint`` of its members' proposals) or the user decides. Nothing reaches a Dump proposal here: the user
accepts the whole frame or single files (``apply``), which goes through the same ``dump_actions`` path as a frame
edit (``check_dump_edit``: format per library, the book confirmation), each file as its own edit (``alone``), so a
change never travels past the files of the frame. The AI is never asked about the library or the language and
its answer can change neither: one file = one language, and frames never merge on its say."""

import hashlib
import json
import logging
import re
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import (
    FMT_ATTACHMENT,
    FMT_BOOK,
    FMT_STORY_ARC,
    FMT_UNKNOWN,
    KIND_ARTBOOK,
    KIND_BOOK,
    AiFrameSuggestion,
    Comic,
    Library,
    OrganizeItem,
    Series,
    formats_for_kind,
    utcnow,
)
from .book_types import ORDER_RULE
from .filename_parser import bare_line, series_key, strip_omnibus

log = logging.getLogger(__name__)

MAX_FILES = 60  # files per AI call (a local model's context is small); 0.56: a larger frame is asked in batches
MAX_FRAME_FILES = 400  # 0.56: the most files one frame may send to the AI (cost bound; 7 calls)
MAX_CANDIDATES = 12
LIVE = ("pending", "ready", "failed")
FRAME_CHANGED = "The frame changed since the AI looked at it: ask the AI again"
NOT_ONE_FRAME = "These files are not one frame of the Dump any more: reload the page"
TOO_MANY = "Too many files for the AI in one frame (at most 400): split the frame"  # MAX_FRAME_FILES


class FrameError(ValueError):
    pass


# --- the frame and its fingerprint ------------------------------------------------------------------

def members_of(db: Session, item_ids: list[int]) -> list[tuple[OrganizeItem, Comic]]:
    """The frame's files still waiting in the Dump (accepted, trashed or gone ones are left out), in id order."""
    from .dump_actions import pending_trash

    trashing = pending_trash(db)
    items = db.scalars(select(OrganizeItem).where(OrganizeItem.id.in_(list(item_ids or [])))
                       .order_by(OrganizeItem.id)).all()
    return [(i, i.comic) for i in items if i.comic is not None and i.status not in ("queued", "applied", "trashed")
            and i.comic_id not in trashing and not i.comic.trashed and not i.comic.missing]


def frame_key(db: Session, members: list[tuple[OrganizeItem, Comic]]) -> str:
    """The one Dump frame these files make on the Dump page now; FrameError when they are not one frame."""
    from . import dump_cache

    if not members:
        raise FrameError(NOT_ONE_FRAME)
    groups = dump_cache.snapshot(db).groups
    keys = {groups.get(c.id) for _, c in members}
    if len(keys) != 1 or None in keys:
        raise FrameError(NOT_ONE_FRAME)
    return keys.pop()


def fingerprint(key: str, members: list[tuple[OrganizeItem, Comic]]) -> str:
    """Changes with any edit of the frame's proposals or a file joining or leaving it: the stored answer is then
    stale (not shown, never applied)."""
    rows = sorted((i.id, i.library_id, i.series, i.publisher, i.number, i.year, i.format, c.language, c.file_name,
                   i.run_year)
                  for i, c in members)
    return hashlib.sha256(json.dumps([key, rows], ensure_ascii=False, default=str).encode()).hexdigest()


def _ids(row: AiFrameSuggestion) -> list[int]:
    return [int(i) for i in json.loads(row.item_ids_json or "[]")]


_KEPT_APART = re.compile(r"~[\d.]+$")


def _bare(key: str) -> str:
    parts = (key or "").split("|")
    if parts[0] == "series" and len(parts) > 4:
        parts[4] = _KEPT_APART.sub("", parts[4])
    return "|".join(parts)


def same_frame(key: str, stored: str) -> bool:
    """0.46: a frame key as stored by 0.44 named a new run "o<year>"; 0.45 added the library runs it is kept apart
    from ("o<year>~<id>.<id>"), which also changes when the library's runs change. The files and their proposals
    (the fingerprint) decide whether an answer still fits, not that suffix."""
    return key == stored or _bare(key) == _bare(stored)


def fresh_key(db: Session, row: AiFrameSuggestion) -> str | None:
    """The frame's key now when the stored answer still fits it (same files, same proposals), else None."""
    members = members_of(db, _ids(row))
    if len(members) != len(_ids(row)):
        return None
    try:
        key = frame_key(db, members)
    except FrameError:
        return None
    if same_frame(key, row.frame_key) and fingerprint(row.frame_key, members) == row.fingerprint:
        return key
    return None


def is_fresh(db: Session, row: AiFrameSuggestion) -> bool:
    return fresh_key(db, row) is not None


# --- what the AI is told ----------------------------------------------------------------------------

def allowed_formats(library: Library | None) -> list[str]:
    """Formats the AI may propose for the target library: never a story arc (only the file name or the user
    makes one), never "book" outside Books/Artbooks (that would send the file to another library)."""
    kind = library.kind if library is not None else None
    out = [f for f in formats_for_kind(kind) if f not in (FMT_STORY_ARC, FMT_UNKNOWN)]
    if kind not in (KIND_BOOK, KIND_ARTBOOK):
        out = [f for f in out if f != FMT_BOOK]
    return out


def candidates(db: Session, members: list[tuple[OrganizeItem, Comic]]) -> list[dict]:
    """Library series this frame could join: the one the first file joins on accept, ComicVine volume matches and
    series whose names share the frame's longest word, in the target library only."""
    from .organizer import existing_series

    item, comic = members[0]
    if not item.library_id:
        return []
    found: dict[int, Series] = {}
    joined = existing_series(db, item, comic)
    if joined:
        series = db.get(Series, joined["id"])
        if series is not None:
            found[series.id] = series
    cv_ids = {c.cv_volume_id for _, c in members if c.cv_volume_id}
    if cv_ids:
        for s in db.scalars(select(Series).where(Series.library_id == item.library_id,
                                                 Series.cv_volume_id.in_(cv_ids)).limit(MAX_CANDIDATES)):
            found.setdefault(s.id, s)
    words = sorted({w for w in (item.series or comic.series_name or "").replace("-", " ").split() if len(w) >= 3},
                   key=len, reverse=True)
    if words:
        like = f"%{words[0].replace('%', '').replace('_', '')}%"
        for s in db.scalars(select(Series).where(Series.library_id == item.library_id, Series.name.ilike(like))
                            .order_by(Series.name).limit(MAX_CANDIDATES)):
            if len(found) >= MAX_CANDIDATES:
                break
            found.setdefault(s.id, s)
    if not found:
        return []
    counts = dict(db.execute(select(Comic.series_id, func.count(Comic.id)).where(
        Comic.series_id.in_(list(found)), Comic.missing.is_(False), Comic.book_id.is_(None))
        .group_by(Comic.series_id)).all())
    spans = dict((sid, (lo, hi)) for sid, lo, hi in db.execute(
        select(Comic.series_id, func.min(Comic.year), func.max(Comic.year)).where(
            Comic.series_id.in_(list(found)), Comic.missing.is_(False)).group_by(Comic.series_id)).all())
    return [{"id": s.id, "name": s.name, "year": s.year, "publisher": s.publisher.name if s.publisher else None,
             "volumes": counts.get(s.id, 0), "years": list(spans.get(s.id) or ()),
             # 0.44: the start year ComicVine gives this series (a one-book ComicVine volume gives none: 0.42)
             "comicvine_start_year": comicvine_start(db, s)}
            # 0.56: a series named only "Marvel Masterworks" is a lump of several characters, never one to join
            for s in found.values() if counts.get(s.id) and not bare_line(s.name)]


def comicvine_start(db: Session, series: Series) -> int | None:
    """The start year of the series' ComicVine volume, when it is linked to one that is more than one book."""
    from .comicvine import cached_volume_issue_count, cached_volume_start_year

    if not series.cv_volume_id:
        return None
    count = cached_volume_issue_count(db, series.cv_volume_id)
    if count is not None and count <= 1:
        return None
    return cached_volume_start_year(db, series.cv_volume_id) or None


def _folder(comic: Comic) -> str:
    try:
        return str(Path(comic.path).parent.relative_to(comic.library.path))
    except (ValueError, AttributeError):
        return ""


def _collects(c: Comic) -> dict:
    """0.44: what the file says it collects: the indicia/ComicVine ranges, else a "Collects ..." sentence of its
    own description (both file data)."""
    try:
        ranges = json.loads(c.collected_json or "[]")
    except ValueError:
        ranges = []
    labels = [r.get("label") for r in ranges if isinstance(r, dict) and r.get("label")]
    if labels:
        return {"collects": "; ".join(labels)[:200]}
    import re

    m = re.search(r"\bcollect(?:s|ing)\s+([^\n]{3,150}?)(?:\.\s|\.$|\n|$)", c.summary or "", re.I)
    return {"collects": m.group(1).strip()} if m else {}


def context(db: Session, members: list[tuple[OrganizeItem, Comic]]) -> dict:
    """The frame as compact JSON: about 50 tokens per file."""
    item = members[0][0]
    library = db.get(Library, item.library_id) if item.library_id else None
    folders = {_folder(c) for _, c in members}
    common_folder = folders.pop() if len(folders) == 1 else None

    def file(it: OrganizeItem, c: Comic) -> dict:
        from .run_check import writers_of

        # 0.50: the writers too (the run check: different writers often mean different runs)
        own = {"series": c.series_name, "number": c.number, "volume": c.volume, "year": c.year,
               "publisher": c.publisher_name, "title": c.title,
               "writers": list(writers_of(c.creators_json).values()) or None}
        entry = {"id": it.id, "file": c.file_name, **_collects(c),
                 "proposal": {k: v for k, v in {"number": it.number, "year": it.year, "format": it.format}.items()
                              if v not in (None, "")},
                 "file_metadata": {k: v for k, v in own.items() if v not in (None, "")}}
        if common_folder is None:
            entry["folder"] = _folder(c)
        return entry

    out = {
        "library": {"name": library.name, "kind": library.kind} if library else None,
        "language": members[0][1].language,
        "frame": {"series": item.series, "publisher": item.publisher, "folder": common_folder},
        "files": [file(it, c) for it, c in members],
        "library_series": candidates(db, members),
    }
    if item.run_year:  # 0.56: the run (start year) the frame is proposed for, the same for every batch
        out["frame"]["run_year"] = item.run_year
    if types := book_types_for(db, library):  # 0.55: books get a type of the admin's list per file
        out["book_types"] = types
    return out


def book_types_for(db: Session, library: Library | None) -> list[str]:
    """0.55: the admin's book types when the frame goes to Books (the AI may propose one per file), else []."""
    if library is None or library.kind != KIND_BOOK:
        return []
    from .book_types import type_list

    return type_list(db)


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


def schema(formats: list[str], types: list[str] | None = None) -> dict:
    out = {
        "type": "object",
        "additionalProperties": False,
        "required": ["series", "publisher", "library_series_id", "files", "runs", "notes"],
        "properties": {
            "series": _nullable({"type": "string", "description": "The series all these files belong to"}),
            "publisher": _nullable({"type": "string"}),
            "library_series_id": _nullable({"type": "integer", "description": "id of the library_series entry "
                                            "these files continue, or null when none of them"}),
            "files": {"type": "array", "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "number", "year", "format", "run", "other_series"],
                "properties": {
                    "id": {"type": "integer"},
                    "number": _nullable({"type": "string", "description": "Issue or volume number, e.g. '1', '12.5'"}),
                    "year": _nullable({"type": "integer", "description": "Release year of this file"}),
                    "format": _nullable({"type": "string", "enum": formats}),
                    "run": _nullable({"type": "integer", "description": "Start year of the series run (volume) "
                                      "this file belongs to, when the series had several"}),
                    "other_series": _nullable({"type": "string", "description": "Only when this file clearly "
                                               "belongs to another series than the others"}),
                },
            }},
            "runs": _nullable({"type": "array", "description": "Only when the files belong to several different "
                               "series runs (volumes numbered from 1 again in other years): one entry per run",
                               "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "start_year", "file_ids", "collects", "evidence_url",
                             "same_run_as_library_series_id"],
                "properties": {
                    "name": {"type": "string", "description": "The run's series name"},
                    "start_year": _nullable({"type": "integer", "description": "Year the run's first issue came out"}),
                    "file_ids": {"type": "array", "items": {"type": "integer"}},
                    "collects": _nullable({"type": "string", "description": "Which issues the files collect, "
                                           "e.g. 'X-Force #1-15 (1991)'"}),
                    "evidence_url": _nullable({"type": "string", "description": "A web page that says what these "
                                               "books collect, only from a web search"}),
                    "same_run_as_library_series_id": _nullable({"type": "integer", "description": "id of the "
                                                                "library_series entry holding the single issues these "
                                                                "books collect (same run, same start year), else null"}),
                },
            }}),
            "notes": _nullable({"type": "string", "description": "One sentence: what the answer is based on"}),
        },
    }
    if types:  # 0.55: a book's type, only a name of the admin's list
        item = out["properties"]["files"]["items"]
        item["required"].append("book_type")
        item["properties"]["book_type"] = _nullable({"type": "string", "enum": list(types),
                                                     "description": "Exactly one name of book_types, or null"})
    return out


SYSTEM = (
    "You help catalogue a private comic, manga and book collection. The files given are one group of the owner's "
    "unsorted folder: the app thinks they are one series of one language for one library. From the file names, "
    "folders and the files' own metadata, name the series and publisher of the whole group and, per file, its "
    "number, release year and format. When one of library_series is this series, give its id and use its name. "
    "Keep series names in their usual form; a local edition (e.g. Polish) keeps its own title. Never invent "
    "numbers or years: null when the evidence does not say. Answer for every file id given, and only for them. "
    "When the files are collected editions of several different runs of one name (volume 1 again in another year, "
    "other writers), list the runs: name, start year of the run they collect, the file ids, what they collect, and "
    "same_run_as_library_series_id only when the issues they collect belong to that library series (same start "
    "year); otherwise runs is null. "
    "For comics and manga, never put 'Omnibus' (or 'Omnibus Edition') into a series or run name: an omnibus "
    "belongs to the series of its trade paperbacks and its format says omnibus ('X-Men Omnibus Vol. 2' is series "
    "'X-Men', format omnibus); a title that only contains the letters ('Venomnibus', 'Marvel Zomnibus') stays. "
    "When book_types is given, also choose per file the book's type: exactly one name of book_types, written as "
    "there, or null when none fits or you do not know the book; " + ORDER_RULE + " "
    "Answer with JSON matching the schema."
)


BATCH_SYSTEM = SYSTEM + (
    " This group is too large for one question, so it is asked in batches of consecutive volumes: batch says "
    "which one this is. earlier_batches, when given, is what was answered for the group's earlier files: use the "
    "same series name, publisher, library_series_id and numbering unless these files clearly say otherwise, and "
    "give runs the same names and start years as there."
)


def ask(settings: dict, ctx: dict, formats: list[str], plan=None) -> dict:
    """0.43: a frame whose series or publisher the model leaves null may be completed by a web search (frame
    level only; ``_web`` in the answer, kept as ``web`` in the payload). 0.56: ``plan`` is the frame's own plan
    when it is asked in batches (``OncePlan``: one web step per frame), a batch is told so (``BATCH_SYSTEM``)."""
    from .ai import _ask_web

    prompt = "Identify this group of files.\n\n" + json.dumps(ctx, ensure_ascii=False, separators=(",", ":"))
    return _ask_web(settings, prompt, None, BATCH_SYSTEM if "batch" in ctx else SYSTEM,
                    schema(formats, ctx.get("book_types")), plan if plan is not None else FramePlan())


class FramePlan:
    """0.44: step 2 (web search) when the frame's series or publisher is empty (0.43), or when a run is proposed
    without saying what it collects, or claims to be the run of a library series without a source. Step 2's runs
    replace step 1's (the search is what makes a same-run claim count)."""

    def __init__(self):
        from .web_search import WebPlan

        self.names = WebPlan(("series", "publisher"))

    @staticmethod
    def _runs_lack(answer) -> bool:
        runs = answer.get("runs") if isinstance(answer, dict) else None
        return isinstance(runs, list) and any(
            isinstance(r, dict) and (not r.get("collects") or (r.get("same_run_as_library_series_id") is not None
                                                                and not r.get("evidence_url"))) for r in runs)

    def missing(self, answer: dict) -> bool:
        return self.names.missing(answer) or self._runs_lack(answer)

    def merge(self, first: dict, second: dict) -> tuple[dict, list[str]]:
        out, filled = self.names.merge(first, second)
        if self._runs_lack(first) and isinstance(second.get("runs"), list) and second["runs"]:
            out["runs"] = second["runs"]
            filled.append("runs")
        return out, filled


class OncePlan(FramePlan):
    """0.56: a frame asked in batches gets at most one web step: the first batch whose answer wants it (the search
    is about the frame's series, publisher and runs, which every batch shares). Later batches never search."""

    def __init__(self):
        super().__init__()
        self.spent = False

    def missing(self, answer: dict) -> bool:
        if self.spent or not super().missing(answer):
            return False
        self.spent = True
        return True


# --- 0.56: a frame larger than one call, asked in batches -------------------------------------------------

def _number_order(item: OrganizeItem) -> tuple:
    """The proposal's number as a sort key: numeric ones in value order, then the others, then none (id breaks
    ties), so a batch holds consecutive volumes."""
    text = str(item.number or "").strip().lstrip("#")
    try:
        return (0, float(text), "", item.id)
    except ValueError:
        return (1 if text else 2, 0.0, text.lower(), item.id)


def batches(members: list[tuple[OrganizeItem, Comic]], size: int | None = None) -> list[list[tuple[OrganizeItem, Comic]]]:
    """The frame in batches of at most ``size`` (``MAX_FILES``) files, ordered by the proposal's number and of even
    sizes (130 files: 44 + 43 + 43, never 60 + 60 + 10). One batch when the frame fits one call."""
    size = size or MAX_FILES
    ordered = sorted(members, key=lambda m: _number_order(m[0]))
    count = max(1, -(-len(ordered) // size))
    base, extra = divmod(len(ordered), count)
    out, start = [], 0
    for n in range(count):
        end = start + base + (1 if n < extra else 0)
        out.append(ordered[start:end])
        start = end
    return out


def _series_vote(db: Session, answer: dict, cands: dict[int, dict]) -> tuple[str, str, int | None] | None:
    """(key, name, library series id) a batch answered for the frame's series; None when it named none."""
    picked = cands.get(answer.get("library_series_id")) if isinstance(answer.get("library_series_id"), int) else None
    name = picked["name"] if picked else _text(answer.get("series"))
    if not name or bare_line(name):
        return None  # 0.56: "Marvel Masterworks" alone is no series (``clean`` drops it): it must not outvote one
    return series_key(name), name, picked["id"] if picked else None


def _publisher_vote(db: Session, answer: dict) -> tuple[str, str] | None:
    from .organizer import canonical

    name = _text(answer.get("publisher"), 120)
    if not name:
        return None
    name = canonical(db, name)
    if not name:
        return None  # "Unknown", "Self-published": no publisher (publisher_list)
    return name.casefold(), name


def _majority(votes: list[tuple[int, tuple | None]]) -> tuple[tuple | None, dict[str, list[int]]]:
    """The value most batches gave (a tie: the earliest batch's), and every value with its batches (1-based) when
    the batches disagree (else {})."""
    by_key: dict[str, list[int]] = {}
    first: dict[str, tuple] = {}
    for n, vote in votes:
        if vote is None:
            continue
        by_key.setdefault(vote[0], []).append(n)
        first.setdefault(vote[0], vote)
    if not by_key:
        return None, {}
    best = max(by_key, key=lambda k: (len(by_key[k]), -by_key[k][0]))
    disagree = {first[k][1]: v for k, v in by_key.items()} if len(by_key) > 1 else {}
    return first[best], disagree


def _merge_runs(parts: list[tuple[set[int], dict]]) -> list[dict] | None:
    """The batches' runs as one list: runs of the same name (series key) and start year are one run (file ids
    joined, what they collect joined, the first evidence URL); a same-run claim is kept only when every batch that
    made one named the same library series (else none: the run becomes its own). Each batch speaks only for its
    own files. None when no batch split its files."""
    merged: dict[tuple, dict] = {}
    any_runs = False
    for ids, answer in parts:
        runs = answer.get("runs")
        if not isinstance(runs, list):
            continue
        any_runs = True
        for r in runs:
            name = _text(r.get("name")) if isinstance(r, dict) else None
            if not name:
                continue
            key = (series_key(name), _year(r.get("start_year")))
            entry = merged.setdefault(key, {"name": name, "start_year": _year(r.get("start_year")), "file_ids": [],
                                            "collects": [], "evidence_url": None, "_claims": set()})
            entry["file_ids"] += [i for i in r.get("file_ids") or [] if isinstance(i, int) and i in ids]
            if (collects := _text(r.get("collects"))) and collects not in entry["collects"]:
                entry["collects"].append(collects)
            if not entry["evidence_url"] and isinstance(r.get("evidence_url"), str):
                entry["evidence_url"] = r["evidence_url"]
            if isinstance(r.get("same_run_as_library_series_id"), int):
                entry["_claims"].add(r["same_run_as_library_series_id"])
    if not any_runs:
        return None
    out = []
    for entry in merged.values():
        claims = entry.pop("_claims")
        entry["same_run_as_library_series_id"] = claims.pop() if len(claims) == 1 else None
        entry["collects"] = "; ".join(entry["collects"]) or None
        out.append(entry)
    return out


def merge_batches(db: Session, parts: list[tuple[list[int], dict]], cands: list[dict]) -> tuple[dict, dict]:
    """0.56: the batches' answers as one answer for the whole frame (then ``clean`` as a single answer), and what
    the merge saw (``disagree``: series / publisher -> {value: [batch numbers]}).

    * series, library series and publisher: what most batches answered (a tie: the earliest batch's, i.e. the
      first batch's unless later batches outvote it); a disagreement is kept for the user's note, never mixed;
    * files: each batch's values for its own files only;
    * runs: ``_merge_runs``; the web step's ``_web`` of the one batch that searched (``OncePlan``);
    * notes: the first batch's."""
    by_cand = {c["id"]: c for c in cands}
    norm = [(set(ids), a if isinstance(a, dict) else {}) for ids, a in parts]
    series, series_off = _majority([(n, _series_vote(db, a, by_cand)) for n, (_, a) in enumerate(norm, 1)])
    publisher, publisher_off = _majority([(n, _publisher_vote(db, a)) for n, (_, a) in enumerate(norm, 1)])
    files: list[dict] = []
    for ids, answer in norm:
        files += [f for f in answer.get("files") or [] if isinstance(f, dict) and f.get("id") in ids]
    web = None
    for n, (_, answer) in enumerate(norm, 1):
        if isinstance(answer.get("_web"), dict):  # the one batch that searched: only what the merge kept of it
            mine_s, mine_p = _series_vote(db, answer, by_cand), _publisher_vote(db, answer)
            kept = {"series": bool(series and mine_s and mine_s[0] == series[0]),
                    "publisher": bool(publisher and mine_p and mine_p[0] == publisher[0]), "runs": True}
            fields = [f for f in answer["_web"].get("fields") or [] if kept.get(f)]
            web = {**answer["_web"], "fields": fields} if fields else None
            break
    out = {"series": series[1] if series else None, "publisher": publisher[1] if publisher else None,
           "library_series_id": series[2] if series else None, "files": files, "runs": _merge_runs(norm),
           "notes": next((a.get("notes") for _, a in norm if _text(a.get("notes"))), None)}
    if web is not None:
        out["_web"] = web
    disagree = {k: v for k, v in (("series", series_off), ("publisher", publisher_off)) if v}
    return out, disagree


def earlier_summary(db: Session, parts: list[tuple[list[int], dict]], cands: list[dict]) -> dict:
    """What the earlier batches answered, told to the next one so the answers stay consistent: the frame's series,
    publisher and library series so far, the numbers given (first and last ones), the formats and the runs."""
    merged, _ = merge_batches(db, parts, cands)
    numbers = [str(f["number"]) for f in merged["files"] if f.get("number") not in (None, "")]
    shown = numbers if len(numbers) <= 8 else numbers[:4] + ["..."] + numbers[-3:]
    out = {"files_answered": sum(len(ids) for ids, _ in parts), "series": merged["series"],
           "publisher": merged["publisher"], "library_series_id": merged["library_series_id"], "numbers": shown,
           "formats": sorted({f["format"] for f in merged["files"] if isinstance(f.get("format"), str)})}
    if merged["runs"]:
        out["runs"] = [{"name": r["name"], "start_year": r["start_year"]} for r in merged["runs"]]
    return {k: v for k, v in out.items() if v not in (None, [], "")}


def disagreement_note(disagree: dict, lang: str | None) -> str | None:
    """The user's note when the batches did not agree on the frame's series or publisher (in the asking user's
    language, like the AI's own notes); the value kept is the majority's (a tie: the earliest batch's)."""
    if not disagree:
        return None
    pl = lang == "pl"
    left, right = ("\u201e", "\u201d") if pl else ("\u201c", "\u201d")
    labels = {"series": "seria", "publisher": "wydawca"} if pl else {"series": "series", "publisher": "publisher"}
    parts = []
    for field, values in disagree.items():
        kept = max(values, key=lambda v: (len(values[v]), -values[v][0]))
        listed = ", ".join(f"{left}{v}{right} ({'partie' if pl else 'batches'} {', '.join(map(str, n))})"
                           for v, n in values.items())
        parts.append(f"{labels[field]}: {listed}; {'przyjęto' if pl else 'kept'} {left}{kept}{right}")
    head = "Partie pytań do AI nie zgodziły się co do: " if pl else "The AI's batches disagreed: "
    return head + " | ".join(parts) + "."


# --- checking the answer ----------------------------------------------------------------------------

def _text(value, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())[:limit]
    return value or None


def _year(value) -> int | None:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year if 1900 <= year <= 2100 else None


_TRAILING_NOTES = re.compile(r"^(?P<head>.*?)(?P<notes>(?:\s*[(\[][^()\[\]]*[)\]])*)\s*$")


def run_name_without_omnibus(name: str) -> str:
    """0.67: "X Omnibus (2015)" -> "X (2015)": the AI's run name without "Omnibus", its notes kept (``run_note``)."""
    m = _TRAILING_NOTES.match(name)
    head = strip_omnibus(m["head"]) if m else None
    return f"{head}{m['notes']}" if m and head else name


def named_library(library: Library | None) -> bool:
    """0.67: a frame named like a comic or manga series (no "Omnibus" in the name); books and artbooks keep titles."""
    from .series_names import NAMED_KINDS

    return library is None or library.kind in NAMED_KINDS


def clean(db: Session, data: dict, members: list[tuple[OrganizeItem, Comic]], cands: list[dict],
          formats: list[str]) -> dict:
    """The answer as the app may show it: only the frame's file ids, values of the right type, formats of the
    target library, a library series only from the candidates. A file the AI puts in another series is shown as
    a hint and never applied (that would move it out of its frame)."""
    from .organizer import canonical

    data = data if isinstance(data, dict) else {}
    by_id = {c["id"]: c for c in cands}
    series = _text(data.get("series"))
    picked = by_id.get(data.get("library_series_id")) if isinstance(data.get("library_series_id"), int) else None
    if picked is not None and bare_line(picked["name"]):
        picked = None  # 0.56: "Marvel Masterworks" alone is no series (the line holds many characters)
    if picked is not None:
        series = picked["name"]  # the library's own spelling: the frame joins that series on accept
    if series and bare_line(series):
        series = None
    publisher = _text(data.get("publisher"), 120)
    if publisher:
        target_lib = db.get(Library, members[0][0].library_id) if members and members[0][0].library_id else None
        # merged publishers' aliases (services/publishers.py); a book publisher cleaned too
        # None: a placeholder, a self-publishing service or a shop (publisher_list)
        publisher = canonical(db, publisher, book=target_lib is not None and target_lib.kind == KIND_BOOK)
    if series and picked is None:
        from .series_names import normalize

        # 0.56: the dictionary's spelling of the AI's name ("Daredevil Masterworks" -> "Marvel Masterworks: Daredevil")
        series = normalize(series, publisher or (members[0][1].publisher_name if members else None))
    library = db.get(Library, members[0][0].library_id) if members and members[0][0].library_id else None
    named = named_library(library)
    if series and named:
        series = strip_omnibus(series)  # 0.67: "X Omnibus" is "X", the format says omnibus
        if picked is not None and series_key(series) != series_key(picked["name"]):
            picked = None  # a library "X Omnibus" (before 0.67): Tidy series names renames it to "X"
    frame_series = series or members[0][0].series or ""
    ids = {it.id for it, _ in members}
    comics_by_item = {it.id: c for it, c in members}
    from .book_types import pick
    from .formats import name_format

    types = book_types_for(db, library)
    files: dict[str, dict] = {}
    for entry in data.get("files") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), int) or entry["id"] not in ids:
            continue
        if str(entry["id"]) in files:
            continue
        number = _text(entry.get("number"), 20)
        fmt = entry.get("format") if entry.get("format") in formats else None
        if fmt and fmt != "omnibus" and (c := comics_by_item.get(entry["id"])) is not None \
                and name_format(c.original_name or c.file_name) == "omnibus":
            fmt = None  # 0.70: the file name says "Omnibus": that is its format, the AI's TPB is not
        other = _text(entry.get("other_series"))
        if other and named:
            other = strip_omnibus(other)
        if other and series_key(other) == series_key(frame_series):
            other = None
        files[str(entry["id"])] = {k: v for k, v in {
            "number": number, "year": _year(entry.get("year")), "format": fmt, "run": _year(entry.get("run")),
            "other_series": other, "book_type": pick(types, entry.get("book_type")) if types else None}.items()
            if v is not None}
    from .web_search import web_of

    web = web_of(data)
    runs = clean_runs(data, members, cands, web)
    if runs and named:
        for r in runs:
            if not r.get("join"):
                r["name"] = run_name_without_omnibus(r["name"])
    if web is not None:  # only what is shown: the frame-level fields the search filled and kept here
        fields = [f for f in web["fields"]
                  if (series if f == "series" else publisher if f == "publisher" else runs if f == "runs" else None)]
        web = {"fields": fields, "sources": web.get("sources") or []} if fields else None
    return {"series": series, "publisher": publisher,
            "library_series": {"id": picked["id"], "name": picked["name"]} if picked else None,
            "files": files, "notes": _text(data.get("notes"), 300), "web": web, "runs": runs}


NO_EVIDENCE = "no_evidence"  # the AI said "same run as a library series" without ComicVine or a web source


def _norm_url(url: str) -> str:
    return url.split("#")[0].rstrip("/").lower()


def clean_runs(data: dict, members: list[tuple[OrganizeItem, Comic]], cands: list[dict],
               web: dict | None) -> list[dict] | None:
    """0.44: the AI's split of the frame into runs, as it may be applied: names, start years, the frame's own file
    ids (each in one run), what they collect. A run joins a library series only when the AI named it
    (``same_run_as_library_series_id``, a candidate) AND it is verifiably that run: the series' ComicVine volume
    (not a one-book one) starts in the run's start year ("comicvine"), or the answer cites a page the web search
    returned ("web"). Otherwise it becomes a series of its own and ``refused`` says why. None: no split."""
    raw = data.get("runs") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return None
    ids = {it.id for it, _ in members}
    by_id = {c["id"]: c for c in cands}
    searched = web is not None and "runs" in (web.get("fields") or [])
    sources = {_norm_url(s["url"]) for s in (web or {}).get("sources") or [] if isinstance(s, dict) and s.get("url")}
    used: set[int] = set()
    out = []
    for r in raw:
        if not isinstance(r, dict):
            continue
        name = _text(r.get("name"))
        file_ids = [i for i in r.get("file_ids") or [] if isinstance(i, int) and i in ids and i not in used]
        if not name or not file_ids:
            continue
        used |= set(file_ids)
        start = _year(r.get("start_year"))
        url = r.get("evidence_url") if isinstance(r.get("evidence_url"), str) else None
        url = url[:500] if url and url.startswith(("http://", "https://")) else None
        cited = bool(url and searched and _norm_url(url) in sources)
        claim = by_id.get(r.get("same_run_as_library_series_id")) \
            if isinstance(r.get("same_run_as_library_series_id"), int) else None
        join = how = refused = None
        if claim is not None:
            if start and claim.get("comicvine_start_year") == start:
                how = "comicvine"
            elif cited:
                how = "web"
            else:
                refused = NO_EVIDENCE
            if how:
                join = {"id": claim["id"], "name": claim["name"], "year": claim.get("year")}
        out.append({"name": join["name"] if join else name, "start_year": (join or {}).get("year") or start,
                    "file_ids": sorted(file_ids), "collects": _text(r.get("collects")),
                    "evidence_url": url if cited else None, "join": join, "joined_by": how, "refused": refused,
                    "claimed": {"id": claim["id"], "name": claim["name"], "year": claim.get("year")}
                    if claim is not None and refused else None})
    # a split needs two runs, or one run that is not the whole frame
    if len(out) < 2 and not (out and len(out[0]["file_ids"]) < len(ids)):
        return None
    return out


# --- the job and the user's decision -------------------------------------------------------------------

def request(db: Session, item_ids: list[int], provider: str | None, lang: str | None, *, force: bool = False,
            by: str | None = None, auto_apply: bool = False) -> AiFrameSuggestion:
    """The stored answer for this frame when it is still fresh (no new call), else a new pending row and its
    ``dump_frame_ai`` job. FrameError: not one frame now, or more than ``MAX_FRAME_FILES`` files (0.56). ``auto_apply`` (0.51): the
    user's own click: the job applies the answer when it comes (``api.manage.apply_frame_answer(auto=True)``)."""
    from .. import jobs

    members = members_of(db, item_ids)
    if len(members) > MAX_FRAME_FILES:  # 0.56: up to MAX_FILES per call, more in batches of one job
        raise FrameError(TOO_MANY)
    if not members or not members[0][0].library_id:
        raise FrameError(NOT_ONE_FRAME if not members else "Choose a library for these files first")
    key = frame_key(db, members)
    print_ = fingerprint(key, members)
    ids = sorted(it.id for it, _ in members)
    if not force:
        row = db.scalar(select(AiFrameSuggestion).where(
            AiFrameSuggestion.fingerprint == print_, AiFrameSuggestion.status.in_(("pending", "ready")),
            # 0.50: the split a run check proposed answers no full question about the frame
            or_(AiFrameSuggestion.source.is_(None), AiFrameSuggestion.source.not_like("run_check:%")))
            .order_by(AiFrameSuggestion.id.desc()).limit(1))
        if row is not None and _ids(row) == ids:
            return row
    for old in db.scalars(select(AiFrameSuggestion).where(AiFrameSuggestion.frame_key == key,
                                                          AiFrameSuggestion.status.in_(LIVE))):
        old.status, old.decided_at = "rejected", utcnow()  # replaced by the new question
    row = AiFrameSuggestion(frame_key=key, item_ids_json=json.dumps(ids), fingerprint=print_, status="pending")
    db.add(row)
    db.commit()
    row.job_id = jobs.enqueue("dump_frame_ai", {"suggestion_id": row.id, "provider": provider,
                                                "lang": "pl" if lang == "pl" else "en", "by": by,
                                                **({"auto_apply": True} if auto_apply else {})}, dedupe=False,
                                by_owner=True)  # 0.52: the user's click (tier 2 on the AI lane)
    db.commit()
    return row


def run(db: Session, suggestion_id: int, provider: str | None, lang: str | None, ctx=None) -> str:
    """The ``dump_frame_ai`` job: one AI call for the frame (the provider chain: priority order with fallback,
    usage recorded). Database only; no write transaction is open while the AI answers.

    0.56 (frames of several dozen files were refused): a frame of more than ``MAX_FILES`` files is asked
    in batches (``batches``: consecutive numbers), each one AI call with the same frame context plus what the
    earlier batches answered (``earlier_summary``), and at most one web step for the whole frame (``OncePlan``).
    The answers become one (``merge_batches``, a disagreement noted for the user) and one stored row, so the
    fingerprint, the auto-apply and its undo work for the whole frame as before. All or nothing: a failed batch
    fails the job and nothing is stored or applied."""
    from .. import settings_store
    from .ai import AIError, with_fallback

    row = db.get(AiFrameSuggestion, suggestion_id)
    if row is None or row.status != "pending":
        return "Nothing to ask: the frame's question was answered or withdrawn"
    members = members_of(db, _ids(row))
    groups = batches(members)
    label = members[0][0].series if members else None
    if ctx is not None:
        ctx.update(total=len(groups), progress=0, message=label if len(groups) == 1 else f"{label} · 1/{len(groups)}")
    if len(members) != len(_ids(row)) or not is_fresh(db, row):
        row.status, row.error = "failed", FRAME_CHANGED
        db.commit()
        return FRAME_CHANGED
    item = members[0][0]
    library = db.get(Library, item.library_id) if item.library_id else None
    formats = allowed_formats(library)
    data_in = context(db, members)
    chain = settings_store.provider_chain(db, provider, lang)
    db.commit()  # reads only so far: nothing of this session stays open while the model thinks
    by_file = {f["id"]: f for f in data_in["files"]}
    plan = OncePlan() if len(groups) > 1 else None
    parts: list[tuple[list[int], dict]] = []
    used: dict = {}
    for n, group in enumerate(groups, 1):
        if len(groups) == 1:
            asked = data_in
        else:
            if ctx is not None:
                ctx.update(progress=n - 1, message=f"{label} · {n}/{len(groups)}")
            asked = {**data_in, "files": [by_file[it.id] for it, _ in group],
                     "batch": {"number": n, "of": len(groups), "files_in_group": len(members)}}
            if parts:
                asked["earlier_batches"] = earlier_summary(db, parts, data_in["library_series"])
                db.commit()
        try:
            answer, got = with_fallback(chain, lambda s, asked=asked: ask(s, asked, formats, plan),
                                        job="dump_frame_ai")
        except AIError as exc:
            error = str(exc) if len(groups) == 1 else f"Batch {n} of {len(groups)}: {exc}"
            row = db.get(AiFrameSuggestion, suggestion_id)
            if row is not None:
                row.status, row.error = "failed", error[:300]
                db.commit()
            raise RuntimeError(error) from None
        used = used or got  # the provider of the first batch names the answer's source
        parts.append(([it.id for it, _ in group], answer))
        if n < len(groups):  # the frame withdrawn or changed meanwhile: no more calls
            db.expire_all()
            row = db.get(AiFrameSuggestion, suggestion_id)
            if row is None or row.status != "pending":
                return "The answer came after the question was withdrawn: dropped"
            if not is_fresh(db, row):
                row.status, row.error = "failed", FRAME_CHANGED
                db.commit()
                return FRAME_CHANGED
            db.commit()
    db.expire_all()
    row = db.get(AiFrameSuggestion, suggestion_id)
    if row is None or row.status != "pending":
        return "The answer came after the question was withdrawn: dropped"
    members = members_of(db, _ids(row))
    if len(members) != len(_ids(row)) or not is_fresh(db, row):
        row.status, row.error = "failed", FRAME_CHANGED
        db.commit()
        return FRAME_CHANGED
    if len(groups) == 1:
        answer, disagree = parts[0][1], {}
    else:
        answer, disagree = merge_batches(db, parts, data_in["library_series"])
    payload = clean(db, answer, members, data_in["library_series"], formats)
    if len(groups) > 1:
        note = disagreement_note(disagree, lang)
        payload["notes"] = " ".join(x for x in (note, payload["notes"]) if x) or None
        payload["batches"] = {"count": len(groups), "sizes": [len(g) for g in groups], "disagree": disagree}
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    row.status, row.source = "ready", f"ai:{used.get('_provider_id') or used.get('ai_provider')}"
    db.commit()
    if ctx is not None:
        ctx.update(progress=len(groups))
    calls = "" if len(groups) == 1 else f" in {len(groups)} AI calls"
    return f"AI proposal ready for {len(members)} files of {payload['series'] or item.series}{calls}"


def as_dict(row: AiFrameSuggestion) -> dict:
    return {"id": row.id, "frame_key": row.frame_key, "item_ids": _ids(row), "status": row.status,
            "payload": json.loads(row.payload_json) if row.payload_json else None, "error": row.error,
            "source": row.source, "job_id": row.job_id,
            "created_at": row.created_at.isoformat() if row.created_at else None}


def listing(db: Session) -> list[dict]:
    """The live answers whose frame is unchanged (a stale one is simply not shown: the frame changed)."""
    rows = db.scalars(select(AiFrameSuggestion).where(AiFrameSuggestion.status.in_(LIVE))
                      .order_by(AiFrameSuggestion.id.desc()).limit(200)).all()
    out, seen = [], set()
    for row in rows:
        settle_auto(db, row)  # 0.51: an answer applied by itself follows the frame once its edits are in
        bare = _bare(row.frame_key)
        key = fresh_key(db, row) if bare not in seen else None
        if key is None:
            continue
        seen.add(bare)
        out.append(as_dict(row) | {"frame_key": key})  # the frame's key now: the Dump page matches it exactly
    _run_series_briefs(db, out)
    run_names(db, out)
    return out


def _run_series_briefs(db: Session, answers: list[dict]) -> None:
    """0.45: the library series a run of an answer joins (or was claimed to) shown "Name (start year) · #id · N
    comics" with its main authors: one lookup for every listed answer (stored data only)."""
    from .series_brief import attach

    refs = [(run, field) for a in answers for run in ((a.get("payload") or {}).get("runs") or [])
            if isinstance(run, dict) for field in ("join", "claimed") if isinstance(run.get(field), dict)]
    entries = [run[field] for run, field in refs]
    attach(db, entries)
    for (run, field), entry in zip(refs, entries):
        run[field] = entry


FIELDS_EDITABLE = ("number", "year", "format")
BAD_EDIT = "This value cannot be used: check the number, year and format"


def clean_overrides(raw: dict | None, members: list[tuple[OrganizeItem, Comic]], formats: list[str]) -> dict:
    """0.38: the user's own values typed into the proposal before accepting it, checked like the AI's: frame-level
    series and publisher, per file number, year and format, only for the frame's files. FrameError when a value
    is unusable. An empty series or publisher keeps the current one; an emptied number or year clears it."""
    raw = raw if isinstance(raw, dict) else {}
    out: dict = {"files": {}}
    for key, limit in (("series", 200), ("publisher", 120)):
        if key in raw:
            value = raw[key]
            if value is not None and not isinstance(value, str):
                raise FrameError(BAD_EDIT)
            value = " ".join((value or "").split())[:limit]
            out[key] = value or None
    ids = {it.id for it, _ in members}
    for sid, values in (raw.get("files") or {}).items():
        try:
            item_id = int(sid)
        except (TypeError, ValueError):
            raise FrameError(BAD_EDIT) from None
        if item_id not in ids or not isinstance(values, dict):
            raise FrameError(NOT_ONE_FRAME)
        entry: dict = {}
        for key, value in values.items():
            if key not in FIELDS_EDITABLE:
                raise FrameError(BAD_EDIT)
            if key == "number":
                if value is not None and not isinstance(value, (str, int)):
                    raise FrameError(BAD_EDIT)
                entry[key] = _text(str(value), 20) if value not in (None, "") else None
            elif key == "year":
                if value in (None, ""):
                    entry[key] = None
                elif (year := _year(value)) is None or isinstance(value, bool):
                    raise FrameError(BAD_EDIT)
                else:
                    entry[key] = year
            elif value not in formats:
                raise FrameError(BAD_EDIT)
            else:
                entry[key] = value
        out["files"][str(item_id)] = entry
    return out


def changes_for(row: AiFrameSuggestion, members: list[tuple[OrganizeItem, Comic]], *, frame: bool,
                file_ids: set[int], overrides: dict | None = None, named: bool = True) -> dict[int, dict]:
    """The edits the user accepted, per item: the frame's series and publisher (``frame``) for every member, the
    number, year and format of the files ticked; the user's own values (``overrides``, ``clean_overrides``) win
    over the AI's. Only values that differ from the proposal now; never the library, the language or another
    series. ``named`` (0.67): a comic or manga frame: an AI series name stored before 0.67 loses "Omnibus" (the
    user's own value is kept)."""
    payload = json.loads(row.payload_json or "{}")
    if named and isinstance(payload.get("series"), str):
        payload["series"] = strip_omnibus(payload["series"])
    overrides = overrides or {"files": {}}
    out: dict[int, dict] = {}
    for item, comic in members:
        if comic is not None and comic.format == FMT_ATTACHMENT:
            continue  # a book's attachment in its book's frame follows the book, nothing of the AI's
        change: dict = {}
        if frame:
            for key in ("series", "publisher"):
                value = overrides[key] if overrides.get(key) else payload.get(key)
                if value and value != getattr(item, key):
                    change[key] = value
        if item.id in file_ids:
            own = overrides["files"].get(str(item.id), {})
            for key in FIELDS_EDITABLE:
                if key in own:
                    value, explicit = own[key], True
                else:
                    value, explicit = (payload.get("files") or {}).get(str(item.id), {}).get(key), False
                if (value is not None or explicit) and value != getattr(item, key):
                    change[key] = value
            # 0.55: the AI's book type (a name of the admin's list), never over the user's own pick
            book_type = (payload.get("files") or {}).get(str(item.id), {}).get("book_type")
            if book_type and book_type != item.book_type and "book_type" not in json.loads(item.edited_json or "[]"):
                change[BOOK_TYPE_AI] = book_type
        if change:
            out[item.id] = change
    return out


def keep_typed(planned: dict[int, dict], members: list[tuple[OrganizeItem, Comic]]) -> list[dict]:
    """An answer applied by itself never replaces what the user typed before the click: those fields are taken out of
    ``planned``. A series or publisher typed on one file is kept for every file that shows it (they followed). Returns
    what was kept, for the panel ("you typed this"; its "Apply" still takes the AI's value): per file its fields, and
    one entry without a file for the names of the frame."""
    from .organizer import typed_fields

    names = ("series", "publisher")
    typed = {it.id: typed_fields(it) for it, _ in members}
    values = {k: {getattr(it, k) for it, _ in members if k in typed[it.id]} for k in names}
    frame: set[str] = set()
    out: list[dict] = []
    for item, comic in members:
        change = planned.get(item.id)
        if change is None:
            continue
        shared = {k for k in names if k in change and (k in typed[item.id] or getattr(item, k) in values[k])}
        own = [k for k in FIELDS_EDITABLE if k in change and k in typed[item.id]]
        for key in (*shared, *own):
            del change[key]
        if not change:
            del planned[item.id]
        frame |= shared
        if own:
            out.append({"item_id": item.id, "file": comic.file_name, "fields": own})
    if frame:
        out.insert(0, {"item_id": None, "file": None, "fields": [k for k in names if k in frame]})
    return out


def owner_edited(row: AiFrameSuggestion, overrides: dict) -> list[str]:
    """Which accepted values the user typed themselves (kept with the decision, so AI answers and user edits can be
    told apart later): "series", "publisher", "<item id>.number", ..."""
    payload = json.loads(row.payload_json or "{}")
    out = [k for k in ("series", "publisher") if overrides.get(k) and overrides[k] != payload.get(k)]
    for sid, values in overrides.get("files", {}).items():
        ai = (payload.get("files") or {}).get(sid, {})
        out += [f"{sid}.{k}" for k, v in values.items() if ai.get(k) != v]
    return out


# --- 0.44: the AI's split of a frame into runs ---------------------------------------------------------

SPLIT_NONE = "This AI answer does not split the frame into runs"
RUN_OWN = "run_own"  # organizer.RUN_OWN
SPLIT_GONE = "This split cannot be undone any more"


# 0.66: the AI may name a run "Star Wardens (1995)" or "Thor (Journey Into Mystery #83
# onward; Thor #126 onward)": a description of the run, not a series name. Every parenthetical / bracketed part goes.
_RUN_NOTE = re.compile(r"\s*[(\[][^()\[\]]*[)\]]")
_YEARS_ONLY = re.compile(r"\s*\d{4}(?:\s*[-–]\s*(?:\d{4}|present|now|ongoing))?\s*", re.I)


def clean_run_name(name: str | None) -> str | None:
    """The AI's run name without its parenthetical parts ("(1995)", "(2008-2010)", "(Journey Into Mystery #83
    onward; ...)", nested ones too) and the separators they leave behind; None when nothing is left."""
    s = name or ""
    while True:
        cut = _RUN_NOTE.sub("", s)
        if cut == s:
            break
        s = cut
    s = re.sub(r"\s{2,}", " ", s).strip(" -–—:,;/")
    return strip_omnibus(s) or None  # 0.67: "X Omnibus (2015)" is the run of "X"


def run_series(run: dict, current: str | None) -> str | None:
    """0.66: the series name a split writes for a file of ``run``: a joined library series' own name (``join``,
    verified by ``clean_runs``), else the file's own (the frame's) series name. The AI's run name never becomes a
    series name: cleaned of its years and descriptions it is the frame's series ("Star Wardens (1995)" ->
    "Star Wardens"), or another name that only the AI says ("Thor" for a "The Mighty Thor" frame), which no evidence
    backs; the run's start year (``run_year``) is what tells the runs apart."""
    join = run.get("join") if isinstance(run.get("join"), dict) else None
    if join and join.get("name"):
        return join["name"]
    if current:
        return current
    return clean_run_name(run.get("name"))


def run_note(run: dict, series: str | None) -> str | None:
    """0.66: the AI's own run name when it says more than the series name and a year (shown beside the run in the
    Dump's AI panel: "Thor (Journey Into Mystery #83 onward; ...)"), else None."""
    name = run.get("name") if isinstance(run.get("name"), str) else None
    if not name or not series:
        return None
    cleaned = clean_run_name(name)
    notes = [m.group(0).strip()[1:-1] for m in _RUN_NOTE.finditer(name)]
    if cleaned and series_key(cleaned) == series_key(series) and all(_YEARS_ONLY.fullmatch(n) for n in notes):
        return None
    return name


def run_names(db: Session, answers: list[dict]) -> None:
    """0.66: every run of the listed answers gets ``series`` (the name the split writes, ``run_series``), ``note``
    (``run_note``), ``start`` (the start year the split gives, ``run_plan``) and ``issues_from`` (when the issues it
    collects came out, information only); stored data only."""
    for a in answers:
        runs = (a.get("payload") or {}).get("runs")
        if not isinstance(runs, list):
            continue
        ids = [i for run in runs if isinstance(run, dict) for i in run.get("file_ids") or [] if isinstance(i, int)]
        by_id = {it.id: (it, c) for it, c in members_of(db, ids)} if ids else {}
        for run in runs:
            if not isinstance(run, dict):
                continue
            mine = [by_id[i] for i in run.get("file_ids") or [] if i in by_id]
            current = next((it.series for it, _ in mine if it.series), None)
            run["series"] = run_series(run, current)
            run["note"] = run_note(run, run["series"])
            start, info = run_plan(run, mine)
            run["start"] = start
            run["issues_from"] = (info or {}).get("issues_from")


def edition_year(item: OrganizeItem, comic: Comic) -> int | None:
    """0.66: a Dump file's own year for a run's start: the user's typed year, else the file's (name, ComicInfo),
    else the proposal's when the AI did not give it alone (``organizer.own_year``, ``ai_only_year``)."""
    from .organizer import ai_only_year, own_year

    year = own_year(item, comic)
    if year:
        return year
    return item.year if item.year and not ai_only_year(item, comic) else None


def run_plan(run: dict, members: list[tuple[OrganizeItem, Comic]]) -> tuple[int | None, dict | None]:
    """0.66 (a run starts in the year of its first TPB): the start year a split gives ``run`` and its information
    (``run_info.start_and_info``): a run of collected editions only starts with its first edition's year and keeps
    the AI's year as "issues from"; a joined library run or one with single issues keeps the AI's (the join's) year."""
    from .run_info import start_and_info

    return start_and_info(run.get("start_year"), [it.format or c.format for it, c in members],
                          [edition_year(it, c) for it, c in members], name=run.get("name"),
                          collects=run.get("collects"), joined=bool(run.get("join")))


def split_changes(row: AiFrameSuggestion, members: list[tuple[OrganizeItem, Comic]]) -> dict[int, dict]:
    """The edits that make every run of the answer its own frame: the start year (``run_year``, the run's own:
    ``run_own``, or a joined library series' year; 0.66: a run of collected editions only starts with its first
    edition, ``run_plan``, the AI's year kept as ``run_info``) and, for a joined run only, that series' name (0.66:
    the AI's run name is never written, ``run_series``), so the accept files each run into the library series of
    that start year or a new ``key@year`` series. Files in no run keep their proposal."""
    from .run_info import dumps

    payload = json.loads(row.payload_json or "{}")
    runs = payload.get("runs") or []
    if not runs:
        raise FrameError(SPLIT_NONE)
    by_id = {it.id: (it, c) for it, c in members}
    out: dict[int, dict] = {}
    for run in runs:
        mine = [by_id[i] for i in run.get("file_ids") or [] if i in by_id]
        start, info = run_plan(run, mine)
        for item, _comic in mine:
            change = {}
            name = run_series(run, item.series)
            if name and name != item.series:
                change["series"] = name
            if start and start != item.run_year:
                change["run_year"] = start
            own = bool(start) and not run.get("join")  # not verifiably a library run: its own
            if own != (RUN_OWN in (item.edited_json or "")):
                change["run_own"] = own
            if dumps(info) != item.run_info_json:
                change[RUN_INFO] = info
            if change:
                out[item.id] = change
    return out


RUN_INFO = "run_info"  # organizer.RUN_INFO: the change key of a split's run information


def before_split(members: list[tuple[OrganizeItem, Comic]], planned: dict[int, dict]) -> dict[str, dict]:
    """What the split changes, as it was (for the undo)."""
    from .run_info import loads

    by_id = {it.id: it for it, _ in members}
    return {str(i): {"series": by_id[i].series, "run_year": by_id[i].run_year,
                     "run_info": loads(by_id[i].run_info_json),
                     "edited": json.loads(by_id[i].edited_json or "[]")} for i in planned}


def undo_changes(db: Session, row: AiFrameSuggestion) -> dict[int, dict]:
    """The edits that put the files of an applied split back: only files still waiting in the Dump, and only what is
    still the split's (a series or a start year the user typed since stays)."""
    from .run_info import dumps

    payload = json.loads(row.payload_json or "{}")
    split = payload.get("_split") or {}
    if row.status != "split" or split.get("undone"):
        raise FrameError(SPLIT_GONE)
    out: dict[int, dict] = {}
    for sid, old in (split.get("before") or {}).items():
        item = db.get(OrganizeItem, int(sid))
        if item is None or item.status in ("queued", "applied", "trashed"):
            continue
        # (a split applied by an older version did not keep what it wrote: put back whole)
        wrote = (split.get("planned") or {}).get(sid, {}) if "planned" in split else None
        change = {}
        if item.series != old.get("series") and (wrote is None or item.series == wrote.get("series")):
            change["series"] = old.get("series")
        if wrote is None or item.run_year == wrote.get("run_year", old.get("run_year")):
            if item.run_year != old.get("run_year"):
                change["run_year"] = old.get("run_year")
            elif wrote and RUN_OWN in wrote:
                change[RUN_OWN] = RUN_OWN in (old.get("edited") or [])
            if item.run_info_json != dumps(old.get("run_info")):
                change[RUN_INFO] = old.get("run_info")
        if change:
            out[item.id] = change
    return out


def recent_splits(db: Session, hours: int = 24) -> list[dict]:
    """Applied splits of the last ``hours`` that can still be undone (the Dump page's "Undo split")."""
    from datetime import timedelta

    since = utcnow() - timedelta(hours=hours)
    rows = db.scalars(select(AiFrameSuggestion).where(AiFrameSuggestion.status == "split",
                                                      AiFrameSuggestion.decided_at >= since)
                      .order_by(AiFrameSuggestion.id.desc()).limit(20)).all()
    out = []
    for row in rows:
        payload = json.loads(row.payload_json or "{}")
        split = payload.get("_split") or {}
        if split.get("undone"):
            continue
        out.append({"id": row.id, "series": split.get("series"), "runs": len(payload.get("runs") or []),
                    "files": len(split.get("before") or {}), "decided_at": row.decided_at.isoformat()})
    return out


# --- 0.51 ("AI Assist" in the Dump needs no confirmation): the user's click applies the answer ------------------

AUTO_FIELDS = ("series", "publisher", "number", "year", "format", "book_type")
BOOK_TYPE_AI = "book_type_ai"  # organizer.BOOK_TYPE_AI: the change key (and marker) of the AI's book type


def _field(key: str) -> str:
    """The proposal's column a change key writes (the AI's book type writes ``book_type``)."""
    return "book_type" if key == BOOK_TYPE_AI else key
AUTO_GONE = "This change cannot be undone any more"


def wants_auto_apply(row: AiFrameSuggestion) -> bool:
    """A full answer (not a run check's split) not applied by itself yet."""
    payload = json.loads(row.payload_json or "{}")
    return bool(row.payload_json) and "_auto" not in payload and not payload.get("run_check") \
        and not (row.source or "").startswith("run_check:")


def auto_record(members: list[tuple[OrganizeItem, Comic]], planned: dict[int, dict], skipped: list[dict],
                by: str | None, kept: list[dict] | None = None) -> dict:
    """What an answer applied by itself keeps (``payload["_auto"]``): the edits stored (``planned``), the files
    skipped with the reason, the typed values left alone (``kept``, ``keep_typed``), the values before (for "Undo") and whether the answer still waits for its edits to be
    in (``pending``: ``settle_auto``)."""
    by_id = {it.id: it for it, _ in members}
    before = {str(i): {**{k: getattr(by_id[i], k) for k in AUTO_FIELDS},
                       "edited": json.loads(by_id[i].edited_json or "[]")} for i in planned}
    return {"at": utcnow().isoformat(), "by": by, "planned": {str(i): c for i, c in planned.items()},
            "skipped": list(skipped), "kept": kept or [], "before": before, "pending": True}


def settle_auto(db: Session, row: AiFrameSuggestion) -> bool:
    """An answer applied by itself is stamped to the frame as it is once every stored edit is in (each planned value
    in place; an edit may wait for the Dump lock): the panel keeps showing it (what was skipped, "Undo", "Apply" again
    for the skipped files). False while the edits are not in, or when the files are no longer one frame."""
    payload = json.loads(row.payload_json or "{}")
    auto = payload.get("_auto")
    if not auto or not auto.get("pending") or row.status != "ready":
        return False
    members = members_of(db, _ids(row))
    if len(members) != len(_ids(row)):
        return False
    by_id = {str(it.id): it for it, _ in members}
    for sid, change in (auto.get("planned") or {}).items():
        item = by_id.get(sid)
        if item is None or any(getattr(item, _field(k)) != v for k, v in change.items()):
            return False
    try:
        key = frame_key(db, members)
    except FrameError:
        return False
    row.frame_key, row.fingerprint = key, fingerprint(key, members)
    auto["pending"] = False
    row.payload_json = json.dumps(payload, ensure_ascii=False)
    db.commit()
    return True


def undo_auto_changes(db: Session, row: AiFrameSuggestion) -> tuple[dict[int, dict], dict]:
    """The edits that put back what an answer applied by itself changed (files still waiting in the Dump, where the
    AI's value is still in place: a later hand edit stays), and the values before."""
    payload = json.loads(row.payload_json or "{}")
    auto = payload.get("_auto") or {}
    if not auto or auto.get("undone") or row.status != "ready":
        raise FrameError(AUTO_GONE)
    before = auto.get("before") or {}
    out: dict[int, dict] = {}
    for sid, change in (auto.get("planned") or {}).items():
        item = db.get(OrganizeItem, int(sid))
        if item is None or item.status in ("queued", "applied", "trashed"):
            continue
        back = {k: (before.get(sid) or {}).get(_field(k)) for k, v in change.items() if getattr(item, _field(k)) == v}
        back = {k: v for k, v in back.items() if not (k == "series" and not v)}
        if back:
            out[item.id] = back
    return out, before
