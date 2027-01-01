"""Background jobs: three worker lanes, persisted queue, small scheduler.

The main worker runs every job type one after another: disk access stays
sequential (one HDD seek pattern at a time) and SQLite sees one writing job.
The fast lane runs only ``FAST_LANE`` (accepting files from the Dump, a few
milliseconds of real work: a rename and some rows; 0.45: the trash jobs of a large
selection, renames into the trash folder) so an accept never waits behind a long
rewrite or conversion. The AI lane runs ``AI_LANE`` (AI calls of minutes each on a local model:
filling in new comics, reading plans) so they never hold up scans, ComicInfo.xml writes or the Dump; they read
covers from the thumbnails cache, not the library disks. ``locks.DUMP_LOCK`` keeps the main and fast lanes apart
where they would meet (see ``DUMP_EXCLUSIVE``, ``dump_guard`` and ``dump_write``). Live progress
is kept in memory; the database row is updated when a job starts and finishes.
"""

import errno
import heapq
import json
import logging
import os
import queue
import shutil
import threading
import time
import zipfile
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import NoReturn

from sqlalchemy import bindparam, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError, InvalidRequestError, OperationalError
from sqlalchemy.orm import load_only
from sqlalchemy.orm.exc import StaleDataError

from . import iostats, locks, maintenance_mode, settings_store
from .services import description_language
from .config import get_config
from .db import session_scope
from .locks import DUMP_LOCK
from .models import (
    COLLECTED_FORMATS,
    KIND_ARTBOOK,
    KIND_COMIC,
    KIND_MANGA,
    NO_COMICVINE_KINDS,
    VOLUME_FORMATS,
    AuthSession,
    Comic,
    ContentsText,
    Job,
    Library,
    OrganizeItem,
    Series,
    utcnow,
)

log = logging.getLogger(__name__)

Handler = Callable[["JobContext", dict], str | None]
HANDLERS: dict[str, Handler] = {}
JOB_LABELS = {
    "scan": "Scanning libraries for changes",
    "scan_paths": "Processing changed files",
    "metadata": "Fetching ComicVine metadata",
    "books_ai": "Books: queueing the AI fill",
    "collected": "Detecting collected issues in TPBs/omnibuses (OCR)",
    "dump_analyze": "Preparing Dump proposals",
    "dump_apply": "Moving files from Dump to libraries",
    "dump_actions": "Saving your Dump changes",
    "duplicates": "Detecting duplicates",
    "series_report": "Checking the series against their runs",
    # services/corrections.py: the review in Admin -> Tools
    "corrections_scan": "Looking for corrections of stored values",
    "corrections_apply": "Applying corrections",
    "corrections_undo": "Undoing corrections",
    "backup": "Backup",
    "verify_backup": "Verify backup",
    "restore": "Restoring a backup",
    "refresh_comic": "Re-reading a comic",
    "trash_purge": "Deleting expired files from the trash",
    "forget_missing": "Forgetting files missing from disk",
    "db_cleanup": "Cleaning up the database",
    "write_comicinfo": "Writing ComicInfo.xml into CBZ files",
    "convert_cbz": "Converting CBR/CB7 to CBZ",
    "fill_creators": "Looking up writers and artists on ComicVine",
    "fill_descriptions": "Looking up comic descriptions",
    "apply_proposals": "Applying reviewed proposals",
    "trash_duplicates": "Moving selected duplicates to the trash",
    "detect_language": "Detecting languages (OCR)",
    "tag_suggestions": "Looking for tag suggestions",
    "page_previews": "Building page previews",
    "check_new_volumes": "Checking ComicVine for new manga volumes",
    "move_thumbs": "Moving covers and page previews to another disk",
    "move_reader_cache": "Moving the reader cache",
    "content_hashes": "Indexing comic pages for duplicate detection",
    "reading_plan": "Asking the AI for a reading plan",
    "reading_plan_recalc": "Asking the AI to recalculate a reading plan",
    "story_dates_ai": "Asking the AI when comics were first published",
    "ai_fill": "Filling in new comics with the AI",
    "merge_publishers": "Merging publishers",
    "reorganize_folders": "Tidying up folders",
    "disk_cleanup": "Cleaning up the library folders",
    "isbn_read": "Reading ISBNs from the files",
    "contents_reread": "Reading the lists of collected issues again",
    "dump_unzip": "Unpacking ZIP files in the Dump",
    "cover_sizes": "Reading cover sizes for comparing copies",
    "read_retry": "Trying unreadable files again",
    "dump_frame_ai": "Asking the AI about a Dump frame",
    "tag_cleanup": "Looking for duplicate tags with the AI",
    "dump_publishers": "Looking up publishers of Dump series with the AI",
    "trash_comics": "Moving selected comics to the trash",
    "back_to_dump": "Sending items back to the Dump",  # services/back_to_dump.py
    "page_sizes": "Reading page sizes for comparing versions",
    "fill_after_ban": "Asking the AI with web search about comics filled while ComicVine was unavailable",
    "cv_pending_fill": "Asking ComicVine about comics the AI left open",
    "coverage_recalc": "Recalculating the coverage of a series",
    "coverage_recalc_ai": "Asking the AI which issues the editions of a series collect",
    "dump_run_check": "Asking the AI with web search whether Dump frames are one series run",
    "series_run_check": "Asking the AI with web search whether library series are one series run",
    "series_run_check_owner": "Asking the AI whether this series is one series run",
    "plan_tie_ins": "Asking the AI with web search for tie-ins and the reading order",
    "book_classify": "Asking the AI for book types and tags",
    "dump_book_types": "Asking the AI for the book types of Dump books",
    "dump_kind_check": "Asking ComicVine and the AI what Dump files are",
    "book_titles_ai": "Asking the AI for the real names and cycles of books",
    "book_titles_pass": "Fixing book names and cycles",
    "publisher_names_pass": "Making book publisher names one",
    "book_authors_pass": "Putting book authors in order",
    "dump_repropose": "Proposing Dump files again with the current rules",
    "tag_cleanup_apply": "Deleting tags",
    "tag_universe_cleanup": "Tidying the tags into universes",  # 1.3
    "tag_universe_undo": "Taking the tag tidy-up back",
    "series_describe": "Writing missing series descriptions",
    "pdf_recount": "Checking the page count of one-page PDFs",
    "author_bio": "Writing author notes with the AI",  # 0.56
    "audiobook_link_ai": "Asking the AI which book an audiobook reads",
    "audiobook_covers": "Looking for covers of audiobooks without one",
    "video_link_ai": "Asking the AI which book a video course goes with",
    "video_category_ai": "Asking the AI for the categories of video courses",
    # 0.56: send to reader (services/send_reader.py)
    "send_to_kindle": "Sending a book to Kindle",
    "convert_book": "Converting a book for an e-reader",
    # 1.4: an EPUB copy of a book's PDF (services/pdf_epub.py)
    "pdf_epub": "Making an EPUB copy of a PDF",
    "pdf_epub_ai": "Asking the AI about the structure of an EPUB copy",
    "fulltext_index": "Indexing the text of books for search",
    "book_quality": "Measuring the quality of book versions",
    "isbn_lookup": "Looking up books by ISBN (Open Library, Google Books, Biblioteka Narodowa)",
    "issn_read": "Reading magazine ISSNs from the files",
    "reader_ids": "Reading the ids e-readers know the e-books by",
    "video_subtitles": "Making subtitles for video lessons (Whisper)",
    "video_youtube_subs": "Downloading subtitles of video lessons from YouTube",
    "video_thumbs": "Making frame covers and lesson thumbnails of video courses",
    "podcast_extract": "Extracting the audio of podcast episodes",  # services/podcasts.py
    "article_import": "Saving files dropped into the Articles inbox",  # services/articles.py
    "article_fetch": "Saving a web page as an article",  # services/articles.py, services/net_fetch.py
    "watch_later_download": "Downloading a YouTube video (experimental)",  # services/watch_later.py
    "watch_later_summary": "Summarising a saved video with the AI",  # services/watch_later.py
    # Admin -> Libraries -> Move (services/library_move.py)
    "library_move": "Moving a library to another folder",
    "library_move_scan": "Measuring or checking a library folder for a move",
}

# Short interactive jobs with a worker of their own: they never wait behind a long job on the main worker.
# Only what a user waits for on screen and what takes milliseconds belongs here (a job that reads whole files
# would break the sequential disk access the main worker keeps).
# 0.45: the trash jobs of a large selection too (each file a rename into the trash folder, committed on
# its own): they waited for hours behind a scan or a metadata job (e.g. "Delete selected"
# behind ``collected``). They keep off the main lane's file-changing jobs through locks.FILES_LOCK
# (``FAST_FILE_JOBS``, ``FILES_EXCLUSIVE``) and touch Dump files under DUMP_LOCK per file, as the requests do.
# "Back to the Dump" (services/back_to_dump.py): a few renames into the Dump, the user's request, like the trash
FAST_FILE_JOBS = frozenset({"trash_duplicates", "trash_comics", "back_to_dump"})
FAST_LANE = frozenset({"dump_apply", "dump_actions"}) | FAST_FILE_JOBS
WAITING_FOR_FILES = "Waiting for another job changing files to finish"
# The user's own actions (an accept, Dump edits and trash stored while the Dump was busy): background work lets
# them take DUMP_LOCK first (locks.acquire_for_owner)
OWNER_JOBS = frozenset({"dump_apply", "dump_actions", "back_to_dump"})
# Jobs that mostly wait for an AI (a local model takes minutes per comic): a lane of their own (a
# long ai_fill would otherwise hold the ComicInfo.xml writes and the Dump follow-ups on the main lane)
AI_LANE = frozenset({"ai_fill", "reading_plan", "reading_plan_recalc", "dump_frame_ai", "tag_cleanup",
                     "dump_publishers", "fill_after_ban", "coverage_recalc_ai", "cv_pending_fill",
                     "dump_run_check", "series_run_check", "series_run_check_owner", "plan_tie_ins", "story_dates_ai",
                     "book_classify", "series_describe", "author_bio", "audiobook_link_ai",
                     "video_link_ai", "dump_book_types", "book_titles_ai",
                     "video_category_ai",  # services/video_category_ai.py
                     "dump_kind_check",  # 1.4: ComicVine and the AI on what a Dump file is (services/dump_kind_check.py)
                     "pdf_epub_ai",  # 1.4: the AI's roles over the text of a PDF's EPUB copy (services/pdf_epub.py)
                     "watch_later_summary"})  # the AI summary of a saved video, on the user's click (services/watch_later.py)
# subtitles from the local Whisper server (services/video_subtitles.py): a lesson takes about its own
# length on a CPU, so a course takes hours. A lane of its own: one transcription at a time, never in front of or behind
# the main lane's file work or the AI lane's LM Studio questions (another server)
# YouTube subtitles too (services/video_youtube.py): one YouTube request at a time, politely spaced
# frame covers and lesson thumbnails (services/video_thumbs.py): background work at tier 3 of the
# same lane (one ffmpeg at a time, never on the main lane next to a scan); it steps aside between two courses for the
# user's subtitle jobs, for "Pause background work" and for an app stop
# the audio of podcast episodes extracted from their videos (services/podcasts.py): ffmpeg, the user's request only
# article_fetch: a saved page and its pictures from the web (network-bound, one at a time, the user's request only)
# watch_later_download: an EXPERIMENTAL Watch later video from YouTube (yt-dlp + ffmpeg, the user's request only,
# stoppable, never resumed by itself; services/watch_later.py)
MEDIA_LANE = frozenset({"video_subtitles", "video_youtube_subs", "video_thumbs", "podcast_extract", "article_fetch",
                        "watch_later_download"})
BACKGROUND_MEDIA_JOBS = frozenset({"video_thumbs"})
# 0.51: the AI jobs nobody asked for by hand ("Pause background work" holds them; tier 3 only, so the user's
# own "Fill in" / "Run now" of the same type, queued with ``by_owner``, keeps running). Not here: the user's AI
# requests (``dump_publishers.OWNER_AI_JOBS``) and ``coverage_recalc_ai``, the second half of the user's
# "Recalculate coverage" (the code treats it as the user's request, ``dump_publishers.AI_STEP_JOBS``)
BACKGROUND_AI_JOBS = frozenset({"ai_fill", "fill_after_ban", "dump_publishers", "cv_pending_fill",
                                "dump_run_check", "series_run_check", "book_classify", "series_describe",
                                "author_bio", "book_titles_ai",
                                "video_category_ai",  # tier 3 after a Dump scan; the user's batch is tier 2
                                "dump_kind_check"})  # 1.4: tier 3 from the scheduler; the card's button is tier 2
# Jobs that never run while an accept moves files out of the Dump, and the other way round (DUMP_LOCK for the
# whole job): scans would find a moved file before the database knows where it went (a second row for it), a
# restore swaps the database, VACUUM locks it for longer than SQLite's busy timeout. Jobs that only read or
# write single Dump comics take the lock per comic instead (dump_guard).
# 0.32: scan_paths is not one of them any more: it takes the lock per file (a folder of hundreds of files, an
# unpacked ZIP, kept accepts and edits waiting for the whole batch)
DUMP_EXCLUSIVE = frozenset({"dump_apply", "dump_actions", "scan", "refresh_comic", "restore", "db_cleanup",
                            "merge_publishers", "reorganize_folders", "disk_cleanup",
                            # files move INTO the Dump: a scan must not meet them before the database knows them
                            "back_to_dump"})
WAITING_FOR_DUMP = "Waiting for another job working on the Dump to finish"

# 0.43: the main lane runs the most urgent tier first, FIFO by job id inside a tier. Tier 1: jobs that
# change files (FILE_CHANGING; the fast-lane ones have a lane of their own); tier 2: what the user started by hand
# (``enqueue(..., by_owner=True)`` from the API routes) and the watcher's ``scan_paths``; tier 3: background work
# the scheduler and the follow-ups queue. Kept in ``Job.priority`` so a restart keeps the order. A running tier-3
# job steps aside between two items when a tier-1 or tier-2 job waits (``JobContext.yield_point``).
# Tier 4: update tasks that take hours or days (LONG_JOBS). They run when nothing else waits on the lane and step aside
# for background work too: at tier 3 one of them held the scans and lookups until it was done.
TIER_FILES, TIER_OWNER, TIER_BACKGROUND, TIER_LONG = 1, 2, 3, 4
LONG_JOBS = frozenset({"contents_reread"})
PAUSED = "Paused for a more urgent job"
PAUSED_BACKGROUND = "Waiting: background work is paused"  # 0.51: stepped aside or held for the user's pause
# 0.90: a job that ended early because a service it needs cannot be asked now (an AI provider, ComicVine, the
# ISBN catalogues: "Stopped: ...") or because someone stopped it: neither "done" (it did not finish) nor "failed"
# (nothing broke). Retries and automatic runs treat it like "done". Shared with the media lane's Stop button.
STOPPED = "stopped"
FINISHED_STATUSES = ("done", STOPPED)


class StoppedResult(str):
    """0.90: a handler's result message that ends the job as STOPPED (``stopped_result``)."""


def is_stopped_result(message) -> bool:
    """0.90: the handler's result says it stopped early: a ``StoppedResult``, or the wording every handler uses for
    it ("Stopped: <why> (...)", "Stopped after 3 AI errors in a row: ...", "...; stopped: <why>")."""
    if isinstance(message, StoppedResult):
        return True
    return isinstance(message, str) and (message.startswith("Stopped") or "; stopped: " in message)


PAUSED_STOP = "Stepped aside for an application restart; continues where it left off"
REST_IDS = "rest_ids"  # params of a job that stepped aside: the items it had not done yet, in its own order
FAILED_BEFORE = "failed_before"  # 0.45: per-item failures of the runs before it stepped aside (kept to the end)
DONE_BEFORE = "done_before"  # 0.46: the counts of the runs before it stepped aside (for the result message)


# 0.52 (user-clicked dump_frame_ai jobs must not wait for hours at tier 3 behind a background ai_fill):
# AI jobs only ever queued because the user asked (a click: frame AI, reading plans, tag clean-up, a series run
# check, tie-ins, the AI step of "Recalculate coverage"). They are the user's (tier 2) whoever queues them, and a
# row stored at tier 3 by an older version comes back at tier 2 on start (``_recover``).
OWNER_AI_TYPES = frozenset({"dump_frame_ai", "reading_plan", "reading_plan_recalc", "tag_cleanup",
                            "series_run_check_owner", "plan_tie_ins", "coverage_recalc_ai",
                            "story_dates_ai",  # "Date with AI" of an order by first publication
                            "audiobook_link_ai",  # "Find with AI" on an audiobook or a book page
                            "video_link_ai",  # the same for a video course
                            "dump_book_types",  # "Check the types of Dump books"
                            "pdf_epub_ai"})  # "Improve the structure with AI" of an EPUB copy


def tier_for(job_type: str, by_owner: bool = False) -> int:
    """The lane tier (main lane, and since 0.52 the AI lane). 0.45: the fast-lane trash jobs keep tier 1
    (``FILES_EXCLUSIVE``): it is theirs when the main lane changes files and they run there next (``_hand_to_main``).
    0.52: ``OWNER_AI_TYPES`` are tier 2 always."""
    if job_type in FILES_EXCLUSIVE:
        return TIER_FILES
    if by_owner or job_type == "scan_paths" or job_type in OWNER_AI_TYPES:
        return TIER_OWNER
    return TIER_LONG if job_type in LONG_JOBS else TIER_BACKGROUND


class PriorityLane:
    """The main lane's queue (0.52: the AI lane's too): ``get`` hands out the job with the lowest (tier, id). A job put again with a more
    urgent tier (a user asking for a job already waiting) moves up; older heap entries of it are skipped."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._heap: list[tuple[int, int]] = []
        self._queued: dict[int, int] = {}  # job id -> tier, while it waits
        self._known: dict[int, int] = {}  # job id -> tier last given (a lane's retry after a crash keeps it)
        self._kinds: dict[int, str] = {}  # 0.90: job id -> job type, when the caller said (``waiting_other``)

    def put(self, job_id: int, tier: int | None = None, kind: str | None = None) -> None:
        with self._cv:
            tier = tier if tier is not None else self._known.get(job_id, TIER_BACKGROUND)
            self._known[job_id] = tier
            if kind is not None:
                self._kinds[job_id] = kind
            if job_id in self._queued and self._queued[job_id] <= tier:
                return
            self._queued[job_id] = tier
            heapq.heappush(self._heap, (tier, job_id))
            self._cv.notify()

    def get(self, timeout: float | None = None) -> int:
        end = None if timeout is None else time.monotonic() + timeout
        with self._cv:
            while True:
                while self._heap:
                    tier, job_id = heapq.heappop(self._heap)
                    if self._queued.get(job_id) == tier:
                        del self._queued[job_id]
                        return job_id
                left = None if end is None else end - time.monotonic()
                if left is not None and left <= 0:
                    raise queue.Empty
                self._cv.wait(left)

    def get_nowait(self) -> int:
        return self.get(timeout=0)

    def empty(self) -> bool:
        with self._cv:
            return not self._queued

    def qsize(self) -> int:
        with self._cv:
            return len(self._queued)

    def waiting_above(self, tier: int) -> bool:
        """A job of a more urgent tier waits."""
        with self._cv:
            return any(t < tier for t in self._queued.values())

    def waiting_other(self, kinds: frozenset) -> bool:
        """0.90: a job whose type is not one of ``kinds`` waits, at any tier (a job put without its type: when it
        waits at a more urgent tier than background work)."""
        with self._cv:
            return any((self._kinds[j] not in kinds) if j in self._kinds else t < TIER_BACKGROUND
                       for j, t in self._queued.items())


# 0.90: "Stop" on a media-lane job (subtitles from Whisper or YouTube, video thumbnails). A stopped job keeps
# what it wrote, ends with this status (STOPPED is also the status of a job stopped for an
# unavailable service) and never comes back on its own after a restart
# STOPPED (status "stopped") is defined above with FINISHED_STATUSES; the user's Stop uses it too
STOPPED_BY_OWNER = "Stopped by you"
STOP_REQUESTED = "Stopping…"  # the row's message while a running job finishes its current step
# a library move's copy can be stopped too: what is copied stays verified, "Continue" finishes the rest
# 1.4: an EPUB copy of a PDF: nothing is added to the library when it is stopped (services/pdf_epub.py)
STOPPABLE = MEDIA_LANE | {"library_move", "library_move_scan", "pdf_epub", "pdf_epub_ai"}
_stop_requests: set[int] = set()
_stop_lock = threading.Lock()


class JobStopped(Exception):
    """0.90: the user stopped the job (``request_stop``): raised at its next check (a yield point, a request or a
    file lock it waits for); the job ends as ``STOPPED`` with this message."""

    def __init__(self, message: str = STOPPED_BY_OWNER):
        super().__init__(message)


def request_stop(job_id: int) -> str | None:
    """0.90: the user's "Stop" on a stoppable job. A queued one ends now ("stopped"); a running one is asked to
    stop at its next check ("stopping": the row's message says so, and a restart before it ends does not resume
    it). None when the job is not queued or running (or not stoppable)."""
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None or job.type not in STOPPABLE or job.status not in ("queued", "running"):
            return None
        if job.status == "queued":
            done = db.execute(update(Job).where(Job.id == job_id, Job.status == "queued")
                              .values(status=STOPPED, message=STOPPED_BY_OWNER, finished_at=utcnow())).rowcount
            if done:
                with _held_lock:
                    _held.pop(job_id, None)
                return STOPPED
        with _stop_lock:
            _stop_requests.add(job_id)
        db.execute(update(Job).where(Job.id == job_id, Job.status == "running").values(message=STOP_REQUESTED))
    return "stopping"


def stop_pending(job_id: int) -> bool:
    with _stop_lock:
        return job_id in _stop_requests


def stop_requested(ctx) -> bool:
    """0.90: the user asked this running job to stop (a stand-in context: never)."""
    return isinstance(ctx, JobContext) and stop_pending(ctx.job_id)


def ending(ctx) -> bool:
    """The app stops, maintenance begins or the user stopped this job: more than a more urgent job that waits (a
    stand-in context: never)."""
    return isinstance(ctx, JobContext) and (_stop.is_set() or maintenance_mode.paused() or stop_pending(ctx.job_id))


def check_stop(ctx, message: str | None = None) -> None:
    """0.90: raises JobStopped when the user stopped the job (``message``: the result so far)."""
    if stop_requested(ctx):
        raise JobStopped(message or STOPPED_BY_OWNER)


def cut_off(ctx, rest_ids: list, done: dict | None = None) -> NoReturn:
    """A long step (ffmpeg, a download) was cut off because the job is ``ending``: the user's Stop ends the job, anything
    else puts it back into the queue with ``rest_ids``, the item that was cut off first."""
    check_stop(ctx)
    raise JobYielded(ctx._left(rest_ids, done), PAUSED_STOP)


class JobRefused(Exception):
    """1.4: the job cannot do what it was asked for a reason the user should read (a scanned PDF has no text to make
    an EPUB from): it ends "failed" with this message, logged without a traceback (nothing is broken)."""


class JobYielded(Exception):
    """Raised by ``JobContext.yield_point``: the job goes back to the queue with ``params`` (its remaining items).
    ``message`` (0.51): why, shown on the waiting row (a more urgent job, or the user's pause)."""

    def __init__(self, params: dict, message: str = PAUSED):
        super().__init__(message)
        self.params = params
        self.message = message


def pausable(job_type: str | None, tier: int | None) -> bool:
    """0.51: a job "Pause background work" holds: tier 3 (background) on the main lane, or one of the automatic AI
    jobs (``BACKGROUND_AI_JOBS``) at tier 3 on the AI lane. Never the fast lane, never the user's tier 1/2."""
    if job_type is None or (tier or TIER_BACKGROUND) < TIER_BACKGROUND:
        return False
    lane = lane_of(job_type)
    return lane == "main" or (lane == "ai" and job_type in BACKGROUND_AI_JOBS) \
        or (lane == "media" and job_type in BACKGROUND_MEDIA_JOBS)


def background_paused() -> bool:
    """0.51: the user paused background work (``services/background_pause.py``)."""
    from .services import background_pause

    return background_pause.active()


def held_by_pause(ctx) -> bool:
    """0.51: the running job (``ctx``) is background work and the user paused it: an AI job stops between two items
    and queues itself again (the lane holds it until the pause is over). A stand-in context: never."""
    return isinstance(ctx, JobContext) and pausable(ctx.job_type, ctx.tier) and background_paused()


_queue = PriorityLane()  # main lane
_fast_queue: "queue.Queue[int]" = queue.Queue()  # FAST_LANE
# 0.52: AI_LANE ordered by (tier, id) like the main lane: the user's AI requests before background AI work (it was a
# plain FIFO: the user's frame AI would wait behind a long ai_fill)
_ai_queue = PriorityLane()
_media_queue = PriorityLane()  # MEDIA_LANE
_live: dict[int, dict] = {}
_stop = threading.Event()
_threads: list[threading.Thread] = []
_current = threading.local()  # 0.90: the JobContext of the handler running in this thread (``retry_wait``)
# 0.45: a heartbeat per lane for Diagnostics: when each worker last looked at its queue, which
# job it runs, and when that job's progress last moved (JobContext.update); a job still for STALL_S is flagged
LANE_THREADS = {"main": "worker", "fast": "fast_worker", "ai": "ai_worker", "media": "media_worker"}
STALL_S = 30 * 60
_beats: dict[str, float] = {}
_running: dict[str, int] = {}


def handler(name: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[name] = fn
        return fn
    return deco


class JobContext:
    def __init__(self, job_id: int, job_type: str | None = None, tier: int = TIER_BACKGROUND):
        self.job_id = job_id
        self.job_type = job_type
        self.tier = tier
        self.state = _live.setdefault(job_id, {"progress": 0, "total": 0, "message": None})
        self.state.setdefault("moved_at", time.time())  # 0.45: the lane heartbeat (lane_status)
        if job_type:
            self.state["type"] = job_type
        self.failed: list[dict] = []  # per-item failures -> "retry failed items"
        self.result_extra: dict = {}  # more of the result for the page that started it (stored in result_json)
        self.done_before: dict[str, int] = {}  # 0.46: counts of the runs before it stepped aside
        self.away: dict[int, str] = {}  # libraries whose disk was not there: id -> name (``file_there``)

    def tally(self, **counts: int) -> dict[str, int]:
        """0.46: this run's counts plus those of the runs before it stepped aside (``DONE_BEFORE``): the
        result message of a job that yielded counted only its last run (a small part of the real total)."""
        return {k: int(v) + int(self.done_before.get(k, 0)) for k, v in counts.items()}

    def fail_item(self, item_id: int, error: str) -> None:
        self.failed.append({"id": item_id, "error": str(error)[:300]})

    def should_yield(self) -> bool:
        """0.43: a background (tier-3) job of the main lane while a more urgent one waits there; 0.51: or while the
        user paused background work. 0.52: a background job of the AI lane while the user's AI job waits there
        (the user's pause stops AI jobs through ``held_by_pause``, as before). Every job, any tier, while
        the application stops (``stop``): it goes back to the queue with what it had left and continues after the
        restart (it was cut off and marked "interrupted" before)."""
        if (_stop.is_set() or maintenance_mode.paused()) and self.job_type is not None:
            return True
        if self.job_type in BACKGROUND_MEDIA_JOBS:
            # background media work (video thumbnails) gives way to subtitle jobs; 0.90: at any tier (the
            # user's "Regenerate covers" is tier 2 like a subtitle job and never stepped aside for one)
            return _media_queue.waiting_other(BACKGROUND_MEDIA_JOBS) \
                or (self.tier >= TIER_BACKGROUND and (_media_queue.waiting_above(TIER_BACKGROUND)
                                                      or background_paused()))
        if self.tier < TIER_BACKGROUND or self.job_type is None:
            return False
        lane = lane_of(self.job_type)
        if lane == "ai":
            return _urgent_waiting(_ai_queue)
        if lane == "media":
            return False
        return lane == "main" and (_queue.waiting_above(self.tier) or background_paused())

    def yield_point(self, rest_ids: list[int], db=None, before=None, done: dict | None = None) -> None:
        """Called between two items (never inside one: a file is read and written whole first): steps aside for a
        more urgent job (JobYielded); the job comes back at the head of tier 3 with only ``rest_ids`` left to do.
        ``db``: committed first (what is done stays done); ``before``: what the job does at its end for the items
        done so far (asking again for files that changed meanwhile, the follow-up). ``done`` (0.46): this
        run's counts so far, carried to the next run (``DONE_BEFORE``, ``tally``). 0.90: the user's "Stop" ends it
        here (JobStopped, after ``db`` and ``before`` like a step aside)."""
        if stop_pending(self.job_id):
            if db is not None:
                db.commit()
            if before is not None:
                before()
            raise JobStopped()
        if rest_ids and self.should_yield():
            if db is not None:
                db.commit()
            if before is not None:
                before()
            urgent = _media_queue.waiting_other(BACKGROUND_MEDIA_JOBS) if self.job_type in BACKGROUND_MEDIA_JOBS \
                else _urgent_waiting(_lane_queue(self.job_type or ""), self.tier)
            why = PAUSED_STOP if _stop.is_set() else PAUSED if urgent else PAUSED_BACKGROUND
            raise JobYielded(self._left(rest_ids, done), why)

    def _left(self, rest_ids: list, done: dict | None) -> dict:
        carried = {**self.done_before, **self.tally(**(done or {}))}
        return {REST_IDS: list(rest_ids), **({DONE_BEFORE: carried} if carried else {})}

    def keep_rest(self, rest_ids: list, done: dict | None = None) -> None:
        """Stores what is left while the job goes on (a commit of its own), for a job of a few long steps: when the
        process is killed, the job that starts again (``AUTO_RESUME``) begins with these, not with the first step."""
        with session_scope() as db:
            job = db.get(Job, self.job_id)
            if job is not None and job.status == "running":
                job.params_json = json.dumps(json.loads(job.params_json or "{}") | self._left(rest_ids, done),
                                             sort_keys=True)

    def update(self, progress: int | None = None, total: int | None = None, message: str | None = None) -> None:
        if progress is not None or total is not None:
            from .services import job_eta

            job_eta.note(self.job_id, progress, total)  # 0.39: the recent rate for "~12 min left"
        if (progress is not None and progress != self.state.get("progress")) \
                or (total is not None and total != self.state.get("total")) \
                or (message is not None and message != self.state.get("message")):
            self.state["moved_at"] = time.time()
        if progress is not None:
            self.state["progress"] = progress
        if total is not None:
            self.state["total"] = total
        if message is not None:
            self.state["message"] = message


def retry_wait(seconds: float) -> bool:
    """0.90: a pause before a request is tried again (services/ai.py: a passing AI fault). Waits ``seconds`` in short
    steps and answers False at once when the application stops or the job running in this thread should step aside
    for a more urgent one (the caller gives up retrying and lets the error go on); True after the full wait."""
    deadline = time.monotonic() + max(0.0, seconds)
    ctx = getattr(_current, "ctx", None)
    while True:
        if _stop.is_set() or (ctx is not None and ctx.should_yield()):
            return False
        left = deadline - time.monotonic()
        if left <= 0:
            return True
        if _stop.wait(min(0.5, left)):
            return False


def _urgent_waiting(lane, tier: int = TIER_BACKGROUND) -> bool:
    """A job of a more urgent tier than ``tier`` waits on this lane (a plain queue knows no tiers: never)."""
    return isinstance(lane, PriorityLane) and lane.waiting_above(tier)


def live_state(job_id: int) -> dict | None:
    return _live.get(job_id)


def lane_status(now: float | None = None) -> list[dict]:
    """0.45: per lane: its thread started and alive, its last activity (the worker's last look at its queue, or the
    last move of the running job's progress), the running job, and whether that job has not moved for STALL_S."""
    now = time.time() if now is None else now
    threads = {t.name: t for t in _threads}
    out = []
    for lane, name in LANE_THREADS.items():
        thread = threads.get(name)
        job_id = _running.get(lane)
        state = _live.get(job_id) if job_id is not None else None
        moved = state.get("moved_at") if state else None
        beats = [x for x in (_beats.get(lane), moved) if x]
        out.append({"lane": lane, "started": thread is not None, "alive": bool(thread and thread.is_alive()),
                    "last_at": max(beats) if beats else None, "job_id": job_id,
                    "job_type": state.get("type") if state else None, "moved_at": moved,
                    "stalled": bool(job_id is not None and moved and now - moved > STALL_S)})
    return out


def _fresh(db, obj) -> bool:
    """Re-reads a row that was loaded when the job started. Sessions keep objects after commit,
    so without this a long job would not see edits (or locks) made from the UI meanwhile.
    Returns False when the row was deleted in between (e.g. the comic went to the trash)."""
    try:
        db.refresh(obj)
        return True
    except InvalidRequestError:
        if obj in db:
            db.expunge(obj)
        return False


# Jobs whose waiting row takes in the lists of a new one instead of adding a second row: watcher batches, comics
# to write ComicInfo.xml into (one per accepted comic), accepts clicked while the first one waits. Only while the
# row still waits: once a worker has claimed it, its params are read and a merge would be lost (the new lists then
# get a row of their own). The first list must be non-empty on both sides (no comic_ids = every comic); the other
# params must be equal; a retry keeps its own row (never merged, never merged into).
MERGE_LISTS = {"scan_paths": ("paths",), "article_import": ("paths",), "write_comicinfo": ("comic_ids",), "dump_analyze": ("comic_ids",),
               "cover_sizes": ("comic_ids",), "read_retry": ("comic_ids",),
               "dump_apply": ("item_ids", "write_comicinfo_items", "allow_duplicates", "as_versions", "allow_runs"),
               "book_quality": ("comic_ids",)}


def lane_of(job_type: str) -> str:
    """0.39: the lane a job runs on: "fast", "ai", "media" or "main" (the order queued jobs wait in)."""
    if job_type in MEDIA_LANE:
        return "media"
    return "fast" if job_type in FAST_LANE else "ai" if job_type in AI_LANE else "main"


def yield_point(ctx, rest_ids: list[int], db=None, before=None, done: dict | None = None) -> None:
    """``JobContext.yield_point`` for a handler's ``ctx`` (a stand-in context of a test or a direct call never
    steps aside)."""
    if isinstance(ctx, JobContext):
        ctx.yield_point(rest_ids, db, before, done)


def tally(ctx, **counts: int) -> dict[str, int]:
    """``JobContext.tally`` for a handler's ``ctx`` (a stand-in context: this run's counts)."""
    return ctx.tally(**counts) if isinstance(ctx, JobContext) else counts


def rest_only(params: dict, ids: list, key=lambda x: x) -> list:
    """0.43: the items a job that stepped aside had left (``REST_IDS``), in the order the job lists them; all of
    them when it did not step aside."""
    rest = params.get(REST_IDS)
    if rest is None:
        return ids
    keep = set(rest)
    return [x for x in ids if key(x) in keep]


def _put(job_type: str, job_id: int, tier: int | None = None) -> None:
    lane = _lane_queue(job_type)
    if isinstance(lane, PriorityLane):
        if lane is _media_queue:  # 0.90: the media lane tells subtitle jobs from thumbnail jobs (``waiting_other``)
            lane.put(job_id, tier, kind=job_type)
        else:
            lane.put(job_id, tier)
    else:
        lane.put(job_id)


def _lane_queue(job_type: str):
    if job_type in FAST_LANE:
        return _fast_queue
    if job_type in MEDIA_LANE:
        return _media_queue
    return _ai_queue if job_type in AI_LANE else _queue


def _merge_into_queued(db, job_type: str, params: dict) -> int | None:
    keys = MERGE_LISTS[job_type]
    if not params.get(keys[0]):
        return None
    rest = {k: v for k, v in params.items() if k not in keys}
    for job in db.scalars(select(Job).where(Job.type == job_type, Job.status == "queued", Job.retry_of.is_(None))
                          .order_by(Job.id)):
        waiting = json.loads(job.params_json or "{}")
        if not waiting.get(keys[0]) or {k: v for k, v in waiting.items() if k not in keys} != rest:
            continue
        merged = waiting | {k: sorted(set(waiting.get(k) or []) | set(params.get(k) or []))
                            for k in keys if waiting.get(k) or params.get(k)}
        done = db.execute(update(Job).where(Job.id == job.id, Job.status == "queued")
                          .values(params_json=json.dumps(merged, sort_keys=True)))
        if done.rowcount == 1:
            return job.id
    return None


def _mark_queued(db, item_ids: list[int]) -> None:
    """Accepted Dump items leave the Dump list at once (in the transaction that queues their job): the list and
    the count skip status "queued"."""
    if item_ids:
        # never a file in the trash or gone (an accept would pull it out of the trash)
        live = select(Comic.id).where(Comic.trashed.is_(False), Comic.missing.is_(False))
        from .services import dump_cache

        touched = db.execute(select(OrganizeItem.comic_id, OrganizeItem.series_key)
                             .where(OrganizeItem.id.in_(item_ids))).all()  # 0.42: the Dump list patches these
        db.execute(update(OrganizeItem).where(OrganizeItem.id.in_(item_ids),
                                              OrganizeItem.status.not_in(["applied", "trashed"]),
                                              OrganizeItem.comic_id.in_(live))
                   .values(status="queued", message=None)
                   .execution_options(**dump_cache.described(ids=[r[0] for r in touched],
                                                             keys=[r[1] for r in touched if r[1]])))


@contextmanager
def dump_guard(db, comic: Comic) -> Iterator[None]:
    """Short per-comic write of a main-lane job on a comic waiting in the Dump: holds DUMP_LOCK, so an accept
    cannot move the file (and its row) meanwhile. Re-read the comic inside (``_fresh``): it may have left the
    Dump just before. Never around slow work (reading an archive, OCR, ComicVine): that runs before, without the
    lock, and the write checks it is still the same file (``dump_write``). A library comic needs nothing (an
    accept never moves a file into the Dump; "Back to the Dump", services/back_to_dump.py, does, under FILES_LOCK and
    DUMP_LOCK: a job that read a library comic before may then write its result to a row now in the Dump, as it may
    to a row a trash moved meanwhile). Background work: a user's action waiting for the lock goes first
    (locks.background_hold). The session's pending writes are committed first: never wait for the lock with a
    write open (locks.py)."""
    try:
        in_dump = comic.library.is_dump
    except Exception:  # noqa: BLE001 - a row deleted meanwhile: the caller's _fresh notices
        in_dump = False
    if not in_dump:
        yield
        return
    db.commit()
    with locks.background_hold():
        yield


@dataclass(frozen=True)
class FileStamp:
    """What a job saw of a Dump comic before its slow work: where the file was and which bytes (size, mtime).
    ``dump_write`` compares it under the lock: an accept, a trash, a replace or new bytes copied over the file
    meanwhile make the result stale."""

    path: str
    size: int | None
    mtime_ns: int | None


def file_stamp(db, comic: Comic, *, stat: bool = True) -> FileStamp | None:
    """None for a library comic (nothing moves it under a main-lane job: it needs neither the lock nor the check).
    stat=False: the job reads no file of the comic (ComicVine matching), only its place counts. A file already
    gone gives a stamp no later check matches."""
    try:
        if not comic.library.is_dump:
            return None
    except Exception:  # noqa: BLE001 - a row deleted meanwhile: the write's _fresh notices
        return None
    if not stat:
        return FileStamp(comic.path, None, None)
    try:
        st = os.stat(comic.path)
    except OSError:
        return FileStamp(comic.path, -1, -1)
    return FileStamp(comic.path, st.st_size, st.st_mtime_ns)


def _same_file(comic: Comic, stamp: FileStamp) -> bool:
    if comic.missing or comic.trashed or comic.path != stamp.path or not comic.library.is_dump:
        return False
    if stamp.size is None:
        return True
    if stamp.size < 0:
        return False
    try:
        st = os.stat(stamp.path)
    except OSError:
        return False
    return (st.st_size, st.st_mtime_ns) == (stamp.size, stamp.mtime_ns)


@contextmanager
def dump_write(db, comic: Comic, stamp: FileStamp | None) -> Iterator[bool]:
    """The short write after slow work done without DUMP_LOCK (a long OCR per comic under
    the lock would answer the user's Dump edits with 409). Yields whether the result may be written: the row
    re-read (``_fresh``) and, for a Dump comic (``stamp``), the same file at the same place in the Dump, under
    the lock (taken after waiting user actions, held only for this block). False: drop the result (the comic
    keeps its "to do" state and is picked up where it is now). A library comic: no lock, as before."""
    if stamp is None:
        yield _fresh(db, comic)
        return
    db.commit()
    with locks.background_hold():
        yield _fresh(db, comic) and _same_file(comic, stamp)


FILE_NOT_THERE = "The file is missing from disk"
DISK_AWAY = "Left for later, the disk of the library is not there"  # at the end of a job's message (``ctx.away``)


def file_there(ctx, db, comic: Comic, error: BaseException | None = None) -> bool:
    """Whether the comic's file can be read; asked before the read and once more when it failed (``error``). A file
    that is not there says nothing about the comic: nothing is written down about it, so a later run does it. The rest
    of a library whose disk dropped out is left alone by this run; any other file that is gone is a failed item."""
    path, away = comic.path, ctx.away if isinstance(ctx, JobContext) else {}
    if comic.library_id in away:
        return False
    if os.path.exists(path):
        return True
    if not _fresh(db, comic) or comic.missing or comic.trashed:
        return False
    if comic.path != path:  # moved meanwhile: read at its new place; a Dump file whose read failed: ``dump_write``
        return error is None or comic.library.is_dump
    from .services import library_disk

    if library_disk.away(db, comic.library):
        away[comic.library_id] = comic.library.name
        log.warning("Job %s: the disk of the library %s is not there, its files are left for later",
                    getattr(ctx, "job_type", None), comic.library.name)
    else:
        ctx.fail_item(comic.id, FILE_NOT_THERE)
    return False


def files_there(db, ids: list[int]) -> list[int]:
    """Of these comics the ones whose file is there. The scheduler starts no job for the others: it would find nothing
    to read, every few minutes, until a scan marks them missing or their disk is back."""
    paths = dict(db.execute(select(Comic.id, Comic.path).where(Comic.id.in_(ids))).all())
    return [i for i in ids if i in paths and os.path.exists(paths[i])]


def unreadable_skip() -> tuple:
    from .services import unreadable

    return unreadable.readable()


def collected_query():
    """0.45: the comics the automatic ``collected`` job looks at, the one query both the job and the checks that
    queue it use (otherwise most runs find "0 of 0", queued for single issues still "pending", unreadable
    files or switched-off libraries). Collected editions waiting for their contents, readable, in a switched-on
    library that is not of manga or artbooks (``library.settle_collected``), without a hand-entered list or a story
    arc's own .txt list (never overwritten automatically)."""
    return select(Comic).where(
        Comic.missing.is_(False), Comic.format.in_(COLLECTED_FORMATS), Comic.collected_status == "pending",
        *unreadable_skip(), Comic.library_id.not_in(select(Library.id).where(
            Library.enabled.is_(False) | Library.kind.in_((KIND_MANGA, KIND_ARTBOOK)))),
        or_(Comic.collected_source.is_(None), Comic.collected_source != "txt"),
        or_(Comic.locked_fields_json.is_(None), Comic.locked_fields_json.not_like('%"collected"%')))


def collected_ready(db) -> bool:
    """Whether the automatic ``collected`` job has something to read now: a Dump file whose kind is still open (no
    proposal yet, or the AI will be asked) waits, so a magazine, a book, a manga volume or an artbook is never searched
    for collected issues."""
    from .services.dump_kind_check import ai_mode

    mode = ai_mode(db)
    return any(_kind_known(db, comic, mode) for comic in db.scalars(collected_query()))


def _kind_known(db, comic: Comic, mode: str) -> bool:
    from .services.dump_kind_check import awaiting

    if comic.library is None or not comic.library.is_dump:
        return True
    kind = db.scalar(select(Library.kind).join(OrganizeItem, OrganizeItem.library_id == Library.id)
                     .where(OrganizeItem.comic_id == comic.id))
    return kind == KIND_COMIC and not awaiting(db, comic, mode)


def note_unreadable(comic: Comic, error: BaseException, where: str) -> bool:
    """0.39: a job could not read the comic's file: the failure is kept with the file's stamp and the reader
    that failed (services/unreadable.py), so no automatic job reads it again until the file changes or the user
    retries it. Only a failure of reading the file counts (``unreadable.is_read_error``: not a full disk, not a
    busy database, not a file moved away). ``Comic.error`` is not set (the scanner's alone, as before 0.39): the
    comic stays in OPDS, the Dump can accept it. The caller commits."""
    from .services import unreadable

    if not unreadable.is_read_error(error):
        return False
    unreadable.record(comic, error, where=where)
    return True


def queue_dump_analysis(comic_ids: list[int] | None = None) -> int | None:
    """0.32: Dump files without a proposal get one from the ``dump_analyze`` job (the Dump list proposes only the
    newest few itself). ``comic_ids`` None: every such file there is now (startup, scheduler, follow-ups). Not
    queued again for files a waiting or running analysis already covers (the Dump page polls its list): a queued
    one without ids covers every file, a running one without ids the files that were there when it started, one
    with ids those ids. Returns the job id, or None when nothing was queued."""
    from .services.organizer import unproposed_dump_query

    now = time.time()
    for cid, at in list(_analysis_asked.items()):
        if now - at > ANALYSIS_RETRY_AFTER:
            del _analysis_asked[cid]
    with session_scope() as db:
        if comic_ids is None:
            comic_ids = list(db.scalars(unproposed_dump_query(db)))
        wanted = set(comic_ids)
        if not wanted:
            return None
        for job in db.scalars(select(Job).where(Job.type == "dump_analyze", Job.status.in_(["queued", "running"]))):
            params = json.loads(job.params_json or "{}")
            ids = params.get("comic_ids")
            if params.get(REST_IDS) is not None:
                # 0.45: one that stepped aside does only the files it had left (rest_only), not files that came
                # while it waited (a paused full analysis skipped them)
                wanted -= set(params[REST_IDS])
            elif ids:
                wanted -= set(ids)
            elif job.status == "queued":
                return None
            elif job.started_at is not None:
                wanted -= set(db.scalars(select(Comic.id).where(Comic.id.in_(wanted),
                                                                Comic.added_at <= job.started_at)))
            if not wanted:
                return None
    # a file the analysis could not propose (it failed, or skipped it) is not asked for again for an hour: the page
    # polls and the scheduler runs every minute (a job a minute for one broken file otherwise)
    wanted -= set(_analysis_asked)
    if not wanted:
        return None
    _analysis_asked.update(dict.fromkeys(wanted, now))
    return enqueue("dump_analyze", {"comic_ids": sorted(wanted)})


ANALYSIS_RETRY_AFTER = 3600  # seconds before queue_dump_analysis asks again for a file it asked for
_analysis_asked: dict[int, float] = {}  # comic id -> when queue_dump_analysis queued it (memory: a restart asks again)


def _requeue_changed(job_type: str, params: dict, ids: list[int]) -> None:
    """Comics asked for by id (a button) whose Dump file changed or moved while the job read it: asked once more
    (once: a file that keeps changing is left to the next automatic pass)."""
    if ids and params.get("comic_ids") and not params.get("requeued"):
        enqueue(job_type, params | {"comic_ids": sorted(ids), "requeued": True})


def enqueue(job_type: str, params: dict | None = None, *, dedupe: bool = True, retry_of: int | None = None,
            attempt: int = 1, by_owner: bool = False) -> int | None:
    """``by_owner`` (0.43): the user asked for it (an API route), so it runs before background work (tier 2,
    ``tier_for``); a waiting job it joins (dedupe, MERGE_LISTS) moves up with it. While the first-run
    setup is pending (``setup_state``) nothing is queued (None): no scan, no network, no AI before the wizard ends."""
    from . import setup_state
    from .services import job_kills

    if setup_state.pending():
        log.debug("Setup not finished: job %s not queued", job_type)
        return None
    params = params or {}
    if not by_owner and retry_of is None and job_kills.resting(job_type, params):
        log.warning("Job %s not queued: it ended the server %d times in a row; it waits for a retry by hand or a day",
                    job_type, job_kills.KILLS)
        return None
    encoded = json.dumps(params, sort_keys=True)
    created = raised = False
    tier = tier_for(job_type, by_owner)
    with session_scope() as db:
        job_id = None
        if job_type in MERGE_LISTS and retry_of is None:
            job_id = _merge_into_queued(db, job_type, params)
        if job_id is None and dedupe and job_type != "scan_paths":
            job_id = db.scalar(
                select(Job.id).where(Job.type == job_type, Job.status == "queued", Job.params_json == encoded)
            )
        if job_id is None and dedupe and retry_of is None and job_type == "dump_analyze" and not params \
                and not by_owner:  # the user's "every proposal again" gets a whole pass of its own
            job_id = _queued_full_analysis(db)  # a waiting full pass covers a new full request
        if job_id is None:
            job = Job(type=job_type, params_json=encoded, status="queued", retry_of=retry_of, attempt=attempt,
                      priority=tier)
            db.add(job)
            db.flush()
            job_id, created = job.id, True
        else:
            raised = db.execute(update(Job).where(Job.id == job_id, Job.status == "queued",
                                                  or_(Job.priority.is_(None), Job.priority > tier))
                                .values(priority=tier)).rowcount == 1
        if job_type == "dump_apply":  # one transaction with the job row: a hidden item always has a job
            _mark_queued(db, params.get("item_ids") or [])
    if created or raised:
        _put(job_type, job_id, tier)
    return job_id


USER_WAITING = 20  # how many saved pages, or mails to a Kindle, one user may have waiting


def many_waiting(db, job_type: str, user_id: int, *, having: str | None = None) -> bool:
    """This user (``user_id`` in the parameters) has USER_WAITING jobs of the kind waiting already; ``having``: only
    those with this parameter."""
    q = select(func.count(Job.id)).where(Job.type == job_type, Job.status == "queued",
                                         func.json_extract(Job.params_json, "$.user_id") == user_id)
    if having:
        q = q.where(func.json_extract(Job.params_json, f"$.{having}").is_not(None))
    return db.scalar(q) >= USER_WAITING


# 0.40: the final state of a job whose status write failed (database locked past every retry), by job id: the
# lane's retry (_run_guarded -> _run) writes it, instead of finding the row "running" and leaving it so until a
# restart
_unfinished: dict[int, dict] = {}
_crashed: set[int] = set()  # job ids _run_guarded puts back after _run itself failed


def _write_final(job_id: int, final: dict, *, only_running: bool = False) -> None:
    """Writes a job's final state in a session of its own; "database is locked" is tried again after the
    LOCKED_RETRY_DELAYS waits (like ``write_retrying``), then raised. ``only_running``: not over a row something
    else ended meanwhile (a backup restore marks every running job failed)."""
    for delay in (*LOCKED_RETRY_DELAYS, None):
        try:
            with session_scope() as db:
                job = db.get(Job, job_id)
                if job is not None and (not only_running or job.status == "running"):
                    for key, value in final.items():
                        setattr(job, key, value)
            return
        except OperationalError as exc:
            if delay is None or "locked" not in str(exc).lower():
                raise
            log.info("Database busy (%s); writing the end of job %s again in %s s", exc, job_id, delay)
            _stop.wait(delay)


def _settle_orphan(job_id: int) -> None:
    """The lane's retry of a job whose earlier attempt failed outside the handler and left the row "running" with
    nothing running it (not in ``_live``): finished with the result it had, else marked failed."""
    if job_id in _live:
        return
    final = _unfinished.get(job_id)
    if final is None:
        final = {"status": "failed", "finished_at": utcnow(),
                 "message": "Stopped before its result could be saved (the database was busy)"}
    _write_final(job_id, final, only_running=True)
    _unfinished.pop(job_id, None)
    log.info("Job %s: final state written by the retry (%s)", job_id, final["status"])
    if final["status"] == "queued":  # 0.43: a job that stepped aside goes back on its lane
        with session_scope() as db:
            job = db.get(Job, job_id)
            if job is not None and job.status == "queued":
                _put(job.type, job.id, job.priority or tier_for(job.type))


def _hand_to_main(job_id: int) -> bool:
    """0.45: a fast-lane trash job while the main lane changes files (FILES_LOCK taken): it is not run on the fast
    lane (accepts would wait behind it) but goes to the main lane's tier 1, where it runs after that job, as
    before 0.45. False when the job is not queued any more."""
    with session_scope() as db:
        moved = db.execute(update(Job).where(Job.id == job_id, Job.status == "queued")
                           .values(priority=TIER_FILES, message=WAITING_FOR_FILES))
    if moved.rowcount != 1:
        return False
    _queue.put(job_id, TIER_FILES)
    log.info("Job %s waits for a file-changing job on the main lane; it runs there next", job_id)
    return True


def _run(job_id: int, fast: bool = False) -> None:
    """``fast``: called by the fast lane's worker (a trash job then never waits for FILES_LOCK there)."""
    files_held = False
    if fast:
        with session_scope() as db:
            peek = db.scalar(select(Job.type).where(Job.id == job_id, Job.status == "queued"))
        if peek in FAST_FILE_JOBS:
            if not locks.FILES_LOCK.acquire(blocking=False):
                _hand_to_main(job_id)
                return
            files_held = True
    try:
        _run_claimed(job_id, files_held)
    finally:
        if files_held:
            locks.FILES_LOCK.release()


def _run_claimed(job_id: int, files_held: bool) -> None:
    job_type = None
    with session_scope() as db:
        # claim first, read the params after: a scan_paths merge (enqueue) only writes into a job still queued
        claimed = db.execute(update(Job).where(Job.id == job_id, Job.status == "queued")
                             .values(status="running", started_at=utcnow()))
        if claimed.rowcount == 1:
            job = db.get(Job, job_id)
            db.refresh(job)
            job_type, params = job.type, json.loads(job.params_json or "{}")
            tier = job.priority or tier_for(job_type)
    if job_type is None:  # not queued: done, running, or left "running" by an earlier attempt that failed
        if job_id in _crashed:
            _settle_orphan(job_id)  # raises when the database is still locked: the lane tries again
        _crashed.discard(job_id)
        return
    _crashed.discard(job_id)
    ctx = JobContext(job_id, job_type, tier)
    if isinstance(params, dict) and isinstance(params.get(FAILED_BEFORE), list):
        ctx.failed = list(params[FAILED_BEFORE])  # 0.45: the failures of the runs before it stepped aside
    if isinstance(params, dict) and isinstance(params.get(DONE_BEFORE), dict):
        ctx.done_before = dict(params[DONE_BEFORE])  # 0.46
    if job_type in FILES_EXCLUSIVE and not files_held:
        # 0.45: never beside the other lane's file-changing job (FILES_LOCK before DUMP_LOCK, always)
        if not locks.FILES_LOCK.acquire(blocking=False):
            ctx.update(message=WAITING_FOR_FILES)
            locks.FILES_LOCK.acquire()
            ctx.update(message="")
        try:
            _run_claimed_files(job_id, job_type, params, tier, ctx)
        finally:
            locks.FILES_LOCK.release()
        return
    _run_claimed_files(job_id, job_type, params, tier, ctx)


def _run_claimed_files(job_id: int, job_type: str, params, tier: int, ctx: "JobContext") -> None:
    status, message = "done", None
    stepped_aside: dict | None = None  # 0.43: the params it goes back to the queue with (JobYielded)
    yielded_why = PAUSED  # 0.51: or PAUSED_BACKGROUND (the user's pause)
    source = iostats.set_source(job_type)  # disk access is accounted to this job
    exclusive = job_type in DUMP_EXCLUSIVE
    owner = job_type in OWNER_JOBS
    if exclusive and not owner:
        locks.yield_to_owners()  # an accept or the user's Dump edits waiting for the lock go first
    if exclusive and not DUMP_LOCK.acquire(blocking=False):
        ctx.update(message=WAITING_FOR_DUMP)  # the other lane is in the middle of it: shown in the jobs dock
        if owner:
            locks.acquire_for_owner()
        else:
            locks.yield_to_owners()
            DUMP_LOCK.acquire()
        ctx.update(message="")
        try:
            still = _still_running(job_id)
        except Exception:  # 0.40: a locked database here must not keep the Dump lock and the job's live state
            DUMP_LOCK.release()
            iostats.reset_source(source)
            _live.pop(job_id, None)
            # 0.45: the handler never ran: the lane's retry (_settle_orphan) puts it back in the
            # queue instead of marking it failed
            _unfinished[job_id] = {"status": "queued", "started_at": None, "message": None}
            raise
        if not still:
            # the job it waited for ended it: a restore marks every queued/running job failed and puts the
            # accepted Dump items back in the list, so running now would move files by the backup's proposals
            DUMP_LOCK.release()
            iostats.reset_source(source)
            _live.pop(job_id, None)
            log.info("Job %s (%s) was ended while it waited for the Dump; not run", job_id, job_type)
            return
    try:
        fn = HANDLERS.get(job_type)
        if fn is None:
            raise RuntimeError(f"Unknown job type: {job_type}")
        from .services import ai_usage

        from . import audit

        who = f"job {job_type}#{job_id}" + (f" for {params['by']}" if isinstance(params, dict) and params.get("by") else "")
        from contextlib import nullcontext

        from .services import dump_cache

        # 0.41: proposals and bookkeeping of background jobs do not make every Dump poll regroup (dump_cache)
        background = dump_cache.background_writes() if job_type in dump_cache.BACKGROUND_JOBS else nullcontext()
        # 0.45: a trash job waits for a Dump held by a long job once, not once per Dump file (locks.short_patience)
        patience = locks.short_patience() if job_type in FAST_FILE_JOBS else nullcontext()
        _current.ctx = ctx  # 0.90: retry_wait asks it whether to step aside
        try:
            with ai_usage.context(job=job_type), audit.actor(who), background, patience:  # AI calls counted; moves logged
                message = fn(ctx, params)
        finally:
            _current.ctx = None
        if is_stopped_result(message):  # 0.90: ended early (a service cannot be asked, or stopped by someone)
            status, message = STOPPED, str(message)
        if ctx.away:
            message = f"{message}. {DISK_AWAY}: {', '.join(sorted(ctx.away.values()))}"
    except JobStopped as exc:  # 0.90: the user's "Stop": what was done stays, not resumed after a restart
        status, message = STOPPED, str(exc)[:1000]
        log.info("Job %s (%s) stopped by the owner", job_id, job_type)
    except JobYielded as exc:
        if stop_pending(job_id):  # 0.90: stepped aside (an app stop) after the user's "Stop": stopped all the same
            status, message = STOPPED, STOPPED_BY_OWNER
        else:
            stepped_aside = {k: v for k, v in params.items() if k not in (REST_IDS, FAILED_BEFORE, DONE_BEFORE)} \
                | exc.params
            if ctx.failed:  # 0.45: carried over to the next run, so the end result still lists them (retry)
                stepped_aside[FAILED_BEFORE] = ctx.failed
            yielded_why = exc.message
            log.info("Job %s (%s) stepped aside (%s); %s items left", job_id, job_type, exc.message,
                     len(exc.params.get(REST_IDS) or []))
    except JobRefused as exc:
        log.info("Job %s (%s) refused: %s", job_id, job_type, exc)
        status, message = "failed", str(exc)[:1000]
    except Exception as exc:  # noqa: BLE001
        log.exception("Job %s (%s) failed", job_id, job_type)
        status, message = "failed", str(exc)[:1000]
    finally:
        if exclusive:
            DUMP_LOCK.release()
        iostats.reset_source(source)
        state = _live.pop(job_id, {})
        from .services import job_eta, job_kills

        job_eta.forget(job_id)
        if stepped_aside is not None:
            # back in the queue, same row and id: the head of its tier (it was the oldest one of its tier when it
            # started); only over a row still "running" (a restore that ended it meanwhile wins)
            final = {"status": "queued", "params_json": json.dumps(stepped_aside, sort_keys=True),
                     "message": yielded_why, "progress": 0, "total": 0,
                     "result_json": json.dumps({"failed": ctx.failed}) if ctx.failed else None}
        else:
            result = ({"failed": ctx.failed} if ctx.failed else {}) | ctx.result_extra
            final = {"status": status, "result_json": json.dumps(result) if result else None,
                     "message": message or state.get("message"), "progress": state.get("progress", 0),
                     "total": state.get("total", 0), "finished_at": utcnow()}
        _unfinished[job_id] = final  # kept for the lane's retry until it is written (_settle_orphan)
        _write_final(job_id, final, only_running=stepped_aside is not None)
        _unfinished.pop(job_id, None)
        job_kills.ended(job_type, params)
        with _stop_lock:
            _stop_requests.discard(job_id)
    if stepped_aside is not None and _still_queued(job_id):
        # 0.90: background media work that stepped aside waits behind the subtitle job it made way for, whatever its
        # tier (same tier and an older id would take it first again: a loop); the row keeps its tier
        _put(job_type, job_id, TIER_BACKGROUND if job_type in BACKGROUND_MEDIA_JOBS else tier)


def _still_queued(job_id: int) -> bool:
    with session_scope() as db:
        job = db.get(Job, job_id)
        return job is not None and job.status == "queued"


def _still_running(job_id: int) -> bool:
    with session_scope() as db:
        job = db.get(Job, job_id)
        return job is not None and job.status == "running"


CRASH_PAUSE = 5.0  # seconds a lane waits before it tries a job again after _run itself failed


def _run_guarded(job_id: int, lane: "queue.Queue[int]") -> None:
    """A lane outlives a failure of _run outside the handler (the claim or the final status write met a database
    locked for longer than busy_timeout, more likely now that two lanes write): the job goes back on its lane
    after a pause. A dead lane would leave the job queued forever and, on the fast lane, every accepted item
    hidden until a restart (later accepts merge into the queued job)."""
    name = "fast" if lane is _fast_queue else "ai" if lane is _ai_queue else "media" if lane is _media_queue else "main"
    # The row stays queued across a restart. Wait without a DB transaction or a file lock.
    while not maintenance_mode.enter(name):
        _beats[name] = time.time()
        if _stop.wait(0.25):
            return
    _running[name] = job_id
    try:
        _run(job_id, fast=lane is _fast_queue)
    except Exception:
        log.exception("Job %s could not be run; trying again in %.0f s", job_id, CRASH_PAUSE)
        _crashed.add(job_id)  # 0.40: a row left "running" by the failure is settled by the retry
        if not _stop.wait(CRASH_PAUSE):
            lane.put(job_id)
    finally:
        _running.pop(name, None)
        maintenance_mode.leave(name)
        _beats[name] = time.time()


# 0.51: queued jobs a lane took while background work was paused (``pausable``): job id -> (type, tier). They stay
# "queued" in the database (a restart puts them on their lane again, where they are held again while the pause
# lasts) and go back on their lane, in id order, when it is over (``release_held``)
_held: dict[int, tuple[str, int]] = {}
_held_lock = threading.Lock()


def _hold(job_id: int) -> bool:
    """0.51: called by a lane for the job it just took: True when it is background work and the user paused it (the
    job is kept aside, not run). One database read, only while a pause runs."""
    if not background_paused():
        return False
    with session_scope() as db:
        row = db.execute(select(Job.type, Job.priority, Job.status).where(Job.id == job_id)).first()
    if row is None or row.status != "queued":
        return False  # done or running already: the lane's _run sees that
    tier = row.priority or tier_for(row.type)
    if not pausable(row.type, tier):
        return False
    with _held_lock:
        _held[job_id] = (row.type, tier)
    return True


def is_held(job_id: int) -> bool:
    """0.51: the job waits for the end of the user's pause (the jobs dock says "paused")."""
    with _held_lock:
        return job_id in _held


def release_held(force: bool = False) -> int:
    """0.51: once the pause is over (or ``force``: "Resume now"), the held jobs go back on their lanes, oldest first.
    Returns how many."""
    with _held_lock:
        if not _held:
            return 0
    if not force and background_paused():
        return 0
    with _held_lock:
        held = sorted(_held.items())
        _held.clear()
    for job_id, (job_type, tier) in held:
        _put(job_type, job_id, tier)
    log.info("Background work resumed: %d held job(s) back on their lanes", len(held))
    return len(held)


def _take(lane, name: str) -> int | None:
    """One look at a lane's queue (1 s): the job to run, or None (nothing, or a job held for the user's pause)."""
    _beats[name] = time.time()
    release_held()
    try:
        job_id = lane.get(timeout=1)
    except queue.Empty:
        return None
    try:
        if _hold(job_id):
            return None
    except Exception:  # noqa: BLE001 - a busy database: run it as before the pause existed rather than lose it
        log.exception("Could not check whether job %s waits for the pause", job_id)
    return job_id


def _worker() -> None:
    while not _stop.is_set():
        job_id = _take(_queue, "main")
        if job_id is not None:
            _run_guarded(job_id, _queue)


def _ai_worker() -> None:
    """The AI_LANE worker: one AI job at a time (a local model serves one request at a time anyway)."""
    while not _stop.is_set():
        job_id = _take(_ai_queue, "ai")
        if job_id is not None:
            _run_guarded(job_id, _ai_queue)


def _media_worker() -> None:
    """The MEDIA_LANE worker: one Whisper transcription at a time."""
    while not _stop.is_set():
        job_id = _take(_media_queue, "media")
        if job_id is not None:
            _run_guarded(job_id, _media_queue)


def _fast_worker() -> None:
    """The FAST_LANE worker; when it has been idle for FOLLOW_UP_QUIET it queues the work that follows a burst
    of accepts (run_pending_follow_up)."""
    while not _stop.is_set():
        _beats["fast"] = time.time()
        try:
            job_id = _fast_queue.get(timeout=1)
        except queue.Empty:
            if not maintenance_mode.enter("follow_up"):
                continue
            try:
                run_pending_follow_up()
            except Exception:
                log.exception("Queueing the follow-up jobs failed")
            finally:
                maintenance_mode.leave("follow_up")
            continue
        _run_guarded(job_id, _fast_queue)


# A burst of accepts gets the follow-up chain (proposals of the other Dump files, duplicates, tag suggestions,
# page previews, ...) once, when no accept came for this long, instead of after every single one.
FOLLOW_UP_QUIET = 15.0
FOLLOW_UP_RETRY = 30.0  # seconds before a failed queueing of the follow-up is tried again
FOLLOW_UP_PENDING = "_follow_up_pending"  # setting: a restart inside the quiet period still runs it
_follow_up_due: float | None = None
# 0.46: the comics the accepts of the burst filed (None: unknown, a full pass); kept in FOLLOW_UP_PENDING
# as a list (True = a full pass, as before 0.46)
_follow_up_accepted: set[int] | None = set()


def request_follow_up(db, comic_ids=None) -> None:
    """Called by an accept (fast lane) instead of _follow_up: (re)starts the quiet period. Commits ``db``.
    ``comic_ids`` (0.46): the comics the accept filed; the follow-up then re-proposes only the Dump files
    they may change (``organizer.reproposal_ids``). None: a full pass."""
    global _follow_up_due, _follow_up_accepted
    if comic_ids is None:
        _follow_up_accepted = None
    elif _follow_up_accepted is not None:
        _follow_up_accepted |= {int(i) for i in comic_ids}
    settings_store.set_setting(db, FOLLOW_UP_PENDING,
                               sorted(_follow_up_accepted) if _follow_up_accepted is not None else True)
    db.commit()
    _follow_up_due = time.monotonic() + FOLLOW_UP_QUIET


def run_pending_follow_up(force: bool = False) -> bool:
    """Queues the follow-up jobs once the quiet period after the last accept is over (``force``: now). Runs on
    the fast lane's thread, the one that requests it, so the two never race. Returns whether it ran."""
    global _follow_up_due
    if _follow_up_due is None or (not force and time.monotonic() < _follow_up_due):
        return False
    global _follow_up_accepted
    _follow_up_due = None
    accepted, _follow_up_accepted = _follow_up_accepted, set()
    try:
        with session_scope() as db:
            _follow_up(db, accepted=sorted(accepted) if accepted is not None else None)
            settings_store.set_setting(db, FOLLOW_UP_PENDING, False)
    except Exception:
        if accepted is None or _follow_up_accepted is None:
            _follow_up_accepted = None
        else:
            _follow_up_accepted |= accepted
        # e.g. "database is locked": tried again shortly instead of only at the next start
        _follow_up_due = time.monotonic() + FOLLOW_UP_RETRY
        raise
    return True


# 0.70: with "After a Dump accept: run follow-up jobs" (setting dump_accept_follow_up) off, an accept only
# files the comic: the follow-up it would request waits in this setting (a list of the filed comic ids, True = a full
# pass) until the night (the scheduler's first background pass in HELD_FOLLOW_UP_HOUR, local time) or the user's
# "Run them now" (POST /admin/follow-up/run; also when the setting is switched back on)
HELD_FOLLOW_UP = "_follow_up_held"
HELD_FOLLOW_UP_HOUR = 3
# when the follow-up was first held (local ISO time): it runs at the first tick from the next
# HELD_FOLLOW_UP_HOUR on, also when the app was down during that hour (it waited another day before)
HELD_FOLLOW_UP_SINCE = "_follow_up_held_since"
# its own lock: the held jobs' ``_held_lock`` is taken by every lane each second (``release_held``) and by
# ``stop_job`` inside an open write; this one is held across settings reads, writes and a commit
_held_follow_up_lock = threading.Lock()


def follow_up_on(db) -> bool:
    return settings_store.get_setting(db, "dump_accept_follow_up") is not False


def hold_follow_up(db, comic_ids) -> None:
    """Keeps the accepted comics for the held follow-up. Commits ``db``."""
    with _held_follow_up_lock:
        held = settings_store.get_setting(db, HELD_FOLLOW_UP)
        if held is not True:
            ids = set(held) if isinstance(held, list) else set()
            held = sorted(ids | {int(i) for i in comic_ids}) if comic_ids is not None else True
        settings_store.set_setting(db, HELD_FOLLOW_UP, held)
        if not settings_store.get_setting(db, HELD_FOLLOW_UP_SINCE):
            settings_store.set_setting(db, HELD_FOLLOW_UP_SINCE, datetime.now().isoformat())
        db.commit()


def held_follow_up_info(db) -> dict | None:
    """{"comics": how many accepted comics wait (None: a full pass), "hour"} or None when nothing waits."""
    held = settings_store.get_setting(db, HELD_FOLLOW_UP)
    if not held:
        return None
    return {"comics": len(held) if isinstance(held, list) else None, "hour": HELD_FOLLOW_UP_HOUR}


def run_held_follow_up(db) -> bool:
    """Queues the held follow-up now (``_follow_up`` with the accepted comics). Returns whether anything waited."""
    with _held_follow_up_lock:
        held = settings_store.get_setting(db, HELD_FOLLOW_UP)
        if not held:
            return False
        settings_store.set_setting(db, HELD_FOLLOW_UP, False)
        settings_store.set_setting(db, HELD_FOLLOW_UP_SINCE, None)
        db.commit()
    try:
        _follow_up(db, accepted=held if isinstance(held, list) else None)
    except Exception:
        hold_follow_up(db, held if isinstance(held, list) else None)  # tried again at the next chance
        raise
    log.info("Follow-up of %s accepted Dump file(s) queued (held while follow-up jobs after accepts were off)",
             len(held) if isinstance(held, list) else "all")
    return True


def held_follow_up_due(since: str | None, now: datetime) -> bool:
    """In HELD_FOLLOW_UP_HOUR, or past the first HELD_FOLLOW_UP_HOUR after ``since`` (the app was down
    then). No ``since`` (held by an older version): the hour only, as before."""
    if now.hour == HELD_FOLLOW_UP_HOUR:
        return True
    try:
        start = datetime.fromisoformat(since) if since else None
    except (TypeError, ValueError):
        start = None
    if start is None:
        return False
    due = start.replace(hour=HELD_FOLLOW_UP_HOUR, minute=0, second=0, microsecond=0)
    if due <= start:
        due += timedelta(days=1)
    return now >= due


def first_night_due(since: str | None, now: datetime) -> bool:
    """The first HELD_FOLLOW_UP_HOUR (3:00) strictly after ``since`` has come (also when the app
    was down then). Unlike ``held_follow_up_due`` the hour itself does not count by its own: the setup wizard's
    "scan tonight" chosen at 3:20 waits for the next night instead of scanning at once. No readable ``since``: the hour
    only, as ``held_follow_up_due`` does."""
    try:
        start = datetime.fromisoformat(since) if since else None
    except (TypeError, ValueError):
        start = None
    if start is None:
        return now.hour == HELD_FOLLOW_UP_HOUR
    due = start.replace(hour=HELD_FOLLOW_UP_HOUR, minute=0, second=0, microsecond=0)
    if due <= start:
        due += timedelta(days=1)
    return now >= due


def _held_follow_up_at_night() -> None:
    with session_scope() as db:
        if settings_store.get_setting(db, HELD_FOLLOW_UP) and \
                held_follow_up_due(settings_store.get_setting(db, HELD_FOLLOW_UP_SINCE), datetime.now()):
            run_held_follow_up(db)


RELEASED_STOPPED = "Accepting stopped before this file was moved; accept it again."
RELEASED_RESTART = "Accepting was interrupted by an application restart; accept it again."


def release_items(message: str, item_ids: list[int] | None = None, *, job_id: int | None = None) -> int:
    """Dump items marked "queued" that no queued or running dump_apply job lists any more go back to the Dump
    list as "error" with ``message`` (a job that stopped early, a restart, a restored backup). ``item_ids``: only
    these; ``job_id``: a job about to end, which no longer counts. One statement, so an accept queued at the same
    moment is never caught in between. Returns how many came back."""
    sql = ("UPDATE organize_items SET status = 'error', message = :message WHERE status = 'queued'"
           + (" AND id IN :ids" if item_ids is not None else "")
           + " AND id NOT IN (SELECT CAST(each.value AS INTEGER) FROM jobs, json_each(jobs.params_json, '$.item_ids')"
             " AS each WHERE jobs.type = 'dump_apply' AND jobs.status IN ('queued', 'running') AND jobs.id != :job)")
    stmt = text(sql)
    values: dict = {"message": message, "job": job_id or 0}
    if item_ids is not None:
        if not item_ids:
            return 0
        stmt = stmt.bindparams(bindparam("ids", expanding=True))
        values["ids"] = list(item_ids)
    with session_scope() as db:
        if db.scalar(select(OrganizeItem.id).where(OrganizeItem.status == "queued").limit(1)) is None:
            return 0  # the usual case (the scheduler asks every minute): no write at all
        count = db.execute(stmt, values).rowcount
    if count:
        log.info("%d accepted Dump file(s) back in the Dump list: %s", count, message)
    return count


SCHEDULED_RETRY_SECONDS = 6 * 3600  # a condition job (backup due, trash expired) is started at most this often
_last_scheduled: dict[str, float] = {}


def _schedule(job_type: str, params: dict | None = None) -> int | None:
    """Enqueues a job the scheduler starts because a condition holds (backup due, expired trash). A job that
    fails leaves the condition in place: without this pause it would run (and fail, touching the disks) again
    on every tick, every minute. Returns the job id, or None while the pause lasts."""
    now = time.time()
    if now - _last_scheduled.get(job_type, 0.0) < SCHEDULED_RETRY_SECONDS:
        return None
    _last_scheduled[job_type] = now
    return enqueue(job_type, params)


_last_daily: dict[str, float] = {}  # 0.51: the scheduler's once-a-day passes (memory, as before: a start runs them)


def _queue_background_passes() -> None:
    """The scheduler's background passes (0.51: one function, skipped while the user paused background work; their
    due marks are not moved meanwhile, so each one runs at the first tick after the pause: deferred, never skipped).
    Each on its own (``_step``)."""
    from .services import ai_failures

    _step(ai_failures.recheck)  # items the AI could not answer twice: their data changed, or their month is over
    _step(queue_dump_analysis)  # 0.32: Dump files without a proposal (a queued or running analysis: nothing)
    _step(_queue_full_analysis)  # 0.46: once a day every proposal again (accepts refresh only their neighbours)
    _step(queue_cover_sizes)  # 0.36: cover sizes the duplicates and Dump pages showed as unknown
    _step(_queue_fill_after_ban)  # 0.46: the web check after a ComicVine key block, waiting for the next day
    _step(_queue_run_checks)  # 0.50: the AI run checks after a budget wait, the library series pass
    _step(_queue_cv_pending)  # 0.46: comics the AI fill left open for ComicVine, one small run an hour
    _step(_queue_book_classify)  # 0.53: books without a type / AI tags, at most one run an hour
    _step(_queue_isbn_lookup)  # 0.56: books with an ISBN not looked up online yet, at most one run an hour
    _step(_queue_dump_kind_check)  # 1.4: ComicVine / the AI on Dump files whose kind is open, at most one run an hour
    _step(_queue_audiobook_covers)  # audiobooks without a cover, at most every 10 minutes
    _step(_queue_series_describe)  # 0.53: the bulk series descriptions the user started, day by day
    _step(_queue_author_bio)  # 0.56: author notes for book authors, within the daily cap
    _step(_queue_video_categories)  # video courses a stopped run left without an answer, at most one run an hour
    _step(_held_follow_up_at_night)  # 0.70: accepts made with "run follow-up jobs" off
    if time.time() - _last_daily.get("fulltext", 0.0) > FULLTEXT_EVERY:  # 0.56: books new or changed since
        _last_daily["fulltext"] = time.time()
        _step(_queue_fulltext)
        _step(_queue_book_quality)  # 0.59: quality versions not measured on their file as it is now (database only)
    if time.time() - _last_daily.get("volumes", 0.0) > 86400:  # once a day: series not checked for a week
        _last_daily["volumes"] = time.time()
        _step(_queue_new_volumes)
    _step(_queue_in_place_checks)  # in-place libraries without change events: the stat-only check when due
    if time.time() - _last_daily.get("disk_cleanup", 0.0) > 86400:  # once a day: junk, leftovers, empty folders
        _last_daily["disk_cleanup"] = time.time()
        _step(_auto_disk_cleanup)


def _queue_full_analysis() -> None:
    with session_scope() as db:
        if not _full_analysis_due(db):
            return
        settings_store.set_setting(db, DUMP_FULL_AT, datetime.now().isoformat())
    enqueue("dump_analyze")


def _queue_new_volumes() -> None:
    if new_volumes_due():
        enqueue("check_new_volumes")


def _queue_in_place_checks() -> None:
    """In-place libraries whose file system gives no change events (services/change_detect.py): one stat-only scan
    every ``in_place_check_hours`` and once at night (the scan job's own unmounted guard applies)."""
    from .services.change_detect import queue_due

    with session_scope() as db:
        if settings_store.get_setting(db, SCAN_TONIGHT):
            return
        ids = queue_due(db)
    if ids:
        log.info("In-place libraries: scheduled check of %d librar%s", len(ids), "y" if len(ids) == 1 else "ies")


_paused_noted = False


def _background_tick() -> bool:
    """0.51: the scheduler's background part of a tick: the held jobs go back on their lanes once the user's pause is
    over, and the background passes run, except while it lasts. Returns whether they ran."""
    global _paused_noted
    release_held()
    if background_paused():
        if not _paused_noted:
            log.info("Background work paused by the owner: the scheduler's background passes wait")
        _paused_noted = True
        return False
    _paused_noted = False
    _queue_background_passes()
    return True


def _step(action) -> None:
    """One step of a scheduler tick, on its own: when it fails, the others still run. (One bad row or setting ended
    every tick at the same place: the steps after it, the clean-up of old jobs included, never ran again.)"""
    try:
        action()
    except Exception:  # noqa: BLE001
        log.exception("Scheduler step %s failed", getattr(action, "__name__", action))


def _scheduler() -> None:
    last_cache_expiry = last_chatgpt_check = 0.0
    from . import setup_state
    from .services import db_statistics, update_check

    def expire_caches() -> None:
        """Once a day: cache folders unused for N days."""
        nonlocal last_cache_expiry
        if time.time() - last_cache_expiry <= 86400:
            return
        from .services.pages import expire_unused

        last_cache_expiry = time.time()
        _step(_prune_cv_cache)  # database bookkeeping, also while background work is paused
        removed = expire_unused(int(settings_store.read("cache_expire_days") or 0))
        if removed:
            log.info("Cache: removed %s folder(s) unused for a while", removed)

    def check_chatgpt() -> None:
        """Keeps the ChatGPT session alive, notices a revoked one."""
        nonlocal last_chatgpt_check
        if time.time() - last_chatgpt_check > 6 * 3600:
            last_chatgpt_check = time.time()
            chatgpt_keep_alive()

    while not _stop.wait(60):
        if setup_state.pending():  # nothing until the setup wizard ends (no network, no library)
            continue
        if not maintenance_mode.enter("scheduler"):
            continue
        try:
            for step in (
                _scan_tonight,  # the wizard's "scan tonight"
                expire_caches, _backup_when_due, _purge_when_due, _forget_when_due, resume_deferred,
                _read_finished_copies,
                _release_left_items,
                _queue_dump_actions,  # the same for the user's stored Dump edits (a queued job is not added twice)
                _queue_unzip,  # 0.31: Dump ZIPs holding comics or books
                link_book_authors,  # 0.56: author links of books changed since the last tick
                db_statistics.keep_up,  # the figures SQLite chooses an index by, again when the library has grown
                _background_tick,  # 0.51: deferred while the user paused background work
                update_check.run_if_due,  # 1.3: once a day, the latest release of the app (setting update_check)
                check_chatgpt, _forget_old_rows,
            ):
                _step(step)
        finally:
            maintenance_mode.leave("scheduler")


def _backup_when_due() -> None:
    with session_scope() as db:
        days = int(settings_store.get_setting(db, "auto_backup_days") or 0)
        last = settings_store.get_setting(db, "last_backup_at")
    if days > 0 and (last is None or datetime.fromisoformat(last) < datetime.now() - timedelta(days=days)):
        _schedule("backup", {"label": "auto"})


def _purge_when_due() -> None:
    from .services.trash import has_expired

    with session_scope() as db:
        expired = has_expired(db)
    if expired:
        _schedule("trash_purge")


def _forget_when_due() -> None:
    from .services.maintenance import has_expired_missing

    with session_scope() as db:
        stale = has_expired_missing(db, int(settings_store.get_setting(db, "forget_missing_after_days") or 0))
    if stale:
        _schedule("forget_missing")


def _release_left_items() -> None:
    """Safety net: an accepted file is never hidden without a job."""
    release_items(RELEASED_STOPPED)


def _forget_old_rows() -> None:
    """Old finished jobs and expired sign-in sessions."""
    with session_scope() as db:
        cutoff = utcnow() - timedelta(days=14)
        for job in db.scalars(select(Job).where(Job.finished_at < cutoff)):
            db.delete(job)
        for sess in db.scalars(select(AuthSession).where(AuthSession.expires_at < utcnow())):
            db.delete(sess)


SCAN_TONIGHT = "_setup_scan_tonight"  # setting: the time the wizard ended with "scan tonight" (local ISO time)


def _scan_tonight() -> None:
    """The setup wizard's "scan the existing files tonight": one full scan at the first tick from the next
    HELD_FOLLOW_UP_HOUR (3:00) on, also when the app was down then."""
    with session_scope() as db:
        since = settings_store.get_setting(db, SCAN_TONIGHT)
        if not since or not first_night_due(since, datetime.now()):
            return
    log.info("Scanning the libraries (chosen in the setup wizard: tonight)")
    if enqueue("scan") is not None:  # leave it due for the next tick if the queue is unavailable
        with session_scope() as db:
            if settings_store.get_setting(db, SCAN_TONIGHT) == since:
                settings_store.set_setting(db, SCAN_TONIGHT, None)


def _prune_cv_cache() -> None:
    """Once a day, ComicVine answers older than ``maintenance.CV_CACHE_DAYS`` leave the database (only
    the manual "Clean up database" dropped them before). ``ai_usage`` is kept on purpose (the cost report)."""
    from .services.maintenance import CV_CACHE_DAYS, prune_cv_cache

    try:
        with session_scope() as db:
            removed = prune_cv_cache(db)
    except Exception:  # noqa: BLE001 - tried again the next day; never stops the tick
        log.exception("Pruning the ComicVine cache failed")
        return
    if removed:
        log.info("ComicVine cache: removed %d answer(s) older than %d days", removed, CV_CACHE_DAYS)


def _queue_run_checks() -> None:
    from .services.run_check import queue_if_due

    queue_if_due()


def _queue_fill_after_ban() -> None:
    from .services.fill_after_ban import queue_if_due

    queue_if_due()


def _queue_series_describe() -> None:
    from .services.series_describe import queue_if_due

    queue_if_due()


def _queue_author_bio() -> None:
    from .services.author_bio import queue_if_due

    queue_if_due()


def _queue_video_categories() -> None:
    from .services.video_category_ai import queue_if_due

    queue_if_due()


def link_book_authors() -> int:
    """0.56: books whose author links may have changed (``Comic.authors_dirty``) are linked again (database only,
    milliseconds per book; also while background work is paused: it is bookkeeping, not work)."""
    from .services import book_authors

    with session_scope() as db:
        return book_authors.sync_all(db)


def _queue_book_classify() -> None:
    from .services.book_classify import queue_if_due

    queue_if_due()


FULLTEXT_EVERY = 300  # 0.56: seconds between two looks for books the full-text index has not read (no disk)


def _queue_fulltext() -> None:
    from .services.fulltext import queue_if_due

    try:
        queue_if_due()
    except Exception:  # noqa: BLE001 - the index file unreadable or locked: the next look tries again
        log.exception("Full-text index: cannot look for books to index")


def _queue_book_quality() -> None:
    from .services.book_versions import queue_if_due

    try:
        queue_if_due()
    except Exception:  # noqa: BLE001 - the next look tries again
        log.exception("Book versions: cannot look for files to measure")


def _queue_isbn_lookup() -> None:
    from .services.isbn_lookup import queue_if_due

    queue_if_due()


def _queue_dump_kind_check() -> None:
    from .services.dump_kind_check import queue_if_due

    try:
        queue_if_due()
    except Exception:  # noqa: BLE001 - the next tick looks again
        log.exception("Dump kinds: cannot look for Dump files to check")


def _queue_audiobook_covers() -> None:
    from .services.audiobook_covers import queue_if_due

    try:
        queue_if_due()
    except Exception:  # noqa: BLE001 - the next tick looks again
        log.exception("Audiobook covers: cannot look for audiobooks without a cover")


def _queue_cv_pending() -> None:
    from .services.cv_pending import queue_if_due

    queue_if_due()


def _read_finished_copies() -> None:
    """Files a scan left alone while they were being copied (scanner.copies_done): read now that they are whole."""
    from .services.scanner import copies_done

    done = copies_done()
    if done:
        log.info("%d file(s) finished copying; reading them", len(done))
        enqueue("scan_paths", {"paths": done})


def _auto_disk_cleanup() -> None:
    """The daily cleanup (setting auto_disk_cleanup): a job only when the scan finds something to do."""
    from .services import disk_cleanup
    from .services.reorganize import plan

    with session_scope() as db:
        if not settings_store.get_setting(db, "auto_disk_cleanup"):
            return
        move = bool(settings_store.get_setting(db, "auto_tidy_folders"))
        due = disk_cleanup.found_anything(disk_cleanup.scan(db)) or (move and bool(plan(db)))
    if due:
        _schedule("disk_cleanup", {"move_files": move, "auto": True})


RESUME_MIN_WAIT = 600  # seconds a job stopped by the ComicVine limit waits at least


def defer_for_comicvine(db, job_type: str, params: dict) -> str:
    """A job stopped by the ComicVine limit continues by itself when the pause is over (the scheduler enqueues
    it again). Written through the job's own session. Returns the note for the job's result."""
    from .services.comicvine import paused_until

    paused = paused_until()
    # at least RESUME_MIN_WAIT: a budget pause ends when the oldest request of the hour drops out, which after a
    # burst would resume the job for a handful of requests every minute (a "Stopped" job row each time)
    after = max(paused or 0, time.time() + RESUME_MIN_WAIT)
    items = [i for i in settings_store.get_setting(db, "_cv_deferred") or []
             if not (i.get("type") == job_type and i.get("params") == params)]
    item = {"type": job_type, "params": params, "after": after, "paused_until": paused}
    settings_store.set_setting(db, "_cv_deferred", items + [item])
    return f" — continues by itself at {time.strftime('%H:%M', time.localtime(after))}"


def resume_deferred() -> int:
    """Enqueues the jobs the ComicVine limit stopped, once the pause is over. After a restart the pause itself
    is forgotten, so the waiting jobs restore it (manual ComicVine actions wait too)."""
    from .services.comicvine import pause, paused_until

    now = time.time()
    with session_scope() as db:
        items = settings_store.get_setting(db, "_cv_deferred") or []
        if not items:
            return 0
        restore = max((float(i.get("paused_until") or 0) for i in items), default=0.0)
        if restore > now and not paused_until():
            pause(restore - now)
        if paused_until() or max(float(i.get("after") or 0) for i in items) > now:
            return 0
        settings_store.set_setting(db, "_cv_deferred", [])
    for item in items:  # enqueue() writes through its own connection: after the session above is closed
        enqueue(item["type"], item.get("params") or {})
    log.info("ComicVine pause over: resumed %d job(s)", len(items))
    return len(items)


def new_volumes_due() -> bool:
    """Cheap check (database only): tracking is on, a ComicVine key is set and a manga series waits for a check."""
    from .services.releases import due_series

    from .services.comicvine import automatic_allowed

    with session_scope() as db:  # 0.46: not while "Use ComicVine automatically" is off
        return bool(settings_store.get_setting(db, "track_new_volumes")
                    and settings_store.get_setting(db, "comicvine_api_key") and automatic_allowed(db)
                    and due_series(db))


def chatgpt_keep_alive() -> None:
    """Refresh the experimental ChatGPT sign-in when a ChatGPT provider is configured (at most one token call)."""
    from .services import chatgpt

    with session_scope() as db:
        if settings_store.has_chatgpt(db) and settings_store.get_setting(
                db, "_chatgpt_refresh_token"):
            chatgpt.keep_alive(db)


# Re-running these is harmless: they re-read the current state and skip finished work. Never a job that moves,
# deletes or rewrites the user's files (FILE_CHANGING): an interrupted one waits for a manual, checked retry
# (services/retry.py), as docs/DEVELOPMENT.md says; tests/test_queue_identity.py keeps the two apart.
AUTO_RESUME = {"scan", "scan_paths", "metadata", "collected", "duplicates", "dump_analyze", "detect_language",
               "tag_suggestions", "page_previews", "check_new_volumes", "content_hashes",
               "forget_missing", "db_cleanup", "backup", "fill_creators", "ai_fill", "books_ai", "isbn_read",
               "contents_reread",
               "cover_sizes", "dump_frame_ai", "read_retry", "dump_publishers", "page_sizes", "fill_after_ban",
               "cv_pending_fill", "dump_run_check", "series_run_check", "series_run_check_owner", "plan_tie_ins",
               "story_dates_ai", "book_classify", "series_describe", "pdf_recount", "author_bio",
               # 0.56: not send_to_kindle (a mail is never sent twice unasked)
               "convert_book", "fulltext_index", "isbn_lookup", "issn_read", "book_quality", "reader_ids",
               "audiobook_link_ai", "video_link_ai", "dump_book_types", "book_titles_ai", "book_titles_pass",
               "dump_repropose", "publisher_names_pass", "book_authors_pass", "video_thumbs",
               "video_category_ai",  # proposals only; the "queued" marks say what is left
               # only creates a picture file that is not there (never moves, deletes or rewrites one)
               "audiobook_covers",
               # the database and the sidecars; a correction already written (or undone) is not touched again
               "corrections_scan", "corrections_apply", "corrections_undo",
               "tag_universe_cleanup", "tag_universe_undo"}  # the same: gone on with, sidecars included
FILE_CHANGING = frozenset({"dump_apply", "dump_actions", "restore", "trash_purge", "disk_cleanup", "write_comicinfo",
                           "convert_cbz", "reorganize_folders", "merge_publishers", "trash_duplicates",
                           "move_thumbs", "move_reader_cache", "dump_unzip", "trash_comics",
                           "library_move",  # services/library_move.py: copies, removes a partial or an old copy
                           "back_to_dump",  # services/back_to_dump.py: library files back into the Dump
                           "article_import"})  # services/articles.py: moves a dropped file into its article
# 0.45: jobs holding locks.FILES_LOCK for the whole job: every file-changing job of the main lane, and the
# fast-lane trash jobs, so the two lanes never change files at the same time (an accept is kept apart by DUMP_LOCK)
FILES_EXCLUSIVE = (FILE_CHANGING - FAST_LANE) | FAST_FILE_JOBS


SCAN_KILLS = ("The server ended twice while this scan was at the same place, so it is not started again by itself. "
              "Library: {library}. Place: {at}")
JOB_KILLS = ("The server ended three times in a row while this job was running, so it is not started again by itself. "
             "Use Retry in the job history to start it again. Job: {job}")


def _recover() -> None:
    """Startup: jobs that were running are interrupted (side-effect-free ones start again), queued ones go back
    on their lane. Dump items accepted in a job that was interrupted come back to the Dump list with a note, like
    every file-changing job waits for a manual, checked retry; one whose file is in its library already is finished
    here instead (``organizer.finish_left``), one caught between the move and the database went back to the Dump in
    ``main.bootstrap``. Items whose job had not started yet stay hidden, their job runs as queued. A burst of accepts
    whose follow-up was still waiting for its quiet period gets it now."""
    from .services import job_kills, scan_place

    resume: list[tuple[str, dict, int, int, bool]] = []
    rewrites: list[list[int] | None] = []  # interrupted archive rewrites: their working files are cleaned up
    with session_scope() as db:
        job_kills.load(db)
        for job in db.scalars(select(Job).where(Job.status.in_(["running", "queued"])).order_by(Job.id)):
            if job.status == "running" and job.message == STOP_REQUESTED:  # 0.90: the user's "Stop": never resumed
                job.status, job.message, job.finished_at = STOPPED, STOPPED_BY_OWNER, utcnow()
                continue
            if job.status == "running" and job.type in ("scan", "scan_paths") and (place := scan_place.killed(db)) is not None:
                # a scan that ends the server at the same place again and again: not started a third time by itself
                job.status, job.finished_at = "failed", utcnow()
                job.message = SCAN_KILLS.format(library=place["library"], at=place["at"] or place["library"])
                log.error("%s", job.message)
                continue
            if job.status == "running" and job.type in AUTO_RESUME and job.type not in ("scan", "scan_paths") \
                    and job_kills.counted(db, job.type, json.loads(job.params_json or "{}")):
                job.status, job.finished_at = "failed", utcnow()
                job.message = JOB_KILLS.format(job=JOB_LABELS.get(job.type, job.type))
                log.error("Job %s (%s): %s", job.id, job.type, job.message)
                continue
            if job.status == "running":
                if job.type in ("write_comicinfo", "convert_cbz"):
                    rewrites.append(json.loads(job.params_json or "{}").get("comic_ids") or None)
                job.status, job.message, job.finished_at = "interrupted", "Interrupted by an application restart", utcnow()
                if job.type in AUTO_RESUME:
                    # 0.51: a user's job (tier 2) comes back as the user's, so a pause of background work never
                    # holds it
                    resume.append((job.type, json.loads(job.params_json or "{}"), job.id, (job.attempt or 1) + 1,
                                   job.priority == TIER_OWNER))
            else:
                params = json.loads(job.params_json or "{}")
                if job.type == "scan" and params.get("auto") and params.get(REST_IDS) is not None:
                    # an automatic scan the stop cut short: the one every start asks for covers what it had left
                    job.params_json = json.dumps({"auto": True}, sort_keys=True)
                tier = job.priority or tier_for(job.type)  # 0.43: the tier it was queued with
                if job.type in OWNER_AI_TYPES and tier > TIER_OWNER:
                    job.priority = tier = TIER_OWNER  # 0.52: stored at tier 3 by an older version: the user's
                elif job.type in LONG_JOBS and tier == TIER_BACKGROUND:
                    job.priority = tier = TIER_LONG  # stored at tier 3 by an older version
                _put(job.type, job.id, tier)
        follow_up = settings_store.get_setting(db, FOLLOW_UP_PENDING)
    if rewrites:
        from .services.comicinfo_writer import clean_stale_temps

        try:
            with session_scope() as db:
                for ids in rewrites:
                    clean_stale_temps(db, ids)
        except Exception:  # noqa: BLE001 - housekeeping must never stop the start
            log.exception("Cleaning up after an interrupted rewrite failed")
    release_items(RELEASED_RESTART)
    _finish_left_accepts()
    _queue_dump_actions()  # the user's Dump edits stored before the restart: applied, not lost
    for job_type, params, job_id, attempt, by_owner in resume:  # file-changing jobs wait for a manual, checked retry
        enqueue(job_type, params, retry_of=job_id, attempt=attempt, by_owner=by_owner)
    if follow_up:
        with session_scope() as db:
            # 0.46: a list = the comics a burst of accepts filed (only their Dump neighbours again)
            _follow_up(db, accepted=follow_up if isinstance(follow_up, list) else None)
            settings_store.set_setting(db, FOLLOW_UP_PENDING, False)
    queue_dump_analysis()  # 0.32: files a scan read before the restart and nothing proposed yet


def _finish_left_accepts() -> None:
    """Files an interrupted accept had already moved into their library: the rest of the accept is done now."""
    from .services.organizer import finish_left

    try:
        with session_scope() as db:
            finish_left(db)
    except Exception:  # noqa: BLE001 - a repair must never stop the start
        log.exception("Finishing the accepts a stop of the app cut off failed")


def start(initial_scan: bool) -> None:
    from .services import background_pause

    background_pause.forget()  # 0.51: the stored pause (a restart keeps it): its lanes hold the background jobs
    if background_pause.active():
        log.info("Background work is paused until %s", background_pause.status()["until"])
    _recover()
    for target in (_worker, _fast_worker, _ai_worker, _media_worker, _scheduler):
        t = threading.Thread(target=target, name=target.__name__.strip("_"), daemon=True)
        t.start()
        _threads.append(t)
    from . import watcher

    watcher.start(_stop)
    if initial_scan:
        enqueue("scan", {"auto": True})  # in-place libraries that are not watched wait for their schedule


# how long ``stop`` waits for the lanes. A job with yield points steps aside at its next item
# (a file being moved or written is finished first: yield points sit between two items); a job without them is cut off
# after this, as before, and ``_recover`` marks it interrupted. Docker's stop_grace_period must be longer (compose:
# 30s): open requests (``serve.STOP_REQUESTS``) and ``unreadable.flush`` (3 s) come before it
STOP_WAIT = 15.0


def stop() -> None:
    _stop_lanes(STOP_WAIT)


def _stop_lanes(timeout: float) -> list[str]:
    """Sets the stop event and joins the job threads for at most ``timeout`` seconds in all. Returns the names of
    the threads still running then (daemon threads: they end with the process)."""
    from .services import job_kills, scan_place

    _stop.set()
    job_kills.stopping()
    scan_place.clear()  # an orderly stop: whatever the scan was reading did not end the server
    running = {lane: job_id for lane, job_id in _running.items()}
    if running:
        log.info("Stopping: waiting up to %.0f s for running job(s) to step aside: %s", timeout,
                 ", ".join(f"{lane} #{job_id}" for lane, job_id in sorted(running.items())))
    deadline = time.monotonic() + timeout
    for t in list(_threads):
        if t is not threading.current_thread():
            t.join(max(0.0, deadline - time.monotonic()))
    left = [t.name for t in _threads if t.is_alive()]
    if left:
        log.warning("Stopping: %s still running after %.0f s; the restart marks its job interrupted",
                    ", ".join(left), timeout)
    elif running:
        log.info("Stopping: the job lanes are stopped")
    return left


# --- handlers ------------------------------------------------------------------

def _follow_up(db, changed: bool = True, accepted: list[int] | None = None,
               changed_ids: list[int] | None = None) -> None:
    """Queue the work that naturally follows new/changed files. Jobs that only make sense
    after a change (proposals, duplicates, tag suggestions) are skipped when nothing changed,
    so a quiet scan does not fill the job history. ``accepted`` (0.46): the follow-up of a burst of
    accepts, the comics it filed: only the Dump files they may change are proposed again (``queue_reproposals``);
    a full pass runs once a day (``_scheduler``) and on the user's request. ``changed_ids``: the
    follow-up of a watcher batch, the comics it read or found gone: the same, for the Dump files they may change
    and the changed Dump files themselves (every batch queued a full pass before: dozens a day in a large library)."""
    db.commit()  # enqueue() uses its own connection; an open write transaction here would lock it out
    s = settings_store.all_settings(db)
    from .services.ai_failures import resting_ids
    from .services import unzip
    from .services.ai_fill import ai_first_formats, backing_off, candidates_query, providers_for

    from .services.comicvine import cv_match_on, series_descriptions_on

    ai_first = ai_first_formats(db)  # 0.29: formats the AI fills first (not waiting for ComicVine)
    # 0.46: ComicVine matches new comics with "ComicVine first" (and the global switch and a key); off: the
    # AI takes them. The series texts have their own switch (cv_series_descriptions)
    from .services.ai_fill import ai_available

    auto_cv = cv_match_on(s, ai_available(db))
    if auto_cv and db.scalar(select(Comic.id).where(Comic.meta_status == "pending", Comic.missing.is_(False),
                                                    Comic.format.not_in(ai_first)).limit(1)):
        enqueue("metadata")  # the series texts come at its end
    elif series_descriptions_on(s) and _series_missing_text(db):
        enqueue("metadata", {"series_only": True})
    if s.get("auto_ai_fill") and not backing_off():  # 0.45: not while the last run found no provider to answer
        # providers_for: [] when no provider is configured or every one is switched off
        if providers_for(db) and db.scalar(candidates_query(auto_cv, ai_first).with_only_columns(Comic.id)
                                           .where(Comic.id.not_in(resting_ids("ai_fill"))).limit(1)):
            enqueue("ai_fill")
    if collected_ready(db):  # 0.45: what the job would do
        enqueue("collected")
    if unzip.waiting(db):
        enqueue("dump_unzip")  # 0.31: Dump ZIPs holding comics or books
    if changed:
        if db.scalar(content_hashes_query().limit(1)):  # e.g. a library switched back on: its comics get theirs
            enqueue("content_hashes")
        if accepted is not None:
            queue_reproposals(db, accepted)
        elif changed_ids is not None:
            queue_reproposals(db, changed_ids, changed=True)
        else:
            enqueue("dump_analyze")
        enqueue("duplicates")
        enqueue("tag_suggestions")
        try:  # 0.79: a Dump book that joined its author's cycle gets its number from the AI
            from .services import book_titles

            book_titles.queue_cycle_numbers(db, changed_ids)
        except Exception:  # noqa: BLE001 - a follow-up is best effort; the next scan tries again
            log.exception("Book cycle numbers: could not queue the AI")
            db.rollback()
    else:
        # 0.32: a scan resumed after a restart may find nothing new, yet files it read before the restart may
        # still wait for their proposal (in a large library, many of them)
        queue_dump_analysis()
        queue_dump_publishers(db)  # 0.43: frames proposed before the AI could look up their publisher
    if s.get("detect_language_ocr") and shutil.which("tesseract") and db.scalar(
        select(Comic.id).where(Comic.language.is_(None), Comic.missing.is_(False), Comic.error.is_(None),
                               Comic.read_stamp.is_(None), Comic.page_count > 0).limit(1)
    ):
        enqueue("detect_language")
    if s.get("allow_spoilers") and not get_config().thumbs_fallback and db.scalar(
        _previews_query().with_only_columns(Comic.id).limit(1)
    ):
        enqueue("page_previews")
    if changed:
        _queue_fulltext()  # 0.56: the text of new or replaced EPUB/PDF books, rows of books that went


def queue_reproposals(db, comic_ids: list[int], *, changed: bool = False) -> int | None:
    """0.46: ``dump_analyze`` for the Dump files the accepted comics may change (``organizer.reproposal_ids``)
    and the files without a proposal. ``changed``: the comics a watcher batch read or found gone.
    Not for files a waiting analysis does after this change anyway (``_not_covered``). Commits ``db`` (reads
    only)."""
    from .services.organizer import reproposal_ids

    try:
        ids = reproposal_ids(db, comic_ids, changed=changed)
        ids = _not_covered(db, ids)
    finally:
        db.commit()  # enqueue() uses its own connection
    log.info("Dump: %d proposal(s) to refresh after %d %s file(s)", len(ids), len(comic_ids),
             "changed" if changed else "accepted")
    return enqueue("dump_analyze", {"comic_ids": ids}) if ids else None


def queue_dump_refresh(comic_ids) -> int | None:
    """Dump files whose comic row a background job just changed (a new name from the book names pass, the
    AI or a catalogue) are proposed again now, with the files their old and new series key leads
    (``queue_reproposals(changed=True)``). Not ``queue_dump_analysis``: that one is for files WITHOUT a proposal and
    skips files it asked for in the last hour (``_analysis_asked``) and the ids of a running analysis (which may have
    passed them already). Otherwise the AI may name Dump books a minute after the pass
    asked for their analysis, and their proposals keep the pass's slug names. Opens its own session (commits nothing of the
    caller's)."""
    ids = sorted({int(i) for i in comic_ids or ()})
    if not ids:
        return None
    with session_scope() as db:
        return queue_reproposals(db, ids, changed=True)


def _not_covered(db, ids: list[int]) -> list[int]:
    """``ids`` less the files a queued ``dump_analyze`` will propose when it runs (it reads them after
    now): every file for a full pass that has not started, the items left (``REST_IDS``) of one that stepped
    aside, the ids of one asked for by id. A running one may have passed them already: never counted."""
    wanted = set(ids)
    for params_json, in db.execute(select(Job.params_json).where(Job.type == "dump_analyze", Job.status == "queued",
                                                                Job.retry_of.is_(None))):
        params = json.loads(params_json or "{}")
        if params.get(REST_IDS) is not None:
            wanted -= set(params[REST_IDS])
        elif params.get("comic_ids"):
            wanted -= set(params["comic_ids"])
        else:
            return []
        if not wanted:
            return []
    return sorted(wanted)


def _queued_full_analysis(db) -> int | None:
    """A full ``dump_analyze`` pass (no ``comic_ids``) still waiting, also one that stepped aside (it
    carries ``REST_IDS``, so the plain dedupe on equal params missed it and every new full request added a pass)."""
    for job_id, params_json in db.execute(select(Job.id, Job.params_json).where(
            Job.type == "dump_analyze", Job.status == "queued", Job.retry_of.is_(None)).order_by(Job.id)):
        if not json.loads(params_json or "{}").get("comic_ids"):
            return job_id
    return None


DUMP_FULL_EVERY = 86400  # 0.46: seconds between two full dump_analyze passes queued by the scheduler
DUMP_FULL_AT = "_dump_full_at"  # setting: when the last full dump_analyze pass ended (ISO time)


def _full_analysis_due(db) -> bool:
    last = settings_store.get_setting(db, DUMP_FULL_AT)
    try:
        return last is None or datetime.fromisoformat(last) < datetime.now() - timedelta(seconds=DUMP_FULL_EVERY)
    except (TypeError, ValueError):
        return True


def _previews_query():
    """Library comics (not the Dump) that may get page previews and have none for any version yet."""
    from .services.books import BOOK_ARCHIVE_EXTS
    from .services.previews import MIN_PAGES

    return select(Comic).where(
        Comic.preview_json.is_(None), Comic.missing.is_(False), Comic.error.is_(None), Comic.read_stamp.is_(None),
        Comic.page_count >= MIN_PAGES,  # e-books have chapters, not pages; an artbook ("book" since 0.28) has pages
        # 0.51: so has a book in a comic archive (CBZ, CBR, CB7, CBT)
        or_(Comic.format != "book", Comic.library_id.in_(select(Library.id).where(Library.kind == "artbook")),
            Comic.file_ext.in_(sorted(BOOK_ARCHIVE_EXTS))),
        Comic.library_id.not_in(select(Library.id).where(or_(Library.is_dump.is_(True), Library.enabled.is_(False)))),
    )


UNIT_KINDS = ("audiobooks", "videos", "podcasts")  # the scan's per-kind keys (services/scanner.py ``_units``)


NOT_SCANNED = "Not scanned because of an error (see the log)"
LEFT_OUT = "Left out, because scanning it ended the server twice (see Diagnostics)"


@handler("scan")
def _scan(ctx: JobContext, params: dict) -> str:
    """Steps aside between two libraries like every background job, and between two files only while the app stops (a
    library is walked again when its scan goes on: unchanged files are only listed)."""
    from .services import library_disk, scan_place
    from .services.library import cleanup_empty_series
    from .services.scanner import scan_library

    totals = {"seen": 0, "new_or_changed": 0, "missing": 0, "errors": 0, "copying": 0,
              # audiobooks, courses and podcasts are whole folders: added ones and ones still being copied, per kind
              **{k: 0 for kind in UNIT_KINDS for k in (kind, "copying_" + kind)}}
    skipped, left_out, broken = [], [], []
    force = bool(params.get("force"))
    # a forced scan cut short by a restart: libraries finished and the last file done in the current one
    forced_done = set(params.get("forced_done") or [])
    forced_after = params.get("forced_after") or {}

    def save_progress(lib_id: int, path: str | None, finished: bool) -> None:
        """Records the forced scan's progress in this job's params, which a restart resumes with."""
        if finished:
            forced_done.add(lib_id)
            forced_after.pop(str(lib_id), None)
        elif path:
            forced_after[str(lib_id)] = path
        params.update(forced_done=sorted(forced_done), forced_after=dict(forced_after))  # also when it steps aside
        with session_scope() as jdb:
            job = jdb.get(Job, ctx.job_id)
            if job is not None:
                saved = json.loads(job.params_json or "{}")
                saved.update(forced_done=params["forced_done"], forced_after=params["forced_after"])
                job.params_json = json.dumps(saved)

    with session_scope() as db, scan_place.kept():
        q = select(Library).order_by(Library.is_dump, Library.sort_order)
        if params.get("library_id"):
            q = q.where(Library.id == params["library_id"])
        libraries = rest_only(params, list(db.scalars(q)), key=lambda lib: lib.id)
        ctx.update(total=len(libraries))
        auto = bool(params.get("auto"))
        if auto:
            from .services.change_detect import skip_in_auto_scan

            current = settings_store.all_settings(db)
        for i, lib in enumerate(libraries):
            rest = [x.id for x in libraries[i:]]
            yield_point(ctx, rest, db, done=totals)
            if (auto or params.get("scheduled")) and scan_place.left_out(db, lib.id):
                left_out.append(lib.name)
                continue
            if not lib.enabled:  # switched off in the admin panel: its disk is left alone
                skipped.append(lib.name)
                continue
            if auto and skip_in_auto_scan(lib, current):  # an in-place library on its schedule or scanned by hand
                continue
            if lib.in_place:  # any scan of it counts as its scheduled check (services/change_detect.py)
                lib.checked_at = utcnow()
            ctx.update(progress=i, message=f"Scanning: {lib.name}")
            name = lib.name
            scan_place.at(lib)

            def reading(what: str, lib=lib, rest=rest) -> None:
                if _stop.is_set():
                    yield_point(ctx, rest, db, done=totals)
                scan_place.at(lib, what)
                ctx.update(message=what)

            try:
                if params.get("accept_folder"):  # the admin confirmed that the folder is right without its old files
                    totals["missing"] += library_disk.accept_folder(db, lib)
                lib_force = force and lib.id not in forced_done
                stats = scan_library(
                    db, lib, progress=reading, force=lib_force,
                    resume_after=forced_after.get(str(lib.id)) if lib_force else None,
                    checkpoint=(lambda path, lib_id=lib.id: save_progress(lib_id, path, False)) if lib_force else None,
                )
                if lib_force and not stats.get("skipped"):
                    save_progress(lib.id, None, True)
                if stats.get("skipped"):
                    skipped.append(lib.name)
                else:
                    scan_place.passed(db, lib.id)
                    db.commit()
            except (JobYielded, JobStopped):
                raise
            except Exception as exc:  # noqa: BLE001 - one library that cannot be scanned never stops the others
                db.rollback()
                log.exception("Library %s could not be scanned", name)
                broken.append(f"{name} ({str(exc)[:200]})")
                continue
            for k in totals:
                totals[k] += stats.get(k, 0)
        scan_place.clear()  # what follows reads no file
        if broken and len(broken) == len(libraries):
            raise RuntimeError(f"{NOT_SCANNED}: {', '.join(broken)}")
        _backfill_default_tags(db)
        # 0.46: no automatic run split after a scan (``_split_runs`` is gone): a comic of another ComicVine volume
        # than its series' is shown by "Split by runs" (hint ``mixed_runs``) and moved by the user
        _backfill_series_years(db)
        cleanup_empty_series(db)
        from .services.own_files import take_back

        take_back(db)  # the notes of a library that was removed and added again
        settings_store.set_setting(db, "last_scan_at", utcnow().isoformat())
        db.commit()
        ctx.update(progress=len(libraries))
        totals = tally(ctx, **totals)  # with the libraries scanned before it stepped aside
        _follow_up(db, changed=bool(totals["new_or_changed"] or totals["missing"] or params.get("force")))
    msg = (f"Files: {totals['seen']}, new/changed: {totals['new_or_changed']}, "
           f"missing: {totals['missing']}, errors: {totals['errors']}")
    if totals["audiobooks"]:
        msg += f". Audiobooks new/changed: {totals['audiobooks']}"
    if totals["videos"]:
        msg += f". Video courses new/changed: {totals['videos']}"
    if totals["podcasts"]:
        msg += f". Podcasts new/changed: {totals['podcasts']}"
    if totals["copying"]:  # 0.77: files left alone while being copied are read once complete (copies_done)
        msg += f". {totals['copying']} file(s) still being copied"
    # folders whose files are still being copied: read by the same follow-up (copies_done -> scan_paths)
    if totals["copying_audiobooks"]:
        msg += f". {totals['copying_audiobooks']} audiobook(s) still being copied"
    if totals["copying_videos"]:
        msg += f". {totals['copying_videos']} video course(s) still being copied"
    if totals["copying_podcasts"]:
        msg += f". {totals['copying_podcasts']} podcast(s) still being copied"
    if skipped:
        msg += f". Skipped (the disk is not there or the folder is empty): {', '.join(skipped)}"
    if left_out:
        msg += f". {LEFT_OUT}: {', '.join(left_out)}"
    if broken:
        msg += f". {NOT_SCANNED}: {', '.join(broken)}"
    return msg


@handler("scan_paths")
def _scan_paths(ctx: JobContext, params: dict) -> str:
    """Files, folders and gone paths from the watcher, the unzip job and copies that finished. 0.32: one commit
    and DUMP_LOCK per file (``scanner.scan_paths``), progress per file; a locked database stops the batch and the
    paths not done are queued again (they were dropped one per 30 s timeout before)."""
    from .services import scan_place
    from .services.library import cleanup_empty_series
    from .services.scanner import is_locked_error, scan_paths

    paths = [Path(p) for p in params.get("paths", [])]
    ctx.update(total=len(paths))
    with session_scope() as db:
        libraries = list(db.scalars(select(Library)))
        with scan_place.kept():
            stats = scan_paths(db, libraries, paths, hold=locks.background_hold,
                               reading=lambda lib, path: scan_place.at(lib, f"{lib.name}: {path.name}"),
                               progress=lambda i, n, name: ctx.update(progress=i, total=n, message=name or None))
        try:
            with locks.background_hold():
                cleanup_empty_series(db)
                db.commit()
        except Exception as exc:
            if not is_locked_error(exc):
                raise
            db.rollback()  # the next scan cleans up
        if stats["processed"] or stats["missing"]:
            _follow_up(db, changed_ids=stats.get("ids") or [])  # not a full Dump pass per batch
    msg = f"Processed: {stats['processed']}, missing: {stats['missing']}"
    if stats["busy"]:
        enqueue("scan_paths", {"paths": stats["busy"]})
        msg += f". Database busy; {len(stats['busy'])} paths queued again"
    return msg


@handler("read_retry")
def _read_retry(ctx: JobContext, params: dict) -> str:
    """0.39: "Try again" on unreadable files (Diagnostics -> Unreadable files). Each file is read by the scanner
    again (``process_file(force=True)``, under DUMP_LOCK like ``scan_paths``) and then in full (every page,
    ``unreadable.check_pages``, without the lock; written only for the same file, ``dump_write``): a file whose
    pages failed in a job (language detection, previews, OCR, hashes) leaves the list only when every page reads.
    A file with some damaged pages stays listed with their numbers. A locked database stops the batch and queues the files not done again. ``all``: every listed file. Read
    only: no file is moved or rewritten (a sidecar may be)."""
    from .services import unreadable
    from .services.organizer import refresh_destination
    from .services.pages import drop_caches
    from .services.scanner import is_locked_error, process_file

    unreadable.remove_check_leftovers()  # a check a restart cut short (checks run only in this job)
    with session_scope() as db:
        q = select(Comic.id).where(*unreadable.listed())
        if not params.get("all"):
            q = q.where(Comic.id.in_(params.get("comic_ids") or []))
        ids = rest_only(params, list(db.scalars(q.order_by(Comic.path))))
        ctx.update(total=len(ids))
        readable = still = partly = 0
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, lambda: _follow_up(db) if readable else None,
                        {"readable": readable, "still": still})
            try:
                outcome = _retry_one(ctx, db, comic_id, i, unreadable, refresh_destination, drop_caches, process_file)
            except Exception as exc:
                if not is_locked_error(exc):
                    raise
                db.rollback()
                rest = ids[i:]
                enqueue("read_retry", {"comic_ids": rest})
                log.warning("Database busy: %d unreadable file(s) are tried again later (%s)", len(rest), exc)
                return f"Readable now: {readable}, still unreadable: {still}; database busy, {len(rest)} queued again"
            readable += outcome == "readable"
            still += outcome in ("still", "partly")
            partly += outcome == "partly"
        ctx.update(progress=len(ids))
        if readable or partly:
            _follow_up(db)
    n = tally(ctx, readable=readable, still=still)
    return f"Readable now: {n['readable']}, still unreadable: {n['still']}"


def _retry_one(ctx, db, comic_id, i, unreadable, refresh_destination, drop_caches, process_file) -> str | None:
    from .services import library_disk

    comic = db.get(Comic, comic_id)
    if comic is None or comic.missing or comic.trashed:
        return None
    ctx.update(progress=i, message=comic.file_name)
    with locks.background_hold():
        path = Path(comic.path)
        try:
            st = path.stat()
        except FileNotFoundError:
            if library_disk.away(db, comic.library):
                ctx.fail_item(comic_id, library_disk.REASON)
                return None
            comic.missing = True
            db.commit()
            ctx.fail_item(comic_id, "File not found")
            return None
        drop_caches(comic.id)
        comic = process_file(db, comic.library, path, st, force=True)  # records or clears the scanner's failure
        db.commit()
    if comic.read_pending:  # 0.40: this machine failed (no room, no memory, ...), not the file: tried again later
        ctx.fail_item(comic_id, "Not read now: a problem of this server (see the log); tried again at the next scan")
        return None
    failure: BaseException | None = None
    if not comic.error:
        stamp = file_stamp(db, comic)
        db.commit()  # nothing open while every page is read
        try:
            unreadable.check_pages(comic)
        except Exception as exc:  # noqa: BLE001 - one broken file must not stop the job
            failure = exc
        with dump_write(db, comic, stamp) as current:
            if not current:
                return None  # accepted, trashed or changed meanwhile: its new state decides
            if failure is None:
                unreadable.clear(comic)
            elif unreadable.is_read_error(failure):
                unreadable.record(comic, failure, where=unreadable.PAGES)
            db.commit()
    if comic.library.is_dump:  # the Dump card's note follows the new state
        with locks.background_hold():
            item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
            if item is not None and item.status in ("proposed", "error"):
                if item.status == "error" and not comic.error:
                    item.status = "proposed"
                refresh_destination(db, item)
            db.commit()
    if comic.read_stamp is not None:
        ctx.fail_item(comic_id, comic.read_message or comic.error or "unreadable")
        return "still"
    if unreadable.damaged_pages(comic):  # the other pages are read, by the jobs too
        ctx.fail_item(comic_id, str(failure))
        return "partly"
    if failure is not None:  # not a read error (e.g. no room for the temporary pages): not cleared, not listed
        ctx.fail_item(comic_id, str(failure))
        return None
    return "readable"


@handler("refresh_comic")
def _refresh_comic(ctx: JobContext, params: dict) -> str:
    from .services import library_disk
    from .services.pages import drop_caches
    from .services.scanner import process_file

    with session_scope() as db:
        comic = db.get(Comic, params["comic_id"])
        if comic is None:
            return "Comic does not exist"
        path = Path(comic.path)
        if not path.exists():
            library_disk.require(db, comic.library)
            comic.missing = True
            return "File does not exist"
        drop_caches(comic.id)
        if params.get("rematch"):
            comic.meta_status = "pending"
            comic.cv_issue_id = comic.cv_issue_id if params.get("keep_cv") else None
        process_file(db, comic.library, path, path.stat(), force=True)
        db.commit()
    if params.get("rematch"):
        return _metadata(ctx, {"comic_ids": [params["comic_id"]]})
    return "Re-read"


def _sibling_volume(db, comic: Comic) -> int | None:
    """The ComicVine series most other comics of this series matched (any library, the Dump included):
    volume 12 should join the run volumes 1-11 are in, not another edition of the same name."""
    if not comic.series_name:
        return None
    return db.scalar(
        select(Comic.cv_volume_id)
        .where(Comic.series_name == comic.series_name, Comic.cv_volume_id.is_not(None), Comic.id != comic.id,
               Comic.missing.is_(False))
        .group_by(Comic.cv_volume_id).order_by(func.count().desc()).limit(1)
    )


def _accepted_volume(db, comic: Comic) -> int | None:
    """The ComicVine series this series is linked to in a library (set by its first accepted comic), when
    there is exactly one such link: new volumes and chapters join that edition. Several runs of the name
    (Deadpool 1997 and 2026, each its own ComicVine series) decide nothing here."""
    from .services.filename_parser import series_key

    if not comic.series_name:
        return None
    key = series_key(comic.series_name)
    ids = set(db.scalars(
        select(Series.cv_volume_id).join(Library, Library.id == Series.library_id)
        .where(or_(Series.key == key, Series.key.like(key + "@%")), Library.is_dump.is_(False),
               Series.cv_volume_id.is_not(None))))
    return ids.pop() if len(ids) == 1 else None


@handler("metadata")
def _metadata(ctx: JobContext, params: dict) -> str:
    from .services.comicvine import (AUTO_OFF_MESSAGE, ComicVine, ComicVineError, auto_match, automatic_allowed,
                                     cv_match_on, is_limit, is_off, is_unavailable, paused_until,
                                     series_descriptions_on)
    from .services.ai_fill import ai_available
    from .services.filename_parser import series_key
    from .services.library import apply_cv, cleanup_empty_series, save_sidecar

    with session_scope() as db:
        if not automatic_allowed(db):  # 0.46: no automatic ComicVine at all; comics stay "pending" for the AI
            return f"Not run: {AUTO_OFF_MESSAGE}"
        s = settings_store.all_settings(db)
        # 0.46: what this run does. Comics: the user's own run ("Fetch metadata", a rematch, a retry) or
        # "ComicVine first"; a run queued for the series texts alone ("series_only") matches nothing. Series texts:
        # "Fetch series descriptions from ComicVine", or the user's own "Fetch metadata"
        matching = bool(params.get("comic_ids") or params.get("include_errors")
                        or (not params.get("series_only") and cv_match_on(s, ai_available(db))))
        series_texts = not params.get("comic_ids") and (series_descriptions_on(s) or bool(params.get("include_errors")))
        key = settings_store.get_setting(db, "comicvine_api_key")
        cv = ComicVine(key)
        overwrite = bool(settings_store.get_setting(db, "cv_overwrite"))  # may ComicVine replace file data?
        manga_publishers = frozenset(series_key(p) for p in settings_store.get_setting(db, "manga_publishers") or [])
        q = select(Comic).where(Comic.missing.is_(False), Comic.error.is_(None))
        if params.get("comic_ids"):
            q = q.where(Comic.id.in_(params["comic_ids"]))
        elif params.get("include_errors"):
            q = q.where(Comic.meta_status.in_(["pending", "error"]), Comic.format.not_in(NO_COMICVINE_KINDS))
        else:
            q = q.where(Comic.meta_status == "pending", Comic.format.not_in(NO_COMICVINE_KINDS))
        if not params.get("comic_ids") and not params.get("include_errors"):
            from .services.ai_fill import ai_first_formats

            # 0.29: formats the AI fills first are not matched automatically ("Match on ComicVine" still is).
            # 0.46: the user's own "Fetch metadata" (``include_errors``) matches every comic it lists on ComicVine,
            # whatever "AI first" says (with "AI first" that filter was every format: it matched nothing)
            q = q.where(Comic.format.not_in(ai_first_formats(db)))
        q = q.where(Comic.library_id.not_in(select(Library.id).where(Library.enabled.is_(False))))
        ids = list(db.scalars(q.with_only_columns(Comic.id).order_by(Comic.added_at.desc()))) if matching else []
        # the run stepped aside before: the comics it had already asked for and found nothing are only for the second
        # pass below, the others it had left are matched now
        unmatched = _unmatched_before(db, ctx, params)
        again = set(unmatched)
        ids = [i for i in rest_only(params, ids) if i not in again]
        ctx.update(total=len(ids))
        matched = 0
        written: list[int] = []  # matched by this run: they get the ComicInfo.xml the user asked for
        # the comic before, when ComicVine did not answer for it: perhaps only that search fails (it takes too long
        # there). A run that ended at it asked for the same comic first after every pause and never came past it
        silent: dict[int, str] = {}
        heard = False  # ComicVine answered in this run

        def answered() -> None:
            nonlocal heard
            heard = True
            for comic_id, why in silent.items():
                ctx.fail_item(comic_id, why)  # it stays "pending"
            silent.clear()

        def outage(why: object, rest: list[int]) -> str:
            # the rest stays "pending" and is matched when the pause is over; an outage says nothing
            # about the comics, so they are not marked "error" (nothing picks those up on its own)
            more = {"comic_ids": rest} if params.get("comic_ids") else {}
            return stop(f"Stopped: {why} (matched {matched})" + defer_for_comicvine(db, "metadata", params | more))

        def stop(note: str) -> str:
            db.commit()
            queue_comicinfo(written)
            return note

        def match(comic: Comic, *, retry: bool = False) -> str | None:
            """Matches one comic; returns the job result when the run has to stop. The ComicVine calls (seconds
            per comic, throttled) run without DUMP_LOCK; the result is written under it, only if a Dump comic is
            still where it was (an accept may have moved it meanwhile: it stays "pending" and is matched in the
            library later)."""
            nonlocal matched
            stamp = file_stamp(db, comic, stat=False)  # no file is read here: only its place counts
            db.commit()  # ComicVine saves its cache through its own connection: nothing open on this one
            try:
                meta = auto_match(
                    cv, series=comic.series_name, number=comic.number, year=comic.year,
                    publisher=comic.publisher_name, fmt=comic.format, known_issue_id=comic.cv_issue_id,
                    manga_publishers=manga_publishers, prefer_volume=_sibling_volume(db, comic),
                    pin_volume=_accepted_volume(db, comic),
                )
            except ComicVineError as exc:
                db.commit()
                if retry:
                    return None  # the second pass is a bonus: a limit or an outage just ends it, nothing changes
                if is_unavailable(exc) and not silent:
                    silent[comic.id] = str(exc)
                    return None
                # the current comic is not done yet: listed once
                rest = [i for i in ids if i not in done or i in silent]
                if is_off(exc):  # 0.46: switched off meanwhile: nothing was sent, the rest stays "pending"
                    return stop(f"Stopped: {exc} (matched {matched})")
                if is_limit(exc) or is_unavailable(exc):
                    return outage(exc, rest)
                if "api key" in str(exc).lower():
                    for other in rest:
                        ctx.fail_item(other, str(exc))
                    return stop(f"Stopped: {exc} (matched {matched})")
                answered()
                with dump_write(db, comic, stamp) as current:
                    if current:
                        ctx.fail_item(comic.id, str(exc))

                        def write_error(comic=comic) -> None:
                            comic.meta_status, comic.meta_checked_at = "error", utcnow()

                        try:  # 0.40: waited out; still locked: the comic stays "pending" for the next run
                            write_retrying(db, write_error)
                        except OperationalError as locked:
                            log.warning("Metadata state of %s not saved: %s", comic.path, locked)
                    db.commit()  # no pending write may hold the database lock during the next comic's calls
                return None
            answered()
            if meta is None and retry:
                return None  # still nothing: the first pass already recorded "unmatched"
            with dump_write(db, comic, stamp) as current:  # a Dump comic: its sidecar is written where the file is
                if not current:
                    db.commit()
                    return None

                def write(comic=comic, meta=meta) -> None:
                    comic.meta_checked_at = utcnow()
                    if meta is None:
                        comic.meta_status = "unmatched"
                    else:
                        apply_cv(db, comic, meta, comic.library, overwrite=overwrite)
                    db.flush()
                    save_sidecar(db, comic)

                try:  # 0.40: the ComicVine answer is written again after "locked", not the job failed for it
                    write_retrying(db, write)
                except OperationalError as exc:  # still locked: this comic stays "pending" for the next run
                    log.warning("Metadata of %s not saved: %s", comic.path, exc)
                    ctx.fail_item(comic.id, str(exc))
                    return None
                matched += meta is not None
                if comic.meta_status in ("matched", "volume"):
                    written.append(comic.id)
            return None

        done: set[int] = set()
        ids = _comicvine_only(db, ids, asked=bool(params.get("comic_ids") or params.get("include_errors")))
        ctx.update(total=len(ids))
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:] + unmatched + list(silent), db, lambda: queue_comicinfo(written),
                        {"matched": matched, "items": i - len(silent)})
            comic = db.get(Comic, comic_id)
            if comic is not None and _fresh(db, comic):
                ctx.update(progress=i, message=f"ComicVine: {comic.file_name}")
                if (result := match(comic)) is not None:
                    return result
                if comic.meta_status == "unmatched":
                    unmatched.append(comic.id)
            done.add(comic_id)
        if silent and not heard:  # not one answer: an outage, not this comic
            return outage(next(iter(silent.values())), list(silent))
        answered()
        # A volume handled before its siblings had a ComicVine series missed their bonus ("Ashen Blade v03" ran
        # before v01/v02 matched): one more try for those, now that the siblings point the way.
        for i, comic_id in enumerate(unmatched):
            yield_point(ctx, unmatched[i:], db, lambda: queue_comicinfo(written),
                        {"matched": matched, "items": len(ids)})
            comic = db.get(Comic, comic_id)
            if comic is None or not _fresh(db, comic) or comic.meta_status != "unmatched" \
                    or _sibling_volume(db, comic) is None:
                continue
            ctx.update(message=f"ComicVine: {comic.file_name}")
            if (result := match(comic, retry=True)) is not None:
                return result
        cleanup_empty_series(db)
        if series_texts:  # a rematch the user is watching does not wait for series texts
            _fill_series_descriptions(db, cv)
            if paused_until():
                defer_for_comicvine(db, "metadata", {"series_only": True})  # the series texts left over
        db.commit()  # enqueue() writes through its own connection: never while this one holds the write lock
        ctx.update(progress=len(ids))
        queue_comicinfo(written)
        if matching and not params.get("comic_ids"):
            if collected_ready(db):
                enqueue("collected")
            enqueue("dump_analyze")
            enqueue("tag_suggestions")
    if not matching:
        return "Series descriptions only" if series_texts else "Nothing to do (ComicVine matches new comics only with “ComicVine first”)"
    n = tally(ctx, matched=matched, items=len(ids))
    return f"Matched {n['matched']} of {n['items']}"


def _comicvine_only(db, ids: list[int], asked: bool) -> list[int]:
    """The comics of a ``metadata`` run ComicVine is asked about. The others wait for nothing: they are marked
    "skipped". Looked at in portions, a few columns each: a new library has every comic waiting. ``asked``: the user's
    own run."""
    from .services.fan_made import fan_made
    from .services.library import comicvine_applies

    left_out: set[int] = set()
    columns = load_only(Comic.format, Comic.library_id, Comic.path, Comic.meta_status, Comic.original_name,
                        Comic.file_name, Comic.title, Comic.edition_line)
    for start in range(0, len(ids), 500):
        for comic in db.scalars(select(Comic).where(Comic.id.in_(ids[start:start + 500])).options(columns)):
            if not comicvine_applies(comic):  # books: never ComicVine (0.28), their file is the source
                left_out.add(comic.id)
                if comic.meta_status in ("pending", "error"):
                    comic.meta_status = "skipped"
            elif not asked and fan_made(comic):  # ComicVine lists no such book: only when the user asks
                left_out.add(comic.id)
                comic.meta_status = "skipped"
        db.commit()
    return [i for i in ids if i not in left_out]


def _unmatched_before(db, ctx, params: dict) -> list[int]:
    """The comics a ``metadata`` run that stepped aside had asked ComicVine for without a match, among those it left."""
    if not params.get(REST_IDS) or not isinstance(ctx, JobContext):
        return []
    return list(db.scalars(
        select(Comic.id).join(Job, Job.id == ctx.job_id)
        .where(Comic.id.in_(params[REST_IDS]), Comic.meta_status == "unmatched", Comic.missing.is_(False),
               Comic.meta_checked_at >= Job.created_at).order_by(Comic.added_at.desc())))


def _backfill_series_years(db) -> int:
    """Series without a year get the year of their first comic (every series name shows its start year)."""
    from sqlalchemy import func

    from .models import Series

    filled = 0
    for s in db.scalars(select(Series).where(Series.year.is_(None))):
        year = db.scalar(select(func.min(Comic.year)).where(Comic.series_id == s.id))
        if year:
            s.year = year
            filled += 1
    return filled


def _backfill_default_tags(db) -> int:
    """Tags written as "Name [ComicVine id]" by other tools are merged into "Name". (Until 1.3 this also added the
    default tags to every comic after a scan; since 1.3 only new items get them, ``library.assign_series``, and the
    items of an older version only through "Tidy tags".)"""
    from .services.library import merge_tags_with_cv_ids

    return merge_tags_with_cv_ids(db)


def _series_missing_text(db) -> bool:
    """Cheap check (no ComicVine call): is any linked volume's series text missing and not in the cache yet?
    One indexed lookup per batch of volumes (exact cache keys), not a LIKE scan per series."""
    from .models import CvCache, Series
    from .services.comicvine import cached_volume_payload, series_summary, volume_cache_key

    vol_ids = _series_without_description(db)
    for start in range(0, len(vol_ids), 500):
        batch = {volume_cache_key(v): v for v in vol_ids[start:start + 500]}
        cached = {row.key: row for row in db.scalars(select(CvCache).where(CvCache.key.in_(batch)))}
        for key, vol_id in batch.items():
            volume = cached_volume_payload(cached.get(key))
            if volume is None:
                return True  # not fetched yet
            text = series_summary(volume)
            if text and db.scalar(select(Series.id).where(Series.cv_volume_id == vol_id,
                                                          Series.description.is_(None)).limit(1)):
                return True  # in the cache, not copied to the series yet
    return False  # everything known (some volumes simply have no text on ComicVine)


def _series_without_description(db) -> list[int]:
    """ComicVine volumes whose "about the series" text is still missing: library series linked to a volume,
    and Dump comics matched to one (they get a series only when they move into the library)."""
    from .models import Series
    from .services.series_rules import wanting_description

    vols = set(db.scalars(select(Series.cv_volume_id).where(Series.cv_volume_id.is_not(None), wanting_description())))
    vols |= set(db.scalars(select(Comic.cv_volume_id).where(Comic.cv_volume_id.is_not(None), Comic.series_id.is_(None),
                                                          Comic.missing.is_(False))))
    return sorted(v for v in vols if v)


def _fill_series_descriptions(db, cv, limit: int = 50) -> int:
    """Fetches (once; the ComicVine cache keeps it) the volume text for series that lack it. No more requests once the
    running job should step aside: the follow-up of the next scan finds the series left."""
    from .models import Series
    from .services.comicvine import (ComicVineError, cached_series_summary, is_limit, is_off, remember_volume_error,
                                     series_summary)
    from .services.series_rules import wanting_description

    ctx = getattr(_current, "ctx", None)
    filled = fetched = 0
    # The limit counts ComicVine requests only: volumes already answered (text, no text, an error) are read from
    # the cache, so 50 volumes without a text can never keep the 51st from being asked.
    for vol_id in _series_without_description(db):
        text = cached_series_summary(db, vol_id)
        if text is None:
            if fetched >= limit or (ctx is not None and ctx.should_yield()):
                break
            fetched += 1
            db.commit()  # ComicVine saves its cache through its own connection: never while this one holds the lock
            try:
                text = series_summary(cv.volume(vol_id))
            except ComicVineError as exc:
                if is_limit(exc) or is_off(exc) or "api key" in str(exc).lower():
                    break  # limit reached, no key, or ComicVine not used automatically (0.46): try again next time
                if not str(exc).startswith("ComicVine: "):
                    break  # no connection / bad response: nothing is known about this volume yet
                # ComicVine answered an error for this volume (e.g. "Object Not Found"): remember it as
                # "no text" so it does not block the volumes after it (and the scan follow-up) on every run
                log.info("No series text for ComicVine volume %s: %s", vol_id, exc)
                remember_volume_error(db, vol_id, str(exc))
                db.commit()  # the next ComicVine call writes the cache through its own connection
                continue
        if not text:
            continue
        for s in db.scalars(select(Series).where(Series.cv_volume_id == vol_id, wanting_description())):
            s.description = text
            filled += 1
    return filled


LOCKED_RETRY_DELAYS = (5, 15, 30)  # seconds; SQLite already waited its busy timeout (30 s) before each failure


def write_retrying(db, write: Callable[[], None]) -> None:
    """Runs ``write()`` and commits; when another writer holds SQLite's lock longer than the busy timeout
    ("database is locked"), rolls back, waits and runs it again (``write`` must set every value it needs, the
    rollback expired them). Gives up with the OperationalError after LOCKED_RETRY_DELAYS, so that a slow
    request that keeps its write open (a Dump list) does not fail a long job (collected editions) as a whole."""
    for delay in (*LOCKED_RETRY_DELAYS, None):
        try:
            write()
            db.commit()
            return
        except OperationalError as exc:
            db.rollback()
            if delay is None or "locked" not in str(exc).lower():
                raise
            log.info("Database busy (%s); writing again in %s s", exc.orig if hasattr(exc, "orig") else exc, delay)
            _stop.wait(delay)


@handler("collected")
def _collected(ctx: JobContext, params: dict) -> str:
    from .services import contents_text
    from .services import isbn as isbn_svc
    from .services.collected import find_in_file, langs_for, own_name, ranges_to_json
    from .services.library import save_sidecar
    from .services.pages import page_names

    with session_scope() as db:
        s = settings_store.all_settings(db)
        if params.get("comic_ids"):
            q = select(Comic).where(Comic.missing.is_(False), Comic.format.in_(COLLECTED_FORMATS),
                                    Comic.id.in_(params["comic_ids"]))
        else:
            q = collected_query()  # 0.45: the same query that queued it
        # ids first and one comic at a time: a large library has thousands waiting after its first scan
        ids = rest_only(params, list(db.scalars(q.with_only_columns(Comic.id))))
        if not params.get("comic_ids"):
            from .services.dump_kind_check import ai_mode

            mode = ai_mode(db)
            ids = [i for i in ids if (comic := db.get(Comic, i)) is not None and _kind_known(db, comic, mode)]
        ctx.update(total=len(ids))
        found = 0
        explicit = bool(params.get("comic_ids"))  # "Detect TPB contents" button: the user asked for it
        changed: list[int] = []
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, lambda: _requeue_changed("collected", params, changed),
                        {"found": found, "items": i})
            comic = db.get(Comic, comic_id)
            if comic is None or not _fresh(db, comic):
                continue
            if not explicit and "collected" in json.loads(comic.locked_fields_json or "[]"):
                continue  # a hand-entered list is never overwritten by the automatic pass
            if comic.collected_source == "txt":
                continue  # a story arc's own .txt list (services/story_arc.py) is never overwritten by OCR
            if not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=f"Looking for collected issues: {comic.file_name}")
            # the archive read and the OCR (many seconds per comic on a slow disk) run without DUMP_LOCK; the result is
            # written under it, only when a Dump comic is still the same file at the same place (dump_write)
            stamp = file_stamp(db, comic)
            db.commit()
            error = None
            seen: list[str] = []  # page texts read on the way: the indicia's ISBN comes from the same pass (0.31)
            try:
                ranges, sentence, source = find_in_file(
                    Path(comic.path), page_names(comic), comic.page_count, langs_for(comic, s["ocr_langs"]),
                    bool(s["ocr_enabled"]), seen, own=own_name(comic),
                )
            except Exception as exc:  # noqa: BLE001
                error, (ranges, sentence, source) = exc, ([], None, None)
                if not file_there(ctx, db, comic, exc):
                    continue

            def write(comic=comic, ranges=ranges, sentence=sentence, source=source, error=error, seen=seen) -> None:
                if error is not None:  # 0.39: inside write(), so a retried write after "locked" keeps it
                    note_unreadable(comic, error, "collected")
                else:
                    contents_text.keep(db, comic, seen)  # for a better reader, without the file
                if ranges:
                    comic.collected_status = "found"
                    comic.collected_json = json.dumps(ranges_to_json(ranges), ensure_ascii=False)
                    comic.collected_raw, comic.collected_source = sentence, source
                else:
                    comic.collected_status = "failed"
                # an ISBN from ComicInfo.xml stays the primary one; the indicia's join it (services/isbn.py)
                isbn_svc.apply_indicia(comic, seen)
                db.flush()
                save_sidecar(db, comic)

            with dump_write(db, comic, stamp) as current:
                if not current or (not explicit and "collected" in json.loads(comic.locked_fields_json or "[]")):
                    if not current and stamp is not None:  # accepted, trashed or new bytes: read again later
                        changed.append(comic.id)
                    continue
                if error is not None:  # a failure of the very file that is still there: a real one
                    log.warning("Collected-issues detection failed for %s: %s", comic.path, error)
                    ctx.fail_item(comic.id, str(error))
                try:
                    write_retrying(db, write)
                except OperationalError as exc:  # still locked after the waits: this comic is tried again later
                    log.warning("Collected issues of %s not saved: %s", comic.path, exc)
                    ctx.fail_item(comic.id, str(exc))
                    continue
            found += bool(ranges)
        ctx.update(progress=len(ids))
    _requeue_changed("collected", params, changed)
    n = tally(ctx, found=found, items=len(ids))
    return f"Detected {n['found']} of {n['items']}"


@handler("coverage_recalc")
def _coverage_recalc(ctx: JobContext, params: dict) -> str:
    """0.46: "Recalculate coverage" of one series, phase 1 (services/coverage_recalc.py): the indicia OCR; the
    editions it leaves without a list go to ``coverage_recalc_ai`` (AI lane: the AI with its web search, then
    ComicVine, only with the automatic ComicVine switch on). Tier 2 (the user's request), not in AUTO_RESUME, not
    FILE_CHANGING (the collection's files stay as they are)."""
    from .services import coverage_recalc

    return coverage_recalc.run(ctx, params)


@handler("coverage_recalc_ai")
def _coverage_recalc_ai(ctx: JobContext, params: dict) -> str:
    """0.46: phase 2 of "Recalculate coverage" (services/coverage_recalc.run_ai): the AI with its
    web search, then ComicVine, for the editions phase 1's indicia left without a list. AI lane; steps aside for the
    user's own AI requests (not ``ai_fill``); not in AUTO_RESUME."""
    from .services import coverage_recalc

    return coverage_recalc.run_ai(ctx, params)


@handler("dump_analyze")
def _dump_analyze(ctx: JobContext, params: dict) -> str:
    from .services import images, organizer

    with session_scope() as db:
        # 0.33: ids in one query, new files first; the total is known at once (a large Dump holds thousands of files)
        ids = rest_only(params, organizer.dump_analysis_order(db, params.get("comic_ids")))
        ctx.update(total=len(ids))
        db.commit()
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"items": i})  # 0.43: a more urgent job waits: the rest after it
            ctx.update(progress=i)
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing:
                continue
            ctx.update(message=comic.file_name)
            where = comic.path
            digest = stamp = None
            if not comic.full_hash:  # SHA-256 before import: one full read of the new file, outside the lock
                stamp = file_stamp(db, comic)
                try:
                    digest = images.full_hash(Path(comic.path))
                except OSError:
                    pass
            try:
                with dump_guard(db, comic):  # an accept may have moved it while the list above was read
                    if not _fresh(db, comic) or comic.missing or not comic.library.is_dump:
                        continue
                    # the hash only of the very bytes it was read from (a file copied over meanwhile: next time)
                    if digest and not comic.full_hash and stamp is not None and _same_file(comic, stamp):
                        comic.full_hash = digest
                    with db.no_autoflush:  # 0.32: one short write per comic, at the commit
                        organizer.propose(db, comic)
                    db.commit()
            except IntegrityError:  # 0.45: the Dump list proposed it at the same moment (UNIQUE comic_id): proposed
                db.rollback()
            except Exception as exc:  # noqa: BLE001 - 0.32: one file never stops the proposals of the others
                db.rollback()
                log.exception("No Dump proposal for %s", where)
                ctx.fail_item(comic_id, str(exc))
        ctx.update(progress=len(ids))
        if not params.get("comic_ids"):  # 0.46: a full pass; the scheduler's next one in a day
            settings_store.set_setting(db, DUMP_FULL_AT, datetime.now().isoformat())
            db.commit()
        queue_dump_publishers(db)
        queue_run_checks(db)
        ready = collected_ready(db)  # the comics among them: their collected issues are read after the proposals
        db.commit()
        if ready:
            enqueue("collected")
    return f"Proposals: {tally(ctx, items=len(ids))['items']}"


def queue_run_checks(db) -> int | None:
    """0.50: after the proposals, Dump frames of collected editions that need the AI's word on their runs
    (job ``dump_run_check``, AI lane) when the check can run."""
    from .services import run_check

    return run_check.queue_frames(db)


def queue_dump_publishers(db) -> int | None:
    """0.43: after the proposals, Dump frames still without a publisher get one in the background (job
    ``dump_publishers``, AI lane) when the automatic AI can run. Never inside the proposal loop."""
    from .services import dump_publishers

    try:
        if not dump_publishers.available(db) or not dump_publishers.needs_work(db):
            return None
    finally:
        db.commit()  # reads only; enqueue() uses its own connection
    return enqueue("dump_publishers")


@handler("dump_apply")
def _dump_apply(ctx: JobContext, params: dict) -> str:
    """Runs on the fast lane holding DUMP_LOCK (DUMP_EXCLUSIVE). The follow-up chain waits for the quiet period
    after a burst of accepts (request_follow_up); ComicInfo.xml writes go to the main worker, after the move."""
    from .services.organizer import apply_item

    from .services import book_versions, dump_actions, dump_extras, run_match

    ok, failed = 0, 0
    applied: list[tuple[int, int]] = []
    item_ids = params.get("item_ids", [])
    as_versions = book_versions.parse_pairs(params.get("as_versions"))
    versions: list[int] = []
    try:
        with session_scope() as db:
            # the user's edits stored while the Dump was busy go first: a file moves by the proposal last seen
            dump_actions.apply_pending(db)
            follow_up = follow_up_on(db)  # 0.70: off = the accept only files the comic
            items = list(db.scalars(select(OrganizeItem).where(OrganizeItem.id.in_(item_ids))))
            # specials (a folder's extras) after the other files: the volumes start the series, the earliest first
            items.sort(key=lambda it: (bool(it.comic is not None and it.comic.special), *run_match.filing_order(it)))
            # the files of one Dump book: its lead first, the others join it, attachments last
            from .services.dump_book_frames import accept_order

            items, leads = accept_order(db, items)
            filed: set[int] = set()  # the series this accept filed files into
            ctx.update(total=len(items))
            for i, item in enumerate(items):
                if not _fresh(db, item):
                    continue
                if item.status != "queued":
                    continue  # put back in the Dump list while this job waited (a restore): not accepted any more
                ctx.update(progress=i, message=item.comic.file_name if item.comic else "")
                source = item.comic.path if item.comic else None
                try:
                    apply_item(db, item, allow_duplicate=item.id in set(params.get("allow_duplicates", [])),
                               with_book=leads.get(item.id),
                               allow_mismatch=item.id in set(params.get("allow_runs", [])), filed=filed)
                    db.commit()
                    # the alternate covers of its Dump series folder ("Covers") join its series
                    dump_extras.after_accept(db, item.comic_id, source)
                    if not follow_up:  # 0.70: the watcher does not scan what this accept moved
                        from . import watcher

                        watcher.expect([source, (db.get(Comic, item.comic_id) or item.comic).path])
                    ok += 1
                    applied.append((item.id, item.comic_id))
                    if item.id in as_versions:  # 0.59: another quality version of a library book
                        _accept_as_version(ctx, db, item, as_versions[item.id], versions)
                    elif (accepted := db.get(Comic, item.comic_id)) is not None and accepted.book_id is not None \
                            and book_versions.is_version(db, accepted):  # 0.66: joined as a version by default
                        versions.extend(c.id for c in book_versions.versions_of(db, accepted)
                                        if book_versions.needs_measure(c))
                        book_versions.settle_groups(db, [accepted.id, accepted.book_id])
                        db.commit()
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    item_id = item.id
                    item = db.get(OrganizeItem, item_id)
                    if item is not None and item.status != "applied":  # back in the Dump list, with the reason
                        item.status, item.message = "error", str(exc)[:500]  # (moved but unfinished: stays applied)
                        db.commit()
                    ctx.fail_item(item_id, str(exc))
                    failed += 1
                if item is not None and item.status == "applied" \
                        and (moved := db.get(Comic, item.comic_id)) is not None and moved.series_id:
                    filed.add(moved.series_id)
            ctx.update(progress=len(items))
            if applied:  # the proposals still in the Dump for the same titles are asked again: the library changed
                titles = {(c.library_id, run_match.M.line_of(c.series_name or "").head): c.series_name
                          for c in (db.get(Comic, comic_id) for _, comic_id in applied) if c is not None}
                for (library_id, _), name in titles.items():
                    run_match.refresh_title(db, library_id, name)
                db.commit()
            if ok and follow_up:
                request_follow_up(db, [comic_id for _, comic_id in applied])
            elif ok:
                hold_follow_up(db, [comic_id for _, comic_id in applied])
    finally:
        # whatever stopped this job, none of its items stays hidden (e.g. the database was locked for too long)
        release_items(RELEASED_STOPPED, item_ids, job_id=getattr(ctx, "job_id", None))
    if versions:
        book_versions.queue_measure(versions, by_owner=True)
    chosen = set(params.get("write_comicinfo_items", []))
    explicit = [comic_id for item_id, comic_id in applied if item_id in chosen]
    if explicit:  # ticked per item in Dump — the user asked for it, conversion included
        enqueue("write_comicinfo", {"comic_ids": sorted(explicit), "convert": True}, dedupe=False)
    queue_comicinfo([comic_id for item_id, comic_id in applied if item_id not in chosen])
    return f"Moved {ok}" + (f", errors: {failed}" if failed else "")


def _accept_as_version(ctx: JobContext, db, item: OrganizeItem, book_id: int, versions: list[int]) -> None:
    """0.59: the accepted file joins ``book_id`` as another quality version of its format (the user's choice on the
    Dump card). When it cannot (the book is gone, another library, its format already has 3 versions) the file stays
    a book of its own and the job names why; the accept itself stands."""
    from .services import book_versions

    comic = db.get(Comic, item.comic_id)
    book = db.get(Comic, book_id)
    try:
        if comic is None or book is None or book.missing or book.trashed:
            raise ValueError("The book is gone")
        if comic.book_id is None or comic.book_id != book_versions.main_of(db, book).id:
            book_versions.add_version(db, comic, book)  # 0.66: the accept may have joined it already (the default)
        book_versions.settle_groups(db, [comic.id, book.id])
        versions.extend(c.id for c in book_versions.versions_of(db, comic) if book_versions.needs_measure(c))
        db.commit()
    except ValueError as exc:
        db.rollback()
        ctx.fail_item(item.id, f"Accepted as a book of its own, not as a quality version: {exc}")


@handler("dump_actions")
def _dump_actions(ctx: JobContext, params: dict) -> str:
    """Fast lane, holding DUMP_LOCK (DUMP_EXCLUSIVE, as the user: locks.acquire_for_owner): the user's Dump edits
    and trash requests stored while a job held the Dump, in the order they were made (services/dump_actions.py)."""
    from .services import dump_actions

    with session_scope() as db:
        results = dump_actions.apply_pending(db)
    failed = sum(1 for error, _ in results.values() if error is not None)
    return f"Applied {len(results) - failed} Dump change(s)" + (f", not applicable: {failed}" if failed else "")


def _queue_dump_actions() -> None:
    """Stored Dump actions with no job to apply them (a restart, a job that failed): queued again."""
    from .services import dump_actions

    with session_scope() as db:
        waiting = dump_actions.has_pending(db)
    if waiting:
        enqueue("dump_actions")


def content_hashes_query():
    from .services.hashes import backfill_query

    return backfill_query()


CONTENT_HASH_COMMIT_EVERY = 50


def _dump_content_hash(ctx: JobContext, db, comic: Comic, i: int, retry: bool, changed: list[int]) -> bool | None:
    """A Dump comic's content hash: the archive directory is read without DUMP_LOCK, the hash written under it
    when the file is still the same one in the Dump (dump_write). A Dump file is never "untouched" (it gets its
    "import" hash when accepted), so this is all backfill would do. Returns whether the file was opened, None when
    nothing was written."""
    from .services import hashes

    db.commit()  # the pending library comics' hashes: nothing open while the archive is read or the lock awaited
    if not _fresh(db, comic) or comic.missing or (comic.content_hash is not None and not retry):
        return None  # gone, or a scan computed it meanwhile
    if not file_there(ctx, db, comic):
        return None
    ctx.update(progress=i, message=comic.file_name)
    stamp = file_stamp(db, comic)
    error, digest, extras, was_opened = None, hashes.NO_CONTENT, {}, False
    try:
        digest, extras, was_opened = hashes.read_content(comic)
    except Exception as exc:  # noqa: BLE001 - one unreadable archive must not stop the pass
        error = exc
    with dump_write(db, comic, stamp) as current:
        if not current:  # accepted, trashed or new bytes meanwhile: indexed again where it is now
            changed.append(comic.id)
            return None
        if comic.content_hash is not None and not retry:
            return None
        if error is not None:
            log.info("No content hash for %s: %s", comic.path, error)
            hashes.clear_content(comic)
            ctx.fail_item(comic.id, str(error))
            note_unreadable(comic, error, "content_hash")  # 0.39: the Dump path records it too
        else:
            hashes.store_content(comic, digest, extras)
        db.commit()  # written before an accept may move it
    return was_opened


@handler("content_hashes")
def _content_hashes(ctx: JobContext, params: dict) -> str:
    """Upgrade pass (started once after the update, then whenever comics without one turn up): the "same pages"
    hash of every comic archive from its directory only (ZIP central directory, RAR/7z headers: nothing is
    decompressed), and the original SHA-256 of files provably never rewritten (services/hashes.backfill). In
    path order, so the disk reads folder by folder; progress is saved every few dozen comics, so a restart
    continues where it stopped (comics done have a content hash)."""
    from .services import hashes

    opened = 0
    dump_done = False
    with session_scope() as db:
        retry = bool(params.get("comic_ids"))
        if retry:  # failed items (they were given "no content hash"): read again
            ids = list(db.scalars(select(Comic.id).where(Comic.id.in_(params["comic_ids"])).order_by(Comic.path)))
        else:
            ids = list(db.scalars(content_hashes_query().order_by(Comic.path)))
        ids = rest_only(params, ids)
        replaced = hashes.replaced_stems(db)
        ctx.update(total=len(ids))
        changed: list[int] = []

        def before_yield() -> None:
            _requeue_changed("content_hashes", params, changed)
            if dump_done:
                enqueue("dump_analyze")

        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, before_yield, {"items": i, "opened": opened})
            comic = db.get(Comic, comic_id)
            if comic is None:
                continue
            if comic.library.is_dump:
                if (read := _dump_content_hash(ctx, db, comic, i, retry, changed)) is not None:
                    opened += read
                    dump_done = True
                continue
            if comic.missing or (comic.content_hash is not None and not retry):
                continue  # gone, or a scan computed it meanwhile
            if not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            try:
                opened += hashes.backfill(db, comic, replaced)
                if not comic.content_hash and not file_there(ctx, db, comic):
                    comic.content_hash = None  # nothing was found because the file went away: still to do
            except Exception as exc:  # noqa: BLE001 - one unreadable archive must not stop the pass
                if not file_there(ctx, db, comic, exc):
                    continue
                log.info("No content hash for %s: %s", comic.path, exc)
                hashes.clear_content(comic)
                ctx.fail_item(comic_id, str(exc))
                note_unreadable(comic, exc, "content_hash")  # 0.39
            if (i + 1) % CONTENT_HASH_COMMIT_EVERY == 0:
                db.commit()
        db.commit()
        ctx.update(progress=len(ids))
    _requeue_changed("content_hashes", params, changed)
    if dump_done:  # files waiting in Dump: their proposals say now whether they are already in the library
        enqueue("dump_analyze")
    if ids and not retry:  # "same pages" groups among the comics just indexed (database only)
        enqueue("duplicates")
    n = tally(ctx, items=len(ids), opened=opened)
    return f"Indexed {n['items']} comics ({n['opened']} archive directories read)"


@handler("series_report")
def _series_report(ctx: JobContext, params: dict) -> str:
    """The series consistency report (services/series_report.py): database only, on the user's request."""
    from .services import series_report

    asked = None
    with session_scope() as db:
        data = series_report.build(db, progress=lambda m: ctx.update(message=m))
        if params.get("ask_ai") and data.get("creative_pairs"):
            # the user asked: one question per pair of volumes nobody confirmed yet (services/creative_runs.py)
            from .services import ai_usage, creative_runs

            with ai_usage.context(job="series_report"):
                asked = creative_runs.ask_pairs(db, data["creative_pairs"], ctx)
            data = series_report.build(db, progress=lambda m: ctx.update(message=m))
    if asked is None:
        return f"Series report: {len(data['groups'])} groups"
    return (f"Series report: {len(data['groups'])} groups; creative runs asked: {asked['asked']}, confirmed: "
            f"{asked['confirmed']}, left: {asked['left']}" + (f". {asked['stopped']}" if asked["stopped"] else ""))


@handler("corrections_scan")
def _corrections_scan(ctx: JobContext, params: dict) -> str:
    """The list of the corrections review (services/corrections.py): database only. The user's "Look again", or once
    after an update (tier 3); steps aside between two kinds, and one that was cut off goes on with the kind it was at."""
    from .services import corrections

    out = corrections.scan(ctx, params)
    return f"Corrections to look through: {out['open']}, new: {out['new']}" \
        + (f"; kinds that failed: {out['failed']}" if out["failed"] else "")


@handler("corrections_apply")
def _corrections_apply(ctx: JobContext, params: dict) -> str:
    """Writes many corrections of one click (``run_id``, ``ids``); what was left out is kept with the run."""
    from .services import corrections

    with session_scope() as db:
        out = corrections.apply(db, int(params["run_id"]), params.get("ids") or [], ctx, params)
    n = tally(ctx, done=out["done"], skipped=len(out["skipped"]))
    return f"Corrections applied: {n['done']}, left out: {n['skipped']}"


@handler("corrections_undo")
def _corrections_undo(ctx: JobContext, params: dict) -> str:
    """Puts the old values of many corrections of one run back."""
    from .services import corrections

    with session_scope() as db:
        out = corrections.undo(db, int(params["run_id"]), params.get("ids") or [], ctx, params)
    n = tally(ctx, done=out["done"], skipped=len(out["skipped"]))
    return f"Corrections undone: {n['done']}, left out: {n['skipped']}"


@handler("duplicates")
def _duplicates(ctx: JobContext, params: dict) -> str:
    from .models import DuplicateGroup, DuplicateMember
    from .services.duplicates import detect

    with session_scope() as db:
        created = detect(db, progress=lambda m: ctx.update(message=m))
        # 0.36: the page compares resolutions: sizes not known yet are read by a job now, not by the page's GET
        unsized = list(db.scalars(
            select(Comic.id).join(DuplicateMember, DuplicateMember.comic_id == Comic.id)
            .join(DuplicateGroup, DuplicateGroup.id == DuplicateMember.group_id)
            .where(DuplicateGroup.status == "pending", Comic.cover_width.is_(None), Comic.missing.is_(False),
                   Comic.page_count > 0).distinct()))
    if unsized:
        enqueue("cover_sizes", {"comic_ids": sorted(unsized)})
    with session_scope() as db:
        queue_page_sizes(db)  # 0.43: the inside-page sizes the best-version comparison needs
    return f"New duplicate groups: {created}"


def queue_cover_sizes() -> int | None:
    """0.36: the comics the duplicates and Dump pages showed without a cover size (``pages.want_cover_sizes``, in
    memory) go to the ``cover_sizes`` job; a waiting one takes them in (MERGE_LISTS)."""
    from .services import pages

    ids = pages.take_wanted_cover_sizes()
    if ids:
        with session_scope() as db:
            ids = files_there(db, ids)
    return enqueue("cover_sizes", {"comic_ids": ids}) if ids else None


@handler("cover_sizes")
def _cover_sizes(ctx: JobContext, params: dict) -> str:
    """0.36: the cover size (resolution) of comics the duplicates page and the Dump's "replace" compare, for
    comics scanned before sizes were kept: one page read per comic, in path order, each written at once. A cover
    that cannot be read is stored as 0 x 0 and never read again. Before 0.36 the pages' GET requests read them
    (and read a broken one again on every poll). A Dump file: read without DUMP_LOCK, written under it only when
    it is still the same file (dump_write)."""
    from .services import pages

    read, again = 0, bool(params.get("again"))  # "retry failed items": also those marked as not readable
    with session_scope() as db:
        ids = list(db.scalars(select(Comic.id).where(Comic.id.in_(params.get("comic_ids") or []))
                              .order_by(Comic.path)))
        ids = rest_only(params, ids)
        ctx.update(total=len(ids))
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"read": read})
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing or not (again or pages.needs_cover_dimensions(comic)) \
                    or not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            stamp = file_stamp(db, comic)
            db.commit()  # nothing open while the file is read
            size, failure = pages.read_cover_size_or_error(comic)
            if failure is not None and not file_there(ctx, db, comic, failure):
                continue
            read += 1
            with dump_write(db, comic, stamp) as current:
                if current and (again or pages.needs_cover_dimensions(comic)):
                    def write(comic=comic, size=size, failure=failure) -> None:
                        comic.cover_width, comic.cover_height = size
                        if failure is not None:  # 0.39: listed with the other unreadable files
                            note_unreadable(comic, failure, "cover_size")

                    try:  # 0.40: a locked database costs this comic only (asked for again later), not the job
                        write_retrying(db, write)
                    except OperationalError as exc:
                        log.warning("Cover size of %s not saved: %s", comic.path, exc)
                        ctx.fail_item(comic.id, str(exc))
        ctx.update(progress=len(ids))
    return f"Read the cover size of {tally(ctx, read=read)['read']} comic(s)"


@handler("backup")
def _backup(ctx: JobContext, params: dict) -> str:
    from .services.backup import create_backup, prune

    path = create_backup(params.get("label", ""))
    prune(int(settings_store.read("backup_keep") or 10))
    return f"Created {path.name}"


@handler("verify_backup")
def _verify_backup(ctx: JobContext, params: dict) -> str:
    from .services.backup import resolve, verify_backup

    verify_backup(resolve(params["name"]))
    return "Backup verified"


@handler("restore")
def _restore(ctx: JobContext, params: dict) -> str:
    from .services.backup import create_backup, resolve, restore_backup

    safety = create_backup("before-restore")
    restore_backup(resolve(params["name"]))
    # The restored job table is a snapshot: jobs it remembers as running are dead.
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.status.in_(["running", "queued"]))):
            job.status, job.message, job.finished_at = "failed", "Interrupted (state from the backup)", utcnow()
        if db.get(Job, ctx.job_id) is None:
            db.add(Job(id=ctx.job_id, type="restore", status="running", params_json=json.dumps(params),
                       started_at=utcnow()))
        from .services import dump_actions

        # edits stored in the backup's last moments, and any recorded before this restore (they name the rows as
        # they were): dropped in one transaction with the mark that keeps stragglers from ever being applied
        dump_actions.mark_restored(db)
    release_items(RELEASED_STOPPED)  # Dump files accepted in the backup's last moments: back in the list
    from . import watcher

    watcher.restart()
    enqueue("scan")  # bring the restored database in line with the files on disk
    return f"Restored {params['name']} (safety backup: {safety.name})"


@handler("trash_purge")
def _trash_purge(ctx: JobContext, params: dict) -> str:
    from .services.trash import AWAY, has_expired, is_away, purge_expired

    with session_scope() as db:
        count, freed = purge_expired(db)
        if not count and has_expired(db) and is_away(db, empty_too=True):
            return f"Not run: {AWAY}"
    return f"Deleted {count} file(s), freed {freed // (1024 * 1024)} MB"


@handler("forget_missing")
def _forget_missing(ctx: JobContext, params: dict) -> str:
    from .services.maintenance import forget_missing_auto

    with session_scope() as db:
        days = int(settings_store.get_setting(db, "forget_missing_after_days") or 0)
        if days <= 0:  # 0 days is "off", never "all of them" (a job queued before the setting went to 0)
            return "Not run: forgetting missing files is off (0 days)"
        removed, refused = forget_missing_auto(db, days)
    msg = f"Forgot {removed} missing file(s)"
    if refused:
        msg += (f". Not done for {', '.join(refused)}: too many of its files are missing at once (a disconnected "
                "share?); use 'Forget missing files' in the admin panel if they are really gone")
    return msg


@handler("disk_cleanup")
def _disk_cleanup(ctx: JobContext, params: dict) -> str:
    from .services import disk_cleanup

    def progress(i, total, name):
        ctx.update(progress=i, total=total, message=name)

    with session_scope() as db:
        st = disk_cleanup.run(db, move_files=bool(params.get("move_files")), progress=progress)
    text = (f"Removed {st['junk']} junk file(s), {st['temps']} leftover working file(s) "
            f"({st['freed_bytes'] // (1024 * 1024)} MB), {st['folders']} empty folder(s)")
    return text + (f"; moved {st['moved']} file(s) to their folders" if params.get("move_files") else "")


@handler("db_cleanup")
def _db_cleanup(ctx: JobContext, params: dict) -> str:
    from .services.maintenance import cleanup

    with session_scope() as db:
        st = cleanup(db)
    saved = max(0, st["db_size_before"] - st["db_size_after"]) // 1024
    return (f"Removed {st['tags']} tags, {st['publishers']} publishers, {st['cv_cache']} cached ComicVine "
            f"responses, {st['cache_entries']} cache entries; database {saved} KB smaller")


SETTLE_SECONDS = 5  # a file that changed more recently than this may still be copied or moved
SETTLE_LIMIT = 120
RETRY_DELAYS = (5, 15)  # an archive that cannot be read is tried again after these pauses
FATAL_ERRNO = {errno.ENOSPC, errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOENT}  # waiting cannot help


def _settled(path: Path, ctx: JobContext | None = None) -> None:
    """Waits (stat only, no reads) until a file stops changing: same size and modification time over
    SETTLE_SECONDS and no change in the last SETTLE_SECONDS. Jobs that rewrite archives call it first, so a
    file that is still being copied into place (an upload, a Dump import, a sync) is never read half-written."""
    from .services.scanner import changed_lately

    deadline = time.time() + SETTLE_LIMIT
    last = None
    while True:
        st = path.stat()
        now = (st.st_size, st.st_mtime)
        quiet = not changed_lately(st, within=SETTLE_SECONDS)
        if quiet and (last is None or now == last):
            return  # the usual case: nothing wrote to it lately, no waiting at all
        if time.time() > deadline or _stop.is_set():
            raise OSError(f"The file is still changing (being copied?): {path.name}")
        if ctx is not None:
            ctx.update(message=f"Waiting for the file to finish copying: {path.name}")
        last = now
        _stop.wait(SETTLE_SECONDS)


def _with_retry(action, path: Path, ctx: JobContext | None = None):
    """Runs an archive job step; a read error (an archive caught mid-copy or mid-move) is tried again after a
    pause instead of failing the comic at once. A real problem (not enough space, unsupported file) fails at
    once."""
    from .services.archive import ArchiveError
    from .services.comicinfo_writer import WriteError

    for attempt, delay in enumerate((*RETRY_DELAYS, None)):
        _settled(path, ctx)
        try:
            return action()
        except WriteError:
            raise
        except (ArchiveError, zipfile.BadZipFile, OSError) as exc:
            if delay is None or (isinstance(exc, OSError) and exc.errno in FATAL_ERRNO):
                raise
            log.info("Reading %s failed (%s); trying again in %s s", path.name, exc, delay)
            _stop.wait(delay)


def _why_not_rewritten(db, comic: Comic, exc: Exception, away: dict[int, bool]) -> str:
    """The reason of a file that was not rewritten, for the list of failed items (its "Retry" does them): a library
    whose disk is not there is named instead of "No such file". ``away``: the answers of this run, one per library."""
    from .services import library_disk

    if os.path.exists(comic.path):
        return str(exc)
    if comic.library_id not in away:
        away[comic.library_id] = library_disk.away(db, comic.library)
    return library_disk.REASON if away[comic.library_id] else FILE_NOT_THERE


@handler("write_comicinfo")
def _write_comicinfo(ctx: JobContext, params: dict) -> str:
    from .services.comicinfo_writer import (CONVERTIBLE, WRITABLE, comic_archive_clause, convert_to_cbz,
                                            write_into_cbz)

    counts = {"written": 0, "unchanged": 0, "unsupported": 0, "converted": 0, "failed": 0}
    away: dict[int, bool] = {}
    with session_scope() as db:
        convert = params.get("convert", settings_store.get_setting(db, "comicinfo_convert"))
        # e-books and the files that go with them (an extras ZIP) are never rewritten
        q = select(Comic.id).where(Comic.missing.is_(False), Comic.error.is_(None), Comic.file_ext.in_(WRITABLE),
                                   comic_archive_clause(),
                                   Comic.library_id.not_in(select(Library.id).where(Library.is_dump.is_(True))))
        if params.get("comic_ids"):
            q = q.where(Comic.id.in_(params["comic_ids"]))
        ids = rest_only(params, list(db.scalars(q)))
        ctx.update(total=len(ids))
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done=counts)
            comic = db.get(Comic, comic_id)
            if comic is None or not _fresh(db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            try:
                if comic.file_ext in CONVERTIBLE:
                    if not convert:
                        counts["unsupported"] += 1
                        continue
                    before = comic.file_ext
                    _with_retry(lambda: convert_to_cbz(db, comic), Path(comic.path), ctx)
                    if comic.file_ext != before:
                        counts["converted"] += 1
                    db.commit()
                counts[_with_retry(lambda: write_into_cbz(comic), Path(comic.path), ctx)] += 1
            except Exception as exc:  # noqa: BLE001 - BadZipFile, encrypted or Deflate64 members, ... must not stop the batch
                db.rollback()
                log.warning("ComicInfo.xml write failed for %s: %s", comic.path, exc)
                ctx.fail_item(comic.id, _why_not_rewritten(db, comic, exc, away))
                counts["failed"] += 1
            db.commit()
        ctx.update(progress=len(ids))
    counts = tally(ctx, **counts)
    return (f"Written {counts['written']} (converted to CBZ: {counts['converted']}), unchanged {counts['unchanged']}, "
            f"skipped {counts['unsupported']}, failed {counts['failed']}")


def queue_comicinfo(comic_ids: list[int], force: bool = False) -> None:
    """After edits/matches: embed ComicInfo.xml when the user enabled it (or asked for it). 1.7: never inside
    ``db_only.scope()`` (an AI client's change opens no file)."""
    from .services import db_only

    if db_only.active():
        return
    if comic_ids and (force or settings_store.read("write_comicinfo")):
        enqueue("write_comicinfo", {"comic_ids": sorted(set(comic_ids))}, dedupe=False)


@handler("convert_cbz")
def _convert_cbz(ctx: JobContext, params: dict) -> str:
    """CBR/CB7/CBT -> CBZ for the comics the admin picked (images copied 1:1; the original goes to the
    trash, so the step can be undone; the comic keeps its id, progress and metadata)."""
    from .services.comicinfo_writer import CONVERTIBLE, convert_to_cbz, is_comic_archive

    done = failed = 0
    away: dict[int, bool] = {}
    with session_scope() as db:
        ids = rest_only(params, list(db.scalars(select(Comic.id).where(Comic.id.in_(params.get("comic_ids", []))))))
        ctx.update(total=len(ids))
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"done": done, "failed": failed})
            comic = db.get(Comic, comic_id)
            if comic is None or not _fresh(db, comic) or comic.missing or comic.file_ext not in CONVERTIBLE:
                continue  # already converted (a retry or a second click), or gone
            if comic.library.is_dump or not is_comic_archive(comic):
                continue  # Dump files convert only with the Dump's own checkbox; e-books and attachments never
            ctx.update(progress=i, message=comic.file_name)
            try:
                _with_retry(lambda: convert_to_cbz(db, comic), Path(comic.path), ctx)
                db.commit()
                done += 1
            except Exception as exc:  # noqa: BLE001 - one broken archive must not stop the batch
                db.rollback()
                log.warning("CBZ conversion failed for %s: %s", comic.path, exc)
                ctx.fail_item(comic.id, _why_not_rewritten(db, comic, exc, away))
                failed += 1
        ctx.update(progress=len(ids))
    n = tally(ctx, done=done, failed=failed)
    return f"Converted {n['done']}" + (f", failed {n['failed']}" if n["failed"] else "")


@handler("books_ai")
def _books_ai(ctx: JobContext, params: dict) -> str:
    """0.29 update task: books filed before "by name and AI" wait for the AI fill (database only; the ai_fill job
    does the work, empty fields only)."""
    from .services import upgrades
    from .services.library import BOOK_AI_WAIT

    with session_scope() as db:
        ids = upgrades.books_without_ai(db)
        db.execute(update(Comic).where(Comic.id.in_(ids)).values(meta_status=BOOK_AI_WAIT))
        upgrades.mark_checked(db, "books_ai", ids)
        db.commit()
        _follow_up(db, changed=False)
    return f"{len(ids)} books wait for the AI"


@handler("dump_unzip")
def _dump_unzip(ctx: JobContext, params: dict) -> str:
    """0.31: ZIPs in the Dump holding comics or books (services/unzip.py). Main lane: the checks and the
    unpacking into a hidden folder run without DUMP_LOCK; the short write (the folder takes its name, the ZIP goes
    to the trash, the rows) holds it per ZIP (``dump_write``: only while the ZIP is the same file at the same
    place). The new files are scanned by a scan_paths job. A failure leaves the ZIP as it is, with the reason."""
    import zipfile
    import zlib

    from .services import unzip
    from .services.organizer import propose
    from .services.scanner import note_copying, still_being_written

    unpacked = failed = 0
    new_files: list[str] = []
    with session_scope() as db:
        if not unzip.enabled(db):
            return "Unpacking ZIP files is switched off"
        if params.get("again"):  # "retry failed items"
            unzip.ask_again(db, params.get("comic_ids") or [])
        comics = rest_only(params, unzip.pending(db, params.get("comic_ids")), lambda c: c.id)
        ctx.update(total=len(comics))
        db.commit()
        # 0.32: hidden folders an interrupted run left (only this job writes them, and nothing of it runs now)
        unzip.remove_leftover_temps([Path(c.path).parent for c in comics])
        rest = [c.id for c in comics]

        def scan_new() -> None:
            if new_files:
                enqueue("scan_paths", {"paths": new_files})

        for i, comic in enumerate(comics):
            yield_point(ctx, rest[i:], db, scan_new, {"unpacked": unpacked, "failed": failed})
            temp = None
            comic_id, where = comic.id, comic.path
            try:
                if not _fresh(db, comic) or comic.unpack_status != "pending":
                    continue
                ctx.update(progress=i, message=comic.file_name)
                path = Path(comic.path)
                try:
                    st = os.stat(path)
                except OSError as exc:
                    file_there(ctx, db, comic, exc)  # the job's result says why it was left
                    continue
                if still_being_written(st):  # copied over again meanwhile: the scanner reads it once it is quiet
                    note_copying(path, st)
                    continue
                stamp = file_stamp(db, comic)
                db.commit()
                temp = error = None
                published = unzip.find_published(path, st)  # an interrupted run got that far: finish it
                if published is None:
                    try:
                        temp = unzip.extract(path, comic.id)
                    except unzip.UnzipError as exc:
                        error = str(exc)
                    except (OSError, zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as exc:
                        error = f"The ZIP cannot be unpacked: {exc}"
                with dump_write(db, comic, stamp) as current:
                    if not current:  # accepted, trashed or new bytes meanwhile: nothing unpacked is kept
                        if temp is not None:
                            shutil.rmtree(temp, ignore_errors=True)
                        continue
                    target = published
                    if error is None and target is None:
                        try:
                            target = unzip.publish(temp, path)
                        except (OSError, unzip.UnzipError) as exc:
                            shutil.rmtree(temp, ignore_errors=True)
                            error = f"The unpacked folder cannot take its place: {exc}"
                    if error is not None:
                        log.warning("ZIP not unpacked: %s: %s", path, error)
                        unzip.fail(comic, error)
                        ctx.fail_item(comic.id, error)
                        propose(db, comic)
                        db.commit()
                        failed += 1
                        continue
                    try:
                        files = unzip.finish(db, comic, target)
                        db.commit()
                    except Exception as exc:  # noqa: BLE001 - the folder is there; the ZIP stays, never unpacked twice
                        db.rollback()
                        log.exception("Unpacked %s into %s but could not move the ZIP to the trash", path, target)
                        comic = db.get(Comic, comic.id)
                        comic.unpack_status, comic.unpack_note = "extracted", str(target)
                        comic.error = f"Unpacked into {target.name}, but the ZIP could not go to the trash: {exc}"[:500]
                        db.commit()
                        files = unzip.files_in(target)
                    unpacked += 1
                    new_files += [str(f) for f in files]
                    log.info("Unpacked %s into %s (%d files)", path.name, target, len(files))
            except Exception as exc:  # noqa: BLE001 - 0.32: one ZIP never fails the job (and its retry every minute)
                db.rollback()
                if temp is not None:
                    shutil.rmtree(temp, ignore_errors=True)
                log.exception("ZIP not unpacked: %s", where)
                if _unzip_failed(db, comic_id, f"Unexpected error: {exc}"):
                    ctx.fail_item(comic_id, str(exc))
                    failed += 1
        ctx.update(progress=len(comics))
    scan_new()
    n = tally(ctx, unpacked=unpacked, failed=failed)
    return f"Unpacked: {n['unpacked']}" + (f", not unpacked: {n['failed']}" if n["failed"] else "")


def _unzip_failed(db, comic_id: int, reason: str) -> bool:
    """A ZIP the job could not handle for an unexpected reason: marked failed (its card says why, "Try again"
    queues it once more), so the scheduler does not queue it again every minute (``_queue_unzip`` takes pending
    ZIPs only). DUMP_LOCK for the short write; False when it is not a pending ZIP any more."""
    from .services import unzip
    from .services.organizer import propose

    try:
        with locks.background_hold():
            comic = db.get(Comic, comic_id)
            if comic is None or comic.unpack_status != "pending":
                return False
            unzip.fail(comic, reason)
            propose(db, comic)
            db.commit()
        return True
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("Cannot mark the ZIP %d as not unpacked", comic_id)
        return False


def _queue_unzip() -> None:
    """Scheduler and follow-ups: ZIPs waiting to be unpacked get a job (a queued one is not added twice)."""
    from .services import unzip

    with session_scope() as db:
        due = unzip.waiting(db)
    if due:
        enqueue("dump_unzip")


@handler("isbn_read")
def _isbn_read(ctx: JobContext, params: dict) -> str:
    """0.31 update task (Admin -> Updates, "ISBN: read from files"): books and collected editions read once for an
    ISBN. Read only (no file is changed); the reading runs without DUMP_LOCK, the result is written per comic
    (``dump_write``: a Dump comic only when it is still the same file at the same place). Idempotent: a comic is
    marked read (``isbn_checked``), a second reading of the same file changes nothing (no sidecar rewrite)."""
    from .services import isbn as isbn_svc
    from .services import upgrades
    from .services.library import save_sidecar

    with session_scope() as db:
        ids = rest_only(params, params.get("comic_ids") or upgrades.isbn_unread(db))
        ctx.update(total=len(ids))
        found = 0
        changed: list[int] = []
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, lambda: _requeue_changed("isbn_read", params, changed),
                        {"found": found, "items": i})
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing or comic.trashed or not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            stamp = file_stamp(db, comic)
            db.commit()
            error = None
            try:
                candidates, others = isbn_svc.read_file(db, comic)
            except Exception as exc:  # noqa: BLE001 - one unreadable file must not stop the task
                error, candidates, others = exc, [], set()
                if not file_there(ctx, db, comic, exc):
                    continue
            with dump_write(db, comic, stamp) as current:
                if not current:
                    if stamp is not None:
                        changed.append(comic_id)
                    continue
                if error is not None:
                    log.warning("ISBN: cannot read %s: %s", comic.path, error)
                    ctx.fail_item(comic.id, str(error))

                def write(comic=comic, candidates=candidates, others=others, error=error) -> None:
                    if error is not None:  # 0.39: inside write(), so a retried write after "locked" keeps it
                        note_unreadable(comic, error, "isbn")
                    comic.isbn_checked = True
                    if isbn_svc.apply(comic, candidates, others=others):
                        db.flush()
                        save_sidecar(db, comic)

                try:
                    write_retrying(db, write)
                except OperationalError as exc:
                    ctx.fail_item(comic.id, str(exc))
                    continue
            found += bool(comic.isbn)
        ctx.update(progress=len(ids))
    _requeue_changed("isbn_read", params, changed)
    n = tally(ctx, found=found, items=len(ids))
    return f"ISBN found for {n['found']} of {n['items']}"


@handler("contents_reread")
def _contents_reread(ctx: JobContext, params: dict) -> str:
    """Update task (Admin -> Updates, "Collected issues: read again"): the collected editions no reader of this version
    has looked at (services/contents_text.py). Texts already kept are enough for most of them; a file is opened only
    when they give no certain list. The books with a text go first: their lists are right within minutes, the files take
    hours. The least urgent work there is (tier 4): it steps aside for everything else and continues."""
    from .services import contents_text
    from .services import isbn as isbn_svc
    from .services.coverage_recalc import owner_list
    from .services.library import save_sidecar
    from .services.pages import page_names

    with session_scope() as db:
        s = settings_store.all_settings(db)
        ids = rest_only(params, params.get("comic_ids") or contents_text.unread(db))
        with_text = contents_text.with_text(db, ids)
        todo = deque(sorted(ids, key=lambda i: i not in with_text))
        ctx.update(total=len(ids))
        counts = {"new": 0, "better": 0, "none": 0}
        while todo:
            i = len(ids) - len(todo)
            yield_point(ctx, list(todo), db, None, {**counts, "items": i})
            comic_id = todo.popleft()
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing or comic.trashed or owner_list(comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            row = db.get(ContentsText, comic_id)
            stamp = file_stamp(db, comic)
            found = error = None
            try:
                names = page_names(comic)
                db.commit()  # nothing of this session stays open during the OCR
                found = contents_text.read_again(comic, row, names, s, open_file=comic_id not in with_text)
                if found is None:  # its text is not enough: with the files, at the end
                    with_text.discard(comic_id)
                    todo.append(comic_id)
                    continue
            except Exception as exc:  # noqa: BLE001 - one unreadable file must not stop the task
                if not file_there(ctx, db, comic, exc):
                    continue
                error = exc
                log.warning("Collected issues: cannot read %s again: %s", comic.path, exc)
                ctx.fail_item(comic_id, str(exc))
            with dump_write(db, comic, stamp) as current:
                if not current or owner_list(comic):
                    continue  # gone, or a user wrote the list meanwhile

                def write(comic=comic, found=found, error=error) -> str | None:
                    if error is not None:
                        note_unreadable(comic, error, "collected")
                        return None
                    what = contents_text.store(db, comic, found)
                    if isbn_svc.apply_indicia(comic, found.texts) or what:
                        db.flush()
                        save_sidecar(db, comic)
                    return what

                outcome: list[str | None] = []
                try:
                    write_retrying(db, lambda: outcome.append(write()))
                except OperationalError as exc:
                    ctx.fail_item(comic_id, str(exc))
                    continue
            if outcome and outcome[-1]:
                counts[outcome[-1]] += 1
        ctx.update(progress=len(ids))
    n = tally(ctx, **counts, items=len(ids))
    return f"Read {n['items']} collected editions: {n['new']} new lists, {n['better']} corrected, {n['none']} removed"


@handler("isbn_lookup")
def _isbn_lookup(ctx: JobContext, params: dict) -> str:
    """0.56: books with an ISBN get empty fields from the online catalogues (services/isbn_lookup.py).
    Main lane (HTTP only, no library file is read): tier 3 from the scheduler, with a yield point per book (steps
    aside for the user's jobs and for "Pause background work"); tier 2 for the user's "Fetch by ISBN"
    (``comic_ids`` + ``fresh``). Per book: ask (no write open), then one short write of the same book with the same
    ISBN (``write_retrying``), fill only, never a locked field. Stops when every source is paused or refuses."""
    from .services import ai_fill, isbn_lookup
    from .services.library import save_sidecar

    fresh = bool(params.get("fresh"))
    with session_scope() as db:
        asked = params.get("comic_ids")
        ids = rest_only(params, [int(i) for i in asked] if asked else isbn_lookup.waiting_ids(db))
        ctx.update(total=len(ids))
        filled = found = 0
        stopped = None
        paused: dict[str, int] = {}  # source -> books it was not asked for (one log line per run)
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, None, {"filled": filled, "found": found, "items": i})
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing or comic.trashed or not isbn_lookup.lookup_id(comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            isbn, title = isbn_lookup.lookup_id(comic), comic.title  # a magazine's ISSN
            db.commit()  # no write open while the catalogues answer
            answer = isbn_lookup.ask(db, comic, fresh=fresh)
            for source in answer.get("paused") or ():
                paused[source] = paused.get(source, 0) + 1
            if isbn_lookup.all_unavailable(answer):
                if isbn_lookup.all_paused():  # 0.90: keyless Google is never asked, never counts
                    stopped = "the catalogues cannot be asked now (paused or not answering)"
                if not isbn_lookup.asked_in_vain(answer):
                    if stopped:
                        break  # the book stays waiting (isbn_lookup None) for the next run
                    continue  # only this item's catalogues are paused (a magazine: the National Library)
            outcome: dict = {}

            def write(comic=comic, answer=answer, outcome=outcome) -> None:
                outcome.clear()
                if not _fresh(db, comic) or isbn_lookup.lookup_id(comic) != isbn or comic.trashed or comic.missing:
                    return
                if isbn_lookup.kind_only(comic):
                    # 1.4: a Dump comic (or any file not proposed as a book): the records are its kind vote only
                    # (services/kind_evidence.py); a record re-proposes it, nothing is filled
                    isbn_lookup.note_kind_checked(comic, isbn, answer)
                    outcome["filled"] = []
                    if answer["records"]:
                        from .services.organizer import propose

                        with db.no_autoflush:
                            propose(db, comic)
                    return
                if answer["records"]:
                    comic.kind_checked = False  # 1.4: a new vote: dump_kind_check looks at it again
                outcome["filled"] = isbn_lookup.apply(db, comic, answer)  # a new cycle moves the book itself
                if outcome["filled"]:
                    for other in ai_fill.share_with_formats(db, comic):
                        save_sidecar(db, other)
                    save_sidecar(db, comic)
                # the Dump card shows it (author folder, publisher, year); 1.3: a record found also says whether a
                # lone Dump PDF is a book or a comic (services/text_pdf.py), even when it filled nothing
                if comic.library.is_dump and (outcome["filled"] or answer["records"]):
                    from .services.organizer import propose

                    with db.no_autoflush:
                        propose(db, comic)

            try:
                with dump_guard(db, comic):  # a Dump book: an accept cannot move it meanwhile
                    write_retrying(db, write)
            except OperationalError as exc:
                ctx.fail_item(comic_id, str(exc))
                continue
            if outcome.get("filled"):
                filled += 1
                log.info("ISBN lookup: %s (%s) filled %s", title, isbn, ", ".join(outcome["filled"]))
            found += bool(answer["records"])
            if stopped:
                break
        ctx.update(progress=len(ids))
    for source, count in sorted(paused.items()):
        until = isbn_lookup.paused_until(source)
        log.info("ISBN lookup: %s is paused%s; %d book(s) wait for it", isbn_lookup.LABELS.get(source, source),
                 f" until {datetime.fromtimestamp(until):%Y-%m-%d %H:%M}" if until else "", count)
    n = tally(ctx, filled=filled, found=found, items=len(ids))
    text = f"Found {n['found']} of {n['items']} books, filled {n['filled']}"
    return f"{text}; stopped: {stopped}" if stopped else text


@handler("issn_read")
def _issn_read(ctx: JobContext, params: dict) -> str:
    """Magazine issues scanned before the ISSN was read get it from their file (services/issn.py:
    PDF info + first/last pages + XMP, EPUB identifiers + masthead pages). Read only, no lock; then one short write
    per issue (``dump_write``: the file did not change meanwhile). Main lane, background tier, a yield point per
    issue; queued at start while unread issues exist (``main._issn_read``). A found ISSN is looked up by the next
    ``isbn_lookup`` run."""
    from .services import issn as issn_svc
    from .services.issn import unread_ids

    with session_scope() as db:
        ids = rest_only(params, params.get("comic_ids") or unread_ids(db))
        ctx.update(total=len(ids))
        found = 0
        changed: list[int] = []
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, lambda: _requeue_changed("issn_read", params, changed),
                        {"found": found, "items": i})
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing or comic.trashed or not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            stamp = file_stamp(db, comic)
            db.commit()
            error = None
            try:
                values = issn_svc.read_file(comic)
            except Exception as exc:  # noqa: BLE001 - one unreadable file must not stop the task
                log.warning("ISSN: cannot read %s: %s", comic.path, exc)
                error, values = exc, []
            if not values and not file_there(ctx, db, comic, error):
                continue
            if error is not None:
                ctx.fail_item(comic_id, str(error))
            with dump_write(db, comic, stamp) as current:
                if not current:
                    if stamp is not None:
                        changed.append(comic_id)
                    continue

                def write(comic=comic, values=values) -> None:
                    issn_svc.apply(comic, values)

                try:
                    write_retrying(db, write)
                except OperationalError as exc:
                    ctx.fail_item(comic.id, str(exc))
                    continue
            found += bool(comic.issn)
        ctx.update(progress=len(ids))
    _requeue_changed("issn_read", params, changed)
    n = tally(ctx, found=found, items=len(ids))
    return f"ISSN found for {n['found']} of {n['items']}"


@handler("fill_creators")
def _fill_creators(ctx: JobContext, params: dict) -> str:
    """Only the creators, from the ComicVine issue with the comic's number in its series, stored as proposals
    for review (services/proposals.py): no comic changes here. Each comic is tried once (services/upgrades.py). An outage
    of ComicVine stops the run; it goes on by itself."""
    from .services import proposals, upgrades
    from .services.comicvine import (AUTO_OFF_MESSAGE, ComicVine, ComicVineError, automatic_allowed, is_limit, is_off,
                                     is_unavailable, metadata_from_issue)

    filled = 0
    down = 0  # requests in a row ComicVine gave no answer to: one may be that issue, two are an outage
    batch = f"job-{getattr(ctx, 'job_id', '')}"
    tried: list[int] = []  # marked as checked in batches: mark_checked rewrites the whole list

    def flush_tried() -> None:
        if tried:
            upgrades.mark_checked(db, "creators", tried)  # tried: not counted again
            tried.clear()
        db.commit()

    if params.get("source") == "ai":
        return _fill_creators_ai(ctx, params)
    with session_scope() as db:
        if not automatic_allowed(db):  # 0.46: a ComicVine batch is automatic work; "Fill in with AI" still runs
            return f"Not run: {AUTO_OFF_MESSAGE}"
        cv = ComicVine(settings_store.get_setting(db, "comicvine_api_key"))
        waiting = proposals.pending_comic_ids(db, "creators")
        ids = [cid for cid in upgrades.creators_missing(db) if cid not in waiting]
        if params.get("comic_ids"):  # "retry failed items"
            ids = [cid for cid in ids if cid in set(params["comic_ids"])]
        ids = rest_only(params, ids)
        ctx.update(total=len(ids))
        from .services.library import comicvine_applies

        for i, cid in enumerate(ids):
            yield_point(ctx, ids[i:], db, flush_tried, {"filled": filled, "items": i})
            comic = db.get(Comic, cid)
            if comic is None or not _fresh(db, comic) or not comicvine_applies(comic):  # books: never (0.28)
                continue
            ctx.update(progress=i, message=comic.file_name)
            try:
                issue_id = comic.cv_issue_id
                if not issue_id and comic.cv_volume_id:
                    hit = cv.find_issue(comic.cv_volume_id, comic.number or "1")  # a TPB without a number is issue 1
                    issue_id = hit.get("id") if hit else None
                creators = metadata_from_issue(cv.issue(issue_id), None).creators if issue_id else {}
                down = 0
            except ComicVineError as exc:
                down = down + 1 if is_unavailable(exc) else 0
                if down > 1 or is_limit(exc) or is_off(exc) or "api key" in str(exc).lower():
                    flush_tried()
                    later = defer_for_comicvine(db, "fill_creators", params) if down or is_limit(exc) else ""
                    return f"Stopped: {exc} (found writers for {filled} — review them in Admin → Gaps after updates)" + later
                ctx.fail_item(comic.id, str(exc))
                continue
            if creators:
                proposals.add(db, "creators", comic.id, creators, "comicvine", batch)
                filled += 1
                db.commit()
            tried.append(comic.id)
            if len(tried) >= 20:
                flush_tried()
        flush_tried()
        ctx.update(progress=len(ids))
    n = tally(ctx, filled=filled, items=len(ids))
    return f"Found writers for {n['filled']} of {n['items']} — review them in Admin → Gaps after updates"


def _fill_creators_ai(ctx: JobContext, params: dict) -> str:
    """"Fill in with AI": one AI call per comic without a writer; the names wait in Admin -> Updates for review
    like ComicVine's. Three failures in a row (a rejected key, an exhausted quota) stop the run."""
    from .services import ai_usage, proposals, upgrades
    from .services.ai import AIError, ProviderChain, refine_proposal

    found = failed = 0
    batch = f"job-{getattr(ctx, 'job_id', '')}"
    tried: list[int] = []  # asked once: an answer of "unknown" is not asked (and paid) again on the next run

    def flush_tried() -> None:
        if tried:
            upgrades.mark_checked(db, "creators_ai", tried)
            tried.clear()
        db.commit()

    with session_scope() as db:
        # a provider the admin picked alone; "auto" (or none): the priority order with fallback
        chain = ProviderChain(settings_store.provider_chain(db, params.get("provider")))
        ids = upgrades.creators_missing_for_ai(db)
        if params.get("comic_ids"):  # "retry failed items"
            ids = [cid for cid in ids if cid in set(params["comic_ids"])]
        ids = rest_only(params, ids)
        ctx.update(total=len(ids))
        for i, cid in enumerate(ids):
            yield_point(ctx, ids[i:], db, flush_tried, {"found": found, "failed": failed, "items": i})
            comic = db.get(Comic, cid)
            if comic is None or not _fresh(db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            ai_usage.tag(comic_id=cid)
            creators = None
            while creators is None:
                settings = chain.settings
                try:
                    creators = proposals.clean_payload("creators", refine_proposal(
                        settings, comic, "creators", json.loads(comic.creators_json or "{}"),
                        "Fill in the main writer(s) and artist(s) of this comic; leave a role empty when you do not "
                        "reliably know it."))
                    chain.ok()
                except AIError as exc:
                    action = chain.failed(exc)
                    if action == "retry":
                        continue
                    ctx.fail_item(comic.id, str(exc))
                    failed += 1
                    if action == "stop":
                        flush_tried()
                        return (f"{chain.stop_message(exc)} (found writers for {found} — review them in "
                                f"Admin → Gaps after updates){chain.summary()}")
                    break
            if creators is None:
                continue
            tried.append(comic.id)
            if creators.get("writer") or creators.get("artist") or creators.get("author"):
                proposals.add(db, "creators", comic.id, creators, f"ai:{settings['_provider_id']}", batch)
                db.commit()  # no pending write may hold the database lock during the next (slow) AI call
                found += 1
            if len(tried) >= 20:
                flush_tried()
        flush_tried()
        ctx.update(progress=len(ids))
    n = tally(ctx, found=found, failed=failed, items=len(ids))
    return f"The AI found writers for {n['found']} of {n['items']}" + \
        (f", {n['failed']} failed" if n["failed"] else "") + \
        " — review them in Admin → Gaps after updates" + chain.summary()


@handler("ai_fill")
def _ai_fill(ctx: JobContext, params: dict) -> str:
    """New library comics filled in by the AI, one call each, empty fields only (services/ai_fill.py)."""
    from .services import ai_comicvine, ai_failures, ai_fill, ai_usage
    from .services.ai import AIError, ProviderChain, ProviderUnavailable, suggest
    from sqlalchemy import inspect

    from .services import comicvine
    from .services.comicvine import ComicVine, ComicVineError, is_key_rejected, is_limit, is_unavailable
    from .services.fan_made import fan_made
    from .services.library import (assign_series, comicvine_applies, fill_series_publisher, locked_fields,
                                   save_sidecar)

    with session_scope() as db:
        providers = ai_fill.providers_for(db)  # priority order, read at every start: #1 first again
        if not providers:
            return "No AI configured or switched on (Admin -> Metadata and AI)"
        chain = ProviderChain(providers)
        s = settings_store.all_settings(db)
        # 0.46: "ComicVine first" without an AI: the metadata job matches them; else the AI fill takes them
        auto_cv = comicvine.cv_match_on(s, ai_fill.ai_available(db))
        overwrite = bool(s.get("cv_overwrite"))  # 0.46: "ComicVine first" may replace data from the files
        # ComicVine's facts, the AI picking the book (0.12); "Use ComicVine automatically" off or no key: the AI alone
        cv = ComicVine(s["comicvine_api_key"]) if s["comicvine_api_key"] and comicvine.automatic(s) else None
        cv_key = s["comicvine_api_key"]
        ai_first = ai_fill.ai_first_formats(db)  # 0.29: these formats come here first, not after ComicVine
        # 0.46: the AI first, ComicVine only for what it left open ("ai_first", default), or the order
        # before 0.46 ("comicvine_first": ComicVine's facts first, the AI alone when nothing fits)
        ai_order = ai_fill.metadata_order(db) == ai_fill.AI_FIRST
        # 0.52: a run that stepped aside for the user's AI request goes on with the comics it had left
        ids = [c.id for c in db.scalars(ai_fill.candidates_query(auto_cv, ai_first))]
        if params.get("comic_ids"):  # "retry failed items"
            ids = [cid for cid in ids if cid in set(params["comic_ids"])]
        ids = ai_failures.ready(db, "ai_fill", rest_only(params, ids), ctx)  # refused twice: left alone for a month
        tries = ai_failures.Tries(db, "ai_fill", chain)
        ctx.update(total=len(ids))
        filled = unsure = failed = from_cv = cv_asked = cv_after = 0
        off = ai_fill.turned_off(db, ctx)
        cv_off_noted = False  # 0.45: one line per run when ComicVine cannot be asked (a block, a rejected key)
        cv_off = False  # 0.46: ComicVine could not be asked in this run: not asked again, the rest only marked

        def done() -> str:
            return (f"filled {filled + from_cv}" + (f", {failed} failed" if failed else "")) + chain.summary()

        def cv_stopped() -> bool:
            """0.45: no request at all while ComicVine is stopped or paused (checked, nothing sent)."""
            return comicvine.key_rejected(cv_key) or bool(comicvine.paused_until())

        def note_cv_off(why) -> None:
            nonlocal cv_off_noted
            if not cv_off_noted:
                log.warning("AI fill: %s; the AI alone fills the comics", why)
                cv_off_noted = True

        def cv_after_ai(cid: int, asked_at: str):
            """0.46: ComicVine after the AI's fill (written already): its candidates, the AI picking the book,
            ``apply_cv`` with overwrite=False (what the AI left empty; links, creators, tags), as the 0.45 pass
            does. True: applied; False: nothing fits (or the AI could not pick: the AI's fill stays); "off":
            ComicVine could not be asked (a block, a pause, our budget, a rejected key, down): the comic is marked
            (cv_pending) and ComicVine is not asked again in this run."""
            comic = db.get(Comic, cid)
            if comic is None or not _still_at(cid, asked_at):
                return False
            while True:  # "retry": the next AI provider picks
                try:
                    if cv_stopped():
                        raise (comicvine.ComicVineBlocked() if comicvine.pause_reason() == "blocked"
                               else comicvine.ComicVineLimit())
                    # 0.46: checked again right before ComicVine's facts are committed (the AI takes minutes)
                    found = ai_comicvine.match(db, cv, description_language.for_comic(db, chain.settings, comic), comic,
                                               still=lambda: _still_at(cid, asked_at))
                    chain.ok()
                    break
                except ComicVineError as exc:
                    db.rollback()
                    if is_limit(exc) or is_key_rejected(exc) or is_unavailable(exc):
                        note_cv_off(exc)

                        def mark(cid=cid) -> None:
                            row = db.get(Comic, cid)
                            if row is not None:
                                row.cv_pending = True
                                db.flush()

                        try:
                            write_retrying(db, mark)
                        except OperationalError as err:
                            log.warning("AI fill: %s not marked for ComicVine: %s", cid, err)
                        return "off"
                    log.info("ComicVine after the AI: %s: %s", comic.file_name, exc)  # answered: nothing to apply
                    return False
                except AIError as exc:  # the pick failed: the AI's fill stays; the next comic meets the provider
                    db.rollback()
                    comic = db.get(Comic, cid)
                    if chain.failed(exc) == "retry" and comic is not None:
                        continue
                    log.warning("AI fill: the ComicVine pick for %s failed: %s", cid, exc)
                    return False
                except OperationalError as exc:  # match commits: a locked database keeps the AI's fill only
                    db.rollback()
                    if "locked" not in str(exc).lower():
                        raise
                    log.warning("AI fill: ComicVine's facts for %s not saved, the database was busy: %s", cid, exc)
                    return False
            if not found:
                return False
            if not _still_at(cid, asked_at):
                db.rollback()
                return False
            described = comic.summary if inspect(comic).attrs.summary.history.has_changes() else None

            def write_cv(comic=comic, described=described) -> None:
                if described and not (comic.summary or "").strip() and "summary" not in locked_fields(comic):
                    comic.summary = described
                db.flush()
                save_sidecar(db, comic)

            try:
                write_retrying(db, write_cv)
            except OperationalError as exc:
                log.warning("AI fill: ComicVine's facts for %s not saved: %s", comic.file_name, exc)
                return False
            return True

        def counts(seen: int) -> dict:
            return {"filled": filled, "from_cv": from_cv, "unsure": unsure, "failed": failed, "cv_asked": cv_asked,
                    "cv_after": cv_after, "seen": seen}

        for i, cid in enumerate(ids):
            if held_by_pause(ctx):  # 0.51: the user paused background work: the rest after the pause
                db.commit()
                enqueue("ai_fill")
                return f"{PAUSED_BACKGROUND} ({done()})"
            if off():
                return f"{ai_fill.TURNED_OFF} ({done()})"
            # 0.52: a background run steps aside between two comics for the user's AI request waiting on the lane
            # (frame AI, a plan, ...): the same job comes back after it with the comics left (the user's own
            # "Fill in", tier 2, never steps aside)
            yield_point(ctx, ids[i:], db, done=counts(i))
            comic = db.get(Comic, cid)
            if comic is None or not _fresh(db, comic) or not ai_fill.is_waiting(comic, auto_cv, ai_first):
                continue
            asked_at = comic.path  # the AI takes minutes: the comic may move, go to the trash or be edited meanwhile
            ctx.update(progress=i, message=comic.file_name)
            chain.end_detour()  # 0.47: a refusal's detour to the next provider was for the comic before only
            data = None
            cv_later = False  # 0.45: ComicVine could not be asked (a block, a rejected key): a ComicVine pass later
            # 0.46: AI first: ComicVine may come after the AI's answer for a comic it was never asked about
            want_cv = ai_order and cv is not None and comic.meta_status == "pending" \
                and comicvine_applies(comic) and not fan_made(comic)
            ai_usage.tag(comic_id=cid)  # inside the job's context(): undone when the job ends
            while True:  # "retry": the provider was unavailable, the next one in the order asks again
                settings = description_language.for_comic(db, chain.settings, comic)  # 0.74
                try:
                    if cv is not None and not ai_order and comic.meta_status == "pending" \
                            and comicvine_applies(comic) and not fan_made(comic):
                        try:  # not on ComicVine before: its facts, the AI picking the book
                            # 0.45: no request at all while ComicVine is stopped or paused (checked, nothing sent)
                            if comicvine.key_rejected(cv_key):
                                raise comicvine.ComicVineKeyRejected(comicvine.KEY_MESSAGE)
                            if comicvine.paused_until():
                                raise (comicvine.ComicVineBlocked() if comicvine.pause_reason() == "blocked"
                                       else comicvine.ComicVineLimit())
                            if ai_comicvine.match(db, cv, settings, comic,  # 0.46: _still_at before the commit
                                                  still=lambda: _still_at(cid, asked_at), overwrite=overwrite):
                                data = "cv"
                        except ComicVineError as exc:
                            db.rollback()
                            if is_limit(exc) or is_key_rejected(exc):
                                # 0.45: a block, a rejected key, or any other ComicVine pause (its rate limit, our
                                # hourly or 10-minute budget) stops ComicVine, not the AI: asking again for the next
                                # comic only renewed the block, and AI-alone work
                                # for new comics must not wait on ComicVine's budget. Logged once
                                # per run. The comic is marked (cv_pending), unlike "nothing found".
                                cv_later = True
                                if not cv_off_noted:
                                    log.warning("AI fill: %s; the AI alone fills the comics", exc)
                                    cv_off_noted = True
                            elif is_unavailable(exc):
                                return (f"Stopped: {exc} (ComicVine + AI {from_cv}, AI {filled})"
                                        + defer_for_comicvine(db, "ai_fill", {}))
                            else:
                                log.info("ComicVine failed for %s, the AI alone fills it: %s", comic.file_name, exc)
                            comic = db.get(Comic, cid)
                    if data is None:
                        data = suggest(settings, comic)
                    chain.ok()
                    break
                except OperationalError as exc:  # 0.40: ComicVine's facts met a locked database (match commits)
                    db.rollback()
                    if "locked" not in str(exc).lower():
                        raise
                    log.warning("AI fill: %s not saved, the database was busy: %s", cid, exc)
                    ctx.fail_item(cid, str(exc))
                    failed += 1
                    data = None
                    break
                except AIError as exc:
                    db.rollback()
                    comic = db.get(Comic, cid)
                    # 0.47: not during a content filter's detour (the job's own provider answers), never for a
                    # refusal (ContentFiltered is no ProviderUnavailable): no back-off for those
                    if isinstance(exc, ProviderUnavailable) and not chain.detouring \
                            and not chain.has_fallback():
                        # 0.45: the last provider cannot be reached: any comic would fail the same way. Stop now,
                        # fail none (they keep waiting), and the automatic fill waits before it tries again
                        chain.failed(exc)
                        ai_fill.note_unavailable()
                        return (f"Stopped: {chain.label()} is unavailable ({exc}); the automatic fill tries again "
                                f"in {int(ai_fill.UNAVAILABLE_BACKOFF // 60)} min ({done()})")
                    action = chain.failed(exc)
                    if action == "retry":
                        ctx.update(message=f"{comic.file_name} ({chain.label()})")
                        continue
                    ctx.fail_item(cid, chain.item_error(exc))  # 0.47: a refusal says so
                    tries.failed(db, cid, exc)
                    chain.end_detour()
                    failed += 1
                    if action == "stop":  # no provider left: the rest keep waiting for the next run
                        return f"{chain.stop_message(exc)} ({done()})"
                    break
            if data is None:
                continue
            if data == "cv":
                if not _still_at(cid, asked_at):  # the match is written to the comic only where it was asked for
                    db.rollback()
                    log.info("AI fill: %s moved or went to the trash meanwhile; not written", comic.file_name)
                    continue
                # the AI's description (minutes on a local model) is kept for a write tried again after "locked"
                described = comic.summary if inspect(comic).attrs.summary.history.has_changes() else None

                def write_cv(comic=comic, described=described) -> None:
                    if described and not (comic.summary or "").strip() and "summary" not in locked_fields(comic):
                        comic.summary = described
                    db.flush()
                    save_sidecar(db, comic)

                try:
                    write_retrying(db, write_cv)
                except OperationalError as exc:
                    log.warning("AI fill: the description of %s not saved: %s", comic.file_name, exc)
                    ctx.fail_item(cid, str(exc))
                    failed += 1
                    continue
                tries.answered(db, cid)
                from_cv += 1
                continue
            # the comic as it is now (an edit, a move, the trash since the question was asked): the answer fills
            # only the same file at the same place, and its sidecar goes next to the file as it is now
            outcome: dict = {}
            # 0.46: ComicVine is wanted after the AI but cannot be asked now (a block, a pause, a rejected key)
            cv_blocked = want_cv and (cv_off or cv_stopped())

            def write(comic=comic, data=data, outcome=outcome, cv_later=cv_later, want_cv=want_cv,
                      cv_blocked=cv_blocked) -> None:
                """0.40: the whole write from the stored answer, so a write tried again after "database is locked"
                (write_retrying) does not throw away minutes of a local model's work."""
                outcome.clear()
                if not _fresh(db, comic) or not _still_at(cid, asked_at) \
                        or not ai_fill.is_waiting(comic, auto_cv, ai_first):
                    outcome["changed"] = True
                    return
                series_before = comic.series_name
                if ai_fill.is_book(comic):  # 0.53: a type only from the user's list (nothing fits: none)
                    from .services.book_types import pick, type_list

                    data = {**data, "book_type": pick(type_list(db), data.get("book_type"))}
                filled_now = ai_fill.apply(comic, data, settings["_provider_id"])
                if cv_later:
                    comic.cv_pending = True
                if want_cv and (need := ai_fill.needs_comicvine(comic)):
                    if cv_blocked:  # marked: ComicVine was wanted, not asked (cv_pending)
                        comic.cv_pending = True
                        outcome["cv_later"] = True
                    else:
                        outcome["ask_cv"] = need
                if comic.publisher_name and "publisher_name" not in locked_fields(comic):
                    # 0.46: a publisher the user locked keeps their spelling (canonical() only for the others)
                    from .services.publishers import book_like, canonical

                    comic.publisher_name = canonical(db, comic.publisher_name, book=book_like(db, comic))
                if ai_fill.is_book(comic):  # 0.29: a book's other formats share the result
                    from .services import book_types

                    if "tags" in filled_now:  # 0.53: up to 5 tags in the install language, existing names preferred
                        book_types.add_ai_tags(db, comic, data.get("tags"))
                    if comic.meta_status != ai_fill.UNSURE:
                        comic.book_classified = True  # 0.53: asked for its type and tags (book_classify skips it)
                    if comic.series_name != series_before:
                        assign_series(db, comic, comic.library)
                    from .services.book_cycles import apply_ai_total

                    db.flush()
                    apply_ai_total(db, comic, data)  # 0.56: the cycle's total, never over the user's
                    from .services.book_universes import apply_ai as universe_proposal

                    universe_proposal(db, comic, data)  # 0.79: a universe proposal, never over a series' universe
                    for other in ai_fill.share_with_formats(db, comic):
                        fill_series_publisher(db, other)
                        save_sidecar(db, other)
                fill_series_publisher(db, comic)
                outcome["filled"] = bool(filled_now)
                outcome["unsure"] = comic.meta_status == ai_fill.UNSURE
                save_sidecar(db, comic)

            try:
                write_retrying(db, write)
            except OperationalError as exc:  # still locked after the waits: the comic waits for the next run
                log.warning("AI fill: the answer for %s not saved: %s", comic.file_name, exc)
                ctx.fail_item(cid, str(exc))
                failed += 1
                continue
            tries.answered(db, cid)
            if outcome.get("changed"):
                log.info("AI fill: comic %s changed meanwhile; the answer is not written", cid)
                continue
            if outcome.get("filled"):
                filled += 1
            elif outcome.get("unsure"):
                unsure += 1
            if outcome.get("cv_later"):
                cv_off = True
                note_cv_off("ComicVine cannot be asked now (paused or the key rejected)")
            if outcome.get("ask_cv"):
                cv_asked += 1
                ctx.update(message=f"ComicVine: {comic.file_name} ({', '.join(outcome['ask_cv'])})")
                found = cv_after_ai(cid, asked_at)
                cv_after += found is True
                if found == "off":
                    cv_off = True
        ctx.update(progress=len(ids))
    n = tally(ctx, **counts(len(ids)))  # 0.52: with the runs before it stepped aside
    return (f"Filled {n['filled'] + n['from_cv']} of {n['seen']}"
            + (f" ({n['from_cv']} with ComicVine facts)" if n["from_cv"] else "")
            + (f", AI unsure about {n['unsure']}" if n["unsure"] else "") + (f", {n['failed']} failed" if n["failed"] else "")
            + (f", ComicVine after the AI: {n['cv_after']} of {n['cv_asked']} matched" if n["cv_asked"] else "")
            + chain.summary())


def _still_at(comic_id: int, path: str) -> bool:
    """Whether the comic is still at ``path``, not trashed nor missing, in the committed database (a session of its
    own: the caller's may hold changes it has not written yet)."""
    with session_scope() as other:
        row = other.get(Comic, comic_id)
        return row is not None and row.path == path and not row.trashed and not row.missing


@handler("reorganize_folders")
def _reorganize_folders(ctx: JobContext, params: dict) -> str:
    """Library files into the folders the template gives (services/reorganize.py)."""
    from .services.reorganize import apply

    with session_scope() as db:
        out = apply(db, params.get("library_id"),
                    progress=lambda i, n, name: ctx.update(progress=i, total=n, message=name))
    return (f"Moved {out['moved']} of {out['planned']} files"
            + (f", {out['renamed']} renamed" if out.get("renamed") else "")
            + (f", {out['failed']} failed" if out["failed"] else ""))


@handler("merge_publishers")
def _merge_publishers(ctx: JobContext, params: dict) -> str:
    """The user merged publishers (services/publishers.py): names, series, folders on disk, aliases."""
    from .services.publishers import merge

    with session_scope() as db:
        out = merge(db, params.get("target") or "", list(params.get("sources") or []),
                    progress=lambda i, n, name: ctx.update(progress=i, total=n, message=name))
    return (f"Merged into {params.get('target')}: {out['comics']} comics, {out['moved']} files moved to its folder, "
            f"{out['publishers_removed']} publisher entries removed"
            + (f", {out['failed']} failed" if out["failed"] else ""))


@handler("reading_plan")
def _reading_plan(ctx: JobContext, params: dict) -> str:
    """One AI call: a reading plan for a universe from the library's items (services/reading_plans.py).
    Database only; the answer is checked before it is stored."""
    from .services.ai import AIError, with_fallback
    from .services.reading_plans import create_plan

    universe, kind = str(params.get("universe") or ""), str(params.get("kind") or "comic")
    ctx.update(total=1, progress=0, message=universe)
    with session_scope() as db:
        lang = "pl" if params.get("lang") == "pl" else "en"
        try:
            # a provider the user picked alone; "auto": the priority order, the next one when one is unavailable
            if params.get("scope") in ("character", "event"):  # 0.50: a character's or an event's plan
                from .services.reading_plans import create_scoped_plan

                plan, _ = with_fallback(settings_store.provider_chain(db, params.get("provider"), lang),
                                        lambda settings: create_scoped_plan(
                                            db, settings, params["scope"], universe, kind,
                                            [int(i) for i in params.get("item_ids") or []],
                                            [int(i) for i in params.get("excluded") or []],
                                            params.get("focus") or None, lang, params.get("tie_ins_id"),
                                            params.get("missing")))
            else:
                plan, _ = with_fallback(settings_store.provider_chain(db, params.get("provider"), lang),
                                        lambda settings: create_plan(db, settings, universe, kind,
                                                                     params.get("focus") or None, lang))
        except (AIError, ValueError) as exc:
            raise RuntimeError(str(exc)) from None
        db.commit()
        ctx.update(progress=1)
        return f"Reading plan ready: {plan.title} (#{plan.id})"


@handler("plan_tie_ins")
def _plan_tie_ins(ctx: JobContext, params: dict) -> str:
    """0.50: the AI + web tie-ins of a character's or an event's plan, shown in its preview
    (services/reading_plans.run_tie_ins). Database only."""
    from .services.reading_plans import run_tie_ins

    ctx.update(total=1, progress=0)
    with session_scope() as db:
        out = run_tie_ins(db, int(params.get("tie_ins_id") or 0), params.get("provider"), params.get("lang"))
    ctx.update(progress=1)
    return out


@handler("reading_plan_recalc")
def _reading_plan_recalc(ctx: JobContext, params: dict) -> str:
    """"Recalculate" of a stored plan: one AI call through the provider chain (priority order with fallback, usage
    recorded) with the universe as the library holds it now; the plan changes only when a usable answer came back
    (services/reading_plans.recalculate_plan). Database only."""
    from .models import ReadingPlan
    from .services.ai import AIError, with_fallback
    from .services.reading_plans import recalculate_plan

    plan_id = int(params.get("plan_id") or 0)
    with session_scope() as db:
        plan = db.get(ReadingPlan, plan_id)
        if plan is None:
            raise RuntimeError("Reading plan not found")
        ctx.update(total=1, progress=0, message=plan.universe)
        lang = "pl" if (params.get("lang") or plan.language) == "pl" else "en"
        try:
            diff, _ = with_fallback(settings_store.provider_chain(db, params.get("provider"), lang),
                                    lambda settings: recalculate_plan(db, settings, plan))
        except (AIError, ValueError) as exc:
            db.rollback()  # the old plan stays as it was
            raise RuntimeError(f"Plan kept as it was: {exc}") from None
        db.commit()
        ctx.update(progress=1)
        return (f"Reading plan recalculated: {plan.title} (#{plan.id}): added {diff['added']}, "
                f"removed {diff['removed']}, moved {diff['moved']}")


@handler("story_dates_ai")
def _story_dates_ai(ctx: JobContext, params: dict) -> str:
    """When the undated comics of a character were first published (services/story_dates_ai.py): the administrator's click,
    many books per AI question, the answers checked. Database only."""
    from .services import story_dates_ai
    from .services.ai import AIError

    name, kind = str(params.get("name") or ""), str(params.get("kind") or "comic")
    ctx.update(total=1, progress=0, message=name)
    with session_scope() as db:
        todo = story_dates_ai.undated(db, name, kind, bool(params.get("guests")))
        if not todo:
            return "Nothing left to ask the AI about"
        try:
            chain = settings_store.provider_chain(db, params.get("provider"))
        except AIError as exc:
            raise RuntimeError(str(exc)) from None
        out = story_dates_ai.run(db, chain, todo, ctx)
    if not out["asked"]:
        raise RuntimeError(out["stopped"] or out["error"])
    ctx.update(progress=len(todo), total=len(todo))
    return (f"First publication of {name}: the AI dated {out['dated']} of {len(todo)} comics, {out['unknown']} unknown"
            + (f"; {out['failed']} without an answer" if out["failed"] else "") + (f". {out['stopped']}" if out["stopped"] else ""))



@handler("dump_frame_ai")
def _dump_frame_ai(ctx: JobContext, params: dict) -> str:
    """0.37: one AI call for a whole Dump frame (services/ai_frames.py): the answer is stored as a proposal on the
    frame, no Dump row changes. Database only (no file, no DUMP_LOCK: it writes its own table)."""
    from .services import ai_frames

    with session_scope() as db:
        sid = int(params.get("suggestion_id") or 0)
        message = ai_frames.run(db, sid, params.get("provider"), "pl" if params.get("lang") == "pl" else "en", ctx)
        if not params.get("auto_apply"):
            return message
        # 0.51: the user clicked "AI": the answer is applied to the frame's proposals by itself, through the
        # Apply path (a hand edit's checks per file; skipped files keep the reason; never an accept)
        from .api.manage import FrameApplyError, apply_frame_answer
        from .models import AiFrameSuggestion

        row = db.get(AiFrameSuggestion, sid)
        if row is None or row.status != "ready" or not ai_frames.wants_auto_apply(row):
            return message
        try:
            out = apply_frame_answer(db, row, frame=True, item_ids=[], edits=None, by=params.get("by"), auto=True)
        except FrameApplyError as exc:
            return f"{message}; not applied: {exc.message}"
        return (f"{message}; applied to {out['edited']} file(s)"
                + (f", skipped {len(out['skipped'])}" if out["skipped"] else "")
                + ("" if out["applied"] else " (saved: applied when the Dump is free)"))


@handler("cv_pending_fill")
def _cv_pending_fill(ctx: JobContext, params: dict) -> str:
    """0.46: ComicVine, fill-only, for the comics ai_fill marked ``cv_pending`` (services/cv_pending.py)."""
    from .services import cv_pending

    with session_scope() as db:
        return cv_pending.run(db, ctx)


@handler("book_classify")
def _book_classify(ctx: JobContext, params: dict) -> str:
    """0.53: book types from the user's list and tags (install language) for books not asked yet
    (services/book_classify.py)."""
    from .services import book_classify

    with session_scope() as db:
        return book_classify.run(db, ctx, params)


@handler("dump_kind_check")
def _dump_kind_check(ctx: JobContext, params: dict) -> str:
    """1.4: ComicVine and the AI vote on what a Dump file is when the other sources leave it open
    (services/dump_kind_check.py)."""
    from .services import dump_kind_check

    with session_scope() as db:
        return dump_kind_check.run(db, ctx, params)


AUTO_RESUME.add("dump_kind_check")


@handler("dump_book_types")
def _dump_book_types(ctx: JobContext, params: dict) -> str:
    """The AI's book type for every Dump book, again (services/dump_book_types.py)."""
    from .services import dump_book_types

    with session_scope() as db:
        return dump_book_types.run(db, ctx, params)


@handler("book_titles_ai")
def _book_titles_ai(ctx: JobContext, params: dict) -> str:
    """The AI's real names and cycles of books the file names and catalogues could not name
    (services/book_titles.py)."""
    from .services import book_titles

    with session_scope() as db:
        return book_titles.run(db, ctx, params)


@handler("book_titles_pass")
def _book_titles_pass(ctx: JobContext, params: dict) -> str:
    """The one-time book names pass after the update (services/book_titles.py ``run_pass``): main lane,
    tier 3, a commit per batch of books, steps aside between two batches; database only (and sidecars)."""
    from .services import book_titles

    with session_scope() as db:
        return book_titles.run_pass(db, ctx, params)


@handler("publisher_names_pass")
def _publisher_names_pass(ctx: JobContext, params: dict) -> str:
    """Book publisher names written in many ways made one (services/publisher_names.py ``run_pass``):
    main lane, tier 3, a commit per group; database only (and sidecars)."""
    from .services import publisher_names

    with session_scope() as db:
        return publisher_names.run_pass(db, ctx, params)


@handler("book_authors_pass")
def _book_authors_pass(ctx: JobContext, params: dict) -> str:
    """Book authors of older builds put in order with the one
    rule (services/book_author_names.py ``run_pass``): main lane, tier 3, a commit per batch, steps aside between
    batches; database only (and sidecars)."""
    from .services import book_author_names

    with session_scope() as db:
        return book_author_names.run_pass(db, ctx, params)


@handler("dump_repropose")
def _dump_repropose(ctx: JobContext, params: dict) -> str:
    """Dump proposals nobody edited proposed again with the current rules (services/dump_repropose.py):
    once after the update (``main._dump_repropose_once``), and on the user's "Refresh Dump proposals" in Tools."""
    from .services import dump_repropose

    with session_scope() as db:
        return dump_repropose.run(db, ctx, params)


@handler("fulltext_index")
def _fulltext_index(ctx: JobContext, params: dict) -> str:
    """0.56: the text of EPUB/PDF books into ``<data>/fulltext.db`` (services/fulltext.py). Reads files, changes none;
    tier 3 with a yield point per book."""
    from .services import fulltext

    return fulltext.run(ctx, params)


@handler("reader_ids")
def _reader_ids(ctx: JobContext, params: dict) -> str:
    """The document ids of the e-books an e-reader may sync (services/kosync.py). Reads files, changes none; tier 3 with a
    yield point per portion."""
    from .services import kosync

    return kosync.run(ctx, params)


@handler("pdf_recount")
def _pdf_recount(ctx: JobContext, params: dict) -> str:
    """0.53 (a PDF could keep page_count 1 after a "WebP limit" failure): PDFs
    stored with one page get their page count read again (the PDF's own page tree, no page rendered); a PDF that has
    more is read again whole by the scanner (``process_file(force=True)``, under DUMP_LOCK after the user's
    actions, like ``read_retry``). A PDF that really has one page is left as it is. Read only; tier 3, steps aside."""
    from .services.archive import ArchiveError, PdfContainer
    from .services.pages import drop_caches
    from .services.scanner import process_file

    reread = same = 0
    with session_scope() as db:
        ids = rest_only(params, [i for i in params.get("comic_ids") or []])
        ctx.update(total=len(ids))
        for i, cid in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"reread": reread, "same": same})
            comic = db.get(Comic, cid)
            if comic is None or comic.missing or comic.trashed or comic.file_ext != ".pdf" or comic.page_count != 1 \
                    or not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            path = Path(comic.path)
            db.commit()
            try:
                with PdfContainer(path) as pdf:
                    count = pdf.page_count()
            except (ArchiveError, OSError) as exc:
                ctx.fail_item(cid, str(exc))
                continue
            if count <= 1:
                same += 1
                continue
            with locks.background_hold():
                try:
                    st = path.stat()
                except FileNotFoundError:
                    continue
                drop_caches(cid)
                process_file(db, comic.library, path, st, force=True)
                db.commit()
            reread += 1
        ctx.update(progress=len(ids))
    n = tally(ctx, reread=reread, same=same)
    return f"One-page PDFs: {n['reread']} had more pages and were read again, {n['same']} really have one"


# The text length of e-books read before the scanner counted it (services/book_pages.py: their estimated pages).
# Reads files, changes none: main lane, tier 3 (steps aside between two files), resumed after a restart.
JOB_LABELS["book_pages"] = "Counting the text of e-books (estimated pages)"
AUTO_RESUME.add("book_pages")


@handler("book_pages")
def _book_pages(ctx: JobContext, params: dict) -> str:
    from .services import book_pages

    return book_pages.run(ctx, params)


@handler("series_describe")
def _series_describe(ctx: JobContext, params: dict) -> str:
    """0.53: descriptions for series without one: ComicVine's cached text, else the AI (services/series_describe.py)."""
    from .services import series_describe

    with session_scope() as db:
        return series_describe.run(db, ctx, params)


@handler("author_bio")
def _author_bio(ctx: JobContext, params: dict) -> str:
    """0.56: short author notes by the AI (services/author_bio.py)."""
    from .services import author_bio

    with session_scope() as db:
        return author_bio.run(db, ctx, params)


@handler("video_link_ai")
def _video_link_ai(ctx: JobContext, params: dict) -> str:
    """The AI's pick of the book a video course goes with (or the reverse), a suggestion only
    (services/video_links.py)."""
    from .services import video_links

    with session_scope() as db:
        return video_links.run_ai(db, ctx, params)


@handler("video_category_ai")
def _video_category_ai(ctx: JobContext, params: dict) -> str:
    """The AI's category proposals for video courses (services/video_category_ai.py). Stores
    proposals only; never writes a course's category."""
    from .services import video_category_ai

    with session_scope() as db:
        return video_category_ai.run(db, ctx, params)


@handler("video_subtitles")
def _video_subtitles(ctx: JobContext, params: dict) -> str:
    """SRT subtitles of a course's lessons from the local Whisper server
    (services/video_subtitles.py). Writes new files only (never over a file the app did not write)."""
    from .services import video_subtitles

    with session_scope() as db:
        return video_subtitles.run(db, ctx, params)


@handler("video_thumbs")
def _video_thumbs(ctx: JobContext, params: dict) -> str:
    """Frame covers and lesson thumbnails of video courses (services/video_thumbs.py). Reads a few
    seconds of each lesson file; writes only into the thumbnails folder."""
    from .services import video_thumbs

    with session_scope() as db:
        return video_thumbs.run(db, ctx, params)


@handler("article_fetch")
def _article_fetch(ctx: JobContext, params: dict) -> str:
    """A web page saved as an article, or the pictures of one stored (services/articles.py): the media lane, only on
    the user's request (never resumed by itself: a page is not fetched again unasked). Writes a new article folder
    only (a hidden staging folder renamed into place)."""
    from .services import articles, net_fetch

    with session_scope() as db:
        try:
            return articles.run_fetch(db, ctx, params)
        except (net_fetch.Refused, net_fetch.FetchError, ValueError) as exc:
            # the site, the address or the page (a 404, a private address, a redirect stub): a message for the user,
            # logged at WARNING by run_fetch, no traceback
            raise JobRefused(str(exc)) from None


@handler("watch_later_download")
def _watch_later_download(ctx: JobContext, params: dict) -> str:
    """EXPERIMENTAL Watch later: one YouTube video downloaded with yt-dlp into its folder (services/watch_later.py):
    the media lane, only on the user's request, stoppable (the staging folder goes), never resumed by itself. Writes a
    new folder only (a hidden staging folder renamed into place)."""
    from .services import watch_later

    with session_scope() as db:
        return watch_later.run_download(db, ctx, params)


@handler("watch_later_summary")
def _watch_later_summary(ctx: JobContext, params: dict) -> str:
    """The AI summary of a saved video from its subtitles, on the user's click (services/watch_later.py): writes
    ``summary.md`` in the video's folder and the row."""
    from .services import watch_later

    with session_scope() as db:
        return watch_later.run_summary(db, ctx, params)


@handler("article_import")
def _article_import(ctx: JobContext, params: dict) -> str:
    """Files dropped into the Articles inbox, each filed as an article (services/articles.py): main lane, the files
    moved into their article folders under FILES_LOCK (a file-changing job)."""
    from .services import articles

    with session_scope() as db:
        return articles.run_import(db, ctx, params)


@handler("podcast_extract")
def _podcast_extract(ctx: JobContext, params: dict) -> str:
    """The audio of podcast episodes extracted from their videos (services/podcasts.py). Writes new files only,
    each checked before it gets its name; never replaces a file."""
    from .services import podcasts

    with session_scope() as db:
        return podcasts.run_extract(db, ctx, params)


@handler("video_youtube_subs")
def _video_youtube_subs(ctx: JobContext, params: dict) -> str:
    """Subtitles of a course's lessons from YouTube, for the videos the user confirmed
    (services/video_youtube.py). Writes new files only (never over a file the app did not write)."""
    from .services import video_youtube

    with session_scope() as db:
        return video_youtube.run(db, ctx, params)


@handler("audiobook_covers")
def _audiobook_covers(ctx: JobContext, params: dict) -> str:
    """Audiobooks showing the placeholder get a cover from a linked book or online, saved as a
    picture next to them (services/audiobook_covers.py). Main lane: tier 3 from the scheduler / after a scan, a yield
    point per audiobook; tier 2 for the user's "Find a cover online" (``audiobook_ids`` + ``manual``: also after a
    miss or a removed cover) and for a book just linked (``linked``: only the covers of its linked books, no web). The
    web is asked with nothing open; the file is written under FILES_LOCK + DUMP_LOCK."""
    from .models import Audiobook
    from .services import audiobook_covers as covers

    manual, linked = bool(params.get("manual")), bool(params.get("linked"))
    with session_scope() as db:
        asked = params.get("audiobook_ids")
        ids = rest_only(params, [int(i) for i in asked] if asked else covers.due_ids(db, covers.BATCH))
        ctx.update(total=len(ids))
        found = missed = 0
        stopped = None
        for i, aid in enumerate(ids):
            yield_point(ctx, ids[i:], db, None, {"found": found, "missed": missed, "items": i})
            a = db.get(Audiobook, aid)
            if a is None:
                continue
            ctx.update(progress=i, message=a.title)
            if not manual and not linked and covers.all_paused() and covers.wanted(a) is None:
                stopped = "every online source is paused"
                break
            try:
                result = covers.run_one(db, a, manual=manual, linked=linked)
            except Exception as exc:  # noqa: BLE001 - one audiobook never stops the run
                db.rollback()
                ctx.fail_item(aid, str(exc))
                continue
            found += result == covers.FOUND
            missed += result == covers.MISS
        ctx.update(progress=len(ids))
    n = tally(ctx, found=found, missed=missed, items=len(ids))
    text = f"Found covers for {n['found']} of {n['items']} audiobooks"
    return f"{text}; stopped: {stopped}" if stopped else text


@handler("audiobook_link_ai")
def _audiobook_link_ai(ctx: JobContext, params: dict) -> str:
    """The AI's pick of the book an audiobook reads (or the reverse), stored as a suggestion only
    (services/audiobook_links.py)."""
    from .services import audiobook_links

    with session_scope() as db:
        return audiobook_links.run_ai(db, ctx, params)


@handler("tag_cleanup_apply")
def _tag_cleanup_apply(ctx: JobContext, params: dict) -> str:
    """0.62: the tags ticked on the Tags page deleted at once (services/tags.run_delete_many)."""
    from .services import tags

    with session_scope() as db:
        return tags.run_delete_many(db, ctx, params)


@handler("tag_universe_cleanup")
def _tag_universe_cleanup(ctx: JobContext, params: dict) -> str:
    """1.3: "Tidy tags": the library's tags brought to the rule that tags are universes (services/universe_cleanup.py)."""
    from .services import universe_cleanup

    with session_scope() as db:
        return universe_cleanup.run(db, ctx, params)


@handler("tag_universe_undo")
def _tag_universe_undo(ctx: JobContext, params: dict) -> str:
    """1.3: one "Tidy tags" run taken back."""
    from .services import universe_cleanup

    with session_scope() as db:
        return universe_cleanup.undo(db, ctx, params)


@handler("fill_after_ban")
def _fill_after_ban(ctx: JobContext, params: dict) -> str:
    """0.46: one AI + web search question for the empty fields of the comics the AI filled alone while
    ComicVine was unavailable after a key was blocked for too many requests (services/fill_after_ban.py)."""
    from .services import fill_after_ban

    with session_scope() as db:
        return fill_after_ban.run(db, ctx)


@handler("dump_run_check")
def _dump_run_check(ctx: JobContext, params: dict) -> str:
    """0.50: the AI + web check of Dump frames' series runs (services/run_check.py). Database only."""
    from .services import run_check

    with session_scope() as db:
        return run_check.run_frames(db, ctx)


@handler("series_run_check")
def _series_run_check(ctx: JobContext, params: dict) -> str:
    """0.50: the AI + web check of library series' runs, in the background (services/run_check.py)."""
    from .services import run_check

    with session_scope() as db:
        return run_check.run_series(db, ctx, {})


@handler("series_run_check_owner")
def _series_run_check_owner(ctx: JobContext, params: dict) -> str:
    """0.50: "AI Assist" on a series page: one series, the user's request (services/run_check.py)."""
    from .services import run_check

    with session_scope() as db:
        return run_check.run_series(db, ctx, params)


@handler("dump_publishers")
def _dump_publishers(ctx: JobContext, params: dict) -> str:
    """0.43: publishers for Dump frames that have none: the library and the ComicVine cache first, then the AI in
    batches (services/dump_publishers.py). Writes only empty, unedited publishers of proposals, under DUMP_LOCK
    per frame (a short write)."""
    from .services import dump_publishers

    with session_scope() as db:
        return dump_publishers.run(db, ctx)


@handler("tag_cleanup")
def _tag_cleanup(ctx: JobContext, params: dict) -> str:
    """0.37: the AI groups near-duplicate tags in batches (services/tag_merge.run_cleanup); the groups wait for the
    user in Admin -> Updates. No comic changes."""
    from .services.tag_merge import run_cleanup

    with session_scope() as db:
        try:
            return run_cleanup(db, ctx, params.get("provider"), "pl" if params.get("lang") == "pl" else "en")
        except ValueError as exc:
            raise RuntimeError(str(exc)) from None

@handler("fill_descriptions")
def _fill_descriptions(ctx: JobContext, params: dict) -> str:
    """Descriptions for library comics with none or one shorter than a line (Admin -> Updates), from the
    comic's ComicVine issue or from the AI, stored as proposals for review: no comic changes here. The
    candidates are re-read now, so a comic described meanwhile is skipped."""
    from .services import ai_usage, descriptions, proposals
    from .services.ai import AIError, ProviderChain, comic_cover, comic_describe_context, describe
    from .services.comicvine import (AUTO_OFF_MESSAGE, ComicVine, ComicVineError, automatic_allowed, is_limit, is_off,
                                     is_unavailable, metadata_from_issue)

    from .services.library import comicvine_applies

    source = params.get("source") or "comicvine"
    min_words = int(params.get("min_words") or descriptions.DEFAULT_MIN_WORDS)
    include = tuple(params.get("include") or ("empty", "short"))
    batch = f"job-{getattr(ctx, 'job_id', '')}"
    found = no_text = failed = 0
    down = 0  # requests in a row ComicVine gave no answer to (``_fill_creators``)
    with session_scope() as db:
        ids = descriptions.candidates(db, min_words, include, comicvine_only=source == "comicvine")
        if params.get("comic_ids"):  # "retry failed items"
            ids = [cid for cid in ids if cid in set(params["comic_ids"])]
        chain = None
        if source == "ai":  # a provider the admin picked alone; "auto": the priority order with fallback
            chain = ProviderChain(settings_store.provider_chain(
                db, params.get("provider"), "pl" if params.get("lang") == "pl" else "en"))
        else:
            if not automatic_allowed(db):  # 0.46: a ComicVine batch is automatic work; the AI source still runs
                return f"Not run: {AUTO_OFF_MESSAGE}"
            cv = ComicVine(settings_store.get_setting(db, "comicvine_api_key"))
            origin = "comicvine"
        ids = rest_only(params, ids)
        ctx.update(total=len(ids))
        for i, cid in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"found": found, "no_text": no_text, "failed": failed})
            comic = db.get(Comic, cid)
            if comic is None or not _fresh(db, comic) or not descriptions.still_needed(comic, min_words, include):
                continue
            if chain is None and not comicvine_applies(comic):  # books never go to ComicVine (0.28)
                continue
            ctx.update(progress=i, message=comic.file_name)
            ai_usage.tag(comic_id=cid)
            web = None
            try:
                if chain is not None:
                    while True:
                        settings = description_language.for_comic(db, chain.settings, comic)  # 0.74
                        try:
                            from .services.ai import last_web

                            last_web()  # nothing left from an earlier call
                            text = describe(settings, comic_describe_context(comic),
                                            "this comic (one issue or one collected edition)",
                                            comic_cover(settings, comic))
                            web = last_web()
                            chain.ok()
                            origin = f"ai:{settings['_provider_id']}"
                            break
                        except AIError as exc:
                            if chain.failed(exc) != "retry":
                                raise
                else:
                    text = metadata_from_issue(cv.issue(comic.cv_issue_id), None).summary
                    down = 0
            except ComicVineError as exc:
                down = down + 1 if is_unavailable(exc) else 0
                if down > 1 or is_limit(exc) or is_off(exc) or "api key" in str(exc).lower():
                    later = defer_for_comicvine(db, "fill_descriptions", params) if down or is_limit(exc) else ""
                    return f"Stopped: {exc} (found {found} descriptions — review them in Admin → Gaps after updates)" + later
                ctx.fail_item(comic.id, str(exc))
                failed += 1
                continue
            except AIError as exc:  # chain.failed already counted it ("skip" or "stop")
                ctx.fail_item(comic.id, str(exc))
                failed += 1
                if chain.stopped:
                    return (f"{chain.stop_message(exc)} (found {found} descriptions — review them in "
                            f"Admin → Gaps after updates){chain.summary()}")
                continue
            text = (text or "").strip()
            if not text or len(text.split()) <= len((comic.summary or "").split()):
                no_text += 1  # nothing better than what the comic has
                continue
            # 0.43: a description from the AI's web search keeps the pages it cited (shown with the proposal)
            proposals.add(db, "description", comic.id, {"text": text} | ({"_web": web} if web else {}), origin,
                          batch)
            found += 1
            db.commit()
        ctx.update(progress=len(ids))
    where = "ComicVine" if source == "comicvine" else "the AI"
    n = tally(ctx, found=found, no_text=no_text, failed=failed)
    return (f"Found {n['found']} descriptions from {where}, {n['no_text']} had no text, {n['failed']} failed — "
            "review them in Admin → Gaps after updates" + (chain.summary() if chain else ""))


@handler("apply_proposals")
def _apply_proposals(ctx: JobContext, params: dict) -> str:
    """Writes many reviewed proposals (Admin -> Updates -> Apply): comic value + sidecar per comic. Only
    pending rows are touched, so a retry skips what was applied or rejected meanwhile. A stop of the app puts it back
    into the queue with the rest."""
    from .services import proposals

    with session_scope() as db:
        out = proposals.apply(db, rest_only(params, [int(i) for i in params.get("ids") or []]), ctx)
    msg = f"Applied {out['applied']}, skipped {out['skipped']} (written by hand meanwhile)"
    return msg + (f", {out['failed']} failed" if out.get("failed") else "")


@handler("trash_duplicates")
def _trash_duplicates(ctx: JobContext, params: dict) -> str:
    """"Delete selected" on the Duplicates page for many files: each one to the trash after the same checks as
    the request (services/duplicates.trash_selected); a retry skips what is already in the trash."""
    from .services.duplicates import trash_selected

    with session_scope() as db:  # 0.51: "keep best" names the Duplicates page's one-click action in the log
        out = trash_selected(db, params.get("groups") or [], ctx, action=str(params.get("action") or "trash selected"))
    msg = f"Moved {out['trashed']} file(s) to the trash, {out['groups']} group(s) resolved"
    if out["skipped"]:
        reasons = sorted({s["reason"] for s in out["skipped"]})
        msg += f"; skipped {len(out['skipped'])}: " + "; ".join(reasons)
    return msg


def page_sizes_query():
    """0.43: comics whose inside-page size the best-version comparison needs (services/quality.py) and that have
    none yet: files in the Dump, comics sharing their series and number with another one, members of a pending
    duplicates group. Image archives only."""
    from sqlalchemy import exists
    from sqlalchemy.orm import aliased

    from .models import DuplicateGroup, DuplicateMember
    from .services.pages import PAGE_SIZE_EXTS

    other = aliased(Comic)
    twins = exists().where(other.series_id == Comic.series_id, other.number_value == Comic.number_value,
                           other.id != Comic.id, other.missing.is_(False), other.trashed.is_(False))
    in_group = exists().where(DuplicateMember.comic_id == Comic.id, DuplicateMember.group_id == DuplicateGroup.id,
                              DuplicateGroup.status == "pending")
    dump = Comic.library_id.in_(select(Library.id).where(Library.is_dump.is_(True)))
    return select(Comic.id).where(
        Comic.page_width.is_(None), Comic.missing.is_(False), Comic.trashed.is_(False), Comic.page_count > 0,
        func.lower(Comic.file_ext).in_(PAGE_SIZE_EXTS), Comic.book_id.is_(None), *unreadable_skip(),
        or_(dump, (Comic.series_id.is_not(None) & Comic.number_value.is_not(None) & twins), in_group),
    ).order_by(Comic.path)


@handler("page_sizes")
def _page_sizes(ctx: JobContext, params: dict) -> str:
    """0.43: the median size of up to 5 inside pages of the comics the best-version comparison needs
    (``page_sizes_query``), from the image headers; in path order, each written at once. A Dump file: read without
    DUMP_LOCK, written under it only when it is still the same file (dump_write). Steps aside for urgent jobs.
    Pages that are webtoon strips say how the file reads (services/reading_direction.py)."""
    from .services import pages, reading_direction

    read, again = 0, params.get("comic_ids") if params.get("again") else None  # "retry failed items"
    with session_scope() as db:
        ids = rest_only(params, again or list(db.scalars(page_sizes_query())))
        ctx.update(total=len(ids))
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"read": read})
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing or not (again or pages.needs_page_size(comic)) \
                    or not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            stamp = file_stamp(db, comic)
            db.commit()  # nothing open while the file is read
            size, failure = pages.read_page_size_or_error(comic)
            if failure is not None and not file_there(ctx, db, comic, failure):
                continue
            read += 1
            with dump_write(db, comic, stamp) as current:
                if current and (again or pages.needs_page_size(comic)):
                    def write(comic=comic, size=size) -> None:
                        comic.page_width, comic.page_height = size
                        reading_direction.after_page_size(comic)

                    try:
                        write_retrying(db, write)
                    except OperationalError as exc:
                        log.warning("Page size of %s not saved: %s", comic.path, exc)
                        ctx.fail_item(comic.id, str(exc))
            if failure is not None:
                ctx.fail_item(comic_id, str(failure))
        ctx.update(progress=len(ids))
    return f"Read the page size of {tally(ctx, read=read)['read']} comic(s)"


@handler("book_quality")
def _book_quality(ctx: JobContext, params: dict) -> str:
    """0.59: the automatic quality label of a book's quality versions (services/book_quality.py: a few PDF pages,
    the EPUB's package and a text sample, or sampled page headers of a CBZ). Library files only, read without any
    lock, written when the file is still the one measured (same size and mtime). Steps aside for urgent jobs."""
    from .services import book_versions
    from .services.unreadable import is_read_error

    measured = 0
    with session_scope() as db:
        ids = rest_only(params, params.get("comic_ids") or book_versions.pending_ids(db))
        ctx.update(total=len(ids))
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"measured": measured})
            comic = db.get(Comic, comic_id)
            if comic is None or comic.missing or comic.trashed or comic.library is None or comic.library.is_dump \
                    or not (params.get("again") or book_versions.needs_measure(comic)) \
                    or not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            before = book_versions.stamp(comic)
            db.commit()  # nothing open while the file is read
            iostats.record("archive_open")
            try:
                label, basis, _stamp = book_versions.measure_one(comic)
            except Exception as exc:  # noqa: BLE001 - one unreadable file stops nothing
                if not file_there(ctx, db, comic, exc):
                    continue
                if not is_read_error(exc) and not isinstance(exc, OSError):
                    log.exception("Quality of %s not measured", comic.path)
                ctx.fail_item(comic_id, str(exc)[:300])
                label, basis = None, json.dumps({"kind": "error", "error": str(exc)[:200]})
            measured += 1
            db.refresh(comic)
            if book_versions.stamp(comic) != before:
                continue  # the file changed meanwhile: the next look measures it again

            def write(comic=comic, label=label, basis=basis, before=before) -> None:
                comic.quality_label, comic.quality_basis, comic.quality_stamp = label, basis, before

            try:
                write_retrying(db, write)
            except OperationalError as exc:
                ctx.fail_item(comic_id, str(exc))
        ctx.update(progress=len(ids))
    return f"Measured {tally(ctx, measured=measured)['measured']} book file(s)"


def queue_page_sizes(db) -> int | None:
    """0.43: after new files or a duplicates pass, the page sizes the comparison still lacks (one cheap query)."""
    try:
        wanted = db.scalar(page_sizes_query().limit(1)) is not None
    finally:
        db.commit()
    return enqueue("page_sizes") if wanted else None


@handler("trash_comics")
def _trash_comics(ctx: JobContext, params: dict) -> str:
    """0.43: "Move to trash" of a large selection (services/bulk_trash.trash_many): each comic as the single
    button does it, each file committed on its own; a retry skips what is already in the trash."""
    from .services.bulk_trash import trash_many

    with session_scope() as db:
        out = trash_many(db, params.get("comic_ids") or [], with_files=params.get("with_files", True) is not False,
                         by=params.get("by"), ctx=ctx)
    msg = f"Moved {out['trashed']} comic(s) to the trash" + (f", {out['queued']} waiting for the Dump" if out["queued"] else "")
    if out["skipped"]:
        reasons = sorted({s["reason"] for s in out["skipped"]})
        msg += f"; skipped {len(out['skipped'])}: " + "; ".join(reasons)
    return msg


@handler("back_to_dump")
def _back_to_dump(ctx: JobContext, params: dict) -> str:
    """"Back to the Dump" (services/back_to_dump.py): on the fast lane holding FILES_LOCK and DUMP_LOCK as the
    user (FAST_FILE_JOBS, DUMP_EXCLUSIVE, OWNER_JOBS); each item (a book with all its files) checked again and
    committed on its own, then the Dump analysis of the files that came back."""
    from .services import back_to_dump

    with session_scope() as db:
        out = back_to_dump.run(db, params.get("comic_ids") or [], ctx=ctx)
    if out["comic_ids"]:
        enqueue("dump_analyze", {"comic_ids": out["comic_ids"]}, by_owner=True)
    msg = f"Back in the Dump: {out['moved']} item(s), {out['files']} file(s)"
    if out["skipped"]:
        reasons = sorted({s["reason"] for s in out["skipped"]})
        msg += f"; not moved {len(out['skipped'])}: " + "; ".join(reasons)
    return msg


@handler("tag_suggestions")
def _tag_suggestions(ctx: JobContext, params: dict) -> str:
    from .services.autotag import suggest

    with session_scope() as db:
        created = suggest(db)
    return f"New tag suggestions: {created}"


def language_ocr_query(again: bool = False):
    """Comics the OCR language detection may read. OCR of page images: comics and PDF books only; other e-books have
    no pages to render (their language comes from the file's own metadata at scan time) and attachments are never
    opened. 0.51: a book in a comic archive (CBZ, CBR, CB7, CBT) has page images. 0.39: a file a reader failed on
    waits for its retry (``again``)."""
    from .services.books import BOOK_ARCHIVE_EXTS

    return select(Comic).where(Comic.missing.is_(False), Comic.error.is_(None), Comic.page_count > 0,
                               *(() if again else (Comic.read_stamp.is_(None),)),
                               Comic.format != "attachment",
                               (Comic.format != "book") | (Comic.file_ext == ".pdf")
                               | Comic.library_id.in_(select(Library.id).where(Library.kind == "artbook"))
                               | Comic.file_ext.in_(sorted(BOOK_ARCHIVE_EXTS)))


@handler("detect_language")
def _detect_language(ctx: JobContext, params: dict) -> str:
    """OCR language detection. Without ids: comics of unknown language. 0.41: ``{"force": true, "language": X}``
    (Diagnostics "Detect again") runs it once more for comics whose language X was set by OCR (``language_source``
    "ocr"; never one set by hand, by the file, its name or the sidecar of a hand edit): the new answer replaces it,
    an unsure one gives what ``language.guess`` knows, the default language or none."""
    from .services.language import DEFAULT, from_page_images, guess, normalize
    from .services.library import locked_fields, save_sidecar
    from .services.pages import read_sample

    found = assumed = 0
    with session_scope() as db:
        default = normalize(settings_store.get_setting(db, "default_language") or "")
        q = language_ocr_query(again=bool(params.get("again")))
        redo = normalize(params.get("language") or "") if params.get("force") else None
        if params.get("force") and not redo:
            return "No language to detect again"
        if redo:  # only what OCR decided, also for ids (a requeue keeps these params)
            q = q.where(Comic.language == redo, Comic.language_source == "ocr")
        if params.get("comic_ids"):
            q = q.where(Comic.id.in_(params["comic_ids"]))
        elif not redo:
            q = q.where(Comic.language.is_(None))
        q = q.where(or_(Comic.locked_fields_json.is_(None), Comic.locked_fields_json.not_like('%"language"%')))
        ids = rest_only(params, list(db.scalars(q.with_only_columns(Comic.id))))
        ctx.update(total=len(ids))
        changed: list[int] = []
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, lambda: _requeue_changed("detect_language", params, changed),
                        {"found": found, "assumed": assumed, "items": i})
            comic = db.get(Comic, comic_id)
            if comic is None or not _fresh(db, comic) or "language" in locked_fields(comic) \
                    or not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            picks = sorted({min(2, comic.page_count - 1), comic.page_count // 2})
            # page reading and OCR without DUMP_LOCK; written under it only for the same file in the same place
            stamp = file_stamp(db, comic)
            db.commit()
            error, lang = None, None
            try:
                page_data = [data for _page, data in read_sample(comic, picks, 1600)]  # one archive pass
                lang = from_page_images(page_data)
            except Exception as exc:  # noqa: BLE001 - one broken file must not stop the job
                error = exc
                if not file_there(ctx, db, comic, exc):
                    continue
            with dump_write(db, comic, stamp) as current:
                if not current or "language" in locked_fields(comic):  # set by hand meanwhile: the user's
                    if not current and stamp is not None:
                        changed.append(comic.id)
                    continue
                if error is not None:
                    log.warning("Language detection failed for %s: %s", comic.path, error)
                    ctx.fail_item(comic.id, str(error))

                fallback = None
                if error is None and not lang:  # OCR is not sure: other evidence, else most comics are in the
                    # default language (English by default), which counts as not known (``language.known``)
                    fallback = guess(db, comic)
                    if not fallback or fallback == (redo, "ocr"):  # (never the answer under review from another format)
                        fallback = (default, DEFAULT) if default else None

                def write_failure(comic=comic, error=error) -> None:
                    note_unreadable(comic, error, "language")  # 0.39: never read again on its own

                def write(comic=comic, lang=lang, fallback=fallback) -> None:
                    if "language" in locked_fields(comic):  # set by hand while the database was busy
                        return
                    if redo and (comic.language != redo or comic.language_source != "ocr"):
                        return  # changed by someone else meanwhile: theirs
                    before = (comic.language, comic.language_source)
                    if lang:
                        comic.language, comic.language_source = lang, "ocr"
                    elif fallback:
                        comic.language, comic.language_source = fallback
                    elif redo:  # the earlier OCR answer is not confirmed and there is no default: unknown
                        comic.language, comic.language_source = None, None
                    if comic.language or (redo and before != (comic.language, comic.language_source)):
                        db.flush()
                        save_sidecar(db, comic)  # the sidecar keeps the language over a rescan: never the old one

                try:  # 0.40: a locked database is waited out, then costs this comic only, not the job
                    write_retrying(db, write if error is None else write_failure)
                except OperationalError as exc:
                    log.warning("Language of %s not saved: %s", comic.path, exc)
                    if error is None:
                        ctx.fail_item(comic.id, str(exc))
                    continue
                if lang or fallback and fallback[1] != DEFAULT:
                    found += error is None
                elif fallback:
                    assumed += 1
        ctx.update(progress=len(ids))
    _requeue_changed("detect_language", params, changed)
    n = tally(ctx, found=found, assumed=assumed, items=len(ids))
    return f"Detected {n['found']} of {n['items']}" + (
        f", assumed the default language for {n['assumed']}" if n["assumed"] else "")


@handler("page_previews")
def _page_previews(ctx: JobContext, params: dict) -> str:
    """Three inside pages per comic for "Allow spoilers", read in one pass and kept in the thumbnails folder.
    Only writes there (and the preview_json column); comics done for their current file are skipped."""
    from .services import previews

    if get_config().thumbs_fallback:
        return "The thumbnails disk is not available"  # never rebuilt from the library meanwhile
    built = 0
    with session_scope() as db:
        q = _previews_query()
        if params.get("comic_ids"):  # a retry or an explicit request: also comics tried before
            q = select(Comic).where(Comic.id.in_(params["comic_ids"]), Comic.missing.is_(False))
        ids = rest_only(params, list(db.scalars(q.with_only_columns(Comic.id).order_by(Comic.id))))
        ctx.update(total=len(ids))
        for i, comic_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"built": built})
            comic = db.get(Comic, comic_id)
            if comic is None or not _fresh(db, comic) or comic.missing or comic.trashed:
                continue
            if previews.is_done(comic) and (previews.stored(comic) or not params.get("comic_ids")):
                continue
            if not file_there(ctx, db, comic):
                continue
            ctx.update(progress=i, message=comic.file_name)
            failure: Exception | None = None
            picks: list[int] = []
            try:
                picks = previews.build(comic)
            except Exception as exc:  # noqa: BLE001 - one broken file must not stop the job
                if not file_there(ctx, db, comic, exc):
                    continue
                log.warning("Page previews failed for %s: %s", comic.path, exc)
                ctx.fail_item(comic.id, str(exc))
                failure = exc
            stored = comic.preview_json  # built (files written): kept for a write tried again after "locked"

            def write(comic=comic, stored=stored, failure=failure) -> None:
                if failure is None:
                    comic.preview_json = stored
                else:
                    previews.mark_failed(comic)  # not tried again until the file changes or a retry
                    note_unreadable(comic, failure, "previews")  # 0.39: a read failure only, never a cache write

            try:  # 0.40: a locked database costs this comic only (built again by a later run), not the job
                write_retrying(db, write)
            except OperationalError as exc:
                log.warning("Page previews of %s not saved: %s", comic.path, exc)
                if failure is None:
                    ctx.fail_item(comic.id, str(exc))
                continue
            built += bool(picks) and failure is None
        ctx.update(progress=len(ids))
    return f"Built previews for {tally(ctx, built=built)['built']} comics"


def _carry_thumbs(ctx: JobContext, old: Path, new: Path) -> tuple[int, int]:
    """Covers and previews from ``old`` into ``new``, file by file: a hard link on the same disk (instant),
    else a copy. A file already there with the same size is skipped. ``old`` keeps serving meanwhile.
    Returns (carried, failed); each failed file is a failed item (id: the comic id in its name)."""
    import os

    from .services.reader_cache import KEPT

    files = [f for name in KEPT if (old / name).is_dir() for f in (old / name).iterdir() if f.is_file()]
    ctx.update(progress=0, total=len(files))
    carried = failed = 0
    for i, src in enumerate(files):
        target = new / src.parent.name / src.name
        ctx.update(progress=i, message=src.name)
        try:
            if target.exists():
                if target.stat().st_size == src.stat().st_size:
                    continue
                target.unlink()
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(src, target)
            except OSError:  # another disk (or no hard links there): copy
                shutil.copy2(src, target)
            carried += 1
        except OSError as exc:
            log.warning("Thumbnails: cannot carry %s to %s: %s", src, target, exc)
            comic_id = src.name.split("_", 1)[0]
            ctx.fail_item(int(comic_id) if comic_id.isdecimal() else 0, f"{src.parent.name}/{src.name}: {exc}")
            failed += 1
    ctx.update(progress=len(files))
    return carried, failed


@handler("move_thumbs")
def _move_thumbs(ctx: JobContext, params: dict) -> str:
    """The thumbnails folder moves: covers and previews are carried over first (the old folder keeps serving
    them), then the app switches, then whatever was written into the old folder meanwhile follows and the
    old copies are removed. Never rebuilt from the library files, never dropped: when a file cannot be carried,
    the app stays on the old folder (first pass) or the old folder is kept (final sweep, remembered in
    ``_thumbs_left_in`` so a retry finishes the move)."""
    from .config import set_thumbs_override
    from .services import reader_cache

    cfg = get_config()
    folder, value = Path(params["folder"]), params.get("value", "")
    with session_scope() as db:
        left_in = settings_store.get_setting(db, "_thumbs_left_in") or ""
    # "from": the start-up move out of the data folder (RC_THUMBS_DIR newly set: the app already switched);
    # a retry after a final sweep that left files behind continues from that folder
    if params.get("from"):
        old = Path(params["from"])
    elif left_in and cfg.thumbs_root == folder and Path(left_in) != folder:
        old = Path(left_in)
    else:
        old = cfg.thumbs_root
    carried, failed = _carry_thumbs(ctx, old, folder) if old != folder else (0, 0)
    if failed and not params.get("from") and cfg.thumbs_root == old:
        log.warning("Thumbnails folder: %d files could not be copied to %s; staying on %s", failed, folder, old)
        return (f"Copied {carried}; {failed} could not be copied — still using the old folder {old} "
                "(retry to finish the move)")
    with session_scope() as db:
        settings_store.set_setting(db, "thumbs_path", value)
        settings_store.set_setting(db, "_thumbs_marked", str(folder))
    set_thumbs_override(value or None)
    if old != folder and cfg.thumbs_root == folder:  # switched (the new disk is usable): finish the move
        if not failed:
            ctx.update(message="Final sweep")
            more, failed = _carry_thumbs(ctx, old, folder)
            carried += more
        with session_scope() as db:
            settings_store.set_setting(db, "_thumbs_left_in", str(old) if failed else "")
        if failed:
            log.warning("Thumbnails folder: %d files could not be copied from %s; the old folder is kept",
                        failed, old)
            return (f"Moved {carried}; {failed} could not be copied — the old folder {old} was kept "
                    "(retry to finish the move)")
        reader_cache.drop_kept(old)
    log.info("Thumbnails folder: %s -> %s, %d files carried over", old, cfg.thumbs_root, carried)
    return f"Moved {carried} covers and page previews to {cfg.thumbs_root}"


@handler("library_move")
def _library_move(ctx: JobContext, params: dict) -> str:
    """A library move's file work (services/library_move.py): the copy with its switch, "Check again", the cancel
    that removes a partial copy, the removal of the old copy. Tier 1 holding FILES_LOCK: no other job moves files
    meanwhile; the library stays readable at its old place until the switch."""
    from .services import library_move

    return library_move.run_job(ctx, params)


@handler("library_move_scan")
def _library_move_scan(ctx: JobContext, params: dict) -> str:
    """A library move's read-only step: measuring the library (copy mode) or checking the new folder (manual mode)."""
    from .services import library_move

    return library_move.run_scan(ctx, params)


@handler("move_reader_cache")
def _move_reader_cache(ctx: JobContext, params: dict) -> str:
    """The reader cache moves: new extractions go to the new disk at once; the old working copies are dropped
    folder by folder (they are rebuilt from the library on the next read). ``_reader_cache_left``: the folders still
    holding old copies, so what a stop leaves there is dropped by the next run."""
    from .config import set_reader_override
    from .services.archive import rmtree_quiet
    from .services.reader_cache import WORKING, drop_copies

    cfg = get_config()
    folder, value = Path(params["folder"]), params.get("value", "")
    with session_scope() as db:
        left = list(dict.fromkeys([*(settings_store.get_setting(db, "_reader_cache_left") or []), str(cfg.reader_root)]))
        settings_store.set_setting(db, "reader_cache_path", value)
        settings_store.set_setting(db, "_reader_cache_marked", str(folder))
        settings_store.set_setting(db, "_reader_cache_left", left)
    set_reader_override(value or None)
    dropped = 0
    olds = [Path(p) for p in left if Path(p) != cfg.reader_root]
    if olds:
        copies = [d for old in olds for name in WORKING if (old / name).is_dir() for d in (old / name).iterdir()]
        ctx.update(total=len(copies))
        for i, d in enumerate(copies):
            yield_point(ctx, [str(d) for d in copies[i:]], done={"dropped": dropped})
            ctx.update(progress=i, message=d.name)
            if d.is_dir():
                rmtree_quiet(d)
            else:
                d.unlink(missing_ok=True)
            dropped += 1
        for old in olds:
            drop_copies(old)
        ctx.update(progress=len(copies))
    with session_scope() as db:
        settings_store.set_setting(db, "_reader_cache_left", [])
    return (f"Reader cache: {cfg.reader_root}; removed {tally(ctx, dropped=dropped)['dropped']} working copies from "
            f"{', '.join(str(p) for p in olds) or cfg.reader_root}")


def wait_idle(timeout: float = 30) -> None:
    """Test helper: block until the queue is drained."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if _queue.empty() and _fast_queue.empty() and not _live:
            return
        time.sleep(0.1)


@handler("check_new_volumes")
def _check_new_volumes(ctx: JobContext, params: dict) -> str:
    """Asks ComicVine for the issue list of each manga series due for a check (one cached call per series) and
    stores the volumes newer than the user's last one. Touches no comic, file or sidecar. When ComicVine cannot be
    reached for two series in a row the run stops; the daily run asks again."""
    from .services import releases
    from .services.comicvine import (AUTO_OFF_MESSAGE, ComicVine, ComicVineError, automatic_allowed, is_limit, is_off,
                                     is_unavailable)

    with session_scope() as db:
        if not automatic_allowed(db):  # 0.46: no automatic ComicVine (the series page's button still asks)
            return f"Not run: {AUTO_OFF_MESSAGE}"
        try:
            cv = ComicVine(settings_store.get_setting(db, "comicvine_api_key"))
        except ComicVineError as exc:
            return str(exc)
        ids = rest_only(params, [s.id for s in releases.due_series(db, force=bool(params.get("force")))])
        ctx.update(total=len(ids))
        found = down = 0
        for i, series_id in enumerate(ids):
            yield_point(ctx, ids[i:], db, done={"found": found, "items": i})
            s = db.get(Series, series_id, populate_existing=True)
            if s is None:  # merged or deleted since the run began
                continue
            ctx.update(progress=i, message=f"ComicVine: {s.name}")
            try:
                found += bool(releases.check_series(db, cv, s))
                down = 0
            except ComicVineError as exc:
                if is_limit(exc) or is_off(exc) or "api key" in str(exc).lower():
                    later = defer_for_comicvine(db, "check_new_volumes", params) if is_limit(exc) else ""
                    db.commit()
                    return f"Stopped: {exc} (checked {i} series)" + later
                down = down + 1 if is_unavailable(exc) else 0
                why = str(exc)
                releases.remember_failure(s, why, again=releases.OUTAGE_AGAIN if down else releases.CHECK_EVERY)
            try:
                db.commit()
            except StaleDataError:  # this one was merged or deleted while ComicVine was asked
                db.rollback()
            if down > 1:
                return f"Stopped: {why} (checked {i + 1 - down} series)"
        ctx.update(progress=len(ids))
    n = tally(ctx, found=found, items=len(ids))
    return f"Checked {n['items']} manga series, {n['found']} with new volumes"


@handler("send_to_kindle")
def _send_to_kindle(ctx: JobContext, params: dict) -> str:
    """0.56: one book by e-mail to the user's Send to Kindle address (services/send_reader.py); main lane, tier 2."""
    from .services import send_reader

    with session_scope() as db:
        return send_reader.run_send_kindle(db, ctx, params)


@handler("pdf_epub")
def _pdf_epub(ctx: JobContext, params: dict) -> str:
    """1.4: an EPUB copy of a book's PDF (services/pdf_epub.py); main lane (it reads the PDF), the user's tier. With
    "Improve the structure with AI" it hands the rebuilt text to ``pdf_epub_ai`` instead of filing the EPUB."""
    from .services import pdf_epub

    with session_scope() as db:
        try:
            return pdf_epub.run(db, ctx, params)
        except pdf_epub.PdfEpubError as exc:
            raise JobRefused(str(exc)) from None


@handler("pdf_epub_ai")
def _pdf_epub_ai(ctx: JobContext, params: dict) -> str:
    """1.4: the AI's roles (paragraph, heading, joins the one before) over the rebuilt text of a PDF, then the EPUB is
    written and filed (services/pdf_epub.py); AI lane, the user's tier."""
    from .services import pdf_epub

    with session_scope() as db:
        try:
            return pdf_epub.run_ai(db, ctx, params)
        except pdf_epub.PdfEpubError as exc:
            raise JobRefused(str(exc)) from None


@handler("convert_book")
def _convert_book(ctx: JobContext, params: dict) -> str:
    """0.56: a book's KEPUB (or EPUB) for a Kobo, kept in the conversion cache; the library file is only read."""
    from .services import send_reader

    with session_scope() as db:
        return send_reader.run_convert(db, ctx, params)
