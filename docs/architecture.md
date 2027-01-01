# Application architecture

Read the [product rules](DEVELOPMENT.md#product-rules) and [job guide](jobs.md) before changing behaviour.
Use the authenticated request's database session for catalog queries. `library_access.bind_user` adds ORM
criteria to that session, including aliases. Raw SQL, independent sessions, data already loaded before
authentication and global caches need separate review. Restricted requests skip the shared Home cache.
Resolve the user again when handling a signed link or an asynchronous delivery. See [readers](readers.md).

## Backend map

Entry and core:

- `serve.py` - the container entry point: one uvicorn worker over HTTP (8080) or HTTPS (8443, 8080 redirects),
  restarted when the admin switches modes; falls back to HTTP if the certificate does not load. `tls.py` certificate
  store and self-signed generation; `healthcheck.py` for Docker.
- `single_instance.py` - an exclusive `flock` on `<data>/reallibrary.lock`; a second process on the same data folder
  stops. Jobs, caches and the watcher assume one process.
- `main.py` - bootstrap (schema, migrations, one-time start passes), the CSRF header guard (`X-Requested-With:
  RealLibrary`), SPA serving (the fallback answers 404 JSON for api/opds/kosync paths).
- `services/samples.py` + `app/samples/` - the sample items the wizard's last question can copy into the new
  libraries (public domain, `NOTICE.md`; copied, never downloaded; read by a `scan_paths` job).
- `setup_state.py` + `api/setup.py` + `services/setup.py` - the first-run wizard ([setup.md](setup.md)). While setup is
  pending `jobs.enqueue` queues nothing and the scheduler skips its ticks. Finish checks every answer first, creates
  folders last (removed again on a refusal) and commits once.
- `models.py` SQLAlchemy models; `db.py` engine (SQLite WAL); `config.py` env config (`RC_*`) + `APP_VERSION`;
  `migrations.py` (`ADD_COLUMNS` append-only, idempotent steps in one transaction).
- `settings_store.py` - runtime settings in the DB with defaults from env ([settings.md](settings.md)); secrets never
  sent back.
- `security.py`, `api/auth.py` - sessions, the first account, registration switch; `services/client_ip.py` - trusted
  proxies (`trusted_proxies`), LAN detection, wrong-password throttling.
- `logs.py` - in-memory buffer + rotating file `<data>/logs/reallibrary.log` (Diagnostics); `audit.py` - one INFO line
  `FILE <action> comic=... name=... from=... to=... by=...` per trashed, restored, deleted, replaced, accepted, renamed
  or rewritten file; `audit.actor(name)` around a request's work.
- `manage.py` - CLI account maintenance (`python -m app.manage users|set-password|make-admin|https`), documented in
  [SERVER.md](SERVER.md).
- `compression.py` - gzip only for JSON/JS/CSS/HTML >= 1 KB; `/assets` is `immutable`, `index.html` and `sw.js`
  `no-cache`.
- `services/service_alerts.py` - one episode per external service (`ai:<id>`, `comicvine`, `isbn:<source>`,
  `whisper`, ...) shown as an admin banner after repeated failures. A new external call reports there.
- `services/update_check.py` - the daily new-version check (see *Product rules*, "No telemetry"); its notice is
  `notices.NEW_VERSION`, Admin -> Gaps after updates shows it too.
- `services/notices.py` - "Hide this notice" for the admins' notices above every page (reader cache disk, thumbnails
  disk, updates, AI sign-in, a new version): a signature of what the notice said is stored per user (`notice_dismissals`), and
  `/auth/status` lists the hidden ones (`notices_hidden`) while the present signature holds nothing new. A new notice
  of that kind gets an id and a signature there, and a `NoticeBar` in `Layout.tsx`.

Files, scanning and caches:

- `services/scanner.py` - scans (`stat` only; contents for new or changed files), `process_file`, sidecars;
  `watcher.py` inotify / polling watcher (debounced; compares the library folders themselves once a minute, so a disk
  mounted later or connected again is watched and its library scanned). Scanner write order: the read (sidecar,
  archive, e-book) runs with autoflush off and no flush before it; `_writing(db)` starts the one short write.
- `services/archive.py` (CBZ/CBR/CB7/CBT/PDF), `services/pages.py` (page and cover cache, extraction gate),
  `services/images.py` (WebP encoder; registers JPEG XL via `pillow-jxl-plugin`), `services/atomic.py` (every cache,
  cover and preview write = hidden temp + `os.replace`; fsync helpers).
- `services/reader_cache.py` - the reader cache and thumbnails locations (admin-chosen disks with markers, fallback to
  `<data>/cache` with a notice, moves as jobs). The reader cache is disposable; the thumbnails folder (covers, page
  previews) is built once and moved, never rebuilt from the library during a fallback.
- `services/previews.py` - page previews ("Allow spoilers"): three stable inside pages per comic, built once by a job.
- `services/hashes.py` - content hash, hash history, quick/full hashes. `services/duplicates.py` - duplicate groups,
  "Keep the best"; `services/series_copies.py` - one comic filed under two series (a kind of group in which nothing is
  picked); `services/quality.py` - the best version (`version_key`, page resolution, sources, size).
- `services/unreadable.py` - read failures per file (only real archive/decoder errors, never ENOSPC/EMFILE or our own
  bugs); Diagnostics "Unreadable files" and the `read_retry` job. A new reader of files records its failures there.
  A file with some damaged pages (`archive.DamagedPages`, `Comic.damaged_pages`) is listed with their numbers and is
  not unreadable: the reader shows the others, and a job that wants a few pages takes them from `pages.read_sample`.
- `services/unzip.py` - Dump ZIPs holding comics/books are unpacked by a job with zip-slip, symlink, password, size,
  ratio and free-space checks, into a hidden folder first; the ZIP goes to the trash; resumable by a marker.
- `services/upload_guard.py` - upload limit and a 10 GB free-space floor, checked before and while streaming.
- `services/disk_cleanup.py` - junk (AppleDouble `._*` only when it really is one), old `.rc-*` working files, empty
  folders; never anything else in the trash folder.
- `services/reorganize.py` - "Tidy up folders" (plan from the DB, moves as a job); `services/folders.prune_empty`
  after every move out of a folder; `services/book_folders.py` - Books filed by author / cycle templates;
  `services/book_opf.py` - the `metadata.opf` and `cover.jpg` beside a book, which go along with it.
- `services/library_move.py` + `api/library_moves.py` - moving a library to another folder or disk (see *Moving a
  library* in [the job guide](jobs.md#moving-a-library) and the user guide [MOVING.md](MOVING.md)).
- `services/maintenance.py` (forget missing, DB cleanup), `services/health.py` (diagnostics), `services/backup.py`
  (consistent SQLite snapshot + settings in a ZIP, written as `.part` and renamed), `services/stats.py`.

The Dump (inbox):

- `services/organizer.py` - proposals (`propose`), frames (`dump_group_keys`), destinations (`build_destination`),
  accepts (`apply_item`), "Restore original name". An edit that goes to the other files of its frame sets the values of
  all of them first and then makes their destinations inside `one_grouping` (the frame is grouped once, not per file).
- `services/dump_cache.py` - the Dump grouping kept between requests; session events note what a write touched and the
  next request regroups only those keys (`_patch`); an unknown write means a full pass. A write that bypasses the ORM
  must call `dump_cache.invalidate()` (or pass `described(...)` execution options on a bulk statement). `GET /dump`
  answers 304 to an unchanged ETag and pages by 20 frames. `services/dump_search.py` searches the snapshot.
- `services/back_to_dump.py` - "Back to the Dump" of a library item (see *The Dump flow* in *Product rules*).
- `services/dump_actions.py` (stored user edits), `services/dump_extras.py` (`Covers/` and `Attachments/` folders of a
  series), `services/dump_attachments.py` (a ZIP/RAR/7Z next to a Dump book is its attachment; marker words),
  `services/dump_book_frames.py` (every Dump file of ONE book - formats, versions, attachments - is one frame:
  union-find over name and metadata links, with guards for other editions, languages and volume numbers),
  `services/text_pdf.py` (a lone Dump PDF: book or comic by the strong votes, else by its pages and its name),
  `services/kind_evidence.py` (1.4: the votes of every source on what a Dump file is, `combine`, the card's chips),
  `services/dump_kind_check.py` (1.4: the job `dump_kind_check`: a ComicVine search of book-looking Dump files and the
  AI's kind question, setting `ai_kind_vote`),
  `services/release_tags.py` (which release tags of file names stand on manga in the user's own library),
  `services/dump_strays.py` (audio and video files outside the Dump folders for them, counted by the scan),
  `services/dump_book_folders.py` (a book's folder name as its cycle when it reads like one), `services/dump_books.py`
  (formats of one book share a name; a Dump book that IS a library book joins it; its index of the library's books
  follows the rows changed since, `library_at_rest` asks for changes once per proposal), `services/dump_publishers.py`
  (AI publisher lookup for frames without one).
- `services/ai_frames.py` - "AI Assist" for a whole Dump frame (one call per frame, larger frames in batches); the
  user's click applies the answer and keeps an Undo (typed values stay, `keep_typed`; the values the AI gave carry the mark
  `organizer.AI_VALUE`); run proposals never become series names.
- `services/run_check.py` - the AI run check: frames or library series whose collected editions may be several runs
  (volume order, year spread, unnumbered books, other titles, no writer in common) are asked to an AI with web search;
  "several" becomes a split proposal; the accept asks for an unchecked frame. `services/mixed_runs.py` gives
  deterministic evidence for series of single issues; `services/run_split.py` ("Split by runs", with undo),
  `services/run_join.py` ("Join runs"), `services/run_info.py` (a run's start year; until 1.3 a run of collected
  editions started with its first edition), `services/series_fixes.py` ("Series to put right": click-to-accept
  proposals for annual series and collected-only series made under older rules; the decided ones left out).

Corrections of stored values (Admin -> Tools -> "Corrections"):

- `services/corrections.py` - the review: providers (`PROVIDERS`, `register`, `Kind`, `Fix`), the list made by the job
  `corrections_scan` (once after an update, else on request) and kept in `Correction`, runs (`CorrectionRun`) with undo,
  refused ones remembered. `services/correction_writes.py` writes a field as the editors do (a library book through
  `book_titles.rename`, a series name with its key and its comics, sidecars after the commit) and says which fields the
  user decided. `api/corrections.py`: administrators only; up to `INLINE_MAX` corrections are written in the request,
  more by the jobs `corrections_apply` / `corrections_undo`. No file of the collection is changed.

Series, names and tags:

- `services/library.py` - metadata application, `assign_series`, `_pick_run` and the [run rules](DEVELOPMENT.md#series-runs).
- `services/series_merge.py` - "Merge series" (comics move by `series_id`, the target keeps its name and ComicVine
  link and is pinned, one undo per source); `services/series_names.py` + `series_dictionary.py` - one display name per
  series key (user > dictionary > ComicVine volume name > current name > style rules); "Tidy series names" proposes
  renames and merges, never automatic in the library. `filename_parser` - `series_key`, `parse_filename`,
  `split_collection_line` (publisher collection lines such as "Epic Collection" or "Masterworks" read as series +
  number + subtitle), `split_omnibus` ("Omnibus" is a format, never part of a comic/manga series name).
  `models.tidy_name` tidies series names on every set.
- `services/publishers.py` (merges, aliases, `canonical`, book publisher clean-up: contact data, legal forms),
  `services/publisher_names.py` (book publisher names made one, with undo; the shared list's proposals for names
  already in the library: `listed` for books, `listed_comics` for the rest), `services/publisher_places.py` (places of
  publication cut off), `services/publisher_list.py` (the shared publisher list and the values that are no publisher:
  `resolve`, `is_non_publisher`, `split`, `publisher_key`; see *Contributing data*).
- `services/series_cover.py` (a cover chosen by hand, a pointer only), `services/series_brief.py` ("Name (start
  year) · #id · N comics" + main authors for many series in a fixed number of queries), `services/variants.py` (files
  dropped onto a series: specials, variant covers in `<series folder>/Variant covers/`), `services/story_arc.py`
  (story-arc files with a `.txt` issue list), `services/coverage.py` + `coverage_recalc.py` (issues vs TPB/omnibus
  map from indicia OCR, ComicVine and AI), `services/collected.py` (indicia parsing + OCR), `services/missing.py`
  (missing volumes as grey placeholders; issues next to volumes are counted from the end of what the volumes collect;
  1.3: issues an owned collected edition reprints are a placeholder of source "collected", not missing),
  `coverage.reprints` (a collected edition's "#7–12" on its card, from `collected_json`, a `SUMMARY_COLS` column),
  `services/number_range.py` (one file with a range of numbers), `services/reading_direction.py` (what a file says
  about the way its pages turn).
- `services/volume_words.py` (volume and chapter numbers as other languages, scripts and habits write them),
  `services/name_corrections.py` (what these rules would read differently in items filed before, for the corrections
  review).
- `services/tags.py` (delete with the ignored list, the tag page's add / remove, the bulk delete job
  `tag_cleanup_apply`; kind "tag" only since 1.3), `tag_merge.py` (AI duplicate-tag proposals, merges with undo,
  always inside one kind of tags; the merged names per kind every tag path maps), `tag_corrections.py` (kinds of the corrections review:
  universe tags older merges turned into characters), `creator_corrections.py` (the same for people listed twice or
  with a ComicVine number), `genre_names.py` (one genre under two names: an automatic genre
  in the library's own spelling, merge proposals of English and Polish names), `tag_filter.py` (junk tags skipped, the plain
  words of `tag_stop_words.json`, `title_case`), default tags from the series name (`library.default_names`: the
  universes it names; `apply_default_tags` only for a new item, `tag_series_universe` for a book series given a
  universe; not re-added once the user edits a comic's tags). `universe_tags.py` (the shared universe list, the
  matcher, `MAX_AUTO_TAGS` and `rank`), `tag_links.py` (who added each tag: `comic_tags.source`, the migration's
  guess), `universe_cleanup.py` ("Tidy tags": plan with the trims over the limit, job
  ``tag_universe_cleanup`` with a log in ``tag_cleanup_runs``/``tag_cleanup_changes``, undo ``tag_universe_undo``).
  The 0.53 rule-based "Tag cleanup proposals" (`tag_cleanup.py`, `TagCleanupMark`, job `tag_review_ai`) were removed in
  1.3; an old database keeps its unused `tag_cleanup_marks` table.

Metadata sources:

- `services/comicvine.py` - the ComicVine client. Throttled (1.2 s) and cached in `cv_cache`; budgets per resource
  (180/h), over all resources (`comicvine_hourly_total`) and per 10 minutes (`comicvine_window_total`), request times
  kept over a restart. A blocked key (HTTP 403 / a Cloudflare page) pauses every request (2 h, doubled per repeat up to
  12 h); a rejected key stops until a new key is saved. Never catch these per item and ask again for the next one.
  `comicvine_auto` off = no automatic request at all: only a client built with `manual=True` (a button the user
  pressed for that one thing) may ask. A new ComicVine caller is automatic unless it is such a button.
- `services/ai.py` - providers (`anthropic`, `openai`, `local`, `chatgpt`, `foundry`, `openrouter`) in priority order
  (`settings_store.provider_chain`); `ai.with_fallback` (one request) and `ai.ProviderChain` (jobs) move to the next
  provider on `ProviderUnavailable` (connection, timeout, 401/403, 429, 404, 5xx, no model) or three plain errors in a
  row; transient errors retry the same provider first; a failing provider is skipped for a while. A refusal
  (`ai.Refused`: the model declines, or a content filter, which is asked once more without the cover) belongs to the item:
  it detours to the next provider for that item and never counts against the provider. `services/ai_failures.py` remembers
  the items automatic jobs got no usable answer about: twice, then left alone for 30 days or until their data change. A
  new automatic AI job over items uses it too (`ready`, `Tries`); what the user starts by hand always asks.
  `ai.CONTEXT` (one sentence of plain context: published comics, manga and books) goes first in every system text.
  "Send the cover image" is per provider and enforced in `ai._ask`, also down a fallback chain.
- `services/chatgpt.py` - EXPERIMENTAL ChatGPT plan sign-in, never verified against a real account. It follows OpenAI's
  "Sign in with ChatGPT" token-sharing guide for open-source apps; re-check that guide before changing it. Its redirect
  must be an `http://127.0.0.1` loopback (an OpenAI requirement), which a server cannot receive: hence the
  paste-the-address flow.
- `services/web_search.py` - step 2 of an AI question with web search: the provider's own tool (OpenAI/Azure
  Responses `web_search`, Anthropic's server tool, OpenRouter's `web` plugin) or an external service
  (`services/web_search_external.py`: SearXNG JSON or Brave Search; results are handed to the model as quoted,
  untrusted data). A daily budget (`web_search_daily`) and per-job shares (`web_search_job_shares`); searches are
  reserved before the call. Answers keep their sources (`components/WebSources.tsx`).
- `services/ai_fill.py` (new items get empty fields from the AI; `metadata_order` AI-first or ComicVine-first),
  `ai_comicvine.py` (ComicVine candidates picked by the AI), `ai_search.py` (the only AI call on the request path,
  whitelisted onto list filters), `ai_usage.py` + `ai_prices.py` (one usage row per call, tokens never estimated,
  prices manual or from the public Azure Retail Prices API), `fill_after_ban.py` + `cv_pending.py` (AI-filled items
  that still want ComicVine, asked later when ComicVine can be asked), `series_describe.py`, `author_bio.py`,
  `book_classify.py`, `reading_plans.py` (AI reading plans per universe, character or event).
- `services/publication_order.py` - a character's or a team's comics by when their stories were FIRST published, in blocks
  per writer ("Reading order", `pages/ReadingOrderPage.tsx`, `GET /plans/published`): worked out from the database
  whenever it is opened, nothing stored, no AI. `story_dates.py` says when that was: the user's date, a single issue's
  own, the dated issues an edition collects, the AI's answer, an estimate where the known facts leave little room; never
  the year an edition was printed (such a comic is listed as "Date not known"). `story_dates` holds the user's and the
  AI's dates only. What an administrator moves, takes out or puts in is kept in one reading plan per name
  (`ReadingPlan.mode` "published", `corrections_json`, `order_corrections.py`: a move names a neighbour, not a position)
  and applied to whatever the order is then; a locked plan holds a copy of its order. Users limited to some libraries get
  the order of the comics there without that plan. `story_dates_ai.py` (job, an administrator's click) asks about the
  undated ones, many in one question, each once until its title or contents change.
- `services/isbn.py` (ISBNs read from the files, check digit verified, ISBN-13), `isbn_pages.py` (which of the ISBNs a
  file prints are its own: the imprint page's, never an advert's; words in `app/data/isbn_words.json`), `isbn_match.py`
  (whether a catalogue's record is of this item: title, authors, volume), `isbn_corrections.py` (corrections of stored
  ISBNs that are another book's and of what they filled in), `isbn_names.py`, `issn.py` (a
  magazine's ISSN from its file), `isbn_lookup.py` (online lookups - Open Library, Google Books with the user's key,
  the Polish National Library - one request at a time per source, a pause on 403/429/5xx, cache `isbn_cache`; fills
  empty unlocked fields only, from a record of the item itself; other ISBNs of the item are asked when no source knows
  its own; covers kept in `<data>/isbn_covers/`; off by default; 1.4: every Dump file with an ISBN
  is asked too, a file not proposed as a book only for its records, the kind vote: `kind_only`, `kind_waiting`).
- `services/language.py` + `detect_language` job - language from metadata, names, folders, the text of e-books and PDFs,
  OCR, and last the ISBN and publisher; `decide` is the one order for all kinds of files (its words:
  `app/data/languages.json`). An assumed language (`language_source` "default") counts as unknown (`known`).
- `services/language_corrections.py`, `services/publisher_corrections.py` - what the corrections review proposes for
  languages, descriptions in another language than the item, publishers and series without one.
- `services/releases.py` - new manga volumes from ComicVine, stored on the series; pages read the DB only.

Books:

- `services/books.py` - e-book metadata and covers (EPUB OPF, MOBI/AZW EXTH, FB2, PDF info), `parse_book_filename`,
  `people` (the ONE rule for a book's authors: split on ";", "&", "/", " and ", ", " between full names; "Family,
  Given" turned round; translators, roles and life years out). Comic archives in a Books library are read like comics
  with book naming.
- `services/book_readings.py` - the names of a book from everything the scan holds: which side of "A - B" is the author
  (metadata, folder, the library's authors, the given-name list), titles that name no book, folders. A name only the
  shape of the file name gave is marked in `comics.unsure_fields_json` (`library.unsure_fields`): the AI, a catalogue and
  better metadata may replace it, the user's edit settles it. `person_names.py` - what is a person's name, its order, two
  people written as one, degrees (text and `app/data` only). `book_opf.py` - the `metadata.opf` a library manager keeps
  beside a book, read once with a new or changed book file; the best source after the sidecar and the user's locks.
- `services/book_files.py` (one book, several files: other formats and attachments point at the book's row via
  `Comic.book_id`), `book_marks.py` (what is the book's and what one file's: the one function for every way the main
  file changes, and what it takes to change it back when a trashed file is restored), `book_side_corrections.py` (the
  review list of what the user once set on a file that is not the main one any more), `book_xml.py` (an EPUB's XML as
  books hold it: other encodings, small mistakes), `book_versions.py` + `book_quality.py` (quality versions per format family; the served version
  is the user's pick, else the best score), `book_places.py` (a book's newest place in any of its files: what Home, the
  lists with their status filters, OPDS "Continue reading" and the MCP tools show), `book_identity.py` (what keeps two book files apart: another edition or
  volume; an ISBN or author in common), `book_link_corrections.py` (the lists of the corrections review about a wrong
  link, one book kept as two, one cycle in two series), `known_cycles.py` (a Dump book whose title or name says a cycle
  the library has), `book_duplicates.py` (ISBN / title / edition groups; editions are never one book), `book_pages.py`
  (real pages vs EPUB chapters vs estimated pages from the text length; never compare them with each other),
  `book_titles.py` (clean titles from shop slugs without `data/shop_suffixes.json`, Anna's-Archive-style names;
  cycles, also the first volume that came before the others), `book_corrections.py` (books' part of the corrections
  review: authors, titles and cycles that today's rules read better), `book_file_names.py` (tidy also renames Books
  files, logged with undo), `book_authors.py` +
  `book_author_names.py` (authors as entities, aliases, merge proposals, undo), `book_cycles.py` (a cycle IS the Books
  series; totals and gaps), `book_universes.py`, `book_types.py` (one type per book from the admin's list, the AI
  picks only from it), `shelves.py` + `reading_log.py` + `reading_stats.py` (statuses, shelves, reading days, goals;
  before a row goes for good `reading_stats.keep` adds its days and finished date to `reading_past`, sums without a title),
  `queue.py` (favourites and the read-later queue; the queue IS "Want to read").
- `services/browse_sort.py` - the orders of `GET /comics` (the Covers layout, Home's search results) and `GET /series`:
  best match (the search's own order), run start (each run kept together in number order), the item's own release year,
  added, title; items without a year last, two runs of one name never mixed in the series order, every order ends with
  the id (stable paging). `services/saved_views.py` + `api/saved_views.py`:
  saved views of a library page (`saved_views`: user, library, name, position, the page's checked URL parameters):
  a query, not a list of items, so a table of its own and no kind of shelf; per user, only libraries the user may
  open, removed with the library or the user (`ON DELETE CASCADE`).
- `services/browse_filter.py` - the tag and language filters of the library page, the same in `GET /comics`, `/series`,
  `/titles` (their cards then count only the comics that match) and `POST /comics/series-read`.
- `services/item_search.py` + `services/search_index.py` - the one search behind every search box: `GET /comics`,
  `/series`, `/titles`, OPDS, MCP and the dialogs that pick an item or a series ask `item_search.find(db, text)`; the
  article list and any other short list use `search_index.among`. The words of the items (columns only) are kept in
  memory, about a kilobyte an item, and follow every commit through session events; every row is compared again after
  a bulk statement on a searched column and once an hour. A library of more than 2000 items is read and compared by a
  thread, in portions (`item_search.warm` after the start): no search waits for it. Until the index is there the rows
  themselves answer (`_plain`: the same words and order, no other endings, nothing similar). `find` gives the
  request's connection back to the pool before it waits for a lock. Every word must match somewhere in the item, in
  any field and order; `similar=true` on those endpoints also answers, when nothing matches, with items one slip of
  the keys away, and the answer then says `"similar": true` (the page shows "Nothing matches exactly").
  `services/word_forms.py`: other endings of a word; lists of little words and of words that introduce a number in
  `app/data/`. `services/sort_names.py`: the place of a name in an alphabetical list, also as the SQL function
  `rl_sort` (`browse_sort.by_name`); use it instead of `lower(name)` for a list a person reads.
- `services/fulltext.py` - "Search inside books": its own SQLite FTS5 file `<data>/fulltext.db` (a rebuildable cache,
  not in backups), text folded so snippets highlight the original. Never "rebuild" it from its content table. Words a
  PDF breaks at the end of a line are joined; Japanese and Chinese text gets an invisible break around every character.
  A change of the stored text raises `TEXT_VERSION` (the index renews its rows itself), a change of the tables
  `SCHEMA_VERSION` (every book is read again). A book that is not on the disk now is no failure and no unreadable file:
  nothing is stored about it and it is asked again after `AWAY_PAUSE`. Every function that opens the index carries
  `@renews`: a damaged file is emptied in place and filled again by the next pass.
- `services/send_reader.py` - "Send to Kindle" through the admin's SMTP server; "Download for Kobo" via kepubify;
  calibre's `ebook-convert` only when it is on PATH. `services/highlights.py` + `highlight_parsers.py` - highlights
  from KOReader and Kindle "My Clippings" (a data-only Lua reader, nothing executed).
- 1.4: "Make an EPUB copy" of a book's PDF: `services/pdf_epub.py` (the plan, the jobs `pdf_epub` (main lane: it reads
  the PDF) and `pdf_epub_ai` (AI lane, only with "Improve the structure with AI"; it gets the rebuilt text as JSON in
  `<data>/pdf-epub/job-<id>/`, never reads the library), the filing under `FILES_LOCK` + `DUMP_LOCK` through
  `safe_move.move_file` + `scanner.process_file` + `book_files.link`; when the PDF was the book's main file by default
  (not locked "book" by the user's "make main") the EPUB becomes the main file (`book_files.make_main` with `whole`: the
  book's metadata, locks, tags and marks go along), else the book row is locked so the name rules keep it the book; a
  failure after the move removes the new file again), `services/pdf_text.py` (PDFium per character: lines with
  their place, size, bold/italic from the font, raised note markers, PDFium's line-end hyphens; pictures; `PDF_LOCK`
  per page), `services/pdf_reflow.py` (pure: body size and leading, running headers/footers/page numbers/dotted
  contents lines out, footnotes to end notes, headings by size/"Rozdział"/bold, paragraphs by indent/gap/short line,
  hyphenation decided by the book's own vocabulary), `services/epub_writer.py` (EPUB 3: mimetype first, OPF with the
  book's metadata and the `GENERATOR` mark `book_quality` labels "converted", nav + NCX, one file per chapter, end
  notes, cover). The AI only answers roles per block id (`apply_roles`): it cannot change the text. Test PDFs are typeset
  by `scripts/layoutpdf.py` (base-14 fonts with a Polish encoding, justified lines, headers, notes, a figure).
  `jobs.JobRefused` ends a job "failed" with a message for the user and no traceback (a scan has no text layer).

Audiobooks, videos, magazines, notes:

- `services/audiobooks.py` - library kind `audiobook`, intake `Dump/Audiobooks`, rows `Audiobook`/`AudioTrack`/
  `AudioProgress`. A unit owns only its own files; moves are journaled in `<data>/audiobook-moves` until the commit
  and finished or undone at start (`recover_moves`). A journal goes only when every file is at its end: while the
  library is not mounted it waits (the next scan tries again, `retry_moves`), and after `KEPT_STARTS` starts that could
  not settle it, it goes to `<data>/moves-set-aside` and the files are listed in Diagnostics. A move is refused while
  files are still being copied. The parts file of a merge is in the journal of its move too (`Move.made` / `drop`): it
  is on the disk only when the database holds the merged audiobook. A Dump accept has such a journal too (kind
  `accept`, `organizer._move_accepted`). Streams via
  the session or signed URLs (`_audio_url_secret`, "Open in player" M3U). `audiobook_covers.py` (a picture file next
  to the audiobook from a linked book or online catalogues, only on a title + author match; off by default),
  `audiobook_merge.py` (parts of one audiobook via a `.audiobook-parts.json` marker), `audiobook_series.py`,
  `audiobook_links.py` (links to books), `audiobook_corrections.py` (kinds of the corrections review). Which files
  are one audiobook, their order and names come from the names on disk (`audio_names.py`: discs, parts, readers, notes,
  covers; pure functions) and the tags, whose letters `code_pages.py` puts right when they were written in another code
  page. An audiobook with a row is never regrouped by those rules (`audiobook_known.py`): a rescan, a moved or renamed
  folder and an added disc keep its id, progress and links. A new grouping rule goes behind `Known` with a test in
  `tests/test_audiobook_grouping.py`.
- `services/videos.py` - library kind `video` (training courses): recognition of courses, chapters and attachments;
  lesson lengths read from container headers (MP4, Matroska, AVI, FLV, ASF; ffprobe for MPEG streams); progress per
  lesson; "watched" only on the user's answer; signed URLs for players and the attachment folder (HTML/SVG
  attachments served sandboxed). `video_names.py` (chapters, lesson titles, their order, author and title of a Dump
  course, all from names; words in `app/data/video_words.json`), `video_sub_files.py` (which subtitle file belongs to
  which lesson), `video_anchors.py` (a course with anything of a user's on it is one course at every scan;
  one an older version took apart is put together again only on exact evidence). A change of these rules raises
  `videos.READ_RULES`: the next scan reads every course once more; stored titles and authors stay and are proposed in
  the corrections review (`video_corrections.py`). A lesson's own title (`lesson_titles_json`, lock `lesson_titles`)
  wins over the file's name. `video_subtitles.py` (a LOCAL Whisper server only - private, loopback or link-local
  addresses, checked on every request - and embedded text subtitle streams via ffprobe/ffmpeg; only on the user's
  request; generated files tracked so "overwrite" never replaces a file the app did not write), `video_youtube.py`
  (EXPERIMENTAL "Subtitles from YouTube": yt-dlp as a subprocess with `--ignore-config --no-cache-dir
  --skip-download`, subtitles only, one run at a time, only on the user's press; author tracks rank above automatic
  captions above machine translations), `video_thumbs.py` (frame covers and lesson thumbnails by ffmpeg on the media
  lane, never inside a scan), `video_categories.py` + `video_category_ai.py` (categories from the admin's list; the AI
  only proposes).
- Shared by the scans of these kinds: `out_of_sight.py` (what a scan could not look at - no permission, an I/O error -
  is unknown, not gone: a row with a file there stays as it is, nothing new is made beside it) and `moved_rows.py` (a
  course or podcast moved or renamed outside the app keeps its row on the evidence of its files; the Dump takes a row
  out of a library only when the library is there and the files are gone from it) and `scan_area.py` (the watcher's
  changes: only the top folders they lie in are looked at, and only rows there can go missing; the scheduled scan looks
  at everything). "Still being copied" is one question for all kinds: `scanner.changed_lately` /
  `still_being_written`.
- `services/podcasts.py` + `api/podcasts.py` - library kind `podcast` (optional), intake `Dump/Podcasts`, rows
  `Podcast`/`PodcastEpisode`/`PodcastProgress`/`PodcastView`/`PodcastExtract`. ONE FOLDER = ONE PODCAST: the audio
  files (the audiobooks' `AUDIO_EXTS`) and video files (the video courses' `VIDEO_EXTS`) directly in a folder are its
  episodes; an audio and a video file of the same stem are one episode (`pair_files`); subfolders are visited on their
  own; loose files at a root belong to no podcast. An episode's identity is its `key` (the file stem): progress
  (per user, shared by its audio and video) and the extract record follow it; all paths below the podcast folder are
  relative. `podcast_names.py` reads the dates, numbers and titles, all names of a podcast together (`style_of`: day or
  month first, bare numbers that count). Order (`order_episodes`, oldest = `idx` 0): the date in the names/tags when
  two of three episodes have one, else the number likewise, else by name when most names carry numbers, else by
  file date; each user picks newest or oldest first per podcast (`PodcastView`). A season or year folder is titled
  after its show too (`folder_title`). Scans list + `stat`; tags
  (mutagen) and lengths (`videos.media_duration`) only for new or changed files. Moves reuse
  `audiobooks.move_folder` and its journal (kinds `podcast`, `podcast-file`, `podcast-file-restore`); signed
  addresses `audiobooks.sign(scope="podcast")` (`/api/pcast/...`). The frontend reuses both players:
  `AudiobookPlayer` (`start` / `onSave` props) for audio episodes, `VideoPlayer` (`base="podcasts"`) for video ones.
  "Extract the audio" (`podcast_extract`, media lane, stoppable, the user's tier; never `FILE_CHANGING` or
  `AUTO_RESUME`): `plan_extract` copies the first audio stream when its codec has a plain audio container
  (`COPY_CODECS`: AAC -> .m4a, MP3, Opus, Vorbis -> .ogg, FLAC), else encodes AAC 160k (stereo at most); ffmpeg writes a
  hidden `.rc-extract-*` temp next to the video, ffprobe checks it (an audio stream, no picture, the video's length
  within `LENGTH_TOLERANCE_S` or `LENGTH_TOLERANCE_SHARE`), `safe_move.rename_noreplace` names it (a taken name: the
  temp goes, nothing is replaced), and a verified `PodcastExtract` row records the pair. "Delete the video, keep the
  audio" (`trash_video`) only while that row is verified and the audio file still has its recorded size and mtime;
  the video goes to the trash as a `TrashItem` with `podcast_id` and snapshot `episode_file` (restorable; deleting it
  for good drops the pair's row). Trash, accept and delete-video wait while an extract job of the podcast is queued
  or running (409). An application stop cuts ffmpeg off; the job goes on with that episode after the restart. Not done
  (yet): offline copies, own notes, lists/favourites, links to books.
- `services/articles.py` + `api/articles.py` - library kind `article` (optional, one per install, always managed;
  the setup wizard asks about it), rows `Article` / `ArticleState` (read state and progress per user). ONE FOLDER = ONE
  ARTICLE: `<library>/<year>/<YYYY-MM-DD> <title>/` with `article.md` (YAML front matter + the text, pictures as
  `images/NNN.ext`), `images/`, `article.json` (the record a scan rebuilds the row from, `uid` = the identity that
  follows a folder moved by hand) and the original (`original.mhtml`, or a dropped file with the pictures it links under
  `original/`); notes in `My notes/` (own_files kind `article`). New folders are written in a hidden `.rc-article-*`
  staging folder and renamed into place (`file_article`; a failure moves a dropped file back). The inbox (`Inbox` /
  `Do zapisania`) is watched: `scan_library` hands ready files to `article_import` (main lane, `FILE_CHANGING`, a
  retry preflight); a file still being copied waits (`scanner.note_copying`). `services/article_html.py`: `prepare`
  (lazy pictures, absolute addresses, no scripts), `page_info` (JSON-LD, meta tags, then `article_facts.py`: the author
  line and the date a person sees on the page), `extract` (readability, with `article_shape.py` before, in and after it:
  consent banners and share boxes go, headings, tables, lists, code and notes stay; words of box names in
  `app/data/article_*_words.json`), `localize`
  (`Pictures`: checked by Pillow or as an SVG document, one copy per content, `MAX_IMAGES` / `MAX_IMAGE_BYTES` /
  `MAX_IMAGES_TOTAL`), `sanitize` (nh3 allow-list: the security boundary, whatever the steps before it let through),
  `to_markdown` (markdownify), `render` (markdown-it, sanitized
  again; a picture with a web address becomes a link: the reader never loads anything from another site).
  `services/mhtml.py` reads and writes MHTML with the standard library. Saving a page (`POST /api/articles`, the
  bookmarklet's `POST /api/articles/capture` with the page the browser shows, a `BIG_BODIES` entry of 9 MB, the page
  kept in `<data>/articles/incoming/` until it is saved: a retry reads it again and never fetches the address instead,
  which may show a sign-in page; refused while 20 of the user's wait, `jobs.many_waiting`, and both when the data
  folder's disk has less than 1 GB free) runs the job `article_fetch` (media lane, the user's tier, never
  resumed by itself, not `FILE_CHANGING`: it only adds a folder): `save_page` fetches through
  `services/net_fetch.py` (the SSRF guard: http/https, every DNS answer public, the connection to the checked IP with
  the name in `Host` and as the TLS server name, redirects (and a `<meta>` refresh of at most 10 s) followed by hand
  and checked again, the page's origin as the pictures' Referer, `trust_env=False`,
  caps counted after decompression; `Fetcher(resolver=, transport=)` lets tests run without network) and writes
  `original.mhtml` with the pictures it got. A fetched page that is still only a redirect (a longer refresh, a script
  that sets the location on a page with hardly any text: `article_html.redirect_stub`) is refused, never saved; the
  title the page shows (`choose_title`: Open Graph, `<h1>`, `<title>` without the site's name) beats a JSON-LD
  `headline`, which some sites fill with a description. A site's or an address's problem ends the job with
  `jobs.JobRefused` (its message for the user, a WARNING line, no traceback). "Store the pictures" (`store_pictures`) fetches the pictures a text still
  links later. The same page saved twice answers 409 with the existing article (`url_key`) unless the user saves again.
  E-readers: `epub_for` makes the article's EPUB once per text in `<data>/articles/epub/` through `epub_writer`
  ("xhtml" blocks keep links, lists, quotes, code and tables; WebP / AVIF become JPEG or PNG; `generator`
  "RealLibrary article"; `identifier` from `uid` and `modified` = the saved date, so the same text gives the same bytes
  and KOSync "Binary" matching finds a rebuilt copy) and stores `ko_hash` / `epub_name`. The download, the OPDS feed
  `/opds/articles` (newest first, "Not read yet"; only keys that open EPUB) and Send to Kindle (`send_to_kindle` with
  `article_id`) hand out that file; KOSync / CrossPoint progress of an unknown document is looked up there
  (`find_by_ko_hash`, `sync_progress`: the end marks it read), and the GET answers the app's reader's place when it
  is newer. The original is shown only through a signed
  address (`/api/aorig/<token>/...`, scope "article") under a sandbox CSP without scripts or same-origin, with its
  pictures and style sheets from its own parts; or downloaded. The list and the detail read the database only
  (`test_v0_70_browse_no_disk.py`); the text is read when an article is opened. Delete = the trash (the folder moves
  through `audiobooks.move_folder` with the journal kind `article`); only an admin or the person who saved it renames
  or deletes; notes are the admins' like every own file. An article whose folder is gone from the disk leaves the
  lists at the next scan and comes back with its read states when the folder does; Delete then removes the row
  (`forget`, only while the library itself is there). Saved videos the same.
- `services/watch_later.py` + `api/watch_later.py` - EXPERIMENTAL library kind `watch_later` (optional, one per
  install, always managed; the setup wizard asks an experimental yes/no question with a warning, Admin → Libraries can
  add it and that switches `watch_later_download` on), rows `WatchVideo` / `WatchState` (position and watched per
  user). The row exists from the save on: status `queued` → `downloading` → `ready`, or `failed` / `stopped` with
  `error` (no folder, `path` None; Retry queues it again; a scan never marks such a row missing; `recover` at start
  marks a download an app stop cut off and removes `.rc-watch-*` staging folders). ONE FOLDER = ONE VIDEO:
  `<library>/<YYYY>/<YYYY-MM-DD> <title> [<id>]/` with `video.mp4` (another container when the format has no MP4),
  `subtitles.<lang>.srt` / `subtitles.<lang>.auto.srt` (the video's own language: author > automatic; never a
  translation; `video_youtube.pick_tracks` with ""), `thumbnail.jpg`, `watch.json` (written by the app from chosen
  fields: yt-dlp's info JSON carries signed media addresses with the downloader's IP and is never kept; a scan
  rebuilds rows from it, `uid` follows a folder moved by hand), `summary.md`, `My notes/` (own_files kind
  `watch_later`). The job `watch_later_download` (media lane, the user's tier, `STOPPABLE`, never `AUTO_RESUME`, not
  `FILE_CHANGING`: it only adds a folder): `fetch_info` (`-J` with the format choice, through `video_youtube.run_ytdlp`
  and its one-run-at-a-time lock), `check_room` (the cap `watch_later_max_mb` and the free space with room for the
  merge), then the download as a subprocess of its own (`_run_download`: its own process group so a stop kills ffmpeg
  too, stdout read line by line for `--progress-template` lines, killed after `STALL_S` without output or `MAX_RUN_S`;
  the lock is not held, so the course dialog's YouTube search is not blocked for the whole download) from the info
  JSON just read (`--load-info-json`: no second page request) into a hidden staging folder renamed into place;
  progress (bytes, MB/s) goes to the jobs dock, the bytes are watched against the cap while downloading. Format:
  `-f "bv*+ba/b" -S "lang,res:<q>,vcodec:h264,acodec:aac" --merge-output-format mp4` (`res` is the smaller side).
  Tests: `_download_runner` and `video_youtube._runner` replace yt-dlp. Cookies: an administrator's cookies.txt
  (`clean_cookies` keeps youtube.com / google.com lines), `<data>/watch_later/cookies.txt` mode 0600, never returned
  or logged, not in backups; each run gets a private copy (yt-dlp writes its jar back). The list's thumbnail is a
  copy in the thumbnails cache (`thumbs_root/watch_later/`), so the list and the detail read the database only
  (`test_v0_70_browse_no_disk.py`). "Summarise with AI" (`watch_later_summary`, AI lane, the user's tier, an
  administrator's click): the transcript of the best subtitles (`transcript`: timings, tags and the rolling repeats of
  automatic captions out), in one question when it fits `CHUNK_CHARS` (smaller for a local provider: there is no
  per-provider context setting), else notes of every part with a fixed prompt (map) joined into the summary with the
  user's prompt (reduce, in rounds when the notes are still too long). The dialog shows the prompt first; "Save as
  the default" stores it for the install (`watch_later_prompt`). The result is stored in the row and `summary.md`,
  with the prompt, language and date; downloadable as Markdown.
- `services/magazines.py` - library kind `magazine`: issues are `comics` rows (series = title, number = issue,
  year + month = cover date, `special` = a bookazine); layout `<Title>/<Year>/<Title> <NNN> (<YYYY-MM>).<ext>`;
  detection from known titles (`known_titles`: the shipped `magazine_titles.json`, the setting `extra_magazine_titles`,
  the series of the Magazines library), title codes and any other title before a number or a date; site tags
  (`SITE_TAGS`) are noise. The number and the date of every name are read by `services/magazine_facts.py` with the words
  of `magazine_words.json` (twelve languages): a number a word names, a volume with its number, the cover date (its month
  is the number when there is no other, a dated weekly's number is its day), double issues ("7-8"). The folders name the
  title, never the publisher; the day a PDF was made is no cover date; a file in the library keeps its reading at a later
  scan (`stored_reading`), what a better reader says differently is offered in the corrections review
  (`services/magazine_corrections.py`). In the Dump only a listed title, a title of the library or an ISSN sends a file to
  Magazines (`decides`); any other name that looks like an issue's gets a chip on its card (`MAYBE`), and a special of a
  title nobody knows is offered (`PARENT`). A title marked `specials`, or one of
  the user's own list, makes every name that begins with it a magazine (`Known.always`): no AI, no ISBN record argues
  with it. Other signs (an ISSN without an ISBN, a magazine site, a periodical's publisher) are votes in
  `kind_evidence.magazine_votes`. A Dump file read as a magazine gets no search for collected issues, no run check and
  no ComicVine (`settle`; `jobs._kind_known` holds the search back until the kind is known). A series
  that is a special or a single year of another magazine in the library is offered to it, on its page and in a list on
  the library page (`misfiled`, `parent_magazine`; `reread` says what each file becomes). `POST
  /series/{id}/into-magazine` is a merge with an undo, `/own-magazine` ends the offer (`_magazines_apart`). `special` follows the current name and place on every scan
  and Dump proposal unless the user set it (`magazines.set_special`, the `special` locked field).
- `services/run_numbering.py` - which numbering each single issue of a comic series belongs to, told by all of them (a run
  ComicVine matched only in part is one numbering, two runs of one name are two); used through `api.common.numbering` by
  the reading order, "next" and the missing numbers.
- `services/magazine_order.py` - a magazine's numbering: one that goes on for ever, or one that starts again every year or
  volume (`numbering`, told by the issues themselves); from it the reading order, the next issue, the missing numbers
  (only between two owned issues, never across years), the issue map and which files are versions of one issue.
  `api/common.series_order`, `missing.missing_numbers`, `coverage.series_coverage` and the callers of
  `quality.mark_versions` ask it for a series of a Magazines library.
- `services/own_files.py` - the user's own notes and files per course, chapter, lesson, series or item, in an own
  folder inside the collection: one Markdown note + a pictures folder + a files folder. The names follow the install
  language (`own_files.NAMES`, `own_names()`): `My notes/` with `Note.md`, `Images/`, `Files/` (English), `Moje/` with
  `Notatka.md`, `Obrazy/`, `Pliki/` (Polish); never both in one install. `scanner.SKIP_DIRS` holds the own folder of
  every language (`OWN_DIRS`), except at the top of the Dump, where a folder of that name is the user's
  (`scanner.DUMP_TOP_DIRS`; "Variant covers" too). The browser gets the names from the API (`names` in the level and in `/own-notes`) and
  never hard-codes them. Places are remembered (`OwnPlace`) and follow tidy-ups and merges; note writes carry a base
  version (409 on conflict). Editor: TipTap (`components/NoteEditor.tsx`, lazy chunk).
- `services/left_behind.py` - what is kept under the id of a row without a foreign key goes out of the way when the row
  goes, because SQLite gives the id again (a library removed and added again shuffles them): notes become notes without
  an entry (`own_places.gone_json` keeps the name and the path; `own_files.take_back` returns them after a scan), a removed
  library's variant covers are forgotten, comics leave the reading plans, `data/extras/<kind>-<id>` moves to
  `data/extras/removed`. A `before_flush` hook of `models.py`; `settle_up` repeats it at every start and after a restore.
- `install_language.py` - the install language (`install_language` setting, "en" | "pl"): set once by the setup
  wizard's Finish, "pl" for an install set up before it existed, "en" without an answer; never changed afterwards.
  It names the folders the app writes (`own_files`), picks the AI's book-tag vocabulary (`services/book_tags.py`:
  the prompt sentence, the starter tags, the ISBN subjects table, the tag cleanup's English-to-Polish rule), the
  default book types (`settings_store.default_book_types`) and the default OCR languages
  (`settings_store.default_ocr_langs`). `auto_ai_language` (descriptions) is separate and
  editable.
- `services/data_lists.py` + `app/data/*.json` - the shipped name-recognition lists (shop suffixes of book file names,
  tag stop-words, tool markers, scan words, source tags of file names, starter book tags per language, the
  publisher list and the values that are no publisher, the lines of thick paperbacks, the words
  around an ISBN, of volumes and chapters, of audio file names, video courses and magazine issues,
  the words that tell a language, the search's little words; plus the default book types per language, which have no overlay) and their per-install overlays (`extra_*` settings, Admin → Files and disks → Own words for file names and tags). Consumers
  call `merged(name)` / `merged_set(name)` (shipped + overlay); `load_all()` checks every file at start. See
  *Contributing data*.

Reading and devices:

- `api/comics.py` (detail, pages, cover, progress, edit, match), `api/library.py` (libraries, series, Home, releases,
  search links), `api/manage.py` (Dump, upload, duplicates, ComicVine search, jobs), `api/admin.py`.
- `services/home_cache.py` - the whole `GET /home` answer per user, invalidated by session events. List queries use
  `models.list_load()` / `SUMMARY_COLS`; `GET /series` reads `CARD_COLS` (a new series-card field needs its column
  there). `GET /api/admin/badges` reads SQL counts only.
- `services/unchanged.py` - what an admin page counts over every comic (Admin -> Updates, the admin's notices), kept
  until anybody commits anything, at most a minute.
- `api/opds.py` - OPDS 1.2 + PSE (`/opds`, `/opds/key/{key}`) with per-device keys (stored hashed, shown once; a key
  may limit file types); `/odps*` redirects. `api/kosync.py` + `services/kosync.py` - KOReader sync server;
  `api/crosspoint.py` + `services/crosspoint.py` - the CrossPoint Sync API (progress per device, bookmarks,
  clippings, stats). A "home network only" short device password works only from private addresses
  (`services/client_ip.is_lan`), with the user's name (`opds.lan_key_user`); its row is never found as a key.
  Wrong passwords and wrong keys, in the address or a header, count per address (`client_ip.throttle`); a generated
  key is looked up before that, so a device with a right one is never refused for another's mistakes.
- `api/now_reading.py` - read-only "now reading" API for home displays (DB + stored covers only;
  [NOW_READING.md](NOW_READING.md)).
- `api/mcp.py` + `services/mcp_tools.py` - the MCP endpoint for AI clients (`POST /mcp`, off by default: setting
  `mcp_enabled`; [mcp.md](mcp.md)): Streamable HTTP, stateless JSON answers, the modern protocol (`2026-07-28`,
  per-request `_meta`, `server/discover`, header checks) and the legacy `initialize` handshake on the same endpoint.
  Keys are `ApiKey` rows of `scope` "mcp" (`allow_write` chosen when made, `/api/mcp-keys`), sent only as
  `Authorization: Bearer`; a reading-app key never works there and an MCP key never opens OPDS, KOSync or now reading
  (`opds.reading_app_key`). Read tools are database-only (`test_mcp.py` walks them with the no-disk patches of
  `test_v0_70_browse_no_disk`); write tools call the interface's own services inside `services/db_only.scope()` (no
  sidecar, no ComicInfo.xml job, no file move), log `MCP <tool> ... old=... new=...` to `app.audit` and bump
  `services/data_version.py` (the `X-Data-Version` header of every `/api/` answer; `frontend/src/dataVersion.ts`
  refreshes open pages). A new tool keeps these rules and gets a test that reads its result back through the
  interface's endpoint.
- `services/offline.py` + `frontend/src/offline.ts` - "Download to browser" (IndexedDB, 8 MB chunks, pages sliced from
  the stored ZIP; the progress queue is `frontend/src/progressQueue.ts`; the database itself, shared with downloaded
  audiobooks, `browserStore.ts`: the record last, pieces of cut-off downloads freed at the start);
  `frontend/public/sw.js` keeps the app shell (HTTPS only). With something downloaded the app waits four seconds for a server that does not answer (`frontend/src/patience.ts`).
- **The place in an item** has one rule for every reader and player: `frontend/src/placeKeeper.ts` (where to start, when a
  place is saved, another device that got further), `usePlace.ts` around it; `services/reading_places.py` on the server.
  A live save names the time stamp of the place it started from (`based_on`); when the stored place is newer the save is
  not taken and the reader asks. Clients that do not send the field (OPDS, KOSync, CrossPoint, the offline queue, which
  sends an age) save as before. A file that comes back with fewer pages moves the places past its end
  (`reading_places.fit_pages`).
- Reader preload: past 80 % the next item is prepared (`?preload=1`), one at a time, yielding the extraction gate.

## Frontend map

- `api.ts` (every call sends `X-Requested-With: RealLibrary`, or mutating requests get 403), `i18n.ts` +
  `locales/pl.ts`, `theme.ts` (theme, the user's palette, the instance default palette), `styles.css`
  (`[data-palette]` blocks hold colour tokens only; contrast checked by `scripts/test-palettes.mjs`).
- Pages: `pages/` (Home, library, series, comic, `Reader`, `BookReader` (epub.js, lazy), `ReadRoute` (picks the reader
  for `/read/:id`), Dump, Duplicates, Trash, Plans, Reading, Lists, Notes, Author, Universe, Audiobook, Video, Podcast,
  Article (`/article/:id`; `components/Articles.tsx` is the Articles library's list), `SaveArticle` (`/save-article`,
  the bookmarklet's window, outside the layout; `articleBookmarklet.ts` builds the bookmarklet and checks the popup's
  messages), `WatchLaterPage` (`/watch-later/:id`; `components/WatchLater.tsx` is the YouTube library's list,
  its styles in `watchStyles.ts`: a registry of list styles, the install default from `watch_later_style`, the user's
  choice remembered in localStorage; the bookmarklet's window sends a YouTube address there when a YouTube
  library exists and the user is an administrator, `watchLater.ts`),
  `SetupWizard`), the admin panel in `pages/AdminPage.tsx` (menu, routes, scroll-to-hash) with one lazy module per
  section in `pages/admin/` (a new section = a module whose default export is the route element).
- Admin navigation: `adminMenu.ts` (sections in groups, old addresses redirected, `TOOL_GROUPS` for one-off actions);
  Settings: `settingsRegistry.ts`, `settingsPresets.ts`, `settingsSummary.ts`, `components/SettingControls.tsx`
  (`useSettings`, `Toggle`, `NumberSetting`, `reg(key, section)`). What a tab may save over a newer state:
  `settingsSave.ts` (a change to one entry of a list is a function of the settings, made again on the current ones after
  a 409), `savedText.ts` (a field nobody typed in saves nothing), `formDraft.ts` (a form sends only its changed fields).
- Shared components: `Modal` (+ async `Confirm`), `Toast` (`useRun()` wraps API calls and shows errors), `Cards`,
  `BulkSelect` + `BulkEditDialog`, `ComicDialogs`, `CoverZoom`, `JobsDock`, `JobTiming`, `DescriptionPanel`,
  `TagGroups`, `OfflineButton`, `ComboInput`, `AuthorLinks`, `SeriesRef`, `ServiceAlerts`, `WebSources`, `FoldedList`,
  `RestoreNotice` (follows a restore the tab started, `restoreWatch.ts`: why it failed stays until it is closed, the page
  is loaded anew only after a success).
- `Corrections` (the review of stored values on the Tools page) with its logic in `corrections.ts`
  (`scripts/test-corrections.mjs`): how a value is written (creators, lists, formats), which rows are ticked.
- Actions that need an optional service (an AI provider, a ComicVine key, Whisper for subtitles) use
  `components/useCapability.ts` (`capabilities.ts`: hidden for users, switched off with a setup hint for admins while
  `/auth/status` `features` says the service is not set up; nothing hidden when it is or when the server does not say).
- The in-app tour: `components/Tour.tsx` (steps, texts) + `tour.ts` (which element, where the card goes;
  `scripts/test-tour.mjs`). Steps point at `data-tour="..."` attributes on the real elements; keep them when moving
  UI around. Started by the wizard's answer (`/auth/status` `tour_pending`), the "?" button and My account.
- The library page: `libraryViews.ts` (Series / Covers layouts, the format chips, saved-view parameters and names, the
  layout per library and the search sort remembered in localStorage) and `components/SavedViews.tsx`. Home's search
  results show the comic and manga hits apart (`components/SearchComicHits.tsx`): Series / Volumes and the same
  format chips (`view=` and `format=` in Home's address, the last layout remembered per user), and "Open in <library>"
  links to the library page with the same search (`openInLink`: the layout always named, the library's own sort of
  that layout, only the formats it offers). `GET /series` and `GET /comics` take `kind=comic,manga` (library kinds;
  the other sections ask for the other kinds), and `GET /comics?per_library=true` adds the matching items per library
  (`libraries`). A long press on
  a card starts the bulk selection (`longPress.ts` + `components/useLongPress.ts`, the `onLongPress` of `ComicCard` /
  `SeriesCard`: the click after it is swallowed, a finger moving more than 10 px cancels it).
- Pure logic lives in small modules (`seriesTable.ts`, `mergeSummary.ts`, `bookVersions.ts`, `videoCourse.ts`, ...)
  with a `scripts/test-<name>.mjs` next to them; follow that pattern for new logic.
- Reader: the per-comic reset effect must stay declared before the init effect (effects run in order). Book pages are
  printed through `util.pagesLabel` / `pagesHint` / `positionLabel`, never `t("{n} pages", page_count)` (an EPUB's
  count is chapters). Grid card size follows `--cover-scale`.
