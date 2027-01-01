"""Small folder helpers shared by everything that moves library files (trash, another library, merges,
reorganizing): a folder left empty by a move goes, so the library tree shows no ghosts of old series."""

from pathlib import Path

# a folder holding only these is empty for us: macOS leaves them on SMB shares
JUNK = {".DS_Store", "Thumbs.db", "desktop.ini"}
APPLEDOUBLE_MAGIC = b"\x00\x05\x16\x07"  # AppleDouble header (macOS "._name" resource forks on SMB shares)
APPLEDOUBLE_MAX = 1024 * 1024  # real ones hold a resource fork and extended attributes: a few KB


def is_appledouble(path: Path) -> bool:
    """A real AppleDouble file: named "._*", small, and starting with the AppleDouble magic number. Anything else
    with such a name (a user's "._Comic.cbz") is a file like any other and is never removed as junk."""
    path = Path(path)
    if not path.name.startswith("._"):
        return False
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size >= APPLEDOUBLE_MAX:
            return False
        with open(path, "rb") as fh:
            return fh.read(4) == APPLEDOUBLE_MAGIC
    except OSError:
        return False


def is_junk_file(path: Path) -> bool:
    """macOS / Windows junk that may go: the names in JUNK and real AppleDouble files (``is_appledouble``)."""
    path = Path(path)
    return path.name in JUNK or is_appledouble(path)


def prune_empty(folder: Path, root: Path) -> None:
    """Removes ``folder`` and its parents while they are empty (or hold only macOS/Windows junk), up to and not
    including ``root`` (the library folder)."""
    folder, root = Path(folder), Path(root)
    while folder != root and root in folder.parents:
        if not remove_if_empty(folder):
            return
        folder = folder.parent


def remove_if_empty(folder: Path) -> bool:
    """Removes ``folder`` when it holds nothing but junk; True when it is gone. The one safe way to remove a folder
    judged empty: the folder is listed ONCE, only the entries of that listing judged junk
    by name are unlinked, then ``rmdir`` - which fails when anything else arrived meanwhile (a file being copied in
    at that instant), so such a file is never deleted. Never a second listing, never rmtree."""
    folder = Path(folder)
    from .write_guard import covers, note_blocked

    if covers(folder):  # an in-place library: no folder (and no junk file) is ever removed under it
        note_blocked(folder, "remove an empty folder")
        return False
    try:
        entries = list(folder.iterdir())
        if any(not is_junk_file(e) for e in entries):
            return False
        for e in entries:
            if e.is_file() and not e.is_symlink():
                e.unlink(missing_ok=True)
        folder.rmdir()
    except OSError:
        return False
    return True


def remove_empty_tree(folder: Path) -> bool:
    """Removes a branch of folders that hold only junk, bottom-up, each folder through ``remove_if_empty`` (the
    disk cleanup's empty folders; it used rmtree on a branch judged empty before). True when it is gone; a file
    that appeared anywhere in it keeps its folder and the folders above it."""
    folder = Path(folder)
    from .write_guard import covers

    if covers(folder):  # an in-place library (or a folder holding one): nothing is removed
        return False
    if folder.name.startswith("."):  # another program's marker, however empty
        return False
    try:
        if folder.is_symlink() or not folder.is_dir():
            return False
        subdirs = [e for e in folder.iterdir() if e.is_dir() and not e.is_symlink()]
    except OSError:
        return False
    if not all([remove_empty_tree(sub) for sub in subdirs]):
        return False
    return remove_if_empty(folder)
