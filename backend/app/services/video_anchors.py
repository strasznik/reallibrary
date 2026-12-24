"""Which folders of a video library are courses already, so that a scan never takes one apart (services/videos.py
``_walk`` guesses courses from folder names only where nobody decided yet).

* An anchor (``prepare``) is the path of a course with something of a user's on it. Such a folder is exactly one course
  at every scan, and a folder around it never is one: another cut would leave all of it on a row nobody sees. What
  counts, in the row (``_edited``): a typed or accepted field, a lesson's own title, a chosen order, cover or subtitle
  language (any lock), a category, a description. In other tables (``_used``): watching progress, a place in the queue
  or the favourites, a decided book link, own notes, confirmed YouTube videos, subtitles the app made or is making, a
  lesson or attachment in the trash or hidden, an applied correction. What does not, because the app makes it again by
  itself and nobody decided it: the lessons read from the disk, frame thumbnails, a book link or a category that is only
  suggested, finished jobs, a correction that was refused. A course that is missing (a disk that was away) keeps its
  place too, unless other courses were made from its files meanwhile.
* A course an earlier scan took apart is put together again (``_reunite``): the accepted course is missing and the
  courses below its folder hold exactly its files. It lives again with its category, locks, order and progress, and
  takes over what the parts got since: progress, subtitles the app made, lengths. Only on exact evidence: the same
  files with the same sizes, still on disk; no part was edited, linked, queued or matched, has notes, something in the
  trash or a subtitle job at work, or newer progress on a lesson the course has progress on. Else everything stays as it is
  (the parts count as anchors) and the log says why, once. Files on disk are never touched."""

from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..config import get_config
from ..models import (Correction, Favorite, Job, Library, OwnPlace, QueueItem, TrashItem, VideoCourse, VideoLink,
                      VideoProgress, VideoSubtitleFile, VideoYoutubeMatch, utcnow)

log = logging.getLogger(__name__)

_told: set[tuple[int, str]] = set()  # (course, reason) logged already


def prepare(db: Session, library: Library) -> set[str]:
    """The paths of the library that stay one course each. Puts courses together that an earlier scan took apart;
    commits."""
    rows = list(db.scalars(select(VideoCourse).where(VideoCourse.library_id == library.id,
                                                     VideoCourse.trashed.is_(False)).order_by(VideoCourse.path)))
    used = _used(db)
    live = {c.path: c for c in rows if not c.missing}
    anchors = {path for path, c in live.items() if _edited(c) or c.id in used}
    for c in rows:
        accepted = _edited(c)
        if not c.missing or not (accepted or c.id in used):
            continue
        parts = [p for path, p in live.items() if path.startswith(c.path + "/")]
        if not parts:
            if not any(str(p) in anchors for p in Path(c.path).parents):
                anchors.add(c.path)
            continue
        if accepted:
            cid, path = c.id, c.path
            try:
                why = _reunite(db, c, parts)
            except Exception as exc:  # noqa: BLE001 - the scan goes on with the courses as they are
                db.rollback()
                why = str(exc) or type(exc).__name__
            if why is None:
                for p in list(live):
                    if p.startswith(path + "/"):
                        del live[p]
                anchors = {a for a in anchors if not a.startswith(path + "/")} | {path}
                continue
            if (cid, why) not in _told:
                _told.add((cid, why))
                log.warning("Video course %s is missing and %d courses were made from its folder; they stay as they "
                            "are: %s", path, len(parts), why)
        anchors.update(path for path in live if path.startswith(c.path + "/"))
    return anchors


def _edited(c: VideoCourse) -> bool:
    """The row itself holds something of a user's. Older versions wrote a category and a description without a lock."""
    from .videos import locked

    return bool(locked(c) or c.category or c.description)


def _used(db: Session) -> set[int]:
    """The courses other tables hold something of a user's for."""
    out = _decided(db) | _trashed_parts(db) | _at_work(db)
    for column in (VideoProgress.course_id, VideoSubtitleFile.course_id):  # what ``_reunite`` can carry over
        out.update(db.scalars(select(column).distinct()))
    return out


def _decided(db: Session) -> set[int]:
    """The courses with a place on a list, a decided book link, notes, YouTube videos, an applied correction."""
    from .own_files import KIND_VIDEO
    from .video_links import SUGGESTED

    out: set[int] = set()
    for q in (select(QueueItem.course_id), select(Favorite.course_id), select(VideoYoutubeMatch.course_id),
              select(VideoLink.course_id).where(VideoLink.status != SUGGESTED),
              select(OwnPlace.entity_id).where(OwnPlace.kind == KIND_VIDEO),
              select(Correction.entity_id).where(Correction.entity == "course", Correction.status == "applied")):
        out.update(i for i in db.scalars(q.distinct()) if i is not None)
    return out


def _trashed_parts(db: Session) -> set[int]:
    """The courses with a lesson or an attachment in the trash, or hidden."""
    return set(db.scalars(select(TrashItem.video_id).where(TrashItem.video_id.is_not(None)).distinct()))


def _at_work(db: Session) -> set[int]:
    """The courses a subtitle job is queued or running for."""
    from .video_subtitles import JOBS

    waiting = db.scalars(select(Job.params_json).where(Job.type.in_(JOBS), Job.status.in_(("queued", "running"))))
    return {i for params in waiting if isinstance(i := _json(params).get("course_id"), int)}


def _prefix(whole: VideoCourse, part: VideoCourse) -> str:
    """What stands before a path in ``part`` to make it a path in ``whole``."""
    folder = Path(part.path) if part.is_folder else Path(part.path).parent
    rel = folder.relative_to(whole.path).as_posix()
    return "" if rel == "." else rel + "/"


def _reunite(db: Session, whole: VideoCourse, parts: list[VideoCourse]) -> str | None:
    """Makes ``parts`` one course again, ``whole``; None when done, else why not. Commits."""
    from . import left_behind, video_thumbs
    from .videos import cover_file

    ids = [p.id for p in parts]
    before = {p.id: _prefix(whole, p) for p in parts}
    progress = {(x.user_id, x.rel_path): x
                for x in db.scalars(select(VideoProgress).where(VideoProgress.course_id == whole.id))}
    moved = list(db.scalars(select(VideoProgress).where(VideoProgress.course_id.in_(ids))))
    why = _not_exact(db, whole, parts, before, progress, moved)
    if why:
        return why
    records = {x.rel_path: x for x in db.scalars(select(VideoSubtitleFile)
                                                 .where(VideoSubtitleFile.course_id == whole.id))}
    extras = {p.id: _extras(p.id) for p in parts}
    for x in db.scalars(select(VideoSubtitleFile).where(VideoSubtitleFile.course_id.in_(ids))):
        source, target = extras[x.course_id] / x.rel_path, _extras(whole.id) / (before[x.course_id] + x.rel_path)
        old = records.get(before[x.course_id] + x.rel_path)
        if old is not None:  # the same file: the later record says what the app wrote last
            if old.created_at >= x.created_at:
                db.delete(x)
                continue
            db.delete(old)
            db.flush()
        if source.is_file():  # a library used as is: the app's subtitles lie in its data folder, by course
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        x.rel_path, x.course_id = before[x.course_id] + x.rel_path, whole.id
    for x in moved:
        rel = before[x.course_id] + x.rel_path
        if (x.user_id, rel) in progress:  # not newer (``_not_exact``)
            db.delete(x)
        else:
            x.rel_path, x.course_id = rel, whole.id
    db.flush()
    lengths = {before[p.id] + x.rel_path: x.duration_s for p in parts for x in p.lessons}
    for x in whole.lessons:
        x.duration_s = x.duration_s or lengths.get(x.rel_path, 0.0)
    probed = _json(whole.embedded_subs_json)
    for p in parts:
        probed = {before[p.id] + rel: v for rel, v in _json(p.embedded_subs_json).items()} | probed
    whole.embedded_subs_json = json.dumps(probed, ensure_ascii=False) if probed else None
    whole.missing, whole.stamp, whole.updated_at = False, "", utcnow()  # no stamp: this scan reads the folder again
    left_behind.spent(db, "video", ids)  # their subtitles are copied above
    for p in parts:
        video_thumbs.forget(p)
        db.expire(p, ["lessons"])
        db.delete(p)
    db.commit()
    for i in ids:
        cover_file(i).unlink(missing_ok=True)
    audit.record("reunite", None, Path(whole.path).name, None, whole.path, video=whole.id, parts=len(ids))
    log.info("Video course %s put together again from the %d courses a scan had made of it", whole.path, len(ids))
    return None


def _extras(course_id: int) -> Path:
    return get_config().data_dir / "extras" / f"video-{course_id}"  # as ``video_subtitles.extras_root``


def _json(text: str | None) -> dict:
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _not_exact(db: Session, whole: VideoCourse, parts: list[VideoCourse], before: dict[int, str],
               progress: dict[tuple[int, str], VideoProgress], moved: list[VideoProgress]) -> str | None:
    """Why ``parts`` are not surely the parts of ``whole`` with nothing of a user's own on them."""
    files = {x.rel_path: x.size for x in whole.lessons}
    found = [(before[p.id] + x.rel_path, x.size) for p in parts for x in p.lessons]
    if not whole.is_folder or not files or dict(found) != files or len(found) != len(files):
        return "their files are not the same"
    try:
        if any(os.stat(os.path.join(whole.path, rel)).st_size != size for rel, size in files.items()):
            return "the files changed on disk"
    except OSError:
        return "files are missing on disk"
    ids = {p.id for p in parts}
    if any(_edited(p) for p in parts) or ids & _decided(db):
        return "one of them was edited, linked, queued or matched, or has notes"
    if ids & _trashed_parts(db):
        return "something of them is in the trash"
    if ids & _at_work(db):
        return "a subtitle job is at work on one of them"
    for x in moved:
        old = progress.get((x.user_id, before[x.course_id] + x.rel_path))
        if old is not None and x.updated_at > old.updated_at:
            return "one of them has newer watching progress"
    return None
