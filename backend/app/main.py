import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import select
from starlette.requests import ClientDisconnect

from . import env_values, maintenance_mode, install_language, iostats, jobs, settings_store, setup_state
from .compression import ImmutableAssets, TextGZip
from .http_guards import BodyLimit, SecurityHeaders
from .api import (admin, articles, audiobooks, auth, books, comics, corrections, crosspoint, extras, kosync, library,
                  library_moves, lists, manage, mcp, now_reading, opds, own_files, plans, podcasts, reader, reading,
                  saved_views, setup, video_subtitles, video_youtube, videos, watch_later)
from .config import APP_NAME, APP_VERSION, get_config
from .db import ReleaseDb, create_schema, init_engine, session_scope
from .models import KIND_ARTBOOK, KIND_COMIC, Library, User
from .security import require_admin
from .services import data_version, library_disk, write_guard
from .services.client_ip import ForwardedHeaders
from .services.library import (
    add_audiobooks_library,
    add_books_library,
    add_videos_library,
    clear_placeholder_numbers,
    drop_volume_authors_outside_manga,
    fill_authors_from_cached_volumes,
    fix_dump_manga_direction,
)

log = logging.getLogger("reallibrary")


def _drop_moved_reader_cache(cfg) -> None:
    """The reader cache lives elsewhere now (RC_READER_CACHE_DIR or the admin's choice): the extracted copies
    left in the data folder are working copies only (never library files), so they are removed."""
    from .services.reader_cache import drop_copies

    if cfg.reader_root != cfg.cache_dir:  # never while falling back: then the data folder is the cache
        drop_copies(cfg.cache_dir)


def _move_thumbs_out_of_data(cfg, value: str) -> None:
    """The thumbnails folder lives elsewhere now (RC_THUMBS_DIR newly set): covers and previews left in the
    data folder are carried over once by a job (never dropped: rebuilding them reads every comic file).
    Meanwhile they are still served from the data folder (pages.cover_bytes looks there too)."""
    from .services.reader_cache import KEPT

    if cfg.thumbs_root != cfg.cache_dir and any((cfg.cache_dir / name).is_dir() for name in KEPT):
        jobs.enqueue("move_thumbs", {"folder": str(cfg.thumbs_root), "value": value, "from": str(cfg.cache_dir)})


def artbooks_book_format(db) -> int:
    """0.28: an artbook's format is "book". Artbooks filed earlier as "artbook", "tpb", ... get it once
    (database and sidecar; no file moves). Returns how many changed."""
    from .models import FMT_ATTACHMENT, FMT_BOOK, Comic
    from .services.db_statistics import of_libraries
    from .services.library import save_sidecar

    artbooks = select(Library.id).where(Library.kind == KIND_ARTBOOK, Library.is_dump.is_(False))
    rows = list(db.scalars(select(Comic).where(
        of_libraries(db, artbooks), Comic.format.not_in((FMT_BOOK, FMT_ATTACHMENT)))))
    for comic in rows:
        comic.format = FMT_BOOK
        comic.collected_status = "na" if comic.collected_status == "pending" else comic.collected_status
    db.flush()
    for comic in rows:
        if not comic.missing and not comic.trashed:
            try:
                save_sidecar(db, comic)
            except Exception as exc:  # noqa: BLE001 - the database holds it; the next write makes the sidecar
                log.warning("Artbook %s: sidecar not written: %s", comic.path, exc)
    if rows:
        log.info("Migration: %d artbooks have the format Book now", len(rows))
    return len(rows)


def _add_magazines_library(db, path: Path) -> bool:
    from .services.magazines import add_magazines_library

    return add_magazines_library(db, path)  # installs made before magazines get the library


def _mark_dump_covers(db) -> None:
    from .services.dump_extras import mark_dump_covers

    mark_dump_covers(db)  # covers 0.72 imported from the Dump keep being linked by their names


# The libraries a fresh install had before the setup wizard: kept for an install that is set up but has
# no library at all, and for the tests. The wizard offers the same kinds (services/setup.py DEFAULT_LIBRARIES).
def create_default_libraries(db, cfg) -> None:
    from .services.setup import DEFAULT_LIBRARIES

    for kind, name, folder, order in DEFAULT_LIBRARIES:
        db.add(Library(name=name, path=str(cfg.library_dir / folder), kind=kind, is_dump=False, sort_order=order))
    db.add(Library(name="Dump", path=str(cfg.dump_dir or cfg.library_dir / "Dump"), kind=KIND_COMIC, is_dump=True,
                   sort_order=99))


def bootstrap() -> None:
    """Schema + default libraries (Comics, Manga) and the Dump inbox."""
    cfg = get_config()
    from .services import data_lists

    data_lists.load_all()  # the shipped lists (app/data/*.json): a broken file stops the start with its name
    init_engine()
    create_schema()
    with session_scope() as db:
        # a fresh install (empty database) is set up by the wizard (api/setup.py): no default libraries,
        # no folders, no jobs until its Finish; an install made before the wizard is marked done (setup_state)
        pending = setup_state.resolve(db)
        # the language of the names on disk and of the book-tag vocabulary: chosen once, never changed
        install_language.resolve(db, pending)
        if pending:
            log.info("First start: open the app in a browser to run the setup wizard (nothing is created before)")
        elif db.scalar(select(Library.id).limit(1)) is None:
            create_default_libraries(db, cfg)  # set up, yet no library at all (never after the wizard): as before
        if not pending and (kept := settings_store.keep_old_defaults(db)):  # before anything reads them
            log.info("Settings kept at their values from before this version: %s", ", ".join(kept))
        settings_store.migrate_ai_providers(db)  # the single AI provider of older versions -> ai_providers
        settings_store.migrate_ai_priority(db)  # the provider of the automatic fill -> #1 of the priority order
        if settings_store.migrate_openrouter(db):  # "openai" + openrouter.ai address -> kind openrouter
            log.info("AI providers on openrouter.ai are of the kind OpenRouter now (web search: test it again)")
        dropped = settings_store.drop_dead_settings(db)  # 0.74: legacy keys nobody reads (carried over first)
        if dropped:
            log.info("Settings no longer used are gone: %s", ", ".join(dropped))
        from .services.maintenance import fix_moved_mount

        fix_moved_mount(db, cfg.library_dir)  # the collection mounted under a new name: stored paths follow
        from .services.trash import repair_double_items

        repair_double_items(db)  # a comic trashed twice at once by 0.25 or older: the empty second item goes
        from .services.audiobooks import recover_moves

        recover_moves(db)  # an audiobook move a crash left half done is finished or undone
        from .services.safe_move import RESPELL

        recover_moves(db, kind=RESPELL, done=lambda _data: False)  # a name caught between two spellings goes back
        from .services.replace import recover as recover_replaces

        recover_replaces(db)  # a file on its way to replace another goes back, and so does the old one
        from .services.organizer import recover_accepts

        recover_accepts(db)  # a Dump file whose accept was cut off in the middle of its move is back in the Dump
        from .services.trash import recover as recover_trash

        recover_trash(db)  # and one cut off on its way into the trash or out of it goes back where it was
        from .services.videos import recover_moves as recover_video_moves

        recover_video_moves(db)  # the same for a video course's move
        from .services.podcasts import recover_moves as recover_podcast_moves

        recover_podcast_moves(db)  # and for a podcast's (or one episode file's)
        from .services.articles import recover_moves as recover_article_moves

        recover_article_moves(db)  # and for a saved article's trip to the trash and back
        from .services.watch_later import recover as recover_watch, recover_moves as recover_watch_moves

        recover_watch_moves(db)  # and for a Watch later video's
        recover_watch(db)  # downloads an app stop cut off say so; their staging folders go
        from .services.library_move import drop_stale_markers

        drop_stale_markers(db)  # a library move cut off right after its switch left its marker in the new folder
        from .services import book_marks, left_behind

        left_behind.settle_up(db)  # what is kept by the id of an item that is gone: before a new one gets the id
        # one-time passes over data imported by older builds (each remembered in _startup_passes_done); not before
        # the wizard ends (the library passes would add libraries): its Finish marks them done (FRESH_INSTALL_PASSES)
        for key, step in () if pending else (("placeholder_numbers", clear_placeholder_numbers),
                          ("dump_manga_direction", fix_dump_manga_direction),
                          ("volume_authors_rollback", drop_volume_authors_outside_manga),
                          ("cached_volume_authors", fill_authors_from_cached_volumes),
                          ("books_library", lambda db: add_books_library(db, cfg.library_dir / "Books")),
                          ("artbooks_book_format", artbooks_book_format),
                          ("audiobooks_library", lambda db: add_audiobooks_library(db, cfg.library_dir / "Audiobooks")),
                          ("videos_library", lambda db: add_videos_library(db, cfg.library_dir / "Videos")),
                          ("magazines_library", lambda db: _add_magazines_library(db, cfg.library_dir / "Magazines")),
                          ("dump_cover_origin", _mark_dump_covers),
                          ("book_marks", book_marks.gather)):
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if key not in done:
                step(db)
                settings_store.set_setting(db, "_startup_passes_done", done + [key])
        from .services.library import settle_books_meta

        settle_books_meta(db)  # 0.29: nothing in Books waits for ComicVine (every start: cheap, idempotent)
        from .services.organizer import backfill_series_keys

        if n := backfill_series_keys(db):  # 0.32: proposals of older versions get their stored series key
            log.info("Dump: series key stored for %d proposals", n)
        trash = settings_store.trash_dir(db)
        from .services.library import missing_dump_hints

        kinds = set(db.scalars(select(Library.kind).where(Library.is_dump.is_(False))))
        for lib in () if pending else db.scalars(select(Library)).all():
            library_disk.remember(db, lib)  # a disk that goes away later is noticed (services/library_disk.py)
            if lib.in_place:  # an in-place library's folder is only read: never made, nothing made in it
                continue
            if library_disk.away(db, lib):  # nothing under a mount point that waits for its disk
                log.error("Library %s: the disk of its folder %s is not there. Nothing is written to it and none of "
                          "its files is taken for missing until it is back", lib.name, lib.path)
                continue
            # the Dump's kind folders; an existing "books" counts as Books, "Audiobooki" as Audiobooks; an optional
            # kind's folder (Podcasts) only while a library of it exists
            for folder in [Path(lib.path), *(missing_dump_hints(Path(lib.path), kinds) if lib.is_dump else [])]:
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    log.warning("Cannot create %s: %s", folder, exc)
        from .services.write_guard import writes_allowed

        try:
            if not pending and writes_allowed(trash):  # the wizard chooses the trash folder
                trash.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        watch = settings_store.get_setting(db, "watch_enabled")
        # A self-signed certificate can restart the server immediately after Finish.
        # The scheduler owns the first scan, including when we missed its time while down.
        scheduled_scan = settings_store.get_setting(db, jobs.SCAN_TONIGHT)
        from .config import set_reader_override

        set_reader_override(settings_store.get_setting(db, "reader_cache_path") or None)
        from .services import reader_cache

        if cfg.reader_cache_preferred and cfg.reader_cache_preferred != cfg.cache_dir:
            reader_cache.mark_once(db, cfg.reader_cache_preferred)
        if cfg.reader_fallback:
            log.warning("Reader cache disk %s is missing: extracting into %s meanwhile (slower unless it is an SSD)",
                        cfg.reader_cache_preferred, cfg.cache_dir)
        from .config import set_thumbs_override

        thumbs_value = settings_store.get_setting(db, "thumbs_path") or ""
        set_thumbs_override(thumbs_value or None)
        if cfg.thumbs_preferred and cfg.thumbs_preferred != cfg.cache_dir:
            reader_cache.mark_once(db, cfg.thumbs_preferred, "thumbs")
        if cfg.thumbs_fallback:
            log.warning("Thumbnails disk %s is missing: covers and page previews show again when it returns",
                        cfg.thumbs_preferred)
    _drop_moved_reader_cache(cfg)
    from .services import unreadable

    unreadable.remove_check_leftovers()  # 0.39: full-page checks a restart cut short (before any job runs)
    _clean_arc_names()  # 0.69: before any job runs (a scan writes the same tags and sidecars)
    _omnibus_formats()  # 0.70: before any job runs (a scan reads the sidecars it rewrites)
    _annual_formats()  # 1.7: likewise
    _one_shot_issues_once()  # before the run choices: the matcher reads the formats
    _magazine_ocr_once()  # before any job runs: no page of a magazine is read for collected issues
    _run_choices_once()  # 1.7: before any job runs (an accept reads the answers)
    # With watching on, one startup pass catches changes made while the app was down.
    jobs.start(initial_scan=bool(watch) and not pending and not scheduled_scan)
    _read_search_index()
    _move_thumbs_out_of_data(cfg, thumbs_value)
    _index_content_once()
    _fill_after_ban_once()
    _retry_fixed_unreadable_once()
    _book_versions_once()
    from .services import book_pages

    book_pages.queue_once()  # e-books read by older versions: their text length (estimated pages), once
    _clean_isbn_names()
    _book_names_once()
    _book_authors_once()  # before the names pass: its cycles group books by author
    _book_titles_once()
    _publisher_names_once()
    _dump_repropose_once()
    _link_book_authors()
    _dump_attachments()
    _dump_book_attachments()
    _issn_read()
    _corrections_after_update()


def _read_search_index() -> None:
    """The search index of a large library is read in the background, not by the first search."""
    from .services import item_search

    try:
        item_search.warm()
    except Exception:  # never stops the app: the first search tries again
        log.exception("Cannot read the library into the search index")


def _corrections_after_update() -> None:
    """The corrections review (services/corrections.py) looks at the stored values once with the rules of a new
    version: background work, database only. One setting read on every other start."""
    from .services import corrections

    try:
        corrections.queue_if_new()
    except Exception:  # noqa: BLE001 - a proposal list must never stop the start
        log.exception("Looking for corrections after an update failed")


def _issn_read() -> None:
    """Magazine issues scanned before the ISSN was read (services/issn.py) are read for it by the
    background job ``issn_read``. Every start; one query when there is nothing to do; nothing queued while such a job
    waits or runs. A scan marks every issue it reads, so the set only falls."""
    from sqlalchemy import select

    from .models import Job
    from .services.issn import unread_ids

    try:
        with session_scope() as db:
            if not unread_ids(db):
                return
            waiting = db.scalar(select(Job.id).where(Job.type == "issn_read",
                                                     Job.status.in_(("queued", "running"))).limit(1))
        if waiting is None:
            jobs.enqueue("issn_read")
    except Exception:  # never stops the app
        log.exception("Cannot queue the magazine ISSN reading")


def _dump_attachments() -> None:
    """Dump files in a series folder's "Attachments" proposed before this version (as a series
    of their own) are proposed again as extras of the folder's series (services/dump_extras.py). Every start; one
    query when there is nothing to do."""
    from .services import dump_extras

    try:
        with session_scope() as db:
            ids = dump_extras.unmarked_attachments(db)
        if ids:
            log.info("Dump: %d file(s) in Attachments folders proposed again as extras of their series", len(ids))
            jobs.queue_dump_analysis(ids)
    except Exception:  # never stops the app
        log.exception("Cannot re-propose the Dump attachments")


def _dump_book_attachments() -> None:
    """ZIP/RAR/7Z files in Dump/Books read by an older version as broken e-books ("Not an e-book
    format: .zip") are proposed again: the proposal reads them as attachments and puts them with the book of the
    same name (services/dump_attachments.py). Every start; one query when there is nothing to do."""
    from .services import dump_attachments

    try:
        with session_scope() as db:
            ids = dump_attachments.misread(db)
        if ids:
            log.info("Dump: %d attachment file(s) in Dump/Books proposed again as attachments", len(ids))
            jobs.queue_dump_analysis(ids)
    except Exception:  # never stops the app
        log.exception("Cannot re-propose the Dump/Books attachments")


def _clean_arc_names() -> None:
    """0.69: story arcs stored with ComicVine's quoted series prefix ('"Avengers" Fear Itself')
    get the clean name through the tag merge (services/tag_merge.clean_arc_names): one "Recent merges" row with its
    Undo each, sidecars rewritten, files not moved, ComicInfo.xml queued only when an admin writes it. Every start;
    a quick query when there is nothing to do, an undone merge is not made again."""
    from .models import Comic
    from .services.tag_merge import clean_arc_names, write_sidecars

    try:
        with session_scope() as db:
            out = clean_arc_names(db)
        if not out["merged"]:
            return  # the arcs left as they are (an undone merge, ...) are the same on every start: no log line
        for m in out["merged"]:
            log.info("Story arc names: %s -> %s (%d comics)", ", ".join(m["members"]), m["target"], m["comics"])
        if out["skipped"]:
            log.info("Story arc names: %d left as they are (%s)", len(out["skipped"]),
                     ", ".join(f"{s['name']}: {s['why']}" for s in out["skipped"][:10]))
        if out["comic_ids"]:
            with session_scope() as db:
                write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(out["comic_ids"])))))
            jobs.queue_comicinfo(out["comic_ids"])
    except Exception:  # a name clean-up never stops the app
        log.exception("Cannot clean the story arc names")


def _omnibus_formats() -> None:
    """0.70: comics filed as TPBs although their file name says "Omnibus" become omnibuses
    (services/omnibus_formats.fix): logged with an Undo in Admin -> Libraries -> Naming, sidecars rewritten, no file
    moved. Every start; a quick query when there is nothing to do, an undone fix locks the format."""
    from .models import Comic
    from .services import omnibus_formats
    from .services.tags import write_sidecars

    try:
        with session_scope() as db:
            out = omnibus_formats.fix(db)
        if out["item_ids"]:
            log.info("Omnibus formats: %d Dump proposals say omnibus now", len(out["item_ids"]))
        if out["comic_ids"]:
            log.info("Omnibus formats: comics %s were TPBs with \"Omnibus\" in the file name, now omnibuses (Undo: "
                     "Admin -> Libraries -> Naming)", ", ".join(map(str, out["comic_ids"])))
            with session_scope() as db:
                write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(out["comic_ids"])))))
    except Exception:  # a format fix never stops the app
        log.exception("Cannot fix the omnibus formats")


def _annual_formats() -> None:
    """1.7: comics stored as issues or one-shots although their file name says "Annual" become annuals
    (services/annual_formats.fix): logged with an Undo in Admin -> Libraries -> Naming, sidecars rewritten, no file
    moved. Every start; a quick query when there is nothing to do, an undone fix locks the format."""
    from .models import Comic
    from .services import annual_formats
    from .services.tags import write_sidecars

    try:
        with session_scope() as db:
            out = annual_formats.fix(db)
        if out["item_ids"]:
            log.info("Annual formats: %d Dump proposals say annual now", len(out["item_ids"]))
        if out["comic_ids"]:
            log.info("Annual formats: comics %s had \"Annual\" in the file name, now annuals (Undo: "
                     "Admin -> Libraries -> Naming)", ", ".join(map(str, out["comic_ids"])))
            with session_scope() as db:
                write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(out["comic_ids"])))))
    except Exception:  # a format fix never stops the app
        log.exception("Cannot fix the annual formats")
def _one_shot_issues_once() -> None:
    """Numbered issues an older Dump rule stored as one-shots become issues (services/one_shot_formats.py). Once."""
    from sqlalchemy import select

    from .models import Comic
    from .services import one_shot_formats
    from .services.tags import write_sidecars

    key = "one_shot_issues"
    try:
        with session_scope() as db:
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if key in done:
                return
            ids = one_shot_formats.fix(db)
            settings_store.set_setting(db, "_startup_passes_done", done + [key])
        if ids:
            log.info("One-shot formats: %d numbered comics are issues now: %s", len(ids), ", ".join(map(str, ids)))
            with session_scope() as db:
                write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(ids)))))
    except Exception:  # a format fix never stops the app
        log.exception("Cannot fix the one-shot formats")


def _magazine_ocr_once() -> None:
    """Magazines an older version searched for collected issues lose that status (services/magazines.py). Once."""
    from sqlalchemy import select

    from .models import Comic
    from .services import magazines
    from .services.tags import write_sidecars

    key = "magazine_collected_status"
    try:
        with session_scope() as db:
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if key in done:
                return
            ids = magazines.clear_collected(db)
            settings_store.set_setting(db, "_startup_passes_done", done + [key])
        if ids:
            with session_scope() as db:
                write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(ids)))))
    except Exception:  # never stops the app
        log.exception("Cannot clear the collected-issues status of the magazines")


def _run_choices_once() -> None:
    """1.7: the Dump files waiting for the user's pick of a run are asked again once (``run_match.refresh_uncertain``),
    so volumes named like the file can decide them. Database only; a pick the user made stays."""
    from .services import run_match

    key = "run_choices_same_name_17"
    try:
        with session_scope() as db:
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if key in done:
                return
            asked = run_match.refresh_uncertain(db)
            settings_store.set_setting(db, "_startup_passes_done", done + [key])
        if asked:
            log.info("Dump: %d files waiting for a run choice were asked again", asked)
    except Exception:  # never stops the app
        log.exception("Cannot ask the Dump run choices again")


def _book_names_once() -> None:
    """Books read before the Anna's Archive names were read in full get the authors, publisher,
    year and ISBN their name says, never over a value or a user's own edit (services/book_names.py); the Dump books
    that changed are proposed again. Once, database only."""
    from .services import book_names

    key = "book_names_annas"
    try:
        with session_scope() as db:
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if key in done:
                return
            out = book_names.refill_all(db)
            settings_store.set_setting(db, "_startup_passes_done", done + [key])
        if out["changed"]:
            log.info("Book names: %d books filled from their Anna's Archive file names", len(out["changed"]))
        if out["changed_dump"]:
            jobs.queue_dump_analysis(out["changed_dump"])
    except Exception:  # never stops the app
        log.exception("Cannot read the book names again")


def _book_titles_once() -> None:
    """Book names that are a shop slug, end in ". eBook. Pdf", hold a whole Anna's Archive name as the
    series, or miss the cycle their titles show (services/book_titles.py). Queued as the background
    job ``book_titles_pass`` (main lane, tier 3, batches, resumable) instead of running here while the app starts (it
    held the write lock for the whole pass on a large library); the job marks the pass done when it ends.
    Nothing is queued while such a job waits or runs (a restart resumes it)."""
    from sqlalchemy import select

    from .models import Job
    from .services import book_titles

    try:
        with session_scope() as db:
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if book_titles.PASS_KEY in done:
                return
            waiting = db.scalar(select(Job.id).where(Job.type == book_titles.PASS_JOB,
                                                     Job.status.in_(("queued", "running"))).limit(1))
        if waiting is None:  # enqueue() writes through its own connection: after the session above is closed
            if jobs.enqueue(book_titles.PASS_JOB) is not None:  # None while setup is pending
                log.info("Book names: the one-time pass is queued (job %s)", book_titles.PASS_JOB)
    except Exception:  # never stops the app
        log.exception("Cannot queue the book names pass")


def _book_authors_once() -> None:
    """Book authors stored by older builds (e.g. as "Surname; Given; Surname; Given") put
    in order once (services/book_author_names.py): the background job ``book_authors_pass`` (main lane, tier 3),
    marked done when it ends; it replaces 0.79's start pass ``book_author_people``. Nothing is queued while such a job waits or runs."""
    from sqlalchemy import select

    from .models import Job
    from .services import book_author_names

    try:
        with session_scope() as db:
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if book_author_names.PASS_KEY in done:
                return
            waiting = db.scalar(select(Job.id).where(Job.type == book_author_names.PASS_JOB,
                                                     Job.status.in_(("queued", "running"))).limit(1))
        if waiting is None:
            if jobs.enqueue(book_author_names.PASS_JOB) is not None:  # see _book_titles_once
                log.info("Book authors: the one-time pass is queued (job %s)", book_author_names.PASS_JOB)
    except Exception:  # never stops the app
        log.exception("Cannot queue the book authors pass")


def _publisher_names_once() -> None:
    """Book publisher names written in many ways (e.g. a full company name with its street address
    = the publisher's short name) made one, once (services/publisher_names.py): the background job
    ``publisher_names_pass`` (main lane, tier 3), marked done when it ends. Nothing is queued while such a job waits or runs (a restart resumes it)."""
    from sqlalchemy import select

    from .models import Job
    from .services import publisher_names

    try:
        with session_scope() as db:
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if publisher_names.PASS_KEY in done:
                return
            waiting = db.scalar(select(Job.id).where(Job.type == publisher_names.PASS_JOB,
                                                     Job.status.in_(("queued", "running"))).limit(1))
        if waiting is None:
            if jobs.enqueue(publisher_names.PASS_JOB) is not None:  # see _book_titles_once
                log.info("Publisher names: the one-time pass is queued (job %s)", publisher_names.PASS_JOB)
    except Exception:  # never stops the app
        log.exception("Cannot queue the publisher names pass")


def _dump_repropose_once() -> None:
    """Dump proposals made before the magazine hint and the book names (0.77) are proposed again once
    (services/dump_repropose.py): the background job ``dump_repropose`` (main lane, tier 3, after the book names pass
    queued above), marked done when it ends. Nothing is queued while such a job waits or runs (a restart resumes it)."""
    from sqlalchemy import select

    from .models import Job
    from .services import dump_repropose

    try:
        with session_scope() as db:
            done = settings_store.get_setting(db, "_startup_passes_done") or []
            if dump_repropose.PASS_KEY in done:
                return
            waiting = db.scalar(select(Job.id).where(Job.type == dump_repropose.JOB,
                                                     Job.status.in_(("queued", "running"))).limit(1))
        if waiting is None:  # enqueue() writes through its own connection: after the session above is closed
            if jobs.enqueue(dump_repropose.JOB) is not None:  # see _book_titles_once
                log.info("Dump: proposing the Dump files again once with the current rules (job %s)",
                         dump_repropose.JOB)
    except Exception:  # never stops the app
        log.exception("Cannot queue the Dump proposals refresh")


def _link_book_authors() -> None:
    """0.56: books waiting for their author links (the one-time pass of migrations._link_book_authors, edits made
    while the app was down) are linked at startup (database only; usually a few books, milliseconds)."""
    try:
        if n := jobs.link_book_authors():
            log.info("Book authors: %d books linked", n)
    except Exception:  # never stops the app: the scheduler tries again every minute
        log.exception("Cannot link book authors")


def _clean_isbn_names() -> None:
    """0.30: an ISBN in brackets left in book titles and series names by older versions (database only, a quick
    query when there is nothing to do)."""
    from .services import isbn_names

    try:
        with session_scope() as db:
            if n := isbn_names.clean_names(db):
                log.info("Book names: ISBN taken out of %d titles or series names", n)
            isbn_names.isbn13_everywhere(db)  # 0.31: one form for every stored ISBN
    except Exception:  # a name clean-up never stops the app
        log.exception("Cannot clean ISBNs out of book names")


def _index_content_once() -> None:
    """After the update that added the "same pages" hash: one background pass gives the comics already in the
    libraries theirs (archive directories only, see jobs._content_hashes). Comics added later get it when they
    are scanned; the job is queued again only if some are left without one (jobs._follow_up)."""
    key = "content_hashes"
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        if key in done:
            return
        settings_store.set_setting(db, "_startup_passes_done", done + [key])
        waiting = db.scalar(jobs.content_hashes_query().limit(1)) is not None
    if waiting:  # enqueue() writes through its own connection: after the session above is closed
        jobs.enqueue("content_hashes")


# 0.53: read failures this version can read (a page over WebP's size limit, a solid RAR4 or a non-UTF-8 member name that
# bsdtar refused while unrar was not found): their files are read once more after the update
FIXED_READ_FAILURES = ("%webp limit%", "%image size exceeds%", "%solid archive support unavailable%", "%prefix found%")


def _retry_fixed_unreadable_once() -> None:
    """0.53: the files listed as unreadable for a reason 0.53 fixed get one ``read_retry`` (the full read: the real
    page count, the cover), once after the update. Automatic readers skip listed files, so without it they would
    wait for a user's "Try again"."""
    from sqlalchemy import func, or_, select

    from .models import Comic

    key = "unreadable_053"
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        if key in done:
            return
        settings_store.set_setting(db, "_startup_passes_done", done + [key])
        text = func.lower(func.coalesce(Comic.read_message, "") + " " + func.coalesce(Comic.error, ""))
        ids = list(db.scalars(select(Comic.id).where(
            Comic.read_stamp.is_not(None), Comic.missing.is_(False), Comic.trashed.is_(False),
            or_(Comic.read_reason == "too_large", *[text.like(p) for p in FIXED_READ_FAILURES]))))
        # Dump PDFs could keep page_count 1 after a "WebP limit" failure, not listed as unreadable; every
        # PDF stored with one page gets its page count checked (the page tree only), a longer one is read again
        pdfs = list(db.scalars(select(Comic.id).where(Comic.file_ext == ".pdf", Comic.page_count == 1,
                                                      Comic.missing.is_(False), Comic.trashed.is_(False))))
    if ids:
        log.info("%d unreadable files are read again: this version reads them", len(ids))
        jobs.enqueue("read_retry", {"comic_ids": sorted(ids)})
    if pdfs:
        jobs.enqueue("pdf_recount", {"comic_ids": sorted(pdfs)})


def _book_versions_once() -> None:
    """0.66: one duplicate detection after the update, so book copies already grouped (pending or ignored by a user)
    that are quality versions of one book get linked and their groups closed (services/book_versions.link_same_books).
    Database only, apart from the sidecars of the files it links."""
    key = "book_versions_066"
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        if key in done:
            return
        settings_store.set_setting(db, "_startup_passes_done", done + [key])
    jobs.enqueue("duplicates")  # its own connection: after the session above is closed


def _fill_after_ban_once() -> None:
    """0.46: after the migration that marked the comics the AI filled alone while a ComicVine key was blocked
    (``migrations._fill_after_ban``), their AI + web search job is queued once, when some wait and it can ask now
    (``fill_after_ban.why_not``). When it cannot (no provider able to search, the day's share used up) nothing is
    queued (no empty "done" job): the wait is handed to the scheduler (``DUE``, ``queue_if_due``), which queues it
    as soon as it can ask; the Diagnostics button queues it any time."""
    import time

    from .services import fill_after_ban

    key = "fill_after_ban"
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        if key in done:
            return
        reason = fill_after_ban.why_not(db)
        settings_store.set_setting(db, "_startup_passes_done", done + [key])
        if reason == fill_after_ban.NO_WEB:
            fill_after_ban.wait(db, time.time())  # back once a provider can search
        elif reason == fill_after_ban.BUDGET:
            fill_after_ban.wait(db, fill_after_ban.next_day())
    if reason is None:  # enqueue() writes through its own connection: after the session above is closed
        fill_after_ban.queue()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from .logs import install

    install(get_config().log_level)
    for problem in env_values.problems():
        log.warning("%s", problem)
    from . import single_instance

    try:
        single_instance.acquire()  # exactly one process per data folder: jobs, watcher and locks are in-process
    except single_instance.AlreadyRunning as exc:
        log.error("%s", exc)
        raise SystemExit(3) from None
    bootstrap()
    log.info("%s %s started", APP_NAME, APP_VERSION)
    yield
    from .services import unreadable

    unreadable.flush(timeout=3)  # 0.39: read failures the reader handed over are written before the exit
    jobs.stop()


# 0.46: the API description is the admin's (it lists every route); served below behind require_admin
app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan, docs_url=None, openapi_url=None)
app.add_middleware(ReleaseDb)  # the innermost layer: no database connection is held while an answer is sent


@app.exception_handler(RequestValidationError)
def _invalid_request(request: Request, exc: RequestValidationError):
    """0.46: a request the API cannot take (an id out of range, a list too long, a negative limit, a wrong
    type) answers 400 with FastAPI's usual list of problems. 0.70: under /kosync the kosync shape, 403 / 2003."""
    if request.url.path.startswith("/kosync"):
        return JSONResponse({"code": 2003, "message": "Invalid request body"}, status_code=403)
    return JSONResponse({"detail": jsonable_encoder(exc.errors())}, status_code=400)


@app.exception_handler(ClientDisconnect)
def _client_went_away(request: Request, exc: ClientDisconnect):
    """The browser stopped in the middle of a file it was sending (its tab was closed, the network went). The route has
    removed the part it had and nobody reads this answer: one line in the log, not an error with its traceback."""
    log.info("The browser went away while it was sending a file (%s)", request.url.path)
    return Response(status_code=400)


@app.exception_handler(kosync.KoError)
def _kosync_error(request: Request, exc: kosync.KoError):
    """0.70: KOSync / CrossPoint Sync errors in the stock shape {"code", "message"}."""
    return kosync.ko_error_response(exc)


@app.exception_handler(write_guard.InPlaceRefused)
@app.exception_handler(write_guard.WriteBlocked)
def _in_place(request: Request, exc: Exception):
    """An action that would change files of an in-place library, wherever it is refused (services/write_guard.py):
    400 with the plain reason (translated in the interface), never a 500."""
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(library_disk.LibraryAway)
def _library_away(request: Request, exc: library_disk.LibraryAway):
    """An action that would write into a library whose disk is not there: 409 with the plain reason."""
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(OverflowError)
def _number_too_big(request: Request, exc: OverflowError):
    """0.46: a number SQLite cannot hold (a query parameter without bounds) is the caller's mistake, not 500."""
    return JSONResponse({"detail": "A number in the request is too big"}, status_code=400)


@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    """State-changing API calls must come from our own frontend (custom header
    cannot be sent cross-site without CORS, which we do not enable)."""
    if request.url.path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if request.headers.get("x-requested-with") not in ("RealLibrary", "RealComics"):  # the old name: cached app shells
            return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)
    if request.url.path.startswith("/opds"):
        token = iostats.set_source("opds")  # disk access by OPDS readers is shown separately
        try:
            return await call_next(request)
        finally:
            iostats.reset_source(token)
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        # 1.7: changed by an AI client (api/mcp.py): open pages refresh what it can have changed (memory only)
        response.headers[data_version.HEADER] = data_version.current()
    return response


# 0.36: JSON, JS, CSS and HTML gzipped (compression.py: never images, files, streams, OPDS or range requests).
# Added last, so it is the outermost layer and sees every response.
app.add_middleware(TextGZip, minimum_size=1024)
# 0.74: at most 1 MB per request body except the upload routes (http_guards.BIG_BODIES)
app.add_middleware(BodyLimit)
app.add_middleware(maintenance_mode.Gate)
# 0.74: nosniff, Referrer-Policy, and on pages the Content-Security-Policy and X-Frame-Options
app.add_middleware(SecurityHeaders)
# 0.74: forwarding headers believed only from a trusted proxy; outermost, so every layer sees the real client
app.add_middleware(ForwardedHeaders)

for router in (auth.router, library.router, comics.router, manage.router, admin.router, now_reading.router, extras.router,
               plans.router, kosync.router, crosspoint.router, books.router, reader.router, reading.router,
               audiobooks.router, videos.router, video_subtitles.router, video_youtube.router, own_files.router,
               lists.router, setup.router, library_moves.router, podcasts.router, articles.router,
               saved_views.router, corrections.router, watch_later.router, mcp.router, mcp.keys_router):  # setup (the first-run wizard)  # audiobooks  # 0.56: books.router (authors, cycles)  # lists
    app.include_router(router)
opds.mount(app)


@app.get("/api/openapi.json", include_in_schema=False)
def openapi_json(user: User = Depends(require_admin)):
    return JSONResponse(app.openapi())


@app.get("/api/docs", include_in_schema=False)
def api_docs(user: User = Depends(require_admin)):
    from . import api_docs

    return api_docs.page(f"{APP_NAME} API", "/api/openapi.json")


@app.get("/api/health")
def health():
    """Ok only when the database can be read (one tiny read) and no job lane thread that
    was started has died; else 503 (Docker's health check then marks the container unhealthy). Slow or paused jobs
    are healthy: a false "unhealthy" would make the container flap. No details beyond ok / not ok, no sign-in."""
    if not _healthy():
        return JSONResponse({"status": "unhealthy"}, status_code=503)
    return {"status": "ok", "version": APP_VERSION}


def _healthy() -> bool:
    from sqlalchemy import text

    from .db import get_engine

    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1 FROM sqlite_master LIMIT 1")).first()
    except Exception:  # noqa: BLE001 - any failure to read is "not ok"
        log.warning("Health check: the database cannot be read", exc_info=True)
        return False
    dead = [lane["lane"] for lane in jobs.lane_status() if lane["started"] and not lane["alive"]]
    if dead:
        log.warning("Health check: job lane thread(s) not running: %s", ", ".join(dead))
        return False
    return True


# --- frontend (built SPA) -------------------------------------------------------------
_static = get_config().static_dir
if (_static / "assets").is_dir():
    app.mount("/assets", ImmutableAssets(directory=_static / "assets"), name="assets")  # 0.36: hashed names


# 0.70: a reader set up with "/odps/" (an easy typo of "/opds/") got the app's index.html with 200 and
# "cannot parse"; the alias sends it to the catalog, the method and body kept (308)
@app.api_route("/odps{rest:path}", methods=["GET", "HEAD", "POST", "PUT"], include_in_schema=False)
def odps_alias(rest: str, request: Request):
    from fastapi.responses import RedirectResponse

    if rest and not rest.startswith("/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/opds{rest}{query}", status_code=308)


# paths of the reader protocols (OPDS, KOSync/CrossPoint Sync): never the app's HTML page, which a reader cannot parse
_PROTOCOL_PREFIXES = ("api/", "opds", "odps", "kosync")
# 1.7: the MCP endpoint (its own route answers; a client that probes OAuth discovery after a 401 gets a plain 404
# instead of the app's page)
_PROTOCOL_PATHS = ("mcp", "mcp/", ".well-known/oauth-protected-resource", ".well-known/oauth-authorization-server",
                   ".well-known/openid-configuration")


@app.get("/{full_path:path}", include_in_schema=False)
def spa(full_path: str):
    lowered = full_path.lower()
    if lowered.startswith(_PROTOCOL_PREFIXES) or lowered.split("?")[0].startswith(_PROTOCOL_PATHS):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    try:
        candidate = (_static / full_path).resolve()
        ours = bool(full_path) and candidate.is_file() and _static.resolve() in candidate.parents
    except (OSError, ValueError):  # no file can have that name (a NUL character, too long): an address like any other
        ours = False
    if ours:
        if full_path == "sw.js":  # the service worker must never be served from the HTTP cache
            return FileResponse(candidate, headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})
        return FileResponse(candidate)
    index = _static / "index.html"
    if index.is_file():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return JSONResponse({"detail": "Frontend is not built (frontend/ -> npm run build)"}, status_code=404)
