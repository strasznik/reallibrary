"""Missing volumes and issues of a series, shown as grey placeholders between the real covers.

No ComicVine needed: the gaps come from the numbers the series already has. Volume 1 and volume 7 in the library
mean volumes 2-6 are missing. Each numbering is checked on its own: every format (TPB, omnibus, manga volume,
single issues), and single issues per run ("#3" of the 1963 run and "#3" of the 2018 run are different books;
``api.common.numbering``).
Only whole numbers from 1 (single issues next to collected volumes: from the end of what those volumes collect, or
from the first issue owned while a volume's list is not known) up to the highest one owned count (".1" specials, "0"
and annuals are no gaps). A numbered one-shot is an issue that is there; it opens no numbering of its own. When the
series is linked to a ComicVine volume, its issue count can add the volumes after the last one owned. A gap that
is too long for single placeholders (a 700-issue run with ten issues owned) becomes one placeholder with the range.
1.3: a gap of single issues that an owned collected edition reprints is no gap: a placeholder of source "collected"
says which edition holds it ("you have it in omnibus v02"). A magazine's gaps: services/magazine_order.py.
Database only.
"""

import json
from collections import defaultdict

from ..models import (COLLECTED_FORMATS, FMT_ANNUAL, FMT_MANGA, FMT_OMNIBUS, FMT_ONE_SHOT, FMT_TPB, VOLUME_FORMATS, Comic,
                      Series)
from .number_range import LAST_COUNTED, whole_numbers

MAX_SINGLE = 24  # more missing numbers than this in one numbering: one range placeholder instead
SINGLE = ("issue", "unknown", FMT_ONE_SHOT)
COUNTED_FORMATS = (*SINGLE, FMT_TPB, FMT_OMNIBUS, FMT_MANGA)


def _label(fmt: str, number: int) -> str:
    return f"Vol. {number}" if fmt in VOLUME_FORMATS else f"#{number}"


def _query(series: Series, fmt: str, number: int) -> str:
    if fmt == FMT_OMNIBUS:
        return f"{series.name} Omnibus Vol. {number}"
    if fmt in VOLUME_FORMATS:
        return f"{series.name} Vol. {number}"
    return f"{series.name} #{number}"


def missing_numbers(series: Series, comics: list[Comic], others=frozenset(), *, lookup=False) -> list[dict]:
    """Placeholders: {format, run, number, label, query, source} for one missing book, or {format, run, first, last,
    count, label, query, source: "range"} for a long gap. ``run`` matches the run key the series page gets per comic.
    Comic lookup uses exact intervals (never the summary spanning owned numbers) and the next number per run."""
    from ..api.common import numbering  # api.common imports services: import here

    if series.library is not None and series.library.kind == "magazine":
        from .magazine_order import missing

        return missing(series.name or "", comics)
    if series.library is not None and series.library.kind == "book":  # 0.56: a book cycle (services/book_cycles.py)
        from .book_cycles import is_cycle, placeholders

        books = [c for c in comics if c.book_id is None]
        return placeholders(series, books) if is_cycle(series, books) else []
    groups: dict[tuple[str, str], list[Comic]] = defaultdict(list)
    from .library import is_annual

    # 1.7: annuals have a numbering of their own, counted only in a series of annuals ("X Annual"), never one
    # numbered by its years ("Annual 1995" misses no "Annual 1994")
    annuals = is_annual(series.name)
    run_of = numbering(comics)
    for c in comics:
        fmt = "issue" if c.format in SINGLE else c.format
        if fmt == FMT_ANNUAL and annuals and c.number_value is not None and c.number_value < 1000:
            pass
        elif fmt not in COUNTED_FORMATS or c.number_value is None:
            continue
        groups[(fmt, str(run_of(c)))].append(c)
    out: list[dict] = []
    # issues or chapters next to collected volumes (a manga's volumes 1-22, then chapters from 97): the numbers
    # before the first issue owned are in the volumes, so the issue gaps start at the first one owned
    has_volumes = any(fmt in VOLUME_FORMATS for fmt, _ in groups)
    for (fmt, run), items in groups.items():
        owned = {n for c in items for n in whole_numbers(c) if n <= LAST_COUNTED}
        # one-shots fill places, the issues say how far the numbers go
        top = max((n for c in items if c.format != FMT_ONE_SHOT for n in whole_numbers(c) if n <= LAST_COUNTED),
                  default=None)
        if top is None:
            continue
        start = 1
        if has_volumes and fmt not in VOLUME_FORMATS:
            start = min(owned)
            if fmt == "issue" and sum(f == "issue" for f, _ in groups) == 1:
                start = _after_volumes(series, comics, items, start, others)
        source_of: dict[int, str] = {n: "gap" for n in range(start, top) if n not in owned}
        # ComicVine knows how many volumes the linked volume has: the ones after the last one owned
        linked = series.cv_volume_id and series.cv_issue_count and fmt in VOLUME_FORMATS \
            and all(c.cv_volume_id in (None, series.cv_volume_id) for c in items) \
            and any(c.cv_volume_id == series.cv_volume_id for c in items)
        if linked and series.cv_issue_count > top:
            source_of.update({n: "comicvine" for n in range(top + 1, series.cv_issue_count + 1)})
        year = min((c.year for c in items if c.year), default=None)
        base = {"format": fmt, "run": run, "run_year": year if fmt not in VOLUME_FORMATS else None}
        if lookup and top < LAST_COUNTED and top + 1 not in owned:
            source_of.setdefault(top + 1, "next")
        if fmt == "issue":
            # 1.3: an issue an owned collected edition reprints is not missing: one placeholder per edition and
            # stretch of numbers, "you have it in omnibus v02" (the edition's own ranges, its language rule)
            collected = _in_editions(series, comics, items, source_of, base, others)
            if not lookup:
                out += collected
        if lookup:
            for next_number in (True, False):
                numbers = sorted(n for n, source in source_of.items()
                                 if (source == "next") == next_number and n <= LAST_COUNTED)
                for first, last in _stretches(numbers):
                    out.append({"format": fmt, "year": base["run_year"] or series.run_start,
                                "first": first, "last": last, "next": next_number})
            continue
        numbers = sorted(source_of)
        if not numbers:
            continue
        if len(numbers) > MAX_SINGLE:
            first, last = numbers[0], numbers[-1]
            label = (f"Vol. {first}–{last}" if fmt in VOLUME_FORMATS else f"#{first}–{last}")
            out.append(base | {"first": first, "last": last, "count": len(numbers), "number": None,
                               "number_value": float(first), "label": label, "query": series.name, "source": "range"})
            continue
        for n in numbers:
            out.append(base | {"number": str(n), "number_value": float(n), "label": _label(fmt, n),
                               "query": _query(series, fmt, n), "source": source_of[n]})
    return out


def _after_volumes(series: Series, comics: list[Comic], items: list[Comic], first: int, others=frozenset()) -> int:
    """Where the issues are counted from next to collected volumes: ``first`` (the first one owned), or right after what
    the volumes collect before it when every one of them says what it collects ("#1-6" and issue 9: from 7)."""
    from .coverage import apart

    end = 0
    for volume in (c for c in comics if c.format in VOLUME_FORMATS and not c.missing):
        if all(apart(volume, c) for c in items):
            continue  # another language's
        numbers = _listed(series, volume, others)
        if not numbers:
            return first
        end = max(end, max((n for n in numbers if n < first), default=0))
    return end + 1 if end else first


def _listed(series: Series, edition: Comic, others=frozenset()) -> set[int]:
    """The issues of this series an edition's collected list names."""
    from .coverage import _belongs, _range_numbers

    try:
        ranges = json.loads(edition.collected_json or "[]")
    except ValueError:
        return set()
    return {int(n) for r in ranges if isinstance(r, dict) and r.get("start") is not None
            and _belongs(r.get("title"), series.name or "", others=others)
            for n in _range_numbers(r) if float(n).is_integer()}


def _in_editions(series: Series, comics: list[Comic], items: list[Comic], source_of: dict[int, str],
                 base: dict, others=frozenset()) -> list[dict]:
    """The gap numbers of a run of single issues that an owned collected edition reprints, taken out of
    ``source_of`` and returned as placeholders {source "collected", first, last, count, in_format, in_number,
    in_comic}. An edition in another language than the run's issues does not count (``coverage.apart``)."""
    from .coverage import apart

    if not source_of:
        return []
    out: list[dict] = []
    for edition in sorted((c for c in comics if c.format in COLLECTED_FORMATS and not c.missing),
                          key=lambda c: (c.number_value is None, c.number_value or 0, c.id)):
        if items and all(apart(edition, c) for c in items):
            continue
        numbers = sorted(n for n in _listed(series, edition, others) if n in source_of)
        for first, last in _stretches(numbers):
            for n in range(first, last + 1):
                source_of.pop(n, None)
            label = f"#{first}" if first == last else f"#{first}–{last}"
            out.append(base | {"first": first, "last": last, "count": last - first + 1, "number": str(first),
                               "number_value": float(first), "label": label, "query": series.name,
                               "source": "collected", "in_format": edition.format, "in_number": edition.number,
                               "in_comic": edition.id})
    return out


def _stretches(numbers: list[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for n in numbers:
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out
