"""A user's own notes and files (services/own_files.py): one Markdown note, pasted pictures and
uploaded attachments per video course / chapter / lesson, per series and per item, kept in "own" folders of the
collection. Admins only (they write into the collection). Read only when the panel opens (the library disk may
sleep): no list page asks for any of this."""

from __future__ import annotations

import logging
from pathlib import Path

import anyio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import audit, iostats, locks
from ..db import get_db
from ..locks import DumpBusy, FilesBusy
from ..models import User
from ..security import require_admin
from ..services import own_files as svc
from ..services.upload_guard import clean_name, discard, publish_upload, receive
from .audiobooks import _locked_files
from .common import PathId
from .videos import _view_headers

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["own files"])

Kind = Literal["video", "series", "comic", "article", "watch_later"]


def _entity(db: Session, kind: str, entity_id: int):
    try:
        return svc.entity(db, kind, entity_id)
    except LookupError:
        raise HTTPException(404, svc.NOT_FOUND) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _level(db: Session, kind: str, obj, chapter: str | None, lesson: str | None, root: Path | None = None):
    try:
        return svc.level(db, kind, obj, chapter, lesson, root=root)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _base(kind: str, entity_id: int) -> str:
    return f"/api/own/{kind}/{entity_id}/file/"


def _out(kind: str, obj, lv: svc.Level, data: dict) -> dict:
    lib_root = Path(obj.library.path) if obj.library else None
    try:
        where = lv.path.relative_to(lib_root).as_posix() if lib_root else str(lv.path)
    except ValueError:
        where = ""  # a loose video's files in the data folder
    return {**data, "level": lv.rel, "title": lv.title, "writable": lv.writable, "base": _base(kind, obj.id),
            "where": where, "images_dir": svc.own_names().images, "names": svc.own_names().public()}


@router.get("/own/{kind}/{entity_id}")
def get_own(kind: Kind, entity_id: PathId, chapter: str | None = None, lesson: str | None = None,
            db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The note and the user's files of one level (reads the own folder: only when the panel opens)."""
    obj = _entity(db, kind, entity_id)
    lv = _level(db, kind, obj, chapter, lesson)
    db.close()
    return _out(kind, obj, lv, svc.read(lv))


class NoteIn(BaseModel):
    text: str = Field(max_length=svc.NOTE_MAX_CHARS)
    base: str | None = Field(default=None, max_length=64)  # the version read ("" = there was none); None = overwrite


def _file_op(db: Session, user: User, fn):
    db.commit()
    try:
        with audit.actor(user.username):
            return _locked_files(fn)
    except (DumpBusy, FilesBusy) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except FileExistsError:
        db.rollback()
        raise HTTPException(409, "A file of this name is already there") from None
    except FileNotFoundError as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from None
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None


def _settled(db: Session, kind: str, entity_id: int, chapter: str | None,
             lesson: str | None) -> tuple[object, svc.Level]:
    """Inside the file locks: the entity read again, its files moved where they belong, the level to write to."""
    obj = svc.entity(db, kind, entity_id)
    lv = svc.level(db, kind, obj, chapter, lesson)
    if not lv.writable:
        raise ValueError(svc.GONE)
    root = svc.settle(db, kind, obj)
    db.commit()
    return obj, svc.level(db, kind, obj, chapter, lesson, root=root)


@router.put("/own/{kind}/{entity_id}/note")
def put_note(kind: Kind, entity_id: PathId, body: NoteIn, chapter: str | None = None, lesson: str | None = None,
             db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Saves the note. 409 {conflict, text, version} when it changed since the browser read ``base``."""
    _entity(db, kind, entity_id)

    def run():
        obj, lv = _settled(db, kind, entity_id, chapter, lesson)
        version = svc.write_note(lv, body.text, body.base)
        return {"ok": True, "version": version, "exists": bool(version)}

    try:
        return _file_op(db, user, run)
    except HTTPException:
        raise
    except svc.Conflict as exc:
        return JSONResponse({"detail": str(exc), "conflict": True, "text": exc.text, "version": exc.version},
                            status_code=409)


@router.put("/own/{kind}/{entity_id}/upload")
async def upload(kind: Kind, entity_id: PathId, request: Request, name: str, image: bool = False,
                 chapter: str | None = None, lesson: str | None = None, mtime: float | None = None,
                 db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A file from the browser: an attachment into the files folder (its own name, " (n)" when taken) or (``image``) a
    picture pasted or dropped into the note, into the images folder under a dated name. Size and free-space checks of
    every upload; a picture at most IMAGE_MAX. Returns {name, path (from the entity's folder), rel (from the level: what the note
    links)}."""
    filename = clean_name(name)
    if not filename:
        raise HTTPException(400, "The file has no name")
    ext = Path(filename).suffix.lower() if len(Path(filename).suffix) <= 16 else ""
    if image:
        if ext not in svc.IMAGE_EXTS:
            raise HTTPException(400, "A picture in a note is PNG, JPEG, GIF or WebP")
        declared = request.headers.get("content-length", "")
        if declared.isdecimal() and int(declared) > svc.IMAGE_MAX:
            raise HTTPException(413, "The picture is too big (at most 30 MB)")
        stem, ext = svc.image_name(ext)
    else:
        stem = filename[: len(filename) - len(ext)] if ext else filename

    def prepare():
        obj = _entity(db, kind, entity_id)
        lv = _level(db, kind, obj, chapter, lesson)
        staging = svc.computed_root(db, kind, obj)  # where the files belong: ``settle`` moves the others there
        if not lv.writable or staging is None:
            raise HTTPException(400, svc.GONE)
        username = user.username
        db.rollback()
        return staging, username

    staging, username = await run_in_threadpool(prepare)
    try:
        part, size = await receive(db, request, staging, mtime)  # a hidden .rc-upload-*.part, named after settle
    except BaseException:
        await _prune(db, staging)  # 0.90: a refused upload (too big, no room) leaves no empty own folders
        raise

    def finish():
        if image and size > svc.IMAGE_MAX:
            raise ValueError("The picture is too big (at most 30 MB)")
        with audit.actor(username):
            with locks.files_for_request():
                if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
                    raise DumpBusy(locks.DUMP_BUSY)
                try:
                    obj, level = _settled(db, kind, entity_id, chapter, lesson)
                    folder = svc.upload_folder(level, image)
                    folder.mkdir(parents=True, exist_ok=True)
                    target = _publish(part, folder, stem, ext)
                    iostats.record("file_write")
                    audit.record("upload own file", None, target.name, None, target, own=kind, own_id=entity_id)
                    return {"ok": True, "name": target.name, "size": size,
                            "path": target.relative_to(level.root).as_posix(),
                            "rel": target.relative_to(level.path).as_posix()}
                finally:
                    locks.DUMP_LOCK.release()

    try:
        return await run_in_threadpool(finish)
    except (DumpBusy, FilesBusy) as exc:
        raise HTTPException(409, str(exc)) from None
    except LookupError:
        raise HTTPException(404, svc.NOT_FOUND) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except OSError as exc:
        log.warning("Upload of %s to %s %s failed: %s", filename, kind, entity_id, exc)
        raise HTTPException(400, "The file could not be saved") from None
    finally:
        await discard(part)
        await _prune(db, staging)


async def _prune(db: Session, staging: Path) -> None:
    """The staging folder and its parents up to the library (or the data folder's ``own``) when they are empty:
    an upload that failed, or one that went to a chapter or lesson level below it."""
    def run() -> None:
        try:
            svc.prune_empty(db, staging)
        except Exception as exc:  # noqa: BLE001 - only tidiness: never fails the request
            log.warning("Empty own folders under %s not pruned: %s", staging, exc)
        finally:
            db.rollback()

    with anyio.CancelScope(shield=True):
        await run_in_threadpool(run)


def _publish(part: Path, folder: Path, stem: str, ext: str) -> Path:
    """``publish_upload`` from a staging file that may be on the same disk but in another folder."""
    if part.parent != folder:
        moved = folder / part.name
        from ..services.safe_move import rename_noreplace

        try:
            rename_noreplace(part, moved)
            part = moved
        except OSError:
            pass  # another disk (a loose video's data folder): publish_upload copies by hard link or replace
    try:
        return publish_upload(part, folder, stem, ext)
    finally:
        part.unlink(missing_ok=True)


@router.api_route("/own/{kind}/{entity_id}/file/{rel:path}", methods=["GET", "HEAD"])
def get_file(kind: Kind, entity_id: PathId, rel: str, download: bool = False, db: Session = Depends(get_db),
             user: User = Depends(require_admin)):
    """One of the user's own files (a picture of a note, an attachment): pictures, PDF and text open in the browser,
    HTML and SVG under the sandbox policy (no scripts), everything else downloads."""
    obj = _entity(db, kind, entity_id)
    root = svc.current_root(db, kind, obj)
    db.close()
    path = svc.file_path(root, rel) if root is not None else None
    if path is None:
        raise HTTPException(404, "No such file")
    iostats.record("file_read")
    mime, headers = _view_headers(path.name, download)
    return FileResponse(path, media_type=mime, headers={**headers, "Accept-Ranges": "bytes"})


class FileIn(BaseModel):
    path: str = Field(min_length=1, max_length=2048)
    name: str | None = Field(default=None, max_length=255)


@router.post("/own/{kind}/{entity_id}/trash")
def trash_file(kind: Kind, entity_id: PathId, body: FileIn, db: Session = Depends(get_db),
               user: User = Depends(require_admin)):
    """One of the user's own files (an attachment or a picture) into the trash; restorable where it was."""
    _entity(db, kind, entity_id)

    def run():
        obj = svc.entity(db, kind, entity_id)
        return svc.trash_file(db, kind, obj, svc.current_root(db, kind, obj), body.path)

    item = _file_op(db, user, run)
    return {"ok": True, "trash_id": item.id}


@router.post("/own/{kind}/{entity_id}/rename")
def rename_file(kind: Kind, entity_id: PathId, body: FileIn, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    _entity(db, kind, entity_id)
    if not body.name:
        raise HTTPException(400, "Not a usable file name")

    def run():
        obj = svc.entity(db, kind, entity_id)
        root = svc.current_root(db, kind, obj)
        return svc.rename_file(root, body.path, body.name).relative_to(root).as_posix()

    return {"ok": True, "path": _file_op(db, user, run)}


@router.get("/own/video/{entity_id}/stray")
def stray_notes(entity_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.90: notes and files of lessons and chapters no longer in the course (renamed, moved), with the lessons and
    chapters they can be attached to. Reads the course's own folder."""
    from ..services import videos

    obj = _entity(db, "video", entity_id)
    items = svc.stray_levels(db, obj)
    lessons = [{"rel_path": x.rel_path, "title": x.title or Path(x.rel_path).name} for x in obj.lessons]
    chapters = [{"folder": ch.get("folder") or "", "title": ch.get("title") or ch.get("folder") or obj.title}
                for ch in videos.chapters_of(obj)]
    return {"items": items, "lessons": lessons, "chapters": chapters, "base": _base("video", obj.id),
            "writable": svc._live(obj, "video")}


class AttachIn(BaseModel):
    path: str = Field(min_length=1, max_length=2048)
    chapter: str | None = Field(default=None, max_length=2048)
    lesson: str | None = Field(default=None, max_length=2048)


@router.post("/own/video/{entity_id}/attach")
def attach_stray(entity_id: PathId, body: AttachIn, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    """0.90: a stray lesson or chapter folder (``stray``) joined into a lesson or chapter of the course now."""
    _entity(db, "video", entity_id)
    if (body.chapter is None) == (body.lesson is None):
        raise HTTPException(400, "Pick a lesson or a chapter")

    def run():
        obj = svc.entity(db, "video", entity_id)
        if not svc._live(obj, "video"):
            raise ValueError(svc.GONE)
        return svc.attach_stray(db, obj, body.path, body.chapter, body.lesson)

    lv = _file_op(db, user, run)
    return {"ok": True, "level": lv.rel}


# --- the "My notes" page (0.90) ---------------------------------------------------------------------------------------

@router.get("/own-notes")
def all_notes(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Every place with notes or own files (names from the database; files counted on disk: only on this page)."""
    return {"items": svc.overview(db), "names": svc.own_names().public()}


class SearchIn(BaseModel):
    q: str = Field(min_length=1, max_length=200)


@router.post("/own-notes/search")
def search_notes(body: SearchIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The notes holding a text (case and accents ignored). Reads every note: only when the user presses Search."""
    return {"items": svc.search(db, body.q)}


class OrphanAttachIn(BaseModel):
    kind: Kind
    id: int = Field(ge=1, le=2**62)


@router.post("/own-notes/orphans/{row_id}/attach")
def attach_orphan(row_id: PathId, body: OrphanAttachIn, db: Session = Depends(get_db),
                  user: User = Depends(require_admin)):
    """Notes whose entry is gone, given to another entry of the same kind (joined with its notes)."""
    from ..models import OwnPlace

    def run():
        row = db.get(OwnPlace, row_id)
        if row is None:
            raise FileNotFoundError(svc.NOT_FOUND)
        try:
            svc.attach_orphan(db, row, body.kind, body.id)
        except LookupError:
            raise FileNotFoundError(svc.NOT_FOUND) from None

    _file_op(db, user, run)
    return {"ok": True}


@router.delete("/own-notes/orphans/{row_id}")
def forget_orphan(row_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Forgets an orphaned place (the database row only; the files on disk are never touched)."""
    from ..models import OwnPlace

    row = db.get(OwnPlace, row_id)
    if row is None or not svc.is_orphan(row):
        raise HTTPException(404, svc.NOT_FOUND)
    db.delete(row)
    db.commit()
    with audit.actor(user.username):
        audit.record("forget own notes place", None, Path(row.path).name, row.path, None)
    return {"ok": True}
