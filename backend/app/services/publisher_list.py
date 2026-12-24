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
  ``{publisher}`` folder), so the company named first, the one leading the edition, is kept;
- a listed company with a second name after a dash or in brackets ("Scholastic - Graphix", "Helion (Sensus)", "Image -
  Example Studio") is the imprint when the list knows it as one of that company, else the company.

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
_LEGAL_MAX = 24  # longer than any legal form with its comma: only the end of a text is looked at (linear time)
MAX_NAME = 255  # characters of a publisher name: a longer text is somebody's address or notice, cut
EDGE = " ,;:-–—/|"
KINDS = ("comics", "manga", "books", "magazines", "audiobooks", "courses")


def strip_legal(text: str) -> str:
    """The name without the legal forms at its end ("Kadokawa Corporation" -> "Kadokawa", "Znak sp. z o.o. sp.k." ->
    "Znak"); a name that is only a legal form, or ends in "&" without it ("Smith & Co."), keeps it."""
    text = " ".join((text or "").split())[:MAX_NAME]
    while text:
        m = LEGAL.search(text, max(0, len(text) - _LEGAL_MAX))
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


# a login name instead of a publisher: only small letters, then digits that are no year ("reader0427"; "Studio 404",
# "press1999" and "QW2010" are names)
_LOGIN = re.compile(r"[a-z]{2,}(?!(?:1[89]|20)\d\d$)\d{3,}")
_NOTE = re.compile(r"\s*\([^()]*\)\s*$")


def entry_of(name: str | None) -> Entry | None:
    """The list's publisher for a stored name, also when it names two ("Image - Example Studio": ``split``)."""
    return resolve(name) or resolve(split(name))


def is_non_publisher(name: str | None) -> bool:
    """A placeholder, a self-publishing service or a shop ("Unknown", "[s.n.]", "Independently published",
    "Virtualo"), also with a note in brackets after it ("Lightning Source Inc. (Tier 3)"), a login name
    ("reader0427") or no letter or digit at all ("-", "?"): no publisher. An empty value is no answer (False)."""
    if not name or not name.strip():
        return False
    name = " ".join(name.split())[:MAX_NAME]
    non = table().non_publishers
    key = publisher_key(name)
    if not key or key in non:
        return True
    if (bare := publisher_key(_NOTE.sub("", name))) != key and bare in non:
        return True
    return bool(_LOGIN.fullmatch(name)) and resolve(name) is None


# "A / B", "A; B", "A + B", "A & B", "A and B", "A i B": two companies, split only when the list knows both
_SPLIT = re.compile(r"\s*(?:/|;|\+|\s&\s|\s(?:and|i|und|et|y|e)\s)\s*", re.I)


# "Company - Imprint", "Company (Imprint)": a second name joined by a spaced dash or in brackets at the end
_JOINED = re.compile(r"(?P<a>[^()]+?)(?:\s[-–—]\s(?P<b>[^()]+)|\s?\((?P<c>[^()]+)\))$")


def _joined(name: str) -> str | None:
    """The one publisher of "Company - Second name" / "Company (Second name)" when the list knows the company: the
    second name when it is an imprint of that company ("Scholastic - Graphix" -> "Graphix"; an imprint is a publisher
    of its own), else the company ("Image - Example Studio" -> "Image"). None: not of that form, or a first name the
    list does not know."""
    m = _JOINED.match(name)
    first = resolve(m.group("a")) if m else None
    if first is None:
        return None
    second = resolve(m.group("b") or m.group("c"))
    if second is not None and second.parent is not None and resolve(second.parent) is first:
        return second.name
    return m.group("a").strip(EDGE)


def split(name: str | None) -> str | None:
    """The one publisher of a text that names two: the first company of several the list knows ("Marvel Comics /
    Dynamite Entertainment" -> "Marvel Comics"), the imprint or the company of "Company - Imprint" (``_joined``); any
    other text as it is ("Simon & Schuster" is one listed name, "Smith & Sons" is unknown)."""
    if not name or resolve(name) is not None:
        return name
    name = " ".join(name.split())[:MAX_NAME]
    if (one := _joined(name)) is not None:
        return one
    parts = [p.strip(EDGE) for p in _SPLIT.split(name)]
    if len(parts) < 2 or not all(parts):
        return name
    found = [resolve(p) for p in parts]
    if all(e is not None for e in found) and len({e.name for e in found}) == len(found):
        return parts[0]
    return name
