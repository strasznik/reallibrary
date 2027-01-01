import type { QueryClient } from "@tanstack/react-query";

/**
 * 0.36: what to refresh when background jobs finish. Before 0.36 every finished job refetched every query on the
 * screen (the Dump list, the admin diagnostics, ...); now only the queries the finished job types can change.
 * A job type missing here still refreshes everything (except the sign-in state), as before. The jobs dock asks what
 * ended (dockJobs.ts), also while other jobs go on; each page's own interval stays as the safety net.
 */

// what the libraries show: lists, cards, the comic and series pages, Home, sidebar counts
const LIBRARY = ["comics", "comic", "series", "series-detail", "home", "libraries", "publishers", "arcs", "arc",
  "tags", "authors", "author", "missing", "next", "suggest", "stats-kinds", "book-candidates", "badges",
  // worked out from the library when they are opened: a character's reading order, a Magazines library's joins
  "reading-order", "reading-order-offer", "magazines-to-join"];
const DUMP = ["dump", "dump-count", "tags-in-dump"];
const TRASH = ["trash", "trash-summary", "badges"];
// admin views fed by the library's state (updates to fill in, diagnostics, proposals)
const ADMIN = ["upgrades", "health", "unreadable", "books-outside", "detected-languages", "convertible", "proposals",
  "descriptions"];
const LIBRARY_JOB = [...LIBRARY, ...DUMP, ...ADMIN];
// the kinds with pages of their own (audiobooks, video courses, podcasts, articles, Watch later) and their Dump rows:
// for a job that goes through every library
const MEDIA = ["audiobooks", "audiobook", "videos", "video", "podcasts", "podcast", "articles", "article", "watch-later",
  "watch-later-video", "dump-audiobooks", "dump-videos", "dump-podcasts"];

const ALWAYS = ["jobs", "io-stats"];

export const JOB_QUERIES: Record<string, readonly string[]> = {
  dump_analyze: [...DUMP, "comic"],
  dump_publishers: [...DUMP, "ai-usage"],
  // 0.50: the AI run checks (badges on Dump frames, the proposal on a series page)
  dump_run_check: [...DUMP, "dump-ai-frames", "ai-usage"],
  series_run_check: ["series-detail", "ai-usage"],
  series_report: ["series-report"],
  // the corrections review: its list; what a correction writes may show anywhere in the library
  corrections_scan: ["corrections", "upgrades"],
  corrections_apply: [...LIBRARY_JOB, "corrections", "audiobooks", "audiobook", "videos", "video"],
  corrections_undo: [...LIBRARY_JOB, "corrections", "audiobooks", "audiobook", "videos", "video"],
  series_run_check_owner: ["series-detail", "series", "ai-usage"],
  plan_tie_ins: ["plan-tie-ins", "ai-usage"],
  dump_actions: [...DUMP, ...TRASH, "comic"],
  dump_unzip: [...DUMP, ...TRASH],
  // "duplicates": a Dump copy accepted as a quality version closes its group
  dump_apply: [...LIBRARY_JOB, ...TRASH, "duplicates"],
  scan: [...LIBRARY_JOB, ...MEDIA, "dump-strays"],
  scan_paths: [...LIBRARY_JOB, ...MEDIA],
  refresh_comic: LIBRARY_JOB,
  read_retry: LIBRARY_JOB,
  metadata: LIBRARY_JOB,
  collected: LIBRARY_JOB,
  coverage_recalc: [...LIBRARY, "ai-usage"],
  coverage_recalc_ai: [...LIBRARY, "ai-usage"],
  detect_language: LIBRARY_JOB,
  ai_fill: [...LIBRARY_JOB, "ai-usage"],
  fill_after_ban: [...LIBRARY_JOB, "ai-usage"],
  cv_pending_fill: [...LIBRARY_JOB, "ai-usage"],
  books_ai: LIBRARY_JOB,
  write_comicinfo: LIBRARY_JOB,
  convert_cbz: [...LIBRARY_JOB, ...TRASH],
  reorganize_folders: [...LIBRARY_JOB, "folder-stats"],
  merge_publishers: [...LIBRARY_JOB, "admin-publishers"],
  disk_cleanup: [...LIBRARY_JOB, "folder-stats"],
  forget_missing: LIBRARY_JOB,
  apply_proposals: LIBRARY_JOB,
  isbn_read: LIBRARY_JOB,
  contents_reread: LIBRARY_JOB,
  issn_read: LIBRARY_JOB,
  reader_ids: ["comic", "highlights", "home", "reading-stats"],
  page_previews: LIBRARY_JOB,
  content_hashes: [...LIBRARY_JOB, "duplicates"],
  check_new_volumes: LIBRARY_JOB,
  fill_creators: ADMIN,
  fill_descriptions: [...ADMIN, "ai-usage"],
  duplicates: ["duplicates", "badges"],
  cover_sizes: ["duplicates", "dump"],
  page_sizes: ["duplicates", "dump", "series-detail"],
  trash_duplicates: [...LIBRARY_JOB, ...TRASH, "duplicates"],
  trash_comics: [...LIBRARY_JOB, ...TRASH],
  // "Back to the Dump": the item leaves its series for the Dump
  back_to_dump: [...LIBRARY_JOB, "comic"],
  trash_purge: TRASH,
  tag_suggestions: ["tag-suggestions", "badges"],
  // 0.51: the user's click applies the answer to the proposals
  dump_frame_ai: ["dump-ai-frames", "ai-usage", "dump"],
  tag_cleanup: ["tag-merge-proposals", "ai-usage"],
  // 0.53: book types and AI tags of books; the tag cleanup proposals (Tags page)
  book_classify: [...LIBRARY, "book-types", "ai-usage"],
  // the AI's type on Dump books
  dump_book_types: [...DUMP, "book-types", "ai-usage"],
  // 1.4: ComicVine's and the AI's votes on what a Dump file is (the card's chips, a new proposal)
  dump_kind_check: [...DUMP, "ai-usage"],
  // the AI's book names and cycles (Dump proposals, library books)
  book_titles_ai: [...LIBRARY, ...DUMP, "ai-usage"],
  // the one-time book names pass, now a background job
  book_titles_pass: [...LIBRARY, ...DUMP],
  publisher_names_pass: [...LIBRARY, ...DUMP],
  // book authors put in order with the one rule
  book_authors_pass: [...LIBRARY, ...DUMP],
  // Dump proposals refreshed with the current rules
  dump_repropose: [...DUMP, "comic"],
  tag_cleanup_apply: [...LIBRARY, ...DUMP, "tag-merges", "tags-ignored", "universe-cleanup"],
  tag_universe_cleanup: [...LIBRARY, ...DUMP, "tag-merges", "tag-suggestions", "universe-cleanup"],
  tag_universe_undo: [...LIBRARY, ...DUMP, "tag-merges", "tag-suggestions", "universe-cleanup"],
  series_describe: ["series", "series-detail", "series-descriptions", "ai-usage"],
  author_bio: ["author", "ai-usage"],
  // the AI's book <-> audiobook suggestion
  audiobook_link_ai: ["audiobook", "book-audiobooks", "audiobook-suggestions", "ai-usage"],
  // covers of audiobooks found online (the page, the cards, the Dump list)
  audiobook_covers: ["audiobook", "audiobooks", "dump-audiobooks"],
  video_link_ai: ["video", "book-videos", "video-suggestions", "ai-usage"],
  // the AI's category proposals (Dump card, course page, the review list in Admin -> Libraries)
  video_category_ai: ["video", "dump-videos", "video-category-ai", "ai-usage"],
  // new subtitle files on the course page
  video_subtitles: ["video", "video-subtitle-job"],
  video_youtube_subs: ["video", "video-subtitle-job", "video-youtube"],
  // frame covers on the cards and lesson thumbnails on the course page
  video_thumbs: ["video", "videos", "dump-videos", "book-videos", "home", "trash"],
  // the audio extracted from podcast videos: the podcast page (its episodes get their audio)
  podcast_extract: ["podcast", "podcasts"],
  // files dropped into the Articles inbox: the Articles list and the sidebar count
  article_import: ["articles", "article", "libraries"],
  // a web page saved from its address or by the bookmarklet, or an article's pictures stored
  article_fetch: ["articles", "article", "libraries"],
  // EXPERIMENTAL Watch later: a video downloaded (the list, its page, the library counts); its AI summary
  watch_later_download: ["watch-later", "watch-later-video", "libraries"],
  watch_later_summary: ["watch-later-video"],
  pdf_recount: [...LIBRARY, ...DUMP],
  // e-books read by older versions: their estimated pages
  book_pages: [...LIBRARY, ...DUMP, "duplicates"],
  // 0.56: send to reader (a book page's Kindle / Kobo state)
  send_to_kindle: ["send-info"],
  convert_book: ["send-info"],
  // 0.56: the index of book texts (search page) and the stats' e-book page estimates
  fulltext_index: ["fulltext", "fulltext-status", "reading-stats"],
  // 0.56: metadata and covers of books from the online catalogues
  // 1.4: a record re-proposes a Dump file (its kind vote)
  isbn_lookup: [...LIBRARY, ...DUMP],
  // 0.59: the quality labels of a book's versions (the book page)
  book_quality: ["comic", "duplicates"],
  // 1.4: an EPUB copy of a PDF: a new file of the book (the book page, its files, the lists)
  pdf_epub: [...LIBRARY, "epub-copy"],
  pdf_epub_ai: [...LIBRARY, "epub-copy", "ai-usage"],
  reading_plan: ["plans", "plan", "plan-universes", "ai-usage"],
  reading_plan_recalc: ["plans", "plan", "plan-universes", "ai-usage"],
  story_dates_ai: ["reading-order", "plans", "ai-usage"],
  backup: ["backups"],
  verify_backup: ["backups"],
  move_thumbs: ["system", "settings", "health", "reader-cache"],
  move_reader_cache: ["system", "settings", "health", "reader-cache"],
  // Admin -> Libraries -> Move: a switch points every item at the new folder (paths in the detail pages)
  library_move: [...LIBRARY_JOB, ...MEDIA, ...TRASH, "library-moves", "admin-libraries"],
  library_move_scan: ["library-moves", "admin-libraries"],
  // restore and db_cleanup change anything: not listed, so everything is refreshed
};

/** The query roots to refresh after these job types finished; null = everything (an unknown type). */
export function queriesFor(types: Iterable<string>): Set<string> | null {
  const out = new Set<string>(ALWAYS);
  for (const type of types) {
    const keys = JOB_QUERIES[type];
    if (!keys) return null;
    keys.forEach((k) => out.add(k));
  }
  return out;
}

/** 0.90: a change made by hand where a job would make it (Admin -> Tools: apply, undo or hide in Book authors,
 *  Publisher names, Renamed files) refreshes, at once, what that job's finish refreshes: the library and Dump lists,
 *  not only the panel. */
export function refreshLikeJob(qc: QueryClient, jobType: string): void {
  const roots = queriesFor([jobType]);
  qc.invalidateQueries({
    predicate: (q) => {
      const root = String(q.queryKey[0]);
      return root !== "auth" && (roots === null || roots.has(root));
    },
  });
}

const DEBOUNCE_MS = 500;
/** while more jobs are to come: this long from one refresh to the next, so that a queue of hundreds of short jobs does
 *  not load the page's lists again for each */
const SPACING_MS = 15_000;
let pending = new Set<string>();
let everything = false;
let timer: ReturnType<typeof setTimeout> | null = null;
let due = 0; // when the timer fires
let last = -Infinity; // the refresh before

/** Refreshes what the finished jobs can have changed: at once, the calls within DEBOUNCE_MS joined into one refresh.
 *  `more`: other jobs still run; then the first one's refresh goes out at once and those after it are gathered. */
export function refreshAfterJobs(qc: QueryClient, types: Iterable<string>, more = false): void {
  const keys = queriesFor(types);
  if (keys === null) everything = true;
  else keys.forEach((k) => pending.add(k));
  const now = Date.now();
  const at = now + (more ? Math.min(SPACING_MS, Math.max(DEBOUNCE_MS, last + SPACING_MS - now)) : DEBOUNCE_MS);
  if (timer !== null) {
    if (due <= at) return;
    clearTimeout(timer);
  }
  due = at;
  timer = setTimeout(() => {
    const roots = pending;
    const all = everything;
    pending = new Set();
    everything = false;
    timer = null;
    last = Date.now();
    qc.invalidateQueries({
      predicate: (q) => {
        const root = String(q.queryKey[0]);
        return root !== "auth" && (all || roots.has(root));
      },
    });
  }, at - now);
}
