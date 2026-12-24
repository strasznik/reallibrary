"""0.46: one "who decided" model for a series' name, start year and membership.

Before 0.46 five flags overlapped (``Series.name_locked``/``name_locked_by``, ``year_locked``/``year_locked_by``, the
Dump frame's ``run_year``/``run_own``, the comic's locked ``series_name``) and every action read them its own way:
"Split by runs" refused a series the run rule had locked, "Join runs" pinned its target (a merge pin), a user's
start year on a frame of single issues relabelled a run of TPBs the rule had made, and a comic whose series name the
user typed could still be moved by its ComicVine volume. The columns stay; this module is the one place that reads
and writes them.

Who decided, strongest first (``RANK``):

* ``owner`` - a user renamed the series, set a start year (Dump "Start year", an applied AI run split), split it
  ("Split by runs"), or typed the comic's series name (``comic_held``);
* ``merge`` - a "Merge series" pinned the target's name (the undo of the last active merge into it unpins it);
* ``rule`` - the run rule made a run of collected editions a series of its own on accept (``own_year``);
* nobody (automatic).

Every action asks here:

* automatic paths (rescan, ComicVine/AI match, trash restore, variants) never move a comic out of a series with
  any lock (``holds``) or a comic a user put there (``comic_held``), and never change a locked start year or the one of
  a series a user named or merged into (``year_free``); a merged series gets no ComicVine volume either (``merged``);
* a Dump accept files into the run its frame showed and may set a rule lock (``lock_year(..., RULE)``) or, with the
  user's start year, an ``owner`` lock (over a rule lock: the user confirmed that run's year);
* "Join runs" and the series page's hints ("Split by runs", "Join runs") work on series nobody above the rule
  decided (``splittable``/``joinable``): a rule lock never blocks them, a merge pin or anything a user set does,
  so a series a user merged or joined is never offered again on its own;
* "Split by runs" opened by a user (``splittable(series, by_owner=True)``) may also take apart a series a merge
  or a join pinned (a merge stays until the user separates it: Undo, a
  split or the user's own edits separate it); never one a user pinned or year-locked;
* "Merge series" and a user's series-name edit of a comic may do anything; a "Join runs" is a merge and pins the
  target the same way (0.46's "a join pins nothing" is reversed): MERGE rank, so the
  undo of the last active merge or join into it unpins it, as for a merge.

A lock is only ever raised by an equal or stronger decider (``lock_name``/``lock_year``) and only removed by the
one who set it (``unlock_name``).
"""

from sqlalchemy import and_, func, select

from ..models import LOCK_MERGE, LOCK_OWNER, LOCK_RULE, Series, SeriesMerge

OWNER, MERGE, RULE = LOCK_OWNER, LOCK_MERGE, LOCK_RULE
RANK = {None: 0, RULE: 1, MERGE: 2, OWNER: 3}


def name_by(series) -> str | None:
    """Who pinned the name (a lock without a recorded decider is a user's, as before 0.45)."""
    return (series.name_locked_by or OWNER) if series is not None and series.name_locked else None


def year_by(series) -> str | None:
    """Who locked the start year."""
    return (series.year_locked_by or OWNER) if series is not None and series.year_locked else None


def decided_by(series) -> str | None:
    """The strongest decider of the series' name or year (None: automatic)."""
    return max((name_by(series), year_by(series)), key=lambda by: RANK[by])


def holds(series) -> bool:
    """Automatic paths keep the series' comics where they are (any lock)."""
    return decided_by(series) is not None


def year_free(series) -> bool:
    """An automatic path (a file's year, a ComicVine start year) may change the series' start year: nobody locked it,
    and no user named the series or merged others into it (an empty year is filled all the same)."""
    return year_by(series) is None and (series.year is None or not users(series))


def users(series) -> bool:
    """A user named the series or merged others into it: its year, its ComicVine volume and that volume's issue count
    are part of that decision, whatever volume one of its comics is matched to later."""
    return RANK[name_by(series)] >= RANK[MERGE]


def merged(db, series) -> bool:
    """A merge or a join into the series is active: its comics are of several ComicVine volumes, none is linked to it by
    itself. (A series a user only renamed may still get its first link.)"""
    if name_by(series) == MERGE:
        return True
    return series.id is not None and db.scalar(select(SeriesMerge.id).where(
        SeriesMerge.target_id == series.id, SeriesMerge.undone_at.is_(None)).limit(1)) is not None


def wants_description(series) -> bool:
    """An automatic path (ComicVine, the ISBN catalogues, the only comic's text) may write the series' description: it
    has none, and the user did not clear it. The series editor and its "Describe" buttons are the user's own asking."""
    return not (series.description or "").strip() and series.description_source != OWNER


def wanting_description():
    """``wants_description`` for a query (a text of blanks aside)."""
    return and_(Series.description.is_(None), func.coalesce(Series.description_source, "") != OWNER)


def splittable(series, by_owner: bool = False) -> bool:
    """"Split by runs" may work on it: nobody above the run rule decided it (the hint), or, opened by a user,
    nobody above a merge (a merged or joined series is the user's to separate)."""
    return RANK[decided_by(series)] <= RANK[MERGE if by_owner else RULE]


def joinable(series) -> bool:
    """"Join runs" may take it in: the same test as a split (a rule lock does not count)."""
    return splittable(series)


def comic_held(comic) -> bool:
    """A user typed the comic's series name (a locked ``series_name``): automatic paths keep it in its series."""
    from .library import locked_fields

    return "series_name" in locked_fields(comic)


def lock_name(series, by: str) -> bool:
    """Pins the name for ``by`` unless a stronger decider pinned it. Returns whether ``by`` holds it now."""
    if RANK[by] < RANK[name_by(series)]:
        return False
    series.name_locked, series.name_locked_by = True, by
    return True


def unlock_name(series, by: str) -> bool:
    """Unpins the name only when ``by`` pinned it."""
    if name_by(series) != by:
        return False
    series.name_locked, series.name_locked_by = False, None
    return True


def lock_year(series, year: int | None, by: str) -> bool:
    """Locks the start year (``year``, when given) for ``by`` unless a stronger decider locked it. Returns whether
    it did."""
    if RANK[by] < RANK[year_by(series)]:
        return False
    if year is not None:
        series.year = year
    series.year_locked, series.year_locked_by = True, by
    return True


YEAR_HINT_SLACK = 3  # library.ORDER_SLACK: a run's first volume may be dated a few years after the run began


def year_hint(year: int | None, comics) -> dict | None:
    """0.46 (e.g. key ``key@2012``, year 2012, holding v03/v04 of 2018): nothing changes a
    series' start year by itself; the series page offers a fix instead. ``comics``: (number_value, year) of its
    listed comics (no specials). A hint when the start year is later than every comic's year, or earlier than every
    comic's year by more than YEAR_HINT_SLACK: {"from", "to" (the comics' years), "year" (the year of the earliest
    numbered volume, else of the first comic)}; else None."""
    years = [y for _, y in comics if y]
    if year is None or not years:
        return None
    first, last = min(years), max(years)
    if first - YEAR_HINT_SLACK <= year <= last:
        return None
    numbered = [(n, y) for n, y in comics if y and n is not None]
    fix = min(numbered)[1] if numbered else first
    return {"from": first, "to": last, "year": fix} if fix != year else None


def year_hint_hidden(series) -> bool:
    """The hint is not shown on its own on a series a user merged or joined (a merge pin), whose start year a
    user set (the user decided it), or that is linked to a ComicVine volume (its year is the volume's start year
    on purpose; reprints are dated later, which is common); the series page's "Check the
    start year" still shows it."""
    return name_by(series) == MERGE or year_by(series) == OWNER or bool(series.cv_volume_id)


def counts(db) -> dict:
    """{"name:<by>": n, "year:<by>": n} over every series (Diagnostics, the migration's log line)."""
    from sqlalchemy import func, select

    from ..models import Series

    out: dict[str, int] = {}
    for locked, by, n in db.execute(select(Series.name_locked, Series.name_locked_by, func.count(Series.id))
                                    .group_by(Series.name_locked, Series.name_locked_by)):
        if locked:
            out[f"name:{by or OWNER}"] = out.get(f"name:{by or OWNER}", 0) + n
    for locked, by, n in db.execute(select(Series.year_locked, Series.year_locked_by, func.count(Series.id))
                                    .group_by(Series.year_locked, Series.year_locked_by)):
        if locked:
            out[f"year:{by or OWNER}"] = out.get(f"year:{by or OWNER}", 0) + n
    return out
