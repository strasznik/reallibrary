"""0.42: "Merge series" (user's action on the series page). Two series that are one (a series split by a wrong
ComicVine match into "X" and "X@2014", or the same books under two names) become one: every comic of the source,
specials and trashed ones included, goes to the target by its ``series_id`` (never through ``_pick_run``, which
split them in the first place), with the target's name. The target keeps its name, ComicVine link and description
and becomes pinned (``Series.name_locked``), so scans, ComicVine and the Dump do not split it again. A target
without a ComicVine link does not take the source's: two runs the user merged must not inherit a one-book
ComicVine series. Database and sidecars only: no file moves (the folder follows on the next tidy-up), reading
progress untouched. Files of the source's name that come later go to the target as well (``merged_names``).
The merge is logged (``SeriesMerge``) and can be undone once: the source comes back as it was, under
its old id and key, with the comics that are still in the target."""

import json
import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Comic, Series, SeriesMerge, VariantCover, utcnow
from . import merged_names, series_row, series_rules

log = logging.getLogger(__name__)

SAME_SERIES = "Pick another series to merge into"
OTHER_LIBRARY = "Series of different libraries cannot be merged"
ALREADY_UNDONE = "This merge was undone already"
KEY_TAKEN = "A series with the old name was created since: the merge cannot be undone"
NOTHING_BACK = "The comics of this merge are no longer in the series: nothing to undo"

# ``source_json`` is the source's whole row (``series_row.values``; a part of it in older merges), and with it:
FILLED = "_target_filled"  # 0.45: in source_json, the target's fields the merge filled (undo clears them again)
JOIN = "_join"  # 0.46: in source_json, a "Join runs" merge (it pins like a merge)
REREAD = "_reread"  # in source_json, what the comics were before a merge that read them anew ({id: values})
OWN = "_own_place"  # 0.90: in source_json, the source's notes folder that became the target's (``own_files.rehome``)


def base_key(key: str) -> str:
    """"ghostrider@2019-2" -> "ghostrider": the name every run of a series shares."""
    return (key or "").split("@", 1)[0]


def _author_hits(db: Session, series: Series, query: str, seen: set[int], limit: int) -> dict[int, str]:
    """0.46: series of the library one of whose comics names a writer or artist (the
    roles ``series_brief`` shows) matching ``query``: every word of the query starts a word of the name (folded like
    the author page: case, diacritics, dots), so "Duggan" and "gerry dug" find "Gerry Duggan". One query: SQL LIKE
    on the words prefilters ``creators_json``, the name decides in Python. series id -> the name that matched."""
    from sqlalchemy import or_

    from .authors import _prefilter, name_words
    from .library import ARTIST_ROLES, WRITER_ROLES, _creators

    words = name_words(query)
    terms = _prefilter(query)
    if not words or not terms:
        return {}
    hits: dict[int, str] = {}
    rows = db.execute(select(Comic.series_id, Comic.creators_json).where(
        Comic.series_id.is_not(None), Comic.series_id.not_in(seen), Comic.missing.is_(False),
        Comic.trashed.is_(False), Comic.book_id.is_(None), Comic.creators_json.is_not(None), or_(*terms),
        Comic.series_id.in_(select(Series.id).where(Series.library_id == series.library_id))))
    for sid, text in rows:
        if sid in hits:
            continue
        creators = _creators(text)
        for role in WRITER_ROLES + ARTIST_ROLES:
            for name in creators.get(role) or []:
                have = name_words(name) if isinstance(name, str) else []
                if have and all(any(h.startswith(w) for h in have) for w in words):
                    hits[sid] = name
                    break
            if sid in hits:
                break
        if len(hits) >= limit:
            break
    return hits


def candidates(db: Session, series: Series, query: str = "", limit: int = 40, *, with_self: bool = False) -> list[dict]:
    """Series to merge ``series`` into: the other runs of its name first (keys ``key`` / ``key@...``), then, with a
    query, any series of the library whose name holds it or (0.46) one of whose comics' writers or artists matches
    it (``author``: the name that matched). 0.45: ``with_self`` lists ``series`` itself first (``self``: true), for
    the dialog that merges several series at once. A fixed number of queries whatever the list's length."""
    from sqlalchemy import or_

    from .filename_parser import series_key

    base = base_key(series.key)
    runs = list(db.scalars(select(Series).where(
        Series.library_id == series.library_id, Series.id != series.id,
        or_(Series.key == base, Series.key.like(base + "@%"))).order_by(Series.year, Series.id)))
    out = ([series] if with_self else []) + runs
    q = (query or "").strip()
    by_author: dict[int, str] = {}
    if q:
        from . import item_search

        seen = {s.id for s in out} | {series.id}
        folded = series_key(q)
        rows = list(db.scalars(select(Series).where(
            Series.library_id == series.library_id, Series.id.not_in(seen),
            # 0.46: "%" and "_" typed by the user are plain characters, never LIKE wildcards
            or_(Series.name.icontains(q, autoescape=True),
                Series.key.contains(folded, autoescape=True) if folded else Series.id < 0,
                item_search.id_in(Series.id, item_search.find(db, q, {series.library_id}).named)))
            .order_by(Series.name, Series.year).limit(limit)))
        seen |= {s.id for s in rows}
        by_author = _author_hits(db, series, q, seen, limit)
        if by_author:
            rows += sorted(db.scalars(select(Series).where(Series.id.in_(list(by_author)))),
                           key=lambda s: ((s.name or "").casefold(), s.year or 0, s.id))
        out += rows
    out = out[:limit + (1 if with_self else 0)]
    # 0.45: "Name (start year) · #id · N comics", main authors, marks: a fixed number of queries for the whole list
    from .series_brief import briefs

    found = briefs(db, [s.id for s in out], series=out)
    return [found[s.id] | {"same_name": s in runs or s.id == series.id, "self": s.id == series.id}
            | ({"author": by_author[s.id]} if s.id in by_author else {}) for s in out]


def merge(db: Session, source: Series, target: Series, *, by: str | None = None, join: bool = False,
          topic: str | None = None) -> dict:
    """Moves everything of ``source`` into ``target`` and deletes ``source``. ``topic``: the source is a part of the
    magazine ``target`` filed beside it ("<Title> Extra"): its files become specials or issues of it
    (``magazines.into_magazine``). ValueError with the reason when the two cannot be merged. The caller commits, then writes the sidecars and queues ComicInfo.xml for
    ``comic_ids``. 0.46 (a merge stays until the user separates it): a
    "Join runs" (``join``, recorded as JOIN for the wording) pins the target exactly like a merge; only the user's
    Undo, "Split by runs" or own edits take it apart."""
    from .library import cleanup_empty_series

    if source.id == target.id:
        raise ValueError(SAME_SERIES)
    if source.library_id != target.library_id:
        raise ValueError(OTHER_LIBRARY)
    snapshot = series_row.values(source)
    comics = list(db.scalars(select(Comic).where(Comic.series_id == source.id).order_by(Comic.id)))
    moved = []
    for comic in comics:
        moved.append([comic.id, comic.series_name])
        comic.series_id = target.id
        comic.series_name = target.name
    if topic is not None:
        from .magazines import into_magazine

        snapshot[REREAD] = {str(c.id): into_magazine(c, target.name, topic) for c in comics}
    variants = list(db.scalars(select(VariantCover).where(VariantCover.series_id == source.id)))
    for v in variants:
        v.series_id = target.id  # database only: the files follow on the next tidy-up (variants.follow)
    filled = {}
    if not target.publisher_id and source.publisher_id:
        target.publisher_id = filled["publisher_id"] = source.publisher_id
    if target.year is None and source.year:
        target.year = filled["year"] = source.year  # 0.44: the merged series keeps the target's start year
    if target.book_total is None and source.book_total:  # how many volumes the cycle has, and who said so
        target.book_total = filled["book_total"] = source.book_total
        target.book_total_source = source.book_total_source
    if filled:
        snapshot[FILLED] = filled
    if join:
        snapshot[JOIN] = True
    from . import own_files

    own_place = own_files.rehome(db, own_files.KIND_SERIES, source.id, target.id)  # 0.90: the notes go along
    from . import queue

    if places := queue.series_places(db, source.id, target.id):
        snapshot[queue.PLACES] = places
        queue.rehome_series(db, source.id, target.id)  # the read-later queue and favourites go along
    if own_place == "rekeyed":  # an undo gives them back while they were not moved or joined since
        snapshot[OWN] = own_files.place_path(db, own_files.KIND_SERIES, target.id)
    was_locked = bool(target.name_locked)
    # pinned: scans, ComicVine and the Dump keep the comics here (a user's pin stays the user's)
    series_rules.lock_name(target, series_rules.MERGE)
    row = SeriesMerge(library_id=target.library_id, source_id=source.id, target_id=target.id,
                      source_json=json.dumps(snapshot, ensure_ascii=False), comics_json=json.dumps(moved),
                      variants_json=json.dumps([v.id for v in variants]), target_was_locked=was_locked,
                      comics=len(comics), by=by)
    db.add(row)
    db.flush()
    cleanup_empty_series(db)
    db.flush()
    merged_names.ask_again(db, row.library_id, merged_names.leading_to(db, target.id))
    log.info("Series merged: %s (id %s, key %s) into %s (id %s, key %s), %d comics, %d variant covers, merge %s, by %s",
             snapshot["name"], source.id, snapshot["key"], target.name, target.id, target.key, len(comics),
             len(variants), row.id, by)
    return {"merge_id": row.id, "target_id": target.id, "source_id": row.source_id, "moved": len(comics),
            "comic_ids": [c.id for c in comics]}


MAX_SOURCES = 50
NO_SOURCES = "Tick at least one series to merge"
TOO_MANY = "At most 50 series can be merged at once"
NOT_FOUND = "Series not found"


def is_join(db: Session, target: Series, source_ids) -> bool:
    """0.46: the sources are runs "Join runs" offers to join into ``target`` (``run_join.plan``)."""
    from .run_join import plan

    found = plan(db, target)
    if found is None or found["target_id"] != target.id:
        return False
    return set(int(i) for i in source_ids) - {target.id} <= set(found["source_ids"])


MERGE, JOIN_KIND = "merge", "join"


def is_join_kind(db: Session, target: Series, source_ids, kind: str | None) -> bool:
    """0.46: what the user pressed, for the record (JOIN) and the wording; both pin the target. ``kind`` "merge"
    (the Merge dialog) is a merge, even when the series happen to be the runs "Join runs" would join; "join" (the
    dialog opened by "Join runs") is a join when the sources are runs ``run_join`` joins into this target, else a
    merge. No ``kind`` (a script, an older page): told apart by ``is_join``."""
    if kind == MERGE:
        return False
    return is_join(db, target, source_ids)


def merge_many(db: Session, target: Series, source_ids: list[int], *, by: str | None = None,
               kind: str | None = None) -> dict:
    """0.45: several series into one target in one action. Every source is its own merge (one
    ``SeriesMerge`` row, committed alone, so each keeps its own undo); a source that cannot be merged is reported
    and the others go on. The caller holds DUMP_LOCK; sidecars are written here after each commit, ComicInfo.xml
    is the caller's (``comic_ids``). ``kind``: see ``is_join_kind``."""
    from .library import save_sidecar

    ids = list(dict.fromkeys(int(i) for i in source_ids if int(i) != target.id))
    if not ids:
        raise ValueError(NO_SOURCES)
    if len(ids) > MAX_SOURCES:
        raise ValueError(TOO_MANY)
    target_id = target.id
    join = is_join_kind(db, target, ids, kind)  # recorded only: a join pins like a merge
    merges, failed, comic_ids = [], [], []
    for sid in ids:
        source, target = db.get(Series, sid), db.get(Series, target_id)
        if source is None:
            failed.append({"source_id": sid, "name": None, "year": None, "error": NOT_FOUND})
            continue
        name, year = source.name, source.year
        try:
            out = merge(db, source, target, by=by, join=join)
        except ValueError as exc:
            db.rollback()
            failed.append({"source_id": sid, "name": name, "year": year, "error": str(exc)})
            continue
        db.commit()
        for comic in db.scalars(select(Comic).where(Comic.id.in_(out["comic_ids"]))):
            save_sidecar(db, comic)
        db.commit()
        comic_ids += out["comic_ids"]
        merges.append({"merge_id": out["merge_id"], "source_id": sid, "name": name, "year": year,
                       "moved": out["moved"]})
    return {"target_id": target_id, "merges": merges, "failed": failed,
            "moved": sum(m["moved"] for m in merges), "comic_ids": comic_ids}


REREAD_DAYS = 30  # how long the library's page keeps the Undo of a join


def reread_merges(db: Session, library_id: int) -> list[dict]:
    """The joins of magazines (``topic``) of the last ``REREAD_DAYS`` that can still be undone, newest first."""
    rows = db.scalars(select(SeriesMerge).where(
        SeriesMerge.library_id == library_id, SeriesMerge.undone_at.is_(None),
        SeriesMerge.created_at >= utcnow() - timedelta(days=REREAD_DAYS)).order_by(SeriesMerge.id.desc()))
    out = []
    for row in rows:
        source = json.loads(row.source_json)
        target = db.get(Series, row.target_id)
        if REREAD in source and target is not None:
            out.append({"merge_id": row.id, "source": source["name"], "target": target.name})
    return out


def undo(db: Session, merge_id: int, *, by: str | None = None) -> dict:
    """Takes one merge back: the source series comes back as it was (``series_row``: its old id when free, its places in
    the favourites and read-later queues) with the comics of the merge that are still in the target, their old series
    names and the variant covers. ValueError with the reason."""
    from . import queue

    row = db.get(SeriesMerge, merge_id)
    if row is None:
        raise LookupError("Merge not found")
    if row.undone_at is not None:
        raise ValueError(ALREADY_UNDONE)
    snapshot = json.loads(row.source_json)
    filled = snapshot.pop(FILLED, None) or {}  # merges before 0.45 did not record it
    snapshot.pop(JOIN, None)
    own_path = snapshot.pop(OWN, None)
    was = snapshot.pop(REREAD, None) or {}
    if db.scalar(select(Series.id).where(Series.library_id == row.library_id, Series.key == snapshot["key"])):
        raise ValueError(KEY_TAKEN)
    entries = [(cid, name) for cid, name in json.loads(row.comics_json or "[]")]
    back = [c for c in (db.get(Comic, cid) for cid, _ in entries) if c is not None and c.series_id == row.target_id]
    if not back:
        raise ValueError(NOTHING_BACK)
    source = series_row.revive(db, row.library_id, snapshot, row.source_id)
    db.add(source)
    db.flush()
    queue.give_places(db, {source.id: snapshot.get(queue.PLACES)}, row.target_id, undone=row)
    named = merged_names.leading_to(db, row.target_id)  # (the merge still among them)
    names = dict(entries)
    for comic in back:
        comic.series_id = source.id
        comic.series_name = names.get(comic.id) or comic.series_name
        for field, value in (was.get(str(comic.id)) or {}).items():
            setattr(comic, field, value)
    for vid in json.loads(row.variants_json or "[]"):
        v = db.get(VariantCover, vid)
        if v is not None and v.series_id == row.target_id:
            v.series_id = source.id
    if own_path:  # 0.90: notes the merge handed over untouched since go back (joined ones stay: one text now)
        from . import own_files

        if own_files.place_path(db, own_files.KIND_SERIES, row.target_id) == own_path:
            own_files.rehome(db, own_files.KIND_SERIES, row.target_id, source.id)
    target = db.get(Series, row.target_id)
    # 0.45: the pin goes with the last active merge into the target, and only when a merge set it and the
    # user did not pin it since (before: undoing the first of several merges into one series unpinned it).
    # 0.46: an active join counts like a merge (it pins too)
    others = db.scalar(select(SeriesMerge.id).where(SeriesMerge.target_id == row.target_id, SeriesMerge.id != row.id,
                                                    SeriesMerge.undone_at.is_(None)).limit(1))
    if target is not None and others is None:
        series_rules.unlock_name(target, series_rules.MERGE)
    for field, value in filled.items():  # 0.45: what the merge filled in the target, unless changed since
        if target is not None and field in ("year", "publisher_id", "book_total") and getattr(target, field) == value:
            setattr(target, field, None)
            if field == "book_total":
                target.book_total_source = None
    row.undone_at = utcnow()
    db.flush()
    merged_names.ask_again(db, row.library_id, named)
    log.info("Series merge %s undone: %s (id %s) back with %d comics, by %s", row.id, source.name, source.id,
             len(back), by)
    return {"merge_id": row.id, "source_id": source.id, "target_id": row.target_id, "moved": len(back),
            "comic_ids": [c.id for c in back]}
