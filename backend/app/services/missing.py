"""Missing volumes and issues of a series, shown as grey placeholders between the real covers.

No ComicVine needed: the gaps come from the numbers the series already has. Volume 1 and volume 7 in the library
mean volumes 2-6 are missing. Each numbering is checked on its own: every format (TPB, omnibus, manga volume,
single issues), and single issues per run ("#3" of the 1963 run and "#3" of the 2018 run are different books).
Only whole numbers from 1 (single issues next to collected volumes: from the first issue owned) up to the highest one owned count (".1" specials, "0" and annuals are no gaps). When the
series is linked to a ComicVine volume, its issue count can add the volumes after the last one owned. A gap that
is too long for single placeholders (a 700-issue run with ten issues owned) becomes one placeholder with the range.
1.3: a gap of single issues that an owned collected edition reprints is no gap: a placeholder of source "collected"
says which edition holds it ("you have it in omnibus v02"). Database only.
"""

import json
from collections import defaultdict

from ..models import COLLECTED_FORMATS, FMT_ANNUAL, FMT_MANGA, FMT_OMNIBUS, FMT_TPB, VOLUME_FORMATS, Comic, Series

MAX_SINGLE = 24  # more missing numbers than this in one numbering: one range placeholder instead
COUNTED_FORMATS = ("issue", "unknown", FMT_TPB, FMT_OMNIBUS, FMT_MANGA)


def _label(fmt: str, number: int) -> str:
    return f"Vol. {number}" if fmt in VOLUME_FORMATS else f"#{number}"


def _query(series: Series, fmt: str, number: int) -> str:
    if fmt == FMT_OMNIBUS:
        return f"{series.name} Omnibus Vol. {number}"
    if fmt in VOLUME_FORMATS:
        return f"{series.name} Vol. {number}"
    return f"{series.name} #{number}"


def missing_numbers(series: Series, comics: list[Comic]) -> list[dict]:
    """Placeholders: {format, run, number, label, query, source} for one missing book, or {format, run, first, last,
    count, label, query, source: "range"} for a long gap. ``run`` matches the run key the series page gets per comic."""
    from ..api.common import run_of  # api.common imports services: import here

    if series.library is not None and series.library.kind == "book":  # 0.56: a book cycle (services/book_cycles.py)
        from .book_cycles import is_cycle, placeholders

        books = [c for c in comics if c.book_id is None]
        return placeholders(series, books) if is_cycle(series, books) else []
    groups: dict[tuple[str, str], list[Comic]] = defaultdict(list)
    magazine = series.library is not None and series.library.kind == "magazine"
    from .library import is_annual

    # 1.7: annuals have a numbering of their own, counted only in a series of annuals ("X Annual"), never one
    # numbered by its years ("Annual 1995" misses no "Annual 1994")
    annuals = is_annual(series.name)
    for c in comics:
        fmt = "issue" if c.format == "unknown" or (magazine and c.format == "book") else c.format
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
        owned = {int(c.number_value) for c in items if c.number_value >= 1 and float(c.number_value).is_integer()}
        if not owned:
            continue
        top = max(owned)
        start = min(owned) if has_volumes and fmt not in VOLUME_FORMATS else 1
        if magazine:
            from .magazines import missing_start

            start = missing_start(series, owned)  # from the first issue owned
        source_of: dict[int, str] = {n: "gap" for n in range(start, top) if n not in owned}
        # ComicVine knows how many volumes the linked volume has: the ones after the last one owned
        linked = series.cv_volume_id and series.cv_issue_count and fmt in VOLUME_FORMATS \
            and all(c.cv_volume_id in (None, series.cv_volume_id) for c in items) \
            and any(c.cv_volume_id == series.cv_volume_id for c in items)
        if linked and series.cv_issue_count > top:
            source_of.update({n: "comicvine" for n in range(top + 1, series.cv_issue_count + 1)})
        year = min((c.year for c in items if c.year), default=None)
        # a magazine's missing issue has no year of its own ("(2023)" beside 2024 issues)
        base = {"format": fmt, "run": run, "run_year": year if fmt not in VOLUME_FORMATS and not magazine else None}
        if fmt == "issue" and not magazine:
            # 1.3: an issue an owned collected edition reprints is not missing: one placeholder per edition and
            # stretch of numbers, "you have it in omnibus v02" (the edition's own ranges, its language rule)
            out += _in_editions(series, comics, items, source_of, base)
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


def _in_editions(series: Series, comics: list[Comic], items: list[Comic], source_of: dict[int, str],
                 base: dict) -> list[dict]:
    """The gap numbers of a run of single issues that an owned collected edition reprints, taken out of
    ``source_of`` and returned as placeholders {source "collected", first, last, count, in_format, in_number,
    in_comic}. An edition in another language than the run's issues does not count (``coverage.apart``)."""
    from .coverage import _belongs, _range_numbers, apart

    if not source_of:
        return []
    out: list[dict] = []
    for edition in sorted((c for c in comics if c.format in COLLECTED_FORMATS and not c.missing),
                          key=lambda c: (c.number_value is None, c.number_value or 0, c.id)):
        if items and all(apart(edition, c) for c in items):
            continue
        try:
            ranges = json.loads(edition.collected_json or "[]")
        except ValueError:
            continue
        held = {int(n) for r in ranges if isinstance(r, dict) and r.get("start") is not None
                and _belongs(r.get("title"), series.name or "") for n in _range_numbers(r) if float(n).is_integer()}
        numbers = sorted(n for n in held if n in source_of)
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
