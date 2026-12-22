"""Saved views: a library page a user keeps under a name ("Night Owl · TPB", "Space Opera omnibuses").

A saved view is a query, not a list: it stores the library and the page's URL parameters (layout, formats, search
text, sort, reading status, language) and the page runs the same query again when it is opened, so new items show up
in it by themselves. That is why it is a small table of its own and not a kind of shelf: shelves hold items
(``shelf_items``) and everything that reads them (counts, the shelf filter, the picker on a book page) expects that.

Per user and never shared: a user sees, changes and orders only their own views, and only views of libraries they
may open (not the Dump, not a switched-off library). Removing a library or a user removes their views
(``ON DELETE CASCADE``). Everything here reads and writes the database only.
"""

from __future__ import annotations

import json
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (KIND_ARTBOOK, KIND_BOOK, KIND_COMIC, KIND_MAGAZINE, KIND_MANGA, Library, SavedView, User,
                      formats_for_kind)
from .browse_sort import COMIC_SORTS, SERIES_SORTS
from .library import hidden_library_ids

MAX_NAME = 100
MAX_VIEWS = 200
MAX_TEXT = 200
# The library kinds whose page has the Series / Covers layouts and the filters a view keeps
KINDS = (KIND_COMIC, KIND_MANGA, KIND_MAGAZINE, KIND_ARTBOOK, KIND_BOOK)
LAYOUTS = ("titles", "series", "comics")  # "titles": by character and title (comic libraries); "comics": Covers
STATUSES = ("unread", "reading", "read")
_LANGUAGE = re.compile(r"^(unknown|[a-z]{2,3})$")


class ViewError(ValueError):
    pass


def _name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise ViewError("A saved view needs a name")
    if len(name) > MAX_NAME:
        raise ViewError("The name of the view is too long")
    return name


def clean_params(params: dict, kind: str) -> dict[str, str]:
    """The parameters a view may keep, checked; anything else is dropped, a wrong value is refused."""
    if not isinstance(params, dict):
        raise ViewError("Unknown view settings")
    out: dict[str, str] = {}
    view = str(params.get("view") or "series")
    if view not in LAYOUTS or (view == "titles" and kind != KIND_COMIC):
        raise ViewError("Unknown layout")
    out["view"] = view
    fmt = params.get("format") or ""
    if isinstance(fmt, list):
        fmt = ",".join(str(f) for f in fmt)
    formats = [f for f in dict.fromkeys(str(fmt).split(",")) if f]
    allowed = set(formats_for_kind(kind)) | {"book"}
    if any(f not in allowed for f in formats):
        raise ViewError("Unknown format")
    if formats:
        out["format"] = ",".join(formats)
    q = " ".join(str(params.get("q") or "").split())
    if len(q) > MAX_TEXT:
        raise ViewError("The search text is too long")
    if q:
        out["q"] = q
    sort = str(params.get("sort") or "")
    if sort:
        if sort not in (COMIC_SORTS if view == "comics" else SERIES_SORTS):
            raise ViewError("Unknown sort")
        out["sort"] = sort
    status = str(params.get("status") or "")
    if status:
        if status not in STATUSES:
            raise ViewError("Unknown reading status")
        out["status"] = status
    language = str(params.get("language") or "")
    if language and view == "comics":
        if not _LANGUAGE.match(language):
            raise ViewError("Unknown language")
        out["language"] = language
    return out


def _library(db: Session, library_id: int) -> Library:
    lib = db.get(Library, library_id)
    if lib is None or lib.is_dump or not lib.enabled or lib.kind not in KINDS:
        raise LookupError("Library not found")
    return lib


def _taken(db: Session, user_id: int, library_id: int, name: str, but: int | None = None) -> bool:
    q = select(SavedView.id).where(SavedView.user_id == user_id, SavedView.library_id == library_id,
                                   func.lower(SavedView.name) == name.lower())
    if but is not None:
        q = q.where(SavedView.id != but)
    return db.scalar(q) is not None


def as_dict(v: SavedView, lib: Library) -> dict:
    try:
        params = json.loads(v.params_json or "{}")
    except ValueError:
        params = {}
    return {"id": v.id, "name": v.name, "library_id": v.library_id, "library_name": lib.name,
            "library_kind": lib.kind, "position": v.position, "params": params if isinstance(params, dict) else {}}


def listing(db: Session, user: User, library_id: int | None = None) -> list[dict]:
    """The user's views in their order (of one library, or every library they may open)."""
    q = (select(SavedView, Library).join(Library, Library.id == SavedView.library_id)
         .where(SavedView.user_id == user.id, SavedView.library_id.not_in(hidden_library_ids()))
         .order_by(SavedView.position, SavedView.id))
    if library_id is not None:
        q = q.where(SavedView.library_id == library_id)
    return [as_dict(v, lib) for v, lib in db.execute(q)]


def create(db: Session, user: User, library_id: int, name: str, params: dict) -> SavedView:
    lib = _library(db, library_id)
    name = _name(name)
    if _taken(db, user.id, lib.id, name):
        raise ViewError("You already have a view of that name in this library")
    count = db.scalar(select(func.count()).select_from(SavedView).where(SavedView.user_id == user.id)) or 0
    if count >= MAX_VIEWS:
        raise ViewError("Too many saved views")
    last = db.scalar(select(func.max(SavedView.position)).where(SavedView.user_id == user.id))
    view = SavedView(user_id=user.id, library_id=lib.id, name=name, position=(last or 0) + 1,
                     params_json=json.dumps(clean_params(params, lib.kind), sort_keys=True))
    db.add(view)
    db.flush()
    return view


def own(db: Session, user: User, view_id: int) -> SavedView:
    view = db.get(SavedView, view_id)
    if view is None or view.user_id != user.id:
        raise LookupError("Saved view not found")
    return view


def change(db: Session, user: User, view_id: int, name: str | None = None, params: dict | None = None) -> SavedView:
    """Rename a view and/or keep the page's current filters in it."""
    view = own(db, user, view_id)
    lib = _library(db, view.library_id)
    if name is not None:
        name = _name(name)
        if _taken(db, user.id, lib.id, name, but=view.id):
            raise ViewError("You already have a view of that name in this library")
        view.name = name
    if params is not None:
        view.params_json = json.dumps(clean_params(params, lib.kind), sort_keys=True)
    return view


def reorder(db: Session, user: User, ids: list[int]) -> None:
    """Put the user's views in the order of ``ids``; views left out keep their place after them."""
    mine = list(db.scalars(select(SavedView).where(SavedView.user_id == user.id)
                           .order_by(SavedView.position, SavedView.id)))
    by_id = {v.id: v for v in mine}
    if any(i not in by_id for i in ids):
        raise LookupError("Saved view not found")
    ordered = [by_id[i] for i in dict.fromkeys(ids)] + [v for v in mine if v.id not in set(ids)]
    for position, v in enumerate(ordered, start=1):
        v.position = position


def remove(db: Session, user: User, view_id: int) -> None:
    db.delete(own(db, user, view_id))
