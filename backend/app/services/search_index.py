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
the numbers. ``Hits.similar`` says so, and whoever shows them says it to the user.

**Memory.** A big library has a hundred thousand items and stands on a small machine, so the index keeps the words, not
the texts: every word once with the slots of its items (a plain number when one item has it), and of an item only what
the order of the answer needs, in columns. An item that changes gets a new slot; its old one is dead and the words of
it stay behind until ``tidied`` makes a copy without them."""

from __future__ import annotations

import math
import re
from array import array
from bisect import bisect_left
from collections import OrderedDict, defaultdict
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple

from .sort_names import sort_key
from .word_forms import MIN_STEM, fold, word_match

MAX_QUERY = 200  # characters of the search text that count
MAX_WORDS = 12  # words of it
MIN_PART = 3  # letters of a word that is looked for inside other words
MIN_SLIP, TWO_SLIPS = 4, 9  # letters of a word that may hold one slip, two slips
KEPT, KEPT_IDS = 32, 100_000  # answers kept until the index changes, and the ids in them

# where a word stands: added to the cost of the match
SERIES, TITLE, PERSON, OTHER = 0, 1, 2, 7
# how it matches
SAME, BEGINS, FORM, PART, SLIP = 0, 1, 2, 3, 4
IN_NAME = 2  # a number in the name (the item's own number costs 0, its year 1, the year of its series 2)

DEAD = -1  # the library of a slot whose item was changed or dropped

_POSSESSIVE = re.compile(r"(?<=\w)['’`´]s\b", re.IGNORECASE)
_NO_APOSTROPHES = str.maketrans("", "", "'’`´")  # "O'Hara" is one word
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_TOKEN = re.compile(r"\d+(?:[.,]\d+)?|[^\W\d_]+")
_GROUPED, _GROUP = re.compile(r"\d+(?:[.,]\d+)+"), re.compile(r"[.,]\d")
_UNSPACED = re.compile("[฀-໿぀-ヿ㐀-䶿一-鿿豈-﫿]")  # Thai, Lao, Japanese, Chinese


def _numeral(token: str) -> str:
    """One spelling per number: "007" -> "7", "2,50" -> "2.5"."""
    whole, _, rest = token.replace(",", ".").partition(".")
    rest = rest.rstrip("0")
    return (whole.lstrip("0") or "0") + (f".{rest}" if rest else "")


def tokens(text: str) -> tuple[str, ...]:
    """The words and numbers of a text, folded: "Ender's Game, vol. 02" -> ("ender", "game", "vol", "2")."""
    text = fold(text)
    marked = _has_apostrophe(text)  # every pattern costs time, and an index reads a hundred thousand file names
    if marked:
        text = _POSSESSIVE.sub("", text)
    if "," in text:
        text = _THOUSANDS.sub("", text)
    if marked:
        text = text.translate(_NO_APOSTROPHES)
    return tuple([_numeral(t) if t[0].isdigit() else t for t in _TOKEN.findall(text)])


def _has_apostrophe(text: str) -> bool:
    return "'" in text or "’" in text or "`" in text or "´" in text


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
        spare = _word_list("search_skip_words") | (_word_list("search_number_words") & {*self.words[-1:]})
        return tuple(w for w in self.words if w not in spare and (len(w) > 1 or w.isdigit() or _UNSPACED.match(w)))


class Name:
    """A series name: its words without the little ones (with a space between them), the forms whole names are
    compared in and its place in an alphabetical list. One for all the items of the series."""

    __slots__ = ("words", "whole", "bare", "sort")

    def __init__(self, text: str):
        found, _, joined = _known(text, SERIES)
        self.words = " ".join(_telling(found))
        self.whole, self.bare = _forms(found, joined)
        self.sort = sort_key.__wrapped__(text)  # past its cache: this is the one place that keeps it


class Item(NamedTuple):
    """One item as the index takes it."""

    id: int
    library_id: int
    series_id: int | None = None
    series: tuple[str, ...] = ()  # every name its series is shown under, the series' own first
    title: str = ""
    people: tuple[str, ...] = ()
    other: tuple[str, ...] = ()  # publisher, file name, kind of volume
    numbers: tuple[float, ...] = ()  # every number that asks for it
    year: int | None = None
    start: int | None = None  # the year its series began
    number: float | None = None  # its place in its run
    place: int = 0  # its place among the items of that number
    stamp: int = 0  # by what the caller knows that the item changed (``WordIndex.stamp``)


class _Columns:
    """What an answer needs of the items, one column for each thing, a slot in each for every item."""

    __slots__ = ("id", "library", "series", "start", "number", "place", "year", "stamp", "name", "whole", "bare", "all")

    def __init__(self) -> None:
        self.id, self.library, self.series = array("q"), array("q"), array("q")
        self.start, self.number, self.place, self.year = array("q"), array("d"), array("q"), array("q")
        self.stamp = array("q")
        self.name: list[Name] = []
        self.whole: list[str] = []  # the title written together, and without the little words
        self.bare: list[str] = []
        self.all = (self.id, self.library, self.series, self.start, self.number, self.place, self.year, self.stamp,
                    self.name, self.whole, self.bare)

    def add(self, values: Iterable) -> None:
        for column, value in zip(self.all, values):
            column.append(value)


@dataclass(frozen=True)
class Hits:
    items: tuple[int, ...] = ()  # item ids, the best match first
    series: tuple[int, ...] = ()  # series ids, the best match first
    named: frozenset[int] = frozenset()  # of these, the ones whose own name has every word
    similar: bool = False  # nothing is spelled as typed: these resemble it


def _telling(words: tuple[str, ...]) -> tuple[str, ...]:
    """The words without the little ones (all of them when there are no others)."""
    skip = _word_list("search_skip_words")
    return tuple(w for w in words if w not in skip) or words


def _forms(words: tuple[str, ...], joined: tuple[str, ...]) -> tuple[str, str]:
    """The words written together, and without the little ones; the same text object where the index has it already."""
    whole, bare = "".join(words), "".join(_telling(words))
    whole = next((w for w in joined if w == whole), whole)
    return whole, whole if bare == whole else bare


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


def _read(text: str, place: int) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """The words of a text that stands in this place, the parts of its numbers, and what is written together."""
    words = tokens(text)
    if place == PERSON:
        joined = _initials(words)
    elif place < PERSON:
        joined = [*_together(words), *(w + "s" for w in _owners(text))]
    else:
        joined = ()
    return words, tuple(_digit_groups(text)), tuple(joined)


_known = lru_cache(maxsize=2048)(_read)  # for what repeats from item to item: series, people, publishers


def _postings(table: dict, key: str | float) -> Collection[int]:
    have = table.get(key, ())
    return (have,) if type(have) is int else have


class WordIndex:
    """The items' words. ``put`` and ``drop`` change single items; ``search`` answers. Not thread-safe by itself."""

    def __init__(self) -> None:
        self._slots: dict[int, int] = {}  # item id -> its slot in the columns
        self._rows = _Columns()
        self._names: dict[str, Name] = {}
        # word -> where it stands, as slot * 8 + place (SERIES ... OTHER): one number, or an array of them
        self._words: dict[str, int | array] = {}
        self._together: dict[str, int | array] = {}  # neighbouring words as one
        self._numbers: dict[float, int | array] = {}  # own number, year, start: 0, 1, 2
        # what a search looks through: the words in order, all of them in one text, by their length
        self._new: dict[str, list[str]] = {"words": [], "together": []}  # not in there yet
        self._sorted: dict[str, list[str]] = {"words": [], "together": []}
        self._blob = "\n"
        self._by_length: dict[int, list[str]] | None = None
        self._answers: OrderedDict[tuple, Hits] = OrderedDict()

    def __len__(self) -> int:
        return len(self._slots)

    def __iter__(self) -> Iterator[int]:
        return iter(self._slots)

    def stamp(self, item_id: int) -> int | None:
        """The stamp the item was put with, None when it is not here."""
        slot = self._slots.get(item_id)
        return None if slot is None else self._rows.stamp[slot]

    def of_series(self, series_ids: Collection[int]) -> list[int]:
        series = self._rows.series
        return [i for i, slot in self._slots.items() if series[slot] in series_ids]

    # --- filling ---------------------------------------------------------------------------------------------------

    @staticmethod
    def _places(item: Item, title: tuple[tuple[str, ...], ...]) -> tuple[dict[str, int], dict[str, int], dict[float, int]]:
        """Every word of the item with the best place it stands in; the same for words written together, numbers."""
        texts = [(OTHER, _read(text, OTHER)) for text in item.other]
        texts += [(PERSON, _known(text, PERSON)) for text in item.people]
        texts.append((TITLE, title))
        texts += [(SERIES, _known(text, SERIES)) for text in item.series]
        words: dict[str, int] = {}
        together: dict[str, int] = {}
        for place, (found, parts, joined) in texts:  # the best place comes last and stays
            words.update(dict.fromkeys(found, place))
            words.update(dict.fromkeys(parts, place))
            together.update(dict.fromkeys(joined, place))
        numbers = {float(value): 2 for value in (item.start,) if value}
        numbers.update({float(value): 1 for value in (item.year,) if value})
        numbers.update({float(value): 0 for value in item.numbers})
        return words, together, numbers

    def put(self, item: Item) -> None:
        self.drop(item.id)
        slot = self._slots[item.id] = len(self._rows.id)
        text = item.series[0] if item.series else ""
        name = self._names.get(text)
        if name is None:
            name = self._names[text] = Name(text)
        title = _read(item.title, TITLE)
        self._rows.add((item.id, item.library_id, item.series_id or 0, item.start or item.year or 9999,
                        math.inf if item.number is None else item.number, item.place, item.year or 9999, item.stamp,
                        name, *_forms(title[0], title[2])))
        tables = zip((self._words, self._together, self._numbers), (*self._new.values(), []), self._places(item, title))
        for table, new, places in tables:
            for key, place in places.items():
                have = table.get(key)
                if have is None:
                    table[key] = slot * 8 + place
                    new.append(key)
                elif type(have) is int:
                    table[key] = array("I", (have, slot * 8 + place))
                else:
                    have.append(slot * 8 + place)
        self._answers.clear()

    def drop(self, item_id: int) -> None:
        slot = self._slots.pop(item_id, None)
        if slot is None:
            return
        self._rows.library[slot] = DEAD
        self._answers.clear()
        if not self._slots:
            self.__init__()

    @property
    def worn(self) -> bool:
        """So many items were changed or dropped that a ``tidied`` copy is worth its time."""
        return len(self._rows.id) > 1000 + len(self._slots) * 5 // 4

    def tidied(self) -> WordIndex:
        """A copy without what the changed and dropped items left behind. This one can answer meanwhile."""
        new = WordIndex()
        moved: list[int | None] = [None] * len(self._rows.id)
        for slot in sorted(self._slots.values()):
            moved[slot] = new._slots[self._rows.id[slot]] = len(new._slots)
            new._rows.add(column[slot] for column in self._rows.all)
        used = set(map(id, new._rows.name))
        new._names = {text: name for text, name in self._names.items() if id(name) in used}
        for which in ("_words", "_together", "_numbers"):
            table = getattr(new, which)
            for key in getattr(self, which):
                kept = [moved[p >> 3] * 8 + (p & 7) for p in _postings(getattr(self, which), key)
                        if moved[p >> 3] is not None]
                if kept:
                    table[key] = kept[0] if len(kept) == 1 else array("I", kept)
        new._new = {"words": list(new._words), "together": list(new._together)}
        return new

    def _prepare(self) -> None:
        """Takes the words that came since the last search into what a search looks through."""
        for which, new in self._new.items():
            if not new:
                continue
            words = [w for w in new if which == "together" or w[0].isalpha()]
            new.clear()
            self._sorted[which] += words
            self._sorted[which].sort()
            if which == "words":
                self._blob += "\n".join([*words, ""])
            self._by_length = None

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
        while len(self._answers) > KEPT or (len(self._answers) > 1
                                            and sum(len(h.items) for h in self._answers.values()) > KEPT_IDS):
            self._answers.popitem(last=False)
        return hits

    def _match(self, words: tuple[str, ...], libraries: frozenset[int] | None, slip: bool) -> dict[int, tuple[int, bool]]:
        """slot -> (cost, whether a word stands in the name, title or people) of the items that have every word."""
        found: dict[int, tuple[int, bool]] = {}
        library = self._rows.library
        for reading in self._readings(words):
            parts = sorted(((w[0].isdigit(), self._places_of(w, w == reading[-1], slip)) for w in reading),
                           key=lambda part: len(part[1]))
            for slot, first in parts[0][1].items():
                if library[slot] == DEAD or (libraries is not None and library[slot] not in libraries):
                    continue
                cost, named = first, first < OTHER and not parts[0][0]
                for number, places in parts[1:]:
                    more = places.get(slot)
                    if more is None:
                        break
                    cost += more
                    named = named or (more < OTHER and not number)
                else:
                    if slot not in found or (cost, not named) < (found[slot][0], not found[slot][1]):
                        found[slot] = (cost, named)
        return found

    def _readings(self, words: tuple[str, ...]) -> Iterable[tuple[str, ...]]:
        """The words as typed, and with two neighbours as one word where a name has that word ("spider man")."""
        yield words
        for i, (a, b) in enumerate(zip(words, words[1:])):
            if a[0].isalpha() and b[0].isalpha() and a + b in self._words:
                yield (*words[:i], a + b, *words[i + 2:])

    def _places_of(self, word: str, last: bool, slip: bool) -> dict[int, int]:
        """slot -> the cost of the best match of one word (``last``: the one the user may still be typing)."""
        out: dict[int, int] = {}
        done: set[str] = set()  # the cheapest match is looked for first: what it found is not read again

        def add(which: str, w: str, cost: int, within: int = OTHER) -> None:
            if which + w in done:
                return
            done.add(which + w)
            places = _postings(self._words if which == "words" else self._together, w)
            if not out and within == OTHER:
                out.update({p >> 3: (p & 7) + cost for p in places})
                return
            for p in places:
                slot, place = p >> 3, p & 7
                if place <= within and place + cost < out.get(slot, 99):
                    out[slot] = place + cost

        if word[0].isdigit():
            out.update({p >> 3: p & 7 for p in _postings(self._numbers, float(word))})
            for p in _postings(self._words, word):  # in a file name only a long number says something
                if (p & 7 < OTHER or len(word) >= 4) and (p & 7) + IN_NAME < out.get(p >> 3, 99):
                    out[p >> 3] = (p & 7) + IN_NAME
            return out
        add("words", word, SAME)
        add("together", word, SAME)
        if len(word) > 1 or last:
            for which in ("words", "together"):
                for w in self._beginning(which, word):
                    add(which, w, BEGINS)
        if len(word) >= MIN_STEM:
            for w in self._beginning("words", word[:MIN_STEM]):
                if word_match(word, w):
                    add("words", w, FORM)
        if len(word) >= MIN_PART or _UNSPACED.search(word):
            for w in self._holding(word):
                add("words", w, PART)
        if slip and len(word) >= MIN_SLIP:
            for w in self._near(word):
                add("words", w, SLIP, PERSON)
                add("together", w, SLIP, PERSON)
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
        if self._by_length is None:
            self._by_length = defaultdict(list)
            for words in self._sorted.values():
                for w in words:
                    if len(w) >= MIN_SLIP and w[0].isalpha():
                        self._by_length[len(w)].append(w)
        for length in range(len(word) - most, len(word) + most + 1):
            for w in self._by_length.get(length, ()):
                if len(letters.difference(w)) <= most \
                        and any(w.find(piece, max(0, at - most), at + most + len(piece)) >= 0 for piece, at in pieces) \
                        and slips(word, w, most):
                    yield w

    # --- order -----------------------------------------------------------------------------------------------------

    def _order(self, q: Query, found: dict[int, tuple[int, bool]], similar: bool) -> Hits:
        letters = [w for w in q.words if not w[0].isdigit()] or list(q.words)
        full, name_only = "".join(q.words), "".join(letters)
        # the items whose own number was typed
        own = {p >> 3 for w in q.words if w[0].isdigit() for p in _postings(self._numbers, float(w)) if not p & 7}

        def step(whole: str, bare: str) -> int:
            """0: the name is what was typed; 1: without the numbers; 2: it begins with it; 3: neither."""
            if not whole:
                return 3
            if whole == q.typed or bare == full:
                return 0
            return 1 if bare == name_only else 2 if bare.startswith(name_only) or whole.startswith(q.typed) else 3

        def words_left(name: Name) -> tuple[int, int]:
            """(typed words the name does not have, words of the name that were not typed)."""
            words = name.words.split()
            hit = [[w for w in words if w.startswith(x) or word_match(x, w)] for x in letters]
            return sum(1 for h in hit if not h), len(words) - len({w for h in hit for w in h})

        of_names: dict[Name, tuple[int, int, int]] = {}
        items, series = [], {}
        id_, _, series_, start, number, place, year, _, name, whole, bare = self._rows.all
        for slot, (cost, named) in found.items():
            its_name = name[slot]
            of_name = of_names.get(its_name)
            if of_name is None:
                of_name = of_names[its_name] = (step(its_name.whole, its_name.bare), *words_left(its_name))
            of_series, missing, more = of_name
            of_title = step(whole[slot], bare[slot])
            if of_series == 0 or of_title == 0:
                rank = 0
            elif of_series == 1:
                rank = 0 if slot in own else 1
            else:
                rank = 2 if of_series == 2 or of_title < 3 else 3
            sid = series_[slot]
            order = (start[slot], its_name.sort, sid, number[slot], place[slot], year[slot])
            items.append((rank, cost, more, order, id_[slot]))
            if not sid or not (named or of_series == 0 or of_title == 0):
                continue  # a series is no answer because its publisher or a file name has the word
            best = (of_series, missing, cost, more, order, sid)
            if sid not in series or best < series[sid]:
                series[sid] = best
        items.sort()
        return Hits(tuple([row[-1] for row in items]), tuple(sorted(series, key=series.get)),
                    frozenset(sid for sid, best in series.items() if best[0] == 0 or not best[1]), similar)


def _digit_groups(text: str) -> list[str]:
    """The parts of the numbers written with a comma or a point: "2.0" is also typed "2 0", "1,000" as "1 000"."""
    if not _GROUP.search(text):
        return []
    return [_numeral(part) for m in _GROUPED.finditer(text) for part in re.split("[.,]", m.group())]


def _owners(text: str) -> list[str]:
    """The words of a text that carry a possessive "'s": "Joe's Pizza" is also typed "joes pizza"."""
    if not _has_apostrophe(text):
        return []
    return [w[-1] for m in _POSSESSIVE.finditer(text) if (w := tokens(text[:m.start()]))]


def among(items: Iterable[Item], text: str | None, *, similar: bool = False) -> Hits:
    """The same search over a short list made for one question (the saved articles)."""
    index = WordIndex()
    for item in items:
        index.put(item)
    return index.search(text, similar=similar)
