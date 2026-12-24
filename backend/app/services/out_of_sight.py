"""What a scan of the media with rows of their own (audiobooks, video courses, podcasts, articles, saved videos) could
not look at: a folder without permission, a share with an I/O error. What is there is unknown, not gone (comics: ``scanner._shielded``), so a
row with a file there stays exactly as it is until a scan can look again: not missing, and not read without the part
nobody saw (an audiobook without its first disc would lose the listeners' places on it for good)."""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Collection, Iterable
from pathlib import Path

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


def record_folders(root: Path, record: str, unlisted: set[str], *, leave: Collection[str] = ()) -> list[Path]:
    """The folders of a library whose items carry a record of their own: ``<year>/<item>/`` (and, moved by hand,
    ``<item>/`` at the top) holding the file ``record``. ``leave``: names at the top (lower case) that hold none."""
    from .scanner import SKIP_DIRS

    def listing(folder: Path) -> list[Path]:
        out = []
        try:
            for e in os.scandir(folder):
                try:
                    if e.is_dir(follow_symlinks=False) and not e.name.startswith(".") and e.name not in SKIP_DIRS:
                        out.append(Path(e.path))
                except OSError as exc:
                    note(exc, e.path, unlisted)
        except OSError as exc:
            note(exc, str(folder), unlisted)
        return out

    def is_item(folder: Path) -> bool:
        try:
            return stat.S_ISREG(os.stat(folder / record).st_mode)
        except OSError as exc:
            note(exc, str(folder), unlisted)
            return False

    out: list[Path] = []
    for top in listing(root):
        if top.name.lower() in leave:
            continue
        out += [top] if is_item(top) else [sub for sub in listing(top) if is_item(sub)]
    return sorted(out)


def really_gone(folder: Path, library_root: Path) -> bool:
    """An item's folder is not there while its library is (a library folder without anything in it is a disk that is
    not mounted): only then may its row be deleted for good."""
    try:
        os.stat(folder)
    except OSError as exc:
        if exc.errno not in GONE:
            return False
    else:
        return False
    try:
        with os.scandir(library_root) as it:
            return next(it, None) is not None
    except OSError:
        return False


def beside(path: str, unseen: Iterable[str]) -> bool:
    """``path`` lies around or inside a row out of sight (``unseen``: their paths): what a scan finds there may be that
    row's visible part, so nothing new is made of it now."""
    return any(p.startswith(path + "/") or path.startswith(p + "/") for p in unseen)
