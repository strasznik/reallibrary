"""Admin -> Libraries -> "Move to another folder / disk" (services/library_move.py). Admin only; the CSRF header
guard of main.py covers every POST. Each step is a job (the page follows it); the requests only check and queue,
except the manual mode's switch, which only rewrites stored paths."""

import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import locks
from ..db import get_db
from ..models import Library, LibraryMove, User, utcnow
from ..security import require_admin
from ..services import library_move as lm
from .common import PathId

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["admin"])


class MoveIn(BaseModel):
    target: str = Field(min_length=1, max_length=4000)
    mode: str = Field(pattern="^(copy|manual)$")
    content_check: bool = False  # manual mode: also compare contents with the old folder (reads both)


class CancelIn(BaseModel):
    remove_partial: bool = False  # copy mode: remove what this move wrote into the new folder


class SwitchIn(BaseModel):
    accept_missing: bool = False


class CheckIn(BaseModel):
    content_check: bool | None = None


def _get(db: Session, move_id: int) -> LibraryMove:
    move = db.get(LibraryMove, move_id)
    if move is None:
        raise HTTPException(404, "Library move not found")
    return move


def _queue(db: Session, move: LibraryMove, step: str) -> dict:
    """Queues the move's next job. The request's own changes are committed first: ``jobs.enqueue`` writes in a
    session of its own, which would wait for an open write here until SQLite's busy timeout."""
    if lm.job_active(db, move):
        db.rollback()
        raise HTTPException(409, "This move is already working; wait for its job to finish")
    db.commit()
    move.job_id = lm.enqueue(move, step)
    move.updated_at = utcnow()
    db.commit()
    return lm.describe(db, move)


def _errors(fn):
    """MoveError -> 400, MoveConflict -> 409, with the service's text."""
    try:
        return fn()
    except lm.MoveError as exc:
        raise HTTPException(400, str(exc)) from None
    except lm.MoveConflict as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/library-moves")
def list_moves(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The moves the Libraries page shows: every one not finished, plus the last finished or cancelled one of each
    library (its report)."""
    rows = list(db.scalars(select(LibraryMove).order_by(LibraryMove.id.desc())))
    out, seen = [], set()
    for move in rows:
        if move.status in (*lm.OPEN, lm.SWITCHED):
            out.append(lm.describe(db, move))
            seen.add(move.library_id)
    for move in rows:
        if move.library_id not in seen and move.status in (lm.DONE, lm.CANCELLED):
            out.append(lm.describe(db, move))
            seen.add(move.library_id)
    return out


@router.get("/library-moves/{move_id}")
def get_move(move_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return lm.describe(db, _get(db, move_id))


@router.post("/libraries/{library_id}/move")
def create_move(library_id: PathId, body: MoveIn, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    """Starts a move: copy mode measures the library first (nothing is copied before "start"); manual mode checks
    the new folder."""
    library = db.get(Library, library_id)
    if library is None:
        raise HTTPException(404, "Library not found")
    if library.in_place:  # the move copies and then removes the old folder: never for a folder the app only reads
        raise HTTPException(400, "An in-place library is not moved by the app: move its folder yourself, then change "
                                 "its path in Admin -> Libraries")
    move = _errors(lambda: lm.create(db, library, body.target, body.mode, content_check=body.content_check,
                                     by=user.username))
    return _queue(db, move, "check" if move.mode == lm.MODE_MANUAL else "measure")


@router.post("/library-moves/{move_id}/measure")
def measure_again(move_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    move = _get(db, move_id)
    if move.mode != lm.MODE_COPY or move.status not in (lm.PLANNED, lm.MEASURING):
        raise HTTPException(409, "This move is past its measurement")
    if lm.job_active(db, move):
        raise HTTPException(409, "This move is already working; wait for its job to finish")
    lm.drop_confirmation(move)
    move.status = lm.MEASURING
    return _queue(db, move, "measure")


@router.post("/library-moves/{move_id}/start")
def start_copy(move_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The user's yes after the measurement (size, free space, warnings): the copy job is queued."""
    move = _get(db, move_id)
    if lm.job_active(db, move):
        raise HTTPException(409, "This move is already working; wait for its job to finish")
    _errors(lambda: lm.start(db, move))
    return _queue(db, move, "copy")


@router.post("/library-moves/{move_id}/continue")
def continue_copy(move_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """An unfinished copy (stopped, cut off by a restart, a full or missing disk) goes on: only what is not
    verified yet is copied."""
    move = _get(db, move_id)
    if move.mode != lm.MODE_COPY or move.status != lm.COPYING:
        raise HTTPException(409, "This move has no unfinished copy")
    if not lm._owns(move):
        raise HTTPException(400, "The new folder is not available (or lost its marker file); reconnect it first")
    if lm.job_active(db, move):
        raise HTTPException(409, "This move is already working; wait for its job to finish")
    log.info("Library move %s: copy continued by %s", move.id, user.username)
    move.message = None
    lm.drop_confirmation(move)  # "Continue" is not the confirmation: a stop asks again
    return _queue(db, move, "copy")


@router.post("/library-moves/{move_id}/verify")
def verify_copy(move_id: PathId, body: CheckIn | None = None, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    """"Check again": copy mode re-reads what is in the new folder; manual mode checks the new folder again."""
    move = _get(db, move_id)
    if lm.job_active(db, move):
        raise HTTPException(409, "This move is already working; wait for its job to finish")
    if move.mode == lm.MODE_COPY:
        if move.status != lm.COPYING:
            raise HTTPException(409, "This move has no unfinished copy")
        lm.drop_confirmation(move)
        return _queue(db, move, "verify")
    if move.status not in (lm.CHECKED, lm.CHECKING):
        raise HTTPException(409, "This move is not waiting for a check")
    if body is not None and body.content_check is not None:
        move.content_check = body.content_check
    move.status = lm.CHECKING
    return _queue(db, move, "check")


@router.post("/library-moves/{move_id}/cancel")
def cancel_move(move_id: PathId, body: CancelIn | None = None, db: Session = Depends(get_db),
                user: User = Depends(require_admin)):
    """Cancels a move before its switch: the library stays where it is. ``remove_partial``: what this move wrote into
    the new folder is removed (a job); else it stays there with its marker, and a new move of this library into the
    same folder takes it up again."""
    move = _get(db, move_id)
    if move.status not in lm.OPEN:
        raise HTTPException(409, "This move cannot be cancelled any more")
    if lm.job_active(db, move):
        raise HTTPException(409, "This move is working: stop its job in the jobs list first")
    lm.drop_confirmation(move)
    if move.mode == lm.MODE_COPY and body is not None and body.remove_partial:
        # the copies may be the only bytes left while the library's folder is not the measured one: nothing goes
        problem = lm.cancel_problem(db, move)
        if problem:
            db.rollback()
            raise HTTPException(409, problem)
    log.info("Library move %s of %s cancelled by %s%s", move.id, move.source, user.username,
             " (removing the partial copy)" if body and body.remove_partial else "")
    if move.mode == lm.MODE_COPY and body is not None and body.remove_partial:
        return _queue(db, move, "cancel")
    move.status, move.finished_at, move.updated_at = lm.CANCELLED, utcnow(), utcnow()
    lm.drop_damaged_ok(db, move)  # a confirmation of damaged copies never outlives a cancel
    db.commit()
    return lm.describe(db, move)


class ConfirmIn(BaseModel):
    kind: str = Field(pattern="^(identity|vanish|known|damaged)$")
    count: int = Field(ge=0)
    token: str = Field(min_length=1, max_length=64)  # the stop's own token: the exact set or folder it showed


@router.post("/library-moves/{move_id}/confirm-gone")
def confirm_gone(move_id: PathId, body: ConfirmIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """After a stop that asked the user to look at the library's folder (it is another folder on disk now, many files
    vanished at once, files the library lists vanished) or at kept copies that changed in the new folder: the user
    confirms exactly what the page showed ("the folder is right", "these files were removed on purpose", "switch with
    these copies as they are") and the stopped step runs again with that confirmation."""
    move = _get(db, move_id)
    if lm.job_active(db, move):
        raise HTTPException(409, "This move is already working; wait for its job to finish")
    step = _errors(lambda: lm.confirm_gone(db, move, body.kind, body.count, body.token))
    log.info("Library move %s: %s (%d) confirmed by %s", move.id, body.kind, body.count, user.username)
    return _queue(db, move, step)


@router.get("/library-moves/{move_id}/guard-list")
def guard_list(move_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Every path of the stop the page asks a confirmation for (the dialog shows the first few), as a plain text
    download, one path per line."""
    move = _get(db, move_id)
    rels = lm.guard_list(move)
    if rels is None:
        raise HTTPException(404, "This move is not waiting for a confirmation about files")
    kind = lm._guard_of(move).get("kind") or "files"
    return PlainTextResponse("".join(f"{rel}\n" for rel in rels), headers={
        "Content-Disposition": f'attachment; filename="library-move-{move.id}-{kind}.txt"'})


@router.post("/library-moves/{move_id}/switch")
def switch_manual(move_id: PathId, body: SwitchIn | None = None, db: Session = Depends(get_db),
                  user: User = Depends(require_admin)):
    """Manual mode: the library goes to the checked new folder (missing files only when accepted)."""
    move = _get(db, move_id)
    if lm.job_active(db, move):
        raise HTTPException(409, "This move is already working; wait for its job to finish")
    try:
        with locks.files_for_request(5.0):
            if not locks.acquire_for_owner(locks.DUMP_LOCK_WAIT):
                raise HTTPException(409, locks.DUMP_BUSY)
            try:
                db.rollback()  # no write open while waiting above; read the move again under the locks
                move = _get(db, move_id)
                result = _errors(lambda: lm.switch_manual(db, move, bool(body and body.accept_missing)))
            finally:
                locks.DUMP_LOCK.release()
    except locks.FilesBusy as exc:
        raise HTTPException(409, str(exc)) from None
    log.info("Library move %s: switched to %s by %s (%d missing files accepted)", move.id, move.target,
             user.username, result["missing"])
    return lm.describe(db, move)


@router.post("/library-moves/{move_id}/remove-old")
def remove_old(move_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """After a copy's switch: the old copy goes, on the user's explicit yes (only files verified at the switch)."""
    move = _get(db, move_id)
    if move.status != lm.SWITCHED:
        raise HTTPException(409, "This move has no old copy waiting")
    problem = lm.remove_old_problem(db, move)  # checked again by the job, right before anything is deleted
    if problem:
        raise HTTPException(409, problem)
    log.info("Library move %s: removal of the old copy in %s asked by %s", move.id, move.source, user.username)
    move.message = None  # an earlier refusal or partial removal is no longer the news
    return _queue(db, move, "remove_old")


@router.post("/library-moves/{move_id}/keep-old")
def keep_old(move_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The old copy stays where it is and is no longer shown; the app forgets it (it never removes it later)."""
    move = _get(db, move_id)
    if move.status != lm.SWITCHED or lm.job_active(db, move):
        raise HTTPException(409, "This move has no old copy waiting")
    move.status, move.finished_at, move.updated_at, move.message = lm.DONE, utcnow(), utcnow(), None
    move.result_json = json.dumps({**json.loads(move.result_json or "{}"), "kept_old": True})
    db.commit()
    lm.drop_stale_markers(db)
    log.info("Library move %s: the old copy in %s is kept by %s", move.id, move.source, user.username)
    return lm.describe(db, move)


STATE_GROUPS = {"failed": (lm.FAILED,), "pending": (lm.PENDING,), "missing": (lm.MISSING,),
                "different": (lm.DIFFERENT,), "problems": (lm.FAILED, lm.MISSING, lm.DIFFERENT),
                "vanished": lm.VANISHED_STATES}  # left the library's folder during the move (kept, damaged, gone)


@router.get("/library-moves/{move_id}/files")
def move_files(move_id: PathId, state: str = "problems", download: bool = False, db: Session = Depends(get_db),
               user: User = Depends(require_admin)):
    """The entries of one state group (``failed``, ``pending``, ``missing``, ``different``, ``problems``,
    ``vanished``: left the library's folder during the move, kept or gone), with the reason; ``download``: all of
    them as a plain text list (path, tab, state, reason)."""
    move = _get(db, move_id)
    states = STATE_GROUPS.get(state)
    if states is None:
        raise HTTPException(400, "Unknown file list")
    rows = lm.file_list(db, move, states, None if download else lm.LIST_LIMIT, files_only=state == "vanished")
    if download:
        body = "".join(f"{r['rel']}\t{r['state']}\t{r['error'] or ''}\n" for r in rows)
        return PlainTextResponse(body, headers={"Content-Disposition": f'attachment; filename="library-move-{move.id}-{state}.txt"'})
    return {"files": rows, "limit": lm.LIST_LIMIT}
