"""Backup & restore of the database and settings.

A backup is a ZIP with a consistent SQLite snapshot (online backup API),
a readable ``settings.json`` and a manifest. Restoring copies the snapshot
into the live database with the same API, so no files are swapped under
running connections.

Note: backups contain the ComicVine API key and password hashes.
"""

import errno
import json
import logging
import os
import re
import sqlite3
from contextlib import closing
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

from ..config import APP_VERSION, get_config
from ..db import create_schema, get_engine, session_scope
from ..settings_store import all_settings, set_setting

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^(reallibrary|realcomics)-backup-[\w.-]+\.zip$")
DB_MEMBERS = ("reallibrary.db", "realcomics.db")  # the second: backups made under the app's old name
APP_NAMES = ("RealLibrary", "RealComics")
PART_SUFFIX = ".part"
STALE_PART_S = 24 * 3600


NO_ROOM = "Not enough room on the temporary disk to verify the backup"


class NoRoom(Exception):
    """A backup could not be checked for lack of temporary space: it says nothing about the backup itself."""


def _all_backups() -> list[Path]:
    folder = backup_dir()
    return list(folder.glob("reallibrary-backup-*.zip")) + list(folder.glob("realcomics-backup-*.zip"))


def backup_dir() -> Path:
    path = get_config().backup_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


def list_backups() -> list[dict]:
    out = []
    for p in sorted(_all_backups(), reverse=True):
        st = p.stat()
        out.append({"name": p.name, "verified": verified(p, st), "size": st.st_size, "created_at": datetime.fromtimestamp(st.st_mtime).isoformat()})
    return out


def resolve(name: str) -> Path:
    if not NAME_RE.match(name):
        raise ValueError("Invalid backup name")
    path = backup_dir() / name
    if not path.is_file():
        raise FileNotFoundError(name)
    return path


def _receipt(path: Path) -> Path:
    return path.with_suffix(".zip.verified")


def _stamp(st: os.stat_result) -> str:
    return f"{st.st_size}:{st.st_mtime_ns}"


def verified(path: Path, st: os.stat_result) -> bool:
    try:
        return _receipt(path).read_text() == _stamp(st)
    except (OSError, UnicodeError):
        return False


def _remember(path: Path, stamp: str) -> None:
    try:
        _receipt(path).write_text(stamp)
    except OSError:
        pass  # verification succeeded, only the optional badge is missing


def verify_backup(path: Path, *, remember: bool = True) -> None:
    """Rehearse the same SQLite backup API used by restore, isolated from the live engine."""
    stamp = _stamp(path.stat())
    validate(path)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(path) as archive:
                member = next(m for m in DB_MEMBERS if m in archive.namelist())
                if "settings.json" in archive.namelist():
                    if not isinstance(json.loads(archive.read("settings.json")), dict):
                        raise ValueError("Invalid backup settings")
                archive.extract(member, tmp)  # fixed member names, verified CRC
            with closing(sqlite3.connect(Path(tmp) / member)) as src, \
                    closing(sqlite3.connect(Path(tmp) / "trial.db")) as trial:
                src.execute("PRAGMA trusted_schema=OFF")
                src.backup(trial)
                trial.execute("PRAGMA trusted_schema=OFF")
                names = {row[0] for row in trial.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"users", "libraries", "settings", "comics"} <= names or \
                        trial.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Backup verification failed")
    except (sqlite3.DatabaseError, zipfile.BadZipFile) as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise NoRoom(NO_ROOM) from exc
        raise ValueError("Backup verification failed") from exc
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise NoRoom(NO_ROOM) from exc
        raise
    if stamp != _stamp(path.stat()):
        raise ValueError("Backup changed during verification")
    if remember:
        _remember(path, stamp)


def delete_backup(path: Path) -> None:
    path.unlink()
    _receipt(path).unlink(missing_ok=True)


def create_backup(label: str = "") -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    suffix = f"-{label}" if label else ""
    target = backup_dir() / f"reallibrary-backup-{stamp}{suffix}.zip"
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "reallibrary.db"
        dest = sqlite3.connect(snap)
        raw = get_engine().raw_connection()
        try:
            raw.driver_connection.backup(dest)
        finally:
            raw.close()
            dest.close()
        with session_scope() as db:
            settings = all_settings(db)
        manifest = {"app": "RealLibrary", "version": APP_VERSION, "created_at": datetime.now().isoformat()}
        # Written as "<name>.part" and renamed when complete: a crash or a full disk never leaves a
        # half-written ZIP that looks like a backup (the list, prune and restore see only "*.zip").
        part = target.with_name(target.name + PART_SUFFIX)
        try:
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.write(snap, "reallibrary.db")
                zf.writestr("settings.json", json.dumps(settings, ensure_ascii=False, indent=2))
                zf.writestr("manifest.json", json.dumps(manifest, indent=2))
            with open(part, "rb") as fh:
                os.fsync(fh.fileno())
            snap.unlink()  # release the snapshot before the isolated restore
            try:
                verify_backup(part, remember=False)
                checked = True
            except NoRoom as exc:  # an unchecked backup is better than none; the list shows it as not verified
                checked = False
                log.warning("%s kept without verification: %s", target.name, exc)
            os.replace(part, target)
            if checked:
                _remember(target, _stamp(target.stat()))
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    with session_scope() as db:
        set_setting(db, "last_backup_at", datetime.now().isoformat())
    return target


def prune(keep: int) -> None:
    backups = sorted(_all_backups(), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[max(1, keep):]:
        delete_backup(old)
    # A ".part" is a backup being written (never counted, never kept); one older than a day was left by a crash.
    cutoff = time.time() - STALE_PART_S
    for part in backup_dir().glob(f"*-backup-*.zip{PART_SUFFIX}"):
        try:
            if part.stat().st_mtime < cutoff:
                part.unlink(missing_ok=True)
        except OSError:
            pass


def validate(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            if not any(m in names for m in DB_MEMBERS) or "manifest.json" not in names:
                raise ValueError("Not a RealLibrary backup (reallibrary.db/manifest.json missing).")
            manifest = json.loads(zf.read("manifest.json"))
            if manifest.get("app") not in APP_NAMES:
                raise ValueError("Not a RealLibrary backup.")
    except zipfile.BadZipFile as exc:
        raise ValueError("Corrupt backup file.") from exc


def restore_backup(path: Path) -> None:
    verify_backup(path)
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(path) as zf:
            member = next(m for m in DB_MEMBERS if m in zf.namelist())
            zf.extract(member, tmp)
        src = sqlite3.connect(Path(tmp) / member)
        try:
            if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("The database inside the backup is corrupt.")
            engine = get_engine()
            raw = engine.raw_connection()
            try:
                src.backup(raw.driver_connection)
            finally:
                raw.close()
            engine.dispose()
        finally:
            src.close()
    create_schema()  # backups from older versions get new tables
    from . import dump_cache, home_cache, item_search

    dump_cache.invalidate("backup restored")  # the database was replaced under the session events
    home_cache.invalidate("backup restored")
    item_search.forget()
    from . import write_guard

    write_guard.invalidate()  # the restored libraries' modes decide where the app may write
    # the restored install's own language (names on disk, book tags; "pl" for a backup of an install from before it)
    # and its overlays of the shipped name lists, without a restart
    from .. import install_language, setup_state
    from ..db import session_scope
    from . import data_lists

    with session_scope() as db:
        install_language.resolve(db, setup_state.pending())
    data_lists.invalidate()
    from . import left_behind

    with session_scope() as db:  # what was kept for items the backup does not know yet
        left_behind.settle_up(db)
