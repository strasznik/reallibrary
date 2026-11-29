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


def _snap(item: TrashItem) -> dict:
    try:
        return json.loads(item.snapshot_json or "{}")
    except ValueError:
        return {}


def hidden_course_rels(db: Session, course_id: int) -> set[str]:
    """The relative paths of a course's hidden lessons and attachments (``hide_part``)."""
    out = set()
    for snap in db.scalars(select(TrashItem.snapshot_json).where(TrashItem.video_id == course_id,
                                                                  TrashItem.hidden.is_(True))):
        try:
            data = json.loads(snap or "{}")
        except ValueError:
            continue
        if data.get("part") and isinstance(data.get("rel_path"), str):
            out.add(data["rel_path"])
    return out


def hidden_episode_keys(db: Session, podcast_id: int) -> set[str]:
    """The keys of a podcast's hidden episodes (``hide_episode``)."""
    out = set()
    for snap in db.scalars(select(TrashItem.snapshot_json).where(TrashItem.podcast_id == podcast_id,
                                                                  TrashItem.hidden.is_(True))):
        try:
            data = json.loads(snap or "{}")
        except ValueError:
            continue
        if data.get("part") and isinstance(data.get("episode"), str):
            out.add(data["episode"])
    return out


def hide_episode(db: Session, p: Podcast, key: str, title: str) -> TrashItem:
    """Hides one episode of an in-place podcast (database only; the podcast is read again without it). Commits."""
    from . import podcasts

    place = Path(p.path) / key
    item = TrashItem(comic_id=None, podcast_id=p.id, original_path=str(place), trash_path=str(place), file_name=key,
                     file_size=0, library_name=p.library.name, reason="manual", trashed_at=utcnow(),
                     progress_json="[]", hidden=True,
                     snapshot_json=json.dumps({"series": p.title, "title": title, "format": "episode", "part": True,
                                               "hidden": True, "file_missing": True, "episode": key},
                                              ensure_ascii=False))
    db.add(item)
    db.commit()
    audit.record("hide", None, key, place, None, podcast=p.id, episode=True)
    podcasts.refresh(db, p)
    return item


def hide_part(db: Session, c: VideoCourse, rel: str, title: str, *, lesson: bool) -> TrashItem:
    """Hides one lesson or attachment of an in-place course (database only; the course is read again without it, and
    every later scan leaves it out). Commits."""
    from . import videos

    place = (Path(c.path) if c.is_folder else Path(c.path).parent) / rel
    item = TrashItem(comic_id=None, video_id=c.id, original_path=str(place), trash_path=str(place), file_name=Path(rel).name, file_size=0,
                     library_name=c.library.name, reason="manual", trashed_at=utcnow(), progress_json="[]", hidden=True,
                     snapshot_json=json.dumps({"series": c.title, "title": title,
                                               "format": "lesson" if lesson else "attachment", "video": True,
                                               "attachment": True, "lesson": lesson, "part": True, "hidden": True,
                                               "file_missing": True, "course_id": c.id, "rel_path": rel},
                                              ensure_ascii=False))
    db.add(item)
    db.commit()
    audit.record("hide", None, Path(rel).name, place, None, video=c.id, lesson=lesson)
    videos.refresh(db, c)
    return item


def unhide(db: Session, item: TrashItem) -> None:
    """Shows a hidden audiobook, course or podcast (or one lesson or attachment of a course) again (the caller
    commits)."""
    if _snap(item).get("part") and item.podcast_id:
        from . import podcasts

        p = db.get(Podcast, item.podcast_id)
        db.delete(item)
        db.flush()
        audit.record("unhide", None, item.file_name, None, item.trash_path, podcast=item.podcast_id)
        if p is not None and not p.trashed:
            db.commit()
            podcasts.refresh(db, p)
        return
    if _snap(item).get("part") and item.video_id:
        from . import videos

        c = db.get(VideoCourse, item.video_id)
        db.delete(item)
        db.flush()
        audit.record("unhide", None, item.file_name, None, item.trash_path, video=item.video_id)
        if c is not None and not c.trashed:
            db.commit()
            videos.refresh(db, c)
        return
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
