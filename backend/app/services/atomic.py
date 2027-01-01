"""Atomic writes of the app's own working files (cache, thumbnails, previews).

A reader never sees a half-written file: the bytes go to a hidden temp file next to the target first, then
``os.replace`` puts it in place. A crash leaves at most a ``.rc-tmp-*`` file behind, never a truncated cover.
"""

import os
import uuid
from pathlib import Path

TEMP_PREFIX = ".rc-tmp-"


def temp_name(path: Path) -> Path:
    """The end of a long name is left out: a file whose own name just fits the file system is written like any other."""
    from .safe_move import fit_name

    return path.with_name(fit_name(f"{TEMP_PREFIX}{uuid.uuid4().hex[:12]}-{path.name}", ""))


def write_bytes(path: Path, data: bytes, *, fsync: bool = False) -> None:
    from .write_guard import guard_write

    guard_write(path, "write a file")  # never under an in-place library (WriteBlocked, a PermissionError)
    tmp = temp_name(path)
    try:
        with open(tmp, "wb") as out:
            out.write(data)
            if fsync:
                out.flush()
                os.fsync(out.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def fsync_file(path: Path) -> None:
    with open(path, "rb") as fh:
        os.fsync(fh.fileno())


def fsync_dir(folder: Path) -> None:
    """Makes a rename in ``folder`` durable. Best effort: some file systems refuse a directory fsync."""
    try:
        fd = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
