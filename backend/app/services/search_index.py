"""How a search text finds items: every word typed must be found somewhere in the item, in any order and in any field.

A ``WordIndex`` holds the words of the items' names, titles, people, publishers and file names with their numbers and
years, in memory. It knows nothing of the database (``services/item_search.py`` fills it for the library's search,
``api/articles.py`` for the article list), so one set of rules answers everywhere.

**What a word finds.** Words are compared folded (case, diacritics, punctuation and a possessive "'s" do not matter).
A word matches, best first: the same word; the beginning of a word, or of neighbouring words written together
("spiderman" finds "Spider-Man", and "spider man" finds "Spiderman"); another form of it (``word_forms.word_match``:
"wyprawy" finds "Wyprawa"); a part of a word (three letters or more; one is enough in scripts without spaces). A
number is the item's number, its year, the year its series began, or a number in its name. A word that only
introduces a number ("tom 5", "vol. 5", "#5"; ``app/data/search_number_words.json``) and little words ("the", "and",
"by"; ``app/data/search_skip_words.json``) are not looked for, except at the end, where the name goes on after them
("Carnage by"); there one letter is enough for the beginning of a word. A single letter, or a last "by" or "vol.", that
keeps everything else out is let go.

**Order.** The name or the title is exactly what was typed, or the name with the item's number; the name begins with
it; the rest. Inside each step the better match: the series name before the title, the people, the publisher and the
file name, a whole word before a part of one. Then the oldest run, its items by number.

**Similar items.** Only when nothing matches at all: names with one slip of the keys (two in a word of nine letters or
more), then the same without the words too short to hold a slip ("civil var ii" next to two longer words), then without
the numbers. ``Hits.similar`` says so, and whoever shows them says it to the user."""

from __future__ import annotations

import re
from array import array
from bisect import bisect_left
from collections import OrderedDict, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from functools import lru_cache

from .word_forms import MIN_STEM, fold, word_match

MAX_QUERY = 200  # characters of the search text that count
MAX_WORDS = 12  # words of it
MIN_PART = 3  # letters of a word that is looked for inside other words
MIN_SLIP, TWO_SLIPS = 4, 9  # letters of a word that may hold one slip, two slips
KEPT = 32  # answers kept until the index changes

# where a word stands: added to the cost of the match
SERIES, TITLE, PERSON, OTHER = 0, 1, 2, 7
# how it matches
SAME, BEGINS, FORM, PART, SLIP = 0, 1, 2, 3, 4
IN_NAME = 2  # a number in the name (the item's own number costs 0, its year 1, the year of its series 2)

_POSSESSIVE = re.compile(r"(?<=\w)['’`´]s\b", re.IGNORECASE)
_APOSTROPHE = re.compile(r"['’`´]")  # "O'Hara" is one word
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_TOKEN = re.compile(r"\d+(?:[.,]\d+)?|[^\W\d_]+")
_GROUPED = re.compile(r"\d+(?:[.,]\d+)+")
_UNSPACED = re.compile("[฀-໿぀-ヿ㐀-䶿一-鿿豈-﫿]")  # Thai, Lao, Japanese, Chinese


def _numeral(token: str) -> str:
    """One spelling per number: "007" -> "7", "2,50" -> "2.5"."""
    whole, _, rest = token.replace(",", ".").partition(".")
    rest = rest.rstrip("0")
    return (whole.lstrip("0") or "0") + (f".{rest}" if rest else "")


@lru_cache(maxsize=8192)  # series, people and publishers repeat from item to item
def tokens(text: str) -> tuple[str, ...]:
    """The words and numbers of a text, folded: "Ender's Game, vol. 02" -> ("ender", "game", "vol", "2")."""
    text = _APOSTROPHE.sub("", _THOUSANDS.sub("", _POSSESSIVE.sub("", fold(text))))
    return tuple(_numeral(t) if t[0].isdigit() else t for t in _TOKEN.findall(text))


@lru_cache(maxsize=2)
def _word_list(name: str) -> frozenset[str]:
    from .data_lists import merged

    return frozenset(fold(w) for w in merged(name))


@dataclass(frozen=True)
class Query:
    words: tuple[str, ...]  # what is looked for
    typed: str  # everything typed, written together: compared with whole names

    @classmethod
    def of(cls, text: str | None) -> Query:
        every = tokens((text or "")[:MAX_QUERY])
        words = [t for i, t in enumerate(every)
                 if not (t in _word_list("search_number_words") and i + 1 < len(every) and every[i + 1][0].isdigit())]
        kept = [t for t in words[:-1] if t not in _word_list("search_skip_words")] + words[-1:]
        return cls(tuple(dict.fromkeys(kept))[:MAX_WORDS], "".join(every))

    def loose(self) -> tuple[str, ...]:
        """The words that must be there even when nothing has all of them: no single letters, no little word and no
        "vol." at the end."""
        spare = _word_list("search_skip_words") | (_word_list("search_number_words") & {self.words[-1]})
        return tuple(w for w in self.words if w not in spare and (len(w) > 1 or w.isdigit() or _UNSPACED.match(w)))


class Name:
    """A series name or a title: its words, and the forms whole names are compared in."""

    __slots__ = ("words", "whole", "bare")

    def __init__(self, words: tuple[str, ...]):
        skip = _word_list("search_skip_words")
        self.words = tuple(w for w in words if w not in skip) or words
        self.whole = "".join(words)
        self.bare = "".join(self.words)  # without the little words


@dataclass(frozen=True)
class Item:
    """One item as the index takes it."""

    id: int
    library_id: int
    series_id: int | None = None
    series: tuple[str, ...] = ()  # every name its series is shown under, the series' own first
    title: str = ""
    people: tuple[str, ...] = ()
    other: tuple[str, ...] = ()  # publisher, file name, kind of volume
    numbers: tuple[float, ...] = ()
    year: int | None = None
    start: int | None = None  # the year its series began
    order: tuple = ()  # its place among items that match equally well (inside one run)


class _Entry:
    __slots__ = ("item", "series", "title")

    def __init__(self, item: Item, series: Name, title: Name):
        self.item, self.series, self.title = item, series, title


@dataclass(frozen=True)
class Hits:
    items: tuple[int, ...] = ()  # item ids, the best match first
    series: tuple[int, ...] = ()  # series ids, the best match first
    named: frozenset[int] = frozenset()  # of these, the ones whose own name has every word
    similar: bool = False  # nothing is spelled as typed: these resemble it


def _together(words: tuple[str, ...]) -> Iterable[str]:
    """Neighbouring words written together, and a name of three or more words as one."""
    for a, b in zip(words, words[1:]):
        if a[0].isalpha() and b[0].isalpha():
            yield a + b
    if len(words) > 2:
        yield "".join(words)


def _initials(words: tuple[str, ...]) -> Iterable[str]:
    """"J. R. R. Tolkien" is also found as "jrr tolkien"."""
    run = ""
    for w in [*words, ""]:
        if len(w) == 1 and w.isalpha():
            run += w
            continue
        if len(run) > 1:
            yield run
        run = ""


def slips(a: str, b: str, most: int) -> bool:
    """At most ``most`` slips between two words: a letter missing, added, changed, or two neighbours swapped."""
    if abs(len(a) - len(b)) > most:
        return False
    before: list[int] = []
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        now = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            now[j] = min(row[j] + 1, now[j - 1] + 1, row[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                now[j] = min(now[j], before[j - 2] + 1)
        if min(now) > most:
            return False
        before, row = row, now
    return row[-1] <= most


class WordIndex:
    """The items' words. ``put`` and ``drop`` change single items; ``search`` answers. Not thread-safe by itself."""

    def __init__(self) -> None:
        self._entries: dict[int, _Entry] = {}
        # word -> the items that hold it, as item id * 8 + where (SERIES ... OTHER)
        self._words: defaultdict[str, array] = defaultdict(lambda: array("q"))
        self._together: defaultdict[str, array] = defaultdict(lambda: array("q"))  # neighbouring words as one
        self._numbers: defaultdict[float, array] = defaultdict(lambda: array("q"))  # own number, year, start: 0, 1, 2
        self._names: dict[str, Name] = {}
        self._sorted: dict[str, list[str]] | None = None  # the words in order, made when a search needs them
        self._blob = ""
        self._by_length: dict[int, list[str]] = {}
        self._answers: OrderedDict[tuple, Hits] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def of_series(self, series_ids: Collection[int]) -> list[int]:
        return [i for i, e in self._entries.items() if e.item.series_id in series_ids]

    # --- filling ---------------------------------------------------------------------------------------------------

    def _name(self, text: str) -> Name:
        name = self._names.get(text)
        if name is None:
            name = self._names[text] = Name(tokens(text))
        return name

    @staticmethod
    def _places(item: Item) -> tuple[dict[str, int], dict[str, int], dict[float, int]]:
        """Every word of the item with the best place it stands in; the same for words written together, numbers."""
        words: dict[str, int] = {}
        together: dict[str, int] = {}
        for place, texts in ((SERIES, item.series), (TITLE, (item.title,)), (PERSON, item.people), (OTHER, item.other)):
            for text in texts:
                found = tokens(text)
                for w in (*found, *_digit_groups(text)):
                    words.setdefault(w, place)
                if place == PERSON:
                    joined = _initials(found)
                elif place < PERSON:
                    joined = [*_together(found), *(w + "s" for w in _owners(text))]
                else:
                    joined = ()
                for w in joined:
                    together.setdefault(w, place)
        numbers: dict[float, int] = {}
        for value in item.numbers:
            numbers.setdefault(float(value), 0)
        if item.year:
            numbers.setdefault(float(item.year), 1)
        if item.start:
            numbers.setdefault(float(item.start), 2)
        return words, together, numbers

    def put(self, item: Item) -> None:
        self.drop(item.id)
        series = self._name(item.series[0] if item.series else "")
        self._entries[item.id] = _Entry(item, series, self._name(item.title))
        for table, places in zip((self._words, self._together, self._numbers), self._places(item)):
            for key, place in places.items():
                table[key].append(item.id * 8 + place)
        self._changed()

    def drop(self, item_id: int) -> None:
        entry = self._entries.pop(item_id, None)
        if entry is None:
            return
        for table, places in zip((self._words, self._together, self._numbers), self._places(entry.item)):
            for key, place in places.items():
                table[key].remove(item_id * 8 + place)
                if not table[key]:
                    del table[key]
        self._changed()

    def _changed(self) -> None:
        self._sorted = None
        self._answers.clear()

    def _prepare(self) -> None:
        if self._sorted is not None:
            return
        words = sorted(w for w in self._words if w[0].isalpha())
        self._sorted = {"words": words, "together": sorted(self._together)}
        self._blob = "\n" + "\n".join(words) + "\n"
        self._by_length = defaultdict(list)
        for table in (self._words, self._together):
            for w, places in table.items():
                if len(w) >= MIN_SLIP and w[0].isalpha() and any(p & 7 <= PERSON for p in places):
                    self._by_length[len(w)].append(w)

    # --- searching -------------------------------------------------------------------------------------------------

    def search(self, text: str | None, libraries: Collection[int] | None = None, *, similar: bool = False) -> Hits:
        """The items (and their series) the text finds, only of these ``libraries`` when given. ``similar``: when
        there are none, the ones that resemble it."""
        q = Query.of(text)
        if not q.words:
            return Hits()
        within = None if libraries is None else frozenset(libraries)
        key = (q, within, similar)
        if key in self._answers:
            self._answers.move_to_end(key)
            return self._answers[key]
        self._prepare()
        loose = q.loose()
        tries = [(q.words, False), (loose, False)]
        if similar:
            longer = tuple(w for w in loose if w[0].isdigit() or len(w) >= MIN_SLIP)
            sure = [longer] if sum(1 for w in longer if not w[0].isdigit()) > 1 else []
            tries += [(tuple(w for w in ws if digits or not w[0].isdigit()), True)
                      for digits in (True, False) for ws in (loose, *sure)]
        hits, done = Hits(), set()
        for words, slip in tries:
            if words and (words, slip) not in done and (found := self._match(words, within, slip)):
                hits = self._order(q, found, slip)
                break
            done.add((words, slip))
        self._answers[key] = hits
        while len(self._answers) > KEPT:
            self._answers.popitem(last=False)
        return hits

    def _match(self, words: tuple[str, ...], libraries: frozenset[int] | None, slip: bool) -> dict[int, tuple[int, bool]]:
        """item id -> (cost, whether a word stands in its name, title or people) of the items that have every word."""
        found: dict[int, tuple[int, bool]] = {}
        for reading in self._readings(words):
            parts = sorted(((w[0].isdigit(), self._places_of(w, w == reading[-1], slip)) for w in reading),
                           key=lambda part: len(part[1]))
            for item_id, first in parts[0][1].items():
                if libraries is not None and self._entries[item_id].item.library_id not in libraries:
                    continue
                cost, named = first, first < OTHER and not parts[0][0]
                for number, places in parts[1:]:
                    more = places.get(item_id)
                    if more is None:
                        break
                    cost += more
                    named = named or (more < OTHER and not number)
                else:
                    if item_id not in found or (cost, not named) < (found[item_id][0], not found[item_id][1]):
                        found[item_id] = (cost, named)
        return found

    def _readings(self, words: tuple[str, ...]) -> Iterable[tuple[str, ...]]:
        """The words as typed, and with two neighbours as one word where a name has that word ("spider man")."""
        yield words
        for i, (a, b) in enumerate(zip(words, words[1:])):
            if a[0].isalpha() and b[0].isalpha() and a + b in self._words:
                yield (*words[:i], a + b, *words[i + 2:])

    def _places_of(self, word: str, last: bool, slip: bool) -> dict[int, int]:
        """item id -> the cost of the best match of one word (``last``: the one the user may still be typing)."""
        out: dict[int, int] = {}

        def add(places: array | None, cost: int) -> None:
            for p in places or ():
                item_id, total = p >> 3, (p & 7) + cost
                if total < out.get(item_id, 99):
                    out[item_id] = total

        if word[0].isdigit():
            add(self._numbers.get(float(word)), 0)
            for p in self._words.get(word, ()):  # in a file name only a long number says something
                if p & 7 < OTHER or len(word) >= 4:
                    add(array("q", (p,)), IN_NAME)
            return out
        add(self._words.get(word), SAME)
        add(self._together.get(word), SAME)
        if len(word) > 1 or last:
            for w in self._beginning("words", word):
                add(self._words[w], BEGINS)
            for w in self._beginning("together", word):
                add(self._together[w], BEGINS)
        if len(word) >= MIN_STEM:
            for w in self._beginning("words", word[:MIN_STEM]):
                if word_match(word, w):
                    add(self._words[w], FORM)
        if len(word) >= MIN_PART or _UNSPACED.search(word):
            for w in self._holding(word):
                add(self._words[w], PART)
        if slip and len(word) >= MIN_SLIP:
            for w in self._near(word):
                for table in (self._words, self._together):
                    add(array("q", (p for p in table.get(w, ()) if p & 7 <= PERSON)), SLIP)
        return out

    def _beginning(self, which: str, start: str) -> Iterable[str]:
        words = self._sorted[which]
        for i in range(bisect_left(words, start), len(words)):
            if not words[i].startswith(start):
                return
            yield words[i]

    def _holding(self, part: str) -> Iterable[str]:
        at = self._blob.find(part)
        while at >= 0:
            end = self._blob.index("\n", at)
            yield self._blob[self._blob.rindex("\n", 0, at) + 1:end]
            at = self._blob.find(part, end)

    def _near(self, word: str) -> Iterable[str]:
        """Words of the names one slip away (two for a long word). A slip takes away one letter at most and spoils two
        of the pieces the word is cut into, so the other word has the other letters and one of the pieces almost at
        its place: only those are compared letter by letter."""
        most = 1 if len(word) < TWO_SLIPS else 2
        count = 2 * most + 1
        cuts = [len(word) * i // count for i in range(count + 1)]
        pieces = [(word[a:b], a) for a, b in zip(cuts, cuts[1:]) if a < b]
        letters = set(word)
        for length in range(len(word) - most, len(word) + most + 1):
            for w in self._by_length.get(length, ()):
                if len(letters.difference(w)) <= most \
                        and any(w.find(piece, max(0, at - most), at + most + len(piece)) >= 0 for piece, at in pieces) \
                        and slips(word, w, most):
                    yield w

    # --- order -----------------------------------------------------------------------------------------------------

    def _order(self, q: Query, found: dict[int, tuple[int, bool]], similar: bool) -> Hits:
        letters = [w for w in q.words if not w[0].isdigit()] or list(q.words)
        numbers = {float(w) for w in q.words if w[0].isdigit()}
        full, name_only = "".join(q.words), "".join(letters)
        steps: dict[int, int] = {}
        missing: dict[int, tuple[int, int]] = {}

        def step(name: Name) -> int:
            """0: the name is what was typed; 1: without the numbers; 2: it begins with it; 3: neither."""
            got = steps.get(id(name))
            if got is None:
                got = steps[id(name)] = (0 if name.whole and (name.whole == q.typed or name.bare == full)
                                         else 1 if name.bare == name_only
                                         else 2 if name.bare.startswith(name_only) or name.whole.startswith(q.typed)
                                         else 3)
            return got

        def words_left(name: Name) -> tuple[int, int]:
            """(typed words the name does not have, words of the name that were not typed)."""
            got = missing.get(id(name))
            if got is None:
                hit = [[w for w in name.words if w.startswith(x) or word_match(x, w)] for x in letters]
                got = missing[id(name)] = (sum(1 for h in hit if not h),
                                           len(name.words) - len({w for h in hit for w in h}))
            return got

        rows, series = [], {}
        for item_id, (cost, named) in found.items():
            e = self._entries[item_id]
            of_series, of_title = step(e.series), step(e.title)
            if 0 in (of_series, of_title):
                rank = 0
            elif of_series == 1:
                rank = 0 if numbers & set(e.item.numbers) else 1
            else:
                rank = 2 if of_series == 2 or of_title in (1, 2) else 3
            start = e.item.start or e.item.year or 9999
            rows.append(((rank, cost, words_left(e.series)[1], start, e.item.order, item_id), item_id))
            sid = e.item.series_id
            if sid is None or not (named or of_series == 0 or of_title == 0):
                continue  # a series is no answer because its publisher or a file name has the word
            left = words_left(e.series)
            place = (of_series, left[0], cost, left[1], start, e.item.order, sid)
            if sid not in series or place < series[sid]:
                series[sid] = place
        rows.sort()
        return Hits(tuple(i for _, i in rows), tuple(sorted(series, key=series.get)),
                    frozenset(sid for sid, place in series.items() if place[0] == 0 or not place[1]), similar)


def _digit_groups(text: str) -> list[str]:
    """The parts of the numbers written with a comma or a point: "2.0" is also typed "2 0", "1,000" as "1 000"."""
    return [_numeral(part) for m in _GROUPED.finditer(text) for part in re.split("[.,]", m.group())]


def _owners(text: str) -> list[str]:
    """The words of a text that carry a possessive "'s": "Joe's Pizza" is also typed "joes pizza"."""
    return [w[-1] for m in _POSSESSIVE.finditer(text) if (w := tokens(text[:m.start()]))]


def among(items: Iterable[Item], text: str | None, *, similar: bool = False) -> Hits:
    """The same search over a short list made for one question (the saved articles)."""
    index = WordIndex()
    for item in items:
        index.put(item)
    return index.search(text, similar=similar)
