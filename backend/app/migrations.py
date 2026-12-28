"""Tiny forward-only migrations for SQLite.

``create_all`` creates missing tables but never alters existing ones, so new
columns on existing tables are added here. Each step must be idempotent; ``run`` does them in one transaction.
"""

import functools
import json
import logging
import re

from sqlalchemy import text
from sqlalchemy.engine import Engine

log = logging.getLogger(__name__)

# (table, column, column DDL) — append only, never edit or reorder
ADD_COLUMNS: list[tuple[str, str, str]] = [
    # "What's new" after an update (services/whats_new.py); filled for the accounts of an older install below
    ("users", "last_seen_version", "VARCHAR(32)"),
    # a series is a run (services/run_match.py): the run's start year, an edition's line name, the Dump answer
    ("series", "run_start", "INTEGER"),
    ("series", "run_source", "VARCHAR(12)"),
    ("series", "creative_json", "TEXT"),  # a creative run of several volumes (services/creative_runs.py)
    ("series", "title_group", "VARCHAR(255)"),  # the group chosen for the Titles view (services/title_groups.py)
    ("comics", "edition_line", "VARCHAR(512)"),
    ("comics", "number_last", "VARCHAR(32)"),  # a file holding a range of numbers (services/number_range.py)
    ("comics", "file_direction", "VARCHAR(3)"),  # what the file says itself (services/reading_direction.py)
    ("organize_items", "match_json", "TEXT"),
    # in-place libraries (services/write_guard.py): every library of an older install stays managed
    ("libraries", "mode", "VARCHAR(16) NOT NULL DEFAULT 'managed'"),
    ("libraries", "change_detection", "VARCHAR(16) NOT NULL DEFAULT 'auto'"),
    ("libraries", "checked_at", "DATETIME"),
    ("libraries", "folder_ino", "VARCHAR(24)"),
    ("trash_items", "hidden", "BOOLEAN NOT NULL DEFAULT 0"),
    ("comics", "language", "VARCHAR(8)"),
    ("comics", "language_source", "VARCHAR(16)"),
    ("jobs", "result_json", "TEXT"),
    ("jobs", "retry_of", "INTEGER"),
    ("jobs", "attempt", "INTEGER DEFAULT 1"),
    ("jobs", "priority", "INTEGER DEFAULT 3"),  # 0.43: main-lane tier (jobs.tier_for)
    ("comics", "web_sources_json", "TEXT"),  # 0.43: AI fields from a web search and their sources
    ("ai_usage", "web_searches", "INTEGER"),  # 0.43: web searches per AI call
    # 0.43: a database made by a development build of 0.43 has the table without it (create_all adds new tables only)
    ("dump_publisher_answers", "sources_json", "TEXT"),
    ("comics", "page_width", "INTEGER"),  # 0.43: median sampled page size (services/quality.py)
    ("comics", "page_height", "INTEGER"),
    ("comics", "trashed", "BOOLEAN DEFAULT 0"),
    ("trash_items", "comic_id", "INTEGER"),
    ("comics", "cover_width", "INTEGER"),
    ("comics", "cover_height", "INTEGER"),
    ("tags", "cv_id", "INTEGER"),
    ("series", "cv_issue_count", "INTEGER"),
    ("comics", "original_name", "VARCHAR(512)"),
    ("comics", "preview_json", "TEXT"),
    ("series", "releases_json", "TEXT"),
    ("series", "universe", "VARCHAR(120)"),
    ("libraries", "enabled", "BOOLEAN DEFAULT 1"),
    ("read_progress", "location", "TEXT"),
    ("comics", "book_id", "INTEGER"),
    ("comics", "file_role", "VARCHAR(12) DEFAULT ''"),
    ("comics", "attachment_label", "VARCHAR(120)"),
    ("comics", "suggested_book_id", "INTEGER"),
    ("comics", "book_ref", "VARCHAR(512)"),
    ("comics", "book_undo_json", "TEXT"),
    ("comics", "content_hash", "VARCHAR(64)"),
    ("comics", "content_extras_json", "TEXT"),
    ("comics", "original_mtime", "FLOAT"),
    ("api_keys", "formats", "VARCHAR(64)"),
    ("api_keys", "sync_md5", "VARCHAR(32)"),
    ("read_progress", "percentage", "FLOAT"),
    ("comics", "ko_hash", "VARCHAR(32)"),
    ("reading_plans", "updated_at", "DATETIME"),
    ("reading_plans", "last_diff_json", "TEXT"),
    ("comics", "companion_mtime", "FLOAT"),
    ("comics", "special", "BOOLEAN DEFAULT 0"),
    ("trash_items", "variant_id", "INTEGER"),
    ("comics", "isbn", "VARCHAR(13)"),
    ("comics", "isbn_source", "VARCHAR(16)"),
    ("comics", "isbn_alternates", "VARCHAR(255)"),
    ("comics", "isbn_checked", "BOOLEAN DEFAULT 0"),
    ("comics", "unpack_status", "VARCHAR(12)"),
    ("comics", "unpack_note", "TEXT"),
    ("organize_items", "series_key", "VARCHAR(255)"),
    # 0.39: read failures kept per file (services/unreadable.py)
    ("comics", "read_reason", "VARCHAR(24)"),
    ("comics", "read_failed_at", "DATETIME"),
    ("comics", "read_tried_at", "DATETIME"),
    ("comics", "read_stamp", "VARCHAR(48)"),
    ("comics", "read_where", "VARCHAR(16)"),
    ("comics", "read_message", "TEXT"),
    ("comics", "damaged_pages", "TEXT"),  # some pages damaged, the others read
    # 0.40: a scan that failed because of this machine, not the file (services/scanner.process_file)
    ("comics", "read_pending", "BOOLEAN DEFAULT 0"),
    # 0.44: the start year a user gave a Dump file's run, and a series whose start year a user set
    ("organize_items", "run_year", "INTEGER"),
    ("organize_items", "run_info_json", "TEXT"),  # 0.66
    ("organize_items", "covers", "INTEGER"),  # alternate covers in the Dump series folder's "Covers"
    ("series", "run_info_json", "TEXT"),  # 0.66
    ("series", "year_locked", "BOOLEAN DEFAULT 0"),
    # 0.45: who set ``year_locked``: "owner" (start year, AI split, Split by runs) or "rule" (the run rule's own series)
    ("series", "year_locked_by", "VARCHAR(8)"),
    # 0.45: why a Dump publisher answer is null without a web search ("no_web", "budget"): asked again later
    ("dump_publisher_answers", "unsure_reason", "VARCHAR(16)"),
    # 0.45: filled by the AI alone while ComicVine could not be asked: a ComicVine pass follows (jobs._ai_fill)
    ("comics", "cv_pending", "BOOLEAN DEFAULT 0"),
    # 0.45: who pinned a series: "owner" (renamed) or "merge" (a merge into it)
    ("series", "name_locked_by", "VARCHAR(8)"),
    # 0.46: waits for its AI + web search question after a ComicVine key block (job fill_after_ban)
    ("comics", "web_recheck", "BOOLEAN DEFAULT 0"),
    # 0.46: "Recalculate coverage": the pages a web search cited for a list, the series' last run
    ("comics", "collected_sources_json", "TEXT"),
    ("series", "coverage_recalc_json", "TEXT"),
    # 0.50: reading plans for a character or an event (services/reading_plans.py)
    ("reading_plans", "scope_kind", "VARCHAR(16)"),
    ("reading_plans", "scope_name", "VARCHAR(200)"),
    ("reading_plans", "item_ids_json", "TEXT"),
    ("reading_plans", "seen_ids_json", "TEXT"),
    ("reading_plans", "locked", "BOOLEAN DEFAULT 0"),
    # orders by first publication (services/publication_order.py); the table story_dates comes from create_all
    ("reading_plans", "mode", "VARCHAR(16)"),
    ("reading_plans", "corrections_json", "TEXT"),
    # 0.53: a book's type from the admin's list, and whether the AI was asked for its type and tags
    ("comics", "book_type", "VARCHAR(64)"),
    ("comics", "book_classified", "BOOLEAN DEFAULT 0"),
    # 0.53: who wrote a series' description (services/series_describe.py)
    ("series", "description_source", "VARCHAR(32)"),
    # 0.55: the book type picked in the Dump (services/organizer.py, applied on accept into Books)
    ("organize_items", "book_type", "VARCHAR(64)"),
    # 0.56 (books part 1: authors + cycles): a book cycle's total and who set it, the book's author links to
    # redo (services/book_authors.py), the author typed in the Dump. New tables (authors, author_aliases,
    # book_authors, author_merges, author_pairs) come from create_all
    ("series", "book_total", "INTEGER"),
    ("series", "book_total_source", "VARCHAR(16)"),
    ("comics", "authors_dirty", "BOOLEAN DEFAULT 0"),
    ("organize_items", "author", "VARCHAR(512)"),
    ("comics", "isbn_lookup", "VARCHAR(8)"),  # 0.56: metadata by ISBN (services/isbn_lookup.py)
    ("comics", "isbn_meta_json", "TEXT"),
    ("comics", "print_pages", "INTEGER"),
    ("comics", "cover_source", "VARCHAR(16)"),
    # 0.59: quality versions of a book's format (services/book_versions.py); the table of the users' chosen
    # versions (book_version_choices) comes from create_all
    ("comics", "quality_label", "VARCHAR(16)"),
    ("comics", "quality_basis", "TEXT"),
    ("comics", "quality_stamp", "VARCHAR(48)"),
    ("comics", "quality_owner", "VARCHAR(16)"),
    ("comics", "version_default", "BOOLEAN DEFAULT 0"),
    ("api_keys", "lan_only", "BOOLEAN DEFAULT 0"),  # 0.70: a short LAN-only password
    ("api_keys", "scope", "VARCHAR(8) DEFAULT 'opds'"),  # 1.7: "opds" (reading apps) or "mcp" (AI clients)
    ("api_keys", "allow_write", "BOOLEAN DEFAULT 0"),  # 1.7: an MCP key that may change the database
    ("trash_items", "audiobook_id", "INTEGER"),  # an audiobook in the trash (services/audiobooks.py)
    ("audiobooks", "skipped_json", "TEXT DEFAULT '[]'"),  # empty tracks left out of an audiobook
    ("audiobooks", "web_cover_json", "TEXT"),  # a cover looked for online (services/audiobook_covers.py)
    ("audiobooks", "parts_json", "TEXT"),  # a merged audiobook's parts (services/audiobook_merge.py)
    ("audiobooks", "series", "VARCHAR(512)"),  # an audiobook's series (services/audiobook_series.py)
    ("audiobooks", "series_index", "FLOAT"),
    ("variant_covers", "origin", "VARCHAR(16)"),  # "dump" = from a Dump Covers folder
    ("comics", "text_chars", "INTEGER"),  # an e-book's text length: its estimated pages (services/book_pages.py)
    ("comics", "pdf_page_chars", "INTEGER"),  # 1.3: a sampled Dump PDF's text layer (services/text_pdf.py)
    ("comics", "pdf_page_images", "INTEGER"),
    ("comics", "kind_votes_json", "TEXT"),  # 1.4: a Dump file's kind votes (services/kind_evidence.py)
    ("comics", "kind_checked", "BOOLEAN DEFAULT 0"),  # 1.4: looked at by dump_kind_check
    ("trash_items", "video_id", "INTEGER"),  # a video course or one of its attachments in the trash
    ("organize_items", "book_type_asked_at", "DATETIME"),  # services/dump_book_types.py
    # 0.76: the series cover chosen by hand (services/series_cover.py); SQLite takes a REFERENCES clause on
    # ADD COLUMN when the default is NULL, so a deleted comic clears it on old databases too
    ("series", "cover_comic_id", "INTEGER REFERENCES comics(id) ON DELETE SET NULL"),
    ("comics", "edition", "VARCHAR(64)"),  # a book's edition out of its name (services/book_titles.py)
    # what an undo of a book rename gives back (services/book_titles.py)
    ("book_renames", "old_number", "VARCHAR(32)"),
    ("book_renames", "old_number_value", "FLOAT"),
    ("book_renames", "old_number_kind", "VARCHAR(16)"),
    ("book_renames", "old_series_json", "TEXT"),
    ("organize_items", "universe", "VARCHAR(120)"),  # 0.79: a book's universe typed in the Dump
    ("series", "universe_ai", "VARCHAR(120)"),  # 0.79: the book AI's universe proposal
    ("video_courses", "category", "VARCHAR(64)"),  # a course's category (services/video_categories.py)
    ("video_courses", "lesson_order", "VARCHAR(16)"),  # the chosen lesson order mode (services/videos.py)
    ("video_courses", "lesson_order_json", "TEXT"),  # a manual lesson order (rel_paths)
    ("video_courses", "lesson_titles_json", "TEXT"),  # the user's own lesson titles by path (services/videos.py)
    ("video_courses", "read_rules", "INTEGER NOT NULL DEFAULT 0"),  # the rules a course was read with (READ_RULES)
    ("video_courses", "subtitle_language", "VARCHAR(8)"),  # the course's subtitle language (Whisper)
    ("video_courses", "embedded_subs_json", "TEXT"),  # subtitle streams inside lesson files (probe)
    ("video_subtitle_files", "source", "VARCHAR(16) DEFAULT 'whisper'"),  # whisper | embedded
    ("video_courses", "cover_mode", "VARCHAR(16)"),  # frame | name cover per course (video_thumbs)
    ("video_courses", "thumbs_json", "TEXT"),  # stored frame thumbnails (services/video_thumbs.py)
    ("video_courses", "category_ai_json", "TEXT"),  # the AI's category proposal (video_category_ai)
    ("comics", "issn", "VARCHAR(9)"),  # a magazine issue's ISSN read from its file (services/issn.py)
    ("comics", "issn_checked", "BOOLEAN DEFAULT 0"),
    ("video_subtitle_files", "mtime_ns", "BIGINT"),  # 0.90: the app's own subtitle files told by size + mtime
    # 0.90: places of the user's own notes waiting to be joined into this one (services/own_files.py rehome)
    ("own_places", "pending_json", "TEXT"),
    ("own_places", "gone_json", "TEXT"),  # what the notes without an entry were for (services/own_files.py)
    ("trash_items", "podcast_id", "INTEGER"),  # a podcast or one episode file in the trash (services/podcasts.py)
    # a library move: what the copy in the target is, and what the source was when its hash was taken
    ("library_move_files", "copy_kind", "VARCHAR(8)"),
    ("library_move_files", "copy_size", "BIGINT"),
    ("library_move_files", "copy_mtime_ns", "BIGINT"),
    ("library_move_files", "hash_size", "BIGINT"),
    ("library_move_files", "hash_mtime_ns", "BIGINT"),
    ("library_move_files", "hashed_at_ns", "BIGINT"),
    # the status change time and inode of the source, as last seen and when the hash was taken; the moved folder's
    # identity and a stop that waits for the user's look at the library's folder
    ("library_move_files", "ctime_ns", "BIGINT"),
    ("library_move_files", "ino", "BIGINT"),
    ("library_move_files", "hash_ctime_ns", "BIGINT"),
    ("library_move_files", "hash_ino", "BIGINT"),
    ("library_moves", "source_json", "TEXT"),
    ("library_moves", "guard_json", "TEXT"),
    ("library_move_files", "vanish_ok", "BOOLEAN DEFAULT 0"),  # a vanished file the user confirmed
    ("library_move_files", "placeholder_dev", "BIGINT"),  # a placeholder's identity (library_move)
    ("library_move_files", "placeholder_ino", "BIGINT"),
    ("library_move_files", "placeholder_ctime_ns", "BIGINT"),
    # 1.3: automatic tags only for new items; every item of an older version counts as decided
    ("comics", "tags_defaulted", "BOOLEAN NOT NULL DEFAULT 1"),
    # who put a tag on an item (services/tag_links.py): only automatic tags count towards the limit
    ("comic_tags", "source", "VARCHAR(8) NOT NULL DEFAULT 'manual'"),
    ("tag_merge_entries", "source", "VARCHAR(8)"),
    ("tag_cleanup_changes", "source", "VARCHAR(8)"),
    # saved articles (services/articles.py; the tables ``articles`` / ``article_states`` come from create_all)
    ("trash_items", "article_id", "INTEGER"),
    # EXPERIMENTAL Watch later (services/watch_later.py; ``watch_videos`` / ``watch_states`` come from create_all)
    ("trash_items", "watch_id", "INTEGER"),
    ("users", "limited_libraries", "BOOLEAN NOT NULL DEFAULT 0"),
    # a proposal of duplicate tags is about one kind of tags (services/tag_merge.py)
    ("tag_merge_proposals", "kind", "VARCHAR(16) NOT NULL DEFAULT 'tag'"),
    # a book's title and authors that only a guess of its file name gave (services/book_readings.py)
    ("comics", "unsure_fields_json", "TEXT"),
    # the run a kept Dump publisher answer is for (services/dump_publishers.py); null: one numbering, or not known
    ("dump_publisher_answers", "run_year", "INTEGER"),
]


def _year_locked_by(conn) -> None:
    """0.45: year locks made by 0.44 do not say who set them. A user's ("owner"): a series with a Dump file a user gave
    a start year or an AI run (``organize_items.run_year``), or one holding single issues (only "Split by runs"
    locks those). Else a series of collected editions only: the run rule's own series (``organizer.own_series``).
    Only rows without an answer; cheap enough for every start."""
    if not conn.execute(text("SELECT 1 FROM series WHERE year_locked = 1 AND year_locked_by IS NULL LIMIT 1")).first():
        return
    conn.execute(text(
        "UPDATE series SET year_locked_by = CASE WHEN EXISTS (SELECT 1 FROM comics c JOIN organize_items o "
        "ON o.comic_id = c.id WHERE c.series_id = series.id AND o.run_year IS NOT NULL) "
        "OR EXISTS (SELECT 1 FROM comics c WHERE c.series_id = series.id "
        "AND c.format NOT IN ('tpb', 'omnibus', 'story_arc', 'manga')) THEN 'owner' ELSE 'rule' END "
        "WHERE year_locked = 1 AND year_locked_by IS NULL"))


def _name_locked_by(conn) -> None:
    """0.45: pins made before the column do not say who set them. A merge's: a pinned series some active
    merge pinned (``series_merges.target_was_locked`` false, not undone); else a user's ("owner": renamed it). Only rows
    without an answer."""
    if not conn.execute(text("SELECT 1 FROM series WHERE name_locked = 1 AND name_locked_by IS NULL LIMIT 1")).first():
        return
    conn.execute(text(
        "UPDATE series SET name_locked_by = CASE WHEN EXISTS (SELECT 1 FROM series_merges m "
        "WHERE m.target_id = series.id AND m.undone_at IS NULL AND m.target_was_locked = 0) "
        "THEN 'merge' ELSE 'owner' END WHERE name_locked = 1 AND name_locked_by IS NULL"))


VOLUME_SQL = "('tpb', 'omnibus', 'story_arc', 'manga')"  # models.VOLUME_FORMATS


def _series_rules(conn) -> None:
    """0.46 (``services/series_rules.py``): one "who decided" model. Every start: a decider recorded without
    its lock is cleared (an old unpin or unlock left it). (0.46: a join pins like a merge,
    so the one-time step that unpinned 0.45 joins is gone; a joined series stays pinned.)"""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if "series" not in tables:
        return
    conn.execute(text("UPDATE series SET name_locked_by = NULL WHERE COALESCE(name_locked, 0) = 0 "
                      "AND name_locked_by IS NOT NULL"))
    conn.execute(text("UPDATE series SET year_locked_by = NULL WHERE COALESCE(year_locked, 0) = 0 "
                      "AND year_locked_by IS NOT NULL"))


def run(engine: Engine) -> None:
    """All steps or none: a first start after an update that fails or is killed half-way leaves the old columns, so the
    next one makes the new ones again and fills them."""
    with engine.begin() as conn:
        # sqlite3 opens no transaction for an ALTER TABLE: a new column stayed when its one-time fill was rolled back.
        # IMMEDIATE: the write lock is waited for here, not refused at the first write after a read
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        added: set[tuple[str, str]] = set()
        for table, column, ddl in ADD_COLUMNS:
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if existing and column not in existing:
                log.info("Migration: adding %s.%s", table, column)
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
                added.add((table, column))
        if ("comics", "tags_defaulted") in added:
            # 1.3: a Dump item is not filed yet: it gets the default tags of the series it is filed into on accept
            conn.execute(text("UPDATE comics SET tags_defaulted = 0 WHERE library_id IN "
                              "(SELECT id FROM libraries WHERE is_dump = 1)"))
        if ("users", "last_seen_version") in added:
            # the accounts of an install updated to the first version with "What's new": they have seen the release
            # before the running one, so the running one's notes show once (a fresh database gets the column from
            # create_all and is never here)
            from .services.whats_new import previous_release

            before = previous_release()
            if before:
                conn.execute(text("UPDATE users SET last_seen_version = :v WHERE last_seen_version IS NULL"),
                             {"v": before})
        if ("comic_tags", "source") in added:
            # the links made before the column: the user's or automatic, by what the database records of the user's
            # decisions (services/tag_links.guess); only the automatic ones count towards the limit from now on
            from .services.tag_links import guess

            guess(conn)
        if ("tag_merge_proposals", "kind") in added:
            from .services.tag_merge import sort_proposals

            sort_proposals(conn)
        _year_locked_by(conn)
        _name_locked_by(conn)
        _series_rules(conn)
        _fix_manga_direction(conn)
        _manga_format(conn)
        _manga_collects_nothing(conn)
        _indexes(conn)
        _original_mtime(conn)
        _unreadable(conn)
        _never_unreadable(conn)
        _metadata_order(conn)
        _fill_after_ban(conn)
        _drop_cv_pending_pass(conn)
        _retire_renamed_settings(conn)  # 0.74
        _send_cover_per_provider(conn)
        _azw3_family(conn)
        _tidy_series_names(conn)
        _doctor_keys(conn)
        _link_book_authors(conn)  # 0.56
        _author_keys(conn)
        _authors_taken_apart(conn)
        _masterworks_keys(conn)
        _letter_keys(conn)
        _ai_years(conn)  # 0.64
        _want_to_queue(conn)
        _youtube_name(conn)  # 1.5
        _isbn_again(conn)


def _azw3_family(conn) -> None:
    """0.74: AZW3 is a format family of its own (book_duplicates.FAMILIES); a user's "Read this version" choice
    stored for the old shared Kindle family that points at an AZW3 file moves to the new family. Runs every start,
    one cheap update; a choice the user already has for the new family wins (the unique user/book/family)."""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    if "book_version_choices" not in tables:
        return
    conn.execute(text(
        "UPDATE OR IGNORE book_version_choices SET family = 'azw3' WHERE family = 'kindle' AND comic_id IN "
        "(SELECT id FROM comics WHERE lower(path) LIKE '%.azw3')"))
    conn.execute(text(
        "DELETE FROM book_version_choices WHERE family = 'kindle' AND comic_id IN "
        "(SELECT id FROM comics WHERE lower(path) LIKE '%.azw3')"))


def _unreadable(conn) -> None:
    """0.39: "Unreadable files" lists rows with a ``read_stamp``. Partial indexes keep the sidebar's polled count
    (and Diagnostics' "Files that cannot be read") free: they hold only the few rows with a failure, so creating
    them reads the table once (seconds on a large database) and they cost nothing afterwards. Files that got their
    error before 0.39 get a stamp once (the same file, read by the scanner), unless they changed in the last ten
    minutes (then they may be a copy still being written: the scanner reads them again when it ends)."""
    if not {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}:
        return
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_comics_unreadable ON comics (missing, trashed)"
                      " WHERE read_stamp IS NOT NULL"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_comics_damaged_pages ON comics (missing, trashed)"
                      " WHERE damaged_pages IS NOT NULL"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_comics_error ON comics (missing) WHERE error IS NOT NULL"))
    if conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": UNREADABLE_BACKFILL}).first():
        return  # once: from then on the scanner and the jobs keep the list themselves
    from .services.unreadable import OTHER, classify

    rows = conn.execute(text(
        "SELECT id, error, file_size FROM comics WHERE error IS NOT NULL AND read_stamp IS NULL"
        " AND missing = 0 AND trashed = 0"
        " AND (unpack_status IS NULL OR unpack_status NOT IN ('failed', 'extracted', 'pending'))"
        " AND COALESCE(file_mtime, 0) < CAST(strftime('%s', 'now') AS INTEGER) - 600")).all()
    stamped = 0
    for comic_id, error, size in rows:
        reason = classify(error or "", size=size)
        if reason == OTHER:  # the same rule as the live path: not a read problem the list could explain
            continue
        conn.execute(text(
            "UPDATE comics SET read_stamp = CAST(COALESCE(file_size, 0) AS INTEGER) || ':'"
            " || CAST(COALESCE(file_mtime, 0) AS INTEGER), read_where = 'scan', read_message = error,"
            " read_reason = :reason, read_failed_at = COALESCE(updated_at, added_at),"
            " read_tried_at = COALESCE(updated_at, added_at) WHERE id = :id"), {"reason": reason, "id": comic_id})
        stamped += 1
    conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, 'true')"), {"k": UNREADABLE_BACKFILL})
    if stamped:
        log.info("Migration: %d unreadable files from before 0.39 listed in Diagnostics", stamped)


UNREADABLE_BACKFILL = "_unreadable_backfill_done"


def _never_unreadable(conn) -> None:
    """Books the text index put on "Unreadable files" only because their disk was away leave the list: nobody read
    them. Finds nothing any more once done (the partial index above holds only the listed rows)."""
    if "read_where" not in {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}:
        return
    freed = conn.execute(text(
        "UPDATE comics SET read_reason = NULL, read_failed_at = NULL, read_tried_at = NULL, read_stamp = NULL,"
        " read_where = NULL, read_message = NULL WHERE read_stamp IS NOT NULL AND read_where = 'fulltext'"
        " AND read_message LIKE 'Cannot open EPUB: [Errno 2]%'")).rowcount
    if freed:
        log.info("Migration: %d books that were only out of reach are no longer listed as unreadable", freed)


def _original_mtime(conn) -> None:
    """0.10: the file's original date. For a file the app never rewrote, its current date is the original one;
    a file with a rewrite in its hash history (ComicInfo.xml, conversion, replace, a change outside) stays unknown."""
    if "original_mtime" not in {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}:
        return
    has_history = bool(conn.execute(text(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'comic_hashes'")).first())
    rewritten = (" AND id NOT IN (SELECT comic_id FROM comic_hashes WHERE origin IN"
                 " ('before_write', 'converted', 'replaced', 'replace', 'changed'))") if has_history else ""
    # a file changed more than a minute after it entered the library was rewritten (ComicInfo.xml, conversion):
    # its date is not the original one. The hash history does not always say so (0.10 took those dates as original)
    after_import = " AND file_mtime <= CAST(strftime('%s', added_at) AS REAL) + 60"
    filled = conn.execute(text(
        "UPDATE comics SET original_mtime = file_mtime WHERE original_mtime IS NULL AND file_mtime > 0"
        + rewritten + after_import
    )).rowcount
    if filled:
        log.info("Migration: original file date taken for %d comics", filled)
    # once: undo 0.10's guess for files rewritten after their import (the date copied was the rewrite's)
    done = conn.execute(text("SELECT 1 FROM settings WHERE key = '_migration_original_mtime_v2'")).first()
    if not done:
        undone = conn.execute(text(
            "UPDATE comics SET original_mtime = NULL WHERE original_mtime = file_mtime"
            " AND file_mtime > CAST(strftime('%s', added_at) AS REAL) + 60"
        )).rowcount
        conn.execute(text("INSERT INTO settings (key, value) VALUES ('_migration_original_mtime_v2', 'true')"))
        if undone:
            log.info("Migration: original file date unknown for %d comics rewritten after import", undone)


def _indexes(conn) -> None:
    """Every index of the models a table lacks: ``create_all`` makes them with a new table only, so a column that got its
    index later, and a table whose creation was cut off before its indexes, had none for good. Without the ones on
    ``comic_id`` every deleted comic reads the whole table of progress, and of series. (No unique one: rows of an older
    version could refuse it.) An index over all rows that the models have as a partial one (``Comic.book_id``) is made
    again."""
    from .models import Base

    have = {name: sql or "" for name, sql in
            conn.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'index'")).all()}
    for table in Base.metadata.tables.values():
        for ix in table.indexes:
            if ix.dialect_options["sqlite"]["where"] is not None and " WHERE " not in have.get(ix.name, " WHERE ").upper():
                conn.execute(text(f"DROP INDEX {ix.name}"))
                del have[ix.name]
        missing = [ix for ix in table.indexes if ix.name not in have and not ix.unique]
        columns = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table.name})"))} if missing else ()
        for ix in missing:
            if {c.name for c in ix.columns} <= set(columns):
                log.info("Migration: index %s", ix.name)
                ix.create(conn)


def _manga_format(conn) -> None:
    """Up to 0.03 a manga volume (tankobon) was filed as a TPB. It is its own format now: volumes in manga
    libraries and manga waiting in Dump (right to left) become "manga", unless the format was set by hand."""
    if not {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}:
        return
    fixed = conn.execute(text(  # the ids come from two indexes: a large library's TPBs are not read one by one
        "UPDATE comics SET format = 'manga' WHERE id IN (SELECT id FROM comics WHERE format = 'tpb' INTERSECT"
        " SELECT id FROM comics WHERE library_id IN (SELECT id FROM libraries WHERE kind = 'manga' OR is_dump = 1))"
        " AND COALESCE(locked_fields_json, '') NOT LIKE '%\"format\"%'"
        " AND (library_id IN (SELECT id FROM libraries WHERE kind = 'manga' AND is_dump = 0)"
        "      OR (reading_direction = 'rtl' AND library_id IN (SELECT id FROM libraries WHERE is_dump = 1)))"
    )).rowcount
    if fixed:
        log.info("Migration: %d manga volumes filed as TPB are the manga format now", fixed)


def _manga_collects_nothing(conn) -> None:
    """Manga volumes and artbooks filed after the Dump had looked for a list of collected issues in them: nothing was
    to be found, so they neither failed nor wait (``library.settle_collected``)."""
    if not {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}:
        return
    fixed = conn.execute(text(
        "UPDATE comics SET collected_status = 'na' WHERE collected_status IN ('failed', 'pending')"
        " AND library_id IN (SELECT id FROM libraries WHERE kind IN ('manga', 'artbook') AND is_dump = 0)"
        " AND COALESCE(locked_fields_json, '') NOT LIKE '%\"collected\"%'"
    )).rowcount
    if fixed:
        log.info("Migration: %d manga volumes and artbooks no longer wait for a list of collected issues", fixed)


def _fix_manga_direction(conn) -> None:
    """Up to 0.03 a sidecar written outside a manga library (Dump, a comics folder) kept a manga left to right
    after it moved: in a manga library only a direction the user chose (locked) or the file itself states
    (``file_direction``) may be left to right."""
    if not {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}:
        return
    fixed = conn.execute(text(
        "UPDATE comics SET reading_direction = 'rtl' WHERE reading_direction = 'ltr'"
        " AND library_id IN (SELECT id FROM libraries WHERE kind = 'manga') AND COALESCE(file_direction, '') <> 'ltr'"
        " AND COALESCE(locked_fields_json, '') NOT LIKE '%\"reading_direction\"%'"
    )).rowcount
    if fixed:
        log.info("Migration: %d manga comics set to right-to-left", fixed)


# 0.45 had a migration that marked cv_pending while ComicVine was unavailable; its done marker, the settings key
# "_migration_cv_ban_2026_11_03", may still exist in older databases and is harmless.


# 0.29's per-format default of the setting metadata_source ("unknown" followed "issue")
OLD_METADATA_SOURCE = {"issue": "comicvine", "one_shot": "ai", "tpb": "ai", "omnibus": "ai", "story_arc": "ai",
                       "manga": "ai"}


def old_metadata_order(stored: dict) -> str:
    """What a stored 0.29 per-format choice meant as one order (0.46): the AI for single issues (the bulk of
    new comics) = AI first everywhere; else ComicVine for a format the default gave to the AI = ComicVine first;
    else the default, which 0.46 makes "ai_first"."""
    merged = OLD_METADATA_SOURCE | {k: v for k, v in stored.items() if k in OLD_METADATA_SOURCE}
    if merged["issue"] == "ai":
        return "ai_first"
    if any(v == "comicvine" for k, v in merged.items() if k != "issue"):
        return "comicvine_first"
    return "ai_first"


def _metadata_order(conn) -> None:
    """0.46: the per-format comic keys of ``metadata_source`` (0.29) become the one setting ``metadata_order``.
    Nothing stored (a fresh install, an admin who never saved it): nothing to do, the default "ai_first" applies.
    A stored map: ``metadata_order`` is stored only when it means "comicvine_first" (``old_metadata_order``), and
    ``metadata_source`` keeps only the books' choice ("book", untouched). Idempotent: an order already stored (by
    this step or an admin) is never changed, and a map without comic keys has nothing left to migrate."""
    import json

    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if "settings" not in tables:
        return
    row = conn.execute(text("SELECT value FROM settings WHERE key = 'metadata_source'")).first()
    try:
        stored = json.loads(row[0]) if row else None
    except ValueError:
        stored = None
    if not isinstance(stored, dict) or not set(stored) - {"book"}:
        return
    has_order = conn.execute(text("SELECT 1 FROM settings WHERE key = 'metadata_order'")).first()
    order = old_metadata_order(stored)
    if not has_order and order != "ai_first":
        conn.execute(text("INSERT INTO settings (key, value) VALUES ('metadata_order', :v)"),
                     {"v": json.dumps(order)})
    books = {"book": stored["book"]} if stored.get("book") in ("filename_ai", "filename") else {}
    if books:
        conn.execute(text("UPDATE settings SET value = :v WHERE key = 'metadata_source'"), {"v": json.dumps(books)})
    else:
        conn.execute(text("DELETE FROM settings WHERE key = 'metadata_source'"))
    log.info("Migration: the metadata source per format became metadata_order (%s)",
             "already set" if has_order else order)


FILL_AFTER_BAN_MIGRATION = "_migration_fill_after_ban"


def _fill_after_ban(conn) -> None:
    """0.46, once: the comics the AI filled alone while ComicVine could not be asked (``cv_pending``
    as 0.46 comes in, e.g. after ComicVine refused the key) get ``web_recheck``: one AI +
    web search question for their empty fields (job ``fill_after_ban``) replaces their ComicVine pass. Only these: a
    comic 0.46's ai_fill marks ``cv_pending`` later was asked with the web search already and waits for
    ComicVine (job ``cv_pending_fill``, ``services/cv_pending.py``). Library comics and manga, not trashed or missing. The job is queued at the first start after this
    (``main._fill_after_ban_once``). A restored backup without the marker is marked again, from its own rows."""
    cols = {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if not {"cv_pending", "web_recheck"} <= cols or not {"settings", "libraries"} <= tables:
        return
    if conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": FILL_AFTER_BAN_MIGRATION}).first():
        return
    marked = conn.execute(text(
        "UPDATE comics SET web_recheck = 1 WHERE cv_pending = 1 AND missing = 0 AND trashed = 0"
        " AND library_id IN (SELECT id FROM libraries WHERE kind IN ('comic', 'manga') AND is_dump = 0)")).rowcount
    conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, 'true')"), {"k": FILL_AFTER_BAN_MIGRATION})
    if marked:
        log.info("Migration: %d comics the AI filled alone while ComicVine was unavailable wait for one AI + web search "
                 "question (job fill_after_ban)", marked)


def _drop_cv_pending_pass(conn) -> None:
    """0.46: the 0.45 setting ``cv_pending_pass`` (a ComicVine pass of the comics marked
    ``cv_pending``) is gone, superseded by the job ``fill_after_ban``; its stored row goes too. The ``cv_pending``
    column stays (ai_fill and fill_after_ban mark and clear it). A rollback to 0.45 reads the default (off), which
    is what such an install stored anyway. Idempotent."""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if "settings" in tables and conn.execute(text("DELETE FROM settings WHERE key = 'cv_pending_pass'")).rowcount:
        log.info("Migration: the setting cv_pending_pass is gone (the web check of comics filled without ComicVine replaces it)")


# 0.74: the renamed settings of 0.46, (new key, old key, old value -> new value or None). 0.46 kept both keys
# for a rollback to 0.45 (settings_store.RENAMED, gone now); nothing reads the old keys any more
RETIRED_SETTINGS = (
    ("comicvine_auto", "auto_ai_comicvine", lambda value: value),
    ("book_source", "metadata_source",
     lambda value: value.get("book") if isinstance(value, dict) and value.get("book") in ("filename_ai", "filename") else None),
    ("cv_series_descriptions", "auto_metadata", lambda value: value),
    ("auto_ai_fill", "auto_ai", lambda value: value),
    ("auto_ai_publishers", "auto_ai", lambda value: value),
)
RENAMED_SEEN = "_renamed_seen"  # 0.46's marker of the old keys' values (bookkeeping of the rollback, gone too)


def _retire_renamed_settings(conn) -> None:
    """0.74: the old keys of the settings renamed in 0.46 go. An old key that holds a value while its new key
    has no row gives the value to the new key first (what 0.46-0.73 read through the fallback), so nothing an admin
    set changes meaning; when both are stored the new key is what the app read, and it stays. Then the old rows and
    0.46's marker are deleted. Runs after ``_metadata_order`` (which moves the comic entries of ``metadata_source``).
    Idempotent: a no-op once the old rows are gone."""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if "settings" not in tables:
        return
    raw = {k: v for k, v in conn.execute(text("SELECT key, value FROM settings"))}
    olds = {old for _, old, _ in RETIRED_SETTINGS}
    if not (olds | {RENAMED_SEEN}) & set(raw):
        return
    for new, old, from_old in RETIRED_SETTINGS:
        if old not in raw or new in raw:
            continue
        try:
            value = from_old(json.loads(raw[old]))
        except ValueError:
            value = None
        if value is None:
            continue
        conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, :v)"), {"k": new, "v": json.dumps(value)})
        raw[new] = json.dumps(value)
        log.info("Migration: the setting %s is now only %s", old, new)
    for key in sorted(olds | {RENAMED_SEEN}):
        if key in raw:
            conn.execute(text("DELETE FROM settings WHERE key = :k"), {"k": key})
    log.info("Migration: the old keys of the renamed settings are gone")


def _send_cover_per_provider(conn) -> None:
    """0.46: "Send the cover image" is per AI provider. Every stored provider without the field gets
    the old global ``ai_send_cover`` (stored, else its default: on). 0.74: the global row is deleted afterwards
    (``settings_store.drop_dead_settings``). Idempotent; only the field is added, nothing else of a provider (keys
    included) changes."""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if "settings" not in tables:
        return
    row = conn.execute(text("SELECT value FROM settings WHERE key = 'ai_providers'")).first()
    try:
        providers = json.loads(row[0]) if row else None
    except ValueError:
        return
    if not isinstance(providers, list) or not any(isinstance(p, dict) and "send_cover" not in p for p in providers):
        return
    stored = conn.execute(text("SELECT value FROM settings WHERE key = 'ai_send_cover'")).first()
    try:
        send = json.loads(stored[0]) if stored else True
    except ValueError:
        send = True
    send = send if isinstance(send, bool) else True
    for p in providers:
        if isinstance(p, dict) and "send_cover" not in p:
            p["send_cover"] = send
    conn.execute(text("UPDATE settings SET value = :v WHERE key = 'ai_providers'"), {"v": json.dumps(providers)})
    log.info("Migration: \"Send the cover image\" is per AI provider now (%s for each)", "on" if send else "off")


# (table, column) holding a series name as shown: 0.50 tidies their spaces
NAME_COLUMNS = (("comics", "series_name"), ("organize_items", "series"), ("series", "name"))


def _tidy_series_names(conn) -> None:
    """0.50 (comics and Dump proposals could hold double spaces): series names
    stored before the attribute events of ``models.tidy_name`` lose leading/trailing spaces and runs of spaces. Names
    only: ``series.key`` and ``organize_items.series_key`` are never touched (``series_key`` ignores spaces, so the
    grouping stays the same), no comic changes series, no file moves, no sidecar is written (a rescan reading an old
    sidecar goes through the same events). Only rows that need it: cheap enough for every start, and a no-op after the
    first."""
    from .models import LOOKED_AT_AT_START, tidy_name

    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    total = 0
    for table, column in NAME_COLUMNS:
        if table not in tables:
            continue
        narrow = f" AND {LOOKED_AT_AT_START}" if table == "comics" else ""  # an index of these rows (models.py)
        rows = conn.execute(text(
            f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL{narrow} AND ({column} LIKE '%  %' "
            f"OR {column} != TRIM({column}) OR {column} LIKE '%' || char(9) || '%' "
            f"OR {column} LIKE '%' || char(10) || '%' OR {column} LIKE '%' || char(13) || '%')")).all()
        for row_id, value in rows:
            tidy = tidy_name(value)
            if tidy != value:
                conn.execute(text(f"UPDATE {table} SET {column} = :v WHERE id = :id"), {"v": tidy, "id": row_id})
                total += 1
    if total:
        log.info("Migration: tidied the spaces of %d series names", total)


def _doctor_keys(conn) -> None:
    """0.52: ``series_key`` reads "Dr. Strange" as "Doctor Strange" (``series_dictionary.
    DOCTOR_NAMES``). Stored keys made from such names before 0.52 get the new key, so a new file of the name finds
    its series again: ``series.key`` where it is still the key of the series' own name (a renamed series keeps its
    old key on purpose and is left alone; so is one whose new key another series of its library has already: Admin
    -> Libraries -> Tidy series names proposes the merge), and ``organize_items.series_key``. Only names with "Dr"
    in them are read; a no-op once done."""
    from .services.filename_parser import DOCTOR_ALIAS, plain_key, series_key

    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    moved = 0
    if "series" in tables:
        rows = conn.execute(text("SELECT id, library_id, key, name FROM series WHERE name LIKE '%dr%'")).all()
        for series_id, library_id, key, name in rows:
            if not name or not DOCTOR_ALIAS.search(name):
                continue
            base, at, suffix = (key or "").partition("@")
            new = series_key(name)
            if base != plain_key(name) or new == base:
                continue
            new_key = new + at + suffix
            if conn.execute(text("SELECT 1 FROM series WHERE library_id = :l AND key = :k"),
                            {"l": library_id, "k": new_key}).first():
                log.info("Migration: series #%s keeps key %s (%s is taken in its library)", series_id, key, new_key)
                continue
            conn.execute(text("UPDATE series SET key = :k WHERE id = :id"), {"k": new_key, "id": series_id})
            moved += 1
    if "organize_items" in tables:
        rows = conn.execute(text("SELECT id, series, series_key FROM organize_items WHERE series LIKE '%dr%'")).all()
        for item_id, name, key in rows:
            if name and DOCTOR_ALIAS.search(name) and key != (new := series_key(name)):
                conn.execute(text("UPDATE organize_items SET series_key = :k WHERE id = :id"), {"k": new, "id": item_id})
                moved += 1
    if moved:
        log.info("Migration: %d series keys of \"Dr.\" names read as \"Doctor\"", moved)


AUTHORS_MIGRATION = "_book_authors_linked_0_56"
AUTHOR_NAMES_PASS = "_author_names_pass_done"
AUTHORS_APART_PASS = "_authors_apart_pass_done"


def _link_book_authors(conn) -> None:
    """0.56 (books part 1), once: every book's own row in a Books library is marked ``authors_dirty``, so the
    first ``book_authors.sync`` (startup, then the scheduler every minute) links the books to authors: one author
    per name key, an initials spelling only to the one author it can be ("A. Sapkowski" -> "Andrzej Sapkowski");
    two possible people stay apart and go to the "Authors to merge" list. Nothing is merged. A restored backup
    without the marker is marked again."""
    cols = {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if "authors_dirty" not in cols or not {"settings", "libraries"} <= tables:
        return
    if conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": AUTHORS_MIGRATION}).first():
        return
    marked = conn.execute(text(
        "UPDATE comics SET authors_dirty = 1 WHERE book_id IS NULL AND format = 'book'"
        " AND library_id IN (SELECT id FROM libraries WHERE kind = 'book' AND is_dump = 0)")).rowcount
    conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, 'true')"), {"k": AUTHORS_MIGRATION})
    if marked:
        log.info("Migration: %d books wait to be linked to their authors (services/book_authors.py)", marked)


def _author_keys(conn) -> None:
    """The keys of the authors' spellings follow ``authors.author_key`` (``book_authors.rekey``; a no-op once done).
    Once: the books of authors with several spellings are linked again, so the names shown follow today's rule."""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if not {"settings", "comics", "authors", "author_aliases", "author_pairs", "author_merges", "book_authors"} <= tables:
        return
    from .services.book_authors import rekey

    if changed := rekey(conn):
        log.info("Migration: %d stored keys of author names", changed)
    if conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": AUTHOR_NAMES_PASS}).first():
        return
    conn.execute(text(
        "UPDATE comics SET authors_dirty = 1 WHERE id IN (SELECT comic_id FROM book_authors WHERE author_id IN"
        " (SELECT author_id FROM author_aliases GROUP BY author_id HAVING COUNT(*) > 1))"))
    conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, 'true')"), {"k": AUTHOR_NAMES_PASS})


def _authors_taken_apart(conn) -> None:
    """Once: in older versions an undone merge and "Separate this spelling" left the books of a name whose words all have
    accents with the other author. Where the user did either, the books' links are made again from their names."""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if not {"settings", "comics", "author_aliases", "author_merges", "book_authors"} <= tables or \
            conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": AUTHORS_APART_PASS}).first():
        return
    conn.execute(text(
        "UPDATE comics SET authors_dirty = 1 WHERE id IN (SELECT comic_id FROM book_authors) AND"
        " (EXISTS (SELECT 1 FROM author_merges WHERE undone_at IS NOT NULL)"
        " OR EXISTS (SELECT 1 FROM author_aliases WHERE source = 'owner'))"))
    conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, 'true')"), {"k": AUTHORS_APART_PASS})


def _masterworks_keys(conn) -> None:
    """0.56: ``series_key`` reads "Daredevil Masterworks" as "Marvel Masterworks: Daredevil" and
    ignores "The" after a Masterworks line. Like ``_doctor_keys``: ``series.key`` where it is still the 0.52 key of
    the series' own name (a renamed series keeps its old key), only when the new key is free in its library (else
    Admin -> Libraries -> Tidy series names proposes the merge), and ``organize_items.series_key``. Only names with
    "Masterworks" in them are read; a no-op once done. No name changes."""
    from .services.filename_parser import key_052, series_key

    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    moved = 0
    if "series" in tables:
        rows = conn.execute(text("SELECT id, library_id, key, name FROM series WHERE name LIKE '%masterworks%'")).all()
        for series_id, library_id, key, name in rows:
            if not name:
                continue
            base, at, suffix = (key or "").partition("@")
            new = series_key(name)
            if base != key_052(name) or new == base:
                continue
            new_key = new + at + suffix
            if conn.execute(text("SELECT 1 FROM series WHERE library_id = :l AND key = :k"),
                            {"l": library_id, "k": new_key}).first():
                log.info("Migration: series #%s keeps key %s (%s is taken in its library)", series_id, key, new_key)
                continue
            conn.execute(text("UPDATE series SET key = :k WHERE id = :id"), {"k": new_key, "id": series_id})
            moved += 1
    if "organize_items" in tables:
        rows = conn.execute(text(
            "SELECT id, series, series_key FROM organize_items WHERE series LIKE '%masterworks%'")).all()
        for item_id, name, key in rows:
            if name and key != (new := series_key(name)):
                conn.execute(text("UPDATE organize_items SET series_key = :k WHERE id = :id"),
                             {"k": new, "id": item_id})
                moved += 1
    if moved:
        log.info("Migration: %d series keys of Masterworks names", moved)


def _keyed_anew(name: str) -> str:
    """SQL: the name (a column) may have another ``series_key`` now (``filename_parser.keyed_anew``)."""
    return f"({name} GLOB '*[^ -~]*' OR {name} LIKE '%++%' OR {name} LIKE '%#%')"


def _letter_keys(conn) -> None:
    """``series_key`` keeps every letter: "Słowa" is "slowa" (was "sowa"), "21世紀の少年" is its own letters (was "21");
    "C++" and "C#" are no longer "c".
    Stored keys made before are brought over; a no-op once done. Nothing is merged and no name changes.

    * ``series.key`` where it is still the old key of the series' own name, or of the one name all its comics carry
      (a renamed series: new files of the old name find it by that key). When another series of the library has the
      new key already, the two stay two series: this one gets the key of a second run ("slowa@2004"), so no scan
      moves its comics into the other one, it is logged, and Admin -> Libraries -> Tidy series names proposes the
      merge. The undo rows of renames follow the key.
    * the keys stored for an undo and the user's decisions kept by key (``services/stored_keys.py``).
    * ``organize_items.series_key``, ``tag_suggestions.tag_key`` and the remembered publishers of Dump series.
    * the book publishers' own spellings and dismissed proposals (settings; ``_publisher_letter_keys``)."""
    from .services.filename_parser import ascii_key, series_key

    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    moved = 0
    if "series" in tables:
        moved += _series_letter_keys(conn, tables)
        from .services.stored_keys import bring_over

        moved += bring_over(conn, tables)
    series_key = functools.cache(series_key)  # the items of a series share its name; for this pass only
    if {"organize_items", "comics"} <= tables:
        rows = conn.execute(text(  # most proposals carry their name: only the others read their item
            f"SELECT id, series, series_key FROM organize_items WHERE series <> '' AND {_keyed_anew('series')} UNION ALL"
            " SELECT i.id, c.series_name, i.series_key FROM organize_items i JOIN comics c ON c.id = i.comic_id"
            f" WHERE COALESCE(i.series, '') = '' AND {_keyed_anew('c.series_name')}")).all()
        for item_id, name, key in rows:
            if key != (new := series_key(name)) and key == ascii_key(name):
                conn.execute(text("UPDATE organize_items SET series_key = :k WHERE id = :id"), {"k": new, "id": item_id})
                moved += 1
    if "tag_suggestions" in tables:
        for row_id, name, key in conn.execute(text(
                f"SELECT id, tag_name, tag_key FROM tag_suggestions WHERE {_keyed_anew('tag_name')}")).all():
            if key != (new := series_key(name)) and key == ascii_key(name):
                moved += conn.execute(text(  # one suggestion of a tag per comic: a second one keeps its key
                    "UPDATE OR IGNORE tag_suggestions SET tag_key = :k WHERE id = :id"), {"k": new, "id": row_id}).rowcount
    if "dump_publisher_answers" in tables:
        from .services.dump_publishers import fingerprint

        for row_id, library_id, name, key, language in conn.execute(text(
                "SELECT id, library_id, series, series_key, language FROM dump_publisher_answers"
                f" WHERE {_keyed_anew('series')}")).all():
            if key != (new := series_key(name)) and key == ascii_key(name):
                moved += conn.execute(text(
                    "UPDATE OR IGNORE dump_publisher_answers SET series_key = :k, fingerprint = :f WHERE id = :id"),
                    {"k": new, "f": fingerprint(library_id, new, language), "id": row_id}).rowcount
    if {"settings", "publishers"} <= tables:
        moved += _publisher_letter_keys(conn, tables)
    if moved:
        log.info("Migration: %d stored keys of names with letters outside ASCII, C++ or C#", moved)


def _series_letter_keys(conn, tables: set[str]) -> int:
    from .models import LOOKED_AT_AT_START
    from .services.filename_parser import ascii_key, keyed_anew, series_key

    rows = conn.execute(text("SELECT id, library_id, key, name, year FROM series ORDER BY id")).all()
    taken = {(library_id, key) for _id, library_id, key, _name, _year in rows}
    # a series with none of these names in it, its own or its comics', has the key it had: nothing to work out
    comics = {row[0] for row in conn.execute(text(f"SELECT series_id FROM comics WHERE {LOOKED_AT_AT_START}"))} \
        if "comics" in tables else set()
    moved = 0
    for series_id, library_id, key, name, year in rows:
        if series_id not in comics and not keyed_anew(name or ""):
            continue
        base, at, suffix = (key or "").partition("@")
        if not base or base == series_key(name or ""):
            continue
        if base != ascii_key(name or ""):  # renamed: the key is of the name its comics came with
            names = [r[0] for r in conn.execute(text(
                "SELECT DISTINCT series_name FROM comics WHERE series_id = :id AND series_name IS NOT NULL"),
                {"id": series_id})] if "comics" in tables else []
            if len({series_key(n) for n in names}) != 1 or base not in map(ascii_key, names) \
                    or base == series_key(names[0]):
                continue
            name = names[0]
        new = series_key(name)
        new_key, n = new + at + suffix, 2
        if (library_id, new_key) in taken:
            run = suffix.split("-")[0] or str(year or "x")
            new_key = f"{new}@{run}"
            while (library_id, new_key) in taken:
                new_key, n = f"{new}@{run}-{n}", n + 1
            log.info("Migration: series #%s (%s) has the name of another series of its library (key %s); the two stay "
                     "apart (key %s)", series_id, name, new, new_key)
        taken.discard((library_id, key))
        taken.add((library_id, new_key))
        conn.execute(text("UPDATE series SET key = :k WHERE id = :id"), {"k": new_key, "id": series_id})
        for table, column in (("series_renames", "new_key"), ("book_renames", "new_series_key")):
            if table in tables:
                conn.execute(text(f"UPDATE {table} SET {column} = :new WHERE series_id = :id AND {column} = :old"),
                             {"new": new_key, "old": key, "id": series_id})
        moved += 1
    return moved


def _publisher_letter_keys(conn, tables: set[str]) -> int:
    """The keys ``publisher_names`` stores: the book publishers' spellings (``BOOK_ALIASES``: a group's own key leads
    to its spelling), the proposals dismissed or undone (``DECLINED``) and the keys of its undo rows. A merged name
    that is gone from the library keeps its old key: ``publishers.canonical`` finds it there."""
    from .services.filename_parser import ascii_key, series_key
    from .services.publisher_names import DECLINED
    from .services.publishers import BOOK_ALIASES, clean_name

    stored = {}
    for key in (BOOK_ALIASES, DECLINED):
        raw = conn.execute(text("SELECT value FROM settings WHERE key = :k"), {"k": key}).scalar()
        try:
            stored[key] = json.loads(raw) if raw else None
        except ValueError:
            stored[key] = None
    aliases = stored[BOOK_ALIASES] if isinstance(stored[BOOK_ALIASES], dict) else {}
    declined = stored[DECLINED] if isinstance(stored[DECLINED], list) else []
    if not aliases and not declined:
        return 0
    names = [r[0] for r in conn.execute(text("SELECT name FROM publishers"))]
    names = [clean_name(n) or "" for n in [*names, *(v for v in aliases.values() if isinstance(v, str))]]
    now = {series_key(n) for n in names}
    # the old key of a name -> its new one; an old key that is another publisher's key today stays
    to = {old: series_key(n) for n in names if (old := ascii_key(n)) not in now}
    if not to:
        return 0
    own = {k: to[k] for k in aliases if k in to and to[k] not in aliases}
    if own:
        conn.execute(text("UPDATE settings SET value = :v WHERE key = :k"), {
            "k": BOOK_ALIASES, "v": json.dumps({own.get(k, k): v for k, v in aliases.items()}, ensure_ascii=False)})

    def renamed(token: str) -> str:
        """"merge:<key>><key>", "similar:<key>|<key>", "auto:<key>"; "comics:<name>" holds no key."""
        rule, sep, keys = token.partition(":")
        if rule == "comics" or not sep:
            return token
        return rule + sep + re.sub(r"[^>|]+", lambda m: to.get(m.group(0), m.group(0)), keys)

    changed = 0
    kept = [renamed(t) if isinstance(t, str) else t for t in declined]
    if kept != declined:
        conn.execute(text("UPDATE settings SET value = :v WHERE key = :k"),
                     {"k": DECLINED, "v": json.dumps(kept, ensure_ascii=False)})
        changed += 1
    if "publisher_fixes" in tables:
        for row_id, key, raw in conn.execute(text(
                "SELECT id, key, changes_json FROM publisher_fixes WHERE undone_at IS NULL")).all():
            try:
                changes = json.loads(raw or "{}")
            except ValueError:
                continue
            old = changes.get("aliases") or {}
            new = {own.get(k, k): v for k, v in old.items()}
            if new != old or renamed(key) != key:
                conn.execute(text("UPDATE publisher_fixes SET key = :k, changes_json = :c WHERE id = :id"), {
                    "k": renamed(key), "id": row_id,
                    "c": json.dumps(changes | {"aliases": new}, ensure_ascii=False) if new != old else raw})
                changed += 1
    return len(own) + changed


def _ai_years(conn) -> None:
    """0.64: years a frame AI answer put into Dump proposals before 0.64 look like a user's
    edits ("year" in ``edited_json``). They get the marker ``organizer.YEAR_AI`` where the proposal still holds the
    AI's year: ``_auto`` answers (the user's AI click, not undone) and applied answers (``_accepted``) except
    the years the user typed over the AI's (``owner_edited``). Proposals still in the Dump only; a no-op once done."""
    from .services.organizer import YEAR_AI

    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if "ai_frame_suggestions" not in tables or "organize_items" not in tables:
        return
    ai_year: dict[int, int] = {}
    rows = conn.execute(text("SELECT payload_json FROM ai_frame_suggestions WHERE payload_json LIKE '%\"_auto\"%' "
                             "OR payload_json LIKE '%\"_accepted\"%' ORDER BY id")).all()
    for (raw,) in rows:
        try:
            payload = json.loads(raw or "{}")
        except ValueError:
            continue
        auto = payload.get("_auto") or {}
        if auto and not auto.get("undone"):
            for sid, change in (auto.get("planned") or {}).items():
                if isinstance(change, dict) and change.get("year"):
                    ai_year[int(sid)] = change["year"]
        accepted = payload.get("_accepted") or {}
        if accepted:
            typed = set(accepted.get("owner_edited") or [])
            for sid in accepted.get("files") or []:
                year = ((payload.get("files") or {}).get(str(sid)) or {}).get("year")
                if year and f"{sid}.year" not in typed:
                    ai_year[int(sid)] = year
    marked = 0
    for n in range(0, len(ai_year), 500):
        ids = sorted(ai_year)[n:n + 500]
        found = conn.execute(text(
            f"SELECT id, year, edited_json FROM organize_items WHERE status NOT IN ('applied', 'trashed') "
            f"AND id IN ({','.join(str(i) for i in ids)})")).all()
        for item_id, year, edited_raw in found:
            try:
                edited = set(json.loads(edited_raw or "[]"))
            except ValueError:
                continue
            if year != ai_year[item_id] or "year" not in edited or YEAR_AI in edited:
                continue
            conn.execute(text("UPDATE organize_items SET edited_json = :e WHERE id = :id"),
                         {"e": json.dumps(sorted(edited | {YEAR_AI})), "id": item_id})
            marked += 1
    if marked:
        log.info("Migration: %d Dump proposal years marked as the AI's", marked)


def _want_to_queue(conn) -> None:
    """For a book the read-later queue IS the "Want to read" status (services/queue.py). Every
    picked "want" (``reading_statuses``) not in its user's queue yet goes to the queue's end, oldest pick first
    (``set_at``), with that time as the day it was queued. Every start: the app keeps the two in step, so this is a
    no-op once done; it also catches the picks made under an older version (a rollback and back)."""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if not {"queue_items", "reading_statuses", "comics"} <= tables:
        return
    rows = conn.execute(text(
        "SELECT r.user_id, r.comic_id, r.set_at FROM reading_statuses r JOIN comics c ON c.id = r.comic_id "
        "WHERE r.status = 'want' AND NOT EXISTS (SELECT 1 FROM queue_items q WHERE q.user_id = r.user_id "
        "AND q.comic_id = r.comic_id) ORDER BY r.user_id, r.set_at, r.comic_id")).all()
    if not rows:
        return
    last: dict[int, int] = {}
    for user_id, comic_id, set_at in rows:
        if user_id not in last:
            top = conn.execute(text("SELECT MAX(position) FROM queue_items WHERE user_id = :u"),
                               {"u": user_id}).scalar()
            last[user_id] = -1 if top is None else top
        last[user_id] += 1
        conn.execute(text("INSERT INTO queue_items (user_id, kind, comic_id, position, added_at) "
                          "VALUES (:u, 'comic', :c, :p, COALESCE(:at, CURRENT_TIMESTAMP))"),
                     {"u": user_id, "c": comic_id, "p": last[user_id], "at": set_at})
    log.info("Migration: %d books on \"Want to read\" put in the read-later queue", len(rows))


ISBN_MIGRATION = "_migration_isbn_own_pages"


def _isbn_again(conn) -> None:
    """Once, when the app learned to find an e-book's copyright page wherever it is (MOBI too) and to ask a catalogue for
    the other ISBNs of an item: the books it may help are offered to be read again in Admin -> Updates ("ISBN: read from
    files", ``isbn_checked``): e-books without an ISBN, with one no catalogue knows, and PDFs whose ISBN came from their
    pages, which may be an advertised book's. The online lookup, where it is switched on, asks again for items with another
    ISBN beside the one no catalogue knew, and for those whose ISBN changed since they were asked. No stored value changes;
    an ISBN the user edited is left alone."""
    cols = {row[1] for row in conn.execute(text("PRAGMA table_info(comics)"))}
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if "settings" not in tables or not {"isbn", "isbn_source", "isbn_alternates", "isbn_checked", "isbn_lookup",
                                        "isbn_meta_json", "locked_fields_json", "file_ext"} <= cols:
        return
    if conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": ISBN_MIGRATION}).first():
        return
    unlocked = "instr(coalesce(locked_fields_json, ''), '\"isbn\"') = 0"
    read = conn.execute(text(
        f"UPDATE comics SET isbn_checked = 0 WHERE isbn_checked = 1 AND format = 'book' AND {unlocked} AND file_ext IN "
        "('.epub', '.kepub', '.mobi', '.azw', '.azw3', '.prc', '.pdb', '.pdf') "
        "AND (isbn IS NULL OR isbn_lookup = 'none' OR (file_ext = '.pdf' AND isbn_source = 'pdf'))")).rowcount
    asked = conn.execute(text(
        "UPDATE comics SET isbn_lookup = NULL WHERE isbn IS NOT NULL AND (isbn_lookup = 'none' AND isbn_alternates IS NOT "
        "NULL AND coalesce(isbn_source, '') <> 'manual' OR isbn_lookup IS NOT NULL AND json_valid(isbn_meta_json) "
        "AND json_extract(isbn_meta_json, '$.isbn') <> isbn)")).rowcount
    conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, 'true')"), {"k": ISBN_MIGRATION})
    if read or asked:
        log.info("Migration: %d books offered to be read for their ISBN again, %d items to be looked up again", read, asked)


YOUTUBE_NAME_MIGRATION = "_migration_youtube_name"
OLD_WATCH_NAME = "Watch later"  # 1.4's default name of the experimental YouTube section (kind ``watch_later``)


def _youtube_name(conn) -> None:
    """1.5, once: the experimental section of kind ``watch_later`` is called "YouTube" in the menu now. A library still
    named exactly 1.4's default "Watch later" gets the new default name; any other name an administrator chose stays,
    and so does the folder on disk (only the row's name changes). Skipped when another library is called "YouTube"
    already (two menu entries of one name). The marker keeps an administrator's later rename back from being undone
    at the next start."""
    tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
    if not {"settings", "libraries"} <= tables:
        return
    if conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": YOUTUBE_NAME_MIGRATION}).first():
        return
    from .services.watch_later import DEFAULT_NAME

    taken = conn.execute(text("SELECT 1 FROM libraries WHERE lower(name) = lower(:n)"), {"n": DEFAULT_NAME}).first()
    renamed = 0 if taken else conn.execute(text(
        "UPDATE libraries SET name = :new WHERE kind = 'watch_later' AND name = :old"),
        {"new": DEFAULT_NAME, "old": OLD_WATCH_NAME}).rowcount
    conn.execute(text("INSERT INTO settings (key, value) VALUES (:k, 'true')"), {"k": YOUTUBE_NAME_MIGRATION})
    if renamed:
        log.info("Migration: the library \"%s\" is called \"%s\" now (its folder is unchanged)", OLD_WATCH_NAME,
                 DEFAULT_NAME)
