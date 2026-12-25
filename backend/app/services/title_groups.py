"""The character or title above the runs: "Spider-Man" holds every run, mini-series and single book of Spider-Man.

A series is a run (one title from one start year), so a library of collected editions has thousands of them, most
holding one book. This is the level above, for browsing only: it is worked out from the database when it is asked for,
changes no series and moves no file. A series can be in several groups ("Spider-Man/Deadpool" is in both).

What decides (``of_library``):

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
from sys import intern
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import install_language
from ..models import Comic, Publisher, Series
from . import series_match as M
from . import universe_tags
from .filename_parser import series_key
from .sort_names import sort_key
from .tag_filter import edition_words

MOST = 0.6  # the share of a series' collected issues one universe or title needs
_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}")
_SUBTITLE = re.compile(r"\s*(?::|[-–—]\s)\s*")  # ("Example Hero- Origin": a colon a file name could not have)
_TAIL = re.compile(r"\s+(?:annuals?|(?:modern\s+era\s+)?epic(?:\s+collection)?)$", re.IGNORECASE)

Group = tuple[str, str]  # (key, name)


def _universe(name: str) -> Group:
    return f"u:{name}", name


def named(text: str | None) -> tuple[str, ...]:
    """The universes a name names."""
    return tuple(universe_tags.find(text)) if text and text.strip() else ()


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


class _Name(NamedTuple):
    """What the name of a series says by itself."""

    made_from: int  # the hash of the name and the user's choice
    groups: list[Group] | None  # the choice or the universes: nothing else decides
    head: Group  # else its own title
    words: tuple[str, ...]  # of the title
    begins: tuple[int, Group | None]  # the universe whose whole name the title begins with, in how many words


class _Told(NamedTuple):
    """What the files of a series say: the group most of them (or of their collected issues) belong to, if there is one."""

    made_from: int  # the hash of their texts
    group: Group | None = None
    sure: bool = False  # a universe; else it counts when the library has that title


class _Kept(NamedTuple):
    """A library between two questions. The names and the texts are read anew every time; what they say is worked out again
    only for the series whose own changed, so a scan that writes items for days does not cost the whole library each time."""

    lists: tuple  # the publishers, the data lists, the language: another one of these, and nothing is kept
    publishers: frozenset[str]
    names: dict[int, _Name]
    own: dict[int, Group]  # {series without a choice or a universe: its title, or the shorter one it joins}
    known: set[str]  # the titles of the library
    told: dict[int, _Told]


_kept: dict[int, _Kept] = {}  # by library


def _name(name: str, chosen: str | None, publishers: frozenset[str]) -> _Name:
    made_from = hash((name, chosen))
    if chosen:
        return _Name(made_from, [_title(chosen)], ("", ""), (), (0, None))
    if universes := named(name):
        return _Name(made_from, [_universe(n) for n in universes], ("", ""), (), (0, None))
    group = _title(head(name, publishers))
    words = tuple(map(intern, universe_tags.key(group[1])))  # (many titles, the same words)
    for size in range(len(words) - 1, 1, -1):
        if (universe := universe_tags.canonical(" ".join(words[:size]))) is not None:
            return _Name(made_from, None, group, words, (size, _universe(universe)))
    return _Name(made_from, None, group, words, (0, None))


def _by_name(db: Session, library_id: int) -> _Kept | None:
    """The library with the names of its series as they are now; None: no series this session may see."""
    rows = db.execute(select(Series.id, Series.name, Series.title_group).where(Series.library_id == library_id)
                      .order_by(Series.id)).all()
    if not rows:
        return None
    # every publisher (of the table: whoever asks, the groups of a library are the same)
    publishers = tuple(db.scalars(select(Publisher.__table__.c.name).order_by(Publisher.__table__.c.id)))
    lists = (publishers, universe_tags.index(), edition_words(), install_language.current())
    kept = _kept.get(library_id)
    if kept is None or kept.lists != lists:
        kept = _Kept(lists, frozenset(series_key(n) for n in publishers if n), {}, {}, set(), {})
    names = {sid: known if (known := kept.names.get(sid)) is not None and known.made_from == hash((name, chosen))
             else _name(name, chosen, kept.publishers) for sid, name, chosen in rows}
    if len(names) != len(kept.names) or any(n is not kept.names.get(sid) for sid, n in names.items()):
        own = _shorter({sid: n for sid, n in names.items() if not n.groups})
        kept = _kept[library_id] = kept._replace(names=names, own=own, known={key for key, _ in own.values()})
    return kept


def _shorter(names: dict[int, _Name]) -> dict[int, Group]:
    """Titles that begin with another title of the library, or with a universe's whole name, join it: "What If...?
    Example" -> "What If". Two words at least: one word ("Strange") begins too many other names."""
    by_words = {n.words: n.head for n in sorted(names.values(), key=lambda n: n.head[1])}
    out = {}
    for sid, n in names.items():
        universe_size, universe = n.begins
        found = next((group for size in range(len(n.words) - 1, max(universe_size, 1), -1)
                      if (group := by_words.get(n.words[:size]))), universe)
        out[sid] = found or n.head
    return out


def _tell(made_from: int, titles: list, lists: list, publishers: frozenset[str]) -> _Told:
    votes = Counter(n for title in titles for n in named(title)[:1])
    if votes and (best := votes.most_common(1)[0])[1] * 2 > len(titles):
        return _Told(made_from, _universe(best[0]), True)
    collected = _collected(lists)
    issues, universes = Counter(), Counter()
    for title, n in collected.items():
        group = _universe(names[0]) if (names := named(title)) else _title(head(title, publishers))
        issues[group] += n
        universes[group] += n if names else 0
    enough = MOST * issues.total()
    if not issues or (most := issues.most_common(1)[0])[1] < enough:
        return _Told(made_from)
    return _Told(made_from, most[0], universes[most[0]] >= enough)


def _with_files(db: Session, kept: _Kept, series_ids: list[int]) -> tuple[dict[int, list[Group]], dict[int, _Told]]:
    """({series: its groups}, {series: what its files say now}) of series whose name alone does not decide."""
    out, told = {}, {}
    for at in range(0, len(series_ids), 900):
        texts: dict[int, tuple[list, list]] = {sid: ([], []) for sid in series_ids[at:at + 900]}
        for sid, title, collected in db.execute(select(Comic.series_id, Comic.title, Comic.collected_json).where(
                Comic.series_id.in_(texts), Comic.trashed.is_(False))):
            texts[sid][0].append(title)
            if collected:
                texts[sid][1].append(collected)
        for sid, (titles, lists) in texts.items():
            made_from = hash((tuple(titles), tuple(lists)))
            before = kept.told.get(sid)
            told[sid] = before if before and before.made_from == made_from else _tell(
                made_from, titles, lists, kept.publishers)
            own, (_, also, sure) = kept.own[sid], told[sid]
            out[sid] = [own, also] if also and also != own and (sure or also[0] in kept.known) else [own]
    return out, told


def of_library(db: Session, library_id: int) -> dict[int, list[Group]]:
    """{series: its groups} of a library (at least one each; the first is the main one). Always the whole library: a
    filter of the list must not change which group a series is in."""
    kept = _by_name(db, library_id)
    if kept is None:
        return {}
    groups, told = _with_files(db, kept, list(kept.own))
    if _kept.get(library_id) is kept:
        _kept[library_id] = kept._replace(told=told)
    return {sid: n.groups for sid, n in kept.names.items() if n.groups} | groups


def of_series(db: Session, series: Series) -> list[Group]:
    """The groups of one series, without the files of the others."""
    kept = _by_name(db, series.library_id)
    if kept is None or series.id not in kept.names:
        return []
    return kept.names[series.id].groups or _with_files(db, kept, [series.id])[0][series.id]


def _of_items(db: Session, items: list[dict]) -> dict[int, list[Group]]:
    out: dict[int, list[Group]] = {}
    for library_id in {i["library_id"] for i in items}:
        out.update(of_library(db, library_id))
    return out


def cards(db: Session, items: list[dict], sort: str = "name", ignore_articles: bool = False) -> list[dict]:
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
        out.sort(key=lambda g: sort_key(g["name"], ignore_articles))
    return out


def members(db: Session, items: list[dict], key: str) -> list[dict]:
    """The series cards of one group, in the list's order, each with the group's name (``title_name``)."""
    groups = _of_items(db, items)
    mine = [(i, name) for i in items for k, name in groups.get(i["id"], ()) if k == key]
    names = Counter(name for _, name in mine)
    return [{**i, "title_name": names.most_common(1)[0][0]} for i, _ in mine]
