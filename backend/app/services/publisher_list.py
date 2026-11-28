"""The shared publisher list (``app/data/publisher_aliases.json`` + the install's ``extra_publisher_aliases``) and the
list of values that name no publisher (``app/data/non_publishers.json`` + ``extra_non_publishers``).

What the lists do (``resolve``, ``is_non_publisher``, ``split``), used by ``publishers.canonical``:
- a spelling the list knows becomes the publisher's name: "Marvel Comics", "Marvel Worldwide" -> "Marvel",
  "Kodansha USA", "講談社" -> "Kodansha", "Egmont Polska" -> "Egmont". The comparison ignores case, diacritics,
  punctuation, a leading "The" and a legal form at the end ("Marvel Comics, Inc." is "Marvel Comics");
- an imprint is a publisher of its own ("Vertigo" stays "Vertigo"; ``parent`` "DC" is information only);
- a placeholder ("Unknown", "[s.n.]", "n/a"), a self-publishing service ("Independently published", "CreateSpace") or a
  shop ("Virtualo") is no publisher: the item gets none;
- a text naming two companies the list knows ("Marvel Comics / Dynamite Entertainment") is the first one: an item has
  one publisher (``Comic.publisher_name``, ``OrganizeItem.publisher``, ``Series.publisher_id`` and the
  ``{publisher}`` folder), so the company named first, the one leading the edition, is kept.

Only a spelling the list names is changed: generic words ("Wydawnictwo", "Publishing", "Books") are never taken off a
name the list does not know, because the short form is often another company ("DC Books", "Image Books" and
"Marvel Press" are not DC, Image and Marvel). Such pairs wait in Admin -> Tools -> Publisher names for a click.

Overlay lines ("Name to use: other spelling, other spelling") win over the shipped list for the spellings they name, so
an install can also keep an imprint under its parent if it wants to. The tables are built once and again when an
overlay changed (``data_lists.invalidate``)."""

from __future__ import annotations

import html
import re
import threading
from dataclasses import dataclass, field

from .publisher_places import fold

# a legal form at the end (S.A., sp. z o.o., sp.k., Ltd, Inc., LLC, Co., Pty Ltd, GmbH, AG, KG, plc, Corp., K.K., ...),
# with the comma before it; ``publishers.clean_name`` and ``publisher_key`` take it off (repeatedly: "sp. z o.o. sp.k.")
LEGAL = re.compile(
    r"[\s,]*(?<![\w.])(?:s\.?\s?a\.?|sp\.?\s*z\s*o\.?\s*o\.?|sp\.\s?[kj]\.|s\.\s?c\.|s\.\s?k\.\s?a\.|ltd\.?|limited"
    r"|inc\.?|incorporated|llc\.?|l\.l\.c\.|co\.?|pty\.?|gmbh|ag|kg|plc|corp\.?|corporation|k\.\s?k\.|s\.\s?l\.|s\.\s?r\.\s?l\."
    r"|s\.\s?p\.\s?a\.|sarl|b\.\s?v\.|n\.\s?v\.|a/s)\s*$", re.I)
EDGE = " ,;:-–—/|"
KINDS = ("comics", "manga", "books", "magazines", "audiobooks", "courses")


def strip_legal(text: str) -> str:
    """The name without the legal forms at its end ("Kadokawa Corporation" -> "Kadokawa", "Znak sp. z o.o. sp.k." ->
    "Znak"); a name that is only a legal form, or ends in "&" without it ("Smith & Co."), keeps it."""
    text = " ".join((text or "").split())
    while text:
        m = LEGAL.search(text)
        if not m or not m.group(0).strip(" ,"):
            break
        rest = text[:m.start()].strip(EDGE)
        if not rest or rest.endswith("&"):
            break
        text = rest
    return text


_THE = re.compile(r"^the\s+|,\s*the$", re.I)


def publisher_key(text: str | None) -> str:
    """How the lists compare names: case, diacritics, punctuation, a leading "The", "&" / "and" and a legal form at the
    end do not count ("Marvel Comics, Inc." == "marvel comics", "Kōdansha" == "Kodansha", "Drawn & Quarterly" ==
    "Drawn and Quarterly"). Letters of other scripts stay ("講談社"). Only punctuation: ""."""
    text = html.unescape(text or "")
    text = _THE.sub("", strip_legal(text)).strip()
    folded = fold(text).replace("&", " and ")
    return re.sub(r"[\W_]+", "", folded)


@dataclass(frozen=True)
class Entry:
    """One publisher of the list."""
    name: str
    aliases: tuple[str, ...] = ()
    parent: str | None = None
    country: str | None = None
    kinds: tuple[str, ...] = ()
    adult: bool = False
    source: str | None = None
    spellings: tuple[str, ...] = field(default=(), compare=False)  # the name and every alias in effect

    @property
    def is_imprint(self) -> bool:
        return self.parent is not None


@dataclass(frozen=True)
class Table:
    entries: dict[str, Entry]  # key of the name -> entry
    index: dict[str, Entry]  # key of the name or an alias -> entry
    non_publishers: frozenset[str]  # keys

    def resolve(self, name: str | None) -> Entry | None:
        return self.index.get(publisher_key(name)) if name else None


_lock = threading.Lock()
_cache: tuple[tuple, Table] | None = None


def _build(shipped: tuple[Entry, ...], lines: tuple[str, ...], extra_non: tuple[str, ...],
           non_shipped: tuple[str, ...]) -> Table:
    from .data_lists import aliases_line

    entries: dict[str, Entry] = {publisher_key(e.name): e for e in shipped}
    index: dict[str, Entry] = {}
    for e in shipped:
        for spelling in (e.name, *e.aliases):
            index[publisher_key(spelling)] = e
    for line in lines:  # the install's own lines win for the spellings they name
        name, aliases = aliases_line(line)
        key = publisher_key(name)
        if not key:
            continue
        base = entries.get(key)
        entry = Entry(name, tuple(dict.fromkeys((*(base.aliases if base else ()), *aliases))),
                      base.parent if base else None, base.country if base else None, base.kinds if base else (),
                      base.adult if base else False, base.source if base else None)
        entries[key] = entry
        for k, e in list(index.items()):  # the shipped entry's other spellings follow its new name
            if base is not None and e is base:
                index[k] = entry
        for spelling in (name, *aliases):
            if publisher_key(spelling):
                index[publisher_key(spelling)] = entry
    final: dict[int, Entry] = {}
    for e in {id(e): e for e in index.values()}.values():
        spellings = tuple(s for s in dict.fromkeys((e.name, *e.aliases)) if index.get(publisher_key(s)) is e)
        final[id(e)] = Entry(e.name, e.aliases, e.parent, e.country, e.kinds, e.adult, e.source, spellings)
    index = {k: final[id(e)] for k, e in index.items()}
    entries = {k: final[id(e)] for k, e in entries.items() if id(e) in final}
    non = frozenset(k for k in (publisher_key(v) for v in (*non_shipped, *extra_non)) if k)
    return Table(entries, index, non)


def table() -> Table:
    """The lists in effect (shipped + this install's overlays), rebuilt when an overlay changed."""
    global _cache
    from . import data_lists

    lines = data_lists.overlay("publisher_aliases")
    extra_non = data_lists.overlay("non_publishers")
    stamp = (id(data_lists.shipped("publisher_aliases")), id(data_lists.shipped("non_publishers")), lines, extra_non)
    hit = _cache
    if hit is not None and hit[0] == stamp:
        return hit[1]
    value = _build(data_lists.shipped("publisher_aliases"), lines, extra_non, data_lists.shipped("non_publishers"))
    with _lock:
        _cache = (stamp, value)
    return value


def resolve(name: str | None) -> Entry | None:
    """The list's publisher for a spelling (its name or one of its aliases), else None."""
    return table().resolve(name)


def is_non_publisher(name: str | None) -> bool:
    """A placeholder, a self-publishing service or a shop ("Unknown", "[s.n.]", "Independently published",
    "Virtualo"), or no letter or digit at all ("-", "?"): no publisher. An empty value is no answer (False)."""
    if not name or not name.strip():
        return False
    key = publisher_key(name)
    return not key or key in table().non_publishers


# "A / B", "A; B", "A + B", "A & B", "A and B", "A i B": two companies, split only when the list knows both
_SPLIT = re.compile(r"\s*(?:/|;|\+|\s&\s|\s(?:and|i|und|et|y|e)\s)\s*", re.I)


def split(name: str | None) -> str | None:
    """The first company of a text that names two or more the list knows ("Marvel Comics / Dynamite Entertainment"
    -> "Marvel Comics"); any other text as it is ("Simon & Schuster" is one listed name, "Smith & Sons" is unknown)."""
    if not name or resolve(name) is not None:
        return name
    parts = [p.strip(EDGE) for p in _SPLIT.split(name)]
    if len(parts) < 2 or not all(parts):
        return name
    found = [resolve(p) for p in parts]
    if all(e is not None for e in found) and len({e.name for e in found}) == len(found):
        return parts[0]
    return name
