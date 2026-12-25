"""Research prototype (not wired into the app): a precision-first answer to "which series does this file go to?".

A series is a *run*: the issues published under one title from one start year ("Example Hero (2011)" #1-36), plus
every collected edition that reprints them, whatever the edition's line is called ("Example Hero by Ann Writer",
its omnibus, a second edition, a fan-made collection). The rule chain in ``library._pick_run`` always answers; a
wrong join costs the user more than a question, so this matcher answers ``join``, ``new`` or ``abstain`` with the
reasons and the candidates it weighed. It reads plain records (what the database already holds about the file and
the library's series), never a file and never the network.

How it decides (``decide``):

1. **The title.** ``line_of`` reads the head title and the creators of an edition line; look-alikes stay apart
   ("<Title> Noir", "<Title>: <Subtitle>", "<Title> Epic Collection" are titles of their own).
2. **The runs of that title** (``known_runs``): the library's series (each with an explicit start year, or none
   when nobody knows it yet) and the cached ComicVine volume list as a catalogue (start year, issue count), without
   the entries that are no runs (a volume of one to three issues is a book or a one-shot; another publisher's
   volumes are translations).
3. **Evidence per run** (``_score``): a run that began after the edition, or whose issue could not be out by the
   edition's year, is impossible. Everything else adds or subtracts: the run's issue count, the creators of the
   files already in the run (the same issues by other writers count against it), how soon the edition followed its
   issues, the volumes of its own line already there (the next number, the next range, another scan of the same
   volume). A run year named by the collected list, or a shared ComicVine volume, decides alone.
4. **The answer.** The best run wins only with enough evidence and a clear lead; then the file joins that run's
   series, or starts it ("new series Example Hero (1964)") when the library has none. Otherwise ``abstain``: the
   user chooses among the listed candidates. A title with one known run and nothing against it keeps filing there.

Single issues go by the same runs: an issue number that the run could not have reached in the issue's year is
another run's.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from .fan_made import fan_made
from .filename_parser import base_letter, series_key

COLLECTED = {"tpb", "omnibus", "story_arc", "manga"}
EARLY_SLACK = 1  # as library.EARLY_SLACK: a cover date may run a year ahead of the run's start
MIN_RUN_ISSUES = 4  # a cached ComicVine volume with fewer issues is a book or a one-shot, not a run
FASTEST, USUAL, SLOWEST = 26, 12, 5  # issues a year
ENOUGH, LEAD = 3, 2  # the score a run needs, and its lead over the next one
UNSEEN = 1  # more is asked of a run the library holds no file of (known from the cached volume list only)
NO_KNOWN_RUN = "no known run of the title can be what it reprints"
NEAR_RUN = "a run of this title starts a year from that: the same run under another year, or another run?"
NEXT_TO = 3  # how far apart the numbers of two neighbouring issues are at most (``_neighbours``)
RELAUNCHED = 2  # years within which the same number again means a relaunch, not two runs kept in one series
OFF: frozenset[str] = frozenset()  # ablations for the benchmark (``decide(off=...)``): writers, recency, counts,
# line, dates, catalogue_filter, range_year, single


GUESSED = ("ai", "ai_web")  # sources of a list nobody read from the book


@dataclass
class Rec:
    """What the matcher knows about one file."""
    id: int
    name: str  # the proposed series name
    fmt: str  # issue | one_shot | tpb | omnibus | story_arc | manga
    number: float | None = None
    year: int | None = None  # the file's own (edition / cover) year
    title: str | None = None
    language: str | None = None
    writers: frozenset[str] = frozenset()
    ranges: tuple[dict, ...] = ()
    cv_volume_id: int | None = None
    volume: int | None = None  # ComicInfo <Volume> when it is a year
    publisher: str | None = None
    pending: bool = False  # its collected list has not been read yet
    # the line its file is named after ("Example Hero Omnibus v07" -> "examplehero"; ``series_key`` of the parsed
    # file name), for collected editions only: volumes named alike belong together (``same_name_volumes``)
    file_line: str = ""
    guessed: bool = False  # its list comes from the AI's knowledge, not from the book's own pages
    fan: bool = False  # a fan-made collection (``fan_made``): it has no year of print, its number is its maker's

    @property
    def collected(self) -> bool:
        return self.fmt in COLLECTED


@dataclass
class SeriesView:
    id: int
    name: str
    members: list[Rec] = field(default_factory=list)
    cv_volume_id: int | None = None
    run: int | None = None  # the run's start year; None: not known (a series of editions nobody dated)
    exact: bool = False  # the start year comes from a list, ComicVine or the user; else from a first cover date,
    # which may run a year ahead of it


@dataclass
class Decision:
    action: str  # join | new | abstain
    series_id: int | None = None
    run: int | None = None  # the run start year the file belongs to, when known
    strength: str = "none"  # strong | medium | weak | none
    reasons: list[str] = field(default_factory=list)
    candidates: list[tuple] = field(default_factory=list)  # (run start year or None, series id or None, score)
    exact: bool = False  # ``run`` is the run's start year as a list or ComicVine names it (else a cover year)


# ---------------------------------------------------------------------------------------------------- lines

_BY = re.compile(r"^(?P<head>.+?)\s+by\s+(?P<who>.+)$", re.IGNORECASE)
# one way only to read each repeat: two ways ("vol 1 collection" as one or as two, a blank before or after no sign) are
# 2^n for n repeats in a name that ends otherwise
_TAILS = re.compile(
    r"(?:(?:\s*[-–—:,]\s*|\s+)?(?:vol(?:ume)?\.?\s*\d+|(?:the\s+)?(?:ultimate|complete)\s+collection|"
    r"omnibus|deluxe\s+edition|\(?fan[\s-]?made\)?|\d+(?:st|nd|rd|th)\s+edition|collection))+\s*$", re.IGNORECASE)
_SPLIT_PEOPLE = re.compile(r"\s*(?:&|\band\b|,|/|\+)\s*", re.IGNORECASE)
_LINE_WORDS = re.compile(r"\b(?:epic\s+collection|visionaries|companion|saga|noir)\b", re.IGNORECASE)
# "Marvel Masterworks: Example Hero", "Example Hero Masterworks": an edition line of the title's first run
_MASTERWORKS = re.compile(r"^(?:[A-Za-z]+\s+)?masterworks\s*[:\-–—]\s*|\s*[:\-–—]?\s*\bmasterworks\b\s*$", re.IGNORECASE)
_REPRINT = re.compile(r"\b(?:omnibus|complete\s+collection|ultimate\s+collection|deluxe|edition|compendium|"
                      r"library|classic|masterworks|fan[\s-]?made)\b", re.IGNORECASE)


def _plain(text: str) -> str:
    """Letters without case and accents, for comparing names: "José Łąka" is "jose laka"; a letter of another script
    ("Анна", "花子") stays itself, so two such names are never the same nothing. Signs outside ASCII do not count."""
    if text.isascii():
        return text.casefold()
    out = []
    for ch in unicodedata.normalize("NFKC", text):
        if ch.isascii():
            out.append(ch)
        elif unicodedata.name(ch, "").startswith("LATIN"):
            out += [base_letter(c) for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)]
        elif unicodedata.category(ch)[0] in "LN" or (unicodedata.category(ch)[0] == "M" and out and not out[-1].isascii()):
            out.append(ch)
    return "".join(out).casefold()


@dataclass(frozen=True)
class Line:
    head: str  # key of the head title ("examplehero")
    key: str  # key of the whole cleaned name
    creators: frozenset[str]  # surnames of a "by" line, empty otherwise

    @property
    def bare(self) -> bool:
        return not self.creators and self.key == self.head


@lru_cache(maxsize=65536)
def line_of(name: str) -> Line:
    """ "Example Hero by Ann Writer Vol. 3 Collection" -> head "examplehero", creators {"writer"}."""
    cleaned = _clean(name)
    m = _BY.match(cleaned)
    if m and not _LINE_WORDS.search(m.group("who")):
        people = [p for p in _SPLIT_PEOPLE.split(m.group("who")) if p.strip()]
        surnames = frozenset(key.split()[-1] for p in people if (key := person_key(p)))
        return Line(series_key(m.group("head")), series_key(cleaned), surnames)
    return Line(series_key(cleaned), series_key(cleaned), frozenset())


def head_title(name: str) -> str:
    """The run's name of an edition line: "Example Hero by Ann Writer Omnibus" -> "Example Hero"."""
    cleaned = _clean(name)
    m = _BY.match(cleaned)
    return m.group("head").strip() if m and not _LINE_WORDS.search(m.group("who")) else cleaned


def _clean(name: str) -> str:
    text = (name or "").strip()
    text = _TAILS.sub("", text) or text
    return (_MASTERWORKS.sub("", text).strip() or text) if "masterworks" in text.casefold() else text


def is_annual(name: str) -> bool:
    return bool(re.search(r"\bannuals?\b", name or "", re.IGNORECASE))


def _class(fmt: str | None) -> str:
    return "omnibus" if fmt == "omnibus" else "tpb"


def _reprint(rec: Rec) -> bool:
    """An edition printed long after its issues as a rule (an omnibus, a complete collection, a second edition)."""
    return rec.fmt == "omnibus" or bool(_REPRINT.search(f"{rec.name} {rec.title or ''}"))


# -------------------------------------------------------------------------------------------- collected lists

_CLEAN_LABEL = re.compile(r"^[A-Z0-9][\w'’.:&!?,/ \-–()]{1,80}$")


def own_ranges(rec: Rec, head: str) -> list[dict]:
    """Collected ranges of the file's own title, without the noise labels OCR leaves ("img Title", "_ Ti")."""
    out = []
    for r in rec.ranges:
        title = (r.get("title") or "").strip()
        if not title or not _CLEAN_LABEL.match(title):
            continue
        if series_key(title) == head and r.get("start") not in (None, ""):
            out.append(r)
    return out


def _numbers(r: dict) -> list[float]:
    try:
        start = float(str(r.get("start")))
        end = float(str(r.get("end"))) if r.get("end") not in (None, "") else start
    except ValueError:
        return []
    if end < start or end - start > 2000:
        end = start
    return [float(n) for n in range(int(start), int(end) + 1)] if start == int(start) else [start]


def _span(rec: Rec, head: str) -> tuple[float, float] | None:
    numbers = [n for r in own_ranges(rec, head) for n in _numbers(r)]
    return (min(numbers), max(numbers)) if numbers else None


def _range_year(rec: Rec, head: str) -> int | None:
    """The run year the collected list names for the file's own title (the year most of its issues carry)."""
    years: dict[int, int] = {}
    for r in own_ranges(rec, head):
        if isinstance(r.get("year"), int) and r["year"] >= 1930:
            years[r["year"]] = years.get(r["year"], 0) + len(_numbers(r))
    return max(years, key=lambda y: (years[y], y)) if years and "range_year" not in OFF else None


# ------------------------------------------------------------------------------------------------------ runs


@dataclass
class RunInfo:
    start: int | None  # None: the library's series of this title whose run nobody knows
    exact: bool = True  # False: the first cover year of the library's issues (the run may have begun a year before)
    count: int | None = None  # issues, when the cached ComicVine volume list says
    series: list[SeriesView] = field(default_factory=list)
    listed: bool = False  # in the cached ComicVine volume list

    @property
    def members(self) -> list[Rec]:
        return [m for s in self.series for m in s.members]

    def year_of(self, n: float, per_year: int = USUAL) -> float | None:
        """About when issue ``n`` came out: from the nearest single issue the library holds, else the start."""
        held = [m for m in self.members if not m.collected and m.year and m.number is not None]
        if held:
            near = min(held, key=lambda m: abs(m.number - n))
            return near.year + (n - near.number) / per_year
        return None if self.start is None else self.start + (n - 1) / per_year


def _publisher_key(name: str | None) -> str:
    name = re.sub(r"\b(comics|publishing|entertainment|inc|studios)\b", "", _plain(name or ""))
    return "".join(ch for ch in name if unicodedata.category(ch)[0] in "LNM")


def known_runs(head: str, series: list[SeriesView], catalogue: dict[int, dict] | None,
               publisher: str | None = None) -> list[RunInfo]:
    """The runs of a head title: the library's series named like it (by their start year) and the cached ComicVine
    volumes of that name that are runs (``MIN_RUN_ISSUES``; the file's publisher when the list knows it)."""
    runs: list[RunInfo] = []
    mine = [s for s in series if line_of(s.name).head == head and line_of(s.name).bare]
    for s in sorted((s for s in mine if s.run is not None and s.exact), key=lambda s: (s.run, s.id)):
        info = next((r for r in runs if r.start == s.run), None)
        if info is None:
            info = RunInfo(s.run)
            runs.append(info)
        info.series.append(s)
    volumes = _volumes(catalogue, head)
    if "catalogue_filter" not in OFF:
        key = _publisher_key(publisher)
        same = [v for v in volumes if key and _publisher_key(v.get("publisher")) == key]
        volumes = same or [v for v in volumes if not key or not v.get("publisher")] or volumes
    for vol in sorted(volumes, key=lambda v: -(v.get("count_of_issues") or 0)):
        start, count = int(vol["start_year"]), vol.get("count_of_issues") or 0
        info = next((r for r in runs if r.start == start), None)
        if info is None:
            if count < MIN_RUN_ISSUES and "catalogue_filter" not in OFF:
                continue
            info = RunInfo(start)
            runs.append(info)
        info.listed = True
        if count >= MIN_RUN_ISSUES or "catalogue_filter" in OFF:
            info.count = max(info.count or 0, int(count))
    for s in sorted((s for s in mine if s.run is not None and not s.exact), key=lambda s: (s.run, s.id)):
        # a start year read off a cover: the run of that year or of the year before, when only one is known
        # (never by the year alone: its own first issues must be what that run published then)
        held = [m for m in s.members if not m.collected and m.year and m.number is not None]
        first = min(held, key=lambda m: m.number) if held else None
        near = [r for r in runs if r.exact and (r.start == s.run or (
            r.start == s.run - 1 and first is not None and _could_publish(r.start, first.number, first.year)))]
        info = near[0] if len(near) == 1 else next((r for r in runs if not r.exact and r.start == s.run), None)
        if info is None:
            info = RunInfo(s.run, exact=False)
            runs.append(info)
        info.series.append(s)
    undated = []
    for s in (s for s in mine if s.run is None):
        # a series of issues nobody dated: the one known run that could have published them
        held = [m for m in s.members if not m.collected and m.year and m.number is not None]
        low = min(held, key=lambda m: m.number) if held else None
        could = [r for r in runs if low and r.exact and _could_publish(r.start, low.number, low.year)]
        if len(could) == 1:
            could[0].series.append(s)
        else:
            undated.append(s)
    if undated:
        runs.append(RunInfo(None, exact=False, series=undated))
    return runs


def _could_publish(start: int, n: float, year: int) -> bool:
    """A run begun in ``start`` could have reached issue ``n`` in ``year``."""
    return start + (n - 1) / FASTEST - EARLY_SLACK - 0.5 <= year <= start + (n - 1) / SLOWEST + EARLY_SLACK + 0.5


_BY_HEAD: dict[int, tuple[int, dict[str, list[dict]]]] = {}


def _volumes(catalogue: dict[int, dict] | None, head: str) -> list[dict]:
    """The cached ComicVine volumes named like ``head`` (indexed once per catalogue)."""
    if not catalogue:
        return []
    cached = _BY_HEAD.get(id(catalogue))
    if cached is None or cached[0] != len(catalogue):
        index: dict[str, list[dict]] = {}
        for vol in catalogue.values():
            if vol.get("start_year"):
                index.setdefault(series_key(vol.get("name") or ""), []).append(vol)
        _BY_HEAD.clear()
        _BY_HEAD[id(catalogue)] = cached = (len(catalogue), index)
    return cached[1].get(head, [])


def _run_at(runs: list[RunInfo], year: int | None) -> RunInfo | None:
    """The run that starts in exactly ``year`` (None: the series nobody dated). A run a year off is never the same
    run by its year alone: two relaunches a year apart are two runs (``_near_runs``)."""
    if year is None:
        return next((r for r in runs if r.start is None), None)
    hit = [r for r in runs if r.start == year and r.exact] or [r for r in runs if r.start == year]
    return hit[0] if len(hit) == 1 else None


def _near_runs(runs: list[RunInfo], year: int) -> list[RunInfo]:
    """The runs that start a year before or after ``year``: the same run under another source's year (an indicia
    year against ComicVine's, a first cover date), or the title's next run."""
    return [r for r in runs if r.start is not None and r.start != year and abs(r.start - year) <= EARLY_SLACK]


_NO_INITIALS = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]")  # kana, Chinese characters, Hangul


def person_key(name: str) -> str:
    """ "Walter Example", "Walt Example", "W. Example" -> "w example" (creators are spelled many ways); a name in a script
    that has no initials ("山田 花子") is the whole name. Empty when it has no letters: nobody, never the same person."""
    plain = _plain(name)
    words = "".join(ch if unicodedata.category(ch)[0] in "LM" else " " for ch in plain).split()
    if _NO_INITIALS.search(plain):
        return "".join(words)
    words = [w for w in words if w not in ("jr", "sr", "ii", "iii")]
    return f"{words[0][0]} {words[-1]}" if len(words) > 1 else "".join(words)


def person_keys(names) -> frozenset[str]:
    return frozenset(key for name in names or [] if isinstance(name, str) and (key := person_key(name)))


def _writers(members: list[Rec]) -> frozenset[str]:
    return frozenset(w for m in members for w in m.writers)


def _score(rec: Rec, run: RunInfo, head: str, span: tuple[float, float] | None, line: Line,
           latest: int | None, against: list[str] | None = None) -> tuple[int, list[str]] | None:
    """Evidence that the edition ``rec`` reprints ``run``: (score, reasons), or None when it cannot. ``against``
    collects what speaks against the run (the accept check's warnings)."""
    score, why = 0, []
    against = against if against is not None else []
    top = span[1] if span else None
    guess = False
    if top is None and rec.number and rec.fmt == "tpb" and not _reprint(rec):
        top, guess = rec.number * 6, True  # no list: volume N of a paperback line ends near issue 6N
    if run.start is not None and rec.year:
        if run.start > rec.year + EARLY_SLACK:
            return None  # an edition never reprints a run that began after it
        if top is not None and "dates" not in OFF:
            n = top if not guess else rec.number * 4 - 3
            if run.start + (n - 1) / FASTEST > rec.year + EARLY_SLACK:
                return None  # that issue could not be out yet
    members = run.members
    if run.count and span and "counts" not in OFF:
        if top <= run.count:
            score += 1
            why.append(f"#{top:g} is within its {run.count} issues")
            if top > 60:
                score += 1
        else:
            score -= 3
            why.append(f"#{top:g} is beyond its {run.count} issues")
            against.append(why[-1])
    if top is not None and rec.year and run.start is not None and "recency" not in OFF and not _reprint(rec):
        gap = rec.year - (run.year_of(top) or rec.year)
        if -1.5 <= gap <= 3:
            score += 1
            why.append("printed soon after those issues")
            if run.start == latest:
                score += 1
        elif gap > 8:
            score -= 3  # old issues come back as omnibuses and collections, not as a numbered paperback line
            why.append("printed long after those issues")
            against.append(why[-1])
    if rec.writers and members and "writers" not in OFF:
        there = _writers(members)
        if rec.writers & there:
            score += 2
            why.append("shares writers with the run's files")
        elif there:
            same_issues = span and _writers([m for m in members if _overlaps(m, head, span)])
            score -= 3 if same_issues else 1
            why.append("the same issues are by other writers there" if same_issues else "other writers there")
            if same_issues:
                against.append(why[-1])
    if "line" not in OFF:
        mine = [m for m in members if m.collected and line_of(m.name).key == line.key and m.id != rec.id
                and _class(m.fmt) == _class(rec.fmt) and _reprint(m) == _reprint(rec)
                and not (m.language and rec.language and m.language != rec.language)]
        if mine:
            score += 1
            why.append("volumes of its line are there")
            if span and any((s := _span(m, head)) and (s[1] + 1 == span[0] or s[0] - 1 == span[1]) for m in mine):
                score += 2
                why.append("continues the issues of the line's neighbouring volume")
            elif span is None and _continues(mine, rec):
                score += 1
                why.append("its number and year continue the line")
    if span and not _reprint(rec) and "line" not in OFF and any(
            m.collected and not _reprint(m) and line_of(m.name).key != line.key and m.year and rec.year
            and abs(m.year - rec.year) > EARLY_SLACK and _overlaps(m, head, span) for m in members):
        score -= 2
        why.append("the run already has a paperback of these issues from other years")
        against.append(why[-1])
    if rec.volume and run.start is not None and abs(rec.volume - run.start) <= EARLY_SLACK:
        score += 1
        why.append(f"ComicInfo volume {rec.volume}")
    return score, why


def _overlaps(m: Rec, head: str, span: tuple[float, float]) -> bool:
    if not m.collected:
        return m.number is not None and span[0] <= m.number <= span[1]
    s = _span(m, head)
    return bool(s) and s[0] <= span[1] and span[0] <= s[1]


def _continues(line_volumes: list[Rec], rec: Rec) -> bool:
    """``rec`` continues the numbered volumes of its own line: its number is free or held by a copy (no title or
    the same, a year apart at most) and the years follow the numbers."""
    if rec.number is None or not rec.year:
        return False
    vols = [m for m in line_volumes if _class(m.fmt) == _class(rec.fmt) and m.number is not None and m.year]
    if not vols:
        return False
    for m in vols:
        if m.number == rec.number:
            a, b = _plain(m.title or "").strip(), _plain(rec.title or "").strip()
            if (a and b and a != b) or abs(m.year - rec.year) > EARLY_SLACK:
                return False
        elif (m.number < rec.number and m.year > rec.year + 2) or (m.number > rec.number and m.year < rec.year - 2):
            return False
    near = min(vols, key=lambda m: abs(m.number - rec.number))
    return abs(near.year - rec.year) <= abs(near.number - rec.number) + 2


def _other_book(series: list[SeriesView], rec: Rec, line: Line) -> bool:
    """The run already holds this volume number of this line as another book (both titles known and different)."""
    if rec.number is None:
        return False
    for m in (m for s in series for m in s.members):
        if m.collected and m.number == rec.number and _class(m.fmt) == _class(rec.fmt) and m.id != rec.id \
                and m.fan == rec.fan \
                and line_of(m.name).key == line.key and not (m.language and rec.language and m.language != rec.language):
            a, b = _plain(m.title or "").strip(), _plain(rec.title or "").strip()
            if a and b and a != b:
                return True
    return False


# ------------------------------------------------------------------------------------------- the decision


def decide(rec: Rec, series: list[SeriesView], *, catalogue: dict[int, dict] | None = None,
           off: frozenset[str] = frozenset()) -> Decision:
    """Where ``rec`` goes among the library's ``series``. ``off``: rules left out (``OFF``), for the benchmark."""
    global OFF
    before, OFF = OFF, frozenset(off)
    try:
        return _decide(rec, series, catalogue)
    finally:
        OFF = before


def _decide(rec: Rec, series: list[SeriesView], catalogue: dict[int, dict] | None) -> Decision:
    line = line_of(rec.name)
    if is_annual(rec.name):
        same = [s for s in series if series_key(s.name) == series_key(rec.name)
                and any(m.year == rec.year for m in s.members)]
        if len(same) == 1:
            return Decision("join", same[0].id, rec.year, "strong", ["an annual of that year"])
        return Decision("new", None, rec.year, "strong", ["every year of annuals is a series of its own"])
    runs = known_runs(line.head, series, catalogue, rec.publisher)
    if rec.cv_volume_id:
        linked = [s for s in series if s.cv_volume_id == rec.cv_volume_id
                  or any(m.cv_volume_id == rec.cv_volume_id for m in s.members)]
        if len(linked) == 1:
            return Decision("join", linked[0].id, linked[0].run, "strong", ["its ComicVine volume"],
                            exact=linked[0].exact)
        vol = (catalogue or {}).get(rec.cv_volume_id)
        if vol and not rec.collected and vol.get("start_year") and (vol.get("count_of_issues") or 0) >= MIN_RUN_ISSUES:
            # the volume names the run, also when a match renamed the file after a story
            if series_key(vol.get("name") or "") != line.head:
                line = line_of(vol["name"])
                runs = known_runs(line.head, series, catalogue, rec.publisher)
            return _to_run(rec, runs, int(vol["start_year"]), "strong", ["its ComicVine volume"], line, exact=True)
    if not rec.collected:
        return _issue(rec, runs, line)
    if (other := _translation(runs, rec)) is not None:
        return Decision("join", other.id, other.run, "strong", ["this volume in another language"])
    if (year := _range_year(rec, line.head)) is not None:
        return _to_run(rec, runs, year, "strong", [f"its collected list names the {year} run"], line, exact=True)
    span = _span(rec, line.head)
    begun = [r.start for r in runs if r.start is not None and (not rec.year or r.start <= rec.year + EARLY_SLACK)]
    latest = max(begun) if begun else None
    scored = []
    for run in runs:
        got = _score(rec, run, line.head, span, line, latest)
        if got is not None:
            scored.append((got[0], run, got[1]))
    scored.sort(key=lambda x: (-x[0], -(x[1].start or 0)))
    candidates = [(run.start, run.series[0].id if run.series else None, score) for score, run, _ in scored]
    if not scored:
        if not runs:
            return Decision("new", None, None, "weak", ["the first files of this title"])
        return Decision("abstain", None, None, "none", [NO_KNOWN_RUN],
                        [(r.start, r.series[0].id if r.series else None, None) for r in runs])
    best, run, why = scored[0]
    if rec.pending and len(scored) > 1:
        if (named := _same_name_join(rec, [r for _, r, _ in scored], candidates)) is not None:
            return named
        return Decision("abstain", None, None, "none", ["its collected list has not been read yet"], candidates)
    lead = best - scored[1][0] if len(scored) > 1 else 99
    if len(runs) == 1 and best >= 0 and "single" not in OFF and (run.start is None or not _reprint(rec) or best > 0):
        # one known run and nothing against it; a late reprint needs something for it (the title may have an
        # older run nobody listed)
        return _to_run(rec, runs, run.start, "weak", why + ["the only known run of the title"], line, run)
    # a run known from the catalogue alone (no file of it in the library) needs one more point: nothing there
    # can be compared with the edition's creators or line
    if best >= ENOUGH + (0 if run.series else UNSEEN) and lead >= LEAD:
        return _to_run(rec, runs, run.start, "strong" if best >= ENOUGH + 2 else "medium", why, line, run)
    if (named := _same_name_join(rec, [r for _, r, _ in scored], candidates)) is not None:
        return named
    return Decision("abstain", None, run.start if lead >= LEAD else None, "none",
                    ["not enough evidence for one run" if lead >= LEAD else "several runs fit about as well"],
                    candidates)


EDITION_LABELS = {"omnibus": "Omnibus", "tpb": "TPB", "story_arc": "Story Arc", "manga": "Vol."}


def volumes_label(fmt: str, numbers: list[float]) -> str:
    """"Omnibus v01–v04", "TPB v02, v05": the numbers as the file names write them."""
    nums = sorted({n for n in numbers})
    def v(n: float) -> str:
        return f"v{int(n):02d}" if float(n).is_integer() else f"v{n:g}"
    whole = all(float(n).is_integer() for n in nums)
    if len(nums) > 2 and whole and nums[-1] - nums[0] == len(nums) - 1:
        text = f"{v(nums[0])}–{v(nums[-1])}"
    else:
        text = ", ".join(v(n) for n in nums[:6]) + (", ..." if len(nums) > 6 else "")
    return f"{EDITION_LABELS.get(fmt, fmt)} {text}"


def _same_name_members(rec: Rec, series: list[SeriesView]) -> dict[int, list[Rec]]:
    if not rec.collected or not rec.file_line:
        return {}
    out: dict[int, list[Rec]] = {}
    for s in series:
        for m in s.members:
            if m.collected and m.fmt == rec.fmt and m.file_line == rec.file_line and m.number is not None \
                    and m.id != rec.id and not (m.language and rec.language and m.language != rec.language):
                out.setdefault(s.id, []).append(m)
    return out


def same_name_volumes(rec: Rec, series: list[SeriesView]) -> dict[int, list[float]]:
    """Per series id: the numbers of its numbered volumes named like the file ("Example Hero Omnibus v01"-"v04" for
    "Example Hero Omnibus v07"): the same format, the same line in the file name, another language never counts."""
    return {sid: [m.number for m in members] for sid, members in _same_name_members(rec, series).items()}


def _same_name_join(rec: Rec, runs: list[RunInfo], candidates: list[tuple]) -> Decision | None:
    """Where the matcher would ask: exactly one of the runs it could not rule out holds numbered volumes named like
    the file (the same format and line), and the file continues them (its number is free or a copy of the same book,
    the years follow the numbers: ``_continues``; a "v01" of 2014 never joins another "v01" of 2002): that series.
    Several (or none, or no continuation): None, the question stays."""
    found: dict[int, tuple[RunInfo, list[Rec]]] = {}
    for run in runs:
        for sid, members in _same_name_members(rec, run.series).items():
            found[sid] = (run, found.get(sid, (run, []))[1] + members)
    if len(found) != 1:
        return None
    (sid, (run, members)), = found.items()
    if not _continues(members, rec):
        return None
    return Decision("join", sid, run.start, "medium",
                    [f"it already holds {volumes_label(rec.fmt, [m.number for m in members])} of the same name"],
                    candidates,
                    exact=run.exact and run.start is not None)


def _to_run(rec: Rec, runs: list[RunInfo], year: int | None, strength: str, reasons: list[str], line: Line,
            run: RunInfo | None = None, exact: bool = False) -> Decision:
    """The series of the run that starts in ``year`` (``exact``: a list or ComicVine names that year): join it,
    start it, or ask when the library holds several."""
    if run is None and year is not None:
        run = _run_at(runs, year) if exact else next((r for r in runs if r.start == year), None)
        near = _near_runs(runs, year) if run is None and exact and "near" not in OFF else []
        if near:
            # a run a year off: joined only when the file itself fits it (its creators, its dates, its line, the
            # run's own issues), never because the years are close; otherwise the user is asked
            fits = [(r, why) for r, why in ((r, _fits(rec, r, line)) for r in near) if why is not None]
            asked = [(r.start, r.series[0].id if r.series else None, None) for r in near] + [(year, None, None)]
            if len(near) == 1 and fits and near[0].series:
                run = near[0]
                reasons = reasons + [f"the {run.start} run, a year from that, fits it"] + fits[0][1]
                strength, exact = "medium", False
            else:
                return Decision("abstain", None, None, "none", reasons + [NEAR_RUN], asked)
    candidates = [(r.start, r.series[0].id if r.series else None, None) for r in runs]
    if run is None or not run.series:
        if run is None and rec.collected and year is not None and rec.year and year > rec.year + EARLY_SLACK:
            return Decision("abstain", None, None, "none", reasons + ["but that run began after this edition"],
                            candidates)
        return Decision("new", None, year, strength, reasons + ["no series of that run yet"], candidates,
                        exact=exact)
    if rec.collected and strength != "strong" and _other_book(run.series, rec, line):
        return Decision("abstain", None, run.start, "none",
                        reasons + ["the run already holds another book with this volume number"], candidates)
    if len(run.series) > 1:
        return Decision("abstain", None, run.start, strength, reasons + ["several series of that run"], candidates)
    return Decision("join", run.series[0].id, year if exact and year is not None else run.start, strength, reasons,
                    candidates, exact=exact or (run.exact and run.start is not None))


def _fits(rec: Rec, run: RunInfo, line: Line) -> list[str] | None:
    """What says ``rec`` belongs to ``run`` beyond the run's year: the reasons, or None when there is not enough."""
    if not rec.collected:
        held = any(not m.collected and m.year and m.number is not None for m in run.members)
        if held and rec.year and _issue_gap(rec, run) is not None:
            return ["its number and year fit the issues held"]
        return None
    got = _score(rec, run, line.head, _span(rec, line.head), line, run.start)
    return got[1] if got is not None and got[0] >= ENOUGH else None


def _neighbours(rec: Rec, runs: list[RunInfo]) -> tuple[SeriesView, RunInfo, list[float]] | None:
    """The one series that holds the issues next to ``rec`` (#11 and #13 of 2014 for #12 of 2014), with their numbers.

    Asked before the runs' start years, because it needs none: a run kept as two series, or two relaunches whose years
    both fit, leave one series with the neighbouring numbers. A series counts when it holds an issue of the same year
    at most ``NEXT_TO`` numbers away, or two such issues of the year before or after. It is ruled out when it holds the
    file's own number from a year or two away (a short series relaunched the next year has the same few numbers; from
    decades away the series holds two runs, and the neighbours say so), or when the years would run against the numbers
    (#13 older than #12). Several series left: None, the runs decide."""
    n = rec.number
    if n is None or not rec.year or "neighbours" in OFF:
        return None
    found: dict[int, tuple[SeriesView, RunInfo, list[float]]] = {}
    for run in runs:
        for s in run.series:
            held = [m for m in s.members if not m.collected and m.year and m.number is not None and m.id != rec.id
                    and not (m.language and rec.language and m.language != rec.language)]
            same = [m for m in held if m.number == n]
            if same and all(0 < abs(m.year - rec.year) <= RELAUNCHED for m in same):
                continue
            near = [m for m in held if 0 < abs(m.number - n) <= NEXT_TO and abs(m.year - rec.year) <= 1]
            if any((m.year - rec.year) * (m.number - n) < 0 for m in near):
                continue
            if len({m.number for m in near}) >= 2 or any(m.year == rec.year for m in near):
                found.setdefault(s.id, (s, run, sorted({m.number for m in near})))
    return next(iter(found.values())) if len(found) == 1 else None


def _issue(rec: Rec, runs: list[RunInfo], line: Line) -> Decision:
    candidates = [(r.start, r.series[0].id if r.series else None, None) for r in runs]
    if (beside := _neighbours(rec, runs)) is not None:
        series, run, numbers = beside
        return Decision("join", series.id, run.start, "medium",
                        [f"the series holds its neighbouring issues ({', '.join(f'#{n:g}' for n in numbers[:4])})"],
                        candidates, exact=run.exact and run.start is not None)
    if not rec.year:
        if len(runs) == 1 and runs[0].series:
            return _to_run(rec, runs, runs[0].start, "weak", ["the only run of the title"], line, runs[0])
        return Decision("abstain" if runs else "new", None, None, "none", ["no year"], candidates)
    fits: list[tuple[float, RunInfo]] = []
    for run in runs:
        gap = _issue_gap(rec, run)
        if gap is not None:
            fits.append((gap, run))
    n = rec.number

    def issues(run: RunInfo) -> bool:
        return any(not m.collected for m in run.members)

    dated = sorted((f for f in fits if f[1].start is not None or issues(f[1])),
                   key=lambda f: (f[0], -(f[1].start or 0)))
    if not dated:
        undated = [run for _, run in fits]
        if len(undated) == 1 and not runs[1:]:
            return _to_run(rec, runs, None, "weak", ["the only series of the title"], line, undated[0])
        start = rec.year if n is None or n <= USUAL else None
        return Decision("new" if not undated else "abstain", None, start, "medium",
                        ["no known run of the title could have published it"], candidates)
    if len(dated) > 1 and dated[1][0] - dated[0][0] < 1:
        shared = [run for _, run in dated[:3] if rec.writers & _writers(run.members)]
        if len(shared) != 1 or "writers" in OFF:
            return Decision("abstain", None, None, "none", ["two runs could have published it"], candidates)
        return _to_run(rec, runs, shared[0].start, "medium", ["its writers are that run's"], line, shared[0])
    gap, run = dated[0]
    if gap > 1.5 and not any(not m.collected for m in run.members):
        # possible, but early or late for a run nobody holds an issue of: it may be a run nobody listed
        return Decision("abstain", None, run.start, "none", [f"its year is off the usual pace of the {run.start} run"],
                        candidates)
    why = f"its number and year fit the {run.start} run" if run.start else "its number and year fit the issues held"
    return _to_run(rec, runs, run.start, "medium", [why], line, run)


def _issue_gap(rec: Rec, run: RunInfo) -> float | None:
    """How far (in years) the single issue ``rec`` is from the usual pace of ``run``; None: the run could not have
    published that number in that year."""
    n = rec.number
    held = [m for m in run.members if not m.collected and m.year and m.number is not None and m.id != rec.id
            and not (m.language and rec.language and m.language != rec.language)]
    if run.start is not None and run.start > rec.year + EARLY_SLACK and not held:
        return None
    if n is None or "dates" in OFF:
        return abs(rec.year - run.start) if run.start is not None else None
    if held:
        # the run's own issues date it: one of the nearest numbers puts this one in its year
        near = sorted(held, key=lambda m: abs(m.number - n))[:3]
        if any(m.number == n for m in near) and all(abs(m.year - rec.year) > EARLY_SLACK for m in near
                                                    if m.number == n):
            return None  # the run holds this number from another year
        gaps = []
        for m in near:
            low, high = sorted((m.year + (n - m.number) / FASTEST, m.year + (n - m.number) / SLOWEST))
            if low - EARLY_SLACK - 0.5 <= rec.year <= high + EARLY_SLACK + 0.5:
                gaps.append(abs(rec.year - (m.year + (n - m.number) / USUAL)))
        if gaps:
            return min(gaps)
        if min(m.number for m in held) <= n <= max(m.number for m in held) \
                and min(m.year for m in held) - EARLY_SLACK <= rec.year <= max(m.year for m in held) + EARLY_SLACK:
            return 0.5  # inside the numbers and years the run holds (dates on files are rough)
        if run.start is not None and run.exact and _could_publish(run.start, n, rec.year) \
                and not (run.count and n > run.count + 1) and not any(m.number == n for m in held):
            return 1.0  # off its neighbours' dates, but the run could have published it
        return None
    if run.start is None:
        return 0.0  # a series of editions nobody dated: its run may be this issue's
    if run.count and n > run.count + 1 and "counts" not in OFF:
        return None
    if _could_publish(run.start, n, rec.year):
        return abs(rec.year - (run.start + (n - 1) / USUAL))
    return None


def check(rec: Rec, run: RunInfo) -> tuple[str | None, list[str]]:
    """Does ``rec`` fit ``run`` (the run of the series the user is about to file it into)? ("impossible", reasons)
    when it cannot be that run's, ("warning", reasons) when something speaks against it, else (None, [])."""
    line = line_of(rec.name)
    if not rec.collected:
        if not rec.year or run.start is None and not any(not m.collected for m in run.members):
            return None, []
        if _issue_gap(rec, run) is None:
            what = f"#{rec.number:g} of {rec.year}" if rec.number is not None else f"an issue of {rec.year}"
            return "impossible", [f"{what} cannot be an issue of the {run.start} run" if run.start
                                  else f"{what} does not fit the issues this series holds"]
        return None, []
    year = _range_year(rec, line.head)
    if year is not None and run.start is not None and abs(year - run.start) > EARLY_SLACK:
        return "impossible", [f"its collected list names the {year} run, this is the {run.start} run"]
    against: list[str] = []
    got = _score(rec, run, line.head, _span(rec, line.head), line, None, against)
    if got is None:
        return "impossible", [f"printed in {rec.year}: it cannot reprint issues of the {run.start} run"]
    if _other_book(run.series, rec, line):
        against.append("the run already holds another book with this volume number")
    return ("warning", against) if against else (None, [])


def _translation(runs: list[RunInfo], rec: Rec) -> SeriesView | None:
    """The series holding this volume in another language (same line, number and class; same title when both are
    known)."""
    if rec.number is None or not rec.language:
        return None
    hits = []
    for s in (s for r in runs for s in r.series):
        for m in s.members:
            if m.collected and m.number == rec.number and _class(m.fmt) == _class(rec.fmt) and m.language \
                    and m.language != rec.language and line_of(m.name).key == line_of(rec.name).key:
                a, b = _plain(m.title or "").strip(), _plain(rec.title or "").strip()
                if not (a and b and a != b):
                    hits.append(s)
                    break
    return hits[0] if len(hits) == 1 else None


def rec_from_comic(comic, name: str | None = None) -> Rec:
    """A ``Rec`` from a ``Comic`` row (or any object with its fields)."""
    try:
        creators = json.loads(getattr(comic, "creators_json", None) or "{}")
    except ValueError:
        creators = {}
    try:
        ranges = [r for r in json.loads(getattr(comic, "collected_json", None) or "[]") if isinstance(r, dict)]
    except ValueError:
        ranges = []
    writers = person_keys(creators.get("writer")) if isinstance(creators, dict) else frozenset()
    volume = getattr(comic, "volume", None)
    fmt = comic.format or "issue"
    fan = fan_made(comic)
    return Rec(id=comic.id, name=name or comic.series_name or "", fmt=fmt,
               number=getattr(comic, "number_value", None), year=None if fan else comic.year, title=getattr(comic, "title", None),
               language=getattr(comic, "language", None), writers=writers, ranges=tuple(ranges),
               cv_volume_id=getattr(comic, "cv_volume_id", None), volume=volume if volume and volume >= 1930 else None,
               publisher=getattr(comic, "publisher_name", None),
               pending=fmt in COLLECTED and getattr(comic, "collected_status", None) == "pending",
               guessed=getattr(comic, "collected_source", None) in GUESSED, fan=fan)
