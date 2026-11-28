"""Missing volumes and issues of a series, shown as grey placeholders between the real covers.

No ComicVine needed: the gaps come from the numbers the series already has. Volume 1 and volume 7 in the library
mean volumes 2-6 are missing. Each numbering is checked on its own: every format (TPB, omnibus, manga volume,
single issues), and single issues per run ("#3" of the 1963 run and "#3" of the 2018 run are different books).
Only whole numbers from 1 (single issues next to collected volumes: from the first issue owned) up to the highest one owned count (".1" specials, "0" and annuals are no gaps). When the
series is linked to a ComicVine volume, its issue count can add the volumes after the last one owned. A gap that
is too long for single placeholders (a 700-issue run with ten issues owned) becomes one placeholder with the range.
Database only.
"""

from collections import defaultdict

from ..models import FMT_MANGA, FMT_OMNIBUS, FMT_TPB, VOLUME_FORMATS, Comic, Series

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
    for c in comics:
        fmt = "issue" if c.format == "unknown" or (magazine and c.format == "book") else c.format
        if fmt not in COUNTED_FORMATS or c.number_value is None:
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
        numbers = sorted(source_of)
        if not numbers:
            continue
        year = min((c.year for c in items if c.year), default=None)
        # a magazine's missing issue has no year of its own ("(2023)" beside 2024 issues)
        base = {"format": fmt, "run": run, "run_year": year if fmt not in VOLUME_FORMATS and not magazine else None}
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
