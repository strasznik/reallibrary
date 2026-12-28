"""What the user changed in an order by publication date (``ReadingPlan.corrections_json``, services/publication_order.py):

* ``out``: comics taken out of it; ``in``: guest appearances that belong to it;
* ``moves``: comics put next to another one: {"id", "anchor", "side": "before" | "after"}, in the order they were made.

A move names a neighbour, not a position, so it still means the same place after new comics came in; one whose neighbour
is gone does nothing, and the comic is where its date puts it."""

from __future__ import annotations

import json

BEFORE, AFTER = "before", "after"
MAX_MOVES = 1000


def read(plan) -> dict:
    """{"out": set, "in": set, "moves": list} of a plan (or None: nothing changed)."""
    try:
        data = json.loads(plan.corrections_json or "{}") if plan is not None else {}
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}

    def ids(name: str) -> set[int]:
        found = data.get(name)
        return {i for i in found if isinstance(i, int)} if isinstance(found, list) else set()

    moves = data.get("moves")
    return {"out": ids("out"), "in": ids("in"),
            "moves": [m for m in moves if isinstance(m, dict) and isinstance(m.get("id"), int)
                      and isinstance(m.get("anchor"), int) and m.get("side") in (BEFORE, AFTER)]
            if isinstance(moves, list) else []}


def write(plan, data: dict) -> None:
    plan.corrections_json = json.dumps({"out": sorted(data["out"]), "in": sorted(data["in"]), "moves": data["moves"]}) \
        if any(data.values()) else None


def named(data: dict) -> set[int]:
    return data["out"] | data["in"] | {i for m in data["moves"] for i in (m["id"], m["anchor"])}


def without(data: dict, gone: set[int]) -> dict:
    return {"out": data["out"] - gone, "in": data["in"] - gone,
            "moves": [m for m in data["moves"] if m["id"] not in gone and m["anchor"] not in gone]}


def moved(data: dict, comic_id: int, anchor: int | None, side: str) -> dict:
    """``comic_id`` next to ``anchor`` (None: back to where its date puts it). Its earlier moves go, unless a later move
    of another comic was made next to it: that one was meant for the place it had then."""
    moves: list[dict] = []
    leaned_on = False
    for m in reversed(data["moves"]):
        if m["id"] == comic_id and (anchor is None or not leaned_on):
            continue
        leaned_on = leaned_on or m["anchor"] == comic_id
        moves.append(m)
    moves.reverse()
    if anchor is not None:
        moves.append({"id": comic_id, "anchor": anchor, "side": side})
    return {**data, "moves": moves[-MAX_MOVES:]}


def applied(groups: list[list[int]], moves: list[dict]) -> set[int]:
    """Does the moves on ``groups`` of comic ids (blocks, one after the other). The ids that are where a move put them."""
    held = {i: g for g in groups for i in g}
    done = set()
    for m in moves:
        comic_id, anchor = m["id"], m["anchor"]
        if comic_id == anchor or comic_id not in held or anchor not in held:
            continue
        held[comic_id].remove(comic_id)
        group = held[anchor]
        group.insert(group.index(anchor) + (m["side"] == AFTER), comic_id)
        held[comic_id] = group
        done.add(comic_id)
    return done
