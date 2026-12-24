"""Which numbering every single issue of a comic series belongs to.

A series may hold two runs of one name ("#5" of 1963 and "#5" of 2018 are two books), so an issue is known by its run and
its number. ``api.common.run_of`` tells the run from the issue alone: its ComicVine volume, else its ComicInfo volume.
That is right for issues that were all matched; when only some were, a matched "#23" stood after "#29" and was missing
between "#22" and "#24". Here the issues of the series tell it together (``numbering``):

* two runs are one numbering (``_continues``) when they do not hold the same numbers (a copy of the same year or in another
  language is no second number) and the years do not fall while the numbers grow from one to the other;
* a run that could continue several which are not one numbering joins the one of its years, and none when that is not clear;
* issues without a run of their own (no ComicVine volume, no year as their volume) that hold a number twice are of
  several runs: each joins the one run where its number is free and its year lies between its neighbours' (``_fits``).

A volume year that the user or a creative run locked (``fixed``) stays that issue's numbering: others may join it, two of
them never become one. Manga, numbered volumes and magazines never come here (``api.common.numbering``). Pure functions
over the caller's rows."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable

SLACK = 1  # a cover date may be a year off the neighbour's (the on-sale date, a scan dated by its release)
MAX_RUNS = 12  # a series of more runs (a "#1" of every year) keeps them all: every two would be compared
FALLING = 0.25  # the share of the steps from one run to another that may go back in time (a wrong year in a name)


def numbering(issues: Iterable, run_of: Callable, fixed: Callable) -> dict[int, object]:
    """id(issue) -> its run, for issues that share one place in the reading order (annuals are asked on their own)."""
    runs: dict[object, list] = defaultdict(list)
    locked = set()
    for c in issues:
        run = run_of(c)
        runs[run].append(c)
        if fixed(c):
            locked.add(run)
    if 1 < len(runs) <= MAX_RUNS:
        _join(runs, locked)
        _deal_out(runs)
    return {id(c): run for run, members in runs.items() for c in members}


def _join(runs: dict[object, list], locked: set) -> None:
    """Makes one run of every two that continue each other and nothing else instead."""

    def one(some: list) -> bool:
        return len(locked.intersection(some)) < 2 and all(
            _continues(runs[x], runs[y], copies=isinstance(x, tuple) or isinstance(y, tuple))
            for i, x in enumerate(some) for y in some[i + 1:])

    def partners(run) -> list:
        found = [o for o in runs if o != run and one([run, o])]
        if not one(found):
            found = [o for o in found if _years_within(runs[run], runs[o])]
        return found if one(found) else []

    def rank(run) -> tuple:  # the run that names the numbering: a locked year, a known run, the most issues
        return run in locked, _known(run), len(runs[run]), str(run)

    while pair := next(((run, o) for run in sorted(runs, key=rank) for o in partners(run) if run in partners(o)), None):
        small, large = sorted(pair, key=rank)
        runs[large] = runs[large] + runs.pop(small)


def _known(run) -> bool:
    """A ComicVine volume, or a volume that is a start year; "volume 2" and no volume name no run."""
    return not isinstance(run, tuple) or bool(run[1] and run[1] >= 1900)


def _numbered(issues: list) -> list:
    return sorted((c for c in issues if c.number_value is not None), key=lambda c: (c.number_value, c.year or 0))


def _continues(a: list, b: list, *, copies: bool) -> bool:
    """The two runs are one numbering. ``copies``: a few issues may be in both; not when each run has a ComicVine volume
    of its own, then one shared number tells them apart."""
    mine, theirs = _numbered(a), _numbered(b)
    if not mine or not theirs:
        return False
    held: dict[float, list] = defaultdict(list)
    for c in theirs:
        held[c.number_value].append(c)
    twice = 0
    for c in mine:
        same = [o for o in held.get(c.number_value, ()) if not _other_language(c, o)]
        if same and not copies or any(not (c.year and o.year and abs(c.year - o.year) <= SLACK) for o in same):
            return False
        twice += bool(same)
    smaller = min(len({c.number_value for c in mine}), len(held))
    if smaller > 1 and twice * 2 > smaller:
        return False  # two runs of one year, not a few issues held twice
    first = {id(c) for c in mine}
    dated = [c for c in _numbered(mine + theirs) if c.year and c.number_value >= 1]  # a #0 or #½ comes out at any time
    steps = [(x, y) for x, y in zip(dated, dated[1:]) if (id(x) in first) != (id(y) in first)]
    return sum(y.year < x.year - SLACK for x, y in steps) <= FALLING * len(steps)


def _years_within(run: list, other: list) -> bool:
    mine, theirs = [c.year for c in run if c.year], [c.year for c in other if c.year]
    return bool(mine and theirs) and min(theirs) - SLACK <= min(mine) and max(mine) <= max(theirs) + SLACK


def _deal_out(runs: dict[object, list]) -> None:
    for run in [r for r in runs if not _known(r)]:
        numbered = _numbered(runs[run])
        if not any(x.number_value == y.number_value and x.year and y.year and y.year > x.year + SLACK
                   for x, y in zip(numbered, numbered[1:])):
            continue
        held = {r: _numbered(members) for r, members in runs.items() if r != run and _known(r)}
        stay = []
        for c in runs[run]:
            fit = [r for r, theirs in held.items() if _fits(c, theirs)]
            (runs[fit[0]] if len(fit) == 1 else stay).append(c)
        runs[run] = stay


def _fits(c, held: list) -> bool:
    """The issue belongs among ``held``, a run's numbered issues in their order."""
    if c.number_value is None or not c.year:
        return False
    at = bisect_left(held, c.number_value, key=lambda o: o.number_value)
    same = held[at:bisect_right(held, c.number_value, key=lambda o: o.number_value)]
    if any(not _other_language(c, o) for o in same):
        return False
    before = next((o.year for o in reversed(held[:at]) if o.year), None)
    after = next((o.year for o in held[at:] if o.year), None)
    return _years_within([c], held) and (before is None or c.year >= before - SLACK) \
        and (after is None or c.year <= after + SLACK)


def _other_language(a, b) -> bool:
    a, b = getattr(a, "language", None), getattr(b, "language", None)
    return bool(a and b and a != b)
