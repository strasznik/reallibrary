"""1.3: "Series to put right" (Admin -> Tools): proposals for series made under older rules, each applied only by the
user's click, nothing automatic.

* ``annual_split``: an annual series holding the annuals of several years (since 1.3 every year of annuals is a series
  of its own, ``library.annual_year``; an annual numbered by its year counts by that year). Applied with "Split by
  runs" (``run_split.apply_groups``: each year to a series of its own, the user as decider, logged for Undo here).
* ``annual_year``: an annual series of one year whose start year is another (e.g. the ComicVine volume's start).
  Applied as the user's start year.
* ``annual_join``: two or more annual series of one name and one year: likely one annual filed twice. Applied as
  "Join runs" (``series_merge.merge_many``, one undo per source under Recent merges).
* ``collected_join``: a series of collected editions only, made by the rule before 1.3 (a run of TPBs started in the
  year of its first TPB), whose editions reprint a run of single issues of the same name (their collected ranges, or
  the run start the AI gave, ``Series.run_info_json``). Applied as "Join runs" into that run.

Never proposed for a series the user or a merge decided (``series_rules``: a user's name or start year, a merge or
join pin): ``skipped_decided`` counts them. Database only.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, KIND_MANGA, Comic, Library, Series, list_load
from . import series_rules

ANNUAL_SPLIT, ANNUAL_YEAR, ANNUAL_JOIN, COLLECTED_JOIN = "annual_split", "annual_year", "annual_join", "collected_join"
KINDS = (ANNUAL_SPLIT, ANNUAL_YEAR, ANNUAL_JOIN, COLLECTED_JOIN)
CHANGED = "This series changed since the list was made: look at the list again"


def _base(key: str) -> str:
    return (key or "").split("@", 1)[0]


def decided(series: Series) -> bool:
    """The user or a merge decided this series: its name or start year is theirs (never proposed)."""
    return (bool(series.name_locked) and series.name_locked_by in (series_rules.OWNER, series_rules.MERGE)) or \
        (bool(series.year_locked) and series.year_locked_by == series_rules.OWNER)


def _brief(s: Series, count: int) -> dict:
    return {"id": s.id, "name": s.name, "year": s.year, "comics": count}


def proposals(db: Session) -> dict:
    """{"items": [{"id", "kind", "series": {...}, ...}], "skipped_decided": n}; ``id`` is "<kind>:<series id>"."""
    from .library import _issue_rows, annual_year, is_annual

    libraries = {lib.id: lib for lib in db.scalars(select(Library).where(
        Library.is_dump.is_(False), Library.kind.in_((KIND_COMIC, KIND_MANGA))))}
    if not libraries:
        return {"items": [], "skipped_decided": 0}
    series = list(db.scalars(select(Series).where(Series.library_id.in_(libraries))))
    held = {sid: (total, issues) for sid, total, issues in db.execute(
        select(Comic.series_id, func.count(), func.count().filter(and_(*_issue_rows())))
        .where(Comic.series_id.in_(select(Series.id).where(Series.library_id.in_(libraries))), Comic.missing.is_(False),
               Comic.book_id.is_(None)).group_by(Comic.series_id))}
    counts = {sid: total for sid, (total, _issues) in held.items()}
    issue_ids = {sid for sid, (_total, issues) in held.items() if issues}
    items: list[dict] = []
    skipped = 0
    annual_groups: dict[tuple[int, str, int], list[Series]] = defaultdict(list)
    by_base: dict[tuple[int, str], list[Series]] = defaultdict(list)
    for s in series:
        by_base[(s.library_id, _base(s.key))].append(s)

    def runs_beside(s: Series) -> list[Series]:
        """The series of single issues a series of collected editions may belong to."""
        return [o for o in by_base[(s.library_id, _base(s.key))] if o.id != s.id and o.id in issue_ids]

    asked: dict = {}  # what the editions of one name ask of its runs again and again
    # only what is looked into is read: annuals, and collected editions next to a run of single issues
    comics = _comics_of(db, [s.id for s in series if s.id in counts and (
        is_annual(s.name) or (s.id not in issue_ids and runs_beside(s)))])
    for s in series:
        mine = comics.get(s.id, [])
        if not mine:
            continue
        library = libraries[s.library_id]
        if is_annual(s.name):
            years: dict[int, list[int]] = defaultdict(list)
            for c in mine:
                year = annual_year(c, library)
                if year is not None:
                    years[year].append(c.id)
            if not years:
                continue
            if decided(s):
                skipped += 1
                continue
            if len(years) > 1:
                items.append({"id": f"{ANNUAL_SPLIT}:{s.id}", "kind": ANNUAL_SPLIT, "series": _brief(s, len(mine)),
                              "groups": [{"year": y, "comics": len(ids)} for y, ids in sorted(years.items())]})
                continue
            (year,) = years
            annual_groups[(s.library_id, _base(s.key), year)].append(s)
            if s.year != year and series_rules.year_free(s):
                items.append({"id": f"{ANNUAL_YEAR}:{s.id}", "kind": ANNUAL_YEAR, "series": _brief(s, len(mine)),
                              "year": year})
            continue
        if s.id in issue_ids:
            continue
        target = _collected_target(db, s, mine, runs_beside(s), asked)
        if target is None:
            continue
        if decided(s) or decided(target):
            skipped += 1
            continue
        items.append({"id": f"{COLLECTED_JOIN}:{s.id}", "kind": COLLECTED_JOIN, "series": _brief(s, len(mine)),
                      "target": _brief(target, counts.get(target.id, 0))})
    for (_lib, _key, year), group in annual_groups.items():
        if len(group) < 2:
            continue
        keep = min(group, key=lambda g: g.id)
        items.append({"id": f"{ANNUAL_JOIN}:{keep.id}", "kind": ANNUAL_JOIN, "year": year,
                      "series": _brief(keep, counts.get(keep.id, 0)),
                      "sources": [_brief(g, counts.get(g.id, 0)) for g in group if g.id != keep.id]})
    items.sort(key=lambda it: (KINDS.index(it["kind"]), (it["series"]["name"] or "").casefold(), it["series"]["id"]))
    return {"items": items, "skipped_decided": skipped}


def _comics_of(db: Session, series_ids: list[int]) -> dict[int, list[Comic]]:
    out: dict[int, list[Comic]] = defaultdict(list)
    for n in range(0, len(series_ids), 900):
        for c in db.scalars(select(Comic).options(*list_load()).where(
                Comic.series_id.in_(series_ids[n:n + 900]), Comic.missing.is_(False), Comic.book_id.is_(None))):
            out[c.series_id].append(c)
    return out


def _collected_target(db: Session, series: Series, mine: list[Comic], runs: list[Series], asked: dict) -> Series | None:
    """The run of single issues a collected-only series belongs to: the run most of its editions reprint
    (``library._reprinted_run``), else the run start the AI gave when the old rule moved it apart
    (``run_info_json`` "issues_from")."""
    from .library import EARLY_SLACK, _reprinted_run
    from .run_info import loads

    if not runs:
        return None
    votes: dict[int, int] = defaultdict(int)
    for c in mine:
        hit = _reprinted_run(db, c, runs, asked)
        if hit is not None:
            votes[hit.id] += 1
    if votes:
        best = max(votes, key=lambda i: (votes[i], -i))
        return next(s for s in runs if s.id == best)
    info = loads(series.run_info_json)
    start = info.get("issues_from") if info else None
    if isinstance(start, int):
        near = [s for s in runs if s.year and abs(s.year - start) <= EARLY_SLACK]
        if near:
            return min(near, key=lambda s: (abs(s.year - start), s.id))
    return None


def find(db: Session, proposal_id: str) -> dict:
    """The proposal as the list shows it now; ValueError (409) when it is gone."""
    for item in proposals(db)["items"]:
        if item["id"] == proposal_id:
            return item
    err = ValueError(CHANGED)
    err.status = 409
    raise err


def split_groups(db: Session, series: Series) -> list[dict]:
    """``run_split.apply_groups``' groups for an annual series: one per year."""
    from .library import annual_year

    library = db.get(Library, series.library_id)
    years: dict[int, list[int]] = defaultdict(list)
    for c in db.scalars(select(Comic).where(Comic.series_id == series.id, Comic.missing.is_(False),
                                            Comic.book_id.is_(None))):
        year = annual_year(c, library)
        if year is not None:
            years[year].append(c.id)
    return [{"year": y, "comic_ids": ids, "name": series.name} for y, ids in sorted(years.items())]
