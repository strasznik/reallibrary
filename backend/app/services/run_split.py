"""0.44: "Split by runs" for a library series whose collected editions mix several runs; 3b: single
issues too, by start year (``_issue_runs``: the boundary rules of ``library.issue_fits``, and an issue's own
ComicVine volume when it is another than the series' one, into ``key@year`` series, year = the run's #1 or its
ComicVine start year). Collected editions: the same volume number with another year and another title
(``library.volume_runs``, the rule the Dump and ``_pick_run`` use).

``plan`` (database only, used by ``GET /series/{id}`` for the hint and by the preview) groups the series'
numbered collected editions into runs per language; ``apply`` moves the comics of every run but the one that stays
into a series of its own (``organizer.own_series``: ``key@<start year>``, never a series holding single issues;
year locked so later matches keep it), by ``series_id`` like a merge. The run that stays: the one starting in the
series' own start year when the series holds single issues, else the earliest; for issues the series' own run.
Unnumbered editions never move; a special moves with a moved issue run whose years it falls in, else stays.
Reading progress and tags stay on the comics (only ``series_id`` changes). A series the user pinned (renamed, merged into) or whose start year they set is never
split. "Merge into..." (0.42) is the way back."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import FMT_ANNUAL, KIND_COMIC, VOLUME_FORMATS, Comic, Series
from .fan_made import fan_made

PINNED = "This series is pinned (you renamed it or set its start year): it is not split"
NOTHING = "Nothing to split: the collected editions of this series are one run"
CHANGED = "The runs of this series changed since the preview: look at the new plan before splitting"


class PlanChanged(ValueError):
    """0.46: the plan at the moment of the split is not the one the user saw (409, the dialog loads it again)."""

    status = 409


def moving_sets(out: dict) -> list[frozenset]:
    """The comic ids of every group that moves, order-free: what the preview showed vs what a split would do."""
    return sorted((frozenset(g["comic_ids"]) for g in out["groups"] if not g["stays"]), key=sorted)


def _base_key(series: Series) -> str:
    return (series.key or "").split("@", 1)[0]


def _span(numbers: list) -> str | None:
    values = sorted(n for n in numbers if n is not None)
    if not values:
        return None
    fmt = lambda v: str(int(v)) if float(v).is_integer() else str(v)  # noqa: E731
    return fmt(values[0]) if values[0] == values[-1] else f"{fmt(values[0])}–{fmt(values[-1])}"


def _issue_fits(run: dict, comic) -> bool:
    """``library.issue_fits`` on the runs being built (in memory): not dated EARLY_SLACK+ years before the run's
    start, not a #1 EARLY_SLACK+ years after it, not a number the run holds only from another year."""
    from .library import EARLY_SLACK

    if run["start"] - comic.year > EARLY_SLACK:
        return False
    if comic.number_value == 1 and comic.year - run["start"] > EARLY_SLACK:
        return False
    years = run["held"].get(comic.number_value)
    # the same number dated a year apart is one issue twice (cover date vs on-sale date), not another run
    return not years or any(abs(comic.year - y) <= EARLY_SLACK for y in years)


def _issue_runs(db: Session, series: Series, issues: list) -> list[dict]:
    """0.44: the series' single issues (one language) as runs, in year order. The series' own run starts
    in its start year; an issue whose ComicVine volume is another than the series' own goes to that volume's run;
    else to the latest-started run it fits (``_issue_fits``), else it opens a run of its own."""
    from collections import Counter

    from .comicvine import cached_volume_start_year

    own_cv = series.cv_volume_id or (Counter(c.cv_volume_id for c in issues if c.cv_volume_id).most_common(1)
                                     or [(None, 0)])[0][0]
    start = series.year or min(c.year for c in issues)
    runs = [{"start": start, "held": {}, "cv": own_cv, "comics": [], "base": True}]
    by_cv: dict[int, dict] = {}
    for c in sorted(issues, key=lambda c: (c.year, c.number_value, c.id)):
        if c.cv_volume_id and own_cv and c.cv_volume_id != own_cv:
            run = by_cv.get(c.cv_volume_id)
            if run is None:
                run = {"start": cached_volume_start_year(db, c.cv_volume_id) or c.year, "held": {},
                       "cv": c.cv_volume_id, "comics": [], "base": False, "by_cv": True}
                by_cv[c.cv_volume_id] = run
                runs.append(run)
        else:
            fitting = [r for r in runs if not r.get("by_cv") and _issue_fits(r, c)]
            run = max(fitting, key=lambda r: r["start"]) if fitting else None
            if run is None:
                run = {"start": c.year, "held": {}, "cv": None, "comics": [], "base": False}
                runs.append(run)
        run["held"].setdefault(c.number_value, set()).add(c.year)
        run["comics"].append(c)
    for run in runs:  # a run's year: its #1's (the ComicVine start year when linked)
        ones = [c.year for c in run["comics"] if c.number_value == 1]
        if not run["base"] and not run.get("by_cv") and ones:
            run["start"] = min(ones)
    return [r for r in runs if r["comics"]]


def plan(db: Session, series: Series, *, targets: bool = False, by_owner: bool = False) -> dict:
    """``targets`` (0.45, the preview only): each group's target series and main authors (``_targets``).
    ``by_owner`` (0.46): the user opened "Split by runs": a series a merge or join pinned may be split too (the
    hint ``mixed_runs`` never asks so: it never nags on a merged series)."""
    from .library import volume_runs

    from . import series_rules

    if not series_rules.splittable(series, by_owner):  # 0.46: a rule lock never blocks, the user's does
        return {"mixed": False, "pinned": True, "groups": []}
    if series.library is None or series.library.kind != KIND_COMIC:
        return {"mixed": False, "pinned": False, "groups": []}  # manga volumes are one numbering; books no runs
    # columns only: the series page asks this on every view (no page lists, no OCR text)
    rows = list(db.execute(select(Comic.id, Comic.number, Comic.number_value, Comic.year, Comic.title,
                                  Comic.language, Comic.format, Comic.cv_volume_id, Comic.special,
                                  Comic.creators_json, Comic.file_name, Comic.original_name, Comic.edition_line).where(
        Comic.series_id == series.id, Comic.missing.is_(False), Comic.trashed.is_(False),
        Comic.year.is_not(None), Comic.book_id.is_(None))).all())
    comics = [c for c in rows if c.format in VOLUME_FORMATS and c.number_value is not None and not c.special
              and not fan_made(c)]  # (a fan-made one's number and year say nothing: it stays)
    # 1.7: an annual in a series of issues has a numbering of its own: it moves like a special (with the run whose
    # years it falls in); in a series of annuals ("X Annual") the annuals are its issues
    from .library import is_annual

    aside = (lambda c: c.special or (c.format == FMT_ANNUAL and not is_annual(series.name)))
    issues = [c for c in rows if c.format not in VOLUME_FORMATS and c.number_value is not None and not aside(c)]
    specials = [c for c in rows if aside(c)]
    from .library import holds_issues

    has_issues = holds_issues(db, series)  # 0.46: the one "holds single issues" test (issues above: a subset)
    groups = []

    def book(c) -> dict:
        return {"id": c.id, "number": c.number, "year": c.year, "title": c.title, "format": c.format}

    # collected editions: the run rule
    # 0.45: per class (``library.volume_class``: TPBs and omnibuses are numbered apart); runs of two classes
    # starting the same year are one group, as on the Dump
    runs: dict[tuple[str, str], list] = {}
    for lang, fmt in sorted({((c.language or ""), c.format) for c in comics}):
        mine = [c for c in comics if (c.language or "") == lang and c.format == fmt]
        labels = volume_runs([], [(c.id, c.number_value, c.year, c.title) for c in mine])
        for c in mine:
            if c.id in labels:
                runs.setdefault((lang, str(labels[c.id])), []).append(c)
    if len({label for _, label in runs}) >= 2:
        starts = {k: min(c.year for c in v) for k, v in runs.items()}
        if has_issues:
            stays = {k for k, y in starts.items() if series.year and abs(y - series.year) <= 1}
        else:
            first = min(starts.values())
            stays = {k for k, y in starts.items() if y == first}
        for (lang, label), members in sorted(runs.items(), key=lambda kv: (starts[kv[0]], kv[0])):
            members = sorted(members, key=lambda c: (c.number_value, c.year))
            groups.append({"kind": "volumes", "year": starts[(lang, label)], "language": lang or None,
                           "stays": (lang, label) in stays, "name": series.name, "cv_volume_id": None,
                           "comic_ids": sorted(c.id for c in members), "numbers": _span([c.number_value for c in members]),
                           "count": len(members), "books": [book(c) for c in members]})
    # single issues: the start-year rule
    issue_groups = []
    for lang in sorted({(c.language or "") for c in issues}):
        found = _issue_runs(db, series, [c for c in issues if (c.language or "") == lang])
        if len(found) < 2:
            continue
        for run in found:
            members = sorted(run["comics"], key=lambda c: (c.year, c.number_value))
            issue_groups.append({"kind": "issues", "year": run["start"], "language": lang or None,
                                 "stays": run["base"], "name": series.name, "cv_volume_id": run["cv"],
                                 "comic_ids": [c.id for c in members],
                                 "numbers": _span([c.number_value for c in members]), "count": len(members),
                                 "years": [members[0].year, members[-1].year], "specials": [],
                                 "books": [book(c) for c in members]})
    # specials go with the moved run whose years they fall in (not the years of a run that stays)
    staying = [g for g in issue_groups if g["stays"]]
    for sp in specials:
        def within(g):
            return g["years"][0] - 1 <= sp.year <= g["years"][1] + 1 and (g["language"] or "") == (sp.language or "")
        if any(within(g) for g in staying):
            continue
        hits = [g for g in issue_groups if not g["stays"] and within(g)]
        if hits:
            target = max(hits, key=lambda g: g["year"])
            target["specials"].append(book(sp))
            target["comic_ids"].append(sp.id)
    groups = sorted(groups + issue_groups, key=lambda g: (g["year"], not g["stays"], g["kind"]))
    if targets:
        _targets(db, series, groups, {c.id: c.creators_json for c in rows})
    return {"mixed": any(not g["stays"] for g in groups), "pinned": False, "groups": groups}


def _targets(db: Session, series: Series, groups: list[dict], creators: dict) -> None:
    """0.45: per group the series it stays in or goes to when that exists ("target": "Name (start year) · #id ·
    N comics", main authors; None = a new series) and the group's own main authors. Database only: the target a
    move would create is not created here."""
    from .library import main_authors
    from .organizer import own_series
    from .series_brief import briefs

    key = _base_key(series)
    found: dict[int, int | None] = {}
    for n, g in enumerate(groups):
        g["authors"] = main_authors([creators.get(cid) for cid in g["comic_ids"]])[0]
        if g["stays"]:
            found[n] = series.id
        elif g["kind"] == "volumes":
            target = own_series(db, series.library_id, key, g["year"])[0]
            found[n] = target.id if target is not None and target.id != series.id else None
        else:
            hits = _issue_hits(db, series, key, g)
            found[n] = min(hits, key=lambda s: s.id).id if hits else None
    known = briefs(db, [i for i in found.values() if i])
    for n, g in enumerate(groups):
        g["target"] = known.get(found[n]) if found[n] else None


def apply(db: Session, series: Series, expected: list[list[int]] | None = None, *, by_owner: bool = True) -> dict:
    """Moves every run that does not stay into its own series; returns {"series": [...], "comic_ids": [...]}.
    expected (0.46): the comic ids of the groups the preview showed moving; a plan that differs now (an accept, a
    merge or an edit since) raises PlanChanged and moves nothing."""
    from .library import cleanup_empty_series
    from .organizer import own_series

    from . import series_rules

    if not series_rules.splittable(series, by_owner):
        raise ValueError(PINNED)
    out = plan(db, series, by_owner=by_owner)
    if expected is not None and moving_sets(out) != sorted((frozenset(g) for g in expected), key=sorted):
        raise PlanChanged(CHANGED)
    moving = [g for g in out["groups"] if not g["stays"]]
    if not moving:
        raise ValueError(NOTHING)
    made, moved = [], []
    key = _base_key(series)
    for group in moving:
        if group["kind"] == "issues":
            target = _issue_target(db, series, key, group)
            for comic in db.scalars(select(Comic).where(Comic.id.in_(group["comic_ids"]))):
                comic.series_id = target.id
                moved.append(comic.id)
            made.append({"id": target.id, "name": target.name, "year": target.year, "count": len(group["comic_ids"])})
            continue
        target, new_key = own_series(db, series.library_id, key, group["year"])
        if target is not None and target.id == series.id:
            continue  # this series is that run's own series already
        if target is None:
            target = Series(library_id=series.library_id, key=new_key, name=series.name, year=group["year"],
                            publisher_id=series.publisher_id, year_locked=True)
            db.add(target)
            db.flush()
        series_rules.lock_year(target, None, series_rules.OWNER)  # the user's split: later matches keep its year
        if target.year is None:
            target.year = group["year"]
        for comic in db.scalars(select(Comic).where(Comic.id.in_(group["comic_ids"]))):
            comic.series_id = target.id
            moved.append(comic.id)
        made.append({"id": target.id, "name": target.name, "year": target.year, "count": len(group["comic_ids"])})
    db.flush()
    cleanup_empty_series(db)
    return {"series": made, "comic_ids": moved}


SKIP_GONE = "These comics are no longer in this series"
SKIP_NO_YEAR = "The AI gave this run no start year"
SKIP_OWN = "This run is this series' own run already"
# 0.63: what an AI split changes, kept so one Undo restores it (``undo_groups``)
LOG_FIELDS = ("key", "name", "publisher_id", "year", "cv_volume_id", "cv_issue_count", "description", "name_locked",
              "name_locked_by", "year_locked", "year_locked_by", "releases_json", "universe", "run_info_json")


def _fields(series: Series) -> dict:
    return {f: getattr(series, f) for f in LOG_FIELDS}


def apply_groups(db: Session, series: Series, groups: list[dict], skipped: list[dict] | None = None) -> dict:
    """0.50: the user's "Split" of the AI's runs (services/run_check.py): ``groups`` = [{"year", "comic_ids",
    "name"}] as the AI named them. Like ``apply`` (the user as decider; a series the user pinned is never split):
    the run that stays is the one starting in the series' start year when the series holds single issues, else the
    earliest; every other run moves by ``series_id`` to a series of its own (``organizer.own_series`` for collected
    editions, ``_issue_target`` for a run with single issues), its start year locked. Comics in no run stay.
    0.63 (one click applies, Undo takes it back): a run that cannot be applied is appended to ``skipped``
    ({"name", "year", "comic_ids", "reason"}) instead of being dropped silently, and the result carries ``log``:
    the series before/after (``LOG_FIELDS``), the targets it made or changed and every comic moved, for
    ``undo_groups``."""
    from .library import cleanup_empty_series, holds_issues
    from .organizer import own_series
    from .run_info import dumps, start_and_info

    from . import series_rules

    skipped = skipped if skipped is not None else []
    if not series_rules.splittable(series, True):
        raise ValueError(PINNED)
    mine = {c.id: c for c in db.scalars(select(Comic).where(Comic.series_id == series.id))}
    runs = []
    for g in groups:
        asked = [i for i in g.get("comic_ids") or [] if isinstance(i, int)]
        here = [i for i in asked if i in mine]
        gone = [i for i in asked if i not in mine]
        if gone:
            skipped.append({"name": g.get("name"), "year": g.get("year"), "comic_ids": gone, "reason": SKIP_GONE})
        if not here:
            continue
        if not g.get("year"):
            skipped.append({"name": g.get("name"), "year": None, "comic_ids": here, "reason": SKIP_NO_YEAR})
            continue
        # 0.66 (a run's year is its first TPB's year): a run of collected editions only starts with its first edition; the
        # AI's year stays as information (``services/run_info.py``)
        year, info = start_and_info(g["year"], [mine[i].format for i in here], [mine[i].year for i in here],
                                    name=g.get("name"), collects=g.get("collects"))
        runs.append({"year": year or g["year"], "name": g.get("name"), "comic_ids": here, "info": info})
    if len(runs) < 2:
        raise ValueError(NOTHING)
    if holds_issues(db, series) and series.year and any(abs(r["year"] - series.year) <= 1 for r in runs):
        stays = min(runs, key=lambda r: (abs(r["year"] - series.year), r["year"]))
    else:
        stays = min(runs, key=lambda r: r["year"])
    made, moved = [], []
    log = {"source": {"id": series.id, "library_id": series.library_id, "before": _fields(series)}, "targets": [],
           "moves": []}
    targets: dict[int, dict] = {}
    key = _base_key(series)
    for run in runs:
        if run is stays:
            continue
        comics = [mine[i] for i in run["comic_ids"]]
        before_ids = set(db.scalars(select(Series.id).where(Series.library_id == series.library_id)))
        if any(c.format not in VOLUME_FORMATS for c in comics):
            hits = _issue_hits(db, series, key, {"year": run["year"], "cv_volume_id": None})
            existing = min(hits, key=lambda s: s.id) if hits else None
            snap = _fields(existing) if existing is not None else None
            target = _issue_target(db, series, key, {"year": run["year"], "cv_volume_id": None})
        else:
            target, new_key = own_series(db, series.library_id, key, run["year"])
            if target is not None and target.id == series.id:
                skipped.append({"name": run["name"], "year": run["year"], "comic_ids": run["comic_ids"],
                                "reason": SKIP_OWN})
                continue
            snap = _fields(target) if target is not None else None
            if target is None:
                target = Series(library_id=series.library_id, key=new_key, name=series.name, year=run["year"],
                                publisher_id=series.publisher_id, year_locked=True)
                db.add(target)
                db.flush()
            series_rules.lock_year(target, None, series_rules.OWNER)
            if target.year is None:
                target.year = run["year"]
        if run["info"] and not target.run_info_json:
            target.run_info_json = dumps(run["info"])  # 0.66: when the issues it collects came out
        if target.id not in targets:
            targets[target.id] = {"id": target.id, "created": target.id not in before_ids, "before": snap}
        for comic in comics:
            log["moves"].append([comic.id, series.id, target.id])
            comic.series_id = target.id
            moved.append(comic.id)
        made.append({"id": target.id, "name": target.name, "year": target.year, "count": len(comics)})
    if stays["info"] and not series.run_info_json:
        series.run_info_json = dumps(stays["info"])  # the run that stays: its information too
    db.flush()
    for entry in targets.values():
        target = db.get(Series, entry["id"])
        entry["after"] = _fields(target) if target is not None else None
        log["targets"].append(entry)
    cleanup_empty_series(db)
    log["source"]["after"] = _fields(series) if db.get(Series, series.id) is not None else None
    log["stays"] = {"name": series.name, "year": series.year, "count": len(stays["comic_ids"])}
    return {"series": made, "comic_ids": moved, "log": log}


ALREADY_UNDONE = "This change was undone already"
KEY_TAKEN = "A series with the old name was created since: the change cannot be undone"
NOT_BACK = "Moved to another series since"
GONE = "No longer in the library"


def undo_groups(db: Session, log: dict) -> dict:
    """0.63: takes an ``apply_groups`` split back as one step: every moved comic still in the series it was moved to
    goes back to the series it left (the series is made again under its old id and key when it is gone), the
    targets the split changed get their fields back (only the fields nothing changed since), the series it made
    disappear when they are empty again (``cleanup_empty_series``). A comic moved elsewhere since stays where it is
    and is listed in ``not_back`` with the reason."""
    from .library import cleanup_empty_series

    src = log["source"]
    source = db.get(Series, src["id"])
    if source is None:
        before = {k: v for k, v in (src.get("before") or {}).items() if k in LOG_FIELDS}
        library_id = src.get("library_id")
        if library_id is None or db.scalar(select(Series.id).where(Series.library_id == library_id,
                                                                   Series.key == before.get("key"))):
            raise ValueError(KEY_TAKEN)
        source = Series(id=src["id"], library_id=library_id, **before)
        db.add(source)
        db.flush()
    back, not_back = [], []
    for cid, from_id, to_id in log.get("moves") or []:
        comic = db.get(Comic, cid)
        if comic is None:
            not_back.append({"id": cid, "reason": GONE})
        elif comic.series_id != to_id:
            not_back.append({"id": cid, "reason": NOT_BACK})
        else:
            comic.series_id = source.id
            back.append(cid)
    _restore(source, src.get("before"), src.get("after"))
    for entry in log.get("targets") or []:
        target = db.get(Series, entry["id"])
        if target is not None and not entry.get("created"):
            _restore(target, entry.get("before"), entry.get("after"))
    db.flush()
    cleanup_empty_series(db)
    db.flush()
    return {"source_id": source.id, "comic_ids": back, "back": len(back), "not_back": not_back}


def _restore(series: Series, before: dict | None, after: dict | None) -> None:
    """The fields the split changed, back to their value before it, unless something changed them since."""
    if not before or not after:
        return
    for field in LOG_FIELDS:
        if field in before and field in after and before[field] != after[field] \
                and getattr(series, field) == after[field]:
            setattr(series, field, before[field])


def locked_write(db: Session, work, wait: float | None):
    """``work(db)`` under DUMP_LOCK with user priority (a scan or an accept may assign the same comics): the database
    first, the sidecars after the commit, then the ComicInfo.xml queue (``api.library._series_write`` and the
    0.63 one-click AI split). Returns ``work``'s dict without ``comic_ids``, or None when the lock did not come
    within ``wait`` seconds; LookupError / ValueError from ``work`` roll back and propagate."""
    from pathlib import Path

    from .. import jobs
    from ..locks import DUMP_LOCK, acquire_for_owner
    from .library import save_sidecar

    if not acquire_for_owner(wait):
        return None
    try:
        # 0.45: rows loaded before the lock may be stale (a merge that held it deleted the source meanwhile)
        db.expire_all()
        try:
            out = work(db)
        except (LookupError, ValueError):
            db.rollback()
            raise
        db.commit()
        # 0.46: read again, not the rows of the work above: a trash job on the fast lane (FILES_LOCK only)
        # may have moved one meanwhile, and a sidecar written at its old place would be a stray next to nothing
        fresh = db.scalars(select(Comic).where(Comic.id.in_(out["comic_ids"]), Comic.missing.is_(False))
                           .execution_options(populate_existing=True))
        for comic in fresh:
            if Path(comic.path).exists():
                save_sidecar(db, comic)
    finally:
        DUMP_LOCK.release()
    jobs.queue_comicinfo(out.pop("comic_ids"))
    return out


def _issue_target(db: Session, series: Series, key: str, group: dict) -> Series:
    """The series a moved run of single issues goes to: a series of this name starting that year (with that
    ComicVine volume, or none) that holds no collected editions only, else a new ``key@year`` (``-2``, ... when
    taken). Its year is locked: the user's split decided it."""
    year, cv = group["year"], group.get("cv_volume_id")
    hits = _issue_hits(db, series, key, group)
    target = min(hits, key=lambda s: s.id) if hits else None
    if target is None:
        taken = set(db.scalars(select(Series.key).where(Series.library_id == series.library_id,
                                                         Series.key.like(key + "@%"))))
        new_key, n = f"{key}@{year}", 2
        while new_key in taken:
            new_key, n = f"{key}@{year}-{n}", n + 1
        target = Series(library_id=series.library_id, key=new_key, name=series.name, year=year,
                        publisher_id=series.publisher_id)
        db.add(target)
        db.flush()
    from . import series_rules

    series_rules.lock_year(target, None, series_rules.OWNER)
    if cv and not target.cv_volume_id:
        target.cv_volume_id = cv
    return target


def _issue_hits(db: Session, series: Series, key: str, group: dict) -> list[Series]:
    """Series of this name starting in the run's year (with its ComicVine volume, or none) a moved run of single
    issues may join. 0.45: never one holding collected editions only (``library._collected_only``; an empty
    one may be joined): otherwise issues of 2019 could go into the rule-locked TPB series ``key@2019``, its lock would
    turn the user's and the next TPB of that run would get ``key@2019-2``."""
    from sqlalchemy import or_

    from .library import _collected_only

    year, cv = group["year"], group.get("cv_volume_id")
    return [s for s in db.scalars(select(Series).where(
        Series.library_id == series.library_id, Series.id != series.id,
        or_(Series.key == key, Series.key.like(key + "@%")), Series.year == year))
        if (not cv or s.cv_volume_id in (None, cv)) and not (_collected_only(db, s) and _holds_comics(db, s))]


def _holds_comics(db: Session, series: Series) -> bool:
    return db.scalar(select(Comic.id).where(Comic.series_id == series.id).limit(1)) is not None
