"""What the app keeps under the id of a row goes out of the way when the row does.

The database gives a freed id again: the next comic, course or series would find what was kept for the one before it.
Rows with a foreign key go by themselves. The rest is let go here, in the transaction that deletes the row
(``let_go``, a hook of ``models``), also for the rows the database deletes along with their library:

* the places of the user's notes and files become places without an entry (``own_files.orphan_entities``);
* the variant covers of a removed library's series are forgotten (``variants.library_gone``; the images stay on disk),
  and a cover of a deleted comic becomes one of its series;
* the comics leave the steps of the reading plans, and what the user changed in an order by publication date;
* the folders the app keeps for items of libraries used as they are (``data/extras/<kind>-<id>``: subtitles it made,
  covers it found, extracted audio, variant covers) move to ``data/extras/removed`` after the commit. Nothing in them is
  deleted.

``settle_up`` does the same for what is there already with its row gone (left by an older version, a stop between the
commit and the move, a restored backup): at every start and after a restore, a few queries and two folder listings."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path

from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from ..config import get_config
from ..db import get_engine
from ..models import Audiobook, Comic, Library, Podcast, ReadingPlan, Series, VariantCover, VideoCourse

log = logging.getLogger(__name__)

FOLDERS = {"audiobook": Audiobook, "video": VideoCourse, "podcast": Podcast, "series": Series}
REMOVED = "removed"
_NAME = re.compile(rf"({'|'.join(FOLDERS)})-(\d{{1,18}})")
_LEFT, _SPENT = "left_behind", "left_behind_spent"  # session.info: folders to move / to delete after the commit
_CHUNK = 900  # SQLite's variable limit


def let_go(session: Session, objs: Iterable) -> None:
    """``before_flush`` (models): the rows being deleted, a library standing for all of its rows."""
    from . import own_files, variants

    objs = list(objs)
    own_files.orphan_entities(session, objs)
    libraries = [o.id for o in objs if isinstance(o, Library)]
    comics = {o.id for o in objs if isinstance(o, Comic)}
    with session.no_autoflush:
        for library_id in libraries:
            variants.library_gone(session, library_id)
        ids = sorted(comics)
        for i in range(0, len(ids), _CHUNK):
            session.execute(update(VariantCover).where(VariantCover.comic_id.in_(ids[i:i + _CHUNK]))
                            .values(comic_id=None))
        if comics or libraries:
            _leave_plans(session, lambda found: (found & comics) | _in_libraries(session, Comic, found, libraries))
        folders = _extras()
        for kind, model in FOLDERS.items() if folders else ():
            found = {i for k, i in folders if k == kind}
            going = _in_libraries(session, model, found, libraries)
            if model is not Series:  # a merged series' variant covers move after the commit (``variants.follow``)
                going |= found & {o.id for o in objs if isinstance(o, model)}
            session.info.setdefault(_LEFT, set()).update((kind, i) for i in going)


def spent(session: Session, kind: str, ids: Iterable[int]) -> None:
    """What these items' folders hold is elsewhere now: deleted after the commit instead of kept."""
    session.info.setdefault(_SPENT, set()).update((kind, i) for i in ids)


def _in_libraries(session: Session, model, ids: set[int], libraries: list[int]) -> set[int]:
    if not ids or not libraries:
        return set()
    todo, out = sorted(ids), set()
    for i in range(0, len(todo), _CHUNK):
        out.update(session.scalars(select(model.id).where(model.library_id.in_(libraries),
                                                          model.id.in_(todo[i:i + _CHUNK]))))
    return out


def _missing(session: Session, model, ids: set[int]) -> set[int]:
    todo, here = sorted(ids), set()
    for i in range(0, len(todo), _CHUNK):
        here.update(session.scalars(select(model.id).where(model.id.in_(todo[i:i + _CHUNK]))))
    return ids - here


def _leave_plans(session: Session, gone: Callable[[set[int]], set[int]]) -> None:
    """The comics ``gone`` picks out of those a plan names leave it; a step left without one is a book to get."""
    from . import order_corrections as corrections

    for plan in session.scalars(select(ReadingPlan)):
        try:
            data = json.loads(plan.plan_json or "{}")
            steps = [n for n in data.get("nodes") or [] if n.get("comic_ids")]
            lists = {name: set(json.loads(getattr(plan, name) or "[]")) for name in ("item_ids_json", "seen_ids_json")}
            corrected = corrections.read(plan)
        except (ValueError, TypeError, AttributeError):
            continue
        named = {i for n in steps for i in n["comic_ids"]} | set().union(*lists.values()) | corrections.named(corrected)
        out = gone({i for i in named if isinstance(i, int)}) if named else set()
        if not out:
            continue
        for n in steps:
            n["comic_ids"] = [i for i in n["comic_ids"] if i not in out]
        plan.plan_json = json.dumps(data, ensure_ascii=False)
        for name, ids in lists.items():
            if ids & out:
                setattr(plan, name, json.dumps(sorted(ids - out)))
        if corrections.named(corrected) & out:
            corrections.write(plan, corrections.without(corrected, out))


# --- the folders ------------------------------------------------------------------------------------------------------

def _root() -> Path:
    return get_config().data_dir / "extras"


def _extras() -> dict[tuple[str, int], Path]:
    try:
        names = os.listdir(_root())
    except OSError:
        return {}
    return {(m[1], int(m[2])): _root() / name for name in names if (m := _NAME.fullmatch(name))}


def _put_away(kind: str, item_id: int) -> None:
    source, target = _root() / f"{kind}-{item_id}", _root() / REMOVED
    if not source.is_dir():
        return
    try:
        target.mkdir(exist_ok=True)
        dest, n = target / source.name, 2
        while dest.exists():
            dest, n = target / f"{source.name} ({n})", n + 1
        source.rename(dest)  # onto a folder made this moment: refused, never merged
        log.info("The files kept for %s are in %s: the item is gone", source.name, dest)
    except OSError as exc:
        log.warning("The files kept for %s were not moved away: %s", source.name, exc)


def _committed(session: Session) -> None:
    spent_, left = session.info.pop(_SPENT, set()), session.info.pop(_LEFT, set())
    if not left:
        return
    with Session(get_engine()) as db:  # committed: a session given up without a rollback deleted nothing
        gone = {(kind, i) for kind, model in FOLDERS.items() for i in _missing(db, model, {i for k, i in left if k == kind})}
    for kind, item_id in gone:
        if (kind, item_id) in spent_:
            shutil.rmtree(_root() / f"{kind}-{item_id}", ignore_errors=True)
        else:
            _put_away(kind, item_id)


def _rolled_back(session: Session) -> None:
    session.info.pop(_LEFT, None)
    session.info.pop(_SPENT, None)


event.listen(Session, "after_commit", _committed)
event.listen(Session, "after_rollback", _rolled_back)


# --- what is there already --------------------------------------------------------------------------------------------

def settle_up(db: Session) -> None:
    """Lets go of what is kept for rows that are gone already. Commits."""
    from . import own_files, variants

    notes, covers = own_files.orphan_strays(db), variants.drop_strays(db)
    _leave_plans(db, lambda found: _missing(db, Comic, found))
    db.commit()
    if notes or covers:
        log.info("Let go of what was kept for removed items: %d places of notes, %d variant covers", notes, covers)
    folders = _extras()
    for kind, model in FOLDERS.items() if folders else ():
        for item_id in sorted(_missing(db, model, {i for k, i in folders if k == kind})):
            if kind != "series" or not variants.any_below(db, folders[kind, item_id]):
                _put_away(kind, item_id)
