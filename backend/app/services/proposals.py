"""Values found by bulk jobs, waiting for an admin's review (Admin -> Updates).

"Fill in writers" and "Fill in descriptions" look the values up (ComicVine, the AI) and store one pending
proposal per comic; no comic and no sidecar changes. Only "Apply" writes them into the comics, after the admin
has seen the list and unticked what they do not want.
"""

import json

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..models import Comic, Proposal, utcnow
from .library import lock, locked_fields, save_sidecar

KINDS = ("creators", "description")
CREATOR_ROLES = ("author", "writer", "penciller", "artist", "inker", "colorist", "letterer", "cover", "editor")


def clean_payload(kind: str, payload: dict) -> dict:
    """An edited proposal (by the admin or the AI they asked): known roles only, names trimmed."""
    if kind == "description":
        return {"text": str((payload or {}).get("text") or "").strip()}
    out: dict[str, list[str]] = {}
    for role, names in (payload or {}).items():
        if role in CREATOR_ROLES and isinstance(names, list):
            names = list(dict.fromkeys(str(n).strip() for n in names if str(n).strip()))
            if names:
                out[role] = names
    return out


def get_pending(db: Session, proposal_id: int) -> Proposal | None:
    return db.scalar(_pending().where(Proposal.id == proposal_id))


def edit(db: Session, proposal: Proposal, payload: dict) -> dict:
    """Stores the admin's version of a proposal. Applying it later counts as a hand edit (the field is pinned)."""
    payload = clean_payload(proposal.kind, payload)
    proposal.payload_json = json.dumps(payload | {"_edited": True}, ensure_ascii=False)
    db.commit()
    return payload


def pending_comic_ids(db: Session, kind: str) -> set[int]:
    return set(db.scalars(select(Proposal.comic_id).where(Proposal.kind == kind, Proposal.status == "pending")))


def add(db: Session, kind: str, comic_id: int, payload: dict, source: str, batch: str | None = None) -> None:
    db.add(Proposal(kind=kind, comic_id=comic_id, payload_json=json.dumps(payload, ensure_ascii=False),
                    source=source, batch=batch))


def withdraw(db: Session, kind: str, comic_id: int, source: str) -> int:
    """The proposals of a comic from ``source`` (a prefix, "isbn:") nobody has decided on yet are taken back: what they were
    made from is not true any more. Returns how many."""
    return db.execute(delete(Proposal).where(
        Proposal.kind == kind, Proposal.comic_id == comic_id, Proposal.status == "pending",
        Proposal.source.startswith(source))).rowcount


def _pending(kind: str | None = None):
    # comics gone from the disk or in the trash are not offered (the rows come back with a restore)
    q = select(Proposal).join(Comic, Comic.id == Proposal.comic_id).where(
        Proposal.status == "pending", Comic.missing.is_(False))
    return q.where(Proposal.kind == kind) if kind else q


def counts(db: Session) -> dict[str, int]:
    """Pending proposals per kind (cheap: one indexed query, asked by /auth/status for admins)."""
    q = select(Proposal.kind, func.count(Proposal.id)).join(Comic, Comic.id == Proposal.comic_id).where(
        Proposal.status == "pending", Comic.missing.is_(False)).group_by(Proposal.kind)
    return {kind: n for kind, n in db.execute(q)}


def _current(comic: Comic, kind: str):
    if kind == "description":
        return comic.summary
    return json.loads(comic.creators_json or "{}")


def listing(db: Session, kind: str | None = None) -> list[dict]:
    rows = db.scalars(_pending(kind).order_by(Comic.series_name, Comic.number_value, Comic.file_name))
    return [{
        "id": p.id, "kind": p.kind, "comic_id": p.comic_id, "file_name": p.comic.file_name,
        "series": p.comic.series_name, "number": p.comic.number, "source": p.source,
        "payload": {k: v for k, v in json.loads(p.payload_json).items() if k != "_edited"},
        "edited": bool(json.loads(p.payload_json).get("_edited")), "current": _current(p.comic, p.kind),
        "created_at": p.created_at.isoformat(),
    } for p in rows]


INLINE_APPLY_MAX = 20  # more ids than this are applied by the apply_proposals job (one sidecar per comic)


def apply(db: Session, ids: list[int], ctx=None) -> dict:
    """Writes the chosen proposals into their comics (+ sidecar). A description written by hand meanwhile
    (summary locked) is never replaced: that proposal is marked rejected and counted as skipped.
    Only pending rows are touched, so running it again (a retried job) skips what is done. With a job
    context ``ctx`` it reports progress per comic, steps aside between two of them and records a failing comic with
    ``ctx.fail_item`` (the proposal id; the row stays pending) instead of raising. Each proposal and its comic are read
    when their turn comes: one decided, edited or written over by hand while the job runs counts as it is then."""
    from .. import jobs

    applied = skipped = failed = 0
    todo = list(db.scalars(_pending().with_only_columns(Proposal.id).where(Proposal.id.in_(ids or []))
                           .order_by(Proposal.id)))
    if ctx is not None:
        ctx.update(progress=0, total=len(todo))
    for i, pid in enumerate(todo):
        if ctx is None:
            applied, skipped = (applied + 1, skipped) if _apply(db, pid) else (applied, skipped + 1)
            continue
        jobs.yield_point(ctx, todo[i:], db, done={"applied": applied, "skipped": skipped, "failed": failed})
        p = db.get(Proposal, pid)
        if p is None or not jobs._fresh(db, p) or p.status != "pending":
            continue  # decided meanwhile
        name = p.comic.file_name
        ctx.update(progress=i, message=name)
        try:
            with jobs.dump_guard(db, p.comic):
                if not jobs._fresh(db, p) or p.status != "pending" or not jobs._fresh(db, p.comic):
                    continue
                done = _apply(db, pid)
        except Exception as exc:  # noqa: BLE001 - this comic stays as it was, its proposal stays pending for a retry
            db.rollback()
            ctx.fail_item(pid, f"{name}: {exc}")
            failed += 1
            continue
        applied += done
        skipped += not done
    db.commit()
    if ctx is not None:
        ctx.update(progress=len(todo))
    out = jobs.tally(ctx, applied=applied, skipped=skipped, failed=failed)
    return out if out["failed"] else {"applied": out["applied"], "skipped": out["skipped"]}


def _apply(db: Session, proposal_id: int) -> bool:
    """One pending proposal; False: the value was set by hand meanwhile, the proposal is rejected. Commits."""
    p = db.get(Proposal, proposal_id)
    comic, payload = p.comic, json.loads(p.payload_json)
    edited = bool(payload.pop("_edited", False))  # the admin's own version: applied as a hand edit
    if p.kind == "description":
        text = (payload.get("text") or "").strip()
        if not text or ("summary" in locked_fields(comic) and not edited):
            p.status, p.decided_at = "rejected", utcnow()
            db.commit()
            return False
        comic.summary = text  # not locked: a hand edit or a better ComicVine match can still replace it
        if edited:
            lock(comic, "summary")
    elif p.kind == "creators":
        if "creators" in locked_fields(comic) and not edited:
            p.status, p.decided_at = "rejected", utcnow()  # the names were set by hand meanwhile
            db.commit()
            return False
        merged = json.loads(comic.creators_json or "{}")
        for role, names in (payload or {}).items():
            # an edited list is the final one for its role; a found one only adds names
            merged[role] = list(names) if edited else list(dict.fromkeys((merged.get(role) or []) + list(names)))
        comic.creators_json = json.dumps(merged, ensure_ascii=False)
        if edited:
            lock(comic, "creators")
    p.status, p.decided_at = "applied", utcnow()
    db.flush()
    save_sidecar(db, comic)
    db.commit()  # the sidecar is written: keep the row in step even if a later one fails
    return True


def reject(db: Session, ids: list[int]) -> dict:
    rows = db.scalars(select(Proposal).where(Proposal.id.in_(ids or []), Proposal.status == "pending")).all()
    for p in rows:
        p.status, p.decided_at = "rejected", utcnow()
    db.commit()
    return {"rejected": len(rows)}


# why a proposal the admin chose was not written (the frontend translates these)
BY_HAND = "This was written by hand in the meantime, and that stays."
NO_TEXT = "There is no text to write."
FILE_AWAY = "The file is not in the library now; the proposal waits until it is back."
DECIDED = "This proposal was already applied or rejected"


def not_applied(db: Session, ids: list[int]) -> list[dict]:
    """After ``apply``: the proposals of ``ids`` it did not write, as [{id, reason}]."""
    rows = {p.id: p for p in db.scalars(select(Proposal).where(Proposal.id.in_(ids)))}
    out = []
    for pid in ids:
        p = rows.get(pid)
        if p is not None and p.status == "applied":
            continue
        reason = DECIDED
        if p is not None and p.status == "pending":
            reason = FILE_AWAY
        elif p is not None and p.kind == "description" and not (json.loads(p.payload_json).get("text") or "").strip():
            reason = NO_TEXT
        elif p is not None and ("summary" if p.kind == "description" else p.kind) in locked_fields(p.comic):
            reason = BY_HAND
        out.append({"id": pid, "reason": reason})
    return out
