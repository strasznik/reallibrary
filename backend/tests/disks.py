"""Disks a test machine does not have: a second one, one of another user. Made-up names only."""

import errno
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
