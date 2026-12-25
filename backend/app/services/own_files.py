"""A user's own notes and files: a WYSIWYG Markdown note, pasted screenshots and files the
user uploads from the browser, for a video course (the whole course, each chapter, each lesson) and for a series and
a single item (an issue, a book, a magazine issue) of the other libraries.

Everything is a plain file in the collection, in an "own" folder next to the thing it belongs to, so it moves with
it, survives a lost database and reads fine in Finder. The names are those of the install language
(``app/install_language.py``, chosen once, never mixed): ``NAMES`` - Polish ``Moje`` / ``Notatka.md`` / ``Obrazy`` /
``Pliki`` / ``Rozdziały`` / ``Lekcje`` / ``(główny)`` / ``Seria - ``, English ``My notes`` / ``Note.md`` / ``Images``
/ ``Files`` / ``Chapters`` / ``Lessons`` / ``(main)`` / ``Series - ``; below, the English ones. The scanner, the
watcher, the video and audiobook walks and the Dump never enter an own folder of either language
(``scanner.SKIP_DIRS`` holds ``OWN_DIRS``): nothing in it is ever a comic, a book, a lesson, a chapter or an original
attachment, also in a library moved from an install of the other language. The app makes none at the top of the Dump: a
folder of such a name there is the user's, read like any other (``scanner.DUMP_TOP_DIRS``) unless a note is in it.

One level = one folder holding ``Note.md`` (the note), ``Images/`` (pictures pasted or dropped into the note,
linked from it by relative paths: ``![](Images/<name>.png)``) and ``Files/`` (the user's attachments):

* video course in a folder: ``<course>/My notes/`` (the course), ``<course>/My notes/Chapters/<chapter folder>/`` (a
  chapter; the course folder's own videos: ``(main)``), ``<course>/My notes/Lessons/<lesson path without its
  extension>/`` (a lesson, by its path in the course: a reorder or a renumbered playlist never orphans it). A
  course folder moves whole (accept, trash, restore), the own folder with it. A one-file course (a loose video, no
  folder of its own) keeps them in the data folder (``<data>/own/video-<id>/``) until it gets a folder.
* series: ``<series folder>/My notes/`` when the series has a folder of its own (the deepest folder holding all its
  files, below the library folder, with no file of another series in it); else (a folder shared by several series,
  loose files in the library folder) ``<folder of most of its files>/My notes/Series - <series name>/``.
* item: ``<folder of its file>/My notes/<file stem>/`` (a book's formats and attachments share the book's stem: one
  item). A stem that is one of the level names gets a leading "_". Two items of one stem ("Hero 001.cbz" and
  "Hero 001.zip") have a folder each: the first one, or the one whose notes are there already, keeps the stem, the other
  gets the whole file name.
* anything of a library used as it is (nothing is written next to its files): the data folder's ``own/<kind>-<id>/``.
  Ids come back: a folder that holds the notes of another entity (below) is never taken, the next item of the id gets
  ``<kind>-<id> (2)``.

Where the files of an entity are is remembered in ``own_places`` (kind, id, path) when something is written: reads use
that folder while it exists (else the computed one), writes first move what is there to the computed place
(``settle``). A place whose entity is gone stays as notes without an entry (the "My notes" page lists them) until the
user gives it to another entry, or a scan finds the entity again under another id with the same computed place
(``take_back``: a library removed and added again). ``follow_all`` does what ``settle`` does for every remembered
entity after the moves that change folders (Tidy up folders, publisher merges, another library, book file renames).
Two notes meeting in one place are joined (nothing is dropped); a file name taken there gets " (n)". Nothing here ever
overwrites or deletes a file of the collection: the user's files go to the trash and come back from it like every
other file.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat as stat_mod
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..models import ROLE_ATTACHMENT, Comic, Library, OwnPlace, Series, TrashItem, VideoCourse, utcnow

log = logging.getLogger(__name__)



@dataclass(frozen=True)
class Names:
    """The names the app writes, in one install language (``app/install_language.py``; never mixed)."""
    own: str  # the folder next to the thing it belongs to
    note: str  # the note of a level
    images: str  # pictures pasted or dropped into the note
    files: str  # the user's attachments
    chapters: str  # a course's chapter levels
    lessons: str  # a course's lesson levels
    root_chapter: str  # the chapter of the course folder's own videos
    shared_prefix: str  # a series' folder inside a folder shared with other series

    @property
    def level_names(self) -> frozenset[str]:
        """File stems that would clash with a level's own names (an item's folder gets a leading "_")."""
        return frozenset(n.lower() for n in (self.note, self.images, self.files, self.chapters, self.lessons))

    def public(self) -> dict[str, str]:
        """For the browser: the texts show the folder names this install really uses."""
        return {"own": self.own, "note": self.note, "images": self.images, "files": self.files}


NAMES = {
    "pl": Names("Moje", "Notatka.md", "Obrazy", "Pliki", "Rozdziały", "Lekcje", "(główny)", "Seria - "),
    "en": Names("My notes", "Note.md", "Images", "Files", "Chapters", "Lessons", "(main)", "Series - "),
}
# the own folders of every language: the scanner never enters one (a library moved from an install of the other
# language keeps its notes out of the books and comics)
OWN_DIRS = frozenset(n.own for n in NAMES.values())


def own_names() -> Names:
    """The names of this install (its install language)."""
    from ..install_language import current

    return NAMES.get(current(), NAMES["en"])


KIND_VIDEO, KIND_SERIES, KIND_ITEM, KIND_ARTICLE = "video", "series", "comic", "article"
KIND_WATCH = "watch_later"  # an EXPERIMENTAL Watch later video (services/watch_later.py): its notes live in its own folder
KINDS = (KIND_VIDEO, KIND_SERIES, KIND_ITEM, KIND_ARTICLE, KIND_WATCH)
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
IMAGE_MAX = 30 * 1024 * 1024  # one pasted or dropped picture
NOTE_MAX_CHARS = 400_000  # one note (the request body limit is 1 MB)
MAX_FILES = 500  # files listed per level

NOT_FOUND = "Not found"
NOT_HERE = "Notes and own files are for items of a library (not the Dump), video courses, series, articles and saved videos"
GONE = "Not on disk now (missing or in the trash): notes and files cannot be changed"


class Conflict(Exception):
    """The note changed since the browser read it (another tab, another device, Finder)."""

    def __init__(self, text: str, version: str):
        super().__init__("The note was changed elsewhere")
        self.text, self.version = text, version


@dataclass
class Level:
    root: Path  # the entity's own folder (all its levels)
    path: Path  # this level's folder
    rel: str  # this level's folder relative to ``root`` ("" for the entity's main level)
    title: str
    writable: bool


# --- where things live --------------------------------------------------------------------------------------------

def _safe_rel(rel: str) -> str | None:
    rel = (rel or "").replace("\\", "/").strip("/")
    p = PurePosixPath(rel)
    if not rel or p.is_absolute() or any(part in ("..", ".") or part.startswith(".") for part in p.parts):
        return None
    return p.as_posix()


def _component(text: str) -> str:
    from .organizer import _safe_component

    return _safe_component(text or "", reserve=8) or "_"


def entity(db: Session, kind: str, entity_id: int):
    """The VideoCourse / Series / Comic (a book's format or attachment row: its book) or LookupError."""
    if kind == KIND_VIDEO:
        obj = db.get(VideoCourse, entity_id)
    elif kind == KIND_SERIES:
        obj = db.get(Series, entity_id)
    elif kind == KIND_ITEM:
        obj = db.get(Comic, entity_id)
        if obj is not None and obj.book_id:
            obj = db.get(Comic, obj.book_id) or obj
    elif kind == KIND_ARTICLE:  # a saved article: its notes live in its own folder (services/articles.py)
        from ..models import Article

        obj = db.get(Article, entity_id)
    elif kind == KIND_WATCH:
        from ..models import WatchVideo

        obj = db.get(WatchVideo, entity_id)
    else:
        obj = None
    if obj is None:
        raise LookupError(NOT_FOUND)
    lib = obj.library
    if lib is None or (lib.is_dump and kind != KIND_VIDEO):
        raise ValueError(NOT_HERE)
    return obj


def entity_id_of(kind: str, obj) -> int:
    return obj.id


def title_of(kind: str, obj) -> str:
    if kind == KIND_VIDEO:
        return obj.title or Path(obj.path).name
    if kind == KIND_SERIES:
        return obj.name
    if kind in (KIND_ARTICLE, KIND_WATCH):
        return obj.title or (Path(obj.path).name if obj.path else "")
    return obj.file_name


def _live(obj, kind: str) -> bool:
    if kind == KIND_SERIES:
        return True
    if kind == KIND_WATCH and (obj.status != "ready" or not obj.path):  # not downloaded (yet): no folder
        return False
    return not obj.missing and not obj.trashed


def _series_files(db: Session, series: Series) -> list[Path]:
    return [Path(p) for p in db.scalars(select(Comic.path).where(Comic.series_id == series.id, Comic.missing.is_(False),
                                                                 Comic.trashed.is_(False)))]


def _others_below(db: Session, folder: Path, series_id: int) -> bool:
    prefix = str(folder).rstrip("/") + "/"
    return db.scalar(select(Comic.id).where(Comic.path.startswith(prefix, autoescape=True),
                                            Comic.series_id != series_id, Comic.missing.is_(False),
                                            Comic.trashed.is_(False), Comic.book_id.is_(None)).limit(1)) is not None


def _series_roots(files: list[Path], lib_root: Path, name: str) -> tuple[Path | None, Path]:
    """(the folder of a series that is alone where its files are, None when that is the whole library; the one it has in
    a folder shared with other series)."""
    common = Path(os.path.commonpath([str(p.parent) for p in files]))
    folders = Counter(p.parent for p in files)
    folder = max(folders, key=lambda f: (folders[f], -len(str(f))))
    return (common / own_names().own if common != lib_root and lib_root in common.parents else None,
            folder / own_names().own / (own_names().shared_prefix + _component(name)))


def series_root(db: Session, series: Series) -> tuple[Path | None, bool]:
    """(the series' own folder, own) - ``own`` False: a folder shared with other series (``Series - <name>``).
    Database only: never reads the disk. None when the series has no file now."""
    files = _series_files(db, series)
    if not files:
        return None, True
    alone, shared = _series_roots(files, Path(series.library.path), series.name)
    if alone is not None and not _others_below(db, alone.parent, series.id):
        return alone, True
    return shared, False


def _file_stem(path: Path, ext: str | None) -> str:
    return path.name[: -len(ext)] if ext and path.name.lower().endswith(ext.lower()) else path.stem


def _of_another(db: Session, comic: Comic, root: Path) -> bool:
    """Whether the folder ``item_root`` names is another item's (database only): its notes are there (not those of a
    file that is gone: they are this file's again when it comes back), or it came first."""
    path = Path(comic.path)
    if db.scalar(select(OwnPlace.id).join(Comic, Comic.id == OwnPlace.entity_id).where(
            OwnPlace.kind == KIND_ITEM, OwnPlace.path == str(root), OwnPlace.entity_id != comic.id,
            Comic.book_id.is_(None)).limit(1)) is not None:
        return True
    stem = _file_stem(path, comic.file_ext)
    prefix = f"{path.parent}/{stem}."
    before = db.execute(select(Comic.path, Comic.file_ext).where(
        Comic.path > prefix, Comic.path < prefix + "\U0010ffff", Comic.id < comic.id, Comic.book_id.is_(None),
        Comic.file_role != ROLE_ATTACHMENT, Comic.missing.is_(False), Comic.trashed.is_(False)))
    return any(_file_stem(Path(p), ext) == stem and Path(p).parent == path.parent for p, ext in before)


def item_root(comic: Comic, *, whole: bool = False) -> Path:
    """``whole``: the folder is named after the whole file name (``_of_another``)."""
    path = Path(comic.path)
    stem = _file_stem(path, comic.file_ext)
    stem = (path.name if whole else stem).strip() or "_"
    if stem.lower() in own_names().level_names or stem.startswith((".", own_names().shared_prefix)):
        stem = "_" + stem
    return path.parent / own_names().own / stem


def data_root(kind: str, entity_id: int) -> Path:
    """The data folder's place of an entity's notes and files (a one-file course; every entity of an in-place
    library, whose folder the app never writes to)."""
    from ..config import get_config

    return get_config().data_dir / "own" / f"{kind}-{entity_id}"


def in_place_entity(obj) -> bool:
    lib = getattr(obj, "library", None)
    return lib is not None and getattr(lib, "in_place", False)


def _data_place(db: Session, kind: str, entity_id: int) -> Path:
    """The entity's folder in the data folder: the one it has, else ``data_root`` or the next name beside it while that
    folder holds the notes of another entity, which had the id before."""
    root = data_root(kind, entity_id)
    row = _place(db, kind, entity_id)
    if row is not None and Path(row.path).parent == root.parent:
        return Path(row.path)
    path, n = root, 2
    while db.scalar(select(OwnPlace.id).where(OwnPlace.path == str(path)).limit(1)) is not None:
        path, n = root.with_name(f"{root.name} ({n})"), n + 1
    return path


def computed_root(db: Session, kind: str, obj) -> Path | None:
    # an in-place library: the notes live in the data folder, never next to the files; so do a one-file course's
    if in_place_entity(obj) or (kind == KIND_VIDEO and not obj.is_folder):
        return _data_place(db, kind, obj.id)
    if kind == KIND_VIDEO:
        return Path(obj.path) / own_names().own
    if kind == KIND_SERIES:
        return series_root(db, obj)[0]
    if kind == KIND_ARTICLE:  # the article's folder is its own: the notes folder inside it moves with it
        return Path(obj.path) / own_names().own
    if kind == KIND_WATCH:  # the same: the video's folder is its own
        if not obj.path:
            return None
        return Path(obj.path) / own_names().own
    root = item_root(obj)
    if obj.book_id is not None or obj.file_role == ROLE_ATTACHMENT:
        return root
    whole = item_root(obj, whole=True)
    if (own := _place(db, KIND_ITEM, obj.id)) is not None and own.path in (str(root), str(whole)):
        return Path(own.path)  # its notes stay where they are, whichever file came or went since
    return whole if _of_another(db, obj, root) else root


def _place(db: Session, kind: str, entity_id: int) -> OwnPlace | None:
    return db.scalar(select(OwnPlace).where(OwnPlace.kind == kind, OwnPlace.entity_id == entity_id))


def place_path(db: Session, kind: str, entity_id: int) -> str | None:
    """The remembered folder of an entity with nothing waiting to be joined into it (database only), else None."""
    row = _place(db, kind, entity_id)
    return row.path if row is not None and not row.pending_json else None


def current_root(db: Session, kind: str, obj) -> Path | None:
    """Where the entity's files are now: the remembered folder while it is there, else the computed one."""
    row = _place(db, kind, obj.id)
    if row is not None and Path(row.path).is_dir():
        return Path(row.path)
    return computed_root(db, kind, obj)


def _whole(kind: str, root: Path) -> bool:
    """Moving the entity moves its whole folder, except a series' own folder (its items' folders stay)."""
    return not (kind == KIND_SERIES and root.name == own_names().own)


def level(db: Session, kind: str, obj, chapter: str | None = None, lesson: str | None = None, *,
          root: Path | None = None) -> Level:
    """The level asked for (the entity itself; for a video course a chapter by its folder or a lesson by its path).
    ValueError for a chapter / lesson the course does not have."""
    root = root or current_root(db, kind, obj)
    if root is None:
        raise ValueError(GONE)
    rel = ""
    title = title_of(kind, obj)
    if chapter is not None or lesson is not None:
        if kind != KIND_VIDEO:
            raise ValueError("Chapters and lessons belong to video courses")
        from . import videos

        if lesson is not None:
            match = next((x for x in obj.lessons if x.rel_path == lesson), None)
            if match is None or _safe_rel(lesson) is None:
                raise ValueError("No such lesson (reload the page)")
            rel = lesson_rel(lesson)
            title = match.title or PurePosixPath(lesson).name
        else:
            folders = [ch.get("folder") or "" for ch in videos.chapters_of(obj)]
            if chapter not in folders or (chapter and _safe_rel(chapter) is None):
                raise ValueError("No such chapter (reload the page)")
            rel = chapter_rel(chapter)
            title = chapter or title
    return Level(root, root / rel if rel else root, rel, title, _live(obj, kind) and kind_writable(obj, kind))


def kind_writable(obj, kind: str) -> bool:
    if kind == KIND_VIDEO:
        return True
    return not obj.library.is_dump


def lesson_rel(lesson: str) -> str:
    stem = PurePosixPath(lesson)
    return f"{own_names().lessons}/{stem.with_suffix('').as_posix() if stem.suffix else stem.as_posix()}"


def chapter_rel(chapter: str) -> str:
    return f"{own_names().chapters}/{chapter or own_names().root_chapter}"


# --- reading (only when the panel opens: the library disk may sleep) ------------------------------------------------

def version_of(data: bytes | None) -> str:
    return "" if data is None else hashlib.sha1(data).hexdigest()[:16]


def _read_note(path: Path) -> bytes | None:
    try:
        st = path.lstat()
    except OSError:
        return None
    if not stat_mod.S_ISREG(st.st_mode):
        return None
    with open(path, "rb") as fh:
        return fh.read(NOTE_MAX_CHARS * 4 + 1)


def files_of(lv: Level) -> list[dict]:
    """The user's attachments of the level (the files folder, subfolders included), at most MAX_FILES."""
    out: list[dict] = []
    base = lv.path / own_names().files
    if not base.is_dir():
        return out
    for dirpath, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if name.startswith(".") or len(out) >= MAX_FILES:
                continue
            p = Path(dirpath, name)
            try:
                st = p.lstat()
            except OSError:
                continue
            if not stat_mod.S_ISREG(st.st_mode):
                continue
            from .videos import view_kind

            out.append({"name": name, "path": p.relative_to(lv.root).as_posix(),
                        "folder": Path(dirpath).relative_to(base).as_posix() if Path(dirpath) != base else "",
                        "size": st.st_size, "mtime": st.st_mtime, "kind": view_kind(name)})
    return out


NOTE_TOO_BIG = "This note is too long to edit here: open it in a text editor"
NOTE_NOT_UTF8 = "This note is not UTF-8 text: open it in a text editor"


def note_problem(data: bytes | None) -> str | None:
    """0.90: why a note on disk must not be edited here (a save would cut it short or replace characters it could
    not read), else None."""
    if data is None:
        return None
    if len(data) > NOTE_MAX_CHARS * 4:
        return NOTE_TOO_BIG
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return NOTE_NOT_UTF8
    return NOTE_TOO_BIG if len(text) > NOTE_MAX_CHARS else None


def read(lv: Level) -> dict:
    data = _read_note(lv.path / own_names().note)
    iostats.record("file_read")
    text = data.decode("utf-8", errors="replace") if data is not None else ""
    if data is not None and len(data) > NOTE_MAX_CHARS * 4:
        text = text[:NOTE_MAX_CHARS]  # shown cut short, read only (``note_problem``)
    return {"text": text, "version": version_of(data), "exists": data is not None, "files": files_of(lv),
            "images": _images_of(lv), "problem": note_problem(data)}  # 0.90: the pictures (unused ones: trash)


# --- notes of lessons and chapters that are no longer there (0.90) ---------------------------------------------------

STRAY_MAX = 200
STRAY_TEXT = 4000  # characters of a stray note shown in the list


def _is_level(folder: Path, names: list[str], dirs: list[str]) -> bool:
    return own_names().note in names or own_names().images in dirs or own_names().files in dirs


def stray_levels(db: Session, course: VideoCourse) -> list[dict]:
    """Lesson and chapter folders in the course's own folder whose lesson or chapter is not in the course now (a file
    renamed or moved inside the course, a chapter folder renamed): their notes and files are still the user's.
    Reads the own folder (only when a panel or the notes page asks)."""
    root = current_root(db, KIND_VIDEO, course)
    if root is None or not root.is_dir():
        return []
    from . import videos

    lessons = {lesson_rel(x.rel_path) for x in course.lessons if _safe_rel(x.rel_path)}
    chapters = {chapter_rel(ch.get("folder") or "") for ch in videos.chapters_of(course)}
    found: list[tuple[str, Path]] = []
    base = root / own_names().lessons
    if base.is_dir():
        for dirpath, dirs, names in os.walk(base):
            here = Path(dirpath)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (here / d).is_symlink())
            if _is_level(here, names, dirs) and here != base:
                rel = here.relative_to(root).as_posix()
                if rel not in lessons:
                    found.append(("lesson", here))
                dirs[:] = [d for d in dirs if d not in (own_names().images, own_names().files)]
            if len(found) >= STRAY_MAX:
                break
    base = root / own_names().chapters
    if base.is_dir():
        for here in sorted(base.iterdir()):
            if here.is_dir() and not here.is_symlink() and not here.name.startswith(".") \
                    and here.relative_to(root).as_posix() not in chapters and len(found) < STRAY_MAX:
                found.append(("chapter", here))
    out = []
    for kind, here in found:
        rel = here.relative_to(root).as_posix()
        data = _read_note(here / own_names().note)
        text = data.decode("utf-8", errors="replace")[:STRAY_TEXT] if data is not None else ""
        lv = Level(root, here, rel, here.name, False)
        out.append({"kind": kind, "path": rel, "name": rel.split("/", 1)[1], "text": text,
                    "files": files_of(lv) + _images_of(lv)})
    iostats.record("file_read")
    return out


def _images_of(lv: Level) -> list[dict]:
    from .videos import view_kind

    folder = lv.path / own_names().images
    out = []
    if folder.is_dir():
        for p in sorted(folder.iterdir()):
            try:
                st = p.lstat()
            except OSError:
                continue
            if stat_mod.S_ISREG(st.st_mode) and not p.name.startswith(".") and len(out) < MAX_FILES:
                out.append({"name": p.name, "path": p.relative_to(lv.root).as_posix(), "folder": own_names().images,
                            "size": st.st_size, "mtime": st.st_mtime, "kind": view_kind(p.name)})
    return out


def attach_stray(db: Session, course: VideoCourse, stray: str, chapter: str | None, lesson: str | None) -> Level:
    """Moves a stray lesson / chapter folder (``stray_levels``) into a lesson or chapter of the course now (its note
    joined with one already there, file names " (n)" when taken). The caller holds the file locks; commits."""
    root = settle(db, KIND_VIDEO, course)
    db.commit()
    if root is None:
        raise ValueError(GONE)
    if not any(x["path"] == stray for x in stray_levels(db, course)):
        raise FileNotFoundError("No such folder (reload the page)")
    target = level(db, KIND_VIDEO, course, chapter, lesson, root=root)
    if target.rel == "" or not target.writable:
        raise ValueError("Pick a lesson or a chapter")
    src = root / stray
    _move_tree(src, target.path, whole=True)
    _prune_up(src.parent, root)
    audit.record("attach own notes", None, title_of(KIND_VIDEO, course), src, target.path, own=KIND_VIDEO,
                 own_id=course.id)
    return target


# --- writing (the caller holds the file locks) -----------------------------------------------------------------------

def _prune_up(folder: Path, stop: Path) -> None:
    from .folders import remove_if_empty

    folder = Path(folder)
    while folder != stop and stop in folder.parents:
        if folder.exists() and not remove_if_empty(folder):
            return
        folder = folder.parent


def prune_empty(db: Session, folder: Path) -> None:
    """``folder`` and its empty parents removed, up to the library folder (a loose video's: the data ``own``
    folder). Never a folder holding anything."""
    stop = _library_root(db, folder)
    if stop is None:
        from ..config import get_config

        stop = get_config().data_dir / "own"
    if stop in Path(folder).parents:
        _prune_up(folder, stop)


def _join_notes(dest: Path, src: Path) -> None:
    """Two notes meet (a merge, a move onto a place that already has one): one note with both texts."""
    from . import atomic
    from .safe_move import same_entry

    if same_entry(src, dest):  # one note under two spellings (a disk that ignores case): nothing meets
        return
    a = dest.read_bytes().rstrip()
    b = src.read_bytes().strip()
    if b and b not in a:
        atomic.write_bytes(dest, a + b"\n\n---\n\n" + b + b"\n", fsync=True)
    src.unlink()


def _move_tree(src: Path, dest: Path, whole: bool) -> int:
    """Moves the level files of ``src`` into ``dest`` (everything when ``whole``; else only the note, the images and
    the files folders), never over a file. Returns how many files moved."""
    from . import safe_move

    moved = 0
    for dirpath, dirs, names in os.walk(src):
        here = Path(dirpath)
        if here == src and not whole:
            dirs[:] = [d for d in dirs if d in (own_names().images, own_names().files)]
            names = [n for n in names if n == own_names().note]
        for name in names:
            s = here / name
            d = dest / s.relative_to(src)
            if name == own_names().note and d.is_file():
                _join_notes(d, s)
            else:
                safe_move.move_file(s, d)
            iostats.record("file_move")
            moved += 1
    for dirpath, _dirs, _names in sorted(os.walk(src), key=lambda w: -len(w[0])):
        if whole or Path(dirpath) != src:
            from .folders import remove_if_empty

            remove_if_empty(Path(dirpath))
    return moved


def _library_root(db: Session, path: Path) -> Path | None:
    from ..models import Library
    from .scanner import library_for_path

    lib = library_for_path(list(db.scalars(select(Library))), path)
    return Path(lib.path) if lib is not None else None


def _copy_tree(src: Path, dest: Path, whole: bool) -> int:
    """``_move_tree`` for a folder the app may not change (an in-place library's, written while it was managed): the
    level files are copied into ``dest`` (notes joined, never over a file); the originals stay as the user's files."""
    from .write_guard import guard_write

    guard_write(dest, "copy own files")
    copied = 0
    for dirpath, dirs, names in os.walk(src):
        here = Path(dirpath)
        if here == src and not whole:
            dirs[:] = [d for d in dirs if d in (own_names().images, own_names().files)]
            names = [n for n in names if n == own_names().note]
        for name in names:
            s = here / name
            d = dest / s.relative_to(src)
            if name == own_names().note and d.is_file():
                from . import atomic

                a, b = d.read_bytes().rstrip(), s.read_bytes().strip()
                if b and b not in a:
                    atomic.write_bytes(d, a + b"\n\n---\n\n" + b + b"\n", fsync=True)
            elif not d.exists():
                import shutil

                from .safe_move import keep_stat

                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(s, d)
                keep_stat(s, d)
            iostats.record("file_read")
            copied += 1
    return copied


def _move_place(db: Session, kind: str, obj, old: Path, target: Path) -> None:
    """Everything of one remembered folder into ``target`` (notes joined), the emptied folders pruned. OSError up.
    A folder under an in-place library is copied instead (nothing there is moved or removed)."""
    from .safe_move import same_entry
    from .write_guard import writes_allowed

    if same_entry(old, target):  # the same folder in another spelling (a disk that ignores case)
        return
    if not writes_allowed(old):
        if _copy_tree(old, target, _whole(kind, old)):
            audit.record("copy own files", None, title_of(kind, obj), old, target, own=kind, own_id=obj.id)
        return
    moved = _move_tree(old, target, _whole(kind, old))
    if moved:
        audit.record("move own files", None, title_of(kind, obj), old, target, own=kind, own_id=obj.id)
    stop = _library_root(db, old)
    if stop is not None:  # the emptied folders go, up to the old series folder when nothing else is left there
        _prune_up(old, stop)


def pending_of(row: OwnPlace) -> list[str]:
    try:
        out = json.loads(row.pending_json or "[]")
    except ValueError:
        return []
    return [p for p in out if isinstance(p, str)] if isinstance(out, list) else []


def _set_pending(row: OwnPlace, paths: list[str]) -> None:
    paths = [p for p in dict.fromkeys(paths) if p and p != row.path]
    row.pending_json = json.dumps(paths, ensure_ascii=False) if paths else None


def settle(db: Session, kind: str, obj) -> Path | None:
    """Moves what the remembered folder holds to the computed place (when they differ) and remembers that place;
    0.90: the folders re-homed onto this entity (``rehome``: a merged series' notes) are joined in too. Returns the
    root to use. The caller holds the file locks; flushes."""
    target = computed_root(db, kind, obj)
    if target is None:
        return None
    row = _place(db, kind, obj.id)
    if row is None:
        row = db.scalar(select(OwnPlace).where(OwnPlace.kind == ORPHAN + kind, OwnPlace.path == str(target)).limit(1))
        if row is not None:  # its own notes, from before its library was removed and added again
            adopt(row, kind, obj.id)
        else:
            row = OwnPlace(kind=kind, entity_id=obj.id, path=str(target))
            db.add(row)
    old = Path(row.path)
    if old != target and old.is_dir() and _live(obj, kind):
        try:
            _move_place(db, kind, obj, old, target)
        except OSError as exc:
            log.warning("Own files of %s %s not moved from %s to %s: %s", kind, obj.id, old, target, exc)
            return old
    if _live(obj, kind):
        row.path, row.updated_at = str(target), utcnow()
        waiting = pending_of(row)
        left = []
        for p in waiting:
            src = Path(p)
            if src == target or not src.is_dir():
                continue  # already here, or gone (moved by hand, trashed with its folder)
            try:
                _move_place(db, kind, obj, src, target)
            except OSError as exc:
                log.warning("Own files of %s %s not joined from %s to %s: %s", kind, obj.id, src, target, exc)
                left.append(p)
        if waiting:
            _set_pending(row, left)
    db.flush()
    return Path(row.path)


# --- an entity goes or becomes another (0.90) -------------------------------------------------------------------------

ORPHAN = "orphan-"  # kind prefix of a place whose entity is gone (its files stay; the notes page lists them)


def is_orphan(row: OwnPlace) -> bool:
    return row.kind.startswith(ORPHAN)


def orphan(db: Session, row: OwnPlace, known: bool = True) -> None:
    """The entity is gone: the row stays (the files are the user's) but never names a live id again (ids come
    back: a new series / comic / course with the old id must not find these notes). It keeps the entity's name, for the
    notes page, and where it was, for ``take_back`` (not ``known``: the row of that id is another entity's)."""
    if is_orphan(row):
        return
    row.gone_json = json.dumps(_as_it_was(db, row.kind, row.entity_id), ensure_ascii=False) if known else None
    row.kind = ORPHAN + row.kind
    row.entity_id = -(row.id or row.entity_id)
    row.updated_at = utcnow()


def _as_it_was(db: Session, kind: str, entity_id: int) -> dict:
    """{"name", "path"} from the database (no object loaded: its row is going); {} when the row is gone already."""
    if kind == KIND_SERIES:
        name = db.scalar(select(Series.name).where(Series.id == entity_id))
        first = select(func.min(Comic.path)).where(Comic.series_id == entity_id, Comic.trashed.is_(False))
        return {"name": name, "path": db.scalar(first)} if name else {}
    model = _models()[kind]
    found = db.execute(select(model.file_name if kind == KIND_ITEM else model.title, model.path)
                       .where(model.id == entity_id)).first()
    return {"name": found[0] or Path(found[1] or "").name, "path": found[1]} if found else {}


def _gone(row: OwnPlace) -> dict:
    try:
        out = json.loads(row.gone_json or "{}")
    except ValueError:
        return {}
    return out if isinstance(out, dict) else {}


def adopt(row: OwnPlace, kind: str, entity_id: int) -> None:
    """An orphan gets an entity."""
    row.kind, row.entity_id, row.gone_json = kind, entity_id, None


def orphan_entities(session: Session, objs) -> None:
    """``before_flush`` (``left_behind.let_go``): Comic / Series / VideoCourse / Article rows being deleted orphan their
    places, and so does a library for the rows that go with it."""
    from ..models import Article, Library, WatchVideo

    keys = []
    for obj in objs:
        if isinstance(obj, Library):
            with session.no_autoflush:
                for kind, model in _models().items():
                    keys += [(kind, eid) for eid in session.scalars(
                        select(OwnPlace.entity_id).join(model, model.id == OwnPlace.entity_id)
                        .where(OwnPlace.kind == kind, model.library_id == obj.id))]
        elif isinstance(obj, VideoCourse):
            keys.append((KIND_VIDEO, obj.id))
        elif isinstance(obj, Series):
            keys.append((KIND_SERIES, obj.id))
        elif isinstance(obj, Comic) and not obj.book_id:
            keys.append((KIND_ITEM, obj.id))
        elif isinstance(obj, Article):
            keys.append((KIND_ARTICLE, obj.id))
        elif isinstance(obj, WatchVideo):
            keys.append((KIND_WATCH, obj.id))
    if not keys:
        return
    with session.no_autoflush:
        for kind, eid in keys:
            row = _place(session, kind, eid)
            if row is not None:
                orphan(session, row)


def _models() -> dict:
    from ..models import Article, WatchVideo

    return {KIND_VIDEO: VideoCourse, KIND_SERIES: Series, KIND_ITEM: Comic, KIND_ARTICLE: Article,
            KIND_WATCH: WatchVideo}


_DATA_PLACE = re.compile(rf"({'|'.join(KINDS)})-(\d{{1,18}})(?: \(\d+\))?")


def orphan_strays(db: Session) -> int:
    """Places whose entity is gone already become orphans, and so do folders in the data folder's ``own`` nobody
    remembers and whose entity is gone (notes written after the backup that was restored): the next entity of the id
    must not find them (``left_behind.settle_up``). Returns how many; flushes."""
    n = 0
    for kind, model in _models().items():
        for row in list(db.scalars(select(OwnPlace).where(OwnPlace.kind == kind,
                                                          OwnPlace.entity_id.not_in(select(model.id))))):
            orphan(db, row)
            n += 1
    db.flush()
    root = data_root("", 0).parent
    try:
        found = [(m, root / name) for name in sorted(os.listdir(root)) if (m := _DATA_PLACE.fullmatch(name))]
    except OSError:
        found = []
    known = set(db.scalars(select(OwnPlace.path))) if found else set()
    for m, folder in found:
        if str(folder) in known or not folder.is_dir() or not any(folder.iterdir()) \
                or db.get(_models()[m[1]], int(m[2])) is not None:
            continue
        row = OwnPlace(kind=ORPHAN + m[1], entity_id=0, path=str(folder))
        db.add(row)
        db.flush()
        row.entity_id = -row.id
        db.flush()
        n += 1
    return n


def take_back(db: Session) -> int:
    """After a scan: orphaned places whose entity is here again under another id (a library removed and added again) are
    its places: the file or folder it had, else an entity whose computed place this is. Database only; flushes.
    Returns how many."""
    n = 0
    for row in list(db.scalars(select(OwnPlace).where(OwnPlace.kind.startswith(ORPHAN)))):
        kind, place, was = row.kind[len(ORPHAN):], Path(row.path), _gone(row).get("path")
        found = _at_path(db, kind, was) if was else []
        for obj in [*found, *_beside(db, kind, place)]:
            if _live(obj, kind) and _place(db, kind, obj.id) is None \
                    and (obj in found or computed_root(db, kind, obj) == place):
                adopt(row, kind, obj.id)
                db.flush()
                n += 1
                break
    return n


def _at_path(db: Session, kind: str, path: str) -> list:
    """The entity whose file or folder ``path`` is (a series: one of its files)."""
    if kind not in (KIND_SERIES, KIND_ITEM):
        model = _models()[kind]
        return list(db.scalars(select(model).where(model.path == path)))
    comic = db.scalar(select(Comic).where(Comic.path == path))
    found = comic if kind == KIND_ITEM or comic is None else comic.series
    return [found] if found is not None and not getattr(found, "book_id", None) else []


def _beside(db: Session, kind: str, place: Path) -> list:
    """The entities whose computed place ``place`` may be: those of the files beside it."""
    own = own_names().own
    if kind == KIND_ITEM:
        stems = {place.name, place.name.removeprefix("_")} if place.parent.name == own else set()
        return [c for stem in stems for c in db.scalars(select(Comic).where(
            Comic.path.startswith(f"{place.parent.parent}/{stem}.", autoescape=True), Comic.book_id.is_(None)).limit(20))]
    if kind == KIND_SERIES:
        folder = place.parent if place.name == own else place.parent.parent
        name = "" if place.name == own else place.name.removeprefix(own_names().shared_prefix)
        here = db.scalars(select(Series).where(Series.id.in_(select(Comic.series_id).where(
            Comic.path.startswith(f"{folder}/", autoescape=True), Comic.missing.is_(False), Comic.trashed.is_(False)))))
        return [s for s in here if not name or _component(s.name) == name][:20]
    return _at_path(db, kind, str(place.parent)) if place.name == own else []


def rehome(db: Session, kind: str, src_id: int, dst_id: int) -> str | None:
    """Database only: the notes of ``src_id`` become ``dst_id``'s. "rekeyed" (the target had none: its place is the
    source's folder until the next write settles it), "joined" (the target has a place: the source's folder waits
    in its ``pending_json`` and is joined into it by the next ``settle``), None (nothing to do)."""
    if src_id == dst_id:
        return None
    src = _place(db, kind, src_id)
    if src is None:
        return None
    dst = _place(db, kind, dst_id)
    if dst is None:
        src.entity_id, src.updated_at = dst_id, utcnow()
        db.flush()
        return "rekeyed"
    _set_pending(dst, [*pending_of(dst), src.path, *pending_of(src)])
    dst.updated_at = utcnow()
    db.delete(src)
    db.flush()
    return "joined"


SERIES_WENT = "own_series_went"  # session.info: {old series id: Counter(new series id)} (models' set event)


def note_series_change(session: Session | None, old, new) -> None:
    if session is None or not isinstance(old, int) or old == new:
        return
    session.info.setdefault(SERIES_WENT, {}).setdefault(old, Counter())[new] += 1


def _went(db: Session, series_id: int, row: OwnPlace, gone: set[int]) -> int | None:
    """Where the comics of an emptied series went: the series most of them were moved to in this session (a
    ComicVine rename, a merge, another library), else (a series that had a folder of its own) the series most of
    the comics now in that folder belong to. None: nowhere known."""
    counts: Counter = Counter(db.info.get(SERIES_WENT, {}).get(series_id) or {})
    for sid, _n in counts.most_common():
        if sid and sid not in gone and db.get(Series, sid) is not None:
            return sid
    place = Path(row.path)
    if place.name != own_names().own:
        return None  # a "Series - <name>" folder shares its folder with other series: no guessing
    prefix = str(place.parent).rstrip("/") + "/"
    here = Counter(db.scalars(select(Comic.series_id).where(
        Comic.path.startswith(prefix, autoescape=True), Comic.series_id.is_not(None), Comic.missing.is_(False),
        Comic.trashed.is_(False), Comic.book_id.is_(None))))
    for sid, _n in here.most_common():
        if sid not in gone and sid != series_id:
            return sid
    return None


def rehome_empty_series(db: Session, series_ids: list[int]) -> None:
    """``library.cleanup_empty_series``, before the empty series rows go: their notes go where their comics went
    (``rehome``), else the place is orphaned (listed on the notes page, re-attachable). Database only."""
    if not series_ids:
        return
    gone = set(series_ids)
    rows = list(db.scalars(select(OwnPlace).where(OwnPlace.kind == KIND_SERIES, OwnPlace.entity_id.in_(series_ids))))
    for row in rows:
        target = _went(db, row.entity_id, row, gone)
        if target is not None:
            rehome(db, KIND_SERIES, row.entity_id, target)
            log.info("Own notes of series %s re-homed to series %s", row.entity_id, target)
        else:
            orphan(db, row)
            log.info("Own notes of series %s orphaned (its comics went nowhere known): %s", row.entity_id, row.path)
    db.flush()


def settle_now(db: Session, kind: str, entity_id: int) -> None:
    """Best effort after a user's action (a merge): the pending folders joined now, so the target shows both notes
    at once. Takes the file locks briefly; busy or failing: the next write does it."""
    from .. import locks

    row = _place(db, kind, entity_id)
    if row is None or not row.pending_json:
        return
    db.commit()
    try:
        with locks.files_for_request():
            if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
                return
            try:
                obj = entity(db, kind, entity_id)
                if _live(obj, kind):
                    settle(db, kind, obj)
                db.commit()
            finally:
                locks.DUMP_LOCK.release()
    except Exception as exc:  # noqa: BLE001 - the merge itself is done; the next write joins them
        db.rollback()
        log.warning("Own notes of %s %s not joined now: %s", kind, entity_id, exc)


def follow_all(db: Session, moved: bool = True) -> int:
    """``settle`` for every remembered entity whose files are not where they belong (a handful of rows; the disk is
    touched only for those). Commits each. Called after the moves that change folders; ``moved`` False: after an edit of
    items that left their files and their series as they were."""
    count = 0
    for row in _to_look_at(db, moved):
        try:
            obj = entity(db, row.kind, row.entity_id)
        except (LookupError, ValueError):
            continue
        if not _live(obj, row.kind):
            continue
        target = computed_root(db, row.kind, obj)
        if target is None or (str(target) == row.path and not row.pending_json):
            continue
        try:
            if settle(db, row.kind, obj) == target:
                count += 1
            db.commit()
        except Exception as exc:  # noqa: BLE001 - one entity must not stop the others
            db.rollback()
            log.warning("Own files of %s %s did not follow: %s", row.kind, row.entity_id, exc)
    return count


def _to_look_at(db: Session, moved: bool) -> list[OwnPlace]:
    """The rows ``follow_all`` asks about one by one: not those that one question about all of them finds where they
    belong. After no move (``moved`` False) that is also a series' notes in either of its two folders (which of them, the
    other series there decide), and nothing but items and series can be out of place."""
    rows = {(row.kind, row.entity_id): row for row in db.scalars(select(OwnPlace))
            if moved or row.kind in (KIND_ITEM, KIND_SERIES)}
    libraries = {lib.id: lib for lib in db.scalars(select(Library))}
    data = data_root(KIND_ITEM, 0).parent

    def look(key: tuple[str, int], library_id: int, places) -> None:
        path, library = Path(rows[key].path), libraries.get(library_id)
        if library is not None and not rows[key].pending_json and (
                path.parent == data if library.in_place else path in places(Path(library.path))):
            del rows[key]

    ids = [i for kind, i in rows if kind == KIND_ITEM]
    for at in range(0, len(ids), 900):
        for item in db.execute(select(Comic.id, Comic.path, Comic.file_ext, Comic.library_id).where(
                Comic.id.in_(ids[at:at + 900]), Comic.book_id.is_(None), Comic.file_role != ROLE_ATTACHMENT)):
            look((KIND_ITEM, item.id), item.library_id, lambda _root: (item_root(item), item_root(item, whole=True)))
    ids = [] if moved else [i for kind, i in rows if kind == KIND_SERIES]
    for at in range(0, len(ids), 900):
        files: dict[tuple, list[Path]] = {}
        for *series, path in db.execute(select(Series.id, Series.library_id, Series.name, Comic.path).join(
                Comic, Comic.series_id == Series.id).where(
                Series.id.in_(ids[at:at + 900]), Comic.missing.is_(False), Comic.trashed.is_(False))):
            files.setdefault(tuple(series), []).append(Path(path))
        for (series_id, library_id, name), paths in files.items():
            look((KIND_SERIES, series_id), library_id, lambda root: _series_roots(paths, root, name))
    return list(rows.values())


def write_note(lv: Level, text: str, base: str | None) -> str:
    """Saves the note (atomically: a temp file then a rename). ``base`` = the version the browser read ("" = none):
    another version on disk raises Conflict with the text there. An empty text never makes a file. Returns the new
    version."""
    from . import atomic
    from .write_guard import guard_write

    if len(text) > NOTE_MAX_CHARS:
        raise ValueError(f"The note is too long (at most {NOTE_MAX_CHARS} characters)")
    path = lv.path / own_names().note
    current = _read_note(path)
    if (problem := note_problem(current)) is not None:
        raise ValueError(problem)  # 0.90: never cut short or replace what could not be read
    if base is not None and version_of(current) != base:
        raise Conflict(current.decode("utf-8", errors="replace") if current is not None else "", version_of(current))
    data = text.encode("utf-8")
    if current is None and not text.strip():
        return ""
    if current == data:
        return version_of(data)
    guard_write(lv.path, "write a note")  # before the folder is made
    lv.path.mkdir(parents=True, exist_ok=True)
    atomic.write_bytes(path, data, fsync=True)
    iostats.record("file_write")
    return version_of(data)


def upload_folder(lv: Level, image: bool) -> Path:
    return lv.path / (own_names().images if image else own_names().files)


def image_name(ext: str) -> tuple[str, str]:
    """A pasted picture's name: date, time and a random part (no spaces: the Markdown link needs no escaping)."""
    return f"{time.strftime('%Y-%m-%d-%H%M%S')}-{uuid.uuid4().hex[:6]}", ext.lower()


# --- one file of the entity (serving, trash, rename) ------------------------------------------------------------------

def file_path(root: Path, rel: str) -> Path | None:
    """A regular file inside ``root`` (no "..", no hidden parts, no link out of it), else None."""
    rel = _safe_rel(rel)
    if rel is None:
        return None
    path = root / rel
    try:
        st = path.lstat()
        if not stat_mod.S_ISREG(st.st_mode):
            return None
        if root.resolve() not in path.resolve().parents:
            return None
    except (OSError, RuntimeError):
        return None
    return path


def _changeable(lv_root: Path, path: Path) -> bool:
    """Only the user's attachments and pictures go to the trash or get renamed; the notes stay (an empty text)."""
    parts = path.relative_to(lv_root).parts
    return len(parts) >= 2 and (own_names().images in parts[:-1] or own_names().files in parts[:-1])


def _trash_dest(db: Session, src: Path) -> Path:
    from .. import settings_store
    from .organizer import _safe_component

    root = settings_store.trash_dir(db)
    lib_root = _library_root(db, src)
    if lib_root is not None:
        from ..models import Library

        lib = db.scalar(select(Library).where(Library.path == str(lib_root)))
        try:
            return root / _safe_component(lib.name if lib else lib_root.name) / src.relative_to(lib_root)
        except ValueError:
            pass
    return root / own_names().own / src.name


def trash_file(db: Session, kind: str, obj, root: Path, rel: str) -> TrashItem:
    """One of the user's files into the trash (restorable where it was). The caller holds the file locks; commits."""
    from . import safe_move

    src = file_path(root, rel)
    if src is None or not _changeable(root, src):
        raise FileNotFoundError("No such file (reload the page)")
    size = src.stat().st_size
    dest = safe_move.move_file(src, _trash_dest(db, src))
    iostats.record("file_move")
    try:
        item = TrashItem(comic_id=None, original_path=str(src), trash_path=str(dest), file_name=src.name,
                         file_size=size, library_name=obj.library.name if obj.library else "", reason="manual",
                         trashed_at=utcnow(), progress_json="[]",
                         snapshot_json=json.dumps({"series": title_of(kind, obj), "title": src.name,
                                                   "format": "attachment", "own_file": True,
                                                   "own": {"kind": kind, "id": obj.id},
                                                   "own_rel": src.relative_to(root).as_posix()},
                                                  ensure_ascii=False))
        db.add(item)
        db.commit()
    except BaseException:
        db.rollback()
        safe_move.move_file(dest, src, unique=False)
        raise
    audit.record("trash", None, src.name, src, dest, reason="manual", own=kind, own_id=obj.id)
    _prune_up(src.parent, root)
    return item


def rename_file(root: Path, rel: str, name: str) -> Path:
    """Renames one of the user's files in its folder, never over another file (FileExistsError)."""
    from . import safe_move
    from .upload_guard import clean_name

    src = file_path(root, rel)
    if src is None or not _changeable(root, src):
        raise FileNotFoundError("No such file (reload the page)")
    new = clean_name(name)
    if not new or new.startswith("."):
        raise ValueError("Not a usable file name")
    if new == src.name:
        return src
    dest = safe_move.move_file(src, src.with_name(new), unique=False)
    iostats.record("file_move")
    audit.record("rename own file", None, new, src, dest)
    return dest


def is_own_item(item: TrashItem) -> bool:
    try:
        return bool(json.loads(item.snapshot_json or "{}").get("own_file"))
    except ValueError:
        return False


def restore_target(db: Session, item: TrashItem) -> Path:
    """0.90: where a trashed own file goes back: its place inside the entity's folder as it is NOW (a rename or a
    tidy-up may have moved the entity's files since: ``settle``), else (the entity is gone, another one has its id
    now, an item trashed before 0.90) the path it had."""
    from .correction_writes import newer_than

    try:
        snap = json.loads(item.snapshot_json or "{}")
    except ValueError:
        snap = {}
    own, rel = snap.get("own") or {}, _safe_rel(snap.get("own_rel") or "")
    if rel and isinstance(own, dict) and own.get("kind") in KINDS and isinstance(own.get("id"), int):
        try:
            obj = entity(db, own["kind"], own["id"])
        except (LookupError, ValueError):
            obj = None
        its_own = obj is not None and _live(obj, own["kind"]) and not newer_than(db, own["kind"], obj, item.trashed_at)
        root = current_root(db, own["kind"], obj) if its_own else None
        if root is not None:
            return root / rel
    return Path(item.original_path)


def restore(db: Session, item: TrashItem) -> None:
    """Back where it belongs (``restore_target``; its folder made again when it went), " (n)" when the name was
    taken meanwhile."""
    from . import safe_move

    src = Path(item.trash_path)
    if not src.is_file():
        raise FileNotFoundError(f"No longer in the trash: {src}")
    dest = safe_move.move_file(src, restore_target(db, item))
    iostats.record("file_move")
    try:
        db.delete(item)
        db.commit()
    except BaseException:
        db.rollback()
        safe_move.move_file(dest, src, unique=False)
        raise
    audit.record("restore", None, dest.name, src, dest, own_file=True)


def delete_files(item: TrashItem) -> int:
    path = Path(item.trash_path)
    try:
        st = path.lstat()
    except OSError:
        return 0
    if not stat_mod.S_ISREG(st.st_mode):
        return 0
    path.unlink()
    return st.st_size


def has_notes(db: Session, kind: str, entity_id: int) -> bool:
    """Something was written for the entity (the database only; never the disk): the detail payloads' ``has_notes``
    (0.90: a panel the user left open opens by itself only then, so a page without notes never wakes the disk)."""
    return _place(db, kind, entity_id) is not None


def noted_ids(db: Session, kind: str, ids) -> set[int]:
    """0.90: which of ``ids`` have notes or own files (the cards' marker; one query, never the disk)."""
    ids = list({int(i) for i in ids})
    if not ids:
        return set()
    out: set[int] = set()
    for i in range(0, len(ids), 900):  # SQLite's variable limit
        out.update(db.scalars(select(OwnPlace.entity_id).where(OwnPlace.kind == kind,
                                                               OwnPlace.entity_id.in_(ids[i:i + 900]))))
    return out


# --- every note of the user (0.90: the "My notes" page) ---------------------------------------------------------------

SEARCH_MAX_HITS = 200
SEARCH_MAX_NOTES = 5000


def _count_files(root: Path) -> int:
    n = 0
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        n += sum(1 for name in names if name != own_names().note and not name.startswith("."))
    return n


def _row_info(db: Session, row: OwnPlace) -> dict:
    out = {"id": row.id, "kind": row.kind, "entity_id": row.entity_id, "path": row.path,
           "updated_at": row.updated_at.isoformat() + "Z" if row.updated_at else None, "orphan": is_orphan(row)}
    if is_orphan(row):
        place = Path(row.path)
        name = place.name[len(own_names().shared_prefix):] if place.name.startswith(own_names().shared_prefix) else \
            place.parent.name if place.name == own_names().own else place.name
        return out | {"name": _gone(row).get("name") or name, "library": "", "base_kind": row.kind[len(ORPHAN):]}
    try:
        obj = entity(db, row.kind, row.entity_id)
    except (LookupError, ValueError):
        return out | {"name": "", "library": "", "base_kind": row.kind, "gone": True}
    name = title_of(row.kind, obj)
    if row.kind == KIND_ITEM:
        name = obj.title or obj.file_name
        if obj.series is not None and obj.library.kind != "book":
            name = f"{obj.series.name} {obj.number or ''}".strip() + (f": {obj.title}" if obj.title else "")
    return out | {"name": name, "library": obj.library.name if obj.library else "", "base_kind": row.kind,
                  "series_id": obj.series_id if row.kind == KIND_ITEM else None}


def overview(db: Session) -> list[dict]:
    """Every remembered place with its entity's name, newest first; the files counted and the course's stray
    lesson / chapter notes found on disk (only when the notes page opens)."""
    out = []
    for row in db.scalars(select(OwnPlace).order_by(OwnPlace.updated_at.desc())):
        info = _row_info(db, row)
        place = Path(row.path)
        info["exists"] = place.is_dir()
        info["files"] = _count_files(place) if info["exists"] else 0
        info["has_note"] = (place / own_names().note).is_file()
        if row.kind == KIND_VIDEO and not info.get("gone"):
            try:
                info["stray"] = len(stray_levels(db, entity(db, KIND_VIDEO, row.entity_id)))
            except (LookupError, ValueError, OSError):
                info["stray"] = 0
        out.append(info)
    iostats.record("file_read")
    return out


def _fold(text: str) -> str:
    import unicodedata

    text = text.casefold().replace("ł", "l")  # "ł" has no decomposition: "zazolc" finds "Zażółć"
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def search(db: Session, query: str) -> list[dict]:
    """Every note (the note file at any level of every remembered place) holding ``query`` (case and accents
    ignored): the place, the level and a snippet. Reads the notes: only when the user presses Search."""
    q = _fold(query.strip())
    if not q:
        return []
    hits: list[dict] = []
    read = 0
    for row in db.scalars(select(OwnPlace).order_by(OwnPlace.updated_at.desc())):
        root = Path(row.path)
        if not root.is_dir():
            continue
        info = None
        for dirpath, dirs, names in os.walk(root):
            skip = (own_names().images, own_names().files)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in skip)
            if own_names().note not in names or read >= SEARCH_MAX_NOTES:
                continue
            here = Path(dirpath)
            if row.kind == KIND_SERIES and here != root and root.name == own_names().own:
                continue  # a series' own folder holds its items' folders: those are other places
            data = _read_note(here / own_names().note)
            read += 1
            if data is None:
                continue
            text = data.decode("utf-8", errors="replace")
            folded = _fold(text)
            at = folded.find(q)
            if at < 0:
                continue
            info = info or _row_info(db, row)
            start = max(0, at - 80)
            snippet = (("…" if start else "") + text[start:at + len(q) + 120].replace("\n", " ")).strip()
            hits.append(info | {"level": here.relative_to(root).as_posix() if here != root else "",
                                "snippet": snippet})
            if len(hits) >= SEARCH_MAX_HITS:
                return hits
    iostats.record("file_read")
    return hits


def attach_orphan(db: Session, row: OwnPlace, kind: str, entity_id: int) -> None:
    """An orphaned place given to a live entity of its kind: joined into its notes (``rehome``), then settled.
    The caller holds the file locks; commits."""
    if not is_orphan(row) or row.kind[len(ORPHAN):] != kind:
        raise ValueError("These notes belong to another kind of entry")
    obj = entity(db, kind, entity_id)
    if not _live(obj, kind):
        raise ValueError(GONE)
    dst = _place(db, kind, obj.id)
    if dst is None:
        adopt(row, kind, obj.id)
        row.updated_at = utcnow()
    else:
        _set_pending(dst, [*pending_of(dst), row.path, *pending_of(row)])
        db.delete(row)
    db.flush()
    settle(db, kind, obj)
    db.commit()
    audit.record("attach own notes", None, title_of(kind, obj), row.path, None, own=kind, own_id=obj.id)
