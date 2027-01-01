"""AI reading plans per universe (services/reading_plans.py): list, view as a map, ask for a new one."""

import json

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import jobs
from ..db import get_db
from ..models import Comic, ReadingPlan, StoryDate, User
from ..security import current_user, require_admin
from ..services import order_corrections, publication_order, reading_plans, story_dates
from ..services.library import hold_writes
from .common import DbId, IdList, PathId, comic_summary, progress_map, readable_by_all

router = APIRouter(prefix="/api/plans", tags=["plans"])


def _plan_brief(p: ReadingPlan, db: Session | None = None, names: reading_plans.Names | None = None) -> dict:
    data = json.loads(p.plan_json or "{}")
    nodes = data.get("nodes") or []
    if publication_order.is_published(p):  # worked out when it is opened: its counts are too
        counts = publication_order.brief(db, p, names) if db is not None else {"comic_count": 0, "new_matching": 0}
        return _stored_brief(p, nodes) | {"steps": 0, "scope_kind": p.scope_kind} | counts
    return _stored_brief(p, nodes) | {
        "comic_count": sum(len(n.get("comic_ids") or []) for n in nodes),
        # 0.50: a character's or an event's plan, and the matching comics that came since it was drawn
        "scope_kind": p.scope_kind if reading_plans.is_scoped(p) else "universe",
        "new_matching": len(reading_plans.new_matching(db, p, names)) if db is not None and reading_plans.is_scoped(p) else 0}


def _stored_brief(p: ReadingPlan, nodes: list[dict]) -> dict:
    return {"id": p.id, "universe": p.universe, "kind": p.kind, "title": p.title, "summary": p.summary,
            "focus": p.focus, "source": p.source, "language": p.language,
            "locked": bool(p.locked),
            "created_at": p.created_at.isoformat() + "Z", "steps": len(nodes),
            "updated_at": p.updated_at.isoformat() + "Z" if p.updated_at else None,
            "last_diff": json.loads(p.last_diff_json) if p.last_diff_json else None,
            "scope_name": p.scope_name, "mode": p.mode}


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
    names = reading_plans.Names(db)
    return [_plan_brief(p, db, names) for p in db.scalars(q)]


# --- a character's comics by when their stories were first published (services/publication_order.py) ------------------
# The page is worked out for whoever opens it and writes nothing; what the administrator changes is kept in one saved plan
# per name. A user limited to some libraries gets the order of the comics there, without the saved plan.

def _published(name: str | None, kind: str) -> tuple[str, str]:
    name = publication_order.clean_name(name)
    if not name:
        raise HTTPException(400, "Give the name of a character or a team")
    if kind not in publication_order.KINDS:
        raise HTTPException(400, "Reading plans are for comics and manga")
    return name, kind


@router.get("/published")
def published_order(name: str, kind: str = "comic", guests: bool = False, db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    name, kind = _published(name, kind)
    return publication_order.view(db, user.id, name, kind, with_guests=guests, admin=user.is_admin)


@router.get("/published/offer")
def published_offer(name: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Whether a name that was searched for or clicked has an order to read, per kind of library."""
    return publication_order.offer(db, name)


class PublishedIn(BaseModel):
    name: str
    kind: str = "comic"


def _open_order(db: Session, body: PublishedIn, ids: list[int]) -> ReadingPlan:
    """The saved order a change goes to, made when there is none. ``ids``: the comics it is about. The write lock is taken
    before the order is read: its changes are one JSON value, so of two made at one moment the later would take the
    other back, and one could still get into an order locked meanwhile."""
    name, kind = _published(body.name, body.kind)
    hold_writes(db)
    try:
        plan = publication_order.ensure(db, name, kind)
        reading_plans.ensure_unlocked(db, plan)  # after the flush: nobody can lock it any more
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409 if str(exc) == reading_plans.LOCKED else 404, str(exc)) from None
    if ids and set(ids) - set(publication_order.candidates(db, plan.scope_name or name, kind)):
        db.rollback()
        raise HTTPException(404, "This comic is not one of the character's")
    return plan


def _changed(db: Session, plan: ReadingPlan) -> dict:
    db.commit()
    return {"plan_id": plan.id}


@router.post("/published")
def save_published(body: PublishedIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Keeps the order in the list of reading plans (the first change does so by itself)."""
    return _changed(db, _open_order(db, body, []))


Year = Annotated[int, Field(ge=story_dates.FIRST_YEAR, le=2100)]
Month = Annotated[int, Field(ge=1, le=12)]


class StoryDateIn(PublishedIn):
    comic_id: DbId
    year: Year | None = None
    month: Month | None = None
    year_to: Year | None = None
    month_to: Month | None = None
    writer: Annotated[str, Field(max_length=255)] | None = None


@router.put("/published/comic")
def set_story_date(body: StoryDateIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """When the stories in a comic were first published and who wrote them, by the user: it counts in every order the comic
    is in, before anything the app finds out. Nothing given: back to what the app finds out."""
    writer = " ".join((body.writer or "").split()) or None
    if body.year is None and (body.month or body.year_to or body.month_to):
        raise HTTPException(400, "Give the year the story was first published")
    if body.month_to and not body.year_to:
        raise HTTPException(400, "Give the year of the last issue")
    if body.year_to and (body.year_to, body.month_to or 12) < (body.year, body.month or 1):
        raise HTTPException(400, "The last issue cannot be older than the first")
    plan = _open_order(db, body, [body.comic_id])
    row = db.get(StoryDate, (body.comic_id, story_dates.USER))
    if body.year is None and writer is None:
        if row is not None:
            db.delete(row)
        return _changed(db, plan)
    if row is None:
        row = StoryDate(comic_id=body.comic_id, source=story_dates.USER)
        db.add(row)
    row.year, row.month, row.year_to, row.month_to, row.writer, row.by = (
        body.year, body.month, body.year_to, body.month_to, writer, user.username)
    return _changed(db, plan)


class PlaceIn(PublishedIn):
    comic_id: DbId
    anchor: DbId | None = None  # the comic it goes next to; None: back to where its date puts it
    side: Literal["before", "after"] = "after"


@router.put("/published/place")
def place_comic(body: PlaceIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    if body.anchor == body.comic_id:
        raise HTTPException(400, "Choose another comic to put it next to")
    plan = _open_order(db, body, [i for i in (body.comic_id, body.anchor) if i])
    order_corrections.write(plan, order_corrections.moved(order_corrections.read(plan), body.comic_id, body.anchor, body.side))
    return _changed(db, plan)


class MembersIn(PublishedIn):
    comic_ids: IdList
    to: Literal["out", "in", "auto"]  # taken out | a guest that belongs to it | as the app finds


@router.put("/published/members")
def set_members(body: MembersIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    plan, ids = _open_order(db, body, list(body.comic_ids)), set(body.comic_ids)
    data = order_corrections.read(plan)
    order_corrections.write(plan, data | {"out": data["out"] | ids if body.to == "out" else data["out"] - ids,
                                          "in": data["in"] | ids if body.to == "in" else data["in"] - ids})
    return _changed(db, plan)


class DateWithAiIn(PublishedIn):
    guests: bool = False
    provider: str | None = None


@router.post("/published/date")
def date_with_ai(body: DateWithAiIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Queues the AI question about the undated comics of the page (services/story_dates_ai.py)."""
    from ..services import story_dates_ai

    name, kind = _published(body.name, body.kind)
    plan, name = publication_order.find(db, name, kind)
    if plan is not None and plan.locked:
        raise HTTPException(409, reading_plans.LOCKED)
    todo = story_dates_ai.undated(db, name, kind, body.guests)
    if not todo:
        raise HTTPException(400, "The AI was already asked about every comic without a date")
    return {"comics": len(todo), "job_id": jobs.enqueue(story_dates_ai.JOB, {
        "name": name, "kind": kind, "guests": body.guests, "provider": body.provider}, by_owner=True)}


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
    hold_writes(db)  # an order by publication is kept with every change made so far, and with none after it
    p = db.get(ReadingPlan, plan_id)
    if p is None:
        raise HTTPException(404, "Reading plan not found")
    if publication_order.is_published(p):  # its order is kept as it is now, or worked out again
        publication_order.set_lock(db, p, body.locked)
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
    if publication_order.is_published(p):  # no AI and no job: worked out from the library as it is now
        diff = publication_order.recalculate(db, p)
        db.commit()
        return {"diff": diff}
    return {"job_id": jobs.enqueue("reading_plan_recalc", {"plan_id": p.id, "provider": body.provider,
                                                           "lang": body.lang, "by": user.username}, by_owner=True)}


class RecalcAllIn(RecalcIn):
    universe: str | None = None
    kind: str | None = None


@router.post("/recalculate-all")
def recalculate_all(body: RecalcAllIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """One job per plan (of one universe, or all), one after another on the AI lane. Locked plans are left alone, and so
    are orders by publication date: they are worked out whenever they are opened."""
    q = select(ReadingPlan.id).where(ReadingPlan.locked.is_not(True), ReadingPlan.mode.is_(None)).order_by(ReadingPlan.id)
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
