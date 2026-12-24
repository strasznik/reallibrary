"""The names of a book against the titles its pages were read to say (``collected_text``).

A page reader loses letters ("AMERICAN COMFT" for "AMERICAN COMET"), the first line of a title ("Glass House #1-6" of
"Example Tales - The Glass House") or puts scraps before it. The book is mostly named like what it reprints, so its own
names tell what was printed there - but only where one reading makes sense: "Example Men" is not "Example Man", and
"Example Hero" in a book named "Ultimate Example Hero" is another series, not a title cut short.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

_WORDS = re.compile(r"[a-z0-9]{2,}")
_PLAIN = {"the", "of", "and", "by", "in", "vol", "volume", "book", "collection", "complete", "omnibus", "epic", "edition",
          "tpb", "deluxe"}
_SMALL = {"of", "the", "and", "a", "an", "in", "to", "for", "&"}
_FILE = re.compile(r"\.(?:cb[7rtz]|pdf|epub|zip|rar)$|\([^()]*\)|\[[^\[\]]*\]", re.IGNORECASE)
_VOLUME = re.compile(r"\s*[-–—:,]?\s*\b(?:v|vol|volume|book|tom)\b\.?\s*\d{1,3}\b|\s+v\d{1,3}\b", re.IGNORECASE)
_EDITION = re.compile(r"[\s\-–—:,]+(?:the\s+)?(?:omnibus|compendium|tpb|book|vol(?:ume)?|deluxe(?:\s+edition)?|"
                      r"(?:(?:modern\s+era\s+)?epic|complete|ultimate)\s+collection)\s*$", re.IGNORECASE)
_MAKER = re.compile(r"\s+(?:by\s+[A-Z]|By\s+[A-Z][\w.]+\s+(?:&\s+)?[A-Z]).*$")
_LINE = re.compile(r"(?<=\w)\s+(?:(?:Origins|Classics?|Archives?|Library|Masterworks|Marvel Knights)\s+)?Collection\s*$|"
                   r"(?<=\w)\s+(?:Masterworks|Archives)\s*$", re.IGNORECASE)
_PARTS = re.compile(r"\s*(?::|\s[-–—]|[-–—]\s)\s*")
# one letter tells two titles apart: "Men" and "Man", a plural
_KIND = re.compile(r"(?:(?:wo)?m[ae]n|girls?|boys?|s)$")
_SCRAP = re.compile(r"^(?!(?:of|the|and|in|a|an|de|la|le)\b)[a-z]{1,4}\s+(?=[A-Z])")
_DAMAGED = re.compile(r"^(?:[a-z]|\d+[a-z]|\W)")  # how no title begins


def words(text: str | None) -> set[str]:
    return {w for w in _WORDS.findall((text or "").casefold().replace("'", "").replace("’", "")) if w not in _PLAIN}


def _key(word: str) -> str:
    return "and" if word == "&" else re.sub(r"[^0-9a-zà-ž]", "", word.casefold())


def _keys(text: str) -> list[str]:
    return [k for w in re.split(r"[\s/\-–—]+", text) if (k := _key(w))]


def _clean(name: str) -> str:
    name = re.sub(r"\s+", " ", _VOLUME.sub(" ", _FILE.sub(" ", _FILE.sub(" ", name)).replace("_", " "))).strip(" -–—:,")
    before = None
    while before != name:
        before, name = name, _EDITION.sub("", name)
    return name


@dataclass(frozen=True)
class Own:
    """The names of a book, one a line of ``text``, its series first."""

    names: tuple[str, ...] = ()
    said: frozenset[str] = frozenset()  # every word of them, "(with Another Hero)" of a file name too

    @classmethod
    def of(cls, text: str) -> Own:
        names = []
        for line in text.split("\n"):
            volume = _VOLUME.search(line)  # "Example Hero v04 - Unlimited": the series stands before it
            names += [n for n in (_clean(line[: volume.start()] if volume else ""), _clean(line)) if n]
        return cls(tuple(dict.fromkeys([*names, *(_MAKER.sub("", n) for n in names)])), frozenset(words(text)))

    @property
    def series(self) -> str:
        return self.names[0].replace(" - ", ": ") if self.names else ""

    @property
    def run(self) -> str:
        """The series without what is the book's own in it ("Example Hero by Ann Writer", "Example Origins Collection")."""
        return _LINE.sub("", _MAKER.sub("", self.series))

    def knows(self, title: str) -> float:
        """How much of a book's name a title is: 1 for the name, a part of it or the name with more words, 0.4 when
        both go on differently after a shared word ("Example: The Fall" in "Example - House of Glass"), 0 for another."""
        said = words(title)
        if len(said) >= 2 and said <= self.said:
            return 1.0
        best = 0.0
        for name in self.names:
            mine = words(name)
            shared = said & mine
            if shared and (shared in (said, mine) or len(shared) >= 2):
                return 1.0
            best = max(best, 0.4 if shared else 0.0)
        return best

    def _letters(self, title: str) -> str:
        """The l read as another stroke: "Meta/", "Gir!", "Hel/blazer"."""
        known = {_key(w): w for name in self.names for w in name.split()}

        def mended(m: re.Match) -> str:
            return known.get(_key(re.sub(r"[/|!]", "l", m.group(0))), m.group(0))

        return re.sub(r"[^\s:,;]*[A-Za-z][/|!][^\s:,;]*", mended, title)

    def spell(self, title: str) -> str:
        """``title`` as printed, where a name of the book shows how it was misread."""
        if (rest := _SCRAP.sub("", title)) != title and any(
                words(n) and words(n) <= words(rest) or _keys(n)[:1] == _keys(rest)[:1] for n in self.names):
            title = rest
        title = self._letters(title)
        for name in self.names:
            title = _respelt(title, name)
        series = self.series
        if len(words(series)) >= 2:
            title = _uncovered(title, series)
        return _completed(title, series)


def _near(read: str, real: str) -> bool:
    """One word misread: a letter wrong, lost, added or in another place, never a plural or "Men" for "Man"."""
    if real[1:] == read:  # its first letter lost
        return True
    read, real = read.replace("rn", "m"), real.replace("rn", "m")  # "TearnUp"
    if read == real:
        return True
    if min(len(read), len(real)) < 3 or read.isdecimal() or real.isdecimal() or _KIND.sub("", read) == _KIND.sub("", real):
        return False
    if len(read) == len(real):
        return sum(a != b for a, b in zip(read, real, strict=True)) == 1
    longer, shorter = Counter(max(read, real, key=len)), Counter(min(read, real, key=len))
    return min(len(read), len(real)) >= 5 and not shorter - longer and (longer - shorter).total() == 1 \
        and SequenceMatcher(None, read, real, autojunk=False).ratio() >= 0.76


def _like(shown: str, model: str) -> str:
    """``model`` with the punctuation that ends ``shown``."""
    tail = re.search(r"[:,;.?]*$", shown).group(0)
    return re.sub(r"[:,;.?]*$", "", model) + tail


def _respelt(title: str, name: str) -> str:
    """Words of ``title`` misread, and small words lost inside it, after the same words of ``name``."""
    shown = [w for w in title.split() if _key(w)]
    model = [w for w in name.split() if _key(w)]
    keys, real = [_key(w) for w in shown], [_key(w) for w in model]
    heavy = [k for k in keys if k not in _SMALL]
    if len(heavy) < 2 or f" {' '.join(keys)} " in f" {' '.join(real)} ":
        return title
    for start in range(len(real)):
        if real[start] in _SMALL and keys[0] != real[start]:
            continue
        at, fixes, lost, same, needed = start, [], [], 0, 1
        for i, key in enumerate(keys):
            while i and at < len(real) and real[at] in ("of", "and") and key != real[at]:
                lost.append((i, model[at]))
                at += 1
            if at >= len(real):
                break
            if key == real[at]:
                same += key not in _SMALL
            elif _near(key, real[at]):
                fixes.append((i, _like(shown[i], model[at])))
                if real[at][1:] != key and (len(key) < 5 or key[0] != real[at][0]):
                    needed = 3  # more often another word ("Cat", "Bat") than a misread one
            else:
                break
            at += 1
        else:
            if same >= needed and (fixes or lost):
                for i, word in fixes:
                    shown[i] = word
                for i, word in reversed(lost):
                    shown.insert(i, word)
                return " ".join(shown)
    return title


def _uncovered(title: str, series: str) -> str:
    """The series with scraps before or inside it: "Somebody in Example: Falling", "Example: HM Falling"."""
    keys, real = _keys(title), _keys(series)
    if keys == real or "vs" in keys:
        return title
    if keys[-len(real):] == real:
        if keys[-len(real) - 1] == "in":
            return re.split(r"\bin\s+", title)[-1]
        at = title.casefold().rfind(series.split()[0].casefold())
        return title[at:] if _DAMAGED.match(title) and at > 0 else title
    rest = iter(keys)
    if all(k in rest for k in real) and all(len(k) <= 2 and k not in _SMALL and not k.isdecimal()
                                            for k in keys if k not in real) and keys[-1] == real[-1]:
        return series
    return title


def _completed(title: str, series: str) -> str:
    """A title that lost its beginning inside a part of the series' name ("Country - The Glass House" of "Tales of a
    Country - The Glass House"). One that begins where a part does is a title of its own."""
    keys, parts = _keys(title), [_keys(p) for p in _PARTS.split(series)]
    real = [k for p in parts for k in p]
    if len(keys) > 2 and len(keys[0]) <= 2 and keys[0] not in real:
        keys = keys[1:]  # a scrap before it
    if len(real) <= len(keys) - 1 or not keys:
        return title
    if _DAMAGED.match(title) and len(keys[-1]) >= 6 and keys[-1] == real[-1]:
        return series
    if keys != real[-len(keys):] or len(keys) == len(real) or len(parts) < 2 or len(keys) <= len(parts[-1]):
        return title
    starts, at = set(), 0
    for p in parts:
        starts.add(at)
        at += len(p)
    cut = len(real) - len(keys)
    while cut and real[cut - 1] in _SMALL:
        cut -= 1
    return title if cut in starts else series
