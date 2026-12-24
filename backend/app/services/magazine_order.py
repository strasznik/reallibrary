"""The numbering of a magazine: which issue comes after which, which numbers are missing, which files are one issue.

A magazine counts its issues on for ever ("511, 512 ...") or starts again at 1 every year or every volume ("12/2023,
1/2024"). ``numbering`` tells which from the issues themselves: in a numbering that starts again a later year often has a
number that is not higher (about half of the pairs), in the other one it never has. Then an issue is known by its period
(``run_of``: its year or volume, None for one numbering) and its number, and the order, the gaps and the versions follow:

* a double issue ("7-8") covers both its numbers; a dated weekly ("2024-11-16") is its date;
* an issue with a date only stands by its date, one with neither and the specials come last;
* gaps (``missing``) only between two issues the library has, never across periods: nobody knows where a year ended;
* two files are versions of one issue (``version_key``) when the number (or the date) and the period are the same; a file
  without a number and a month is a version of nothing.

The numbers of comics, books and manga stay in ``api/common.series_order``, ``missing``, ``coverage`` and ``quality``.
Pure functions over the caller's rows: no database, no file."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable
from itertools import groupby

from .magazines import ISO_DAY
from .number_range import gaps

_NUMBER = re.compile(r"0*(\d{1,5})(?:-0*(\d{1,5}))?[a-z]?", re.I)
_LAST_WEEK = 53  # a higher number is no number within a year
_FALLING = 0.2  # the share of the pairs whose later number is not higher, from which the numbers start again
YEAR, VOLUME = "y", "v"


def numbers_of(number: str | None) -> tuple[int, int] | None:
    """The issue numbers a file covers, first and last: "7" -> (7, 7), "7-8" -> (7, 8), "12a" -> (12, 12); None for a
    date and for no number."""
    m = _NUMBER.fullmatch((number or "").strip())
    if m is None:
        return None
    first, last = int(m[1]), int(m[2] or m[1])
    return (first, last) if first <= last <= first + 3 else (first, first)


def _start_again(pairs: list[tuple[int, int]]) -> bool:
    """(period, number) of every issue: whether a later period often has a number that is not higher."""
    earlier: list[int] = []  # the numbers of the periods before, sorted
    compared = falling = 0
    for _, group in groupby(sorted(pairs), key=lambda p: p[0]):
        numbers = [n for _, n in group]
        compared += len(earlier) * len(numbers)
        falling += sum(len(earlier) - bisect_left(earlier, n) for n in numbers)
        earlier = sorted(earlier + numbers)
    return compared > 0 and falling >= _FALLING * compared


def numbering(issues: Iterable) -> str | None:
    """How a magazine numbers its issues: ``VOLUME`` or ``YEAR`` when they start again with each, None for one numbering.
    The volume decides when most numbered issues have one (it may begin in September). One number over 53 among many is a
    typing error, not another numbering. Issues numbered by their months ("5/2024" is number 5) start again too, also
    when too few of them are here to see it."""
    numbered = [(c, n[0]) for c in issues if not c.special and (n := numbers_of(c.number))]
    by_volume = [(c.volume, n) for c, n in numbered if _volume(c)]
    if len(by_volume) * 2 > len(numbered) and _start_again(by_volume):
        return VOLUME
    dated = [(c, n) for c, n in numbered if c.year]
    high = sum(n > _LAST_WEEK for _, n in dated)
    if high > len(dated) // 20:
        return None
    within = [(c.year, n) for c, n in dated if n <= _LAST_WEEK]
    months = [(c.year, c.month == n) for c, n in dated if c.month]
    by_month = len({y for y, _ in months}) > 1 and all(n <= 12 for _, n in within) \
        and sum(same for _, same in months) >= 0.8 * len(months)
    return YEAR if by_month or _start_again(within) else None


def _volume(c) -> int | None:
    return c.volume if c.volume and c.volume < 1900 else None


def run_of(c, by: str | None) -> tuple | None:
    """The period an issue's number belongs to (``by``: ``numbering``); None: the magazine has one numbering."""
    if by == VOLUME and _volume(c):
        return VOLUME, c.volume
    return (YEAR, c.year) if by else None


def _day(c) -> int:
    return int(c.number[8:]) if ISO_DAY.match(c.number or "") else 0


def order(issues: list) -> list:
    """Reading order of a magazine's files, the specials (by date) after the issues."""
    from .filename_parser import natural_key

    regular = [c for c in issues if not c.special]
    by = numbering(regular)
    began: dict[int, int] = {}  # the first year of a volume
    for c in regular:
        if by == VOLUME and _volume(c) and c.year:
            began[c.volume] = min(began.get(c.volume, 9999), c.year)
    # one numbering: an issue known by its date only stands after the last number of that date or an earlier one
    dates = sorted((c.year, c.month or 0, n[0]) for c in regular if c.year and (n := numbers_of(c.number)))
    highest: list[int] = []
    for _, _, n in dates:
        highest.append(max(n, highest[-1] if highest else 0))

    def key(c) -> tuple:
        name = natural_key(c.file_name), c.id
        date = c.month or 0, _day(c)
        n = numbers_of(c.number)
        if c.special:
            return 1, c.year or 9999, 0, 0, date, name
        if by == VOLUME and _volume(c):
            return 0, began.get(c.volume, 0 if not began else 9999), c.volume, n[0] if n else 9999, date, name
        if by or not dates and not n:
            return 0, c.year or 9999, 0, n[0] if n else c.month or 99, date, name
        if n:
            return 0, 0, 0, n[0], (0, 0), name
        before = bisect_right(dates, (c.year, c.month or 99, 0)) if c.year else len(dates)
        return 0, 0, 0, highest[before - 1] if before else 0, (1, *date), name

    return sorted(issues, key=key)


def book_of(c, by: str | None) -> tuple | None:
    """What an issue is whatever its language or file: its period and number (or date); None without a number."""
    number = numbers_of(c.number) or (c.number if ISO_DAY.match(c.number or "") else None)
    return (run_of(c, by), number) if number else None


def _owned(issues: list, by: str | None) -> dict[tuple | None, dict[int, list]]:
    """The files per number, per period. An issue without its year is left out where the numbers start again."""
    out: dict[tuple | None, dict[int, list]] = defaultdict(dict)
    for c in issues:
        run, numbers = run_of(c, by), numbers_of(c.number)
        if numbers and not c.special and run != (YEAR, None):
            for n in range(numbers[0], numbers[1] + 1):
                out[run].setdefault(n, []).append(c)
    return dict(sorted(out.items(), key=lambda kv: kv[0] or ()))


def label(run: tuple | None) -> str:
    """The period in front of a number: "2024 #3", "Vol. 12 #3"; nothing for one numbering."""
    return "" if run is None else f"Vol. {run[1]} " if run[0] == VOLUME else f"{run[1]} "


def missing(name: str, issues: list) -> list[dict]:
    """Placeholders (``missing.missing_numbers``) for the numbers between two issues the library has, per period."""
    from .missing import MAX_SINGLE

    out: list[dict] = []
    for run, own in _owned(issues, numbering(issues)).items():
        holes = gaps(own)
        count = sum(last - first + 1 for first, last in holes)
        year = run[1] if run and run[0] == YEAR else None
        volume = label(run) if run and run[0] == VOLUME else ""
        base = {"format": "issue", "run": str(run), "run_year": year}
        if count > MAX_SINGLE:
            first, last = holes[0][0], holes[-1][1]
            out.append(base | {"first": first, "last": last, "count": count, "number": None, "query": name,
                               "number_value": float(first), "label": f"{volume}#{first}–{last}", "source": "range"})
            continue
        for n in (n for first, last in holes for n in range(first, last + 1)):
            out.append(base | {"number": str(n), "number_value": float(n), "label": f"{volume}#{n}", "source": "gap",
                               "query": f"{name} {volume}#{n}" + (f" {year}" if year else "")})
    return out


def coverage_parts(issues: list) -> list[tuple[str, dict[int, list]]]:
    """(the period in front of a number, the files per number) for the coverage map (``coverage.series_coverage``)."""
    return [(label(run), own) for run, own in _owned(issues, numbering(issues)).items()]


def version_key(issues: list, proposed: dict | None = None) -> Callable:
    """The ``key`` of ``quality.mark_versions`` for one magazine: which issue a file is. ``proposed``: the Dump's
    proposals by comic id, whose number, year, title and format count."""
    from . import quality

    rows = {c.id: _Row(c, (proposed or {}).get(c.id)) for c in issues}
    by = numbering(rows.values())

    def key(c) -> tuple | None:
        row = rows[c.id]
        same = quality.version_key(c, number_value=0, title="", fmt=row.format, use_own=False)
        if same is None:
            return None
        if row.special:
            book = ("special", row.title.strip().casefold(), c.edition) if (row.title or "").strip() else None
        else:
            book = book_of(row, by) or ((row.year, row.month) if row.year and row.month else None)
        return (*same, book) if book else None

    return key


class _Row:
    """An issue as its Dump proposal says it, or as it is."""

    __slots__ = ("number", "year", "month", "volume", "special", "title", "format")

    def __init__(self, c, item=None) -> None:
        said = item or c
        self.number, self.year, self.title, self.format = said.number, said.year, said.title, said.format
        self.month, self.volume, self.special = c.month, c.volume, c.special
