"""Disks a test machine does not have: a second one, one that belongs to another user, one that ignores upper and lower
case. Made-up names only."""

import builtins
import ctypes
import errno
import io
import os
import unicodedata
from pathlib import Path

from app.services import safe_move


def another_disk(monkeypatch, folder: Path) -> None:
    """``folder`` is on a disk of its own: a rename into it or out of it fails as the kernel's does (EXDEV)."""
    real = safe_move.rename_noreplace

    def inside(path) -> bool:
        return folder == Path(path) or folder in Path(path).parents

    def rename(src, dest, *args, **kw):
        if inside(src) != inside(dest):
            raise OSError(errno.EXDEV, "Invalid cross-device link", str(src), None, str(dest))
        return real(src, dest, *args, **kw)

    monkeypatch.setattr(safe_move, "rename_noreplace", rename)


def disk_of_another_user(monkeypatch, folder: Path) -> None:
    """``folder`` is on another disk (``another_disk``), mounted for another user (SMB, exFAT, NTFS with uid=0): files
    can be written there, their dates and permissions cannot be set."""
    another_disk(monkeypatch, folder)

    def refused(real):
        def call(path, *args, **kw):
            if not isinstance(path, int) and folder in Path(os.fsdecode(path)).parents:
                raise PermissionError(errno.EPERM, "Operation not permitted", str(path))
            return real(path, *args, **kw)
        return call

    monkeypatch.setattr(os, "utime", refused(os.utime))
    monkeypatch.setattr(os, "chmod", refused(os.chmod))


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def case_ignoring_disk(monkeypatch, root: Path, *, renames_case: bool = False) -> None:
    """Below ``root`` every call finds a file under any spelling of its path, as on exFAT, macOS or Windows: names keep
    the spelling they were made with. A rename that changes only the spelling does nothing and says it worked, as on
    Linux; with ``renames_case`` it is made, as on macOS."""
    listdir, stat, real_rename = os.listdir, os.stat, os.rename
    top = str(root)

    def is_there(path) -> bool:
        try:
            stat(path, follow_symlinks=False)
        except OSError:
            return False
        return True

    def there(path):
        """``path`` with every part that exists spelled as it is on the disk."""
        if not isinstance(path, (str, bytes, os.PathLike)):
            return path  # a file descriptor
        text = os.fsdecode(path)
        if not text.startswith(top + os.sep):
            return path
        real, parts = top, text[len(top) + 1:].split(os.sep)
        for i, part in enumerate(parts):
            if part in ("", "."):
                continue
            try:
                names = listdir(real)
            except OSError:
                names = []
            found = part if part in names else next((n for n in names if _fold(n) == _fold(part)), None)
            if found is None:
                return os.path.join(real, *parts[i:])
            real = os.path.join(real, found)
        return real

    def one(fn):
        return lambda path=".", *args, **kw: fn(there(path), *args, **kw)

    def two(fn):
        return lambda src, dest, *args, **kw: fn(there(src), there(dest), *args, **kw)

    def rename(src, dest, *args, **kw):
        a, b = there(src), there(dest)
        if a == b:
            if renames_case:
                real_rename(a, os.path.join(os.path.dirname(b), os.path.basename(os.fsdecode(dest))))
            return
        real_rename(a, b, *args, **kw)

    real_noreplace = safe_move._renameat2()

    def noreplace(_fd1, src, _fd2, dest, flags):
        a, b = there(src), there(dest)
        if is_there(b):
            ctypes.set_errno(errno.EEXIST)
            return -1
        return real_noreplace(safe_move.AT_FDCWD, os.fsencode(a), safe_move.AT_FDCWD, os.fsencode(b), flags)

    for name in ("stat", "lstat", "open", "unlink", "remove", "mkdir", "rmdir", "scandir", "listdir", "utime", "chmod",
                 "readlink", "access"):
        monkeypatch.setattr(os, name, one(getattr(os, name)))
    monkeypatch.setattr(os, "link", two(os.link))
    monkeypatch.setattr(os, "replace", rename)
    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(builtins, "open", one(builtins.open))
    monkeypatch.setattr(io, "open", one(io.open))
    if real_noreplace is not None:
        monkeypatch.setattr(safe_move, "_renameat2", lambda: noreplace)
