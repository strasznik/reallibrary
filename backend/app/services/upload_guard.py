"""Size and free-space checks for uploads (Dump upload, replacing a comic's file).

The limit is a setting (Admin -> Settings, "Largest upload", in GB; the default comes from RC_MAX_UPLOAD_MB).
A request whose Content-Length is over the limit, or that would leave the target disk with less than MIN_FREE,
is refused before a single byte is written; while the body streams in, the size and the free space are checked
again (a request without a length, a disk filling up meanwhile).

0.36: the upload endpoints are async (they stream the body), so every file and database step of an upload runs in
a worker thread (``stream_to_file``, ``discard``, ``receive``): a library disk that sleeps takes seconds to spin
up, and a held write lock makes SQLite wait up to 30 s; on the event loop either froze every other request.
"""

import os
import re
import shutil
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import anyio
from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

MIN_FREE = 10 * 1024 ** 3  # never fill the library disk below this (the message in _no_space says 10 GB)
CHECK_EVERY = 512 * 1024 ** 2  # free space is checked again after this many bytes


def limit_gb(db: Session) -> int:
    from ..settings_store import get_setting

    try:
        return max(1, int(get_setting(db, "max_upload_gb") or 20))
    except (TypeError, ValueError):
        return 20


def _too_big(gb: int) -> HTTPException:
    return HTTPException(413, f"File larger than the upload limit: {gb} GB")


def _no_space() -> HTTPException:
    return HTTPException(507, "Not enough free space on the disk for this file (10 GB always stay free)")


def free_bytes(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _not_moving(folder: Path) -> None:
    """Nothing is written into a library while its copy to another folder runs (services/library_move.py)."""
    from . import library_move

    try:
        library_move.refuse_writes(folder)
    except library_move.MoveConflict as exc:
        raise HTTPException(409, str(exc)) from None


class UploadGuard:
    """``guard = UploadGuard(db, request, folder)`` refuses at once what is known to be too big; call
    ``guard.add(len(chunk))`` for every chunk while writing."""

    def __init__(self, db: Session, request: Request, folder: Path):
        _not_moving(folder)
        self.gb = limit_gb(db)
        self.limit = self.gb * 1024 ** 3
        self.folder = folder
        self.size = 0
        self._next_check = CHECK_EVERY
        declared = request.headers.get("content-length", "")
        self.declared = int(declared) if declared.isdecimal() else None
        if self.declared is not None and self.declared > self.limit:
            raise _too_big(self.gb)
        if free_bytes(folder) - (self.declared or 0) < MIN_FREE:
            raise _no_space()

    def add(self, n: int) -> None:
        self.size += n
        if self.size > self.limit:
            raise _too_big(self.gb)
        if self.size >= self._next_check:
            self._next_check += CHECK_EVERY
            if free_bytes(self.folder) < MIN_FREE:
                raise _no_space()


def keep_original_date(path: Path, mtime: float | None) -> None:
    """An upload is written now, but the file has a date of its own (the browser sends File.lastModified): the
    saved file gets it back, so "which copy is newer" compares the files, not the upload times."""
    if mtime is None or not (315532800 <= mtime <= time.time() + 86400):  # 1980 .. tomorrow: else not a date
        return
    try:
        os.utime(path, (time.time(), mtime))
    except OSError:
        pass


SAFE_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def clean_name(name: str) -> str:
    """The base name of an uploaded file, without characters no file system takes ("" when nothing is left)."""
    return SAFE_NAME.sub("_", os.path.basename(name or "")).strip(" .")


def publish_upload(part: Path, folder: Path, stem: str, ext: str, db: Session | None = None) -> Path:
    """Gives the finished upload its name without ever replacing a file: the first free "<stem>[ (n)]<ext>",
    taken atomically, so a file copied in over SMB meanwhile or a second upload of the same name stays. With
    ``db``, names the database gives a comic, a trash item or a variant cover count as taken too."""
    from .organizer import _path_taken
    from .safe_move import file_name_limit, fit_name

    from .write_guard import guard_write

    guard_write(folder, "upload a file")
    for i in range(1, 1000):
        target = folder / fit_name(stem, ext, f" ({i})" if i > 1 else "", limit=file_name_limit())  # + its sidecar
        if db is not None and _path_taken(target, db):
            continue
        try:
            os.link(part, target)  # fails when the name exists: nothing is overwritten
        except FileExistsError:
            continue
        except OSError:  # no hard links on this filesystem: reserve the name, then move onto our own placeholder
            try:
                os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
            except FileExistsError:
                continue
            os.replace(part, target)
            return target
        part.unlink(missing_ok=True)
        return target
    raise OSError("Cannot find a free file name")


async def receive(db: Session, request: Request, folder: Path, mtime: float | None = None) -> tuple[Path, int]:
    """Streams the request body into a hidden ``.rc-upload-<hex>.part`` in ``folder`` (the disk cleanup removes a
    stale one), with the size and free-space checks; the file keeps the browser's date. Returns (part, size); the
    caller publishes it (``publish_upload``) or removes it. An empty body is refused. File steps in worker threads."""
    def start() -> UploadGuard:
        from .write_guard import guard_write

        guard_write(folder, "upload a file")  # nothing is ever added to an in-place library's folder
        _not_moving(folder)
        folder.mkdir(parents=True, exist_ok=True)
        return UploadGuard(db, request, folder)  # too big or no room: refused before anything is written

    guard = await run_in_threadpool(start)
    part = folder / f".rc-upload-{uuid.uuid4().hex}.part"
    try:
        await stream_to_file(request, part, guard)
        if guard.size == 0:
            raise HTTPException(400, "Empty file")
        await run_in_threadpool(keep_original_date, part, mtime)
    except BaseException:
        await discard(part)
        raise
    return part, guard.size


def _write_chunk(fh, guard: "UploadGuard | None", chunk: bytes) -> None:
    if guard is not None:
        guard.add(len(chunk))  # may check the free space (a statvfs of the target disk)
    fh.write(chunk)


async def stream_to_file(request: Request, path: Path, guard: "UploadGuard | None",
                         check: "Callable[[int], None] | None" = None) -> int:
    """0.36: writes the request body to ``path``: opening, every chunk (with the guard's checks) and closing in a
    worker thread, never on the event loop. ``check(size so far)`` may refuse (an upload without a guard). Returns
    the bytes written."""
    fh = await run_in_threadpool(open, path, "wb")
    size = 0
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if check is not None:
                check(size)
            await run_in_threadpool(_write_chunk, fh, guard, chunk)
    finally:
        with anyio.CancelScope(shield=True):  # closed also when the client went away
            await run_in_threadpool(fh.close)
    return size


async def discard(*paths: Path) -> None:
    """Removes leftovers of a failed upload in a worker thread, also while the request is being cancelled."""
    def run() -> None:
        for p in paths:
            p.unlink(missing_ok=True)

    with anyio.CancelScope(shield=True):
        await run_in_threadpool(run)
