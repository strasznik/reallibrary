"""A merge covers the files that come later. "Example Hero Returns" merged into "Example Hero": the next issue named
"Example Hero Returns" goes to "Example Hero" too, instead of starting the merged series again (which would also block
the merge's Undo, ``series_merge.KEY_TAKEN``).

``home`` is asked where an automatic path or the Dump looks for a file's series: does an active merge (``SeriesMerge``,
not undone) hold a series of this name that would have taken the file, were it still there? The years decide as they
do between runs of one name (``library._pick_run``): a later, different series of the same name starts its own. The
Dump proposes the target and says why (``run_match.refresh``, ``organizer.existing_series``); a file that joins this way
is a part of the merge (``take``): the Undo gives it back with the others, and later files go by their own name
again. A name the user types on a comic, or a start year on the Dump card, is the user's own: no merge is asked."""

import json
from dataclasses import dataclass
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (KIND_BOOK, KIND_MAGAZINE, KIND_MANGA, VOLUME_FORMATS, Comic, Library, OrganizeItem, Series,
                      SeriesMerge)
from . import series_rules


@dataclass(frozen=True)
class Home:
    merge: SeriesMerge
    target: Series
    name: str  # the merged series' own name

    @property
    def reason(self) -> str:
        """Shown on the Dump card (frontend/src/serverMessages.ts)."""
        return f'"{self.name}" was merged into this series'


def _base(key: str | None) -> str:
    return (key or "").split("@", 1)[0]


_KEPT = "merged_names"  # Session.info: (its transaction, the names below): one query for a whole Dump list


def names(db: Session) -> dict[tuple[int, str], list[int]]:
    """(library, name key) of every series merged into another -> its active merges, newest first."""
    kept = db.info.get(_KEPT)
    if kept is None or kept[0] is None or kept[0] is not db.get_transaction():
        found: dict[tuple[int, str], list[int]] = {}
        for row_id, library_id, key in db.execute(
                select(SeriesMerge.id, SeriesMerge.library_id, func.json_extract(SeriesMerge.source_json, "$.key"))
                .where(SeriesMerge.undone_at.is_(None)).order_by(SeriesMerge.id.desc())):
            found.setdefault((library_id, _base(key)), []).append(row_id)
        kept = db.info[_KEPT] = (db.get_transaction(), found)
    return kept[1]


def _active(db: Session, library_id: int, key: str) -> list[SeriesMerge]:
    rows = [db.get(SeriesMerge, i) for i in names(db).get((library_id, key), ())]
    return [row for row in rows if row is not None and row.undone_at is None]


def _target(db: Session, row: SeriesMerge, held: set[int]) -> Series | None:
    """The series the merge leads to now: its target, or the one that target was merged into since. Only while it is
    pinned, as the merge made it, and holds one of the merge's comics (``held``): a merge with nothing left of it is
    over, as for its undo (and the id of a series that is gone may be another series now)."""
    seen = {row.id}
    while (after := db.scalar(select(SeriesMerge).where(
            SeriesMerge.source_id == row.target_id, SeriesMerge.id > row.id, SeriesMerge.undone_at.is_(None))
            .order_by(SeriesMerge.id.desc()).limit(1))) is not None and after.id not in seen:
        seen.add(after.id)
        row = after
    target = db.get(Series, row.target_id)
    if target is None or target.library_id != row.library_id or not target.name_locked:
        return None
    return target if held and db.scalar(select(Comic.id).where(
        Comic.id.in_(held), Comic.series_id == target.id).limit(1)) is not None else None


def _would_have_taken(db: Session, library: Library, source: dict, held: set[int], target: Series, comic) -> bool:
    """The tests of ``library._pick_run`` for the merged series as it was. ``held``: the merge's comics."""
    from .library import (EARLY_SLACK, _another_work, _other_book, annual_year, fan_made, issue_fits, other_language,
                          reprinted_years, run_start_year, volume_title)

    start, link = source.get("year"), source.get("cv_volume_id")
    if library.kind == KIND_MAGAZINE or (library.kind == KIND_BOOK and comic.format == "book"):
        return True  # one series per title, whatever the years
    if (year := annual_year(comic, library)) is not None:
        return start == year  # every year of annuals is a run of its own
    was = SimpleNamespace(id=target.id, year=start, cv_volume_id=link)
    if library.kind == KIND_MANGA:
        return not _another_work(db, was, comic)
    if comic.cv_volume_id and comic.cv_volume_id in (link, target.cv_volume_id):
        return True
    early = bool(comic.year and start and start - comic.year > EARLY_SLACK)
    if getattr(comic, "special", False):
        return not early
    if comic.format in VOLUME_FORMATS:
        if early and (link or source.get("year_locked")):
            return False
        run = source.get("run_start") or (start if link else None)  # when it began, where that is known
        if run and (years := reprinted_years(db, comic, library.id)):
            return min(abs(y - run) for y in years) <= EARLY_SLACK  # its list names the run
        if comic.number_value is None or not comic.year:
            return True
        me = (comic.number_value, comic.year, volume_title(comic.title))
        return not any(_other_book((c.number_value, c.year, volume_title(c.title)), me) for c in db.scalars(
            select(Comic).where(Comic.id.in_(held), Comic.series_id == target.id, Comic.id != comic.id,
                                Comic.format == comic.format, Comic.number_value == comic.number_value,
                                Comic.special.is_(False)))
                       if not other_language(c, comic) and fan_made(c) == fan_made(comic))
    if comic.cv_volume_id:
        if link:
            return False  # an issue of another ComicVine volume
        begun = run_start_year(db, comic)
        return start is None or begun is None or start == begun
    if comic.volume and comic.volume >= 1930:
        return start == comic.volume
    return issue_fits(db, was, comic, among=held)


def _pace(db: Session, comic, where) -> float:
    """How far a single issue is from the nearest of these ones, in issues: a run goes on by some twelve a year, so #4
    of 2015 follows #3 of 2015, not #3 of 2005."""
    if comic.number_value is None or not comic.year:
        return 0  # nothing to tell runs apart by
    return min((abs(comic.number_value - n - 12 * (comic.year - y)) for n, y in db.execute(
        select(Comic.number_value, Comic.year).where(where, Comic.id != comic.id, Comic.format == comic.format,
                                                     Comic.special.is_(False), Comic.number_value.is_not(None),
                                                     Comic.year.is_not(None)))), default=float("inf"))


def home(db: Session, library: Library, comic, key: str) -> Home | None:
    """The series a merge leads a file named ``key`` to; None: no merge has a say, and the name decides."""
    if library is None or library.is_dump or not key or "@" in key:
        return None
    rows = _active(db, library.id, key)
    if not rows:
        return None
    from .library import _pick_run
    from .series_merge import REREAD

    best: tuple | None = None
    for row in rows:
        source = json.loads(row.source_json)
        if REREAD in source:
            continue  # a magazine's part ("<Title> Extra"): the reader of names files it as the magazine's special
        held = {cid for cid, _ in json.loads(row.comics_json or "[]")}
        target = _target(db, row, held)
        if target is None:
            continue
        if _would_have_taken(db, library, source, held, target, comic):
            rank = (source.get("year") or 0, row.id)  # of two merged runs of one name: the later one, as between runs
            if best is None or rank > best[0]:
                best = rank, Home(row, target, source.get("name") or target.name), held
    if best is None:
        return None
    found, held = best[1], best[2]
    picked = _pick_run(db, comic, library, key)
    if picked is not None and picked.id != found.target.id and (
            series_rules.holds(picked) or comic.format in VOLUME_FORMATS
            or (comic.cv_volume_id and picked.cv_volume_id == comic.cv_volume_id)
            or _pace(db, comic, Comic.series_id == picked.id) <= _pace(db, comic, Comic.id.in_(held))):
        return None  # a series of this name is still there and takes the file: nearer than the merged run was
    return found


def take(db: Session, found: Home, comic: Comic) -> None:
    """The file joined through the merge: named like the target and listed among the merge's comics (the Undo gives
    it back with the others)."""
    if comic.id is None:
        db.flush()
    entries = json.loads(found.merge.comics_json or "[]")
    if all(cid != comic.id for cid, _ in entries):
        found.merge.comics_json = json.dumps([*entries, [comic.id, comic.series_name]])
        found.merge.comics += 1
    comic.series_name = found.target.name


def leading_to(db: Session, target_id: int) -> set[str]:
    """The names whose files a merge leads to this series."""
    keys: set[str] = set()
    todo, seen = [target_id], set()
    while todo:
        sid = todo.pop()
        if sid in seen:
            continue
        seen.add(sid)
        for source_id, key in db.execute(
                select(SeriesMerge.source_id, func.json_extract(SeriesMerge.source_json, "$.key"))
                .where(SeriesMerge.target_id == sid, SeriesMerge.undone_at.is_(None))):
            keys.add(_base(key))
            todo.append(source_id)
    return keys


def ask_again(db: Session, library_id: int, keys: set[str]) -> int:
    """After a merge or its undo: the Dump's proposals of these names are made anew. Database only; how many."""
    from . import run_match
    from .organizer import refresh_destination

    db.info.pop(_KEPT, None)
    rows = db.execute(select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id).where(
        OrganizeItem.library_id == library_id, OrganizeItem.status.in_(("proposed", "error")),
        OrganizeItem.series_key.in_(keys - {""}), Comic.trashed.is_(False), Comic.missing.is_(False))).all()
    for item, comic in rows:
        run_match.refresh(db, item, comic)
        message = item.message
        refresh_destination(db, item)
        if item.status == "error":
            item.message = message  # what stopped the last accept
    return len(rows)
