"""0.45: wherever a series is shown to be picked or merged (the Merge dialog and its search, "Join runs",
the run-split preview, the AI split panel, the Dump "already in the library / New series" line, the comic page's
series link, the series page header) it is named "Name (start year) · #id · N comics" with its main author(s), its
ComicVine volume and "pinned" / "year locked" marks. ``briefs`` gives that for many series from stored data in a
fixed number of queries (the series rows, one grouped count, one query for the comics' creators), never one per
series: the Merge dialog lists many."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Comic, Series
from .library import main_authors

CHUNK = 900  # SQLite's bound-parameter limit stays far away


def _visible():
    return (Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None))


def briefs(db: Session, ids, *, series: list[Series] | None = None) -> dict[int, dict]:
    """series id -> {id, name, year, key, comics, cv_volume_id, name_locked, year_locked, year_locked_by,
    authors (the 1-2 main ones), authors_all}. ``series``: rows the caller has already (not read again)."""
    want = sorted({int(i) for i in ids if i})
    if not want:
        return {}
    rows = {s.id: s for s in (series or []) if s.id in want}
    missing = [i for i in want if i not in rows]
    for n in range(0, len(missing), CHUNK):
        rows.update({s.id: s for s in db.scalars(select(Series).where(Series.id.in_(missing[n:n + CHUNK])))})
    found = sorted(rows)
    counts: dict[int, int] = {}
    creators: dict[int, list[str | None]] = {}
    for n in range(0, len(found), CHUNK):
        part = found[n:n + CHUNK]
        counts.update(dict(db.execute(select(Comic.series_id, func.count()).where(
            Comic.series_id.in_(part), *_visible()).group_by(Comic.series_id)).all()))
        for sid, text in db.execute(select(Comic.series_id, Comic.creators_json).where(
                Comic.series_id.in_(part), Comic.creators_json.is_not(None), *_visible())):
            creators.setdefault(sid, []).append(text)
    out = {}
    for sid in found:
        s = rows[sid]
        main, every = main_authors(creators.get(sid, []))
        out[sid] = {"id": s.id, "name": s.name, "year": s.year, "key": s.key, "comics": counts.get(sid, 0),
                    "cv_volume_id": s.cv_volume_id, "name_locked": bool(s.name_locked),
                    "year_locked": bool(s.year_locked), "year_locked_by": s.year_locked_by if s.year_locked else None,
                    "authors": main, "authors_all": every}
    return out


def brief(db: Session, series_id: int | None) -> dict | None:
    return briefs(db, [series_id]).get(series_id) if series_id else None


def from_comics(series: Series, comics: list) -> dict:
    """The same for a series whose comics are loaded already (the series page): no query."""
    main, every = main_authors([c.creators_json for c in comics])
    return {"id": series.id, "name": series.name, "year": series.year, "key": series.key, "comics": len(comics),
            "cv_volume_id": series.cv_volume_id, "name_locked": bool(series.name_locked),
            "year_locked": bool(series.year_locked),
            "year_locked_by": series.year_locked_by if series.year_locked else None,
            "authors": main, "authors_all": every}


def attach(db: Session, entries: list[dict | None]) -> None:
    """Adds the brief's fields to dicts that name a series by ``id`` (kept fields win; the dicts are replaced in
    place in ``entries``, never changed: they may be cached)."""
    found = briefs(db, [e["id"] for e in entries if e and e.get("id")])
    for n, e in enumerate(entries):
        if e and e.get("id") in found:
            entries[n] = found[e["id"]] | e



def same_labels(db: Session, series_list) -> set[int]:
    """0.46 (e.g. two "Venom" series): ids of the listed series whose "Name (year)" another series of the same library shows
    too, so the card and the series header add " · #id". One grouped query for the libraries involved."""
    libs = {s.library_id for s in series_list}
    if not libs:
        return set()
    label = (Series.library_id, func.lower(Series.name), func.coalesce(Series.year, 0))
    clashes = {(lib, name, year) for lib, name, year in db.execute(
        select(*label).where(Series.library_id.in_(libs)).group_by(*label).having(func.count(Series.id) > 1))}
    return {s.id for s in series_list if (s.library_id, (s.name or "").lower(), s.year or 0) in clashes}
