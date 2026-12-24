"""Tags are universes: a few general names that work for every kind of item.

A tag (``Tag.kind == "tag"``) names the universe, the franchise or the main character an item belongs to:
"Spider-Man", "Hulk", "Power Rangers", "Star Wars", "Wiedźmin". Everything else a source knows about an item stays in
its own place: ComicVine's and ComicInfo.xml's characters, teams, locations, story arcs, concepts and genres are tags of
those kinds (shown folded as details, never on the Tags page as tags), creators in ``creators_json``, the publisher,
the year and the format in their fields.

The shared list ``app/data/universe_tags.json`` (loaded and checked by ``data_lists``) is the starting vocabulary:
one entry per universe with its ``name``, an optional Polish ``pl`` name (used on an install whose language is
Polish), ``aliases`` (other spellings, translations, sub-series, main characters) and ``titles`` (names that are
also plain words: only a whole series name, or its part before a colon, counts).

* ``display(entry)``: the name this install writes (``pl`` on a Polish install, else ``name``);
* ``find(text)``: the universes a series name, a title or a tag names, in order: a whole-name match first (titles
  included; also in front of an edition, a number or a creator: "Persona 5", "Invincible Compendium"), then every
  alias found as whole words, a longer alias winning over a shorter one inside it, left to right ("She-Hulk" is not
  "Hulk", "Spider-Man/Deadpool" is both);
* ``canonical(name)``: the universe a whole name is a spelling of (None: none).

Names are compared as ``dump_search.fold`` words (case, diacritics, punctuation ignored; "ł" is "l"); a leading
"The" of a spelling is ignored ("The Flash" = "Flash"). Used by the automatic tags (``library.apply_default_tags``,
``library.set_tags``), the tag suggestions' vocabulary (``autotag.vocabulary``) and the universe cleanup
(``services/universe_cleanup.py``).
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

FIELDS = {"name", "pl", "aliases", "titles"}
MAX_WORDS = 8  # words of the longest spelling the scan looks for
MAX_NAME = 120


@dataclass(frozen=True)
class Universe:
    name: str
    pl: str | None
    aliases: tuple[str, ...]
    titles: tuple[str, ...]

    def spellings(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((self.name, *((self.pl,) if self.pl else ()), *self.aliases, *self.titles)))


def words(text: str | None) -> tuple[str, ...]:
    """Folded words of a name: "The Amazing Spider-Man (2018)" -> ("the", "amazing", "spider", "man", "2018")."""
    from .dump_search import fold

    return tuple(fold(text).split())


def key(text: str | None) -> tuple[str, ...]:
    """The comparison key of one spelling: its folded words without a leading "the" ("The Flash" = "Flash")."""
    parts = words(text)
    return parts[1:] if len(parts) > 1 and parts[0] == "the" else parts


# --- the shipped list (shape "universes" of data_lists) --------------------------------------------------------------

class ListError(ValueError):
    """A problem of the data file (data_lists turns it into DataFileError naming the file)."""


def _texts(value, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ListError(f"{where} must be a list of non-empty texts")
    out = tuple(" ".join(v.split()) for v in value)
    if any(len(v) > MAX_NAME for v in out):
        raise ListError(f"{where}: a name is longer than {MAX_NAME} characters")
    return out


def parse(items) -> tuple[Universe, ...]:
    """The ``universes`` of the data file, checked: known fields only, a ``name`` each, no spelling (compared as
    ``key``) that belongs to two universes or is listed twice for one (the name or the Polish name may also be one of
    its own ``titles``: then it counts only as a whole name), every spelling with a letter or a digit and at most
    ``MAX_WORDS`` words."""
    if not isinstance(items, list) or not items:
        raise ListError("'universes' must be a list of universes ({\"name\": ..., \"aliases\": [...]})")
    out: list[Universe] = []
    owner: dict[tuple[str, ...], str] = {}
    for i, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise ListError(f"universe {i + 1} needs a 'name'")
        name = " ".join(item["name"].split())
        where = f"universe {name!r}"
        unknown = set(item) - FIELDS
        if unknown:
            raise ListError(f"{where}: unknown field {min(unknown)!r}")
        pl = item.get("pl")
        if pl is not None and (not isinstance(pl, str) or not pl.strip()):
            raise ListError(f"{where}: 'pl' must be a name")
        pl = " ".join(pl.split()) if pl else None
        aliases = _texts(item.get("aliases"), f"{where}: 'aliases'")
        titles = _texts(item.get("titles"), f"{where}: 'titles'")
        heads = [name] + ([pl] if pl else [])
        if any(len(v) > MAX_NAME for v in heads):
            raise ListError(f"{where}: a name is longer than {MAX_NAME} characters")
        word_keys: set[tuple[str, ...]] = set()
        title_keys: set[tuple[str, ...]] = set()
        for spelling, is_title in [*((s, False) for s in (*heads, *aliases)), *((t, True) for t in titles)]:
            k = key(spelling)
            if not k:
                raise ListError(f"{where}: {spelling!r} has no letter or digit")
            if len(k) > MAX_WORDS:
                raise ListError(f"{where}: {spelling!r} has more than {MAX_WORDS} words")
            heads_keys = {key(h) for h in heads}
            if (k in title_keys) or (not is_title and k in word_keys) or (is_title and k in word_keys
                                                                          and k not in heads_keys):
                raise ListError(f"{where}: {spelling!r} is listed twice")
            (title_keys if is_title else word_keys).add(k)
            if k in owner and owner[k] != name:
                raise ListError(f"{where}: {spelling!r} is already a spelling of {owner[k]!r}")
            owner[k] = name
        out.append(Universe(name, pl, aliases, titles))
    return tuple(out)


# --- the index -------------------------------------------------------------------------------------------------------

_lock = threading.Lock()
_index: dict | None = None


def entries() -> tuple[Universe, ...]:
    from .data_lists import shipped

    return shipped("universe_tags")


def _build() -> dict:
    whole: dict[tuple[str, ...], Universe] = {}  # every spelling: a whole name of one of them is that universe
    scan: dict[tuple[str, ...], Universe] = {}  # spellings matched as words anywhere (titles only as a whole name)
    for u in entries():
        title_keys = {key(t) for t in u.titles}
        for spelling in u.spellings():
            k = key(spelling)
            whole.setdefault(k, u)
            if k not in title_keys:
                scan.setdefault(k, u)
    return {"whole": whole, "scan": scan, "longest": max((len(k) for k in scan), default=1)}


def index() -> dict:
    global _index
    if _index is None:
        built = _build()
        with _lock:
            _index = built
    return _index


def invalidate() -> None:
    """Built again at the next use (tests that swap the data directory)."""
    global _index
    with _lock:
        _index = None


def display(u: Universe) -> str:
    """The name this install writes: the Polish name on a Polish install, else the name."""
    from ..install_language import current

    return u.pl if u.pl and current() == "pl" else u.name


def display_names() -> list[str]:
    """Every universe as this install writes it (the tag suggestions' vocabulary, the starter tags)."""
    return [display(u) for u in entries()]


_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}")
_HEAD = re.compile(r"\s*(?::|\s[-–—]\s)\s*")
_TEAM_UP = re.compile(r"\s*(?:&|/|\+|\bvs\.?(?=\s)|\bversus\b|\band\b)\s*", re.IGNORECASE)


def _whole(k: tuple[str, ...], whole: dict[tuple[str, ...], Universe]) -> Universe | None:
    """The universe a whole name is, also in front of what only says which edition or part it is: "by <creator>" (two
    words at least: "Halo by Night" is a name), then, from the end, words of an edition (``tag_filter.edition_words``)
    and numbers of up to three digits (a longer one is a year or part of the name: "Blade Runner 2049")."""
    from .tag_filter import edition_words

    if k in whole:
        return whole[k]
    n = k.index("by", 1) if "by" in k[1:-2] else len(k)
    edition = edition_words().values()
    while n > MAX_WORDS or k[:n] not in whole:
        last = k[n - 1]
        if n == 1 or not (any(last in found for found in edition) or (last.isdecimal() and len(last) < 4)):
            return None
        n -= 1
    return whole[k[:n]]


def whole_keys(text: str) -> list[tuple[str, ...]]:
    """The keys a name counts as a whole name with: the name without brackets, its part before a colon or a dash,
    and each name of a team-up in that part ("Blade: Vampire Hunter (1994)" -> blade vampire hunter, blade;
    "Deadpool & Cable" -> deadpool cable, deadpool, cable)."""
    base = " ".join(_BRACKETS.sub(" ", text or "").split())
    head = _HEAD.split(base, maxsplit=1)[0]
    parts = [base, head, *_TEAM_UP.split(head)]
    return [k for k in dict.fromkeys(key(p) for p in parts) if k]


def lookup(text: str | None) -> list[Universe]:
    """The universes a name names (see the module text), each once, in order."""
    if not text or not text.strip():
        return []
    idx = index()
    found: list[Universe] = []
    for k in whole_keys(text):
        u = _whole(k, idx["whole"])
        if u is not None and u not in found:
            found.append(u)
    tokens = words(_BRACKETS.sub(" ", text))
    scan, longest = idx["scan"], idx["longest"]
    i = 0
    while i < len(tokens):
        for size in range(min(longest, len(tokens) - i), 0, -1):
            u = scan.get(tokens[i:i + size])
            if u is not None:
                if u not in found:
                    found.append(u)
                i += size
                break
        else:
            i += 1
    return found


def find(text: str | None) -> list[str]:
    """The tag names (``display``) of the universes a series name, a title or a tag names."""
    return [display(u) for u in lookup(text)]


def entry(name: str | None) -> Universe | None:
    """The universe a whole name is a spelling of ("amazing spider-man" is not one: see ``find``)."""
    k = key(" ".join(_BRACKETS.sub(" ", name or "").split()))
    return index()["whole"].get(k) if k else None


def canonical(name: str | None) -> str | None:
    """The tag name of the universe a whole name is a spelling of (``entry``)."""
    u = entry(name)
    return display(u) if u is not None else None


def is_universe(name: str | None) -> bool:
    return canonical(name) is not None


# --- the limit of automatic tags ------------------------------------------------------------------------------------

# An item gets at most this many tags (kind "tag") from automatic sources: the series name's universes, ComicInfo.xml
# <Tags>, a book series' universe. Each comic-tag link records who added it (``comic_tags.source``,
# services/tag_links.py): an automatic source adds a tag only while the item carries fewer automatic tags than this;
# the user adds any number by hand (the editors, the tag page, an accepted suggestion), and those never count and are
# never removed. "Tidy tags" keeps at most this many automatic tags and trims the rest (services/universe_cleanup.py).
MAX_AUTO_TAGS = 3


def rank(sources, *, series=(), title: str | None = None) -> list[str]:
    """The candidate tags of an item, most relevant first, each once (compared as ``key``), deterministic:

    1. a universe of the item's own series or run (``series``: the names ``default_names`` gives for its series name,
       or a book series' universe),
    2. a universe named in the item's title (``find(title)``),
    3. the rest: named by more of ``sources`` first, then in the order the sources list them (``sources`` in order of
       trust: the series defaults, ComicInfo.xml's <Tags> in the file's order, the AI).

    ``sources``: lists of tag names, one per source; a name of ``series`` that no source lists is not added."""
    own = {key(n) for n in series}
    named = {key(n) for n in find(title)} if title else set()
    first: dict[tuple[str, ...], tuple[int, str]] = {}  # key -> (first position, spelling)
    votes: dict[tuple[str, ...], int] = {}
    position = 0
    for names in sources:
        seen: set[tuple[str, ...]] = set()
        for name in names or ():
            k = key(name)
            if not k:
                continue
            if k not in first:
                first[k] = (position, name)
                position += 1
            if k not in seen:
                seen.add(k)
                votes[k] = votes.get(k, 0) + 1
    order = sorted(first, key=lambda k: (0 if k in own else 1 if k in named else 2, -votes[k], first[k][0]))
    return [first[k][1] for k in order]


def room(auto: int) -> int:
    """How many more tags automatic sources may add to an item carrying ``auto`` automatic tags
    (``tag_links.auto_count``; the user's own tags are not counted)."""
    return max(0, MAX_AUTO_TAGS - auto)
