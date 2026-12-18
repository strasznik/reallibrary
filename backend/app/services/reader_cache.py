"""Where comics are extracted for reading, where covers are kept, and which disks could hold those folders.

Two separate choices, same mechanics. The reader cache: the admin picks a disk (a mount point the container
can see); the app creates ``reallibrary-cache`` there and uses it for extracted comics and the reader's page
thumbnails. Everything in it is a working copy: it can be dropped at any time and is rebuilt from the library
files. The thumbnails folder (``reallibrary-thumbs``): covers and page previews, built once from the files —
they are moved with the folder, never dropped: the ``move_thumbs`` job (``jobs._move_thumbs``) carries them
file by file with progress while the old folder keeps serving, switches, sweeps what was written meanwhile and
removes the old copies (``drop_kept``) only when everything was carried. The database stays in the data folder.
"""

import logging
import os
import shutil
from pathlib import Path

from ..config import get_config

log = logging.getLogger(__name__)

FOLDER = "reallibrary-cache"
THUMBS_FOLDER = "reallibrary-thumbs"
LEGACY_FOLDERS = {FOLDER: "realcomics-cache", THUMBS_FOLDER: "realcomics-thumbs"}  # made before the rename


def _folder_on(mount: str, kind: str) -> Path:
    name = FOLDER if kind == "reader" else THUMBS_FOLDER
    legacy = Path(mount) / LEGACY_FOLDERS[name]
    return legacy if legacy.is_dir() and not (Path(mount) / name).is_dir() else Path(mount) / name
WORKING = ("extract", "thumbs")  # reader cache: working copies, dropped when it moves
KEPT = ("covers", "previews", "variants")  # thumbnails folder: built once, moved when it moves
_SKIP_TYPES = {"proc", "sysfs", "tmpfs", "devpts", "cgroup", "cgroup2", "mqueue", "devtmpfs", "securityfs",
               "debugfs", "tracefs", "pstore", "bpf", "autofs", "fusectl", "configfs", "hugetlbfs", "binfmt_misc",
               "nsfs", "overlay", "shm", "ramfs", "efivarfs", "squashfs"}
_SKIP_PREFIXES = ("/proc", "/sys", "/dev", "/etc", "/run", "/usr", "/lib", "/bin", "/sbin", "/var", "/boot", "/tmp")


def _mount_points() -> list[str]:
    try:
        lines = Path("/proc/mounts").read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount, fstype = parts[1].replace("\\040", " "), parts[2]
        if fstype in _SKIP_TYPES or mount == "/" or mount.startswith(_SKIP_PREFIXES):
            continue
        out.append(mount)
    return out


def _usage(path: Path) -> tuple[int, int] | None:
    try:
        u = shutil.disk_usage(path)
        return u.free, u.total
    except OSError:
        return None


def candidates(library_paths: list[str], kind: str = "reader") -> list[dict]:
    """Disks the reader cache (kind "reader") or the thumbnails folder (kind "thumbs") could use: the data
    folder plus every other mounted volume, with free space."""
    cfg = get_config()
    current = cfg.reader_root if kind == "reader" else cfg.thumbs_root
    env_dir = cfg.reader_cache_dir if kind == "reader" else cfg.thumbs_dir
    places: dict[str, Path] = {str(cfg.data_dir): cfg.cache_dir}
    if env_dir:
        places[str(env_dir)] = env_dir
    for mount in _mount_points():
        if os.path.isdir(mount):
            places.setdefault(mount, _folder_on(mount, kind))
    seen_devices: set[int] = set()
    out = []
    from .write_guard import writes_allowed

    for mount, folder in places.items():
        if not writes_allowed(folder):  # never a folder on or inside an in-place library
            continue
        try:
            dev = os.stat(mount).st_dev
        except OSError:
            continue
        usage = _usage(Path(mount))
        if usage is None:
            continue
        holds_library = any(p == mount or p.startswith(mount.rstrip("/") + "/") for p in library_paths)
        out.append({
            "mount": mount,
            "folder": str(folder),
            "free": usage[0],
            "total": usage[1],
            "current": folder == current or (current == cfg.cache_dir and mount == str(cfg.data_dir)),
            "is_data": mount == str(cfg.data_dir),
            "holds_library": holds_library,
            "same_disk_as_listed": dev in seen_devices,
        })
        seen_devices.add(dev)
    return out


def drop_copies(root: Path) -> None:
    """Removes extracted comics and page thumbnails under ``root`` (working copies only; covers and page
    previews are never dropped here)."""
    for name in WORKING:
        folder = root / name
        if folder.is_dir():
            log.info("Reader cache: removing working copies in %s", folder)
            shutil.rmtree(folder, ignore_errors=True)


def drop_kept(old: Path) -> None:
    """Removes the covers and page previews left in the old thumbnails folder. Called only by the
    ``move_thumbs`` job, once every file was carried to the new folder (see ``jobs._move_thumbs``)."""
    for name in KEPT:
        shutil.rmtree(old / name, ignore_errors=True)


def used_bytes(root: Path, names: tuple[str, ...] = WORKING) -> int:
    total = 0
    for name in names:
        for dirpath, _dirs, files in os.walk(root / name):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, f))
                except OSError:
                    pass
    return total


def mark(folder: Path, kind: str = "reader", *, exclusive: bool = False) -> None:
    """Writes the marker that says "this is the reader cache" / "the thumbnails folder" (see config)."""
    from ..config import READER_MARKER, THUMBS_MARKER
    from .write_guard import guard_write

    guard_write(folder, "make a cache folder")
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / (READER_MARKER if kind == "reader" else THUMBS_MARKER)
    with marker.open("x" if exclusive else "w", encoding="utf-8") as out:
        out.write("RealLibrary reader cache: extracted comics, safe to delete.\n" if kind == "reader" else
                  "RealLibrary thumbnails: covers and page previews. Rebuilding them reads every comic file.\n")


def mark_once(db, folder: Path, kind: str = "reader") -> None:
    """Marks a folder the first time it is configured. A folder that was marked before and lost its marker
    is a disk that is gone: it is not marked again (the app falls back until the disk returns)."""
    from .. import settings_store

    key = "_reader_cache_marked" if kind == "reader" else "_thumbs_marked"
    marked = settings_store.get_setting(db, key) or ""
    if marked == str(folder):
        return
    try:
        mark(folder, kind)
    except OSError as exc:
        log.warning("%s folder %s is not writable: %s", "Reader cache" if kind == "reader" else "Thumbnails",
                    folder, exc)
        return
    settings_store.set_setting(db, key, str(folder))
