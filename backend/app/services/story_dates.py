"""When the stories in a comic were FIRST published, and who wrote them.

The year of a collected edition is the edition's own: a book printed this year may hold issues forty years old. So it is
never taken for the date of the stories. What counts, the first that answers (``facts``):

1. what the user set for the comic (``StoryDate``, source "user");
2. a single issue: its own date; one without a date that stands between dated issues of its run is dated by them;
3. a collected edition: the issues its contents list, looked up among the dated single issues of that title and run in the
   library (``_Runs``);
4. what the AI answered when an administrator asked it (services/story_dates_ai.py);
5. an estimate, called one wherever it is shown: the start of the run, how fast issues come out and the dated ones around
   leave little room (``_Run.estimate``);
6. nothing: the comic has no date, and whoever shows it says so.

Nothing here is stored but 1 and 4, so a new issue, a corrected list or another title counts at once. Database only, a
few queries whatever the number of comics.

A list is often read from a page by a machine, so each entry is checked before it is believed: its title must be one the
library knows, and a date must fit what else is known. The year in "Example Hero (1998) #82-94" is the year the series
began, not that of #82: it says which run is meant, that nothing in it is older, and when its first few issues came out.
An edition holds nothing that came out after it, and that is all its own year is used for. A title without a year that
fits several runs needs the same writers."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import COLLECTED_FORMATS, Comic, Library, Series, StoryDate, utcnow
from . import creative_runs, number_range
from . import series_match as M
from .fan_made import fan_made
from .filename_parser import series_key
from .run_match import EXACT_SOURCES

USER, ISSUE, NEIGHBOURS, CONTENTS, AI, ESTIMATE = "user", "issue", "neighbours", "contents", "ai", "estimate"
SINGLES = ("issue", "one_shot", "annual", "unknown")
FIRST_YEAR = 1900
LOW = 6  # up to this number an issue came out in the year its series began
NEAR = 6  # numbers from a dated issue that a monthly count still reaches
BETWEEN = 24  # numbers between two dated issues that may be filled in
MOST_ISSUES = 300  # in one entry of a list; more is a misread number
APART = 24  # months: entries of a list further apart are different stories
SHARE = 0.4  # of the listed issues the dated part must hold
SURE = 24  # months an estimate may be off
STRAY = 0.25  # of a group's issues: an entry with no more, well before the rest, does not date the book
AWAY = 6  # months "well before" is

Date = tuple[int, int | None]  # year, month

COLUMNS = (Comic.id, Comic.library_id, Comic.series_id, Comic.series_name, Comic.edition_line, Comic.title, Comic.number,
           Comic.number_value, Comic.number_last, Comic.number_kind, Comic.volume, Comic.year, Comic.month, Comic.format,
           Comic.language, Comic.creators_json, Comic.collected_json, Comic.cv_volume_id, Comic.publisher_name,
           Comic.file_name, Comic.original_name, Comic.cover_page, Comic.file_mtime, Comic.cover_source, Comic.added_at)
_CHUNK = 900  # SQLite's variable limit
_NOTE = re.compile(r"\s*\[\d+\]$")  # a source's own number after a name: "Ann Writer [12345]"
_LEAD = re.compile(r"^\W*(?:materials?\s+from|stories\s+from|collects|collecting|plus|and|also)\s+", re.IGNORECASE)


class Facts(NamedTuple):
    first: Date | None = None
    last: Date | None = None
    source: str | None = None
    writers: tuple[str, ...] = ()
    at: float = 0.0  # months, to sort by: a missing month is worked out from the issues around it
    issues: frozenset = frozenset()  # (run, number) of the issues it holds, as far as they are known
    since: int | None = None  # the earliest year its contents allow
    whole: bool = False  # ``issues`` is all it holds: nothing in its list was left unread


class _Dated(NamedTuple):
    first: Date
    at: float
    last: Date | None
    until: float
    about: bool = False  # an estimate


def _months(date: Date) -> float:
    return date[0] * 12 + (date[1] or 1) - 1


def _year(at: float) -> int:
    return int(at // 12)


def writers_of(creators_json: str | None) -> tuple[str, ...]:
    try:
        creators = json.loads(creators_json or "{}")
    except ValueError:
        return ()
    names = (creators.get("writer") or creators.get("author") or []) if isinstance(creators, dict) else []
    return tuple(dict.fromkeys(w for n in names if isinstance(n, str) and (w := _NOTE.sub("", n.strip())))) \
        if isinstance(names, list) else ()


def edition_year(row) -> int | None:
    """The year the file's book was printed (a fan's collection was not)."""
    return row.year if row.year and row.year >= FIRST_YEAR and not fan_made(row) else None


def rows(db: Session, ids: Iterable[int]) -> list:
    ids, out = sorted(ids), []
    for n in range(0, len(ids), _CHUNK):
        out += db.execute(select(*COLUMNS).where(Comic.id.in_(ids[n:n + _CHUNK]))).all()
    return out


# --- the dated issues of the library --------------------------------------------------------------------------------

class _Run:
    """The issues of one run (title and numbering) the library has dates for."""

    def __init__(self, head: str, series_id: int, start: int | None, issues: list, step: int = 1):
        self.step = step  # months from one number to the next
        self.dates: dict[float, Date] = {}
        self.writers: dict[float, tuple[str, ...]] = {}
        doubtful = set()
        for c in issues:
            for n in number_range.values(c):
                self.writers.setdefault(n, writers_of(c.creators_json))
                if not c.year or c.year < FIRST_YEAR:
                    continue
                known = self.dates.get(n)
                if known and abs(known[0] - c.year) > 1:
                    doubtful.add(n)  # two issues of this number, years apart: two runs in one series
                elif not known or (c.year, c.month or 13) < (known[0], known[1] or 13):
                    self.dates[n] = (c.year, c.month)
        for n in doubtful:
            del self.dates[n]
        self.start = start or next((self.dates[n][0] for n in (1.0, 0.0) if n in self.dates), None)
        self.key = (head, self.start if self.start else -series_id)
        self.numbers = sorted(self.dates)
        self.at = self._places()

    def _places(self) -> dict[float, float]:
        """Each dated number in months. A file often names the year alone: those issues stand between the ones of their
        year whose month is known, else spread over the year."""
        years: dict[int, list[float]] = defaultdict(list)
        for n in self.numbers:
            years[self.dates[n][0]].append(n)
        out: dict[float, float] = {}
        for year, numbers in years.items():
            sure = [(i, float(self.dates[n][1] - 1)) for i, n in enumerate(numbers) if self.dates[n][1]]
            for i, n in enumerate(numbers):
                before = next((s for s in reversed(sure) if s[0] <= i), None)
                after = next((s for s in sure if s[0] >= i), None)
                if before and after:
                    width = after[0] - before[0]
                    month = before[1] + ((after[1] - before[1]) * (i - before[0]) / width if width else 0)
                elif before:
                    month = min(11.9, before[1] + i - before[0])
                elif after:
                    month = max(0.0, after[1] - (after[0] - i))
                else:
                    month = 12 * i / len(numbers)
                out[n] = year * 12 + month
        return out

    def when(self, n: float) -> tuple[Date, float] | None:
        """When number ``n`` came out: its own date, else the year the issues around it leave."""
        if n in self.dates:
            return self.dates[n], self.at[n]
        i = bisect_left(self.numbers, n)
        below = self.numbers[i - 1] if i else None
        above = self.numbers[i] if i < len(self.numbers) else None
        at = None
        if below is not None and above is not None and above - below <= BETWEEN \
                and 0 <= self.at[above] - self.at[below] <= 2 * BETWEEN * self.step:
            at = self.at[below] + (self.at[above] - self.at[below]) * (n - below) / (above - below)
        else:
            near = min((k for k in (below, above) if k is not None and abs(k - n) <= NEAR), key=lambda k: abs(k - n),
                       default=None)
            if near is not None:
                at = self.at[near] + (n - near) * self.step
                if self.start:
                    at = max(at, self.start * 12)
        if at is None and self.start and 0 <= n <= LOW and self.step == 1:
            at = self.start * 12 + max(0, n - 1)
        return ((_year(at), None), at) if at is not None else None

    def span(self, numbers: list[float]) -> _Dated | None:
        first = self.when(min(numbers))
        if first is None:
            return None
        last = self.when(max(numbers))
        if last is None or last[1] < first[1]:
            return _Dated(*first, None, first[1])
        return _Dated(*first, last[0], last[1])

    def estimate(self, numbers: list[float], limit: int | None) -> _Dated | None:
        """When ``numbers`` came out by what is known around them, and only when that leaves ``SURE`` months: not before
        the run's fastest count from its start and the dated issue before them, not after the one that follows, the
        slowest count and ``limit``, the year an edition holding them was printed. Of a book printed decades later that
        leaves decades: no estimate."""
        first = self._about(min(numbers), limit)
        if first is None:
            return None
        last = self._about(max(numbers), limit)
        date = (_year(first), None)
        return _Dated(date, first, (_year(last), None) if last else None, last or first, True)

    def _about(self, n: float, limit: int | None) -> float | None:
        if not self.start or self.step != 1:
            return None
        i = bisect_left(self.numbers, n)
        begun = self.start * 12
        # two a month to four a year
        low, high, guess = begun + max(0.0, n - 1) / 2, begun + 36 + 3 * n, begun + 6 + n - 1
        if i:
            at, away = self.at[self.numbers[i - 1]], n - self.numbers[i - 1]
            low, high, guess = max(low, at + away / 2), min(high, at + 3 * away), at + away
        if i < len(self.numbers):
            at, away = self.at[self.numbers[i]], self.numbers[i] - n
            low, high = max(low, at - 3 * away), min(high, at - away / 2)
        if limit:
            high = min(high, limit * 12 + 11.5)
        return min(max(guess, low), high) if 0 <= high - low <= SURE else None

    def by(self, numbers: Iterable[float]) -> Counter:
        return Counter(name for n in numbers for name in self.writers.get(n, ()))


class _Runs:
    """The runs of some titles and series: {title: runs}, {series: runs}, and where each single issue stands."""

    def __init__(self, db: Session, libraries: list[int], heads: set[str], series_ids: set[int]):
        self.by_head: dict[str, list[_Run]] = defaultdict(list)
        self.by_series: dict[int, list[_Run]] = defaultdict(list)
        self.of_issue: dict[int, _Run] = {}
        self.series: dict[int, object] = {}
        wanted = {}
        for s in db.execute(select(Series.id, Series.name, Series.year, Series.run_start, Series.run_source,
                                   Series.creative_json).where(Series.library_id.in_(libraries))):
            head = M.line_of(s.name or "").head
            if head in heads or s.id in series_ids:
                self.series[s.id], wanted[s.id] = s, head
        issues: dict[int, list] = defaultdict(list)
        ids = sorted(wanted)
        for n in range(0, len(ids), _CHUNK):
            for c in db.execute(select(
                    Comic.id, Comic.series_id, Comic.number_value, Comic.number_last, Comic.year, Comic.month, Comic.volume,
                    Comic.cv_volume_id, Comic.format, Comic.creators_json).where(
                    Comic.series_id.in_(ids[n:n + _CHUNK]), Comic.format.in_(SINGLES), Comic.number_value.is_not(None),
                    Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None))):
                issues[c.series_id].append(c)
        for series_id, head in wanted.items():
            self._add(self.series[series_id], head, issues.get(series_id, []))

    def _add(self, series, head: str, issues: list) -> None:
        volumes = creative_runs.volumes_of(series)
        own = M.is_annual(series.name)
        parts: dict[tuple, list] = defaultdict(list)
        for c in issues:
            volume = creative_runs.volume_for(volumes, c.year, creative_runs.volume_year(c.volume)) if volumes \
                else c.cv_volume_id
            parts[c.format == "annual" and not own, volume].append(c)
        for annual in (False, True):
            named = [k for k in parts if k[0] is annual and k[1] is not None]
            if (annual, None) in parts and len(named) == 1:  # ComicVine knows a part of the run
                parts[named[0]] += parts.pop((annual, None))
        regular = sum(not annual for annual, _ in parts)
        if not regular:
            parts[False, None] = []  # editions only: the run is known, no date of it is
        for (annual, volume), held in parts.items():
            start = volume if volumes else series.run_start if annual or regular <= 1 else None
            if not held and series.run_source not in EXACT_SOURCES:
                start = None
            title = head + "annual" if annual else head
            run = _Run(title, series.id, start, held, 12 if annual or own else 1)
            self.by_head[title].append(run)
            if not annual:
                self.by_series[series.id].append(run)
            self.of_issue.update((c.id, run) for c in held)

    def started(self, series_id: int | None) -> int | None:
        """The start year of the one run a series is, when a list, ComicVine or the user says so."""
        s = self.series.get(series_id)
        return s.run_start if s is not None and s.run_source in EXACT_SOURCES and not s.creative_json else None


# --- what a collected edition lists ---------------------------------------------------------------------------------

class _Entry(NamedTuple):
    heads: tuple[str, ...]  # the title as it may be meant, the likeliest first; (): the book's own
    title: str
    year: int | None  # the run's start year
    numbers: list[float]


def _entries(row) -> list[_Entry]:
    try:
        ranges = json.loads(row.collected_json or "[]")
    except ValueError:
        return []
    out = []
    latest = (edition_year(row) or utcnow().year) + 1
    for r in ranges if isinstance(ranges, list) else ():
        if not isinstance(r, dict) or not (numbers := M._numbers(r)) or len(numbers) > MOST_ISSUES:
            continue
        title = _LEAD.sub("", r.get("title") if isinstance(r.get("title"), str) else "").strip()
        # "but : EXAMPLE HERO": a scrap of the sentence before the title
        texts = dict.fromkeys(x.strip() for x in (title, title.rsplit(":", 1)[-1]) if x.strip())
        year = r.get("year")
        out.append(_Entry(tuple(dict.fromkeys(h for x in texts if (h := M.line_of(x).head))), title,
                          year if isinstance(year, int) and FIRST_YEAR <= year <= latest else None, numbers))
    return out


def _listed(row) -> int:
    """How many entries its list has, those ``_entries`` cannot use too."""
    try:
        found = json.loads(row.collected_json or "[]")
    except ValueError:
        return 0
    return len(found) if isinstance(found, list) else 0


def _fits(start: int, n: float, year: int) -> bool:
    """Issue ``n`` of a series begun in ``start`` can have come out in ``year`` (from two a month to four a year)."""
    if n >= FIRST_YEAR:  # an annual numbered by its year
        return abs(n - year) <= 1
    return start - 1 + max(0, n - 1) / 24 <= year <= start + 2 + n / 4


def _same_people(names: Iterable[str], others: Iterable[str]) -> bool | None:
    a, b = M.person_keys(names), M.person_keys(others)
    return bool(a & b) if a and b else None


def _look_up(row, entry: _Entry, own_head: str, runs: _Runs) -> tuple[tuple | None, _Dated | None]:
    """(the run an entry of the list means, when its issues came out), each None when it cannot be told."""
    head = next((h for h in entry.heads if h in runs.by_head), None) if entry.heads else own_head
    own = head == own_head
    if head is None:
        # a title the library does not have, but with a year and spelled like one
        if not entry.year or not M._CLEAN_LABEL.match(entry.title):
            return None, None
        return None, _began(entry) or _Run("", 0, entry.year, []).estimate(entry.numbers, edition_year(row))
    low, limit = min(entry.numbers), edition_year(row)
    year = entry.year or (runs.started(row.series_id) if own else None)
    known = runs.by_head.get(head, [])

    def dated(run: _Run) -> _Dated | None:
        found = run.span(entry.numbers)
        return found if found and not (limit and found.first[0] > limit) else None

    if year:
        meant = [r for r in known if r.start == year] or [r for r in known if r.start is None or abs(r.start - year) == 1]
        found = [(r, d) for r in meant if (d := dated(r)) and _fits(year, low, d.first[0])]
        if found:
            run, when = max(found, key=lambda f: sum(n in f[0].dates for n in entry.numbers))
            return run.key, when
        run = next((r for r in known if r.start == year), None) or _Run(head, 0, year, [])
        return (head, year), _began(entry._replace(year=year)) or run.estimate(entry.numbers, limit)
    mine = [(r, d) for r in runs.by_series.get(row.series_id, []) if (d := dated(r))] if own else []
    found = mine or [(r, d) for r in known if (d := dated(r))]
    writers = writers_of(row.creators_json)
    if not mine:
        found = [(r, d) for r, d in found if _same_people(writers, r.by(entry.numbers)) is not False]
    # other runs of the title that may hold these numbers for all the library knows
    rivals = not mine and any(all(r is not f for f, _ in found) and not (r.start and limit and r.start > limit) for r in known)
    if len(found) > 1 or (found and rivals):
        found = [(r, d) for r, d in found if _same_people(writers, r.by(entry.numbers))]
    return (found[0][0].key, found[0][1]) if len(found) == 1 else (None, None)


def _began(entry: _Entry) -> _Dated | None:
    low = min(entry.numbers)
    if not entry.year or not 0 <= low <= LOW:
        return None
    at = entry.year * 12 + max(0.0, low - 1)
    return _Dated((entry.year, None), at, None, at)


def _edition(row, own_head: str, runs: _Runs) -> Facts:
    """A collected edition by its contents: the dates of the largest group of its issues that came out together (a
    first appearance reprinted at the back does not make the book as old as that)."""
    writers, issues, whole = writers_of(row.creators_json), set(), True
    found: list[tuple[_Dated, int]] = []
    names: Counter = Counter()
    entries = _entries(row)
    for entry in entries:
        key, dated = _look_up(row, entry, own_head, runs)
        if key is None:
            whole = False
        else:
            issues.update((key, n) for n in entry.numbers)
            if not writers:
                for run in runs.by_head.get(key[0], []):
                    if run.key == key:
                        names.update(run.by(entry.numbers))
        if dated is not None:
            found.append((dated, len(entry.numbers)))
    if names:
        most = names.most_common(1)[0][1]
        writers = tuple(name for name, n in names.most_common(2) if n * 2 > most)
    since = min((e.year for e in entries if e.year), default=None)
    out = Facts(writers=writers, issues=frozenset(issues), since=since,
                whole=whole and len(entries) == _listed(row))
    groups: list[list[tuple[_Dated, int]]] = []
    for d in sorted(found, key=lambda f: f[0].at):
        if groups and d[0].at - max(x.until for x, _ in groups[-1]) <= APART:
            groups[-1].append(d)
        else:
            groups.append([d])
    if not groups:
        return out
    best = max(groups, key=lambda g: sum(n for _, n in g))
    if sum(n for _, n in best) < SHARE * sum(len(e.numbers) for e in entries):
        return out
    size = sum(n for _, n in best)
    while len(best) > 1 and best[0][1] <= STRAY * size and best[1][0].at - best[0][0].until > AWAY:
        best = best[1:]  # "#1, #21-30": a misread number or a reprint, not where the book begins
    first, last = min(best, key=lambda f: f[0].at)[0], max(best, key=lambda f: f[0].until)[0]
    return out._replace(first=first.first, last=last.last, source=ESTIMATE if first.about else CONTENTS, at=first.at)


def _single(row, runs: _Runs) -> Facts:
    run = runs.of_issue.get(row.id)
    n = row.number_value
    out = Facts(writers=writers_of(row.creators_json),
                issues=frozenset((run.key, n) for n in number_range.values(row)) if run else frozenset(), whole=True)
    if row.year and row.year >= FIRST_YEAR:
        date = (row.year, row.month)
        at = run.at[n] if run and run.dates.get(n) == date else _months(date)
        return out._replace(first=date, last=date, source=ISSUE, at=at)
    if run and (when := run.when(n)) and n not in run.dates:
        return out._replace(first=when[0], last=when[0], source=NEIGHBOURS, at=when[1])
    return out


def _told(out: Facts, row: StoryDate, source: str) -> Facts:
    if row.year is None:
        return out
    first = (row.year, row.month)
    return out._replace(first=first, last=(row.year_to, row.month_to) if row.year_to else first, source=source,
                        at=_months(first))


def _believed(out: Facts, comic) -> Facts:
    """An answer of the AI whose first date is not that of what the book is mostly about: its main run of numbers came out
    over more years than the slowest count takes, or did not reach them yet. The answer counted a reprint at the back, or is
    wrong. The last date is kept and the first worked out from it, one issue a month. A book that begins with the first
    issues of a run is left alone: those have their date, and the run may have paused."""
    entries = _entries(comic)
    if not entries or not out.first or not out.last:
        return out
    main = max(entries, key=lambda e: len(e.numbers))
    if len(main.numbers) < (1 - STRAY) * sum(len(e.numbers) for e in entries):
        return out
    # a later issue of the same title counts: the last date may be its own
    low, high = min(main.numbers), max(n for e in entries if e.heads == main.heads for n in e.numbers)
    first, last = _months(out.first), _months(out.last)
    at = last - (high - low)
    if low <= LOW or high >= FIRST_YEAR or at <= first:
        return out
    early = main.year is not None and not _fits(main.year, low, out.first[0]) and _fits(main.year, low, _year(at))
    if not early and last - first <= 3 * (high - low) + APART:
        return out
    return out._replace(first=(_year(at), None), at=at)


def facts(db: Session, comics: list, libraries: list[int]) -> tuple[dict[int, Facts], dict[int, dict[str, StoryDate]]]:
    """({comic: what is known of its stories}, {comic: the stored rows by source}) of ``rows``; ``libraries``: where the
    dated issues are looked for."""
    stored: dict[int, dict[str, StoryDate]] = defaultdict(dict)
    ids = [c.id for c in comics]
    for n in range(0, len(ids), _CHUNK):
        for s in db.scalars(select(StoryDate).where(StoryDate.comic_id.in_(ids[n:n + _CHUNK]))):
            stored[s.comic_id][s.source] = s
    heads = {h for c in comics if c.format in COLLECTED_FORMATS for e in _entries(c) for h in e.heads}
    heads |= {h.removesuffix("annual") for h in heads}  # annuals are often filed in the series they belong to
    series_ids = {c.series_id for c in comics if c.series_id}
    names = {c.series_id: M.line_of(c.series_name or "").head for c in comics}
    runs = _Runs(db, libraries, heads | set(names.values()), series_ids)
    names.update((sid, M.line_of(s.name or "").head) for sid, s in runs.series.items())
    out = {}
    for c in comics:
        if c.format in SINGLES:
            got = _single(c, runs)
        else:
            got = _edition(c, names.get(c.series_id) or series_key(c.series_name or ""), runs)
        by = stored.get(c.id, {})
        if AI in by:
            if got.source in (None, ESTIMATE):
                got = _believed(_told(got, by[AI], AI), c)
            if not got.writers and by[AI].writer:
                got = got._replace(writers=(by[AI].writer,))
        if USER in by:
            got = _told(got, by[USER], USER)
            if by[USER].writer:
                got = got._replace(writers=(by[USER].writer,))
        out[c.id] = got
    return out, dict(stored)


def libraries_of(db: Session, kind: str) -> list[int]:
    return list(db.scalars(select(Library.id).where(Library.is_dump.is_(False), Library.kind == kind,
                                                    Library.enabled.is_(True))))


# --- what the AI may be asked ---------------------------------------------------------------------------------------

def labels(row) -> list[str]:
    """The issues an edition collects, as its list words them."""
    try:
        found = json.loads(row.collected_json or "[]")
    except ValueError:
        return []
    return [r["label"] for r in found if isinstance(r, dict) and isinstance(r.get("label"), str) and r["label"].strip()] \
        if isinstance(found, list) else []


def mark(row) -> str:
    """What the AI is told about a comic, as one word: an answer to another one is out of date."""
    told = [row.series_name, row.edition_line, row.title, row.number, row.format, edition_year(row), labels(row)]
    return hashlib.sha1(json.dumps(told, ensure_ascii=False).encode()).hexdigest()


def askable(comics: Iterable[tuple[object, Facts]], stored: dict[int, dict[str, StoryDate]]) -> list[int]:
    """The comics without a date, or with an estimate alone, the AI was not asked about yet, or was before their title or
    contents changed."""
    out = []
    for row, facts in comics:
        answer = stored.get(row.id, {}).get(AI)
        if facts.source in (None, AI, ESTIMATE) and (answer is None or answer.mark != mark(row)):
            out.append(row.id)
    return out
