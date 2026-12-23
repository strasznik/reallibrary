"""0.45: "Join runs", the reverse of "Split by runs". 0.44 could file one run of TPBs
into several ``key@year`` series (one run of v01-v11 over several years could become four). ``plan`` finds the series of one name that the
run rule (``library.volume_runs``) would make one run: series of numbered collected editions only (never one
holding single issues: issues and TPBs stay apart), not pinned (``name_locked``), and not year-locked by the user
(a lock the run rule set, ``year_locked_by`` "rule", does not count). The series page offers to join them; the join
itself is the 0.42 merge, one per source with its own undo (``series_merge.merge_many``), into the run's earliest
series. Database only, nothing is joined automatically."""

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, VOLUME_FORMATS, Comic, Series
from . import series_rules
from .fan_made import fan_made


def _base_key(key: str) -> str:
    return (key or "").split("@", 1)[0]


def joinable(series: Series) -> bool:
    """Not pinned, and its start year (if locked) locked only by the run rule (``series_rules.joinable``)."""
    return series_rules.joinable(series)


def plan(db: Session, series: Series) -> dict | None:
    """{"target_id", "source_ids", "series": [{id, name, year, key, comics}]} when ``series`` and at least one
    other series of its name are one run by the rule, else None."""
    if series.library is None or series.library.kind != KIND_COMIC or not joinable(series):
        return None
    base = _base_key(series.key)
    runs = [s for s in db.scalars(select(Series).where(
        Series.library_id == series.library_id, or_(Series.key == base, Series.key.like(base + "@%"))))
        if joinable(s)]
    if len(runs) < 2:
        return None
    ids = [s.id for s in runs]
    rows = db.execute(select(Comic.id, Comic.series_id, Comic.format, Comic.number_value, Comic.year, Comic.title,
                             Comic.language, Comic.special, Comic.file_name, Comic.original_name,
                             Comic.edition_line).where(
        Comic.series_id.in_(ids), Comic.missing.is_(False), Comic.trashed.is_(False),
        Comic.book_id.is_(None))).all()
    from .library import series_with_issues

    with_issues = series_with_issues(db, ids)  # 0.46: the one "holds single issues" test
    counts: dict[int, int] = {}
    for r in rows:
        counts[r.series_id] = counts.get(r.series_id, 0) + 1
    editions = [r for r in rows if r.series_id not in with_issues and r.format in VOLUME_FORMATS
                and r.number_value is not None and r.year and not r.special
                and not fan_made(r)]  # numbered and dated by whoever bound it: no evidence
    if series.id in with_issues or not any(r.series_id == series.id for r in editions):
        return None
    from .library import volume_runs

    labels: dict[int, set] = {}  # series id -> {(language, class, run label)}
    # 0.45: per class (``library.volume_class``): TPBs and omnibuses are numbered apart
    for lang, fmt in sorted({((r.language or ""), r.format) for r in editions}):
        mine = [r for r in editions if (r.language or "") == lang and r.format == fmt]
        placed = volume_runs([], [(r.id, r.number_value, r.year, r.title) for r in mine], force=True)
        for r in mine:
            labels.setdefault(r.series_id, set()).add((lang, fmt, str(placed[r.id])))
    # a series whose own editions fall into two runs of one language and class is a mixed one ("Split by runs"),
    # never joined
    coherent = {sid for sid, got in labels.items() if len({(lang, fmt) for lang, fmt, _ in got}) == len(got)}
    if series.id not in coherent:
        return None
    group, todo = {series.id}, [series.id]
    while todo:
        sid = todo.pop()
        for other in coherent - group:
            if labels[sid] & labels[other]:
                group.add(other)
                todo.append(other)
    if len(group) < 2:
        return None
    members = sorted((s for s in runs if s.id in group), key=lambda s: (s.year or 9999, -counts.get(s.id, 0), s.id))
    target = members[0]
    from .series_brief import briefs

    found = briefs(db, [s.id for s in members], series=members)
    return {"target_id": target.id, "source_ids": [s.id for s in members[1:]],
            "series": [found[s.id] for s in members]}
