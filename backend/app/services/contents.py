"""What a collected edition holds, as evidence for its run: "Example Hero: The Long Night" whose list says it reprints
"Example Hero (1974) #12-17" belongs to that run, whatever the book is called.

The matcher (``series_match``) looks for a file's run among the runs of the file's *own* title. This module asks the
second question: which title do most of the issues in its collected list come from, and which run of it? Plain records
in, no database, no file, no network.

It answers only when the evidence is safe, else None (the older answer stands), because a wrong run costs the user more
than a book left where it is:

* one title holds at least ``MOST`` of the listed issues (a crossover has no main run);
* the title is one the library or the ComicVine cache already knows, or one that is spelled like a title and has its
  run's year beside it. A list is often read by OCR: a misread title is matched to a known spelling, or to the book's
  own name;
* a run year in the list must be the run's own year; two years in one list are a question, not an answer, and a past
  year in which nobody knows a run of a title whose runs are known is a misread one;
* a book whose name does not hold that title needs more (``OTHER``): nearly all of its issues, in one stretch (single
  issues picked from many years are a themed book), and a name of its own that is no run's title;
* the same issues by other writers in that run speak against it;
* a line that follows a character's whole history ("Epic Collection", ``LINES``) is a title of its own.

An answer is *sure* only when the list names the run's year, something else confirms that run (the library, ComicVine,
the lists of ``KNOWN_LISTS`` other books, or a book of its first issues printed when they came out: a misread year makes
a run that never was), the book's own name begins with the run's title (a list cut short names whatever was on its first
line, and "Hero" may be a misread "Mighty Hero") and names no second character, the title has a clear majority
(``CLEAR``), and the list was read from the book, not answered by the AI. Everything else is a proposal to look at first.

The volumes of one line are asked together (``lines``): a line whose volumes go to different runs, or of which some stay
behind, is never sure, and a volume without a readable list follows the others.
"""

from __future__ import annotations

import dataclasses
import difflib
import re
from collections import Counter
from dataclasses import dataclass, field

from . import series_match as M
from . import universe_tags
from .filename_parser import series_key

MOST = 0.6
CLEAR = 0.65
OTHER = 0.76
DENSE = 0.6  # of the numbers between its first and last issue
KNOWN_LISTS = 2
LEGACY = 100
MONTHS = 12  # issues a run has in a year
MIN_ISSUES = 2  # issues of the main title a list must name
SAME = 0.93  # how alike a misread title and a known one must be
SHORT = 7  # letters: a shorter title is never corrected (one letter makes another title)
LINES = re.compile(r"\b(epic\s+collection|masterworks|dc\s+finest|marvel-verse|origins?\s+collection|visionaries|"
                   r"compendium|complete\s+case\s+files|greatest\s+\w+\s+stories|treasury|classic)\b", re.IGNORECASE)
# credits, legal lines and advertisements that a page reader takes for titles
NOISE = re.compile(r"\b(editors?|director|manager|president|senior|sales|publisher|licens\w*|copyright|rights\s+reserved|"
                   r"isbn|printed|manufactur\w*|growth|talent\s+relations|vp)\b", re.IGNORECASE)
_LEAD = re.compile(r"^\s*(?:materials?\s+from|stories\s+from|plus|and|also)\s+", re.IGNORECASE)
_WORDS = re.compile(r"[^\W_]+")  # letters and digits of any script
_PLAIN = {"the", "and", "vol", "volume", "book", "collection", "omnibus", "edition", "complete", "tpb"}

IN_NAME = "the run's title is in the book's name"
SIGNALS = (IN_NAME, "shares writers with the run's files",
           "continues the issues of the line's neighbouring volume")


@dataclass
class Main:
    """The title most of an edition's issues come from."""
    head: str  # its key
    name: str  # a known spelling
    share: float
    issues: int
    years: Counter = field(default_factory=Counter)  # run year the list names -> issues
    ranges: tuple[dict, ...] = ()
    known: bool = True  # False: only this book's list has the title, neither the library nor ComicVine's cache


@dataclass
class Answer:
    decision: M.Decision
    main: Main
    sure: bool  # evidence enough to offer it as certain
    rec: M.Rec  # the book as a book of that title: what ``series_match.check`` is asked with
    reasons: list[str] = field(default_factory=list)


class Titles:
    """The titles that are known: {key: a spelling} of the library's series and the cached ComicVine volumes."""

    def __init__(self, names) -> None:
        self.names: dict[str, str] = {}
        for name in names:
            key = series_key(name or "")
            if key:
                self.names.setdefault(key, name)
        self._by_length: dict[int, list[str]] = {}
        for key in self.names:
            self._by_length.setdefault(len(key), []).append(key)
        self._seen: dict[str, str | None] = {}

    def find(self, title: str) -> str | None:
        """The key of the known title this text is, also one letter off; None: not a known title."""
        key = series_key(_LEAD.sub("", title))
        if key in self.names:
            return key
        if len(key) < SHORT:
            return None
        if key not in self._seen:
            # (the last characters must agree on being a number: "Example 2099" is not "Example 2009")
            close = [(difflib.SequenceMatcher(None, key, k).ratio(), k) for size in (-1, 0, 1)
                     for k in self._by_length.get(len(key) + size, ())
                     if k[:1] == key[:1] and _digits(k) == _digits(key)]
            best = sorted((c for c in close if c[0] >= SAME), reverse=True)[:2]
            self._seen[key] = best[0][1] if best and (len(best) == 1 or best[0][0] > best[1][0]) else None
        return self._seen[key]


def _digits(key: str) -> str:
    return "".join(c for c in key if c.isdecimal())


def _add(main: Main, r: dict, issues: int) -> None:
    main.issues += issues
    main.ranges += ({**r, "title": main.name},)
    year = r.get("year")
    if isinstance(year, int) and year >= 1930:
        main.years[year] += issues


def _spelled(title: str) -> bool:
    """A title nobody knows that reads like one, not like a scrap of a sentence or of damaged print."""
    words = title.split()
    return 0 < len(words) <= 9 and title[0].isalnum() and not title[0].islower() \
        and not re.search(r"[^\w\s:&'!?.,\-–/()+]|_|\d[A-Za-z]{3,}|[a-z][A-Z]{2,}", title) \
        and sum(w[0].islower() for w in words if len(w) > 3) <= 1


OWN_SPELLING = 0.78  # how alike a title nobody knows and words of the book's own name must be


def _own_spelling(title: str, names: tuple[str, ...]) -> str:
    """A title a page reader damaged ("Exomple Hera") as the book's own name spells it, else the title as it is."""
    key = series_key(title)
    if len(key) < SHORT:
        return title
    size, best = len(title.split()), (OWN_SPELLING, title)
    for name in names:
        words = re.findall(r"[^\s,;()\[\]]+", name)
        for n in range(max(1, size - 2), size + 2):
            for i in range(len(words) - n + 1):
                phrase = " ".join(words[i:i + n]).strip(" -–—:")
                other = series_key(phrase)
                if other == key:
                    return title  # spelled the same: the list's own punctuation stays
                # (a 4 or an 8 is often a damaged "X" or "&"; any other number is part of the title)
                if abs(len(other) - len(key)) <= 2 and _digits(other) in (_digits(key), _digits(key).strip("48")):
                    alike = difflib.SequenceMatcher(None, key, other).ratio()
                    if alike > best[0]:
                        best = (alike, phrase)
    return best[1]


def main_title(rec: M.Rec, titles: Titles, *, unknown_too: bool = False) -> Main | None:
    """The known title that holds most of the issues ``rec`` reprints; None: no list, a crossover, or a title nobody
    knows (``unknown_too``: that one, when it is spelled like a title)."""
    found: dict[str, Main] = {}
    unknown: list[tuple[str, int | None, int]] = []
    others: dict[str, Main] = {}
    total = 0
    names = tuple(n for n in (rec.name, rec.title) if n)
    for r in rec.ranges:
        title = (r.get("title") or "").strip()
        if not title or NOISE.search(title) or r.get("start") in (None, ""):
            total += 1  # an unreadable entry still counts against a majority
            continue
        issues = len(M._numbers(r))
        if not issues or issues > 300:
            total += 1
            continue
        total += issues
        key = titles.find(title)
        if key is None:
            title = _own_spelling(title, names)
            key = titles.find(title)
        if key is None:
            unknown.append((series_key(title), r.get("year"), issues))
            if unknown_too and (head := M.line_of(title).head) and _spelled(title):
                _add(others.setdefault(head, Main(head, title, 0.0, 0, known=False)), r, issues)
            continue
        main = found.setdefault(key, Main(key, titles.names[key], 0.0, 0))
        _add(main, r, issues)
    if not found and not others:
        return None
    best = max((*found.values(), *others.values()), key=lambda m: (m.issues, m.known))
    best.share = best.issues / total
    for key, year, issues in unknown if best.known else ():  # "Example Hero HI (1999)": the title with a letter or two too many
        if key.startswith(best.head) and len(key) - len(best.head) <= 2 and isinstance(year, int) and year >= 1930:
            best.years[year] += issues
    return best if best.share >= MOST and best.issues >= MIN_ISSUES else None


def _tokens(text: str | None) -> set[str]:
    return {w for w in _WORDS.findall(M._plain(text or "")) if len(w) > 1 and w not in _PLAIN}


def _begins(name: str | None, title: str) -> bool:
    """The name begins with the whole title, articles and the like aside."""
    words = [w for w in _WORDS.findall(M._plain(title)) if w not in _PLAIN]
    return bool(words) and [w for w in _WORDS.findall(M._plain(name or "")) if w not in _PLAIN][:len(words)] == words


def listed_runs(recs, titles: Titles) -> Counter:
    """{(title key, run year): books whose list names that run} over the library's editions."""
    out: Counter = Counter()
    for rec in recs:
        named = {(key, r["year"]) for r in rec.ranges if isinstance(r.get("year"), int) and r["year"] >= 1930
                 and (title := (r.get("title") or "").strip()) and not NOISE.search(title)
                 and (key := titles.find(title))}
        out.update(named)
    return out


def two_runs(listed: Counter | None, head: str, a: int, b: int) -> bool:
    """The collected lists of several books name each of two years for a title: two runs, also when a year apart
    (lists follow one rule, so one run does not get two years there)."""
    return listed is not None and min(listed[(head, a)], listed[(head, b)]) >= KNOWN_LISTS


def _numbers_text(ranges) -> str:
    """ "#13-15, #21": the issues of the main title as the list names them."""
    held = sorted({n for r in ranges for n in M._numbers(r)})
    parts: list[list[float]] = []
    for n in held:
        if parts and n - parts[-1][1] <= 1:
            parts[-1][1] = n
        else:
            parts.append([n, n])
    if len(parts) > 4:
        return f"#{held[0]:g}-{held[-1]:g}"
    return ", ".join(f"#{a:g}" + (f"-{b:g}" if b != a else "") for a, b in parts)


def _in_time(rec: M.Rec, numbers: list[float], year: int) -> bool:
    """A book of the first issues of a run that started in ``year``, printed soon after them."""
    return bool(rec.year and numbers) and min(numbers) <= 1 and year <= rec.year <= year + 1 + max(numbers) / M.USUAL


def answer(rec: M.Rec, titles: Titles, views, catalogue: dict[int, dict] | None = None, *,
           file_name: str = "", listed: Counter | None = None) -> Answer | None:
    """The run most of ``rec``'s issues come from, when it is another title than its own. ``views``: called with a
    title key, gives the library's series of that title (``M.SeriesView``); ``listed``: ``listed_runs``."""
    if not rec.collected or LINES.search(f"{rec.name} {file_name}"):
        return None
    main = main_title(rec, titles, unknown_too=True)
    own = M.line_of(rec.name).head
    if main is None or main.head == own:
        return None
    if any(M.line_of(r.get("title") or "").head == own for r in rec.ranges):
        return None  # "Hero Corps" that reprints its own #4 beside old issues of "Hero"
    if main.head in own and own in titles.names and any(
            abs(v["start_year"] - y) <= 1 for v in M._volumes(catalogue, own) for y in main.years):
        return None  # "Hero" of a "Mighty Hero" book, whose own title has a run of that year: a list cut short
    if not main.known and not main.years:
        return None  # a title only this list has, and no year: nothing says which run
    numbers = [n for r in main.ranges for n in M._numbers(r)]
    in_name = bool(words := _tokens(main.name)) and words <= _tokens(f"{rec.name} {rec.title or ''} {file_name}")
    if not in_name:
        dense = len(set(numbers)) >= DENSE * (max(numbers) - min(numbers) + 1)
        known_title = any((v.get("count_of_issues") or 0) >= M.MIN_RUN_ISSUES for v in M._volumes(catalogue, own)) \
            or any(not m.collected for v in views(own) for m in v.members)
        if main.share < OTHER or not dense or known_title:
            return None
    elif main.share < CLEAR and len(universe_tags.find(rec.name)) > 1:
        return None  # a meeting of two characters: neither one's run holds it
    asked = dataclasses.replace(rec, name=main.name, ranges=main.ranges, cv_volume_id=None, volume=None, number=None,
                                file_line="")
    year = main.years.most_common(1)[0][0] if main.years else None
    series = [dataclasses.replace(v, members=[m for m in v.members if m.id != rec.id]) for v in views(main.head)
              if not (year and v.run and abs(v.run - year) == 1 and two_runs(listed, main.head, v.run, year))]
    got = M.decide(asked, [v for v in series if v.members or v.run is not None], catalogue=catalogue)
    if got.action not in ("join", "new") or got.run is None:
        return None
    if any("same issues are by other writers" in r or "beyond its" in r for r in got.reasons):
        return None
    signals = [IN_NAME] if in_name else []
    signals += [s for s in SIGNALS[1:] if s in got.reasons]
    target = next((v for v in series if v.id == got.series_id), None)
    if SIGNALS[1] not in signals and target is not None and rec.writers & M._writers(target.members):
        signals.append(SIGNALS[1])
    text = f"it collects {main.name} {_numbers_text(main.ranges)}"
    if not main.years:
        if got.action != "join" or got.strength not in ("strong", "medium") or not got.exact:
            return None
        return Answer(got, main, False, asked, [text, *signals])
    if len(main.years) > 1 or got.run != year or (rec.year and rec.year + 1 < year):  # (printed before its run)
        return None
    volumes = M._volumes(catalogue, main.head)
    known = got.exact and target is not None or any(v["start_year"] == year for v in volumes) \
        or (listed or {}).get((main.head, year), 0) > KNOWN_LISTS  # (its own list is one of them)
    if not known and any(v["start_year"] > year for v in volumes):
        return None  # ComicVine lists this title's runs up to later years, and none of this one
    # more issues than ComicVine counts in that run; numbers over a hundred are a return to the title's old numbering
    beyond = any(M.MIN_RUN_ISSUES <= (v.get("count_of_issues") or 0) < max(numbers) <= LEGACY for v in volumes
                 if v["start_year"] == year)
    # numbers the run would only reach after the title's next run began: one of the two years is misread
    starts = {v["start_year"] for v in volumes} | {v.run for v in series if v.run and v.exact} \
        | {y for (head, y), books in (listed or {}).items() if head == main.head and books >= KNOWN_LISTS}
    after = min((y for y in starts if y > year), default=None)
    beyond = beyond or after is not None and MONTHS * (after - year) <= max(numbers) <= LEGACY
    confirmed = known or _in_time(rec, numbers, year)
    sure = confirmed and not beyond and (not rec.year or rec.year >= year) and _begins(rec.name, main.name) \
        and main.share >= CLEAR and len(universe_tags.find(rec.name)) < 2 and not rec.guessed
    return Answer(got, main, sure, asked, [f"{text} ({year})", *signals])


LINE = "the other volumes of its line go there"
FOLLOW = 2  # volumes that must agree before one without a list follows them


def lines(books: list[tuple[int, M.Rec]], answers: dict[int, Answer], titles: Titles,
          stays) -> tuple[set[int], dict[int, int]]:
    """The volumes of one line and the runs their lists name. ``books``: (series id, record) of the library's editions;
    ``answers``: by record id; ``stays(rec)``: the library already knows where this one belongs.
    Returns (the ids whose line is split: some of its volumes go elsewhere or stay, {id of a volume without an answer:
    id of the volume it follows})."""
    held: dict[tuple, list[M.Rec]] = {}
    for sid, rec in books:
        held.setdefault((sid, M.line_of(rec.name).key), []).append(rec)
    split: set[int] = set()
    follow: dict[int, int] = {}
    for recs in held.values():
        going = [r for r in recs if r.id in answers]
        if not going:
            continue
        runs = {(answers[r.id].main.head, answers[r.id].decision.run) for r in going}
        rest = [r for r in recs if r.id not in answers]
        if len(runs) == 1 and len(going) >= FOLLOW:
            lead = next((r for r in going if answers[r.id].sure), going[0])
            head, run = answers[lead.id].main.head, answers[lead.id].decision.run
            for r in rest:
                main = main_title(r, titles)
                if r.number is not None and not stays(r) and (main is None or (
                        main.head == head and set(main.years) <= {run})):
                    follow[r.id] = lead.id
        if len(runs) > 1 or any(r.id not in follow for r in rest):
            split |= {r.id for r in going}
    return split, follow
