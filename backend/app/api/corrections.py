"""The corrections review (Admin -> Tools -> Corrections; services/corrections.py): the kinds with their counts, their
proposals page by page, applying and refusing them, the last runs and their undo.

Administrators only. Database only: the list is built by a job, and a selection above ``corrections.INLINE_MAX`` is
written by one ({"job_id", "queued"} instead of the result).
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import jobs
from ..db import get_db
from ..locks import DumpBusy
from ..models import Correction, CorrectionRun, User
from ..security import require_admin
from ..services import corrections as svc
from .common import MAX_ID, IdList, PathId

router = APIRouter(prefix="/api/admin/corrections", tags=["corrections"])

KindKey = Annotated[str, Field(min_length=1, max_length=64)]
Offset = Annotated[int, Query(ge=0, le=MAX_ID)]
Limit = Annotated[int, Query(ge=1, le=200)]


class Selection(BaseModel):
    """The corrections of a kind a click means: ``ids``, and with ``ticked`` every one ticked by itself up to the id
    ``up_to`` (the kind's ``newest``, as the page showed it) without those in ``without``."""

    kind: KindKey
    ids: IdList = []
    ticked: bool = False
    without: IdList = []
    up_to: int = Field(default=0, ge=0, le=MAX_ID)


class LeaveIn(Selection):
    every: bool = False  # the whole list as the page showed it, also what is not ticked by itself


class Ids(BaseModel):
    ids: IdList


def _known(key: str) -> None:
    if key not in svc.load():
        raise HTTPException(404, "Unknown kind of correction")


def _chosen(db: Session, body: Selection) -> list[int]:
    _known(body.kind)
    ids = svc.chosen(db, body.kind, body.ids, ticked=body.ticked, every=isinstance(body, LeaveIn) and body.every,
                     without=body.without, up_to=body.up_to)
    if not ids:
        raise HTTPException(400, svc.NOTHING)
    return ids


def _write(db: Session, work, job_type: str, run_id: int, ids: list[int]) -> dict:
    """A few corrections right away, many by a job."""
    if len(ids) > svc.INLINE_MAX:
        return {"job_id": jobs.enqueue(job_type, {"run_id": run_id, "ids": ids}, dedupe=False, by_owner=True),
                "run_id": run_id, "queued": len(ids)}
    try:
        return work(db, run_id, ids)
    except DumpBusy as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("")
def overview(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return svc.overview(db)


@router.get("/items")
def items(kind: Annotated[str, Query(min_length=1, max_length=64)], state: Literal["open", "left"] = "open",
          offset: Offset = 0, limit: Limit = 100, db: Session = Depends(get_db),
          user: User = Depends(require_admin)):
    """A page of a kind's proposals, or (``left``) of the refused ones."""
    _known(kind)
    return svc.listing(db, kind, state, offset, limit)


@router.post("/run", status_code=202)
def run(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """"Look again": the list is made anew by a job (``already``: one is under way)."""
    if svc.busy(db, svc.JOB_SCAN):
        return {"already": True}
    return {"job_id": jobs.enqueue(svc.JOB_SCAN, by_owner=True)}


@router.post("/apply")
def apply(body: Selection, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Writes the chosen corrections as one run: {"run_id", "done", "skipped": [{"id", "label", "reason"}]}."""
    ids = _chosen(db, body)
    return _write(db, svc.apply, svc.JOB_APPLY, svc.start_run(db, body.kind, by=user.username), ids)


@router.post("/leave")
def leave(body: LeaveIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return {"left": svc.leave(db, _chosen(db, body), by=user.username)}


@router.post("/offer-again")
def offer_again(body: Ids, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return {"offered": svc.offer_again(db, body.ids)}


@router.get("/runs")
def runs(before: Offset = 0, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """What was applied, newest first, a portion at a time (``before``: the id of the last run shown): every run can be
    undone, however old."""
    return {"total": db.scalar(select(func.count(CorrectionRun.id))) or 0, "items": svc.runs(db, before)}


@router.get("/runs/{run_id}")
def run_items(run_id: PathId, offset: Offset = 0, limit: Limit = 100, db: Session = Depends(get_db),
              user: User = Depends(require_admin)):
    """What one run wrote, a page of it."""
    try:
        return svc.run_items(db, run_id, offset, limit)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None


def _undo(db: Session, run_id: int, ids: list[int]) -> dict:
    if not ids:
        raise HTTPException(400, svc.NOTHING_BACK)
    return _write(db, svc.undo, svc.JOB_UNDO, run_id, ids)


@router.post("/runs/{run_id}/undo")
def undo_run(run_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Puts every value back that still is the one the run wrote."""
    if db.get(CorrectionRun, run_id) is None:
        raise HTTPException(404, svc.NOT_FOUND)
    return _undo(db, run_id, svc.to_undo(db, run_id))


@router.post("/{correction_id}/undo")
def undo_one(correction_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    row = db.get(Correction, correction_id)
    if row is None:
        raise HTTPException(404, svc.NOT_FOUND)
    return _undo(db, row.run_id or 0, [row.id] if row.status == svc.APPLIED else [])
