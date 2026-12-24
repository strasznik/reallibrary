"""What a scan of the media with rows of their own (audiobooks, video courses, podcasts) could not look at: a folder
without permission, a share with an I/O error. What is there is unknown, not gone (comics: ``scanner._shielded``), so a
row with a file there stays exactly as it is until a scan can look again: not missing, and not read without the part
nobody saw (an audiobook without its first disc would lose the listeners' places on it for good)."""

from __future__ import annotations

import errno
from collections.abc import Iterable

GONE = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)  # gone since the listing, a link to itself: seen, and not there


def note(exc: OSError, path: str, unlisted: set[str] | None) -> None:
    """``path`` could not be looked at: into ``unlisted``, unless it is simply not there."""
    if unlisted is not None and exc.errno not in GONE:
        unlisted.add(path)


def hides(unlisted: set[str], path: str, files: Iterable[str]) -> bool:
    """The row's ``path`` or one of its ``files`` (paths below it; asked for only when it matters) is out of sight."""
    from .scanner import _shielded

    if _shielded(path, unlisted):
        return True
    folder = path + "/"
    return any(p.startswith(folder) for p in unlisted) and any(_shielded(folder + f, unlisted) for f in files)


def beside(path: str, unseen: Iterable[str]) -> bool:
    """``path`` lies around or inside a row out of sight (``unseen``: their paths): what a scan finds there may be that
    row's visible part, so nothing new is made of it now."""
    return any(p.startswith(path + "/") or path.startswith(p + "/") for p in unseen)
