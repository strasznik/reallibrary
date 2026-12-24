"""0.64: library series of single issues that hold more than one run ("Star Wardens" with #2 of 1991
and #2 of 2019, "Night Courier" v3 001 + v4 001, a 1960s run and a 1980s run of one name in one series, two
minis of one character). Deterministic and cheap (stored columns + the file name), no file access:

* ``repeats``: the same issue number twice (one language, not a special) where the two files carry another "vN"
  (file name or ComicInfo volume) or years more than EARLY_SLACK apart. The same number with the same year and
  volume is a duplicate copy (the Duplicates page's), not a run. 0.66: also a collected edition's number twice
  (one class and language) as two different books (``duplicates.same_book``: other titles, ...), always strong;
  two single issues of one number as two books (other titles, covers not alike) count as ``minis``;
* ``minis``: the same number twice from file names of two different subtitles ("Paper Moon Ronin 004", "The
  Silent Lantern Conspiracy 004");
* ``issue_order``: a lower number dated more than ORDER_SLACK years after a higher one (``library.out_of_order``);
* ``issue_spread``: the years span far more than the number range allows even at a quarterly pace (+ ORDER_SLACK).
  Not for an "Annual" series: one issue a year for decades is normal;
* ``ai_years_far``: years the AI gave (``meta_source`` "ai:...", none in the file name) more than ORDER_SLACK years
  before the series' start year;
* ``start_late``: the start year is later than most of its dated issues by more than YEAR_HINT_SLACK (not when a
  user set it).

``strong``: a number twice with other "vN", or years STRONG_GAP or more apart: the AI saying "one run" against it is
shown next to this evidence and never applied (``run_check``). The admin list "Series with mixed runs" (``listing``)
and the background run check (``run_check.series_to_check``) use ``evidence``; nothing here changes anything.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, KIND_MANGA, VOLUME_FORMATS, Comic, Library, RunCheck, Series
from .filename_parser import parse_filename, series_key
from .library import EARLY_SLACK, ORDER_SLACK, out_of_order

REASONS = ("repeats", "minis", "issue_order", "issue_spread", "ai_years_far", "start_late")
STRONG_GAP = 10  # years between two files of one number that no cover/on-sale date difference explains
SPREAD_PACE = 4  # issues a year at the slowest (quarterly) for ``issue_spread``
EXAMPLES = 3


def _entry(c: Comic) -> dict:
    fn = parse_filename(c.file_name or "")
    vol = fn.volume if fn.volume and fn.volume < 1930 else (c.volume if c.volume and c.volume < 1930 else None)
    return {"id": c.id, "file": c.file_name, "number": c.number_value, "year": c.year, "vol": vol,
            "name": series_key(fn.series) if fn.series else "", "lang": (c.language or "").lower(),
            "ai": bool((c.meta_source or "").startswith("ai") and not fn.year and c.year)}


def _issues(comics) -> list[dict]:
    return [_entry(c) for c in comics if c.format not in VOLUME_FORMATS and not c.special and c.book_id is None
            and c.number_value is not None and not c.missing and not c.trashed]


def evidence(series: Series, comics) -> dict:
    """{"reasons": [...], "examples": {reason: [file names]}, "strong": bool, "pairs": [[file, file], ...],
    "years": [first, last] | None, "numbers": [lowest, highest] | None} for one series' comics."""
    entries = _issues(comics)
    reasons: list[str] = []
    examples: dict[str, list[str]] = {}
    strong = False
    pairs: list[list[str]] = []

    def note(reason: str, *files: str) -> None:
        if reason not in reasons:
            reasons.append(reason)
        shown = examples.setdefault(reason, [])
        for f in files:
            if f not in shown and len(shown) < EXAMPLES:
                shown.append(f)

    by_lang: dict[str, list[dict]] = {}
    for e in entries:
        by_lang.setdefault(e["lang"], []).append(e)
    for group in by_lang.values():
        by_number: dict[float, list[dict]] = {}
        for e in group:
            by_number.setdefault(e["number"], []).append(e)
        for same in by_number.values():
            for i, a in enumerate(same):
                for b in same[i + 1:]:
                    other_vol = a["vol"] is not None and b["vol"] is not None and a["vol"] != b["vol"]
                    gap = abs(a["year"] - b["year"]) if a["year"] and b["year"] else 0
                    if other_vol or gap > EARLY_SLACK:
                        note("repeats", a["file"], b["file"])
                        if len(pairs) < 10:
                            pairs.append([a["file"], b["file"]])
                        strong = strong or other_vol or gap >= STRONG_GAP
                    elif a["name"] and b["name"] and a["name"] != b["name"]:
                        note("minis", a["file"], b["file"])
        dated = [(e["number"], e["year"], e["file"]) for e in group if e["year"]]
        for me in dated:
            if out_of_order(me, dated):
                note("issue_order", me[2])
        annual = "annual" in series_key(series.name or "")
        if dated and not annual:
            years = [y for _, y, _ in dated]
            numbers = [n for n, _, _ in dated]
            allowed = (max(numbers) - min(numbers)) / SPREAD_PACE + ORDER_SLACK
            if max(years) - min(years) > allowed:
                first = min(dated, key=lambda d: d[1])
                last = max(dated, key=lambda d: d[1])
                note("issue_spread", first[2], last[2])
    # 0.66 (e.g. "Star Wardens v02 - Cold Orbit" + "v02 - The Last Lantern Burns" in one series): a
    # collected edition's number twice, one language and class, as two different books (``duplicates.same_book``:
    # other titles, or other artwork and far other page counts) = two runs in one series
    for a, b in _book_repeats(comics):
        if a.format in VOLUME_FORMATS:
            note("repeats", a.file_name, b.file_name)
            if len(pairs) < 10:
                pairs.append([a.file_name, b.file_name])
            strong = True
        else:  # two single issues of one number with their own titles and other covers: two minis (not strong)
            note("minis", a.file_name, b.file_name)
    if series.year:
        for e in entries:
            if e["ai"] and e["year"] < series.year - ORDER_SLACK:
                note("ai_years_far", e["file"])
    from . import series_rules

    dated_years = [e["year"] for e in entries if e["year"]]
    if series.year and dated_years and series_rules.year_by(series) != series_rules.OWNER:
        earlier = [y for y in dated_years if y + series_rules.YEAR_HINT_SLACK < series.year]
        if len(earlier) * 2 > len(dated_years):
            note("start_late", *[e["file"] for e in entries if e["year"] == min(dated_years)][:1])
    years = [e["year"] for e in entries if e["year"]]
    numbers = [e["number"] for e in entries]
    return {"reasons": [r for r in REASONS if r in reasons], "examples": examples, "strong": strong,
            "pairs": pairs, "years": [min(years), max(years)] if years else None,
            "numbers": [min(numbers), max(numbers)] if numbers else None}


def _book_repeats(comics) -> list[tuple[Comic, Comic]]:
    """0.66: pairs of comics of one number, language and class (``library.volume_class``; single issues as one
    class) that are two books, not copies of one (``duplicates.same_book``). A fan-made collection counts its volumes
    its own way: its number beside a printed book's says nothing."""
    from .duplicates import same_book
    from .fan_made import fan_made
    from .number_range import last_value

    groups: dict[tuple, list[Comic]] = {}
    for c in comics:
        if not c.special and c.book_id is None and c.number_value is not None and not c.missing and not c.trashed:
            fmt = c.format if c.format in VOLUME_FORMATS else "issue"
            groups.setdefault(((c.language or "").lower(), fmt, c.number_value, last_value(c), fan_made(c)),
                              []).append(c)
    out = []
    for same in groups.values():
        for i, a in enumerate(same):
            out += [(a, b) for b in same[i + 1:] if not same_book(a, b)]
    return out


def prompt_evidence(info: dict) -> dict | None:
    """What the run check's question carries (``run_check.series_context``): the evidence in a few lines."""
    if not info["reasons"]:
        return None
    return {"signals": info["reasons"], "same_number_twice": info["pairs"] or None, "year_span": info["years"],
            "number_range": info["numbers"], "strong": info["strong"],
            "examples": {k: v for k, v in info["examples"].items()}}


def _candidates(db: Session, only: list[int] | None = None):
    libs = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True),
                                    Library.kind.in_((KIND_COMIC, KIND_MANGA)))
    # 0.66: collected editions too (a number twice as two books, ``_book_repeats``)
    query = select(Comic).where(
        Comic.library_id.in_(libs), Comic.series_id.is_not(None), Comic.missing.is_(False), Comic.trashed.is_(False),
        Comic.book_id.is_(None), Comic.special.is_(False), Comic.number_value.is_not(None))
    rows = db.scalars((query if only is None else query.where(Comic.series_id.in_(only)))
                      .order_by(Comic.series_id, Comic.id))
    by_series: dict[int, list[Comic]] = {}
    for c in rows:
        by_series.setdefault(c.series_id, []).append(c)
    return by_series


def flagged(db: Session, only: list[int] | None = None) -> list[tuple[Series, list[Comic], dict]]:
    """Every library series of single issues (of ``only``) with at least one reason, in name order."""
    out = []
    by_series = _candidates(db, only)
    ids = [sid for sid, cs in by_series.items() if len(cs) >= 2]
    for n in range(0, len(ids), 900):
        for series in db.scalars(select(Series).where(Series.id.in_(ids[n:n + 900]))):
            info = evidence(series, by_series[series.id])
            if info["reasons"]:
                out.append((series, by_series[series.id], info))
    return sorted(out, key=lambda t: ((t[0].name or "").casefold(), t[0].year or 0, t[0].id))


def waiting(db: Session) -> list[int]:
    """The series whose newest run check waits for its answer or is being asked: one small query, for the page that
    follows "Fix all with AI" for hours (the list itself reads every comic of the library)."""
    newest = select(func.max(RunCheck.id)).where(RunCheck.kind == "series").group_by(RunCheck.series_id)
    return list(db.scalars(select(RunCheck.series_id).where(RunCheck.id.in_(newest), RunCheck.status == "pending")
                           .order_by(RunCheck.series_id)))


def listing(db: Session, only: list[int] | None = None) -> dict:
    """``GET /admin/mixed-runs``: the flagged series (of ``only``) with reasons, example files, the newest run check
    (pending, its verdict, an applied split that "Undo" takes back, an AI "one run" against strong evidence) and the
    start year fix the series page would offer. Stored data only."""
    from . import run_check, series_rules

    rows = []
    for series, comics, info in flagged(db, only):
        view = run_check.series_view(db, series)
        hint = series_rules.year_hint(series.year, [(c.number_value, c.year) for c in comics])
        rows.append({
            "id": series.id, "name": series.name, "year": series.year, "library": series.library.name,
            "count": len(comics), "reasons": info["reasons"], "examples": info["examples"], "strong": info["strong"],
            "check": None if view is None else {
                "id": view["id"], "status": view["status"], "verdict": view["verdict"], "runs": len(view["runs"]),
                "stale": view["stale"], "error": view["error"], "notes": view["notes"],
                "applied": view["applied"], "not_applied": view["not_applied"]},
            "against_evidence": bool(view and view["status"] == "ready" and view["verdict"] == "one"
                                     and not view["stale"] and info["strong"]),
            "year_hint": hint, "splittable": series_rules.splittable(series, True)})
    pending = sum(1 for r in rows if r["check"] and r["check"]["status"] == "pending")
    return {"series": rows, "pending": pending}
