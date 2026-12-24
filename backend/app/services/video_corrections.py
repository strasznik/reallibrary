"""Corrections of stored course names (services/corrections.py): titles and authors a scan or the Dump read with older
rules.

A course keeps its title and author when it is read again (``videos.apply_read``), so a better rule changes nothing by
itself. This kind proposes, per course of a library:

* a platform stored as the title and the title as the author ("Udemy" by "Example Course"): the other way round;
* a title that still carries the end of a downloaded file's name (a resolution, a YouTube id) or yt-dlp's full-width
  signs: without them;
* a title or an author nobody typed or accepted that today's rules read differently from the course's place on the disk.

``sure``: nothing it changes is locked, and the "author" that becomes a title does not read as a person."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..models import Library, VideoCourse, utcnow
from . import corrections, video_names, videos

SWAPPED = "The title is a course platform and the author reads as the title"
CLEANED = "The title carries a YouTube id, a resolution or full-width signs of a downloaded file's name"
FOLDER = "Today's rules read the folder's name differently"


def _better(c: VideoCourse) -> tuple[str, str | None, str, bool] | None:
    """(title, author, reason, sure) as they should be, or None when nothing is better."""
    locks = videos.locked(c)
    title, author = c.title, c.author
    platform = video_names.platform(title)
    if platform and author and not video_names.platform(author):
        return video_names.course_title(author), platform, SWAPPED, not video_names.person_evidence(author)
    title, reason = video_names.strip_tail(video_names.tidy(title)), CLEANED
    if not locks & {"title", "author"}:
        read = videos._hints(Path(c.library.path), videos.Course(Path(c.path), c.is_folder))
        found = (read[1] or title, read[0] or author)
        if found != (title, author):
            (title, author), reason = found, FOLDER
    return None if (title, author) == (c.title, c.author) else (title, author, reason, True)


def _propose(db: Session) -> Iterator[corrections.Fix]:
    for c in db.scalars(select(VideoCourse).join(Library, Library.id == VideoCourse.library_id)
                        .where(Library.is_dump.is_(False), VideoCourse.missing.is_(False),
                               VideoCourse.trashed.is_(False), VideoCourse.title.is_not(None))
                        .options(joinedload(VideoCourse.library)).order_by(VideoCourse.title, VideoCourse.id)):
        found = _better(c)
        if found is None:
            continue
        title, author, reason, sure = found
        new = {k: v for k, v in (("title", title), ("author", author)) if v != getattr(c, k)}
        old = {k: getattr(c, k) for k in new}
        yield corrections.Fix("course", c.id, c.title, old, new, reason, sure and not set(new) & videos.locked(c))


def _write(db: Session, c: VideoCourse, values: dict) -> None:
    for name, value in values.items():
        setattr(c, name, value)
    c.updated_at = utcnow()
    if c.cover_source != "folder":
        videos.store_cover(c, None)  # the placeholder is drawn from the title and the author


corrections.register(corrections.Kind(
    key="course_names", label="Video course titles and authors",
    hint="Titles and authors read by older rules: a course platform stored as the title, a resolution or a YouTube id "
         "left in it, a folder's name read wrongly. Folders and files keep their names.",
    propose=_propose,
    apply=lambda db, fix: _write(db, db.get(VideoCourse, fix.entity_id), fix.new),
    undo=lambda db, fix: _write(db, db.get(VideoCourse, fix.entity_id), fix.old)))
