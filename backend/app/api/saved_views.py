"""Saved views of a library page (services/saved_views.py): list, save, rename or update, reorder, delete.

Per user (``current_user``): a user sees and changes only their own views, of the libraries they may open.
Database only: no request here touches the collection.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Library, User
from ..security import current_user
from ..services import saved_views
from .common import DbId, IdList, PathId

router = APIRouter(prefix="/api", tags=["saved views"])


def _error(exc: Exception):
    if isinstance(exc, LookupError):
        raise HTTPException(404, str(exc))
    raise HTTPException(400, str(exc))


@router.get("/saved-views")
def list_views(library_id: DbId | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return saved_views.listing(db, user, library_id)


class ViewIn(BaseModel):
    library_id: DbId
    name: str = Field(max_length=500)
    params: dict[str, str | list[str]] = Field(default_factory=dict, max_length=20)


@router.post("/saved-views")
def create_view(body: ViewIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        view = saved_views.create(db, user, body.library_id, body.name, body.params)
    except (saved_views.ViewError, LookupError) as exc:
        _error(exc)
    db.commit()
    return saved_views.as_dict(view, db.get(Library, view.library_id))


class ViewChange(BaseModel):
    name: str | None = Field(default=None, max_length=500)
    params: dict[str, str | list[str]] | None = Field(default=None, max_length=20)


@router.patch("/saved-views/{view_id}")
def change_view(view_id: PathId, body: ViewChange, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        view = saved_views.change(db, user, view_id, body.name, body.params)
    except (saved_views.ViewError, LookupError) as exc:
        _error(exc)
    db.commit()
    return saved_views.as_dict(view, db.get(Library, view.library_id))


class ViewOrder(BaseModel):
    ids: IdList


@router.put("/saved-views/order")
def order_views(body: ViewOrder, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        saved_views.reorder(db, user, body.ids)
    except LookupError as exc:
        _error(exc)
    db.commit()
    return {"ok": True}


@router.delete("/saved-views/{view_id}")
def delete_view(view_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        saved_views.remove(db, user, view_id)
    except LookupError as exc:
        _error(exc)
    db.commit()
    return {"ok": True}
