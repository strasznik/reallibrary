"""Moving the user's files without ever overwriting one.

Every move of a comic file (Dump accept, trash, restore, library change, folder tidy-up, publisher merge, a
replace) goes through ``move_file``. Picking a free name first and renaming later is not enough: between the
check and the rename another move (a trash restore, an accept on the other lane) can take the name, and a plain
``rename`` silently replaces the file that just arrived there. Here the name is claimed by
the move itself:

* same file system: ``renameat2(RENAME_NOREPLACE)`` (atomic, fails when the name exists); where the file system
  does not support it, a hard link to the new name plus unlinking the old one (``link`` fails when the name
  exists); where neither works, the name is reserved with ``O_EXCL`` and the file renamed over its own empty
  placeholder;
* another file system: a copy into a hidden temp file in the target folder, flushed to disk, then put at the
  final name the same way; the source goes only once the copy is in place and only while it is still the file that
  was copied (``unchanged``, also asked by a library move): a file somebody wrote to meanwhile stays, its copy goes.
  A disk that refuses the date or the permissions (``keep_stat``) gets the file all the same;
* a symlink: a link at the new place that leads to the same file (``_move_link``), never the file itself.

A taken name moves on to "<stem> (n)<ext>" (``unique=True``) or raises FileExistsError (``unique=False``). A name is
not taken by the file itself: on a disk that ignores upper and lower case (or the Unicode form of a name) "Dc" and "DC"
are one entry (``same_entry``), and a move to another spelling gives the file its new spelling (``respell``).
``move_back`` undoes a move only when the file at the new place is still the one that was moved (``Stamp``),
and never over a file that took the old place meanwhile.
"""

from __future__ import annotations

import ctypes
import errno
import logging
import os
import shutil
import stat as stat_mod
import uuid
from collections import deque
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

AT_FDCWD = -100
RENAME_NOREPLACE = 1
_UNSUPPORTED = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM}
_renameat2_fn = None
_renameat2_looked = False


def _renameat2():
    global _renameat2_fn, _renameat2_looked
    if not _renameat2_looked:
        _renameat2_looked = True
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            fn = libc.renameat2
            fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            fn.restype = ctypes.c_int
            _renameat2_fn = fn
        except (OSError, AttributeError):  # not glibc / not Linux: the link fallback does the job
            _renameat2_fn = None
    return _renameat2_fn


def rename_noreplace(src: str | Path, dest: str | Path, placeholder: bytes = b"", on_reserve=None) -> None:
    """Renames src to dest on one file system, never replacing dest: FileExistsError when dest exists, OSError
    with errno EXDEV when the two are on different file systems. ``placeholder``: what the reserved name holds on a
    file system without RENAME_NOREPLACE and hard links until the rename replaces it (a caller that must recognise
    its own placeholder after a crash puts something provably its own there; empty by default). ``on_reserve``:
    called with the placeholder's ``fstat`` right after it was created, before anything is written into it (a caller
    records its identity there; an error in it removes the placeholder again and is raised)."""
    from .write_guard import guard_write

    guard_write(src, "rename a file")  # an in-place library: nothing is renamed or moved in, out or inside it
    guard_write(dest, "rename a file")
    src_b, dest_b = os.fsencode(str(src)), os.fsencode(str(dest))
    fn = _renameat2()
    if fn is not None:
        if fn(AT_FDCWD, src_b, AT_FDCWD, dest_b, RENAME_NOREPLACE) == 0:
            return
        err = ctypes.get_errno()
        if err not in _UNSUPPORTED:
            raise OSError(err, os.strerror(err), str(src), None, str(dest))
    try:
        os.link(src_b, dest_b)  # FileExistsError when the name is taken
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED and exc.errno != errno.EMLINK:
            raise
    else:
        try:
            os.unlink(src_b)
        except OSError:
            os.unlink(dest_b)  # our own second link: the file stays where it was
            raise
        return
    # no RENAME_NOREPLACE and no hard links (some network shares): reserve the name, then rename over our own
    # empty placeholder
    fd = os.open(dest_b, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)  # FileExistsError when taken
    try:
        if on_reserve is not None:
            on_reserve(os.fstat(fd))
        view = memoryview(placeholder)
        while view:
            view = view[os.write(fd, view):]
    except Exception:
        os.close(fd)
        os.unlink(dest_b)  # our own half-written placeholder (the name was free a moment ago)
        raise
    os.close(fd)
    try:
        os.rename(src_b, dest_b)
    except OSError:
        try:
            with open(dest_b, "rb") as fh:
                still_ours = fh.read(len(placeholder) + 1) == placeholder
            if still_ours:
                os.unlink(dest_b)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class Stamp:
    """Which file was moved: inode (same file system) or size + mtime (a copy to another disk keeps those)."""

    dev: int
    ino: int
    size: int
    mtime_ns: int


def stamp(path: str | Path) -> Stamp | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return Stamp(st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def same_file(path: str | Path, before: Stamp | None) -> bool:
    if before is None:
        return False
    now = stamp(path)
    if now is None:
        return False
    if (now.dev, now.ino) == (before.dev, before.ino):
        # A file system may give a deleted file's inode to the next new file at once, so the same inode with
        # another size or time is another file (or one changed meanwhile): never treat it as ours.
        return now.size == before.size and now.mtime_ns == before.mtime_ns
    return now.size == before.size and (_same_date(now.mtime_ns, before.mtime_ns) or any(
        (size, source) == (now.size, before.mtime_ns) and _same_date(now.mtime_ns, got)
        for size, got, source in tuple(_undated)))


# The copies whose disk did not take the date of their source (size, the date the copy got, the source's): the file moved
# is still known by them when its move has to be undone.
_undated: deque[tuple[int, int, int]] = deque(maxlen=5000)


def _same_date(a: int, b: int) -> bool:
    return abs(a - b) < 2_000_000_000  # FAT keeps even seconds only


def keep_stat(src: str | Path, copy: str | Path) -> None:
    """The copy gets the date, permissions and extended attributes of ``src``, as far as its disk takes them: a share
    mounted for another user lets the app write a file and refuses its date and permissions. Never fails for that; the
    database keeps the date a file came in with (``Comic.original_mtime``)."""
    before = os.stat(src)
    try:
        shutil.copystat(src, copy)
    except OSError as exc:  # it stops at the first refusal: the others one by one
        log.debug("Date or permissions of %s not kept on this disk: %s", copy, exc)
        for keep in (lambda: os.utime(copy, ns=(before.st_atime_ns, before.st_mtime_ns)),
                     lambda: os.chmod(copy, stat_mod.S_IMODE(before.st_mode))):
            with suppress(OSError):
                keep()
    now = os.stat(copy)
    if not _same_date(now.st_mtime_ns, before.st_mtime_ns):
        _undated.append((now.st_size, now.st_mtime_ns, before.st_mtime_ns))


CHANGED = "The file changed while it was being moved, try again"


class SourceChanged(OSError):
    """The file was written to, or another one took its place, while it was copied to another disk: it stays where it
    is with what it holds now, the copy is gone."""

    def __init__(self) -> None:
        super().__init__(CHANGED)


def unchanged(before: os.stat_result, now: os.stat_result) -> bool:
    """What is there now holds the bytes read under ``before``: size, date and status change time are what they were.
    The last one gives away a program that sets the date back after writing and a file that took the name (the inode
    number would not do: some network file systems hand out a new one at every look)."""
    return (now.st_size, now.st_mtime_ns, now.st_ctime_ns) == (before.st_size, before.st_mtime_ns, before.st_ctime_ns)


NAME_MAX_BYTES = 255  # file-name limit of the usual filesystems (ext4, btrfs), in bytes, not characters
SIDECAR_ROOM = len(".comicvine.json")  # a comic's sidecar is its name plus this: it must fit too
SUFFIX_ROOM = len(" (999)")  # the longest " (n)" a taken name gets


def fit_name(stem: str, ext: str, extra: str = "", limit: int = NAME_MAX_BYTES) -> str:
    """stem + extra + ext, the stem shortened (by whole characters) so the name fits ``limit`` UTF-8 bytes: a long
    Polish or Japanese name that is fine on the phone must not fail on a server's file system."""
    room = limit - len((extra + ext).encode("utf-8"))
    while len(stem.encode("utf-8")) > room and stem:
        stem = stem[:-1]
    return (stem.rstrip(" .") or "_") + extra + ext


def file_name_limit() -> int:
    """The bytes a comic's file name may take: its sidecar's name adds SIDECAR_ROOM."""
    return NAME_MAX_BYTES - SIDECAR_ROOM


def candidates(dest: Path, db=None, *, unique: bool = True) -> Iterator[Path]:
    """dest, then "<stem> (n)<ext>" (double extensions stay whole), skipping names the database already gives a
    comic or a trash item, and names whose sidecar is there (it would belong to another file). With ``unique``,
    a name too long for the file system (with its sidecar) is shortened, and so is the stem that gets " (n)"."""
    from .organizer import _path_taken
    from .sidecar import sidecar_path

    def free(path: Path) -> bool:
        return not _path_taken(path, db) and not sidecar_path(path).exists()

    if not unique:
        yield dest
        return
    from .books import file_ext

    ext = dest.name[len(dest.name) - len(file_ext(dest.name)):] if file_ext(dest.name) else ""
    stem = dest.name[:len(dest.name) - len(ext)]
    if len(dest.name.encode("utf-8")) > file_name_limit():
        dest = dest.with_name(fit_name(stem, ext, limit=file_name_limit()))
    if free(dest):
        yield dest
    for i in range(2, 1000):
        candidate = dest.with_name(fit_name(stem, ext, f" ({i})", limit=file_name_limit()))
        if free(candidate):
            yield candidate


def same_entry(a: str | Path, b: str | Path) -> bool:
    """``a`` and ``b`` are one entry on the disk: the same path, or two spellings of it where the disk ignores upper and
    lower case or the Unicode form of a name (exFAT, macOS, Windows, many shares), be it the name itself or a folder on
    the way. The disk answers, not the text. A hard link is another entry of the same file, so is a symlink to it."""
    a, b = Path(a), Path(b)
    if a == b:
        return True
    try:
        one, two = os.lstat(a), os.lstat(b)
        if not one.st_ino or (one.st_dev, one.st_ino, one.st_size, one.st_mtime_ns) != \
                (two.st_dev, two.st_ino, two.st_size, two.st_mtime_ns):
            return False
        if one.st_nlink < 2 or stat_mod.S_ISDIR(one.st_mode):
            return True
        # a file with several links: two of them, unless the folder lists one name only
        return same_entry(a.parent, b.parent) and (a.name == b.name or not {a.name, b.name} <= set(os.listdir(a.parent)))
    except OSError:
        return False


def ignores_case(path: str | Path) -> bool:
    """The disk finds this file (or folder) under its name in the other case too."""
    path = Path(path)
    other = path.name.swapcase()
    return other != path.name and same_entry(path, path.with_name(other))


RESPELL_TEMP = ".rc-name-"  # the hidden name in between: the user's only copy, never cleaned up (disk_cleanup)
RESPELL = "respell"  # the kind of the journals of an interrupted ``respell`` (audiobooks.recover_moves)


def respell(src: Path, dest: Path) -> None:
    """One entry (``same_entry``; a file or a folder) gets its own name in the spelling of ``dest``; the folders above it
    keep theirs. Linux takes such a rename for nothing to do, so the folder is looked at and, when the name is still
    the old one, the entry goes through a hidden name; a journal puts it back at the next start or scan should the app
    be killed in between."""
    if src.name == dest.name:
        return
    dest = src.with_name(dest.name)
    os.rename(src, dest)
    if dest.name in os.listdir(dest.parent):
        return
    from .audiobooks import Move, _put

    hidden = dest.with_name(f"{RESPELL_TEMP}{uuid.uuid4().hex[:12]}")
    step = Move(dest, [(src, hidden)], kind=RESPELL)
    step.write_journal(None)
    step.run()
    try:
        _put(hidden, dest)
    except BaseException:
        step.undo()
        raise
    step.finish()


def _fsync_dir(folder: Path) -> None:
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _copy_to_temp(src: Path, folder: Path) -> tuple[Path, os.stat_result]:
    """A complete copy of ``src`` under a hidden name in ``folder``, and what ``src`` was when it was read."""
    temp = folder / f".rc-move-{uuid.uuid4().hex[:12]}{''.join(src.suffixes[-1:])}"
    try:
        with open(src, "rb") as fin, open(temp, "xb") as fout:
            before = os.fstat(fin.fileno())
            shutil.copyfileobj(fin, fout, 1024 * 1024)
            fout.flush()
            os.fsync(fout.fileno())
            if fout.tell() != before.st_size or not unchanged(before, os.fstat(fin.fileno())):
                raise SourceChanged()
        keep_stat(src, temp)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return temp, before


def _drop_source(src: Path, before: os.stat_result, copy: Path) -> None:
    """The copy is in place: the source goes, when it is still what was copied. Otherwise it stays and our own copy
    goes. A source that vanished meanwhile leaves the copy: it is the only one now."""
    try:
        if not unchanged(before, os.stat(src)):
            raise SourceChanged()
        os.unlink(src)
    except FileNotFoundError:
        log.warning("%s was gone before its copy could replace it; the copy stays: %s", src, copy)
    except OSError:
        os.unlink(copy)
        raise


def _link_text(src: Path, dest: Path, along: tuple[Path, Path] | None) -> str:
    """What the link ``src`` has to say at ``dest`` to lead to the same file."""
    text = os.readlink(src)
    if os.path.isabs(text):
        return text
    head, name = os.path.split(text)
    at = Path(os.path.realpath(src.parent / head), name) if name not in ("", ".", "..") \
        else Path(os.path.realpath(src.parent / text))
    if along is not None and Path(os.path.realpath(along[0])) in at.parents:
        return text  # the file it leads to moves with it
    return os.path.relpath(at, os.path.realpath(dest.parent))


def _move_link(src: Path, dest: Path, db, unique: bool, along: tuple[Path, Path] | None) -> Path:
    """A symlink moves as a link: a new one at ``dest``, then the old one goes. The file it leads to is never touched
    (nor copied to another disk); a disk that cannot hold links refuses (OSError), the link stays."""
    text = _link_text(src, dest, along)
    for candidate in candidates(dest, db, unique=unique):
        try:
            os.symlink(text, candidate)
        except FileExistsError:
            if not unique:
                raise
            continue
        try:
            os.unlink(src)
        except OSError:
            os.unlink(candidate)
            raise
        return candidate
    raise OSError(f"Cannot find a free file name for {dest}")


def move_file(src: str | Path, dest: str | Path, *, db=None, unique: bool = True,
              along: tuple[Path, Path] | None = None) -> Path:
    """Moves src to dest (creating its folder) without replacing any file; returns where the file went.
    unique: a taken name moves on to "<stem> (n)<ext>"; else FileExistsError. db: names the database gives
    another comic or trash item count as taken too. SourceChanged when the file was written to while it was copied to
    another disk. A symlink still leads to the same file afterwards; ``along``: the folder (from, to) that moves with it,
    file by file, so a link inside it goes on leading inside it."""
    from .write_guard import guard_write

    src, dest = Path(src), Path(dest)
    guard_write(src, "move a file")  # an in-place library: nothing moves in, out or inside it (raises before any write)
    guard_write(dest, "move a file")
    if os.path.lexists(src) and same_entry(src, dest):  # there already, at most spelled otherwise: no " (n)" for that
        from .organizer import path_in_database

        if db is not None and dest != src and path_in_database(dest, db):
            raise FileExistsError(errno.EEXIST, "Another entry in the library has this path", str(dest))
        respell(src, dest)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        return _move_link(src, dest, db, unique, along)
    temp: Path | None = None
    before: os.stat_result | None = None  # what the source was when it was copied
    source = src
    try:
        for candidate in candidates(dest, db, unique=unique):
            try:
                rename_noreplace(source, candidate)
            except FileExistsError:
                if not unique:
                    raise
                continue
            except OSError as exc:
                if exc.errno != errno.EXDEV or temp is not None:
                    raise
                temp, before = _copy_to_temp(src, candidate.parent)  # another disk: copy next to the target first
                source = temp
                try:
                    rename_noreplace(source, candidate)
                except FileExistsError:
                    if not unique:
                        raise
                    continue
            if temp is not None:
                temp = None  # the copy is the file at candidate now
                _fsync_dir(candidate.parent)
                _drop_source(src, before, candidate)
            return candidate
        raise OSError(f"Cannot find a free file name for {dest}")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def move_companion(old_comic_path: str | Path, new_comic_path: str | Path) -> bool:
    """Moves a story arc's .txt list (services/story_arc.py) next to its archive's new place, under the archive's
    new name ("X Story Arc (2).cbr" -> "X Story Arc (2).txt"), never over another file. Best effort, logged."""
    from .story_arc import companion_for, companion_txt

    src = companion_txt(old_comic_path)
    if src is None:
        return True
    dst = companion_for(new_comic_path, src)
    if dst == src:
        return True
    try:
        move_file(src, dst, unique=False)
        return True
    except OSError as exc:
        log.warning("Story arc list %s not moved to %s: %s", src, dst, exc)
        return False


def move_sidecar(old_comic_path: str | Path, new_comic_path: str | Path, *, companion: bool = True) -> bool:
    """Moves a comic's sidecar next to its file, never over another file, and a story arc's .txt list with it
    (``companion``). Best effort: a sidecar that cannot follow stays where it is (logged); the database holds the
    same data and the next write makes a new one."""
    from .sidecar import sidecar_path

    if companion:
        move_companion(old_comic_path, new_comic_path)
    src = sidecar_path(old_comic_path)
    from .write_guard import writes_allowed

    if not (writes_allowed(src) and writes_allowed(sidecar_path(new_comic_path))):
        return True  # an in-place library has no sidecar of the app's (and a user's own one stays where it is)
    if not src.exists():
        return True
    dst = sidecar_path(new_comic_path)
    try:
        move_file(src, dst, unique=False)
        return True
    except OSError as exc:
        log.warning("Sidecar %s not moved to %s: %s", src, dst, exc)
        return False


def move_back(original: str | Path, moved_to: str | Path, before: Stamp | None, *, sidecar: bool = True,
              companion: bool | None = None) -> bool:
    """Undoes a move whose database write failed: the file at ``moved_to`` goes back to ``original`` only when it
    is still the file that was moved (``before``, taken from the source before the move), and never over a file
    that took ``original`` meanwhile. Returns whether it went back; otherwise the reason is logged and the file
    stays at ``moved_to`` (nothing is lost, the database may point elsewhere)."""
    original, moved_to = Path(original), Path(moved_to)
    if not same_file(moved_to, before):
        log.error("Not moving %s back to %s: it is not the file that was moved there", moved_to, original)
        return False
    try:
        move_file(moved_to, original, unique=False)
    except OSError as exc:
        log.error("Cannot move %s back to %s: %s (the file stays at %s)", moved_to, original, exc, moved_to)
        return False
    if sidecar:
        move_sidecar(moved_to, original, companion=companion is not False)
    elif companion:
        move_companion(moved_to, original)
    return True


def commit_or_move_back(db, moves: list[tuple[Path, Path, Stamp | None]]) -> None:
    """Commits; when the commit fails, rolls back and moves every file of ``moves`` ((original, moved_to, stamp),
    newest last) back where the database still says it is, verified, then re-raises."""
    try:
        db.commit()
    except BaseException:
        db.rollback()
        for original, moved_to, before in reversed(moves):
            move_back(original, moved_to, before)
        raise
