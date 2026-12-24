"""The character or title above the runs: "Spider-Man" holds every run, mini-series and single book of Spider-Man.

A series is a run (one title from one start year), so a library of collected editions has thousands of them, most
holding one book. This is the level above, for browsing only: it is worked out from the database when it is asked for,
changes no series and moves no file. A series can be in several groups ("Spider-Man/Deadpool" is in both).

What decides (``of_series``):

1. the group the user chose for the series (``Series.title_group``) stands alone;
2. else the universes its name names (``universe_tags``: characters, teams and franchises, aliases included);
3. else its own title without the subtitle: "Locke & Key: Crown of Shadows" is in "Locke & Key", and "Example Hero Team
   Prelude" in "Example Hero Team" when the library has that title (``_shorter``).

A series of the third kind is *also* shown under the universe most of its files name in their titles, or most of its
collected issues come from (``MOST``): "The Long Night" with a list of Batman issues is in "Batman" too. It keeps its
own place, because an event's list says who takes part, not whose book it is.

A group's key is ``u:<name>`` (a universe) or ``t:<series key>`` (a title).
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from functools import lru_cache

from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from ..models import Comic, Publisher, Series
from . import series_match as M
from . import universe_tags
from .browse_sort import ignores_articles
from .filename_parser import series_key
from .sort_names import sort_key

MOST = 0.6  # the share of a series' collected issues one universe or title needs
_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}")
_SUBTITLE = re.compile(r"\s*(?::|[-–—]\s)\s*")  # ("Example Hero- Origin": a colon a file name could not have)
_TAIL = re.compile(r"\s+(?:annuals?|(?:modern\s+era\s+)?epic(?:\s+collection)?)$", re.IGNORECASE)

Group = tuple[str, str]  # (key, name)


def _universe(name: str) -> Group:
    return f"u:{name}", name


@lru_cache(maxsize=65536)
def _named(text: str, _index: int) -> tuple[str, ...]:
    return tuple(universe_tags.find(text))


def named(text: str | None) -> tuple[str, ...]:
    """The universes a name names (remembered per loaded universe list)."""
    return _named(text, id(universe_tags.index())) if text and text.strip() else ()


def head(name: str, publishers: frozenset[str] = frozenset()) -> str:
    """A title without its brackets, its edition line and its subtitle. A name that begins with its publisher
    ("Example Press: The Book") keeps the subtitle: the publisher is no title."""
    text = " ".join(_BRACKETS.sub(" ", M.head_title(name or "")).split()) or (name or "").strip()
    parts = [p for p in _SUBTITLE.split(text) if p.strip()]
    if len(parts) > 1 and series_key(parts[0]) and series_key(parts[0]) not in publishers:
        text = parts[0].strip()
    return _TAIL.sub("", text) or text


def _title(name: str) -> Group:
    """The group of a title: the universe it is the whole name of, else the title itself."""
    if (universe := universe_tags.canonical(name)) is not None:
        return _universe(universe)
    return f"t:{series_key(name) or name.casefold()}", name


def _collected(texts) -> Counter:
    """{title as the lists write it: issues} of the readable collected ranges."""
    out: Counter = Counter()
    for text in texts:
        try:
            ranges = json.loads(text)
        except (TypeError, ValueError):
            continue
        for r in ranges if isinstance(ranges, list) else ():
            title = (r.get("title") or "").strip() if isinstance(r, dict) else ""
            if title and M._CLEAN_LABEL.match(title):
                out[title] += max(1, len(M._numbers(r)))
    return out


def of_series(db: Session, series: list[Series]) -> dict[int, list[Group]]:
    """{series id: its groups} (at least one each; the first is the main one)."""
    out: dict[int, list[Group]] = {}
    left: list[Series] = []
    for s in series:
        if s.title_group:
            out[s.id] = [_title(s.title_group)]
        elif names := named(s.name):
            out[s.id] = [_universe(n) for n in names]
        else:
            left.append(s)
    if not left:
        return out
    publishers = frozenset(series_key(n) for n in db.scalars(select(Publisher.name)) if n)
    heads = _shorter({s.id: _title(head(s.name, publishers)) for s in left})
    known = {key for key, _ in heads.values()}
    titles: dict[int, list] = defaultdict(list)
    lists: dict[int, list] = defaultdict(list)
    ids = [s.id for s in left]
    for at in range(0, len(ids), 900):
        for sid, title, collected in db.execute(select(Comic.series_id, Comic.title, Comic.collected_json).where(
                Comic.series_id.in_(ids[at:at + 900]), Comic.trashed.is_(False))):
            titles[sid].append(title)
            if collected:
                lists[sid].append(collected)
    for s in left:
        own = heads[s.id]
        votes = Counter(n for title in titles[s.id] for n in named(title)[:1])
        if votes and (best := votes.most_common(1)[0])[1] * 2 > len(titles[s.id]):
            also = _universe(best[0])
        else:
            also = _from_lists(_collected(lists[s.id]), known, publishers)
        out[s.id] = [own, also] if also and also != own else [own]
    return out


def _shorter(heads: dict[int, Group]) -> dict[int, Group]:
    """Titles that begin with another title of the library, or with a universe's whole name, join it: "What If...?
    Example" -> "What If". Two words at least: one word ("Strange") begins too many other names."""
    by_words = {universe_tags.key(name): (key, name) for key, name in sorted(heads.values(), key=lambda g: g[1])}
    out = {}
    for sid, (key, name) in heads.items():
        parts = universe_tags.key(name)
        found = None
        for size in range(len(parts) - 1, 1, -1):
            text = " ".join(parts[:size])
            if (universe := universe_tags.canonical(text)) is not None:
                found = _universe(universe)
            else:
                found = by_words.get(parts[:size])
            if found:
                break
        out[sid] = found or (key, name)
    return out


def _from_lists(collected: Counter, known: set[str], publishers: frozenset[str]) -> Group | None:
    total = sum(collected.values())
    votes: Counter = Counter()
    for title, issues in collected.items():
        names = named(title)
        group = _universe(names[0]) if names else _title(head(title, publishers))
        if names or group[0] in known:
            votes[group] += issues
    if not votes:
        return None
    group, issues = votes.most_common(1)[0]
    return group if issues >= MOST * total else None


_known: dict[int, tuple] = {}  # library id -> (what it was made from, {series id: groups})


def of_library(db: Session, library_id: int) -> dict[int, list[Group]]:
    """The groups of every series of a library, kept until a series or a comic of it changes. Always the whole
    library: a filter of the list must not change which group a series is in."""
    rows = list(db.scalars(select(Series).options(load_only(Series.id, Series.name, Series.title_group))
                           .where(Series.library_id == library_id).order_by(Series.id)))
    made_from = (hash(tuple((s.id, s.name, s.title_group) for s in rows)), id(universe_tags.index()), *db.execute(
        select(func.count(Comic.id), func.max(Comic.updated_at), func.sum(Comic.series_id)).where(
            Comic.library_id == library_id, Comic.trashed.is_(False))).one())
    kept = _known.get(library_id)
    if kept is None or kept[0] != made_from:
        kept = _known[library_id] = (made_from, of_series(db, rows))
    return kept[1]


def _of_items(db: Session, items: list[dict]) -> dict[int, list[Group]]:
    out: dict[int, list[Group]] = {}
    for library_id in {i["library_id"] for i in items}:
        out.update(of_library(db, library_id))
    return out


def cards(db: Session, items: list[dict], sort: str = "name") -> list[dict]:
    """The group cards of these series cards (``GET /series`` items, in their order): a group stands where its first
    series stood, so every order of the series list works here too; by name: the groups' own names."""
    groups = _of_items(db, items)
    held: dict[str, list[dict]] = {}
    names: dict[str, Counter] = defaultdict(Counter)
    for item in items:
        for key, name in groups.get(item["id"], ()):
            held.setdefault(key, []).append(item)
            names[key][name] += item["count"]
    out = []
    for key, mine in held.items():
        # the cover: the biggest series that is this group's alone (a team-up only when there is no other)
        main = max(mine, key=lambda i: (len(groups[i["id"]]) == 1, i["count"], -i["id"]))
        years = [y for i in mine if (y := i["year"])]
        out.append({
            "key": key,
            "name": names[key].most_common(1)[0][0],
            "series": len(mine),
            "count": sum(i["count"] for i in mine),
            "read_count": sum(i["read_count"] for i in mine),
            "in_progress": any(i["in_progress"] for i in mine),
            "new_count": sum(i["new_count"] for i in mine),
            "year": min(years) if years else None,
            "cover_url": main["cover_url"],
            # one series: the card opens it at once
            "series_id": mine[0]["id"] if len(mine) == 1 else None,
            **({"similar": True} if mine[0].get("similar") else {}),  # a search that nothing matches
        })
    if sort == "name":
        ignore = ignores_articles(db)
        out.sort(key=lambda g: sort_key(g["name"], ignore))
    return out


def members(db: Session, items: list[dict], key: str) -> list[dict]:
    """The series cards of one group, in the list's order, each with the group's name (``title_name``)."""
    groups = _of_items(db, items)
    mine = [(i, name) for i in items for k, name in groups.get(i["id"], ()) if k == key]
    names = Counter(name for _, name in mine)
    return [{**i, "title_name": names.most_common(1)[0][0]} for i, _ in mine]
