"""Audio and video files that lie where the Dump does not look for them.

Audiobooks, video courses and podcasts have intake folders of their own (``Dump/Audiobooks``, ``Dump/Videos``,
``Dump/Podcasts``): only there the app knows which files make one book or course. A file of theirs anywhere else in the
Dump gets no card, so the Dump page says in one line how many there are and where they belong. Nothing is moved.

They are counted while a scan of the Dump walks its folders anyway (``scanner.walk_comics`` passes the files it does not
take to ``Strays.see``) and the numbers are kept in the setting ``COUNT``; the page reads only that (``summary``)."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_PODCAST, Library
from ..settings_store import get_setting, set_setting
from . import audiobooks, podcasts, videos

COUNT = "_dump_strays"  # setting: {"audio": files, "video": files} of the last scan of the Dump
# also the types of a program's source files: a folder of them is no video course
VIDEO_EXTS = videos.VIDEO_EXTS - {".ts", ".mts"}


class Strays:
    """The audio and video files of one walk through the Dump."""

    def __init__(self, dump: Library):
        self.dump = dump
        self.count = {"audio": 0, "video": 0}

    def see(self, path: Path) -> None:
        """A file the Dump's comics and books scan does not take."""
        from .scanner import ATTACHMENT_DIRS

        ext = path.suffix.lower()
        kind = "audio" if ext in audiobooks.AUDIO_EXTS else "video" if ext in VIDEO_EXTS else None
        if kind is None or path.name.startswith(".") \
                or any(area.in_area(self.dump, path) for area in (audiobooks, videos, podcasts)) \
                or any(part.lower() in ATTACHMENT_DIRS for part in path.relative_to(self.dump.path).parts[:-1]):
            return
        self.count[kind] += 1

    def save(self, db: Session) -> None:
        if (get_setting(db, COUNT) or {"audio": 0, "video": 0}) != self.count:
            set_setting(db, COUNT, self.count)


def summary(db: Session) -> dict:
    """{audio, video: files outside their folders at the last scan, folders: the folders they belong in}."""
    said = get_setting(db, COUNT) or {}
    names = [audiobooks.DUMP_FOLDER_NAME, videos.DUMP_FOLDER_NAME]
    if db.scalar(select(Library.id).where(Library.kind == KIND_PODCAST, Library.enabled.is_(True)).limit(1)):
        names.append(podcasts.DUMP_FOLDER_NAME)
    return {"audio": said.get("audio", 0), "video": said.get("video", 0), "folders": names}
