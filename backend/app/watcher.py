"""Filesystem watching (toggle in the admin panel).

Uses inotify via ``watchfiles``: the kernel tells us what changed, so idle
disks are never touched. Changes are batched until the folder has been quiet
for ``watch_debounce_seconds`` and then processed in one pass. Network shares
(SMB/NFS) do not deliver inotify events — enable "force polling" there.

A watch holds on to the folder it was made for: a disk mounted later, or connected again, is another
folder at the same path and says nothing. So the library folders themselves (one ``stat`` each, which
the kernel answers from memory for a watched or mounted folder) are compared once a minute; when one of
them is another one, the watch is made anew and that library is scanned.
"""

import logging
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from . import maintenance_mode, settings_store
from .db import session_scope
from .models import Library

log = logging.getLogger(__name__)

_restart = threading.Event()
_status = {"state": "stopped", "mode": None, "error": None, "paths": []}
# The watched libraries (plain snapshots, no DB session): the filter runs in the watcher thread for every event
_libraries: list[SimpleNamespace] = []


def status() -> dict:
    return dict(_status)


def restart() -> None:
    """Call after changing watch settings or libraries."""
    _restart.set()


# Files that are never comics and never folders — everything else may be a folder
# ("Spider-Man Vol. 1" has a "suffix" too), and folders moved in or out matter.
_NOISE_SUFFIXES = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp", ".txt", ".nfo", ".xml", ".json", ".html",
    ".url", ".db", ".ini", ".log", ".md", ".sfv", ".srr", ".par2", ".torrent", ".mp4", ".mkv", ".mp3",
    ".avi", ".flv", ".mpg", ".mpeg", ".vob", ".wmv", ".ts", ".m2ts", ".mts", ".3gp",  # video lessons
}


# 0.70: paths the app moved itself (a Dump accept while "After a Dump accept: run follow-up jobs" is off): their
# events do not queue a scan_paths job; path -> monotonic expiry
EXPECT_TTL = 600.0
_expected: dict[str, float] = {}
_expected_lock = threading.Lock()


def expect(paths, ttl: float = EXPECT_TTL) -> None:
    """The app is moving these files (old and new place): the changes they cause, and the folders the move made or
    emptied above them, are not handed to ``scan_paths`` for ``ttl`` seconds (the database knows them already)."""
    until = time.monotonic() + ttl
    with _expected_lock:
        for p in paths:
            if p:
                _expected[str(p)] = until


def drop_expected(batch: list[str], now: float | None = None) -> list[str]:
    """``batch`` without the paths ``expect`` named and the folders above them (a folder the move created, or the
    Dump folder it emptied); another file in such a folder still counts."""
    now = time.monotonic() if now is None else now
    with _expected_lock:
        for p, until in list(_expected.items()):
            if until < now:
                del _expected[p]
        if not _expected:
            return batch
        known = list(_expected)
    out = []
    for p in batch:
        prefix = p.rstrip("/") + "/"
        if p in _expected or any(k.startswith(prefix) for k in known):
            continue
        out.append(p)
    return out


def _interesting(change, path: str, libraries: list | None = None) -> bool:
    """watchfiles filter: whatever the library the path is in could hold (a Books library takes pictures, audio
    and documents), plus anything that may be a folder. Paths outside every library: comic files and folders."""
    from .services.scanner import is_comic_file, is_library_file, library_for_path, passed_by
    from .services.sidecar import is_sidecar

    p = Path(path)
    libs = _libraries if libraries is None else libraries
    library = library_for_path(libs, p) if libs else None
    # hidden files and folders inside the library; where the library itself stands is the user's choice
    above = len(Path(library.path).parts) if library is not None else 1
    if any(part.startswith(".") for part in p.parts[above:]):
        return False
    if is_sidecar(p) or p.name.endswith((".part", ".tmp", ".crdownload")):
        return False
    if passed_by(library, p):
        return False
    if library is not None:
        if is_library_file(library, p):
            return True
        from .services.audiobooks import watched_file

        if watched_file(library, p):  # a track, cover or playlist of an audiobook
            return True
        from .services import videos

        if videos.watched_file(library, p):  # any file of a video course (lessons, attachments)
            return True
        from .services import podcasts

        if podcasts.watched_file(library, p):  # an episode or a picture of a podcast
            return True
        from .services import articles

        if articles.watched_file(library, p):  # a file dropped into the Articles inbox, an article's own files
            return True
        from .services import watch_later

        if watch_later.watched_file(library, p):  # a Watch later video's record or folder
            return True
    elif is_comic_file(p):
        return True
    # Cannot stat here (the path may be gone already): treat anything that is not an
    # obvious non-comic file as a possible folder; scan_paths checks what it really is.
    return p.suffix.lower() not in _NOISE_SUFFIXES


def _snapshot(lib: Library) -> SimpleNamespace:
    return SimpleNamespace(id=lib.id, name=lib.name, path=lib.path, kind=lib.kind, is_dump=lib.is_dump,
                           mode=lib.mode, in_place=lib.in_place)


LOOK_EVERY = 60.0  # seconds between two looks at the library folders
Place = tuple[int, str]  # (library id, path): another path is another folder, scanned by who changed it


def _identity(path: str) -> tuple[int, int] | None:
    """Which folder is at ``path`` now; None when there is none (or its disk does not answer)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _changed(places: dict[Place, tuple[int, int] | None]) -> list[Place]:
    """The libraries whose folder is another one than before: gone, there again, or another disk at its path."""
    return [place for place, was in places.items() if _identity(place[1]) != was]


class _Batcher:
    """Groups changes into one batch per quiet period: a batch is released once no change has
    arrived for ``quiet_s`` seconds (copies finish, many changes become one disk pass).

    The quiet period is kept here, in Python, on purpose: when it was handed to watchfiles as
    ``step``, a restart of the watcher (settings or library change) threw away every change
    collected so far, and the stop signal was only noticed after a full period."""

    def __init__(self, quiet_s: float):
        self.quiet_s = quiet_s
        self.pending: set[str] = set()
        self.last_change: float | None = None
        self.failing = False  # the last hand-over failed (logged once until one succeeds)

    def feed(self, changes, now: float) -> list[str] | None:
        if changes:
            self.pending.update(p for _change, p in changes)
            self.last_change = now
        if self.pending and self.last_change is not None and now - self.last_change >= self.quiet_s:
            batch = sorted(self.pending)
            self.pending.clear()
            self.last_change = None
            return batch
        return None

    def give_back(self, batch: list[str], now: float) -> None:
        """0.40: a batch that could not be queued goes back, due again at the next tick (new changes meanwhile
        wait for their own quiet period, as before)."""
        self.pending.update(batch)
        if self.last_change is None:
            self.last_change = now - self.quiet_s


def _hand_over(batcher: _Batcher, batch: list[str], now: float, enqueue) -> bool:
    """Queues a batch as one scan_paths job. 0.40: a failure (the database locked past its busy timeout) puts the
    paths back into the batcher and is logged once; before, the batch was gone and the loop slept 60 s."""
    if not maintenance_mode.enter("watcher"):
        batcher.give_back(batch, now)
        return False
    try:
        enqueue("scan_paths", {"paths": batch})
    except Exception as exc:  # noqa: BLE001 - nothing may cost the batch
        batcher.give_back(batch, now)
        if not batcher.failing:
            log.warning("Watcher: cannot queue %d change(s) now (%s); trying again", len(batch), exc)
        batcher.failing = True
        return False
    finally:
        maintenance_mode.leave("watcher")
    if batcher.failing:
        log.info("Watcher: the changes kept back are queued now")
    batcher.failing = False
    return True


def _loop(stop: threading.Event) -> None:
    from watchfiles import watch

    from .jobs import SCAN_TONIGHT, enqueue

    batcher = _Batcher(30)  # outlives restarts, so pending changes are never lost
    places: dict[Place, tuple[int, int] | None] = {}  # the folders at the last look, also the ones not there
    back: set[int] = set()  # libraries whose folder is another one since: to be scanned
    while not stop.is_set():
        _restart.clear()
        try:
            # 0.45: the settings read is inside the try: one "database is locked" here ended the
            # watcher thread for good
            with session_scope() as db:
                s = settings_store.all_settings(db)
                from .services.library_move import active_libraries

                moving = active_libraries()  # a library being copied to another folder is left alone meanwhile
                from .services.change_detect import watched_ids

                # an in-place library only when its changes come as events (services/change_detect.py); the others
                # are checked on their schedule or by hand
                events = watched_ids(db, s)
                wanted = [lib for lib in db.scalars(select(Library).where(Library.enabled.is_(True)))
                          if lib.id not in moving and (not lib.in_place or lib.id in events)]
                before, places = places, {(lib.id, lib.path): _identity(lib.path) for lib in wanted}
                watched = [lib for lib in wanted if places[lib.id, lib.path] and Path(lib.path).is_dir()]
                back |= {lib.id for lib in watched
                         if before.get((lib.id, lib.path), places[lib.id, lib.path]) != places[lib.id, lib.path]}
                scan_later = bool(settings_store.get_setting(db, SCAN_TONIGHT))
                roots = [lib.path for lib in watched]
                _libraries[:] = [_snapshot(lib) for lib in watched]
            if not s["watch_enabled"] or not roots:
                _status.update(state="disabled" if not s["watch_enabled"] else "no-folders", mode=None, paths=roots)
                _wait(stop, 15)
                continue
            for library_id in sorted(back):  # what is already in it made no event
                if not scan_later:
                    log.info("Watcher: the folder of library %d is there again: scanning it", library_id)
                    enqueue("scan", {"library_id": library_id, "auto": True})
                back.discard(library_id)
            polling = bool(s["watch_force_polling"])
            batcher.quiet_s = max(2, int(s["watch_debounce_seconds"] or 30))
            _status.update(state="watching", mode="polling" if polling else "events", error=None, paths=roots)
            combined, looked = _Either(stop, _restart), time.monotonic()
            # Changes are handed over quickly (step/debounce) and the empty timeout ticks let the
            # batcher count the quiet period; stop/restart is noticed within a second.
            for changes in watch(
                *roots,
                watch_filter=_interesting,
                step=500,
                debounce=2000,
                stop_event=combined,
                force_polling=polling,
                poll_delay_ms=max(10, int(s["watch_poll_seconds"] or 600)) * 1000,
                rust_timeout=1000,
                yield_on_timeout=True,
                raise_interrupt=False,
                ignore_permission_denied=True,
            ):
                now = time.monotonic()
                batch = batcher.feed(changes, now)
                if batch:
                    kept = drop_expected(batch, now)
                    if len(kept) < len(batch):
                        log.info("Watcher: %d change(s) made by Dump accepts, not scanned", len(batch) - len(kept))
                    batch = kept
                if batch:
                    log.info("Watcher: %d change(s)", len(batch))
                    _hand_over(batcher, batch, now, enqueue)
                if now - looked >= LOOK_EVERY:
                    looked = now
                    if _changed(places):
                        break  # the watch is made anew
            if _restart.is_set() and not stop.is_set():
                # Events that arrived while the watch was being torn down are gone (and the kernel
                # may still have been delivering them): one stat-only pass catches up. Restarts
                # happen only on admin actions (settings, libraries), so this stays rare.
                log.info("Watcher restarted: scanning for changes made meanwhile")
                if not settings_store.read(SCAN_TONIGHT):
                    enqueue("scan", {"auto": True})
        except Exception as exc:  # noqa: BLE001 - e.g. inotify watch limit reached
            log.warning("Watcher error: %s", exc)
            _status.update(state="error", error=str(exc))
            _wait(stop, 60)
    _status.update(state="stopped")


class _Either:
    """Looks like a threading.Event to watchfiles; set when either event is set."""

    def __init__(self, a: threading.Event, b: threading.Event):
        self.a, self.b = a, b

    def is_set(self) -> bool:
        return self.a.is_set() or self.b.is_set()


def _wait(stop: threading.Event, seconds: float) -> None:
    for _ in range(int(seconds * 2)):
        if stop.is_set() or _restart.is_set():
            return
        stop.wait(0.5)


def start(stop: threading.Event) -> None:
    threading.Thread(target=_loop, args=(stop,), name="watcher", daemon=True).start()
