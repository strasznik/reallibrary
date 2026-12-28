"""AI reading plans per universe (services/reading_plans.py): list, view as a map, ask for a new one."""

import json

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import jobs
from ..db import get_db
from ..models import Comic, ReadingPlan, User
from ..security import current_user, require_admin
from ..services import reading_plans
from .common import IdList, PathId, comic_summary, progress_map, readable_by_all

router = APIRouter(prefix="/api/plans", tags=["plans"])


def _plan_brief(p: ReadingPlan, db: Session | None = None) -> dict:
    data = json.loads(p.plan_json or "{}")
    nodes = data.get("nodes") or []
    return {"id": p.id, "universe": p.universe, "kind": p.kind, "title": p.title, "summary": p.summary,
            "focus": p.focus, "source": p.source, "language": p.language,
            "locked": bool(p.locked),
            "created_at": p.created_at.isoformat() + "Z", "steps": len(nodes),
            "updated_at": p.updated_at.isoformat() + "Z" if p.updated_at else None,
            "last_diff": json.loads(p.last_diff_json) if p.last_diff_json else None,
            "comic_count": sum(len(n.get("comic_ids") or []) for n in nodes),
            # 0.50: a character's or an event's plan, and the matching comics that came since it was drawn
            "scope_kind": p.scope_kind if reading_plans.is_scoped(p) else "universe", "scope_name": p.scope_name,
            "new_matching": len(reading_plans.new_matching(db, p)) if db is not None and reading_plans.is_scoped(p)
            else 0}


@router.get("/universes")
def list_universes(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return reading_plans.universes(db)


@router.get("")
def list_plans(universe: str | None = None, kind: str | None = None, db: Session = Depends(get_db),
               user: User = Depends(current_user), scope: str | None = None):
    """0.50: ``scope`` "character" | "event" | "scoped" (both) lists those plans; a universe's list never holds them."""
    from sqlalchemy import or_

    q = select(ReadingPlan).order_by(ReadingPlan.id.desc())
    if scope in reading_plans.SCOPES:
        q = q.where(ReadingPlan.scope_kind == scope)
    elif scope == "scoped":
        q = q.where(ReadingPlan.scope_kind.in_(reading_plans.SCOPES))
    else:
        q = q.where(or_(ReadingPlan.scope_kind.is_(None), ReadingPlan.scope_kind.not_in(reading_plans.SCOPES)))
    if universe:
        q = q.where(ReadingPlan.universe == universe)
    if kind:
        q = q.where(ReadingPlan.kind == kind)
    return [_plan_brief(p, db) for p in db.scalars(q)]


@router.get("/{plan_id}")
def get_plan(plan_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = db.get(ReadingPlan, plan_id)
    if p is None:
        raise HTTPException(404, "Reading plan not found")
    data = json.loads(p.plan_json or "{}")
    ids = [i for n in data.get("nodes") or [] for i in n.get("comic_ids") or []]
    comics = {c.id: c for c in db.scalars(select(Comic).where(Comic.id.in_(ids)))
              if user.is_admin or readable_by_all(c)} if ids else {}
    progress = progress_map(db, user.id, list(comics))
    nodes = []
    for n in data.get("nodes") or []:
        # a comic deleted or trashed since the plan was made drops out of its step
        items = [comic_summary(comics[i], progress.get(i)) for i in n.get("comic_ids") or []
                 if i in comics and not comics[i].missing and not comics[i].trashed]
        nodes.append({"key": n["key"], "label": n.get("label") or "", "note": n.get("note"),
                      "phase": n.get("phase"), "comics": items, "missing": not n.get("comic_ids")})
    return _plan_brief(p, db) | {"nodes": nodes, "edges": data.get("edges") or []}


class PlanIn(BaseModel):
    universe: str
    kind: str = "comic"
    focus: str | None = None
    provider: str | None = None
    lang: str = "en"


@router.post("")
def request_plan(body: PlanIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Queues the AI job; the plan appears in the list when it is done."""
    if body.kind not in reading_plans.PLAN_KINDS:
        raise HTTPException(400, "Reading plans are for comics and manga")
    if not any(u["universe"] == body.universe and u["kind"] == body.kind for u in reading_plans.universes(db)):
        raise HTTPException(404, "Nothing of this universe is in the library")
    focus = (body.focus or "").strip()[:reading_plans.MAX_FOCUS] or None
    job_id = jobs.enqueue("reading_plan", {"universe": body.universe, "kind": body.kind, "focus": focus,
                                           "provider": body.provider, "lang": body.lang}, dedupe=False, by_owner=True)
    return {"job_id": job_id}


class ScopeIn(BaseModel):
    scope: str
    name: str
    kind: str = "comic"
    extra: IdList = []  # comics the user added by search


def _scope(body) -> tuple[str, str, str]:
    name = " ".join((body.name or "").split())[:reading_plans.MAX_NAME]
    if body.scope not in reading_plans.SCOPES or not name:
        raise HTTPException(400, "Choose a character or an event and give its name")
    if body.kind not in reading_plans.PLAN_KINDS:
        raise HTTPException(400, "Reading plans are for comics and manga")
    return body.scope, name, body.kind


@router.post("/candidates")
def plan_candidates(body: ScopeIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.50: what a character's or an event's plan would read, for the user to edit (database only)."""
    scope, name, kind = _scope(body)
    return reading_plans.preview(db, scope, name, kind, list(body.extra))


class TieInsIn(ScopeIn):
    provider: str | None = None
    lang: str = "en"


@router.post("/tie-ins")
def request_tie_ins(body: TieInsIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.50 (shown already in the preview): the AI with a web search names the tie-ins / essential books
    in reading order (job ``plan_tie_ins``, AI lane, the user's request); the preview polls the result."""
    from ..models import PlanTieIns

    scope, name, kind = _scope(body)
    row = PlanTieIns(scope=scope, name=name, kind=kind, status="pending", by=user.username)
    db.add(row)
    db.commit()
    row.job_id = jobs.enqueue("plan_tie_ins", {"tie_ins_id": row.id, "provider": body.provider, "lang": body.lang},
                              dedupe=False, by_owner=True)
    db.commit()
    return reading_plans.tie_ins_view(db, row)


@router.get("/tie-ins/{tie_ins_id}")
def get_tie_ins(tie_ins_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..models import PlanTieIns

    row = db.get(PlanTieIns, tie_ins_id)
    if row is None:
        raise HTTPException(404, "Not found")
    return reading_plans.tie_ins_view(db, row)


class ScopedPlanIn(ScopeIn):
    item_ids: IdList
    excluded: IdList = []  # candidates the user took out (never added back by a recalculation)
    focus: str | None = None
    # 0.50: the tie-ins the preview showed (job plan_tie_ins) and the missing books the user kept (labels)
    tie_ins_id: int | None = None
    missing: Annotated[list[Annotated[str, Field(max_length=300)]], Field(max_length=200)] | None = None
    provider: str | None = None
    lang: str = "en"


@router.post("/scoped")
def request_scoped_plan(body: ScopedPlanIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.50: queues the AI job for a character's or an event's plan from the user's chosen comics."""
    scope, name, kind = _scope(body)
    if not body.item_ids:
        raise HTTPException(400, "Choose at least one comic")
    focus = (body.focus or "").strip()[:reading_plans.MAX_FOCUS] or None
    job_id = jobs.enqueue("reading_plan", {"scope": scope, "universe": name, "kind": kind, "focus": focus,
                                           "item_ids": list(body.item_ids), "excluded": list(body.excluded),
                                           "tie_ins_id": body.tie_ins_id, "missing": body.missing,
                                           "provider": body.provider, "lang": body.lang},
                          dedupe=False, by_owner=True)
    return {"job_id": job_id}


class LockIn(BaseModel):
    locked: bool


@router.put("/{plan_id}/lock")
def lock_plan(plan_id: PathId, body: LockIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Locks a plan or takes the lock off. A locked plan is not recalculated (alone or with all) and not deleted."""
    p = db.get(ReadingPlan, plan_id)
    if p is None:
        raise HTTPException(404, "Reading plan not found")
    p.locked = body.locked
    db.commit()
    return _plan_brief(p, db)


class RecalcIn(BaseModel):
    provider: str | None = None
    lang: str | None = None


@router.post("/{plan_id}/recalculate")
def recalculate(plan_id: PathId, body: RecalcIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The AI draws the plan again from the library as it is now (AI lane job; the old plan stays if it fails)."""
    p = db.get(ReadingPlan, plan_id)
    if p is None:
        raise HTTPException(404, "Reading plan not found")
    if p.locked:
        raise HTTPException(409, reading_plans.LOCKED)
    return {"job_id": jobs.enqueue("reading_plan_recalc", {"plan_id": p.id, "provider": body.provider,
                                                           "lang": body.lang, "by": user.username}, by_owner=True)}


class RecalcAllIn(RecalcIn):
    universe: str | None = None
    kind: str | None = None


@router.post("/recalculate-all")
def recalculate_all(body: RecalcAllIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """One job per plan (of one universe, or all), one after another on the AI lane. Locked plans are left alone."""
    q = select(ReadingPlan.id).where(ReadingPlan.locked.is_not(True)).order_by(ReadingPlan.id)
    if body.universe:
        q = q.where(ReadingPlan.universe == body.universe)
    if body.kind:
        q = q.where(ReadingPlan.kind == body.kind)
    ids = list(db.scalars(q))
    job_ids = [jobs.enqueue("reading_plan_recalc", {"plan_id": i, "provider": body.provider, "lang": body.lang,
                                                    "by": user.username}, by_owner=True) for i in ids]
    return {"plans": len(ids), "job_ids": job_ids}


@router.delete("/{plan_id}")
def delete_plan(plan_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    p = db.get(ReadingPlan, plan_id)
    if p is None:
        raise HTTPException(404, "Reading plan not found")
    if p.locked:
        raise HTTPException(409, reading_plans.LOCKED)
    db.delete(p)
    db.commit()
    return {"ok": True}
