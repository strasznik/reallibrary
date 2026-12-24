"""0.34: the Dump grouping kept between requests.

The Dump page polls ``GET /api/dump`` (and the header ``GET /api/dump/count``) every 15 s. Grouping every Dump file
(``organizer.dump_group_keys``: series key, language and run of every file, ``library._pick_run`` per file) took
most of a request of seconds on a large Dump, done again on every poll although nothing had changed. This module keeps
the result of one such pass, a ``Snapshot``: which files the list shows (newest first), the group of each and the
files still without a proposal, and gives it to every request until the Dump changes.

When is it stale? Everything the grouping reads is a row of ``organize_items``, ``comics``, ``series``,
``libraries``, ``dump_actions`` or ``cv_cache``. A session event (below) bumps ``_version`` whenever such a row is
written through the ORM: a flush of a new, changed or deleted object (a ``Comic`` only when a field the grouping
or ``_pick_run`` reads changed: covers, hashes or previews do not count), a bulk ``update()``/``delete()`` and a
text statement naming one of those tables; and once more when that session commits or rolls back, so a pass
computed between the flush and the commit (it could not see the change yet) is dropped too. That covers every
path that changes the Dump (propose, edits, frame edits, accept, trash/restore, ``dump_analyze``, scans, library,
language and format changes, series renames). A restored backup calls ``invalidate``.

Safety nets for a write that bypasses the ORM: a snapshot is used for at most ``TTL`` seconds, and only while a
cheap fingerprint (counts and newest ids of those tables, the time of the newest edit of a proposal, the Dump's missing
files; a few indexed queries) is the one it was made with.

Single process: the app holds ``<data>/reallibrary.lock`` (``single_instance.py``, 0.27) and runs one uvicorn
worker, so a module-level cache under a ``threading.Lock`` is all there is. A second process writing the same
database would only be noticed by the fingerprint and the TTL.

A snapshot is computed in a session of its own, opened after the version was read, so it never reflects a read
transaction older than the version it is stored under. A session with relevant changes not committed yet groups
on its own (``groups_for``), as before, and stores nothing.

0.41: background proposals do not regroup on every poll. With a large Dump (thousands of files and frames) one pass
took seconds, and while ``dump_analyze`` wrote a proposal every moment, every poll of the Dump page computed it again
inside the one uvicorn worker, next to the CPU-bound job: the page waited a minute and every other request stalled.
Writes are now told apart by origin. Writes made inside ``background_writes()`` (the jobs in ``BACKGROUND_JOBS``
and the Dump list's own inline proposals) bump ``_bg_version`` only; every other write (the user's accept, trash,
edits, frame edits, restore, language and format changes, scans of new files, ...) bumps ``_version`` and drops the
snapshot as before. The Dump page's polls (``snapshot_info(..., allow_stale=True)``: ``GET /dump`` and
``/dump/count``) are then served the previous snapshot while only background writes happened since it, when its
pass took longer than ``QUICK`` seconds: at most once per ``REBUILD_EVERY`` seconds one pass runs in a thread of
its own (never two passes at once, ``_rebuild``), and nobody waits for it; the answer says ``regrouping``. A quick
pass (a small Dump) is still made in the request, so a small Dump shows a new proposal in its group at once.
The proposals' row in the fingerprint (and the TTL) count as background changes for those polls; everything
else in the fingerprint, and every user write, still makes the next request group the Dump anew (waiting for a
pass already running, never beside it). Every other caller (``snapshot``) gets the strict behaviour.

0.42: a user write no longer throws the grouping away. Before, every accept, trash, edit or restore made the next
request regroup the whole Dump (seconds for a large one), and every Dump edit waited for that pass (``_group_in_dump``). A file's group
(``organizer.dump_group_keys``) depends only on the files that share its series key, in the Dump and in the target
library (``_dump_runs``, ``library._pick_run``). So the session events now note what a write touched (``_after_flush``:
the series keys of proposals and series, the ids of Dump comics and of the comics whose series changed, the series ids
involved) and, when the write commits, add one entry to a journal (``_journal``, one sequence for user and background
writes). The next request recomputes the groups of just the Dump files with those keys and patches the snapshot
(``_patch``: files gone out, new files in at their ``added_at`` place, groups, proposals, ``existing_series``).
A book frame crosses series keys (services/dump_book_frames.py): the patch also takes in every listed file
that meets the files it regroups in ``dump_book_frames.tokens`` (own and probe tokens, as the snapshot listed them and
as they are now) and their keys, until nothing new comes in (``Snapshot.links``). The full pass stays the fallback
whenever the journal cannot say what changed (a bulk or text statement, a library or ComicVine cache row, ``invalidate``
after a restored backup, an entry older than the journal keeps) or the change is large (more than ``MAX_KEYS`` keys or
``MAX_FILES`` files). The 0.41 rules stay: the Dump page's polls still never wait for background proposals when the last
full pass was slow (a patch then applies the user's entries only and the answer says ``regrouping`` while background
ones are left); a patch keeps the time of the full pass it started from, and once that is older than ``TTL`` a full pass
runs in a thread (the safety net for writes no event saw) while the patched snapshot is served.
"""

from __future__ import annotations

import contextvars
import logging
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime

from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from ..models import Comic, CvCache, DumpAction, Library, OrganizeItem, Series

log = logging.getLogger(__name__)

TTL = 60.0  # seconds a snapshot is used at most, whatever the events say
# 0.45: past the TTL with nothing changed (versions, fingerprint, proposals' row) the snapshot is renewed instead of
# regrouped; a full pass in a thread (nobody waits, the page is not told "regrouping") still runs this often, the
# safety net for a write no event and no fingerprint saw
SAFETY_NET = 600.0
REBUILD_EVERY = 30.0  # 0.41: background writes only: the Dump page's polls regroup at most this often
QUICK = 1.0  # 0.41: a pass that took at most this long is still made in the request (small Dumps)
# 0.41: jobs whose writes are background proposals or bookkeeping of Dump files, never the user's decision
BACKGROUND_JOBS = frozenset({"dump_analyze", "collected", "detect_language", "content_hashes", "isbn_read",
                             "tag_suggestions", "duplicates", "cover_sizes", "page_previews",
                             "dump_publishers", "page_sizes"})
MAX_KEYS = 64  # 0.42: more series keys touched since the snapshot: a full pass instead of a patch
MAX_FILES = 3000  # 0.42: more Dump files to regroup: a full pass instead of a patch
MAX_JOURNAL = 2000  # 0.42: journal entries kept (a snapshot older than the oldest one kept: a full pass)
FLAG = "dump_cache_changed"  # Session.info: this session wrote something the grouping reads, not committed yet
CHANGES = "dump_cache_touched"  # 0.42: Session.info: what those writes touched (``_Touched``)
OPTION = "dump_cache_touched"  # 0.42: execution option of a bulk statement that says which rows it touches
FLAG_BG = "dump_cache_bg_changed"  # the same for a write made inside background_writes()
TABLES = {"organize_items", "comics", "series", "libraries", "dump_actions", "cv_cache"}
WHOLE_ROW = (OrganizeItem, Series, Library, DumpAction, CvCache)
# what the grouping (dump_group_keys, _dump_runs, _stand_in, library._pick_run) and the list's order read of a comic
COMIC_FIELDS = ("library_id", "series_id", "missing", "trashed", "format", "number", "number_value", "title",
                "language", "year", "volume", "cv_volume_id", "special", "creators_json", "series_name",
                "file_name", "path", "added_at", "book_id",
                # what decides that Dump files are one book (services/dump_book_frames.py)
                "isbn", "isbn_alternates", "edition", "language_source", "file_role", "unpack_status", "meta_source",
                "original_name", "locked_fields_json")
_TEXT_WRITE = re.compile(r"\b(insert|update|delete|replace)\b[^;]*\b(" + "|".join(sorted(TABLES)) + r")\b", re.I)

_lock = threading.Lock()
_version = 0
_bg_version = 0  # 0.41: bumped by background writes only
_snapshot: Snapshot | None = None
_rebuild = threading.Lock()  # 0.41: held by the one grouping pass made for the cache (request or thread)
_last_seconds = 0.0  # how long the last pass took
_last_full = 0.0  # 0.45: time.monotonic() of the last full pass (SAFETY_NET)
_background = contextvars.ContextVar("dump_cache_background", default=False)
stats = {"hits": 0, "misses": 0, "stale": 0, "patches": 0, "patched_files": 0, "patch_fallbacks": 0, "renewed": 0}
_seq = 0  # 0.42: sequence of the journal entries
_floor = 0  # 0.42: entries up to this sequence were dropped from the journal
_journal: list[Entry] = []
_EPOCH = datetime(1970, 1, 1)


@dataclass
class _Touched:
    """What one session's writes touched, collected by ``_after_flush`` until it commits or rolls back."""
    keys: set[str] = field(default_factory=set)  # series keys (proposals, series)
    ids: set[int] = field(default_factory=set)  # comic ids (Dump files, comics whose series changed)
    series: set[int] = field(default_factory=set)  # series ids a comic left or joined
    unknown: bool = False  # a write the journal cannot describe: the next request groups everything


@dataclass(frozen=True)
class Entry:
    seq: int
    background: bool
    keys: frozenset | None  # None: unknown, a full pass
    ids: frozenset = frozenset()
    series: frozenset = frozenset()


@dataclass
class Snapshot:
    ids: tuple[int, ...]  # the files the Dump list shows, newest first (not accepted, not waiting for the trash)
    groups: dict[int, str]  # comic id -> dump_group_keys key
    unproposed: tuple[int, ...]  # listed files without a proposal yet (in list order)
    version: int = 0
    bg_version: int = 0
    fingerprint: tuple = ()  # the strict part (everything but the proposals' row)
    loose: tuple = ()  # the proposals' row of the fingerprint
    made: float = 0.0
    bind: int = 0  # id() of the engine it was read from (tests swap databases)
    seq: int = 0  # 0.42: the user's journal entries up to this one are in it
    bg_seq: int = 0  # 0.42: the background journal entries up to this one are in it
    order: dict[int, tuple] = field(default_factory=dict)  # 0.42: list order of every listed id (added_at, -id)
    keys: dict[int, str] = field(default_factory=dict)  # 0.42: series key of every listed id ("" = none)
    # per listed Books file its ``dump_book_frames.tokens`` (own, probe: book frames cross series keys)
    # and its book
    links: dict[int, tuple] = field(default_factory=dict)
    books: dict[int, int] = field(default_factory=dict)
    _token_ids: tuple | None = None  # (own token -> ids, probe token -> ids), built on the first patch from it
    _pages: dict[int, list[list[int]]] = field(default_factory=dict)
    _existing: dict[int, dict | None] = field(default_factory=dict)
    _search: dict = field(default_factory=dict)  # 0.46: the Dump search's index and results (``dump_search``)

    def pages(self, per_page: int) -> list[list[int]]:
        """The listed ids cut into pages of about ``per_page``, a group never cut (``dump_pages``)."""
        if per_page not in self._pages:
            self._pages[per_page] = dump_pages(self.ids, self.groups, per_page)
        return self._pages[per_page]

    def frame_pages(self, frames: int) -> list[list[int]]:
        """0.39: the listed ids cut into pages of ``frames`` frames each (``dump_frame_pages``)."""
        key = -frames  # the same store as ``pages``, negative keys: frames, not files
        if key not in self._pages:
            self._pages[key] = dump_frame_pages(self.ids, self.groups, frames)
        return self._pages[key]

    def frame_count(self) -> int:
        """How many frames (groups, single files counted once each) the whole Dump list shows."""
        return len({self.groups.get(cid) or f"comic|{cid}" for cid in self.ids})


    def existing_series(self, db: Session, item: OrganizeItem | None, comic: Comic) -> dict | None:
        """``organizer.existing_series`` of a listed file, kept with the snapshot: it reads the same rows as the
        grouping (the proposal, the target library's runs and their comics), so it is stale exactly when the
        grouping is."""
        if comic.id not in self._existing:
            from .organizer import existing_series, label_target, run_label

            target = label_target(run_label(self.groups.get(comic.id)))  # 0.44: the frame's run
            self._existing[comic.id] = existing_series(db, item, comic, target=target)
        return self._existing[comic.id]

    def token_ids(self) -> tuple[dict, dict]:
        if self._token_ids is None:
            own: dict = {}
            probe: dict = {}
            for cid, (mine, looks) in self.links.items():
                for t in mine:
                    own.setdefault(t, set()).add(cid)
                for t in looks:
                    probe.setdefault(t, set()).add(cid)
            self._token_ids = (own, probe)
        return self._token_ids


def dump_frame_pages(ids, groups: dict[int, str], frames: int) -> list[list[int]]:
    """0.39: the files in list order cut into pages of ``frames`` frames each, however many files a frame
    holds (a frame larger than a page must not fill a page alone). A frame is listed where its newest file is."""
    members: dict[str, list[int]] = {}
    for cid in ids:
        members.setdefault(groups.get(cid) or f"comic|{cid}", []).append(cid)
    out: list[list[int]] = []
    current: list[int] = []
    count = 0
    for cid in ids:
        entry = members[groups.get(cid) or f"comic|{cid}"]
        if entry[0] != cid:
            continue  # listed with its frame already
        current.extend(entry)
        count += 1
        if count >= frames:
            out.append(current)
            current, count = [], 0
    if current:
        out.append(current)
    return out


def dump_pages(ids, groups: dict[int, str], per_page: int) -> list[list[int]]:
    """The files in list order cut into pages of about ``per_page``. A group is listed where its newest file is
    (as the page shows it) and stays whole on one page."""
    members: dict[str, list[int]] = {}
    for cid in ids:
        members.setdefault(groups.get(cid) or f"comic|{cid}", []).append(cid)
    out: list[list[int]] = []
    current: list[int] = []
    for cid in ids:
        entry = members[groups.get(cid) or f"comic|{cid}"]
        if entry[0] != cid:
            continue  # listed with its group already
        current.extend(entry)
        if len(current) >= per_page:
            out.append(current)
            current = []
    if current:
        out.append(current)
    return out


def invalidate(reason: str = "") -> None:
    """Drops the snapshot: the next list groups the Dump again."""
    global _version, _snapshot
    with _lock:
        _version += 1
        _snapshot = None
        _add_entry(False, None)  # 0.42: no snapshot may be patched across it
    if reason:
        log.debug("Dump grouping cache dropped: %s", reason)


def version() -> int:
    return _version


def state_key(snap: Snapshot | None = None) -> tuple:
    """0.45: what the Dump list's answer depends on as far as this cache can tell (the user's and background
    versions, the snapshot's fingerprint): the key of ``replace.replacement_index`` and part of ``/dump``'s ETag."""
    with _lock:
        current, bg = _version, _bg_version
    return (current, bg) + ((snap.bind, snap.version, snap.bg_version, snap.fingerprint, snap.loose)
                            if snap is not None else ())


def _bump_background() -> None:
    global _bg_version
    with _lock:
        _bg_version += 1


@contextmanager
def background_writes():
    """0.41: writes made inside are background proposals (``BACKGROUND_JOBS``, the list's inline proposals): they
    make the cached grouping stale for the Dump page's polls without making every poll wait for a new pass."""
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


def compute(db: Session) -> Snapshot:
    """One grouping pass over the Dump as ``db`` sees it (the uncached result, what every list did before 0.34)."""
    from .dump_actions import pending_trash
    from .organizer import dump_group_keys, pending_dump_comics

    accepted = set(db.scalars(select(OrganizeItem.comic_id).where(OrganizeItem.status == "queued"))) \
        | pending_trash(db)
    comics = [c for c in pending_dump_comics(db) if c.id not in accepted]
    order = {c.id: _order(c) for c in comics}
    ids = sorted(order, key=order.__getitem__, reverse=True)  # newest first; one second: lower id first
    items = {i.comic_id: i for i in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id.in_(ids)))}
    keys: dict[int, str] = {}
    links: dict[int, tuple] = {}
    books: dict[int, int] = {}
    with db.no_autoflush:
        groups = dump_group_keys(db, [(items.get(c.id), c) for c in comics], keys_out=keys, links_out=links,
                                 books_out=books)
    return Snapshot(ids=tuple(ids), groups=groups, unproposed=tuple(c for c in ids if c not in items), order=order,
                    keys=keys, links=links, books=books)


def _order(comic: Comic) -> tuple:
    return (comic.added_at or _EPOCH, -comic.id)


def _fingerprint(db: Session) -> tuple[tuple, tuple]:
    """Counts and newest change of the tables the grouping reads: a write that bypassed the session events (another
    process, raw SQL) still changes one of these. Indexed queries, a few milliseconds even on a large Dump."""
    from .organizer import dump_library

    dump = dump_library(db)
    dump_id = dump.id if dump is not None else -1
    proposals = tuple(db.execute(select(func.count(OrganizeItem.id), func.max(OrganizeItem.id),
                                        func.max(OrganizeItem.updated_at))).one())
    rows = (
        # not Comic.updated_at: covers, hashes and previews of Dump files change it, and the grouping reads none
        db.execute(select(func.count(Comic.id), func.max(Comic.id), func.sum(Comic.missing))
                   .where(Comic.library_id == dump_id)).one(),
        db.execute(select(func.count(Series.id), func.max(Series.id))).one(),
        db.execute(select(func.count(DumpAction.id), func.max(DumpAction.id))).one(),
    )
    return (dump_id, *(tuple(r) for r in rows)), proposals


def _has_own_changes(db: Session) -> bool:
    if db.info.get(FLAG) or db.info.get(FLAG_BG):
        return True
    return any(_relevant(obj, new=obj in db.new) for obj in [*db.new, *db.dirty, *db.deleted])


def snapshot(db: Session) -> Snapshot:
    """The Dump grouping, from the cache when nothing changed since it was made, else computed (and kept)."""
    return snapshot_info(db)[0]


def snapshot_info(db: Session, *, allow_stale: bool = False) -> tuple[Snapshot, bool]:
    """``(snapshot, stale)``. ``allow_stale`` (the Dump page's polls, 0.41): when only background writes (or the
    TTL) happened since the cached pass and that pass was slow, the cached one is returned (``stale`` True) and a
    new pass runs in a thread at most once per ``REBUILD_EVERY`` seconds. Otherwise a stale snapshot is never
    returned: the cached one is patched with what the journal says changed (0.42), else a new pass is made here
    (after the one running, if any)."""
    if _has_own_changes(db):
        return compute(db), False  # this session's own writes are not visible elsewhere yet: as before, nothing kept
    bind = db.get_bind()
    with _lock:
        current, bg, seen = _version, _bg_version, _snapshot
    with Session(bind=bind) as own:  # a read transaction that starts after the version was read
        strict, loose = _fingerprint(own)
        own.rollback()
    if seen is not None and seen.bind == id(bind) and seen.version == current and seen.fingerprint == strict:
        age = time.monotonic() - seen.made
        if seen.bg_version == bg and seen.loose == loose:
            if age >= TTL:  # 0.45: nothing changed: renewed, not grouped again (and not "regrouping")
                seen.made = time.monotonic()
                stats["renewed"] += 1
                if seen.made - _last_full >= SAFETY_NET:
                    _start_background(bind, full=True)
            stats["hits"] += 1
            return seen, False
        if allow_stale and _last_seconds > QUICK:
            # only background proposals (or the TTL) since a slow pass: the page gets this one, a thread regroups
            if age >= REBUILD_EVERY:
                _start_background(bind)
            stats["stale"] += 1
            return seen, True
    with _rebuild:  # never two passes at once: a pass already running is waited for, then ours
        return _rebuild_locked(bind, allow_stale=allow_stale)


def _rebuild_locked(bind, *, allow_stale: bool = False, full: bool = False) -> tuple[Snapshot, bool]:
    """One pass for the cache, ``_rebuild`` held. A pass that finished while we waited and is still current is
    used as it is. 0.42: when only journalled writes happened since the cached snapshot, it is patched instead
    (``_patch``); ``full`` (the TTL's pass in a thread) always groups everything. ``allow_stale`` with a slow last
    full pass: the patch takes the user's entries only, background ones stay for the thread (``stale``)."""
    global _snapshot, _last_seconds, _last_full
    with _lock:
        current, bg, seq, seen = _version, _bg_version, _seq, _snapshot
        entries, floor = list(_journal), _floor
    with Session(bind=bind) as own:  # a read transaction that starts after the versions were read
        strict, loose = _fingerprint(own)
        same = seen is not None and seen.bind == id(bind)
        if (not full and same and seen.version == current and seen.bg_version == bg and seen.fingerprint == strict
                and seen.loose == loose and time.monotonic() - seen.made < TTL):
            stats["hits"] += 1
            return seen, False
        # something the journal saw happened (an untracked change alone, the fingerprint, needs a full pass)
        journalled = same and (seen.version != current or seen.bg_version != bg) and MAX_KEYS > 0
        if not full and journalled:
            started = time.monotonic()
            keep_bg = False
            patched = _try_patch(own, seen, entries, floor, keep_bg=False)
            if patched is None and allow_stale and _last_seconds > QUICK:
                # too many background proposals to patch: the user's entries only, the rest for the thread (0.41)
                keep_bg = True
                patched = _try_patch(own, seen, entries, floor, keep_bg=True)
            own.rollback()
            if patched is not None:
                pending_bg = keep_bg and (seen.bg_version != bg or seen.loose != loose)
                patched = replace(patched, version=current, fingerprint=strict, seq=seq,
                                  bg_version=seen.bg_version if pending_bg else bg,
                                  loose=seen.loose if pending_bg else loose,
                                  bg_seq=seen.bg_seq if pending_bg else seq, made=seen.made, bind=id(bind),
                                  _pages={}, _existing=patched._existing, _search={})
                log.debug("Dump grouping patched in %.3f s", time.monotonic() - started)
                with _lock:
                    if _version == current:
                        _snapshot = patched
                if time.monotonic() - seen.made >= TTL:
                    _start_background(bind, full=True)  # the safety net, in a thread: nobody waits for it
                return patched, pending_bg
            stats["patch_fallbacks"] += 1
        stats["misses"] += 1
        started = time.monotonic()
        fresh = compute(own)
        own.rollback()
    _last_seconds = time.monotonic() - started
    _last_full = time.monotonic()
    fresh.version, fresh.bg_version, fresh.fingerprint, fresh.loose = current, bg, strict, loose
    fresh.made, fresh.bind, fresh.seq, fresh.bg_seq = time.monotonic(), id(bind), seq, seq
    with _lock:
        if _version == current:  # no user write meanwhile: keep it (background writes meanwhile: stale soon)
            _snapshot = fresh
    return fresh, False


def _start_background(bind, *, full: bool = False) -> None:
    """A pass in a thread of its own, unless one is running (``_rebuild`` taken: then nothing)."""
    if not _rebuild.acquire(blocking=False):
        return

    def run() -> None:
        try:
            _rebuild_locked(bind, full=full)
        except Exception:  # noqa: BLE001 - the next poll tries again
            log.exception("Dump grouping in the background failed")
        finally:
            _rebuild.release()

    threading.Thread(target=run, name="dump-regroup", daemon=True).start()


# --- 0.42: the incremental regroup -------------------------------------------------------------------------------

def _add_entry(background: bool, touched: _Touched | None) -> None:
    """One journal entry, ``_lock`` held. ``touched`` None or unknown: nothing may be patched across it."""
    global _seq, _floor
    _seq += 1
    if touched is None or touched.unknown:
        _journal.append(Entry(_seq, background, None))
    else:
        _journal.append(Entry(_seq, background, frozenset(touched.keys), frozenset(touched.ids),
                              frozenset(touched.series)))
    if len(_journal) > MAX_JOURNAL:
        dropped = _journal[: len(_journal) - MAX_JOURNAL]
        del _journal[: len(dropped)]
        _floor = dropped[-1].seq


def _try_patch(db: Session, seen: Snapshot, entries: list[Entry], floor: int, *, keep_bg: bool) -> Snapshot | None:
    """The journal entries ``seen`` does not hold yet, applied (``_patch``); None = a full pass is needed."""
    if seen.seq < floor or (not keep_bg and seen.bg_seq < floor):
        return None
    todo = [e for e in entries if (e.seq > seen.bg_seq if e.background else e.seq > seen.seq)
            and not (e.background and keep_bg)]
    keys: set[str] = set()
    ids: set[int] = set()
    series: set[int] = set()
    for e in todo:
        if e.keys is None:
            return None
        keys |= e.keys
        ids |= e.ids
        series |= e.series
    if len(keys) > MAX_KEYS or len(ids) > MAX_FILES:
        return None
    return _patch(db, seen, keys, ids, series)


def _chunks(values, size: int = 500):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _patch(db: Session, seen: Snapshot, keys: set[str], ids: set[int], series_ids: set[int]) -> Snapshot | None:
    """``seen`` with the Dump files of the series keys ``keys`` (and the comics ``ids``) grouped again as the
    database holds them now: exactly what ``compute`` gives for those files, since a file's group depends only on
    the files and library series sharing its key (``organizer.dump_group_keys``). None: too much to patch."""
    from .dump_actions import pending_trash
    from .filename_parser import series_key
    from .organizer import _key_of, dump_group_keys, dump_library

    dump = dump_library(db)
    if dump is None:
        return None
    keys = {k for k in keys if k}
    for chunk in _chunks(series_ids):  # library series a comic left or joined: their name's files
        keys |= {k.split("@", 1)[0] for k in db.scalars(select(Series.key).where(Series.id.in_(chunk))) if k}
    loaded: dict[int, Comic] = {}
    for chunk in _chunks(ids):
        for c in db.scalars(select(Comic).where(Comic.id.in_(chunk))):
            loaded[c.id] = c
    items: dict[int, OrganizeItem] = {}
    for chunk in _chunks(loaded):
        items.update({i.comic_id: i for i in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id.in_(chunk)))})
    for cid in ids:
        if seen.keys.get(cid):
            keys.add(seen.keys[cid])  # the key it was listed under
        comic = loaded.get(cid)
        if comic is not None:
            if comic.library_id == dump.id:
                keys.add(_key_of(items.get(cid), comic))  # the key it has now
            elif comic.series_name:
                keys.add(series_key(comic.series_name))
    keys.discard("")
    if len(keys) > MAX_KEYS:
        return None
    members = set(ids)
    done: set[str] = set()
    kinds: dict[int, str] | None = None
    own_ids, probe_ids = seen.token_ids()
    while True:
        fresh = keys - done
        done |= fresh
        members |= {cid for cid, key in seen.keys.items() if key in fresh}
        for chunk in _chunks(fresh, 200):
            members |= set(db.scalars(select(OrganizeItem.comic_id).join(Comic, Comic.id == OrganizeItem.comic_id)
                                      .where(Comic.library_id == dump.id, OrganizeItem.series_key.in_(chunk))))
        if len(members) > MAX_FILES:
            return None
        for chunk in _chunks(members - set(loaded)):
            for c in db.scalars(select(Comic).where(Comic.id.in_(chunk))):
                loaded[c.id] = c
        for chunk in _chunks(set(loaded) - set(items)):
            items.update({i.comic_id: i for i in db.scalars(select(OrganizeItem)
                                                            .where(OrganizeItem.comic_id.in_(chunk)))})
        # a book frame crosses series keys (services/dump_book_frames.py): the files sharing a token with
        # these files (as listed, and as they are now) and their keys are regrouped too, until nothing new comes in
        if kinds is None:
            kinds = {lib.id: lib.kind for lib in db.scalars(select(Library)) if not lib.is_dump}
        own, probe = _current_tokens(dump.id, [(items.get(cid), loaded[cid]) for cid in members if cid in loaded],
                                     kinds)
        for cid in members:
            if cid in seen.links:
                own |= seen.links[cid][0]
                probe |= seen.links[cid][1]
        # files that own what these own or look for, and files that look for what these own
        linked = ({cid for t in own | probe for cid in own_ids.get(t, ())}
                  | {cid for t in own for cid in probe_ids.get(t, ())}) - members
        more = {seen.keys.get(cid) or "" for cid in linked} - {""} - keys
        members |= linked
        if not more and not (linked - set(loaded)):
            break
        keys |= more
        if len(keys) > MAX_KEYS:
            return None
    hidden = pending_trash(db) | {cid for cid, item in items.items() if item.status == "queued"}
    listed = [loaded[cid] for cid in members if cid in loaded and loaded[cid].library_id == dump.id
              and not loaded[cid].missing and cid not in hidden]
    new_keys: dict[int, str] = {}
    links: dict[int, tuple] = {}
    books: dict[int, int] = {}
    with db.no_autoflush:
        groups = dump_group_keys(db, [(items.get(c.id), c) for c in listed], keys_out=new_keys, links_out=links,
                                 books_out=books)
    if any(key and key not in keys and c.id not in ids for c in listed if (key := new_keys[c.id])):
        return None  # a file joined these keys without the journal naming it: do not guess
    order = {cid: v for cid, v in seen.order.items() if cid not in members}
    order.update({c.id: _order(c) for c in listed})
    all_groups = {cid: g for cid, g in seen.groups.items() if cid not in members}
    all_groups.update(groups)
    all_keys = {cid: k for cid, k in seen.keys.items() if cid not in members}
    all_keys.update(new_keys)
    out_ids = tuple(sorted(order, key=order.__getitem__, reverse=True))
    unproposed = {cid for cid in seen.unproposed if cid not in members} | {c.id for c in listed if c.id not in items}
    stats["patches"] += 1
    stats["patched_files"] += len(listed)
    all_links = {cid: v for cid, v in seen.links.items() if cid not in members}
    all_links.update(links)
    all_books = {cid: v for cid, v in seen.books.items() if cid not in members}
    all_books.update(books)
    return Snapshot(ids=out_ids, groups=all_groups, unproposed=tuple(c for c in out_ids if c in unproposed),
                    order=order, keys=all_keys, links=all_links, books=all_books,
                    _existing={cid: v for cid, v in seen._existing.items() if cid not in members})


def _current_tokens(dump_id: int, pairs, kinds: dict[int, str]) -> tuple[set, set]:
    """The ``dump_book_frames.tokens`` (own, probe) of these files as the database holds them now (Dump
    files only)."""
    from .dump_book_frames import rows_of, tokens

    rows = rows_of([(it, c) for it, c in pairs if c.library_id == dump_id and not c.missing], kinds.get)
    own: set = set()
    probe: set = set()
    for r in rows:
        mine, looks = tokens(r)
        own |= mine
        probe |= looks
    return own, probe


def wait_idle(timeout: float = 30.0) -> bool:
    """Waits until no pass runs (tests, the measure script)."""
    if _rebuild.acquire(timeout=timeout):
        _rebuild.release()
        return True
    return False


def groups_for(db: Session) -> dict[int, str]:
    return snapshot(db).groups


# --- what makes a snapshot stale --------------------------------------------------------------------------------

def _relevant(obj, *, new: bool = False) -> bool:
    if isinstance(obj, WHOLE_ROW):
        return True
    if isinstance(obj, Comic):
        if new:
            return True
        state = inspect(obj)
        if state.deleted or state.was_deleted:
            return True
        return any(state.attrs[name].history.has_changes() for name in COMIC_FIELDS)
    return False


def _mark(session: Session) -> None:
    if _background.get():  # 0.41: a background proposal: stale for the Dump page's polls, not dropped
        session.info[FLAG_BG] = True
        _bump_background()
        return
    session.info[FLAG] = True
    _bump_owner()


def _bump_owner() -> None:
    """0.42: a user write was flushed: no snapshot made before it is current any more, but the cached one stays as
    the base of a patch (the journal entry comes when the write commits, ``_settled``)."""
    global _version
    with _lock:
        _version += 1


def _before_flush(session, _context, _instances) -> None:
    if any(_relevant(o, new=True) for o in session.new) or any(_relevant(o) for o in session.dirty) \
            or any(isinstance(o, (Comic, *WHOLE_ROW)) for o in session.deleted):
        _mark(session)


def _values(state, name: str) -> set:
    """The attribute's value now and the one(s) it had before this flush, without loading anything."""
    out = {state.dict.get(name)}
    history = state.attrs[name].history
    out.update(history.deleted or ())
    out.update(history.added or ())
    out.discard(None)
    return out


def _after_flush(session, _context) -> None:
    """0.42: what the flushed writes touched, for the journal entry of the commit (``_Touched``). The session still
    shows the flush's objects and their history here."""
    if not (session.info.get(FLAG) or session.info.get(FLAG_BG)):
        return
    touched = session.info.setdefault(CHANGES, _Touched())
    if touched.unknown:
        return
    from .filename_parser import series_key

    for obj in [*session.new, *session.dirty, *session.deleted]:
        new = obj in session.new
        if not (_relevant(obj, new=new) or obj in session.deleted):
            continue
        state = inspect(obj)
        if isinstance(obj, OrganizeItem):
            touched.keys |= {k for k in _values(state, "series_key") if k}
            touched.ids |= _values(state, "comic_id")
        elif isinstance(obj, Comic):
            touched.ids |= _values(state, "id")
            touched.series |= _values(state, "series_id")
            touched.keys |= {series_key(n) for n in _values(state, "series_name")} - {""}
        elif isinstance(obj, Series):
            touched.keys |= {k.split("@", 1)[0] for k in _values(state, "key") if k}
        elif isinstance(obj, DumpAction):
            touched.ids |= _values(state, "comic_id")
        else:  # a library or the ComicVine cache: anything may group differently
            touched.unknown = True
            return


def described(*, keys=(), ids=(), series=()) -> dict:
    """0.42: execution options for a bulk statement whose rows the caller knows (an accept's proposals, a trashed
    comic, the empty series removed): ``stmt.execution_options(**dump_cache.described(ids=...))``. Without them a
    bulk statement on a table the grouping reads makes the next request group the whole Dump."""
    return {OPTION: {"keys": [k for k in keys if k], "ids": list(ids), "series": [s for s in series if s]}}


def _on_execute(state) -> None:
    statement = state.statement
    if state.is_update or state.is_delete or state.is_insert:
        table = getattr(statement, "table", None)
        if getattr(table, "name", None) in TABLES:
            _mark(state.session)
            touched = state.session.info.setdefault(CHANGES, _Touched())
            told = state.execution_options.get(OPTION)
            if told is None:
                touched.unknown = True  # 0.42: which rows: not known
            else:
                touched.keys |= {k.split("@", 1)[0] for k in told["keys"]}
                touched.ids |= set(told["ids"])
                touched.series |= set(told["series"])
    elif isinstance(statement, TextClause) and _TEXT_WRITE.search(statement.text):
        _mark(state.session)
        state.session.info.setdefault(CHANGES, _Touched()).unknown = True


def _settled(session, *_args) -> None:
    global _version, _bg_version
    owner, background = session.info.pop(FLAG, False), session.info.pop(FLAG_BG, False)
    touched = session.info.pop(CHANGES, None)
    if not (owner or background):
        return
    with _lock:  # 0.42: one journal entry per committed (or rolled back) write; the snapshot stays as a base
        if owner:
            _version += 1
            _add_entry(False, touched)
        if background:
            _bg_version += 1
            _add_entry(True, touched)


event.listen(Session, "before_flush", _before_flush)
event.listen(Session, "after_flush", _after_flush)
event.listen(Session, "do_orm_execute", _on_execute)
event.listen(Session, "after_commit", _settled)
event.listen(Session, "after_rollback", _settled)
event.listen(Session, "after_soft_rollback", _settled)
