"""Exactly one RealLibrary process per data folder.

Jobs, the watcher and the Dump lock (``locks.DUMP_LOCK``) live in the process: a second process on the same
database (a second container on the same data folder, uvicorn started with WEB_CONCURRENCY > 1) would run a
second job worker and move the same files at the same time. The app takes an exclusive ``flock`` on
``<data>/reallibrary.lock`` at startup (``acquire``) and keeps it while the process lives; the kernel lets it go
when the process ends, however it ends. A second process on the same data folder stops with ``AlreadyRunning``.
``python -m app.manage`` takes no lock (it is meant to run beside the app).
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

from .config import get_config

LOCK_NAME = "reallibrary.lock"
_held: dict[str, int] = {}  # lock path -> the open descriptor holding it (this process)


class AlreadyRunning(RuntimeError):
    pass


def lock_path(data_dir: Path | None = None) -> Path:
    return Path(data_dir or get_config().data_dir) / LOCK_NAME


def _message(path: Path) -> str:
    return (f"Another RealLibrary process is already using the data folder {path.parent} (lock {path}). "
            "Run exactly one instance per data folder.")


def acquire(data_dir: Path | None = None) -> Path:
    """Takes the lock for this process (again: a no-op) or raises AlreadyRunning."""
    path = lock_path(data_dir)
    if str(path) in _held:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise AlreadyRunning(_message(path)) from None
    except OSError:
        os.close(fd)
        raise
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    _held[str(path)] = fd
    return path


def release(data_dir: Path | None = None) -> None:
    fd = _held.pop(str(lock_path(data_dir)), None)
    if fd is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def check(data_dir: Path | None = None) -> None:
    """Raises AlreadyRunning when another process holds the lock (the supervisor's check before it starts the app;
    it does not keep the lock: the app process takes it)."""
    path = lock_path(data_dir)
    if str(path) in _held:
        return
    acquire(data_dir)
    release(data_dir)
