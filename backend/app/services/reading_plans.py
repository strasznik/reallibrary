"""AI reading plans: what to read in which order, per universe, from what the library holds.

A universe is what the series pages call it (``library.front_line``): the one set by hand, else Marvel / DC by
publisher; anything else (a manga, an indie series) is its own world under its series name. Only comic and manga
libraries take part.

The AI gets a compact list of the universe's series and items (ids, numbers, titles, years, formats, the issues a
TPB collects, writers) and answers with steps and arrows. Everything it says is checked here before it is stored:
comic ids outside the universe are dropped, "series 12, numbers 1-6" references become the comics the library has,
a step the library has nothing of stays as a "missing" step (a book worth getting), and arrows that point nowhere,
point back at their own step or would close a circle are left out. Database only: no file access.
"""

import json
import logging
import re
from collections import defaultdict
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, KIND_MANGA, Comic, Library, ReadingPlan, Series
from .library import default_universe, disabled_library_ids

log = logging.getLogger(__name__)

PLAN_KINDS = (KIND_COMIC, KIND_MANGA)
MAX_ITEMS = 700  # items sent one by one; beyond it long runs of single issues go as number ranges
LONG_RUN = 24  # a run of single issues longer than this is sent as ranges when the universe is large
MAX_NODES = 60
MAX_FOCUS = 300


def universe_of(series: Series, kind: str) -> str:
    custom = (series.universe or "").strip()
    publisher = series.publisher.name if series.publisher else None
    return custom or default_universe(series.name, publisher, kind) or series.name


def _visible_comics(db: Session, series_ids: list[int], *columns) -> dict[int, list]:
    """{series id: its items}. With ``columns`` (``Comic.series_id`` among them) rows of these instead of whole items."""
    out: dict[int, list] = defaultdict(list)
    if not series_ids:
        return out
    for chunk in range(0, len(series_ids), 900):
        q = select(*columns or (Comic,)).where(
            Comic.series_id.in_(series_ids[chunk:chunk + 900]), Comic.missing.is_(False), Comic.trashed.is_(False),
            Comic.book_id.is_(None), Comic.library_id.not_in(disabled_library_ids()))
        for c in db.execute(q) if columns else db.scalars(q):
            out[c.series_id].append(c)
    return out


def _plan_series(db: Session) -> list[tuple[Series, str, str]]:
    """(series, kind, universe) for every series of a comic or manga library."""
    libs = {lib.id: lib for lib in db.scalars(select(Library).where(Library.is_dump.is_(False),
                                                                     Library.kind.in_(PLAN_KINDS)))}
    out = []
    for s in db.scalars(select(Series).where(Series.library_id.in_(list(libs)))):
        kind = libs[s.library_id].kind
        out.append((s, kind, universe_of(s, kind)))
    return out


def universes(db: Session) -> list[dict]:
    """Universes with what the library holds of them, the biggest first; covers for the cards."""
    from ..api.common import cover_url

    rows = _plan_series(db)
    comics = _visible_comics(db, [s.id for s, _, _ in rows], Comic.id, Comic.series_id, Comic.number_value,
                             Comic.cover_page, Comic.file_mtime, Comic.cover_source)
    plans: dict[tuple[str, str], int] = defaultdict(int)
    for p in db.scalars(select(ReadingPlan)):
        if not is_scoped(p):  # 0.50: a character's or an event's plan is no universe's
            plans[(p.kind, p.universe)] += 1
    groups: dict[tuple[str, str], dict] = {}
    for s, kind, universe in rows:
        items = comics.get(s.id)
        if not items:
            continue
        g = groups.setdefault((kind, universe), {"universe": universe, "kind": kind, "series_count": 0,
                                                 "comic_count": 0, "covers": [], "series": []})
        g["series_count"] += 1
        g["comic_count"] += len(items)
        g["series"].append(s.name)
        if len(g["covers"]) < 4:
            first = min(items, key=lambda c: (c.number_value if c.number_value is not None else 1e9, c.id))
            g["covers"].append(cover_url(first))
    out = []
    for (kind, universe), g in groups.items():
        g["plan_count"] = plans.get((kind, universe), 0)
        g["series"] = sorted(g["series"])[:6]
        out.append(g)
    return sorted(out, key=lambda g: (-g["series_count"], -g["comic_count"], g["universe"].lower()))


def _number_text(c: Comic) -> str | None:
    return c.number or None


def _collected(c: Comic) -> list[str]:
    try:
        return [e.get("label") or "" for e in json.loads(c.collected_json or "[]") if e.get("label")][:12]
    except (ValueError, AttributeError):
        return []


def _writers(c: Comic) -> list[str]:
    try:
        creators = json.loads(c.creators_json or "{}")
    except ValueError:
        return []
    return list(creators.get("writer") or creators.get("author") or [])[:3]


def _ranges(values: list[float]) -> str:
    """[1, 2, 3, 5, 7, 8] -> "1-3, 5, 7-8" (whole numbers; others listed as they are)."""
    out: list[str] = []
    nums = sorted(set(values))
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1 and float(nums[j]).is_integer():
            j += 1
        a, b = nums[i], nums[j]
        fa = str(int(a)) if float(a).is_integer() else str(a)
        fb = str(int(b)) if float(b).is_integer() else str(b)
        out.append(fa if i == j else f"{fa}-{fb}")
        i = j + 1
    return ", ".join(out)


def plan_context(db: Session, universe: str, kind: str) -> tuple[dict, set[int]]:
    """What the AI reads: the universe's series and items. Returns (context, the comic ids it may name)."""
    rows = [(s, k) for s, k, u in _plan_series(db) if u == universe and k == kind]
    comics = _visible_comics(db, [s.id for s, _ in rows])
    total = sum(len(comics.get(s.id, [])) for s, _ in rows)
    compact = total > MAX_ITEMS
    series_out = []
    allowed: set[int] = set()
    for s, _ in sorted(rows, key=lambda r: ((r[0].year or 9999), r[0].name.lower())):
        items = sorted(comics.get(s.id, []), key=lambda c: (c.format, c.number_value if c.number_value is not None
                                                             else 1e9, c.year or 0, c.id))
        if not items:
            continue
        allowed.update(c.id for c in items)
        writers = sorted({w for c in items for w in _writers(c)})[:4]
        entry: dict = {"series_id": s.id, "name": s.name, "start_year": s.year,
                       "publisher": s.publisher.name if s.publisher else None, "writers": writers}
        singles = [c for c in items if c.format in ("issue", "unknown") and c.number_value is not None]
        single_ids = {c.id for c in singles}
        rest = [c for c in items if c.id not in single_ids]
        if compact and len(singles) > LONG_RUN:
            years = [c.year for c in singles if c.year]
            entry["single_issues"] = {"numbers": _ranges([c.number_value for c in singles]),
                                      "years": f"{min(years)}-{max(years)}" if years else None,
                                      "refer_with": "series_ranges"}
        else:
            rest = items
        entry["items"] = [
            {k: v for k, v in {"id": c.id, "number": _number_text(c), "title": c.title, "year": c.year,
                               "format": c.format, "collects": _collected(c) or None,
                               "language": c.language}.items() if v not in (None, "", [])}
            for c in rest
        ]
        series_out.append(entry)
    return {"universe": universe, "library": kind, "series": series_out}, allowed


# --- the AI ---------------------------------------------------------------------------------

def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["title", "summary", "nodes", "edges"],
    "properties": {
        "title": {"type": "string", "description": "Short name of the plan"},
        "summary": _nullable({"type": "string", "description": "2-4 sentences: how the plan is built"}),
        "nodes": {
            "type": "array",
            "description": "Reading steps, in reading order",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "label", "note", "phase", "comic_ids", "series_ranges"],
                "properties": {
                    "key": {"type": "string", "description": "Unique short id of the step, e.g. 's1'"},
                    "label": {"type": "string", "description": "What to read, e.g. 'Amazing Spider-Man Epic "
                                                               "Collection Vol. 12'"},
                    "note": _nullable({"type": "string", "description": "One sentence: why here, what it sets up"}),
                    "phase": _nullable({"type": "string", "description": "Era or story block the step belongs "
                                                                        "to, shared by neighbouring steps"}),
                    "comic_ids": {"type": "array", "items": {"type": "integer"},
                                  "description": "Ids of library items this step reads (from the list only)"},
                    "series_ranges": {
                        "type": "array",
                        "description": "Single issues given as number ranges: series_id and numbers like '1-12'",
                        "items": {"type": "object", "additionalProperties": False,
                                  "required": ["series_id", "numbers"],
                                  "properties": {"series_id": {"type": "integer"},
                                                 "numbers": {"type": "string"}}},
                    },
                },
            },
        },
        "edges": {
            "type": "array",
            "description": "Arrows: read 'from' before 'to'",
            "items": {"type": "object", "additionalProperties": False, "required": ["from", "to", "optional"],
                      "properties": {"from": {"type": "string"}, "to": {"type": "string"},
                                     "optional": {"type": "boolean",
                                                  "description": "True for a side path that can be skipped"}}},
        },
    },
}

SYSTEM = (
    "You are an expert guide to comics and manga continuity. From the items a private library holds in one "
    "universe, build a reading plan: which books to read in which order, as steps joined by arrows. Use the "
    "items' ids exactly as given; never invent an id. Group what is read together into one step (a TPB, or a "
    "run of single issues given as series_ranges, or a crossover's tie-ins). Prefer publication and story order "
    "the way readers recommend it; mark side stories and optional tie-ins with optional arrows. Branches are "
    "fine when two lines can be read in parallel; never make circles. Where an important book is missing from "
    "the library, you may add a step with no ids (the owner sees it as a book to get) - only books you reliably "
    "know exist. Do not repeat the same items in two steps. Keep it to at most {max_nodes} steps: in a big "
    "universe focus on the main lines. Write labels, notes and phases in {language}. Answer with JSON matching "
    "the schema."
)


def ask_ai(settings: dict, context: dict, focus: str | None, previous: list[dict] | None = None) -> dict:
    from .ai import _ask

    system = SYSTEM.format(max_nodes=MAX_NODES, language=settings.get("_language", "English"))
    prompt = "Build the reading plan.\n\n"
    if focus:
        prompt += f"The owner's wish for this plan: {focus}\n\n"
    if previous:
        prompt += ("This plan was drawn before; the library has changed since (new items, some gone). Draw it "
                   "again from the list below: keep the earlier order where it is still right, place the new "
                   "items where they belong, leave out ids that are no longer listed. Earlier steps: "
                   + json.dumps(previous, ensure_ascii=False, separators=(",", ":")) + "\n\n")
    prompt += json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    return _ask(settings, prompt, None, system, SCHEMA)


# --- checking the answer --------------------------------------------------------------------

_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)")


def _parse_numbers(text: str) -> list[tuple[float, float]] | None:
    """'1-6, 9, 12-14' -> [(1, 6), (9, 9), (12, 14)]; 'all' (or nothing) -> None = every number."""
    text = (text or "").strip().lower()
    if not text or text in ("all", "*"):
        return None
    out = []
    for m in _RANGE.finditer(text):
        if m.group(3):
            v = float(m.group(3))
            out.append((v, v))
        else:
            a, b = float(m.group(1)), float(m.group(2))
            out.append((min(a, b), max(a, b)))
    return out


def _resolve_range(db: Session, series_id: int, numbers: str, allowed: set[int]) -> list[int]:
    ranges = _parse_numbers(numbers)
    q = select(Comic).where(Comic.series_id == series_id, Comic.missing.is_(False), Comic.trashed.is_(False),
                            Comic.book_id.is_(None))
    found = []
    for c in db.scalars(q):
        if c.id not in allowed:
            continue
        if ranges is None or (c.number_value is not None and any(a <= c.number_value <= b for a, b in ranges)):
            found.append(c)
    found.sort(key=lambda c: (c.number_value if c.number_value is not None else 1e9, c.year or 0, c.id))
    return [c.id for c in found]


def _text(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:limit] or None


def clean_plan(db: Session, data: dict, allowed: set[int]) -> dict:
    """The AI's answer, checked: real ids only, unique steps, no circles. Raises ValueError when nothing is left."""
    nodes: list[dict] = []
    keys: dict[str, str] = {}
    used: set[int] = set()
    repeats: set[str] = set()  # 0.45: steps dropped as repeats; arrows through them are bridged
    for raw in (data.get("nodes") or [])[:MAX_NODES * 2]:
        if not isinstance(raw, dict):
            continue
        key = _text(raw.get("key"), 40) or f"n{len(nodes) + 1}"
        if key in keys:
            continue
        ids = [i for i in raw.get("comic_ids") or [] if isinstance(i, int) and i in allowed]
        for r in raw.get("series_ranges") or []:
            if isinstance(r, dict) and isinstance(r.get("series_id"), int):
                ids += _resolve_range(db, r["series_id"], str(r.get("numbers") or ""), allowed)
        had = bool(ids)
        ids = [i for i in dict.fromkeys(ids) if i not in used]  # one book in one step only
        if had and not ids:  # 0.45: every book of it is in an earlier step: a repeat, not a missing book
            repeats.add(key)
            continue
        label = _text(raw.get("label"), 200)
        if not label and not ids:
            continue
        used.update(ids)
        node_id = f"n{len(nodes) + 1}"
        keys[key] = node_id
        nodes.append({"key": node_id, "label": label or "", "note": _text(raw.get("note"), 400),
                      "phase": _text(raw.get("phase"), 80), "comic_ids": ids})
        if len(nodes) >= MAX_NODES:
            break
    if not any(n["comic_ids"] for n in nodes):
        raise ValueError("The AI's plan names nothing from this library")

    succ: dict[str, set[str]] = defaultdict(set)

    def reaches(a: str, b: str) -> bool:
        stack, seen = [a], set()
        while stack:
            x = stack.pop()
            if x == b:
                return True
            if x in seen:
                continue
            seen.add(x)
            stack.extend(succ[x])
        return False

    raw_edges = [r for r in data.get("edges") or [] if isinstance(r, dict)]
    out_of: dict[str, list[str]] = defaultdict(list)
    for r in raw_edges:
        out_of[str(r.get("from"))].append(str(r.get("to")))

    def through(key: str, seen: frozenset = frozenset()) -> list[str]:
        """The step an arrow ends at; for a dropped repeat, the steps after it (A -> repeat -> C = A -> C)."""
        if key not in repeats:
            return [key]
        if key in seen:
            return []
        return [k for nxt in out_of[key] for k in through(nxt, seen | {key})]

    edges = []
    for raw in raw_edges:
        if str(raw.get("from")) in repeats:
            continue  # reached through the steps before it
        for to in through(str(raw.get("to"))):
            a, b = keys.get(str(raw.get("from"))), keys.get(to)
            if not a or not b or a == b or b in succ[a] or reaches(b, a):
                continue  # unknown step, a loop, a repeat, or an arrow that would close a circle
            succ[a].add(b)
            edges.append({"from": a, "to": b, "optional": bool(raw.get("optional"))})
    return {"nodes": nodes, "edges": edges}


def create_plan(db: Session, settings: dict, universe: str, kind: str, focus: str | None, language: str) -> ReadingPlan:
    context, allowed = plan_context(db, universe, kind)
    if not allowed:
        raise ValueError("Nothing of this universe is in the library")
    data = ask_ai(settings, context, focus)
    plan = clean_plan(db, data, allowed)
    row = ReadingPlan(universe=universe, kind=kind, title=_text(data.get("title"), 300) or universe,
                      summary=_text(data.get("summary"), 2000), focus=focus or None,
                      plan_json=json.dumps(plan, ensure_ascii=False), source=f"ai:{settings.get('_provider_id', '')}",
                      language=language)
    db.add(row)
    db.flush()
    return row


def _positions(plan: dict) -> dict[int, int]:
    """comic id -> index of its step."""
    out: dict[int, int] = {}
    for i, node in enumerate(plan.get("nodes") or []):
        for cid in node.get("comic_ids") or []:
            out.setdefault(cid, i)
    return out


def plan_diff(old: dict, new: dict) -> dict:
    """added / removed: comics in only one of the two plans; moved: comics whose place in the order changed
    (their rank among the comics both plans hold), so inserting a new step does not count everything after it."""
    a, b = _positions(old), _positions(new)
    common = [c for c in a if c in b]
    rank_a = {c: r for r, c in enumerate(sorted(common, key=lambda c: (a[c], c)))}
    rank_b = {c: r for r, c in enumerate(sorted(common, key=lambda c: (b[c], c)))}
    return {"added": len([c for c in b if c not in a]), "removed": len([c for c in a if c not in b]),
            "moved": sum(1 for c in common if rank_a[c] != rank_b[c]),
            "steps_before": len(old.get("nodes") or []), "steps_after": len(new.get("nodes") or [])}


LOCKED = "This plan is locked. Unlock it first."


def ensure_unlocked(db: Session, plan: ReadingPlan) -> None:
    """Raises ValueError when the plan is locked, by the database's word: the lock may have been set while the AI was
    drawing. Called after the flush too, when this session holds the write lock and nobody can set it any more."""
    db.refresh(plan, ["locked"])
    if plan.locked:
        raise ValueError(LOCKED)


def recalculate_plan(db: Session, settings: dict, plan: ReadingPlan) -> dict:
    """"Recalculate": the AI draws the plan's order again from the universe as the library holds it now (new
    comics, accepted ones, trashed ones gone), with the earlier steps as a hint, and the plan is updated in place
    (same id, focus and language). Reading progress lives on the comics (ReadProgress), so nothing of it changes.
    Raises (and changes nothing) when the AI fails or its answer holds no usable step. Returns the diff."""
    from ..models import utcnow

    ensure_unlocked(db, plan)
    if plan.mode:  # an order by publication date: no AI draws it (services/publication_order.py)
        raise ValueError("This order is worked out from the library, not by the AI")
    if is_scoped(plan):  # 0.50: a character's or an event's plan
        return recalculate_scoped(db, settings, plan)
    context, allowed = plan_context(db, plan.universe, plan.kind)
    if not allowed:
        raise ValueError("Nothing of this universe is in the library")
    old = json.loads(plan.plan_json or "{}")
    previous = [{"label": n.get("label"), "ids": [i for i in n.get("comic_ids") or [] if i in allowed]}
                for n in old.get("nodes") or []]
    data = ask_ai(settings, context, plan.focus, previous)
    new = clean_plan(db, data, allowed)
    if not any(n.get("comic_ids") for n in new.get("nodes") or []):
        raise ValueError("The AI answer holds no step with a comic from the library; the plan was kept")
    diff = plan_diff(old, new)
    plan.plan_json = json.dumps(new, ensure_ascii=False)
    plan.title = _text(data.get("title"), 300) or plan.title
    plan.summary = _text(data.get("summary"), 2000) or plan.summary
    plan.source = f"ai:{settings.get('_provider_id', '')}"
    plan.updated_at = utcnow()
    plan.last_diff_json = json.dumps(diff)
    db.flush()
    ensure_unlocked(db, plan)
    return diff


# --- 0.50: plans for a character or an event ---------------------------------------------------------------
# Beside the universes, a plan can be about a CHARACTER (all of Deadpool) or an EVENT (Venomverse). Its candidates come
# from the library (``candidates``): a character = comics carrying the character's tag (a "character" tag, or the
# default hero tag of the series name, kind "tag") plus series whose name holds the name; an event = series, titles and
# story-arc tags holding the event's name. The user sees them first (``POST /plans/candidates``), takes some out or
# adds others (search), and the plan is drawn from that set with the usual machinery (steps, arrows, ``clean_plan``).
# Optionally the AI with a web search names the event's tie-ins / the character's essential books in reading order
# first (``ask_tie_ins``): what the library has joins the set (unless the user took it out), what it lacks goes to
# the plan's AI as books to show as "missing" steps. The scope and the chosen set are stored; the plan shows "N new
# matching comics" (``new_matching``) and "Recalculate" takes them in (reading progress lives on the comics).

SCOPES = ("character", "event")
MAX_NAME = 120
MAX_TIE_INS = 80
WHY_TAG, WHY_NAME, WHY_ARC, WHY_TITLE, WHY_OWNER, WHY_WEB = "tag", "name", "arc", "title", "owner", "web"


def _words(text: str | None) -> list[str]:
    import unicodedata

    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode() or (text or "")
    return re.findall(r"[0-9a-z]+", text.lower())


def names_in(name: str) -> Callable[[str | None], bool]:
    """The test ``name_in`` for many texts: the name is taken apart once, and a text without its first word not at
    all."""
    want = _words(name)
    n, joined = len(want), "".join(want)

    def holds(text: str | None) -> bool:
        if not want or not text or text.isascii() and want[0] not in text.lower():
            return False
        have = _words(text)
        return any(have[i:i + n] == want for i in range(len(have) - n + 1)) or len(joined) >= 4 and joined in have

    return holds


def name_in(name: str, text: str | None) -> bool:
    """The name's words appear one after another among the text's words ("Deadpool" in "Deadpool & Cable", never
    "Thor" in "The Authority"); a name written as one word matches too ("Spider-Man" in "Spiderman 2099")."""
    return names_in(name)(text)


def _plan_libraries(db: Session, kind: str) -> list[int]:
    return list(db.scalars(select(Library.id).where(Library.is_dump.is_(False), Library.kind == kind,
                                                    Library.enabled.is_(True))))


def _visible(q, libs: list[int]):
    return q.where(Comic.library_id.in_(libs), Comic.missing.is_(False), Comic.trashed.is_(False),
                   Comic.book_id.is_(None))


class Names:
    """The names ``candidates`` goes through, read from the database once: one of these for a whole list of plans."""

    def __init__(self, db: Session):
        self._db = db
        self._libraries: dict[str, list[int]] = {}
        self._series: dict[str, list[tuple[int, str]]] = {}
        self._tags: list[tuple[int, str, str, str]] | None = None

    def libraries(self, kind: str) -> list[int]:
        if kind not in self._libraries:
            self._libraries[kind] = _plan_libraries(self._db, kind)
        return self._libraries[kind]

    def series(self, kind: str) -> list[tuple[int, str]]:
        if kind not in self._series:
            self._series[kind] = [tuple(row) for row in self._db.execute(
                select(Series.id, Series.name).where(Series.library_id.in_(self.libraries(kind))))]
        return self._series[kind]

    def tags(self) -> list[tuple[int, str, str, str]]:
        """(id, kind, name, its slug) of every character, team and plain tag."""
        from ..models import Tag
        from .filename_parser import tag_slug

        if self._tags is None:
            self._tags = [(tid, kind, name, tag_slug(name)) for tid, kind, name in self._db.execute(
                select(Tag.id, Tag.kind, Tag.name).where(Tag.kind.in_(("character", "tag", "team"))))]
        return self._tags


def candidates(db: Session, scope: str, name: str, kind: str = KIND_COMIC, *, teams: bool = False,
               names: Names | None = None) -> dict[int, str]:
    """comic id -> why it is a candidate (WHY_*), database only. ``teams``: a team's tag counts like a character's.
    ``names``: shared by the calls for a list of plans."""
    from ..models import Tag, comic_tags
    from .filename_parser import tag_slug

    if scope not in SCOPES or not (words := _words(name)):
        return {}
    named = names_in(name)
    names = names or Names(db)
    libs = names.libraries(kind)
    if not libs:
        return {}
    out: dict[int, str] = {}
    # series by name (one query over the library's series names, matched in Python)
    series_ids = [sid for sid, sname in names.series(kind) if named(sname)]
    for n in range(0, len(series_ids), 900):
        for cid in db.scalars(_visible(select(Comic.id), libs).where(Comic.series_id.in_(series_ids[n:n + 900]))):
            out.setdefault(cid, WHY_NAME)
    if scope == "character":
        slug = tag_slug(name)
        tags = [tid for tid, tkind, tname, tslug in names.tags() if (teams or tkind != "team")
                and (tslug == slug or (tkind != "tag" and named(tname) and len(_words(tname)) <= len(words) + 1))]
        if tags:
            q = _visible(select(Comic.id).join(comic_tags, comic_tags.c.comic_id == Comic.id), libs)
            for cid in db.scalars(q.where(comic_tags.c.tag_id.in_(tags)).distinct()):
                out.setdefault(cid, WHY_TAG)
    else:
        arcs = [tid for tid, tname in db.execute(select(Tag.id, Tag.name).where(Tag.kind == "arc"))
                if named(tname)]
        if arcs:
            q = _visible(select(Comic.id).join(comic_tags, comic_tags.c.comic_id == Comic.id), libs)
            for cid in db.scalars(q.where(comic_tags.c.tag_id.in_(arcs)).distinct()):
                out.setdefault(cid, WHY_ARC)
        like = f"%{words[0]}%"
        for cid, title in db.execute(_visible(select(Comic.id, Comic.title), libs).where(Comic.title.ilike(like))):
            if named(title):
                out.setdefault(cid, WHY_TITLE)
    return out


def preview(db: Session, scope: str, name: str, kind: str = KIND_COMIC, extra: list[int] | None = None) -> dict:
    """The candidates grouped by series for the user to edit before generating (``extra``: comics he added)."""
    from ..api.common import cover_url

    found = candidates(db, scope, name, kind)
    for cid in extra or []:
        found.setdefault(cid, WHY_OWNER)
    rows = list(db.scalars(select(Comic).where(Comic.id.in_(list(found))))) if found else []
    groups: dict[int, dict] = {}
    for c in sorted(rows, key=lambda c: ((c.series.year if c.series else None) or 9999,
                                         (c.series.name if c.series else c.series_name or "").lower(),
                                         c.format, c.number_value if c.number_value is not None else 1e9, c.id)):
        g = groups.setdefault(c.series_id or 0, {"series_id": c.series_id, "name": c.series.name if c.series else
                                                 (c.series_name or ""), "year": c.series.year if c.series else None,
                                                 "comics": []})
        g["comics"].append({"id": c.id, "number": c.number, "title": c.title, "year": c.year, "format": c.format,
                            "cover_url": cover_url(c), "why": found[c.id]})
    return {"scope": scope, "name": name, "kind": kind, "count": len(rows), "series": list(groups.values()),
            "too_many": len(rows) > MAX_ITEMS}


def items_context(db: Session, label: str, kind: str, comic_ids: set[int]) -> tuple[dict, set[int]]:
    """``plan_context`` for a chosen set of comics (a character's or an event's plan)."""
    rows = list(db.scalars(select(Comic).where(Comic.id.in_(list(comic_ids)), Comic.missing.is_(False),
                                               Comic.trashed.is_(False), Comic.book_id.is_(None)))) \
        if comic_ids else []
    by_series: dict[int, list[Comic]] = defaultdict(list)
    for c in rows:
        by_series[c.series_id or 0].append(c)
    series = {s.id: s for s in db.scalars(select(Series).where(Series.id.in_(list(by_series))))}
    compact = len(rows) > MAX_ITEMS
    out, allowed = [], set()
    for sid, items in sorted(by_series.items(), key=lambda kv: ((series[kv[0]].year if kv[0] in series else None)
                                                                 or 9999, kv[0])):
        s = series.get(sid)
        items.sort(key=lambda c: (c.format, c.number_value if c.number_value is not None else 1e9, c.year or 0, c.id))
        allowed.update(c.id for c in items)
        entry: dict = {"series_id": sid, "name": s.name if s else items[0].series_name, "start_year": s.year if s else None,
                       "publisher": s.publisher.name if s and s.publisher else None,
                       "writers": sorted({w for c in items for w in _writers(c)})[:4]}
        singles = [c for c in items if c.format in ("issue", "unknown") and c.number_value is not None]
        rest = items
        if compact and len(singles) > LONG_RUN:
            years = [c.year for c in singles if c.year]
            entry["single_issues"] = {"numbers": _ranges([c.number_value for c in singles]),
                                      "years": f"{min(years)}-{max(years)}" if years else None,
                                      "refer_with": "series_ranges"}
            rest = [c for c in items if c.id not in {x.id for x in singles}]
        entry["items"] = [{k: v for k, v in {"id": c.id, "number": _number_text(c), "title": c.title, "year": c.year,
                                             "format": c.format, "collects": _collected(c) or None,
                                             "language": c.language}.items() if v not in (None, "", [])}
                          for c in rest]
        out.append(entry)
    return {"plan_for": label, "library": kind, "series": out}, allowed


TIE_INS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["books"],
    "properties": {"books": {"type": "array", "description": "In reading order", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["series", "numbers", "year", "label", "essential"],
        "properties": {
            "series": {"type": "string", "description": "Series name as published, e.g. 'Venom'"},
            "numbers": _nullable({"type": "string", "description": "Issue numbers, e.g. '1-6' or '35'"}),
            "year": _nullable({"type": "integer", "description": "Year the series (run) started"}),
            "label": {"type": "string", "description": "What to read, e.g. 'Venomverse #1-5'"},
            "essential": {"type": "boolean", "description": "False for an optional tie-in"},
        }}}},
}

TIE_INS_SYSTEM = (
    "You are an expert guide to comics and manga continuity. List the books a reader needs for the {scope} named by "
    "the owner, in reading order: the main series and its tie-ins for an event, the essential runs and stories for a "
    "character. Use the web search to check the event's checklist and its reading order. Only books you reliably know "
    "exist; at most {max} entries. Answer with JSON matching the schema."
)


class TieInsPlan:
    """The web step always runs (the checklist is what the search is for); its list replaces step 1's."""

    @staticmethod
    def missing(answer) -> bool:
        return isinstance(answer, dict)

    @staticmethod
    def merge(first: dict, second: dict) -> tuple[dict, list[str]]:
        if isinstance(second, dict) and isinstance(second.get("books"), list) and second["books"]:
            return dict(first) | {"books": second["books"]}, ["books"]
        return dict(first), []


def ask_tie_ins(settings: dict, scope: str, name: str) -> dict:
    from .ai import _ask_web

    system = TIE_INS_SYSTEM.format(scope="event" if scope == "event" else "character", max=MAX_TIE_INS)
    prompt = f"{'Event' if scope == 'event' else 'Character'}: {name}"
    return _ask_web(settings, prompt, None, system, TIE_INS_SCHEMA, TieInsPlan())


def map_tie_ins(db: Session, data: dict, kind: str) -> list[dict]:
    """The AI's list as plan hints: each entry with the library's comic ids it names (series by name, numbers in
    range, the run of that start year when given) or ``missing``."""
    libs = _plan_libraries(db, kind)
    if not libs:
        return []
    names = list(db.execute(select(Series.id, Series.name, Series.year).where(Series.library_id.in_(libs))))
    out = []
    for raw in (data.get("books") or [])[:MAX_TIE_INS] if isinstance(data, dict) else []:
        if not isinstance(raw, dict):
            continue
        series = _text(raw.get("series"), 200)
        label = _text(raw.get("label"), 200) or series
        if not series or not label:
            continue
        hits = [(sid, year) for sid, sname, year in names if _words(sname) == _words(series)]
        year = raw.get("year") if isinstance(raw.get("year"), int) else None
        if year and len(hits) > 1:
            close = [h for h in hits if h[1] and abs(h[1] - year) <= 1]
            hits = close or hits
        ids: list[int] = []
        ranges = _parse_numbers(str(raw.get("numbers") or ""))
        for sid, _ in hits:
            for c in db.scalars(_visible(select(Comic), libs).where(Comic.series_id == sid)):
                if ranges is None or (c.number_value is not None and any(a <= c.number_value <= b for a, b in ranges)):
                    ids.append(c.id)
        out.append({"label": label, "ids": sorted(set(ids)), "missing": not ids,
                    "optional": raw.get("essential") is False})
    return out


def _ids(text: str | None) -> list[int]:
    try:
        return [int(i) for i in json.loads(text or "[]")]
    except (TypeError, ValueError):
        return []


def run_tie_ins(db: Session, row_id: int, provider: str | None, lang: str | None) -> str:
    """The ``plan_tie_ins`` job: one AI + web question (provider chain), mapped to the library and stored on the row.
    Database only; no write transaction is open while the AI answers."""
    from .. import settings_store
    from ..models import PlanTieIns
    from .ai import AIError, with_fallback
    from .web_search import web_of

    row = db.get(PlanTieIns, row_id)
    if row is None or row.status != "pending":
        return "Nothing to ask"
    scope, name, kind = row.scope, row.name, row.kind
    db.commit()
    try:
        data, used = with_fallback(settings_store.provider_chain(db, provider, "pl" if lang == "pl" else "en"),
                                   lambda settings: ask_tie_ins(settings, scope, name))
    except AIError as exc:
        row = db.get(PlanTieIns, row_id)
        row.status, row.error = "failed", str(exc)[:300]
        db.commit()
        raise RuntimeError(str(exc)) from None
    books = map_tie_ins(db, data, kind)
    web = web_of(data)
    row = db.get(PlanTieIns, row_id)
    row.payload_json = json.dumps({"books": books, "web": {"sources": web.get("sources") or []} if web else None},
                                  ensure_ascii=False)
    row.status, row.source = "ready", f"ai:{used.get('_provider_id') or used.get('ai_provider')}"
    db.commit()
    found = sum(1 for b in books if not b["missing"])
    return f"Tie-ins of {name}: {found} in the library, {len(books) - found} missing"


def tie_ins_view(db: Session, row) -> dict:
    """The stored answer for the preview: each book with the library comics it names (or ``missing``)."""
    payload = json.loads(row.payload_json or "{}")
    books = payload.get("books") or []
    ids = {i for b in books for i in b.get("ids") or []}
    comics = {c.id: c for c in db.scalars(select(Comic).where(Comic.id.in_(list(ids))))} if ids else {}
    out = []
    for b in books:
        out.append({"label": b.get("label"), "missing": bool(b.get("missing")), "optional": bool(b.get("optional")),
                    "comics": [{"id": c.id, "series_name": c.series_name, "number": c.number, "title": c.title,
                                "year": c.year} for i in b.get("ids") or [] if (c := comics.get(i)) is not None]})
    return {"id": row.id, "status": row.status, "error": row.error, "scope": row.scope, "name": row.name,
            "kind": row.kind, "books": out, "sources": (payload.get("web") or {}).get("sources") or []}


def stored_hints(db: Session, tie_ins_id: int | None, chosen: set[int], missing_kept: list[str] | None) -> list[dict]:
    """The stored tie-ins as plan hints after the user's edit: only the comics he kept, only the missing books he
    kept (``missing_kept``: their labels; None = all)."""
    from ..models import PlanTieIns

    row = db.get(PlanTieIns, tie_ins_id) if tie_ins_id else None
    if row is None or row.status != "ready":
        return []
    out = []
    for b in json.loads(row.payload_json or "{}").get("books") or []:
        if b.get("missing"):
            if missing_kept is None or b.get("label") in missing_kept:
                out.append({"label": b.get("label"), "missing": True, "optional": bool(b.get("optional"))})
            continue
        ids = [i for i in b.get("ids") or [] if i in chosen]
        if ids:
            out.append({"label": b.get("label"), "ids": ids, "missing": False, "optional": bool(b.get("optional"))})
    return out


def create_scoped_plan(db: Session, settings: dict, scope: str, name: str, kind: str, item_ids: list[int],
                       excluded: list[int], focus: str | None, language: str, tie_ins_id: int | None = None,
                       missing_kept: list[str] | None = None) -> ReadingPlan:
    """A character's or an event's plan from the user's chosen comics (``item_ids``, the preview's edit, AI tie-ins
    included). The tie-ins the preview showed (``tie_ins_id``) go to the plan's AI as the reading order from the web;
    the web is NOT asked again here."""
    found = candidates(db, scope, name, kind)
    libs = set(_plan_libraries(db, kind))
    chosen = {cid for cid, lib in db.execute(select(Comic.id, Comic.library_id).where(
        Comic.id.in_(list(item_ids)), Comic.missing.is_(False), Comic.trashed.is_(False))) if lib in libs} \
        if item_ids else set()
    if not chosen:
        raise ValueError("Nothing of this character or event is in the library")
    hints = stored_hints(db, tie_ins_id, chosen, missing_kept)
    label = f"{'Character' if scope == 'character' else 'Event'}: {name}"
    context, allowed = items_context(db, label, kind, chosen)
    if hints:
        context["reading_order_from_the_web"] = hints
    wish = (f"A reading plan for {'the character' if scope == 'character' else 'the event'} {name}"
            + (" (follow reading_order_from_the_web where it fits; its missing books may be steps with no ids)"
               if hints else "") + (f". {focus}" if focus else ""))
    data = ask_ai(settings, context, wish)
    plan = clean_plan(db, data, allowed)
    row = ReadingPlan(universe=name, kind=kind, title=_text(data.get("title"), 300) or name,
                      summary=_text(data.get("summary"), 2000), focus=focus or None,
                      plan_json=json.dumps(plan, ensure_ascii=False), source=f"ai:{settings.get('_provider_id', '')}",
                      language=language, scope_kind=scope, scope_name=name,
                      item_ids_json=json.dumps(sorted(chosen)),
                      seen_ids_json=json.dumps(sorted(set(found) | chosen | set(excluded))))
    db.add(row)
    db.flush()
    return row


def is_scoped(plan: ReadingPlan) -> bool:
    return plan.scope_kind in SCOPES


def new_matching(db: Session, plan: ReadingPlan, names: Names | None = None) -> list[int]:
    """Candidates of now the plan had not seen when it was (re)generated (database only). ``names``: ``candidates``."""
    if not is_scoped(plan):
        return []
    seen = set(_ids(plan.seen_ids_json))
    found = candidates(db, plan.scope_kind, plan.scope_name or "", plan.kind, names=names)
    return sorted(cid for cid in found if cid not in seen)


def recalculate_scoped(db: Session, settings: dict, plan: ReadingPlan) -> dict:
    """"Recalculate" of a character's or event's plan: the chosen set plus the new matching comics (the ones the
    user took out stay out: they were seen), drawn again with the earlier steps as a hint (the web's missing books
    among them). 0.50: it does not ask the web again (the user can run the tie-in search in a new plan's preview).
    Progress stays."""
    from ..models import utcnow

    found = candidates(db, plan.scope_kind, plan.scope_name or "", plan.kind)
    seen = set(_ids(plan.seen_ids_json))
    chosen = set(_ids(plan.item_ids_json)) | {cid for cid in found if cid not in seen}
    label = f"{'Character' if plan.scope_kind == 'character' else 'Event'}: {plan.scope_name}"
    context, allowed = items_context(db, label, plan.kind, chosen)
    if not allowed:
        raise ValueError("Nothing of this character or event is in the library")
    old = json.loads(plan.plan_json or "{}")
    previous = [{"label": n.get("label"), "ids": [i for i in n.get("comic_ids") or [] if i in allowed]}
                for n in old.get("nodes") or []]
    wish = f"A reading plan for {'the character' if plan.scope_kind == 'character' else 'the event'} {plan.scope_name}"
    data = ask_ai(settings, context, wish + (f". {plan.focus}" if plan.focus else ""), previous)
    new = clean_plan(db, data, allowed)
    diff = plan_diff(old, new)
    plan.plan_json = json.dumps(new, ensure_ascii=False)
    plan.title = _text(data.get("title"), 300) or plan.title
    plan.summary = _text(data.get("summary"), 2000) or plan.summary
    plan.source = f"ai:{settings.get('_provider_id', '')}"
    plan.updated_at = utcnow()
    plan.last_diff_json = json.dumps(diff)
    plan.item_ids_json = json.dumps(sorted(allowed))
    plan.seen_ids_json = json.dumps(sorted(seen | set(found) | allowed))
    db.flush()
    ensure_unlocked(db, plan)
    return diff
