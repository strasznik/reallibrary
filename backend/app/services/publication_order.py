"""A character's or a team's comics in the order their stories were FIRST published, in blocks per writer.

Worked out from the library whenever it is opened (dates: services/story_dates.py; whose comics:
``candidates``): no AI, nothing is written, so a new comic falls into place by itself. Comics without a
date come last in a group of their own; the year an edition was printed is shown there and never used as a date.

Blocks. A comic is put with those of its writer: every series is cut where its writer changes, and the parts of one
writer in several series are one block when they overlap or follow within a year. When he comes back to a series after
somebody else, that is a new block. A fill-in of one or two issues between issues of one writer stays in his block, and a
title that ran beside another does not cut it. Blocks stand in the order they begin; inside one, comics stand by date and
number. Editions that overlap are neither hidden nor joined: they stand next to each other, each with the issues it holds.

Guests: comics that have only the character's tag, neither the name in their title nor its issues inside. Left out unless
asked for (``guests``) or taken in by the user.

What the user changes (services/order_corrections.py, ``StoryDate`` rows of source "user") is kept in one reading plan per
name and kind of library (``ReadingPlan.mode`` "published") and applied to whatever the order is then. A locked plan holds
its order as it was: ``plan_json`` has its blocks as steps, and comics that came later are only counted."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import pairwise

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, KIND_MANGA, Comic, ReadingPlan, Series, utcnow
from . import coverage, order_corrections, reading_plans, story_dates
from . import series_match as M
from .filename_parser import tag_slug

MODE = "published"
KINDS = (KIND_COMIC, KIND_MANGA)
FILL_IN = 2  # comics by somebody else inside a writer's run that do not end it
PAUSE = 24  # months without a comic of the series: a writer who comes back begins a new block
REACH = 48  # months: a book of stories from many years does not hold its writer's block open for all of them
JOIN = 12  # months between a writer's comics in two series that are still one block
OFFERED = 2  # comics of a name from which its order is worth offering
OWN_SHARE = 0.4  # of the issues an edition lists: enough of the character's own series to be about it


@dataclass
class Item:
    row: object
    facts: story_dates.Facts
    keys: frozenset[str]  # who wrote it, spelled alike (``series_match.person_key``)
    at: float
    guest: bool = False
    moved: bool = False

    @property
    def id(self) -> int:
        return self.row.id

    @property
    def until(self) -> float:
        last = story_dates._months(self.facts.last) if self.facts.last else self.at
        return max(self.at, min(last, self.at + REACH))

    def place(self) -> tuple:
        """Its place in a block: by date, then number; of two that begin together the one that holds more first."""
        n = min((n for _, n in self.facts.issues), default=None)
        n = n if n is not None else self.row.number_value
        return round(self.at, 2), n if n is not None else 1e9, -len(self.facts.issues), self.row.id


@dataclass
class Block:
    items: list[Item]
    keys: frozenset[str] = frozenset()
    end: float = field(default=0.0)

    @property
    def start(self) -> float:
        return self.items[0].at


# --- whose comics ---------------------------------------------------------------------------------------------------

def candidates(db: Session, name: str, kind: str, names: reading_plans.Names | None = None) -> dict[int, str]:
    return reading_plans.candidates(db, "character", name, kind, teams=True, names=names)


def members(db: Session, name: str, kind: str, taken_in: Iterable[int] = (),
            names: reading_plans.Names | None = None) -> tuple[dict[int, bool], list]:
    """({comic: whether it is only a guest appearance}, the rows). Without any comic of its own the name is somebody who
    only guests, and then nothing is left out."""
    found = candidates(db, name, kind, names)
    held = story_dates.rows(db, found)
    named = reading_plans.names_in(name)
    taken_in = set(taken_in)
    guests = {c.id: found[c.id] != reading_plans.WHY_NAME and c.id not in taken_in and not named(c.title)
              and not named(c.edition_line) and not _about(c, named) for c in held}
    if guests and all(guests.values()):
        guests = dict.fromkeys(guests, False)
    return guests, held


def _about(row, named) -> bool:
    entries = story_dates._entries(row)
    total = sum(len(e.numbers) for e in entries)
    return total > 0 and sum(len(e.numbers) for e in entries if named(e.title)) >= OWN_SHARE * total


def spelled(db: Session, name: str) -> str | None:
    """The name as the library writes it: that of a universe, a character, a team, a tag or a title; None for any other
    word."""
    from ..models import Tag
    from .universe_tags import canonical

    slug, head = tag_slug(name), M.line_of(name).head
    if not slug or not head:
        return None
    if known := canonical(name):
        return known
    kinds = {"character": 0, "team": 1, "tag": 2}
    tags = [(kinds[kind], tag) for tag, kind in db.execute(select(Tag.name, Tag.kind).where(Tag.kind.in_(kinds)))
            if tag_slug(tag) == slug]
    return min(tags)[1] if tags else min(
        (n for n in db.scalars(select(Series.name).distinct()) if n and M.line_of(n).head == head), key=len, default=None)


def offer(db: Session, name: str) -> dict:
    """{"name", "kinds": [{"kind", "count"}]}: whether a name typed or clicked has an order to read. Any word may be typed
    into a search, so it must be a name the library knows (``spelled``)."""
    name = clean_name(name)
    known = spelled(db, name)
    kinds = [{"kind": kind, "count": n} for kind in KINDS if (n := len(candidates(db, known, kind))) >= OFFERED] if known else []
    return {"name": known or name, "kinds": kinds}


def clean_name(name: str | None) -> str:
    return " ".join((name or "").split())[:reading_plans.MAX_NAME]


# --- blocks ---------------------------------------------------------------------------------------------------------

def _settle(items: list[Item]) -> None:
    """A date that is a year alone stands at its January. Next to an earlier number of the same line that is dated within
    the year it comes after that one."""
    lines: dict[tuple, list[Item]] = {}
    for i in items:
        if i.row.number_value is not None:
            lines.setdefault((i.row.series_id, i.row.format, i.row.edition_line), []).append(i)
    for line in lines.values():
        line.sort(key=lambda i: (i.row.number_value, i.row.id))
        for before, i in pairwise(line):
            if i.facts.first[1] is None and i.at < before.at < i.facts.first[0] * 12 + 12:
                i.at = min(before.at + 0.02, i.facts.first[0] * 12 + 11.99)


def _parts(line: list[Item]) -> list[Block]:
    """A series cut where its writer changes or it paused."""
    parts: list[Block] = []
    for i in line:
        last = parts[-1] if parts else None
        same = last is not None and i.at - last.end <= PAUSE and (not i.keys or not last.keys or i.keys & last.keys)
        if same:
            last.items.append(i)
            last.keys = last.keys & i.keys if last.keys and i.keys else last.keys or i.keys
            last.end = max(last.end, i.until)
        else:
            parts.append(Block([i], i.keys, i.until))
    out: list[Block] = []
    n = 0
    while n < len(parts):
        between = _fill_ins(out[-1], parts, n) if out else 0
        if between:
            before, after = out[-1], parts[n + between]
            for part in parts[n:n + between + 1]:
                before.items += part.items
                before.end = max(before.end, part.end)
            before.keys &= after.keys
            n += between + 1
        else:
            out.append(parts[n])
            n += 1
    return out


def _fill_ins(before: Block, parts: list[Block], n: int) -> int:
    """How many parts from ``n`` on only fill in for the writer of ``before``: each of ``FILL_IN`` comics at most, by whomever
    (files often misspell a writer in one issue after another), and then he goes on; 0 when he does not."""
    held = 0
    for k in range(n, len(parts)):
        part = parts[k]
        if k > n and before.keys & part.keys and part.start - before.end <= PAUSE \
                and len(before.items) + len(part.items) >= 3 * held:
            return k - n
        if len(part.items) > FILL_IN or part.start - before.end > PAUSE:
            return 0
        held += len(part.items)
    return 0


def blocks_of(items: list[Item]) -> list[Block]:
    """Dated ``items`` in blocks (module docstring)."""
    _settle(items)
    series: dict[object, list[Item]] = {}
    for i in items:
        series.setdefault(i.row.series_id or i.row.series_name, []).append(i)
    parts = [p for line in series.values() for p in _parts(sorted(line, key=Item.place))]
    blocks: list[Block] = []
    for part in sorted(parts, key=lambda p: p.items[0].place()):
        line = part.items[0].row.series_id
        # not to an earlier part of the same series: somebody else came in between
        same = [b for b in blocks if b.keys & part.keys and part.start - b.end <= JOIN
                and not any(i.row.series_id == line for i in b.items)]
        if same:
            _join(max(same, key=lambda b: b.end), part)
        else:
            blocks.append(part)
    out: list[Block] = []
    for block in blocks:  # in the order they begin
        if out and out[-1].keys & block.keys:  # nobody else in between
            _join(out[-1], block)
        else:
            out.append(block)
    for block in out:
        block.items.sort(key=Item.place)
    return out


def _join(block: Block, other: Block) -> None:
    block.items += other.items
    block.keys &= other.keys
    block.end = max(block.end, other.end)


def _header(items: list[Item], keys: frozenset[str] = frozenset()) -> dict:
    """{"writers", "from", "to"} of a block; what the user moved into it does not stretch its years."""
    names = Counter(w for i in items for w in i.facts.writers if not keys or M.person_key(w) in keys)
    writers: dict[str, str] = {}
    for name, _ in names.most_common():
        writers.setdefault(M.person_key(name), name)
    dated = [i for i in items if i.facts.first and not i.moved] or [i for i in items if i.facts.first]
    return {"writers": list(writers.values())[:3],
            "from": min((i.facts.first[0] for i in dated), default=None),
            "to": max(((i.facts.last or i.facts.first)[0] for i in dated), default=None)}


def _undated_place(i: Item) -> tuple:
    r = i.row
    return ((r.series_name or "").lower(), r.series_id or 0, r.format or "",
            r.number_value if r.number_value is not None else 1e9, r.year or 9999, r.id)


# --- the saved plan -------------------------------------------------------------------------------------------------

def saved(db: Session, name: str, kind: str) -> ReadingPlan | None:
    """The plan that holds the user's changes to this order (None for a user limited to some libraries: the session's
    rules hide reading plans from him, so he gets the order without them)."""
    slug = tag_slug(name)
    return next((p for p in db.scalars(select(ReadingPlan).where(ReadingPlan.mode == MODE, ReadingPlan.kind == kind)
                                       .order_by(ReadingPlan.id)) if tag_slug(p.scope_name or "") == slug), None)


def find(db: Session, name: str, kind: str) -> tuple[ReadingPlan | None, str]:
    """(the saved plan, the name the order goes by) for a name as it was typed or stood in an address. A plan is kept
    under the library's spelling, so it is looked for under that one too."""
    plan = saved(db, name, kind)
    if plan is None and (known := spelled(db, name)):
        plan, name = saved(db, known, kind), known
    return plan, (plan.scope_name if plan is not None else None) or name


def ensure(db: Session, name: str, kind: str) -> ReadingPlan:
    """The saved plan of the name, made when there is none. ValueError without comics of it."""
    plan, name = find(db, name, kind)
    if plan is None:
        found = candidates(db, name, kind)
        if not found:
            raise ValueError("Nothing of this character is in the library")
        plan = ReadingPlan(universe=name, kind=kind, title=name, mode=MODE, scope_kind="character", scope_name=name,
                           plan_json=json.dumps({"nodes": [], "edges": []}), source="dates",
                           seen_ids_json=json.dumps(sorted(found)))
        db.add(plan)
        db.flush()
    return plan


def is_published(plan: ReadingPlan) -> bool:
    return plan.mode == MODE


def _nodes(plan: ReadingPlan) -> list[dict]:
    return json.loads(plan.plan_json or "{}").get("nodes") or []


def set_lock(db: Session, plan: ReadingPlan, locked: bool) -> None:
    """A lock keeps the order as it is now; without it the order is worked out again."""
    if locked and not plan.locked:
        blocks, undated, _ = _order(db, plan.scope_name, plan.kind, plan)
        nodes = [{"key": f"n{n}", "label": " & ".join(head["writers"]), "note": None, "phase": None,
                  "from": head["from"], "to": head["to"], "writers": head["writers"],
                  "comic_ids": [i.id for i in items]} for n, (head, items) in enumerate(blocks, 1)]
        if undated:
            nodes.append({"key": "undated", "label": "", "note": None, "phase": None, "undated": True,
                          "comic_ids": [i.id for i in undated]})
        plan.plan_json = json.dumps({"nodes": nodes, "edges": []}, ensure_ascii=False)
    elif not locked and plan.locked:
        plan.plan_json = json.dumps({"nodes": [], "edges": []})
    plan.locked = locked


def recalculate(db: Session, plan: ReadingPlan) -> dict:
    """"Recalculate" of a saved order. It is always worked out from what the library holds now, so what is left to do is
    to take the comics that came since the last time as seen. No AI."""
    counts = brief(db, plan)
    diff = {"added": counts["new_matching"], "removed": 0, "moved": 0}
    plan.seen_ids_json = json.dumps(sorted(candidates(db, plan.scope_name or "", plan.kind)))
    plan.updated_at = utcnow()
    plan.last_diff_json = json.dumps(diff)
    return diff


def brief(db: Session, plan: ReadingPlan, names: reading_plans.Names | None = None) -> dict:
    """{"comic_count", "new_matching"} of a saved order, for the list of plans (``names``: shared by the whole list)."""
    changes = order_corrections.read(plan)
    guests, _ = members(db, plan.scope_name or "", plan.kind, changes["in"], names)
    own = {i for i, guest in guests.items() if not guest} - changes["out"]
    if plan.locked:
        kept = {i for n in _nodes(plan) for i in n.get("comic_ids") or []}
        return {"comic_count": len(kept & set(guests)), "new_matching": len(own - kept)}
    return {"comic_count": len(own), "new_matching": len(own - set(reading_plans._ids(plan.seen_ids_json)))}


# --- the order ------------------------------------------------------------------------------------------------------

def _order(db: Session, name: str, kind: str, plan: ReadingPlan | None, with_guests: bool = False) \
        -> tuple[list[tuple[dict, list[Item]]], list[Item], dict]:
    """([(header, items)], the undated, {"out": items, "guests": n, "new": ids, "stored": {comic: StoryDate rows}}) as
    the library and the user's changes make it, or as a locked plan holds it."""
    changes = order_corrections.read(plan)
    guests, held = members(db, name, kind, changes["in"])
    locked = plan is not None and bool(plan.locked)
    kept = {i for n in _nodes(plan) for i in n.get("comic_ids") or []} if locked else set()
    own = {i for i, guest in guests.items() if not guest}
    if locked and (missing := kept - set(guests)):  # a comic that lost its tag since is still in the order
        extra = story_dates.rows(db, _there(db, missing, kind))
        held, guests = held + extra, guests | {c.id: False for c in extra}
    facts, stored = story_dates.facts(db, held, reading_plans._plan_libraries(db, kind))
    items = {c.id: Item(c, facts[c.id], M.person_keys(facts[c.id].writers), facts[c.id].at, guests[c.id]) for c in held}
    out = sorted((items[i] for i in changes["out"] if i in items and i not in kept), key=_undated_place)
    more = {"out": out, "guests": sum(guests.values()), "stored": stored, "new": set()}
    if locked:
        blocks, undated = [], []
        for n in _nodes(plan):
            here = [items[i] for i in n.get("comic_ids") or [] if i in items]
            if n.get("undated"):
                undated = here
            elif here:
                blocks.append(({"writers": n.get("writers") or [], "from": n.get("from"), "to": n.get("to")}, here))
        return blocks, undated, more | {"new": own - changes["out"] - kept}
    shown = [i for i in items.values() if with_guests or not i.guest]
    made = blocks_of([i for i in shown if i.facts.first])
    undated = sorted((i for i in shown if not i.facts.first), key=_undated_place)
    groups = [[i.id for i in b.items] for b in made] + [[i.id for i in undated]]
    for i in order_corrections.applied(groups, changes["moves"]):
        items[i].moved = True
    left = [[items[i] for i in g if i not in changes["out"]] for g in groups]
    blocks = [(_header(g, b.keys), g) for b, g in zip(made, left) if g]
    if plan is not None:
        more["new"] = own - changes["out"] - set(reading_plans._ids(plan.seen_ids_json))
    return blocks, left[-1], more


def _there(db: Session, ids: set[int], kind: str) -> list[int]:
    libs, wanted = reading_plans._plan_libraries(db, kind), sorted(ids)
    return [i for n in range(0, len(wanted), 900) for i in db.scalars(
        reading_plans._visible(select(Comic.id), libs).where(Comic.id.in_(wanted[n:n + 900])))]


def view(db: Session, user_id: int, name: str, kind: str, *, with_guests: bool = False, admin: bool = False) -> dict:
    """The whole page. ``admin``: also what he took out, and what the AI could be asked."""
    from ..api.common import cover_url, progress_dict, progress_map

    plan, name = find(db, name, kind)
    blocks, undated, more = _order(db, name, kind, plan, with_guests)
    order = [i for _, items in blocks for i in items] + undated
    everything = order + more["out"]
    ids = {i.row.series_id for i in everything if i.row.series_id}
    series = {s.id: s for n in range(0, len(ids), 900) for s in db.execute(
        select(Series.id, Series.name, Series.year, Series.creative_json).where(Series.id.in_(sorted(ids)[n:n + 900])))}
    progress = progress_map(db, user_id, [i.id for i in everything])
    done = {i.id for i in order if (p := progress.get(i.id)) and p.completed}
    known = {pair for i in order if i.id in done for pair in i.facts.issues}
    read_inside = {i.id for i in order if i.id not in done and i.facts.whole and i.facts.issues
                   and i.facts.issues <= known}
    following = next((i.id for i in order if i.id not in done and i.id not in read_inside), None)

    def entry(i: Item) -> dict:
        r, s = i.row, series.get(i.row.series_id)
        by_user = more["stored"].get(r.id, {}).get(story_dates.USER)
        series_name = s.name if s else r.series_name
        volume = r.volume if s and s.creative_json and r.volume and r.format in story_dates.SINGLES \
            and 1930 <= r.volume <= 2100 else None
        return {"id": r.id, "series_id": r.series_id, "series_name": series_name, "edition_line": r.edition_line,
                "run_volume": volume, "title": r.title, "number": r.number, "number_kind": r.number_kind,
                "number_last": r.number_last, "volume": r.volume, "format": r.format, "language": r.language,
                "year": r.year, "month": r.month, "cover_url": cover_url(r), "progress": progress_dict(progress.get(r.id)),
                "issues": coverage.reprints(r, series_name), "writers": list(i.facts.writers),
                "first": i.facts.first, "last": i.facts.last, "source": i.facts.source, "since": i.facts.since,
                "set_date": bool(by_user and by_user.year), "set_writer": bool(by_user and by_user.writer), "guest": i.guest, "moved": i.moved,
                "new": r.id in more["new"], "read_inside": r.id in read_inside}

    return {
        "name": name, "kind": kind, "count": len(order), "read": len(done), "next_id": following,
        "guests": more["guests"], "with_guests": with_guests and not (plan is not None and plan.locked),
        "plan": {"id": plan.id, "locked": bool(plan.locked), "new": len(more["new"]),
                 "changed": bool(plan.corrections_json)} if plan is not None else None,
        "blocks": [head | {"items": [entry(i) for i in items]} for head, items in blocks],
        "undated": [entry(i) for i in undated],
        "out": [entry(i) for i in more["out"]] if admin else [],
        "ask_ai": len(story_dates.askable([(i.row, i.facts) for i in order], more["stored"])) if admin else 0,
    }
