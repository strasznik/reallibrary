"""Corrections of stored values, reviewed by the administrator (Admin -> Tools -> Corrections).

When a rule of the app gets better, items filed before keep the value the old rule gave them. A provider looks at the
stored rows with today's rules and proposes a correction for each value they read differently; nothing changes until
the administrator applies it, every applied correction keeps the old value and can be undone, and a value somebody
changed since the proposal (or since the correction, for an undo) is left alone.

A provider is a function ``propose(db)`` that yields ``Fix`` objects, registered with ``register``. It only reads the
database (no file, no network, no AI). Its module is named in ``PROVIDERS``.

* **The list** is built by the job ``corrections_scan`` (looking through a large library takes longer than a request
  should) and kept in the table ``corrections``: a row ``open`` until the administrator decides. ``scan`` replaces it:
  a proposal that did not change keeps its row, one no longer made goes, one the administrator refused ("Leave it", or
  undone) stays away until its new value is another one (``Kind.same``). The job runs on the administrator's "Look
  again" and once after an update that changed the version or the kinds (``queue_if_new``). A provider that looks at
  every item reads them with ``in_portions`` (or calls ``pause`` now and then when it needs all of them at once).
* **Writing** (``apply``, ``undo``): one correction at a time under DUMP_LOCK, read again, checked, written, committed;
  then its sidecars. A value changed since, a field the user locked since, a row that is gone: skipped with the reason,
  the others go on. A kind's own ``apply`` / ``undo`` write it, else ``correction_writes``. A few are written in the
  request, more by the jobs ``corrections_apply`` / ``corrections_undo``; both only touch rows still in the state they
  look for, so they continue after a restart.
* **Files** of the collection are never touched: no rename, no move, no ComicInfo.xml; only the metadata sidecars, as
  with every edit.
"""

from __future__ import annotations

import importlib
import json
import logging
from collections.abc import Callable, Hashable, Iterable, Iterator
from dataclasses import dataclass, field

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.orm import Session

from .. import settings_store
from ..config import APP_VERSION
from ..db import session_scope
from ..locks import DUMP_BUSY, DUMP_LOCK, DUMP_LOCK_WAIT, DumpBusy, acquire_for_owner
from ..models import Correction, CorrectionRun, Job, utcnow
from . import correction_writes as writes
from .book_marks import FILE_KINDS

log = logging.getLogger(__name__)

ENTITIES = ("comic", "series", "audiobook", "course")

# The modules of ``app.services`` that register a kind (tests/test_corrections.py finds one missing here)
PROVIDERS: tuple[str, ...] = ("audiobook_corrections", "book_corrections", "book_link_corrections",
                              "book_side_corrections", "creator_corrections", "isbn_corrections", "kept_corrections",
                              "language_corrections", "magazine_corrections", "name_corrections",
                              "publisher_corrections", "tag_corrections", "video_corrections")


@dataclass(frozen=True)
class Fix:
    """One proposed correction of one row: every field of ``old`` as it is stored now, and its value in ``new``
    (None: cleared). The values are JSON: strings, numbers, lists, dicts, None. ``sure`` = ticked when the list opens:
    False for a doubtful one and for a field the user locked. ``reason``: a short English sentence, translated by the
    interface. ``kept``: only in the fix given to a kind's ``undo``: what its ``apply`` returned."""

    entity: str
    entity_id: int
    label: str
    old: dict
    new: dict
    reason: str
    sure: bool = True
    kept: dict | None = None


@dataclass(frozen=True)
class Kind:
    """What a provider corrects: ``label`` and ``hint`` are shown in the interface (English, translated there).
    ``apply(db, fix)`` and ``undo(db, fix)`` write more than the columns named in ``old`` / ``new`` (links, other
    tables); without them the columns are written as they are. ``apply`` may return a JSON dict: it is stored with the
    correction and given to ``undo`` as ``fix.kept``; its ``comic_ids`` name further comics whose sidecars follow.
    Neither commits; both may refuse with a ValueError (its message is shown).

    ``current(db, fix)`` returns the values stored now for the fields of ``fix.old``, written the same way; without it
    the columns are read. It is needed when a field is no column of the entity (tags as ``{"tags": [sorted names]}``,
    the titles of an audiobook's tracks). A correction is applied only while ``current`` equals ``fix.old`` and undone
    only while it equals ``fix.new``.

    ``same(fix)`` says what a refusal is about, for a kind whose new value may be written another way next time (a title
    beside an id): a proposal with the same answer as a refused one stays away. Without it: the item and the new value."""

    key: str
    label: str
    hint: str
    propose: Callable[[Session], Iterable[Fix]]
    apply: Callable[[Session, Fix], dict | None] | None = None
    undo: Callable[[Session, Fix], None] | None = None
    order: int = field(default=100)
    current: Callable[[Session, Fix], dict] | None = None
    same: Callable[[Fix], Hashable] | None = None


KINDS: dict[str, Kind] = {}


def register(kind: Kind) -> Kind:
    KINDS[kind.key] = kind
    return kind


def load() -> dict[str, Kind]:
    """Every registered kind, its provider's module imported; one that cannot be is logged and left out."""
    for name in PROVIDERS:
        try:
            importlib.import_module(f"{__package__}.{name}")
        except Exception:  # noqa: BLE001 - one broken provider never hides the others
            log.exception("Corrections: the module %s cannot be loaded", name)
    return dict(sorted(KINDS.items(), key=lambda item: (item[1].order, item[0])))


JOB_SCAN, JOB_APPLY, JOB_UNDO = "corrections_scan", "corrections_apply", "corrections_undo"
JOBS = (JOB_SCAN, JOB_APPLY, JOB_UNDO)
OPEN, LEFT, APPLIED, UNDONE = "open", "left", "applied", "undone"
# setting: {"at": the last scan, "made_with": ``_signature`` of it, "begun_with": that of the last one begun, "errors":
# {kind: text}}
STATE = "_corrections"
INLINE_MAX = 20  # more corrections than this are written by a job
CHUNK = 500  # rows read or written in one go
BETWEEN = "corrections_between"  # Session.info: called between two portions of a kind's items (``pause``)
MAX_NOTES = 100  # skipped corrections kept with a run
SHOWN_RUNS = 10  # a portion of the runs, newest first; "Show older" asks for the next

NOT_STORED = "It names a field that is not stored this way: {name}"
DIFFERENT = "It names other fields before than after"
CHANGED = "The value changed since the list was made"
ALREADY = "The library has the new value already"
CHANGED_SINCE = "The value changed since it was corrected"
LOCKED = "You locked this field since the list was made"
LOCKED_SINCE = "You locked this field since it was corrected"
NOT_MAIN = "Another file is the book's main one now"
GONE = "The item no longer exists"
DECIDED = "Already decided"
NO_KIND = "This version does not make this kind of correction any more"
NOT_KEPT = "The library reads the new value another way, so it was not written"
FAILED = "Writing failed; the log says why"
NOT_FOUND = "Correction not found"
NOTHING = "Nothing to apply"
NOTHING_BACK = "Nothing left to undo"


def _text(values: dict) -> str:
    return json.dumps(values, ensure_ascii=False, sort_keys=True)


def _state(db: Session) -> dict:
    return settings_store.get_setting(db, STATE) or {}


def _signature(kinds: Iterable[str]) -> str:
    return "|".join((APP_VERSION, *sorted(kinds)))


# --- the list -------------------------------------------------------------------------------------------------------

def queue_if_new() -> int | None:
    """After an update (another version, or other kinds than the list was made with): the list is made again, once, as
    background work. Nothing without a kind."""
    from .. import jobs

    kinds = load()
    if not kinds:
        return None
    with session_scope() as db:
        if _state(db).get("made_with") == _signature(kinds) or busy(db, JOB_SCAN):
            return None
    return jobs.enqueue(JOB_SCAN)


def busy(db: Session, *types: str) -> bool:
    return db.scalar(select(Job.id).where(Job.type.in_(types), Job.status.in_(("queued", "running"))).limit(1)) \
        is not None


def scan(ctx=None, params: dict | None = None) -> dict:
    """Asks every kind and stores its answer. A kind that fails is logged, shown as failed and keeps the list it had.
    Steps aside between two kinds; inside one only when the app or the job is stopped, as that kind begins again. The
    kinds left are kept with the job, for a run that was cut off. Returns {"open", "new", "failed"}."""
    from ..jobs import JobContext, JobStopped, JobYielded, ending, rest_only, tally, yield_point

    kinds = load()
    with session_scope() as db:
        state, today = _state(db), _signature(kinds)
        # what an update left of a run begun before it: every kind is asked again, by the rules of today
        todo = rest_only(params or {}, list(kinds)) if state.get("begun_with") == today else list(kinds)
        settings_store.set_setting(db, STATE, state | {"begun_with": today})
    new = 0

    def between() -> None:
        if ending(ctx):
            yield_point(ctx, todo[i:], done={"new": new})

    for i, key in enumerate(todo):
        yield_point(ctx, todo[i:], done={"new": new})
        if isinstance(ctx, JobContext):
            ctx.keep_rest(todo[i:], {"new": new})
        if ctx is not None:
            ctx.update(progress=len(kinds) - len(todo) + i, total=len(kinds), message=kinds[key].label)
        error = None
        try:
            with session_scope() as db:
                db.info[BETWEEN] = between
                found = _proposals(db, kinds[key])
                db.rollback()  # a provider only reads
            with session_scope() as db:
                new += _store(db, key, found)
        except (JobStopped, JobYielded):
            raise
        except Exception as exc:  # noqa: BLE001 - one broken provider never hides the others
            log.exception("Corrections: %s failed", key)
            error = f"{type(exc).__name__}: {exc}"[:300]
        with session_scope() as db:
            state = _state(db)
            errors = {k: v for k, v in (state.get("errors") or {}).items() if k in kinds and k != key}
            settings_store.set_setting(db, STATE, state | {"errors": errors | ({key: error} if error else {})})
    new = tally(ctx, new=new)["new"]
    with session_scope() as db:
        db.execute(delete(Correction).where(Correction.status == OPEN, Correction.kind.not_in(list(kinds))))
        state = _state(db)
        updated = state.get("made_with") != _signature(kinds)
        settings_store.set_setting(db, STATE, state | {"at": utcnow().isoformat(), "made_with": _signature(kinds)})
        if updated and new:
            from . import upgrades

            upgrades.announce_again(db, TASK)
        waiting = db.scalar(select(func.count(Correction.id)).where(Correction.status == OPEN)) or 0
        failed = len(state.get("errors") or {})
    log.info("Corrections: %d waiting, %d new, %d kinds failed", waiting, new, failed)
    return {"open": waiting, "new": new, "failed": failed}


def pause(db: Session) -> None:
    """Between two portions of a kind's items: the read of the database ends (the write-ahead log grows for as long as
    one is open) and a stop of the app or of the job is heard."""
    db.commit()  # nothing to write: a provider only reads
    db.info.get(BETWEEN, lambda: None)()


def in_portions(db: Session, query, column) -> Iterator:
    """The rows of ``query`` by ``column`` (an ``id`` it selects), ``CHUNK`` at a time with a ``pause`` after each,
    for a provider that looks at every item: a search of minutes does not hold all of them in memory."""
    last, read = 0, db.scalars if len(query.column_descriptions) == 1 else db.execute
    while True:
        part = read(query.where(column > last).order_by(None).order_by(column).limit(CHUNK)).all()
        yield from part
        if len(part) < CHUNK:
            return
        last = part[-1].id
        pause(db)


TASK = "corrections"  # its key in Admin -> Updates (``upgrades.TASKS``)


def open_ids(db: Session) -> list[int]:
    return list(db.scalars(select(Correction.id).where(Correction.status == OPEN)))


def _proposals(db: Session, kind: Kind) -> list[dict]:
    """The kind's proposals as rows of the table. Left out: one that changes nothing, whose old value is not the stored
    one, or whose item is gone or in the trash."""
    fixes = []
    for fix in kind.propose(db):
        problem = _problem(kind, fix)
        if problem:
            raise ValueError(problem)
        if _text(fix.old) != _text(fix.new):
            fixes.append(fix)
    db.expunge_all()
    out, stale = [], 0
    for i in range(0, len(fixes), CHUNK):
        part = fixes[i:i + CHUNK]
        rows = {}
        for entity in {f.entity for f in part}:
            model = writes.MODELS[entity]
            ids = {f.entity_id for f in part if f.entity == entity}
            rows.update({(entity, r.id): r for r in db.scalars(select(model).where(model.id.in_(ids)))})
        for fix in part:
            row = rows.get((fix.entity, fix.entity_id))
            if row is None or getattr(row, "trashed", False):
                continue
            if kind.current is None and _text(_columns(row, fix.old)) != _text(fix.old):
                stale += 1
                continue
            held = writes.locked(fix.entity, row, fix.new)
            out.append({"kind": kind.key, "entity": fix.entity, "entity_id": fix.entity_id,
                        "label": (fix.label or "")[:512], "old_json": _text(fix.old), "new_json": _text(fix.new),
                        "reason": fix.reason or "", "sure": bool(fix.sure and not held),
                        "locked_json": json.dumps(held)})
        db.expunge_all()
    if stale:
        log.warning("Corrections: %s names %d old values that are not the stored ones; left out", kind.key, stale)
    return out


def _problem(kind: Kind, fix: Fix) -> str | None:
    """Why the review cannot take this proposal: a mistake of the provider."""
    if set(fix.old) != set(fix.new) or not fix.new:
        return DIFFERENT
    if kind.current is None or kind.apply is None:
        unknown = sorted(set(fix.new) - writes.fields(fix.entity))
        if unknown:
            return NOT_STORED.format(name=unknown[0])
    return None


def _columns(row, names) -> dict:
    return {name: getattr(row, name) for name in names}


def _place(kind: str, entity: str, entity_id: int, new_json: str) -> tuple:
    """What a proposal is about: two of one kind may correct different fields of one item."""
    return kind, entity, entity_id, tuple(sorted(json.loads(new_json)))


def _place_of(row: Correction) -> tuple:
    return _place(row.kind, row.entity, row.entity_id, row.new_json)


def _store(db: Session, key: str, found: list[dict]) -> int:
    """The kind's open rows become ``found``: the same proposal keeps its row, a refused one stays away. Returns how
    many are new."""
    kind = KINDS.get(key)

    def about(row: Correction) -> Hashable:
        return kind.same(_fix(row)) if kind is not None and kind.same is not None else (_place_of(row), row.new_json)

    refused = {about(r) for r in db.scalars(select(Correction).where(
        Correction.kind == key, Correction.refused.is_(True)))}
    before = {(_place_of(r), r.old_json, r.new_json): r for r in db.scalars(select(Correction).where(
        Correction.kind == key, Correction.status == OPEN))}
    fresh, seen = [], set()
    for values in found:
        place = _place(key, values["entity"], values["entity_id"], values["new_json"])
        if place in seen or about(Correction(**values)) in refused:
            continue
        seen.add(place)
        row = before.pop((place, values["old_json"], values["new_json"]), None)
        if row is None:
            fresh.append(values)
        else:
            for name in ("label", "reason", "sure", "locked_json"):
                if getattr(row, name) != values[name]:
                    setattr(row, name, values[name])
    db.commit()
    gone = [r.id for r in before.values()]
    for i in range(0, len(gone), CHUNK):  # one applied meanwhile stays in the log
        db.execute(delete(Correction).where(Correction.id.in_(gone[i:i + CHUNK]), Correction.status == OPEN))
        db.commit()
    for i in range(0, len(fresh), CHUNK):
        db.add_all([Correction(**values) for values in fresh[i:i + CHUNK]])
        db.commit()
    return len(fresh)


# --- what the page shows --------------------------------------------------------------------------------------------

def overview(db: Session) -> dict:
    """The kinds with their counts, when the list was made, what is under way."""
    kinds, state = load(), _state(db)
    errors = state.get("errors") or {}
    waiting = {row.kind: row for row in db.execute(
        select(Correction.kind, func.count(Correction.id).label("n"), func.max(Correction.id).label("newest"),
               func.sum(case((Correction.sure.is_(True), 1), else_=0)).label("sure"),
               func.sum(case((Correction.locked_json != "[]", 1), else_=0)).label("locked"))
        .where(Correction.status == OPEN).group_by(Correction.kind))}
    left = dict(db.execute(select(Correction.kind, func.count(Correction.id)).where(
        Correction.refused.is_(True)).group_by(Correction.kind)).all())
    out = []
    for key, kind in kinds.items():
        row = waiting.get(key)
        out.append({"key": key, "label": kind.label, "hint": kind.hint, "count": row.n if row else 0,
                    "sure": int(row.sure) if row else 0, "locked": int(row.locked) if row else 0,
                    "newest": row.newest if row else 0, "left": left.get(key, 0), "error": errors.get(key)})
    return {"kinds": out, "at": state.get("at"), "scanning": busy(db, JOB_SCAN),
            "writing": busy(db, JOB_APPLY, JOB_UNDO)}


def _row(row: Correction) -> dict:
    return {"id": row.id, "entity": row.entity, "entity_id": row.entity_id, "label": row.label,
            "old": json.loads(row.old_json), "new": json.loads(row.new_json), "reason": row.reason, "sure": row.sure,
            "locked": json.loads(row.locked_json), "status": row.status}


def _page(db: Session, query, order, offset: int, limit: int) -> dict:
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    return {"total": total, "items": [_row(r) for r in db.scalars(query.order_by(*order).offset(offset).limit(limit))]}


def listing(db: Session, key: str, state: str, offset: int, limit: int) -> dict:
    """The kind's proposals (``open``) or the refused ones (``left``), a page of them."""
    query = select(Correction).where(Correction.kind == key)
    query = query.where(Correction.status == OPEN) if state == OPEN else query.where(Correction.refused.is_(True))
    return _page(db, query, (Correction.label, Correction.id), offset, limit)


def runs(db: Session, before: int | None = None, limit: int = SHOWN_RUNS) -> list[dict]:
    """The last runs, newest first; with ``before`` (the id of the last one shown) those older than it."""
    kinds = load()
    query = select(CorrectionRun).order_by(CorrectionRun.id.desc()).limit(limit)
    rows = list(db.scalars(query.where(CorrectionRun.id < before) if before else query))
    counts: dict[int, dict[str, int]] = {}
    for run_id, status, n in db.execute(select(Correction.run_id, Correction.status, func.count(Correction.id)).where(
            Correction.run_id.in_([r.id for r in rows])).group_by(Correction.run_id, Correction.status)):
        counts.setdefault(run_id, {})[status] = n
    return [{"id": r.id, "kind": r.kind, "label": kinds[r.kind].label if r.kind in kinds else r.kind, "by": r.by,
             "at": r.created_at.isoformat(), "applied": counts.get(r.id, {}).get(APPLIED, 0),
             "undone": counts.get(r.id, {}).get(UNDONE, 0), "notes": json.loads(r.notes_json)} for r in rows]


def run_items(db: Session, run_id: int, offset: int, limit: int) -> dict:
    if db.get(CorrectionRun, run_id) is None:
        raise LookupError(NOT_FOUND)
    return _page(db, select(Correction).where(Correction.run_id == run_id), (Correction.id,), offset, limit)


# --- deciding -------------------------------------------------------------------------------------------------------

def chosen(db: Session, key: str, ids: list[int], *, ticked: bool = False, every: bool = False,
           without: list[int] = (), up_to: int = 0) -> list[int]:
    """The open corrections of a kind a click means: those named, and with ``ticked`` the sure ones (``every``: all of
    them) up to the id ``up_to`` (the newest the page knew) but ``without``."""
    named, out = set(ids), []
    skip = set(without) - named
    for cid, sure in db.execute(select(Correction.id, Correction.sure).where(
            Correction.kind == key, Correction.status == OPEN).order_by(Correction.id)):
        if cid in named or ((every or ticked and sure) and cid <= up_to and cid not in skip):
            out.append(cid)
    return out


def leave(db: Session, ids: list[int], *, by: str | None) -> int:
    """"Leave it": not offered again until the proposed value is another one."""
    n = 0
    for i in range(0, len(ids), CHUNK):
        n += db.execute(update(Correction).where(Correction.id.in_(ids[i:i + CHUNK]), Correction.status == OPEN)
                        .values(status=LEFT, refused=True, by=by, decided_at=utcnow())).rowcount
        db.commit()
    return n


def offer_again(db: Session, ids: list[int]) -> int:
    """Refused corrections go back to the list; an undone one as a new row, its run keeps the old one."""
    rows = list(db.scalars(select(Correction).where(Correction.id.in_(ids), Correction.refused.is_(True))))
    waiting = {_place_of(r) for r in db.scalars(select(Correction).where(
        Correction.status == OPEN, Correction.kind.in_({r.kind for r in rows})))}
    n = 0
    for row in rows:
        row.refused = False
        if _place_of(row) in waiting:  # another value is proposed for it by now
            if row.status == LEFT:
                db.delete(row)
            continue
        if row.status == LEFT:
            row.status, row.by, row.decided_at = OPEN, None, None
        else:
            db.add(Correction(kind=row.kind, entity=row.entity, entity_id=row.entity_id, label=row.label,
                              old_json=row.old_json, new_json=row.new_json, reason=row.reason, sure=row.sure,
                              locked_json=row.locked_json))
        n += 1
    db.commit()
    return n


def start_run(db: Session, key: str, *, by: str | None) -> int:
    run = CorrectionRun(kind=key, by=by)
    db.add(run)
    db.commit()
    return run.id


def apply(db: Session, run_id: int, ids: list[int], ctx=None, params: dict | None = None) -> dict:
    """Writes these corrections into the run. Returns {"run_id", "done", "skipped": [{"id", "label", "reason"}]}."""
    return _each(db, run_id, ids, _apply_one, ctx, params)


def to_undo(db: Session, run_id: int) -> list[int]:
    """What of a run is still applied, the last one first."""
    return list(db.scalars(select(Correction.id).where(Correction.run_id == run_id, Correction.status == APPLIED)
                           .order_by(Correction.id.desc())))


def undo(db: Session, run_id: int, ids: list[int], ctx=None, params: dict | None = None) -> dict:
    """Puts the old values of these corrections of a run back."""
    return _each(db, run_id, ids, _undo_one, ctx, params)


class _Skip(ValueError):
    """This correction is left out, with the reason. ``drop``: the proposal is out of date and leaves the list."""

    def __init__(self, reason: str, drop: bool = False):
        super().__init__(reason)
        self.drop = drop


def _each(db: Session, run_id: int, ids: list[int], work, ctx, params: dict | None) -> dict:
    """``work`` for every correction, each written on its own: a skipped or failed one never stops the others. In a
    request a busy Dump ends it (``DumpBusy`` when nothing was written yet); a job waits for it."""
    from .. import jobs

    load()
    todo = jobs.rest_only(params or {}, ids)
    done, waiting, skipped = 0, set(), []

    def finish(over: bool = True) -> None:
        _note(db, run_id, skipped, undo=work is _undo_one, over=over)
        if done:
            _after(waiting)

    if ctx is not None:
        ctx.update(total=len(ids))
    for i, cid in enumerate(todo):
        jobs.yield_point(ctx, todo[i:], db, lambda: finish(jobs.stop_requested(ctx)),
                         done={"done": done, "skipped": len(skipped)})
        row = db.get(Correction, cid)
        label = row.label if row is not None else ""
        if ctx is not None:
            ctx.update(progress=len(ids) - len(todo) + i, message=label)
        try:
            written = _write_one(db, work, cid, run_id, None if ctx is not None else DUMP_LOCK_WAIT)
        except DumpBusy as exc:
            if not done and not skipped:
                finish()
                raise
            skipped += [{"id": rest, "label": "", "reason": str(exc)} for rest in todo[i:]]
            break
        except (LookupError, ValueError) as exc:  # left out, with the reason
            skipped.append({"id": cid, "label": label, "reason": str(exc)})
        except Exception as exc:  # noqa: BLE001 - one broken row never stops the others
            log.exception("Corrections: %s could not be written", cid)
            skipped.append({"id": cid, "label": label, "reason": FAILED})
            if ctx is not None:
                ctx.fail_item(cid, f"{label}: {exc}")
        else:
            if written is not None:
                done += 1
                waiting |= written
    finish()
    return {"run_id": run_id, "done": done, "skipped": skipped}


def _write_one(db: Session, work, cid: int, run_id: int, wait: float | None) -> set[int] | None:
    """One correction under the Dump's lock (``wait``: seconds to wait for it, None: as long as it takes), committed,
    then what follows it. Returns the Dump files among its comics, None when there was nothing to do."""
    if not acquire_for_owner(wait):
        raise DumpBusy(DUMP_BUSY)
    try:
        db.expire_all()  # rows read before the lock may be out of date
        written = work(db, cid, run_id)
        db.commit()
        if written is None:
            return None
        try:
            return writes.follow_up(db, *written)
        except Exception:  # noqa: BLE001 - the correction is stored; the next edit writes its sidecar again
            log.exception("Corrections: what follows %s failed", cid)
            return set()
    except _Skip as exc:
        db.rollback()
        if exc.drop:
            db.execute(delete(Correction).where(Correction.id == cid, Correction.status == OPEN))
            db.commit()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        DUMP_LOCK.release()


def _note(db: Session, run_id: int, skipped: list[dict], *, undo: bool, over: bool) -> None:
    """The run remembers what was left out; once it is ``over``, a run without anything written or left out is no run
    (a job that steps aside before its first correction still needs it)."""
    run = db.get(CorrectionRun, run_id)
    if run is None:
        return
    if skipped:
        notes = json.loads(run.notes_json) + [{"label": s["label"], "reason": s["reason"], "undo": undo}
                                              for s in skipped]
        run.notes_json = json.dumps(notes[-MAX_NOTES:], ensure_ascii=False)
    elif over and db.scalar(select(Correction.id).where(Correction.run_id == run_id).limit(1)) is None:
        db.delete(run)
    db.commit()


def _after(waiting: set[int]) -> None:
    """What follows a run: the author links of changed books, the proposals of changed Dump files, open pages."""
    from .. import jobs
    from . import data_version

    jobs.link_book_authors()
    if waiting:
        jobs.queue_dump_refresh(waiting)
    data_version.bump()


def _fix(row: Correction, kept: dict | None = None) -> Fix:
    return Fix(row.entity, row.entity_id, row.label, json.loads(row.old_json), json.loads(row.new_json), row.reason,
               row.sure, kept)


def _item(db: Session, row: Correction, since):
    """The corrected item, as long as its id did not go to another one after ``since``."""
    item = db.get(writes.MODELS[row.entity], row.entity_id)
    if item is None or getattr(item, "trashed", False) or writes.newer_than(db, row.entity, item, since):
        raise _Skip(GONE, drop=True)
    return item


def _apply_one(db: Session, cid: int, run_id: int) -> tuple | None:
    row = db.get(Correction, cid)
    if row is None or row.status != OPEN:
        if row is not None and row.run_id == run_id:
            return None  # written before this job was interrupted
        raise _Skip(DECIDED)
    kind = KINDS.get(row.kind)
    if kind is None:
        raise _Skip(NO_KIND, drop=True)
    item, fix = _item(db, row, row.created_at), _fix(row)
    if set(writes.locked(row.entity, item, fix.new)) - set(json.loads(row.locked_json)):
        raise _Skip(LOCKED)
    now = _now(db, kind, item, fix)
    if now != row.old_json:  # e.g. another file of the same book was corrected first
        raise _Skip(ALREADY if now == row.new_json else CHANGED, drop=True)
    run = db.get(CorrectionRun, run_id)
    by = run.by if run is not None else None
    guesses = writes.guesses(db, item) if row.entity == "comic" else {}
    if kind.apply is not None:
        kept = kind.apply(db, fix)
        comics = _named_comics(row, kept)
    else:
        kept, comics = writes.apply(db, row.entity, item, fix.new, by=by)
    db.flush()
    if _now(db, kind, item, fix) != row.new_json:
        raise _Skip(NOT_KEPT)
    row.undo_json = json.dumps({"kept": kept, "own": kind.apply is not None, "main": getattr(item, "book_id", 0) is None,
                                "locked": writes.locked(row.entity, item, fix.new), **({"guesses": guesses} if guesses else {})},
                               ensure_ascii=False)
    row.status, row.run_id, row.by, row.decided_at = APPLIED, run_id, by, utcnow()
    return row.entity, row.entity_id, list(fix.new), sorted(comics)


def _undo_one(db: Session, cid: int, run_id: int) -> tuple | None:
    row = db.get(Correction, cid)
    if row is None or row.run_id != run_id or row.status != APPLIED:
        return None  # undone already
    stored = json.loads(row.undo_json or "{}")
    kind = KINDS.get(row.kind)
    if kind is None and stored.get("own"):
        raise _Skip(NO_KIND)
    item, fix = _item(db, row, row.decided_at), _fix(row, stored.get("kept"))
    if stored.get("main") and item.book_id is not None and row.kind not in FILE_KINDS:
        raise _Skip(NOT_MAIN)  # the book's values went to that file (``book_marks.hand_over``): this row says nothing now
    if set(writes.locked(row.entity, item, fix.old)) - set(stored.get("locked") or []):
        raise _Skip(LOCKED_SINCE)
    if _now(db, kind, item, fix) != row.new_json:
        raise _Skip(CHANGED_SINCE)
    held = writes.locks(item)
    if kind is not None and kind.undo is not None and stored.get("own"):
        kind.undo(db, fix)
        comics = _named_comics(row, stored.get("kept"))
    else:
        comics = writes.undo(db, row.entity, item, fix.old, fix.kept or {}, by=row.by)
    writes.keep_only(item, held)
    writes.guesses_back(db, stored.get("guesses") or {})
    db.flush()
    if _now(db, kind, item, fix) != row.old_json:
        raise _Skip(NOT_KEPT)
    row.status, row.refused, row.undone_at = UNDONE, True, utcnow()
    return row.entity, row.entity_id, list(fix.old), sorted(comics)


def _now(db: Session, kind: Kind | None, item, fix: Fix) -> str:
    """The values stored now, as the table writes them."""
    return _text(kind.current(db, fix) if kind is not None and kind.current is not None
                 else _columns(item, fix.old))


def _named_comics(row: Correction, kept: dict | None) -> set[int]:
    """The comics a kind's own ``apply`` changed: the corrected one, and those it returned in ``comic_ids``."""
    return ({row.entity_id} if row.entity == "comic" else set()) | set((kept or {}).get("comic_ids") or [])
