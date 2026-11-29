"""Hidden audiobooks, video courses and podcasts of in-place libraries.

"Remove" in an in-place library never moves a file (services/write_guard.py): the row is hidden like a trashed one
(``trashed`` true, so every list leaves it out; id, progress and links kept) and a trash item records it with
``hidden`` set and the item's own place as its trash path. "Restore" in the trash page shows it again (the database
only); "Delete forever" and "Empty trash" never touch such an item (the next scan would only bring the files back).
The scans of these kinds skip a folder (or file) whose row is hidden, so no second row is made for it.
Comics, books and magazines use the same idea in services/trash.py (``_hide``)."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..models import Audiobook, Podcast, TrashItem, VideoCourse, utcnow

_FIELD = {Audiobook: "audiobook_id", VideoCourse: "video_id", Podcast: "podcast_id"}
_FORMAT = {Audiobook: "audiobook", VideoCourse: "video", Podcast: "podcast"}


def hidden_paths(db: Session, model, library_id: int) -> set[str]:
    """The paths of the library's hidden rows of ``model`` (the scans skip them)."""
    return set(db.scalars(select(model.path).where(model.library_id == library_id, model.trashed.is_(True))))


def hide(db: Session, obj, reason: str = "manual") -> TrashItem:
    """Hides an audiobook, course or podcast of an in-place library; nothing on the disk changes. Commits."""
    field = _FIELD[type(obj)]
    if obj.trashed:
        item = db.scalar(select(TrashItem).where(getattr(TrashItem, field) == obj.id).order_by(TrashItem.id.desc()))
        if item is not None:
            return item
        raise FileNotFoundError("Already hidden")
    path = Path(obj.path)
    title = getattr(obj, "title", None) or path.name
    item = TrashItem(comic_id=None, original_path=str(path), trash_path=str(path), file_name=path.name,
                     file_size=int(getattr(obj, "total_size", 0) or 0), library_name=obj.library.name, reason=reason,
                     trashed_at=utcnow(), progress_json="[]", hidden=True,
                     snapshot_json=json.dumps({"series": getattr(obj, "author", None) or "", "title": title,
                                               "format": _FORMAT[type(obj)], "file_missing": True, "hidden": True},
                                              ensure_ascii=False),
                     **{field: obj.id})
    db.add(item)
    obj.trashed = True
    db.commit()
    audit.record("hide", None, path.name, path, None, reason=reason, **{field.removesuffix("_id"): obj.id})
    return item


def unhide(db: Session, item: TrashItem) -> None:
    """Shows a hidden audiobook, course or podcast again (the caller commits)."""
    for model, field in _FIELD.items():
        obj_id = getattr(item, field)
        if obj_id:
            obj = db.get(model, obj_id)
            if obj is None or not obj.trashed or obj.path != item.trash_path:
                raise ValueError("The record is gone")
            obj.trashed = False
            db.delete(item)
            db.flush()
            audit.record("unhide", None, item.file_name, None, item.trash_path, **{field.removesuffix("_id"): obj_id})
            return
    raise ValueError("Not a hidden audiobook, course or podcast")
