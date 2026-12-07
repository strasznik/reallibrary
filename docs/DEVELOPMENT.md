# Developing RealLibrary

Self-hosted comic, manga, e-book, audiobook, video-course, magazine and podcast library (called RealComics until 0.03):
a FastAPI + SQLite backend, a React (Vite) single-page app, shipped as one Docker image. This document is for
contributors: the mission, the layout, the product rules every change must keep, how jobs and locks work, and the
gotchas learned the hard way. The user-facing documents are [`README.md`](../README.md), [`setup.md`](setup.md),
[`settings.md`](settings.md), [`SERVER.md`](SERVER.md) and [`NOW_READING.md`](NOW_READING.md).

A note on words: in the code and comments, "owner" means the person who runs the instance (the administrator), as
opposed to automatic work. Identifiers such as `by_owner`, `OWNER_AI_TYPES`, `acquire_for_owner` or the lock value
`"owner"` mean "decided or requested by a human", never a particular person.

## Mission

Give every item a proper home (good metadata, a great tablet reader, an honest picture of what the user has) without
ever taking anything away from the collection, and without waking hard drives for nothing. Every change is judged by
four questions, in this order:

1. Does it keep the user's files intact (no delete / rename / convert / overwrite without consent)?
2. Does it respect the disk-access budget?
3. Does the user stay in control (the app proposes, the user decides; long work is visible as a job)?
4. Is it comfortable on a tablet and a phone, in English and Polish?

## Repository layout

- `backend/app/` - the FastAPI app (details below). `backend/tests/` - pytest (`conftest.py` points the app at a
  temporary directory). `backend/requirements.in` / `requirements.txt` - pinned dependencies (compiled with uv).
- `frontend/src/` - React 19 + TanStack Query + react-router 7, plain CSS in `styles.css` (colour tokens for light and
  dark, palettes). `frontend/scripts/test-*.mjs` - small Node checks of pure frontend logic.
- `scripts/` - sample data generators (`make_sample_library.py`, `bookfiles.py`, `layoutpdf.py` (typeset text
  PDFs), `audiofiles.py`, `videofiles.py`, `scripts/fixtures/`), end-to-end checks (`smoke_api.py`, `ui_smoke.py`, `ui_*.py`) and timing
  scripts (`measure_*.py`, each with `--backend <dir>` to measure another version), `tag_cleanup_preview.py` (the
  "Tidy tags" dry run on a copy of a database).
- `dev/` - the DEV environment: a placeholder collection built from a manifest (see [`dev/README.md`](../dev/README.md)).
- `docs/` - user and developer documentation. `HISTORY.md` - the changelog (shipped in the image, see *Versioning*).
  `VERSION` - the single source of the version shown in the UI footer and the API.
- `Dockerfile`, `docker-compose.yml`, `.env.example` - the image and a sample deployment.

## Commands

```bash
# backend (Python 3.13)
cd backend
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements.txt pytest
.venv/bin/python -m pytest -q                                  # whole suite (long: run targeted files while iterating)
RC_DATA_DIR=/tmp/rc/data RC_LIBRARY_DIR=/tmp/rc/library .venv/bin/uvicorn app.main:app --port 8765 --reload
uv pip compile requirements.in --universal --python-version 3.13 -o requirements.txt   # after changing deps

# frontend (Node 22+)
cd frontend
npm install
npm run dev            # http://localhost:5173, proxies /api to :8765
npm run build          # type-check + production build
npm run i18n:check     # every t("...") string has a Polish entry
node scripts/test-<name>.mjs   # the logic checks; run the ones next to what you changed

# image
docker build -t reallibrary:local . && docker compose up -d
```

An empty `RC_DATA_DIR` starts the first-run setup wizard; nothing is created or scanned before its Finish.
`python ../scripts/make_sample_library.py /tmp/rc/library` makes a fake library (CBZ/CB7/PDF, TPBs with indicia
pages, manga, e-books, Dump items) to point a dev instance at.

## Testing

- Backend: `cd backend && .venv/bin/python -m pytest`. Add a test next to every fix or feature, and next to any parser
  or heuristic change. Fresh-install tests (the setup wizard) run in a child process because the shared test
  database counts as set up. Tests fake ample disk space (`conftest._plenty_of_disk`). The shared test database is
  an English install (no `install_language` stored); tests of the Polish folder names and book tags use the
  `polish_install` fixture.
- Frontend: `npm run build && npm run i18n:check` in `frontend/`, plus the `scripts/test-*.mjs` checks of the modules
  you touched (`test-css-structure.mjs` checks every block of `styles.css` closes before the next rule; one unclosed
  block once lost every later rule).
- End to end on the sample library: run the backend through `python -m app.serve` or uvicorn, finish the setup wizard
  (an administrator you pass as `RC_USER` / `RC_PASS`; Comics, Manga and the Dump under the sample library), then
  `scripts/smoke_api.py` (the whole API) and `scripts/ui_smoke.py` (every page in a headless browser at tablet and
  phone sizes; `RC_BROWSER=chrome` drives an installed Chrome). Look at the screenshots, not only the exit code.
  Never run them against a real library: they upload, edit, trash and restore files.
- Other Playwright checks: `ui_articles.py` (the bookmarklet on a page with a strict CSP served on another origin, the
  popup's Save, the Articles pages at 360 and 820 px, the MHTML copy opened from a file), `ui_duplicates.py`,
  `ui_plan_map.py`, `ui_watch_later.py` (the YouTube section's list in every style of the registry at 360/412/820 px, a video's
  page, the bookmarklet's window on a YouTube address; needs a YouTube library with a video, e.g. the DEV
  placeholders), `ui_book_versions.py`, `ui_cover_view.py` (the Covers layout, saved views, the search sort, Home's Series / Volumes
  with format chips and "Open in", the
  long press on a touch screen), `ui_phone_overflow.py` (no page
  scrolls sideways at 360/412 px in the Polish UI; `RC_FONT_SCALE=1.3` tries Android text scaling; long words need
  `overflow-wrap: anywhere` and `min-width: 0` in flex/grid children).
- The MCP endpoint with a real client: `MCP_KEY=<key> uv run scripts/mcp_conformance.py http://localhost:8765/mcp`
  connects with the official MCP Python SDK (a development dependency of the script only, never in
  `requirements.txt`) in the `auto`, the modern and the legacy (`initialize`) way, lists the tools and calls a few;
  `--write` also checks a write tool (a test instance only). `tests/test_mcp.py` covers the rest without the SDK.
- Browsing never touches the collection: `test_v0_70_browse_no_disk.py` patches `os.stat`/`scandir`/`open` and walks
  Home, library, series, tags, search, authors, books and covers. Keep it passing.

## Versioning and history

- Every user-visible change gets a line in `HISTORY.md` under **Unreleased** in the same commit, in `### Features` (new
  or changed behaviour) or `### Fixes` (something that did not work as it should). A version heading keeps both
  subsections (an empty one is left out). `services/history.py` parses the file for Admin → Updates → Version
  history, so keep the format: `## Unreleased`, `## 1.N (YYYY-MM-DD)`, `### Features`, `### Fixes`, `- ` bullets.
- Every `HISTORY.md` line gets its Polish twin in `HISTORY.pl.md` in the same change: the same headings (`## Unreleased`,
  `## 1.N (YYYY-MM-DD)`, `### Features`, `### Fixes`, left in English), the same bullets in the same order, translated
  with the words the UI uses (`frontend/src/locales/pl.ts`). The app pairs the files by version, section and position
  (`services/history.localized`); a section whose line counts differ falls back to English, marked "(in English)".
  `tests/test_whats_new.py` checks every version from 1.0 on (the 0.x history is English only), and that each twin keeps
  the `code` spans and numbers of its line. Both files ship in the image (`Dockerfile`, `.dockerignore`).
- "What's new" (`services/whats_new.py`): after an update each user sees, once, the Features and Fixes of the versions
  released since their `users.last_seen_version`, in their UI language; versions are ordered by their place in
  `HISTORY.md`, never compared as numbers. New accounts and fresh installs start at the running version.
- The version is "1." plus a counter that goes up by one per release (1.0 → 1.1 → ... → 1.9 → 1.10 → 1.11; never
  a bigger jump; the 0.x numbers were used before the first public release, 1.0). It is a label, never compared as a number. On a release: move the Unreleased entries under a
  new heading with the date (in `HISTORY.md` and `HISTORY.pl.md`), leave an empty Unreleased section in both, update
  `VERSION`, tag the image with the version.
- Every release: update yt-dlp (`backend/requirements.in` pin, recompile, run the tests) to its newest release first:
  YouTube changes often and an old yt-dlp stops finding subtitles and formats. Check by hand in the new image:
  `python -m yt_dlp --skip-download --list-subs <public video url>` and, for the YouTube section, `python -m yt_dlp -F <public
  video url>` (no "No supported JavaScript runtime" warning, 1080p formats listed). yt-dlp needs a JavaScript runtime
  for YouTube (deno, pinned in the `Dockerfile` with a SHA-256 per architecture): when yt-dlp's README asks for a newer
  deno (its `deno` extra names the minimum), update `DENO_VERSION` and both checksums too.

## Conventions

- **Language:** code, comments, docs, API messages and commit messages in English. The UI is English by default with
  a Polish switch: every user-visible string goes through `t("English text")` (`frontend/src/i18n.ts`, gettext
  style: the English text is the key) and gets an entry in `frontend/src/locales/pl.ts`; server messages shown in
  the UI need an entry there too. Counted phrases use `i18n.tn` / `plural.ts` (Polish has "few" and "many" forms).
- **DEV stays in step.** A change that adds or changes a folder, a mount, an `RC_*` variable, a port, a file format or
  a case the placeholders should cover updates `dev/docker-compose.yml`, `dev/make_dev_library.py`,
  `dev/manifest.example.json` (made-up names only) and `dev/README.md` in the same change.
- **Settings:** a new stored setting gets a row in [`settings.md`](settings.md) (`tests/test_v0_46_settings.py` checks
  every key is listed), a row in `frontend/src/settingsRegistry.ts` (section, label, hint, anchor), and, if another
  setting can make it ineffective, a summary line (`settingsSummary.ts`) and an `inactive` reason on its control.
- **Jobs:** a new job type needs an entry in `frontend/src/jobRefresh.ts` (which queries it refreshes; a backend test
  checks it), a lane, and the right membership in `AUTO_RESUME` / `FILE_CHANGING` / `BACKGROUND_*` (see *Jobs*).
- **Endpoints:** plain `def` (only the streaming uploads are `async def`; a test enforces it). Path ids are
  `api.common.PathId`, body ids `DbId`, id lists `IdList` (at most 20000), years `Year`; a validation error answers
  400. Endpoints open to non-admin users pass `user` to `api.comics._get`.
- **Lazy pages:** every `lazy(() => import(...))` wraps the import in `chunkReload.chunk(...)` (a chunk gone after an
  update reloads the tab instead of throwing).
- **Text fields with known values** use `components/ComboInput.tsx` + `GET /api/suggest/{publisher|series|universe|...}`.
- **Long lists in admin, tool and review panels are folded:** a list in such a panel is folded by default behind a
  summary with its count (`components/FoldedList.tsx`, logic in `foldedList.ts`); lists of up to `FOLD_AT` (10) rows
  stay open. Actions on the whole list (Select all, Apply all, Rename all, Move all) stay OUTSIDE the fold so they work
  without opening it; headings and counts stay outside too, and a capped preview's "...and n more" goes inside. The rows
  render only while the fold is open. A list that appears only after the user's click ("Show", "Show proposals", "Look in
  the trash folder") starts open (`defaultOpen`): that click was the opening; it can still be folded. Content views
  (library grids, series pages, Dump cards, search results, Home rows, the log viewer) are not folded: they are the
  page's content, not a list to review.

## Contributing data

The name-recognition lists live in `backend/app/data/`, one JSON file per list, each with an `_about` text that says
where the list is used. They are general knowledge any install can use: well-known shops, release groups, download
sites, scene words, tool markers, genres. To propose an addition:

1. Edit only the data file (keep its order and spelling rules: lower case for words, upper case for markers; a
   `source_tags.json` pattern is a Python regular expression with a `meaning`).
2. Say in the pull request where such names occur (an example file name made up for it, never a real one from your
   collection) and why the entry is not specific to one library. A publisher entry gives its `source` page (see
   *Publishers* below); the reviewer checks the facts on it.
3. Run `cd backend && .venv/bin/python -m pytest -q tests/test_data_lists.py tests/test_publisher_list.py tests/test_universe_tags.py`: the loader checks every file (valid
   JSON, an `_about`, no repeated entries, regular expressions that compile).

What only your own files need (a private tag, a folder marker of your own, a shop nobody else uses) goes into the
install's overlay in Admin → Settings → Advanced → Name recognition lists instead: it is added to the shipped list on
that install only. `source_tags.json` lists edition and content texts ("Deluxe Edition", "Fan Made") under `editions`:
the data file's rules never drop those from a file name; its `patterns` hold quality and format markers and the naming
conventions of families of groups ("... Scans", "Name-Empire"), never one group's or one person's handle.

`book_types_en.json` and `book_types_pl.json` are not name-recognition lists: they are the default of the
`book_types` setting (the list of Admin → Libraries → Book types) for each install language, the same types in the same
order. They have no overlay because the setting itself is each install's own list: once saved it is never replaced,
and books keep their type by name. A change there reaches only installs that never saved their list, so change both
files together and prefer adding a type to renaming one.

### Publishers

`publisher_aliases.json` is the shared publisher list (`services/publisher_list.py`); `non_publishers.json` the values
that name no publisher. One object per publisher:

```json
{"name": "Marvel", "aliases": ["Marvel Comics", "Marvel Worldwide"], "country": "US", "kinds": ["comics"],
 "source": "https://en.wikipedia.org/wiki/Marvel_Comics"}
{"name": "Vertigo", "aliases": ["DC Vertigo"], "parent": "DC", "country": "US", "kinds": ["comics"],
 "source": "https://en.wikipedia.org/wiki/Vertigo_Comics"}
```

- **The name** is the short brand name: no legal form, and no generic word ("Wydawnictwo", "Publishing", "Comics",
  "Books", "Press", "Entertainment", "Media", "Verlag", "Éditions") where the brand is commonly called without it
  ("Marvel", "DC", "Image", "Helion", "Znak", "Egmont"). The word stays where it belongs to the name as people say it,
  or where the short form alone would name something else ("Wydawnictwo Literackie", "Oni Press", "BOOM! Studios",
  "Yen Press", "MIT Press"). The long forms are `aliases`.
- **Imprints stay separate publishers.** An imprint has its own entry with `parent` (information only: the app never
  merges an imprint into its parent; Vertigo is not DC, Sensus is not Helion, Penguin is not Penguin Random House).
  National branches, former names, abbreviations, native-script names and romanisations of one brand ARE aliases
  ("Egmont Polska" → "Egmont", "講談社" / "Kodansha USA" → "Kodansha").
- **Verifiable facts only.** Every entry has a `source`: a public page (the publisher's own site or an encyclopedia)
  that confirms it exists and, for an imprint, who owns it now. Ownership that is unclear, shared or about to change
  stays out (`parent` left empty); a spelling not confirmed stays out. No counts and nothing chosen because one
  library holds it.
- `country` (ISO 3166-1 alpha-2), `kinds` (comics, manga, books, magazines, audiobooks, courses: a hint) and `adult`
  (true for a publisher or imprint known for adult content) are optional.
- Names are compared without case, diacritics, punctuation, a leading "The", "&" / "and" and a legal form at the end,
  so such variants need no alias. The loader refuses a spelling that belongs to two publishers (or is listed twice),
  a `parent` that is not a name of the list, a circle of parents, a missing `source` and unknown fields.

How the app uses it (`publishers.canonical`, for new items and proposals: scans, the Dump, ComicVine, ComicInfo.xml,
the ISBN catalogues, the AI):

1. The user's decisions first: a publisher the user locked on an item is never changed by the list; a merge the user
   made (Admin -> Publishers -> Merge), a spelling merge and a book publisher name picked in Admin -> Tools ->
   Publisher names win over the list, also for the list's other spellings of that publisher.
2. A value of `non_publishers.json` ("Unknown", "[s.n.]", "Independently published", "CreateSpace", a shop) means
   no publisher. Self-publishing and print-on-demand services count as none on purpose: as a publisher they would put
   unrelated books of many authors under one name.
3. A text naming two companies the list knows ("Marvel Comics / Dynamite Entertainment") becomes the first one: an
   item has one publisher (`Comic.publisher_name`, `OrganizeItem.publisher`, `Series.publisher_id`, the
   `{publisher}` folder), and the company named first leads the edition. A text whose parts are not all listed stays
   whole ("Smith & Sons").
4. A legal form at the end goes; a spelling of the list becomes its name. Generic words are never taken off a name the
   list does not know ("DC Books", "Image Books" and "Marvel Press" are other companies).
5. If the library already writes that publisher another way (another of its spellings, no row of the list's name
   yet), new items keep the library's spelling, so one publisher's comics never end up in two folders.
6. A library file that sits in a folder named with one of the publisher's spellings keeps its own name
   (`assign_series` passes the file's folders): a library pointed at an existing `<Publisher>/<Series>/` tree keeps
   the folder's spelling from the first scan, and a Dump volume filed with its series (which takes the series'
   publisher, `organizer.series_lead`) keeps it on accept, also when the list's name is another publisher row here.

Existing names are never rewritten on upgrade: Admin -> Tools -> Publisher names proposes the list's names (book
publishers under "Merges to approve", rule "the shared publisher list", applied and undone like the other merges;
comic publishers under "Comic publishers in the shared list", where a click queues the publisher merge, which may move
files). A fresh install uses the list from the first file, except for the publisher folders it finds (rule 6).

An install adds its own spellings in Admin -> Settings -> Advanced -> Name recognition lists -> "Publisher spellings",
one publisher per line: `Name to use: other spelling, other spelling`. A line wins over the shipped list for the
spellings it names: with a shipped name it adds spellings, with a new name it is a new publisher (also a way to keep an
imprint under its parent on that install). "Values that are no publisher" adds to `non_publishers.json`.

### Universes (tags)

`universe_tags.json` is the shared list of what tags name (`services/universe_tags.py`): one object per universe,
franchise or main character that works across media.

```json
{"name": "The Witcher", "pl": "Wiedźmin", "aliases": ["Saga o Wiedźminie", "Geralt of Rivia"]}
{"name": "Saga", "titles": ["Saga"]}
```

- **The name** is the one the franchise uses itself ("Spider-Man", "Power Rangers", "The Walking Dead"); `pl` is the
  name a Polish install writes, only where Polish editions use another name ("Wiedźmin", "Diuna", "Kaczor Donald").
  `book_universes.BUILT_IN` (the book "Universe" field) uses the same names: a test ties the two together.
- **`aliases`** are other spellings, translations, sub-series and main characters, found as whole words anywhere in a
  series name, a title or a tag ("Amazing Spider-Man" -> Spider-Man, "X-Force" -> X-Men). A longer name wins over a
  shorter one inside it, so a spin-off with its own entry stays apart ("She-Hulk", "Spider-Woman", "Iron Fist").
- **`titles`** are names that are also plain words ("Saga", "Invincible", "Blade", "Fundacja"): they count only as a
  whole series name, its part before a colon, or one name of a team-up ("Deadpool & Cable"). A test refuses a one-word
  alias that is a common word.
- A name whose words without a leading "The" are plain words ("The Crow", "The Mask", "The Boys") goes into
  `titles` too: the comparison drops the "The", so as a scan spelling it would match every "crow" or "boys".
- General public knowledge only: well-known universes, never a name chosen because one library holds it; no
  publishers (a publisher is its own field), no genres, creators or story arcs. Names are compared without case,
  diacritics and punctuation and with a leading "The" ignored, so such variants need no alias; the loader refuses a
  spelling that belongs to two universes or is listed twice.

There is no overlay setting: an install's own vocabulary is its own tags. A tag the user writes (not a slug, not all
lower case) is kept, suggested and accepted from ComicInfo.xml like a listed universe.

**At most `universe_tags.MAX_AUTO_TAGS` (3) automatic tags per item.** Automatic sources (the series name's
universes, `library.apply_default_tags`; ComicInfo.xml `<Tags>`, `library.set_tags`; a book series' universe,
`library.tag_series_universe`) add a tag only while the item carries fewer automatic tags than the limit; the user
adds any number by hand (editors, the tag page, an accepted suggestion), and those never count and are never removed. When more universes are candidates than there is room, `universe_tags.rank` decides, deterministically:
the universes of the item's own series (or a book series' universe) first, then those the title names, then the
ones more sources agree on, then the sources' order. A new item's series universes keep their places while
ComicInfo.xml is read before the item is filed (`library._add_universes`). "Tidy tags" keeps at most the limit of
automatic tags per item and trims the rest in the same order (`Plan.trims`), logged and undoable; the user's own are
not counted there either. Nothing else ever removes a tag for the limit.

**Every tag link records who added it** (`comic_tags.source`, `services/tag_links.py`): `manual` (the column default,
so a path that does not say counts as the user's and is never trimmed) or `auto`. Manual: the item editor (every tag
of a saved list, also one the app added before: `set_tags(manual=True)`), the bulk editor, a tag page's "Add comics",
an accepted suggestion (`tag_merge.add_tag`, default source manual), a name the user ticked to keep in "Tidy tags", a
sidecar's tags it does not list as automatic. Automatic: `apply_default_tags`, the ComicInfo.xml mapping in `set_tags`
(also a tag that comes in as a merged name's target), `tag_series_universe`, the additions of "Tidy tags". The ORM
inserts links without the column, so a path that knows the source stamps it after a flush (`tag_links.mark`); a manual
path upgrades an automatic link it touches, an automatic path never downgrades a manual one. A merge
(`tag_merge.merge`) gives the kept tag `manual` when any merged tag link was manual, else `auto`; `TagMergeEntry.source`
and `TagCleanupChange.source` keep each removed link's source so the undos put it back as it was. The sidecar lists the
item's automatic tags in `auto_tags` (written whenever the item has tags, also empty; `tags` keeps its old shape for
older versions; ComicInfo.xml is read first, so a tag the record calls the user's is upgraded to `manual` even when
the file's `<Tags>` brought it as automatic); a sidecar without the key is one of an older version and is read with
`tag_links.legacy_manual` (new links only).

Links made before the column are sorted once by the migration (`tag_links.guess`, when the column is added). A tag
link counts as the user's when (1) the item has a tag lock (`tags`, `default_tags`: the editor, the bulk editor's
removal, a tag page's "Remove"), (2) the user accepted that tag's suggestion for the item (the tag page's "Add comics"
records one too), (3) a merge the user made put it on the item (`TagMergeEntry` of a merge not undone, not one of the
app's own `RealLibrary...` merges, not a "Tidy tags" merge unless the user ticked that name to keep), or (4) the name
is the user's own spelling (`tag_links.own_name`: written with capitals, not a slug, not a junk marker, not exactly a
shared-list universe as automatic sources write it) and the item is not in a Books library. Everything else is
automatic: universes in the list's own spelling, slugs, lower-case names. Known gaps: a tag added with the bulk editor
before the column leaves no trace and counts as automatic unless rule 1 or 4 applies; a capitalised name an older
version took from ComicInfo.xml counts as the user's.

**Automatic tags are decided once per item** (`Comic.tags_defaulted`): `library.assign_series` adds the default tags
of a new file when it is filed (a Dump item gets them for its name in the Dump and again on accept, then it is marked);
rescans, ComicVine matches, edits, restores and the end of a scan add nothing to an item already marked. Items of a
version before the column are marked by the migration (except Dump items), so an upgrade changes no existing tags and
an undone "Tidy tags" run is not redone by a scan.

**A book's themes are genres.** The AI's themes and the catalogues' subjects (`book_types.add_ai_tags`,
`isbn_lookup.subject_tags`) are tags of kind `genre`, edited in the item editor (lock `genres`: no automatic source
adds or replaces genres then). A book counts as having its themes when it has a genre or (an older book, not tidied
yet) a tag naming no universe (`book_types.has_themes`), so it is not asked again.

## Product rules

These are the rules the app is built around. A change that breaks one needs a very good reason.

- **In-place libraries change nothing.** A library in the `in_place` mode (`Library.mode`, chosen in the wizard and per
  library in Admin → Libraries) is only read: nothing is created, renamed, moved, rewritten or deleted under its folder,
  whatever the settings say. One path-based chokepoint enforces it: `services/write_guard.py` (`writes_allowed`,
  `guard_write` / `guard_tree`, `refuse_in_place`; `WriteBlocked` is a `PermissionError`, logged once per cause, never
  a crash) is asked by `safe_move`, `atomic.write_bytes`, `sidecar.write`, `comicinfo_writer`, `folders`,
  `disk_cleanup`, the trash, `upload_guard`, the audiobook/video/podcast folder moves, the cover, subtitle and podcast
  writers, the reader-cache disks, startup and the setup/admin folder checks. A new writer under the collection asks
  it too. The API sends `capabilities` per library and item (`services/library_caps.py`) so the interface hides or
  explains the actions such a library does not have. "Remove" there hides the item (`TrashItem.hidden`: restore only,
  never deleted for good or emptied; `trash._hide`, `services/hidden_media.py`); notes, subtitles, found audiobook
  covers, variant covers and extracted podcast audio live in the data folder (`own/<kind>-<id>/`,
  `extras/<kind>-<id>/`). Metadata there follows tags and file names before folder hints (no publisher from a folder;
  audiobooks tags first), and folders named like the app's own ("My notes", "Variant covers") are the user's content.
  `tests/test_in_place.py` proves it on a read-only and on a writable tree (the listing with nanosecond mtimes must
  not change): keep it passing and extend it with every new writer.
- **Minimally destructive.** The app keeps what the user has and only adds to it (sidecars, cache, metadata; in-place
  libraries get nothing added). It never
  deletes files, rewrites archives or renames files for good on its own: files are deleted only on an explicit request
  ("Delete now", "Empty trash", duplicates the user resolves); the trash keeps files until then (`trash_retention_days`
  default 0 = never); a rename made by the app is remembered (`library.note_rename` → `Comic.original_name`, also in
  the sidecar) and undone by "Restore original name"; the first ComicInfo.xml rewrite keeps a foreign ComicInfo.xml
  inside the archive as `ComicInfo.original.xml` (and the file's SHA-256 before the write stays in `comic_hashes`).
  Before adding a delete, rename, rewrite or overwrite, ask whether it can be kept, moved to the trash, made opt-in or
  made reversible instead.
- **Deleting = trash first.** Every removal goes through `services/trash.move_to_trash` (a `TrashItem`, the comic
  hidden with `Comic.trashed`; row, id and progress kept so a restore brings it back under the same links; trashed rows
  are also `missing`). Files and rows are deleted for good only by `trash.delete_item`. Never touch untracked files in
  the trash folder, and never delete files anywhere else.
- **Moving a user's file** goes only through `services/safe_move.py`: `move_file` claims the name with the move
  (renameat2 `RENAME_NOREPLACE`, else link + unlink, else an `O_EXCL` placeholder; across disks: copy to a hidden temp,
  fsync, claim, then unlink the source), " (n)" on a taken name; `move_back` only with a matching `Stamp`;
  `commit_or_move_back` for "move, then commit". Never `shutil.move` / `os.rename` a library file.
- **The Dump flow:** files in the Dump (the inbox) are never moved automatically. The app proposes, the user edits and
  accepts, and only then `organizer.apply_item` moves the file (with its sidecar). Shared edits, a series lead and a
  shared publisher travel only inside the file's Dump *frame* (`organizer.frame_siblings` = the `dump_group_keys`
  partition: library + series key + language + run).
- **Back to the Dump** (`services/back_to_dump.py`, job `back_to_dump`): the one way a library item re-enters the
  Dump, on the user's click only. The file(s) move flat into the Dump hint folder of the library's kind (a book or a
  magazine issue of several files: a title folder of its own, so its files are one Dump frame again), never the old
  `Publisher/Series (Year)` folders (the Dump reads folders as hints). The row keeps its id (progress, highlights,
  notes, locks); the series and book links and the old `OrganizeItem` are dropped (a new proposal is made from the
  comic's own values by `dump_analyze`); `book_files.LOCK` is dropped from a group's files (it would read as "a book
  of its own" in the Dump). Refused for in-place libraries, missing files (any file of the book), trashed items, a
  library being moved and an item a queued or running file job names (`refusal`). Since this exists, a library
  comic can become a Dump comic: a job that reads a library comic and writes later must not assume it stays one.
- **Proposals, not automation.** Descriptions from ComicVine or AI, single fields from ComicVine and AI metadata are
  shown for approval and saved only by the user. Bulk fills (`fill_creators`, `fill_descriptions`) write pending rows to
  the `proposals` table; Admin → Updates lists them and only "Apply" writes them. AI endpoints only return suggestions;
  the UI applies ticked fields. One deliberate exception, the maintainer's decision of 1.7: an AI client connected through MCP
  (below, "AI never applies anything by itself") applies its changes directly.
- **Files first, ComicVine second.** Metadata priority, low to high: folders → file name → ComicInfo.xml → sidecar →
  ComicVine → manual edits. Fields edited by hand are locked (`locked_fields_json`) and never overwritten. Automatic
  "ComicVine first" matches replace file-derived series, number, title, dates, publisher and summary only with the
  `cv_overwrite` consent (default off: fill blanks only, `apply_cv(..., overwrite=False)`); a match the user picks by
  hand applies in full. Covers come from the file, never from ComicVine. Years: a year a new file's name states in
  brackets (also before 1930: "(1913)", "(1857-01-03)") wins over the dates inside a PDF or an EPUB (creation,
  modification, edition date; an EPUB's original-publication date beats its edition date); ComicInfo.xml's `<Year>`
  still wins over the name. Files already in a library keep how they were read (`new_forms`).
- **A comic's description is its own.** `Comic.summary` comes from the comic's own source only (file, its ComicVine
  issue, the user, an approved proposal); never copy the series text (`Series.description`) into it, or every volume of
  a run gets the same text. Only an explicit user action may propose the series text.
- **Every comic in a managed library gets a sidecar** `<file name>.comicvine.json` (setting `write_sidecars`; never in
  an in-place library, where the database is the only store and its backups cover it), rewritten only when its
  content changes; a lost database is rebuilt from the sidecars without API calls.
- **ComicInfo.xml inside archives is opt-in** (`write_comicinfo`, or the Dump "write metadata" checkbox). Never rewrite
  archives during scans. RAR cannot be written: CBR/CB7 are skipped unless `comicinfo_convert` or the Dump checkbox
  asks for a conversion. **Conversions are verified:** `verify_conversion` (checksums, same pages, order and sizes, every
  image decodes) must pass before the original goes to the trash.
- **Disk access is the budget (HDD friendly).** Scans only `stat`; contents are read only for new or changed files; no
  periodic full scans (watcher + manual "Scan for changes"; the one exception: an in-place library whose file system
  gives no change events, or whose admin chose it, gets a stat-only check every `in_place_check_hours` and once at
  night, `services/change_detect.py`); reading is served from the SSD cache; full hashes only for
  duplicate candidates; one extraction at a time (`pages._EXTRACT_GATE`); solid archives decompressed once
  (`read_many`); no DB write when nothing changed; no stat of the library per request (`api.common.dir_exists`, 15 min).
  Call `iostats.record(kind)` wherever the library disk is touched (never for the SSD cache).
- **New data needs an update task.** When a version starts using data that items imported earlier do not have, add a
  task to `services/upgrades.py` (why, how many items, the job that fills it, each item tried once) instead of
  silently re-scanning or re-matching. Admins see it in Admin → Updates; nothing runs until they press "Fill in".
- **Never leave the user guessing:** anything slow runs as a job (jobs dock, progress, ETA) or shows a progress
  indicator. Long work must not block a request without feedback.
- **Tags are universes.** A tag (`Tag.kind == "tag"`) names the universe, the franchise or the main character an item
  belongs to, for every kind of item: few and general. Automatic sources add only the universes of the shared list
  (`services/universe_tags.py`) and the tags the user already writes; characters, teams, places, story arcs, concepts
  and genres from ComicVine and ComicInfo.xml are details (tags of those kinds), never shown as tags. The user's own
  edits are never filtered, and "Tidy tags" (`services/universe_cleanup.py`) changes existing tags only when the user
  starts it, keeps what the user wrote or decided, and can be undone. Automatic tags come only to new items and at most
  three of them (*Universes (tags)* above); the Tags page renames and deletes tags (kind "tag") only, never a detail of
  the same name, and its ignored list keeps only tags away.
- **One file = one language** (`Comic.language`). A series may hold the same volume in several languages: series runs,
  Dump replacements, duplicates and "Next" ignore a copy in another known language.
- **Books:** one book can be several formats plus attachments, grouped as ONE book (`services/book_files.py`); up to 3
  quality versions per format (`services/book_versions.py`). Duplicate detection must never trash an alternate format,
  a version or an attachment.
- **AI never applies anything by itself** (except where the user's own click asks for it, such as "AI Assist" on a
  Dump frame, which then shows an Undo). Keys never leave the server (`has_key`/`key_hint`). One deliberate exception,
  the maintainer's decision of 1.7, taken knowingly (an AI can be wrong, and text in the library's items and articles
  can carry instructions meant for it): **AI clients through MCP** (`api/mcp.py`, [mcp.md](mcp.md)). An AI app the
  user runs and talks to (Claude Code, Codex CLI, LM Studio) may change the library directly with a key the user made
  with "allow changes". Limits that keep it narrow: off by default (`mcp_enabled`, with a warning at the switch and at
  "allow changes"); read-only keys unless the user ticks it; database state only, the same a user can change in the
  interface and through the same services (an item's descriptive metadata and tags for administrators; reading state,
  the queue, favourites and shelves for each user); never a file moved, renamed, deleted or rewritten, never a Dump
  accept, the trash, settings, users, keys or jobs; fields locked by hand are left alone and the AI's edits add
  no lock; every change is logged with its old value (Admin → Diagnostics → Logs, "AI changes") so it can be put back.
  The library data the client reads goes to whatever AI service that client uses (README privacy table). Do not widen
  it (file actions, Dump accepts, settings, automatic runs without a client asking) without the same kind of decision.
- **Offline reading** works over plain HTTP (IndexedDB); progress made offline carries `at` and the server keeps the
  newer state. Anything the reader needs offline comes from the stored record.
- **File names are kept** when filing Dump → library (setting `rename_files`, default off); only the folder comes from
  the template.
- **Search links** are plain user-configured links. Built-in defaults stay limited to metadata sites (ComicVine,
  AniList). Do not hardcode other third-party sites, and do not add scraping or download integrations (saved
  articles are the one exception, see below).
- **No telemetry.** External calls exist only for features the user switched on, with the user's own keys. One
  deliberate exception, the maintainer's decision of 1.3: the new-version notice (`services/update_check.py`) asks
  GitHub's public releases API for the app's latest release once a day, on by default (setting `update_check`). It
  sends nothing about the install (a fixed User-Agent, no version, no id), runs only from the scheduler (never on a
  request, never during setup), stores the answer for the pages, and an error (offline, a rate limit) is logged at INFO
  and retried the next day, never an alert. Versions compare by the counter after "1." as a whole number.
- **Saved articles: the one content fetch.** The maintainer's decision of the Articles section: when a user saves a
  web page (the address field on the Articles page, the bookmarklet's Save in its popup), the server fetches that one
  page and its pictures through `services/net_fetch.py` (http/https only; every address resolved and refused unless it
  is public; the connection made to the checked address, checked again on every redirect and for every picture; caps
  on size, time, redirects and pictures). It never follows the page's links, never fetches it again later, runs only
  on that user action, and the setting `article_fetch` (on by default, asked by the setup wizard) switches every such
  request off. Files dropped into the Articles inbox are imported without any request (their remote pictures stay
  links until the user presses "Store the pictures"). Do not widen this into crawling, feeds, periodic re-fetches or
  downloads of other content.
- **The YouTube section: the one content download (EXPERIMENTAL).** (Kind `watch_later`; called Watch later in 1.4:
  the code, the setting keys and the API paths keep that name.) The maintainer's decision: an optional section that
  downloads YouTube videos with yt-dlp, a deliberate departure from "no content downloads" taken knowingly (YouTube's
  terms do not allow downloads by such tools; the README warns that the user is responsible). Limits that keep it
  narrow: off by default (no library unless the setup wizard's experimental question is answered yes or an
  administrator adds one; `watch_later_download` switches it off); administrators only start downloads; one video per
  user action (the address field, the bookmarklet's Save, Retry), youtube.com / youtu.be addresses only
  (`watch_later.parse_url`: hosts checked on the parsed address; a playlist address without a video, channels,
  music.youtube.com and other sites are refused; `v=` + `list=` saves the video alone and says so); never a playlist,
  a channel, a feed, a periodic check or a download again unasked; a size cap and the free space checked first. Do not
  widen it without the same kind of decision.
- **Anthropic:** API keys only; consumer subscriptions must not be used (Anthropic's terms).
- **Footer** on every page: "Designed and built by **real**" (links to the repository) + the version from `VERSION`.

### Series runs

**A series is a run.** One name can be several series ("Example Hero (1997)", "Example Hero (2026)": keys `name` and
`name@year`), and a series holds the issues published under one title from one start year together with every
collected edition that reprints them, whatever the edition's line is called: a TPB, an omnibus, a second edition, a
fan-made collection, "Example Hero by Ann Writer", a Masterworks volume. A creator line that spans two runs is split
by run. Lines that follow a character's whole history, not one run ("Epic Collection", also "Modern Era Epic
Collection"), are titles of their own and stay one series. Manga, books, magazines, specials and annuals have no
runs of this kind (annuals: one series per year, below).

How a comic gets its run (comic libraries only):

- **The run matcher** (`services/series_match.py`, plain records in, no database, no file, no network) answers
  `join`, `new` or `abstain` with reasons and ranked candidates. A wrong join costs the user more than a question,
  so it decides on evidence only: the run year a collected list names and a shared ComicVine volume decide alone; a
  run that began after the edition, or whose issue could not be out by the edition's year, is impossible; the rest is
  weighed (the run's issue count, the creators of the files already in the run, how soon the edition followed its
  issues, the volumes of its own line already there). The best run needs enough points and a clear lead
  (`ENOUGH`, `LEAD`; one point more for a run the library holds no file of, `UNSEEN`). A single issue joins the run
  that could have reached its number in its year. The runs of a title are the library's series and the cached
  ComicVine volumes of that name (`run_match.catalogue`: a database read of `cv_cache`, never a request) without
  the entries that are no runs (one to three issues, another publisher).
- **A series' run** has an explicit start year, `Series.run_start`, with its source in `Series.run_source`: `list` (a
  collected list names it), `comicvine`, `owner` (the user chose it) or `cover` (read off a first cover date: the run
  may have begun the year before). It is separate from `Series.year`, which is what the series shows: nothing
  automatic changes a shown or locked year. For a series without a stored run, `run_match.series_run` derives it
  on the fly (its ComicVine volume, the user's start year, what its editions' lists name, what its issues fit).
- **The Dump** (`services/run_match.py`): every proposal carries the matcher's answer (`OrganizeItem.match_json`,
  asked at `organizer.propose`, after an edit, and again at the accept).
  - *Decided* (a join or a new run with `strong` / `medium` evidence): the card shows the run with its reasons, also
    for collected editions; `organizer.accept_target` returns that series (`("series", id)`) or the new run
    (`("year", start)`), and the destination folder is the run's.
  - *Uncertain* (`abstain`): no automatic proposal. The card lists the candidates in the matcher's order; the user
    picks one (`run_choice`: `s:<series id>` / `y:<start year>`) or types a start year. `POST /dump/apply` leaves
    such files out (`{"uncertain": n}`) and `apply_item` refuses them (`run_match.CHOOSE`). A collected list that has
    not been read yet is a reason to ask when several runs are candidates.
  - *Nothing to say* (one known run and nothing against it, the first files of a title, or a question with one
    answer, `run_match._nothing_to_choose`): the older rules below file it.
  - *The accept check* (`series_match.check`, `run_match.before_accept`): the answer is asked again against the
    library as it is now; a run the file cannot belong to raises `RunMismatch` unless the user confirmed "accept
    anyway" (`allow_runs`); what merely speaks against the run is a warning on the card. A decided run that changed
    since the proposal is refused once (`run_match.CHANGED`).
- **Membership is durable.** An edition filed into a run whose name is not its own takes the run's name as
  `Comic.series_name` and keeps its own as `Comic.edition_line` (shown on its card and page). A later scan, match
  or sidecar that reads the line name again does not take it out: `library._assign_series` keeps a comic with an
  `edition_line` in its run's series and restores the run's name (`run_match.stays_in_run`). Only the user's
  actions move it. The line is written to the sidecar (only when set) and read back by a scan; "Back to the Dump"
  gives the comic its line's name again.
- **The run picker**: `GET /api/suggest/series` returns one row per series (id, name, years, issues and editions),
  so two runs of one name are two options; the editors send the picked `series_id` and the Dump card stores it as
  the proposal's `run_choice` (`frontend/src/seriesRuns.ts`, `ComboInput`).
- **The series consistency report** (`services/series_report.py`, Admin -> Tools -> "Series and their runs", job
  `series_report`): on request and from the database only, it takes the files whose run is certain as a clean
  reference, asks the matcher about the rest and lists where the library differs as groups with one target each:
  MERGE, MOVE, NEW SERIES, BACK TO DUMP, CHECK SERIES RUN. Nothing is applied by itself; an accepted group changes
  the database only (folders follow at the next "Tidy up folders"), is logged (`SeriesFix`) and can be undone;
  Back to the Dump uses the `back_to_dump` job. What a user decided is only listed: merged or pinned series, a start
  year typed in the Dump or set on a series, a run picked among the candidates on a Dump card, a series name set in
  the editor, an applied run check. A series name
  typed on a Dump card is *not* a run decision (it says what the edition is called): such files are part of the
  proposals and the typed name stays as their line name.
- The benchmark `scripts/series_bench` (synthetic libraries with a known answer) scores the app's own Dump path and
  the matcher; run it after any change to the matcher's rules.

#### Runs a year apart, and creative runs

- **A year's difference is never the same run by itself.** Sources name one run under two years (an indicia year
  against ComicVine's start year, a first cover date), and publishers relaunch a title in consecutive years, so the
  year alone cannot tell them apart. When a file names a year and only a run a year off is known
  (`series_match._near_runs`), the matcher joins it only when the file itself fits that run (`_fits`: its creators,
  its dates, its line; an issue: the run's own held issues), else it asks (`NEAR_RUN`). The series report gives such
  a target, and a new series a year from another run of the title, the confidence "check first" (`NEAR`,
  `NEAR_NEW`), never "certain".
- **A creative run** (`services/creative_runs.py`) is one writer's run that the publisher numbered as several
  volumes ("Example Hero" 2011 #1-36, then 2014 #1-18). Once *confirmed* it is ONE series, marked by
  `Series.creative_json` (`{"volumes": [2011, 2014], "writer", "source", "evidence"}`), named "<Title> by
  <Writer>" and pinned as the user's. Confirmed means: ComicVine (both volumes' single issues are matched and their
  credits name the same main writer, read from the database, no request), the AI (a "yes" with high confidence to
  one question per pair, asked only when the user starts the report with "Ask the AI about creative runs";
  remembered per pair in the setting `_creative_runs`; a "no" takes the pair out), or the user accepting a "check
  first" group. Nothing is joined without one of them.
- **Candidates** (`series_report._creative`): two series of a title whose single issues share their main writer,
  where the second begins right after the first one's last issue and starts its numbers again (numbers that simply
  go on are one volume filed twice, not a creative run); or one edition line of a creator whose collected lists name
  two volumes with restarting numbers; the volumes start at most six years apart (`LINE_GAP`). A volume's series
  the user decided is part of the group, which then says so, is accepted only on its own (`by_hand`,
  `series_report.BY_HAND`) and is the user's new decision; the undo gives the series back with its locks. While a
  creative group is pending, plain groups do not offer its files (`shadow`, `series_report._effective`); a skipped
  group gives them back. The volumes of one creator line that would go to different series make those groups a
  "check first" (`LINE_SPLIT`).
- **Inside a creative series** the volume's start year is the issue's own `Comic.volume`, locked against scans
  when the group is accepted or the Dump files an issue there (`run_match.after_accept`). A locked volume year is
  the issue's numbering (`api.common.run_of`): the reading order, "next", the missing-number lists
  (`services/missing.py`), quality versions (`quality.version_key`) and duplicates keep "2011 #1" and "2014 #1"
  apart; the coverage is made per volume (`coverage.creative_coverage`, numbers "2011 #1"); cards show the
  volume year with the number (`run_volume` in the comic summary). The matcher sees a creative series as one view
  per volume with the same series id (`run_match.build_views`), so a Dump issue of the 2014 volume is matched to
  that numbering and filed into the series.

#### The older rules

They still file a comic whenever the matcher has nothing to say, and they are all there is for manga and books
(`library._pick_run`): by ComicVine volume, by a year in "Series volume", else the latest run begun by its year. The
year shown is the run's first volume / ComicVine start year.

- Books (format `book` in a Books library) never split into runs: the volumes of one cycle are one series whatever the
  years of their e-book editions, and the series starts with the earliest (`library._pick_run`, `organizer._dump_runs`).
- Only single issues split into runs: TPBs/omnibuses of one name stay one series (their ComicInfo `<Volume>` years
  differ per book), except when the series already holds that volume number from another year with another title
  (`library._other_book`): then `library.volume_runs` starts another run; a later volume joins the run whose nearest
  lower volume precedes it; a new run that shares no number with a library run and fits its order joins it
  (`_fits_run`, `ORDER_SLACK` = 3 years). Numbers repeat only within one class (`library.volume_class`: TPB, omnibus,
  story arc, manga volume).
- A lower volume dated much later than a higher one (`library.out_of_order`) splits nothing: it is a reason for the AI
  run check (below). "The rule only flags, the AI or the user decides."
- Single issues that know only their year never cross a start year (`library.issue_fits`, `EARLY_SLACK` = 1 year). A
  single issue whose run start is known joins a collected-editions-only series whose year fits
  (`library._collected_of_run`).
- Among several possible runs, one sharing a writer wins; a different writer alone never splits.
- Collected editions belong with their run (1.3, replacing 0.66's "a run of collected editions only starts with its
  first edition"): a TPB, omnibus or story arc joins the series of the run it reprints, together with that run's
  single issues and other editions. Among several runs of a name, `library._reprinted_run` decides by the evidence
  the edition carries (before the volume-order, writer and issues-only rules; only its own ComicVine volume's run
  comes first), in this order: the years of its collected ranges, the issue numbers it collects that a run
  holds (the most), its ComicInfo `<Volume>` start year; without evidence (the collected list is often read later),
  the latest run begun by the edition's own year (`_begun_by`), never simply the run that started first. A run the AI
  finds keeps the AI's start year whatever its formats (`run_info.start_and_info`), and `organizer.own_series` files
  it into the series of single issues of that start year when the edition's own evidence names that run
  (`_reprinted_run`; the AI's year alone is no evidence: then a series of its own; the run rule's repeated volume
  numbers still keep runs apart, `own_excluded`; the issues' series keeps its own year lock). A Dump file goes to the folder of the series
  it joins: `build_destination` fills the template with that series' name and publisher, as "Tidy up folders" does
  (`organizer._joined_series`, the same target the accept uses). Existing series made by the old rule are proposed,
  never moved: Admin -> Tools -> "Series to put right" (`services/series_fixes.py`).
- The years a series ran (`services/series_years.py`): its start year, then the year of the latest item held, or
  "ongoing" when that item is from this year or last year; database only (ComicVine's volume data holds no end
  year), comic and manga libraries only. Locked start years are shown as they are.
- Annuals (1.3): every year of an annual series ("annual" as a whole word of the series name, `library.is_annual`) is a
  run of its own, decided before the ComicVine volume (one ComicVine volume often lists every year): `annual_year`
  (the file's year, or a number that is a year, "Annual 1995") picks the run of that start year or starts
  `key@year`; the volume's start year never replaces an annual series' year (neither when the series is filed nor
  after a match, `apply_cv`); an annual in a year series of its name stays there on every automatic path
  (`library._stays`: several year series share one ComicVine volume, and a match's cover date may differ from the
  file's year), only the user's actions move it; `run_start_year` gives the annual's year,
  so a Dump frame of annuals splits by year (`organizer._dump_runs`). Quality versions (`quality.mark_versions`) split
  one number of single issues by years more than `EARLY_SLACK` apart (`quality.by_years`, the Dump's proposal year),
  like the duplicates' "same issue"; collected editions compare their printings whatever the year.
- Automatic paths (rescan, ComicVine/AI match, trash restore, variants) keep a comic in its current run
  (`library._stays`); only its ComicVine volume moves it. "Split by runs" shows and moves the rest on the user's yes.
- A trash restore puts the comic back into the series it left (`TrashItem.snapshot_json["series_id"]`), reviving a
  series the trash emptied with its old id when free (`trash.revive_series`).
- The Dump "Start year" (`OrganizeItem.run_year`) is the frame's run label and the accept target: that run, else a new
  `key@year` series with a year lock.

### Who decided a series

`services/series_rules.py` is the ONE place that reads and writes `Series.name_locked` / `name_locked_by` /
`year_locked` / `year_locked_by`. Order of strength: user > merge > rule > automatic. A lock is raised only by an equal
or stronger decider (`lock_name`, `lock_year`) and removed only by who set it (`unlock_name`).

| Action | Name | Start year | Moves comics out of a series |
|---|---|---|---|
| Automatic (rescan, ComicVine/AI match, restore, variants) | never a pinned one | only `year_free` | never with any lock (`holds`), a special, or a comic whose `series_name` the user locked (`comic_held`); else only its ComicVine volume (`library._stays`) |
| Dump accept (frame target) | - | `own_year`: rule lock; the user's start year: user lock | files a new comic only; an issue frame never lands in a rule TPB run |
| Split by runs (the user opens it) | - | moved runs: user lock | `splittable(by_owner=True)`: nobody above a merge |
| Join runs | merge pin, like a merge | target keeps its lock | only `joinable` (nobody above the rule) |
| Merge series | merge pin (a user pin stays) | target keeps its year | any |
| Undo merge / join | the last active merge or join unpins (only a merge pin) | source back with its locks | the merge's comics |
| User: "Set start year to ..." / series editor `year` | - | user lock | - |
| User: rename series / edit a comic's series name | user pin / leaves any series | - | any |

A merge or a join stays until the user undoes it: no automatic path splits, relabels, re-years, re-keys or moves
comics out of a merged series, and the split/join hints do not show on it. Start years are never changed by
themselves: `GET /series/{id}` sends a `year_hint` and the page offers "Set start year to YYYY". Series keys never
change (except one migration for the "Dr." alias).

### Library kinds

comic, manga (right to left; collected books are the `manga` format), artbook (no ComicVine, no collected-issue OCR,
PDF info used), book (`services/books.py`: EPUB/PDF/MOBI/AZW/FB2/DJVU/documents, metadata and cover from the file, no
ComicVine, no default tags), audiobook, video and podcast (rows of their own, never `comics` rows), magazine (`comics`
rows named title + issue + cover date, no runs, no ComicVine). Article (rows of their own, `services/articles.py`: saved web pages, one folder per article; an OPTIONAL kind the
setup wizard asks about with a question of its own; always managed, one per install, with an inbox folder `Inbox` /
`Do zapisania` instead of a Dump folder). YouTube (kind `watch_later`, rows of their own, `services/watch_later.py`:
EXPERIMENTAL downloaded YouTube videos, one folder per video; optional, asked by the setup wizard's experimental
question, always managed, one per install, no inbox). Podcast is an OPTIONAL kind: not in
`setup.DEFAULT_LIBRARIES` (the wizard offers it unticked, `setup.OPTIONAL_LIBRARIES`), and its Dump folder
(`library.OPTIONAL_DUMP_HINTS`: `Dump/Podcasts`) is made only while a podcast library exists or is being created. `scanner.library_exts()` decides which file types a library
holds (the Dump takes all); `content_kind()` reads the Dump hint folders (Comics/Manga/Artbooks/Books/Magazines/
Audiobooks/Videos). It reads paths only; a PDF it leaves as "comic" (Dump root or a series folder, not its extras,
no artbook words) gets `text_pdf.verdict`: first the stored catalogue records of its ISBN (`isbn_cache`, filled only by
the user's ISBN lookup; comic/graphic novel/manga subjects say comic or manga, other subjects say book, an ISBN alone
says nothing), else its text layer, sampled when the scanner opens it (a few pages spread over the file, median
characters and image objects in `comics.pdf_page_chars` / `pdf_page_images`: a real text layer without a
magazine-like layout or an issue name is a book). A book verdict is read as a book and proposed for Books, with the
reason on the Dump card; scanned PDFs stay comics, library files are never sampled, and the user's library or format
choice on the card wins (`text_pdf.follow_format`; a heuristic, so no "confirm the book" question, unlike
`organizer.evident_book`). The ISBN lookup re-proposes a Dump file whenever it found a record.

**One evidence model for the Dump's kind (1.4, `services/kind_evidence.py`).** Every source votes on what a Dump file
is (`Vote(source, kind, strength, reason)`), and the sources run whatever the current guess is, so they check each
other. Strong votes, each enough alone: ComicVine (the file is linked to a ComicVine issue or volume; or the search of
a book-looking file found a volume of its name that its publisher or an issue of its number and year confirms: a name
alone is weak, novels and their comic adaptations share titles), the ISBN's catalogue record with a category (a
"book" is weak for a comic archive: catalogues often file collected comics under their genre only), the AI's answer
from `AI_STRONG` confidence. Weak votes (chips only, they decide what 1.3 decided): the text layer, the file type,
the hint folder, artbook and magazine names. `combine`: strong votes that agree decide, the certainty is how many of
the three strong sources agree (comic and manga agree; manga wins when one says it); strong votes of different kinds
are a conflict: nothing is decided, the proposal keeps the library it has (`organizer.propose`), an EPUB is then no
evident book (`organizer.evident_book`), and the card offers the kinds as buttons (an ordinary library edit). Votes
decide only where `applies` (a Dump file outside the hint folders and a series folder's extras, a PDF, EPUB or comic
archive, no artbook words, no format the user locked); hint folders, book-only file types and the user's library or
format choice keep their priority, and the card hides the chips once the user chose. The network sources store their
answers first: the ISBN lookup asks every Dump file with an ISBN (a file not proposed as a book only for its records,
`isbn_lookup.kind_only`: nothing filled, `Comic.isbn_lookup` untouched), the job `dump_kind_check` (AI lane, hourly
from the scheduler, `Comic.kind_checked`) searches ComicVine for a book-looking file only when the other votes leave it
open or argue (a capped number per run, through the client's budget, pauses and cache, nothing applied to the file)
and then asks the AI by the setting `ai_kind_vote` (always / unsure, the default: only a PDF or an EPUB left open, or
a file whose votes argue, never a plain comic archive / click / off; the setting alone decides, with a provider; a daily
cap for the background questions and "Pause background work", no file read, no cover). A new vote re-proposes the file. This changes 0.28's "books never use
ComicVine" for one thing only: a search by name to tell a book-looking Dump file from a comic.
`models.KIND_FORMATS` lists the formats per kind; `COLLECTED_FORMATS` (tpb, omnibus: issues
inside → OCR, coverage) vs `VOLUME_FORMATS` (+ manga). `NO_COMICVINE_KINDS` = artbook, book, audiobook, video,
magazine. Libraries can be switched off (`Library.enabled`: hidden everywhere, not scanned, not watched, not a Dump
target); the Dump cannot. A kind switch to or from `book` forces a rescan.

### Duplicates and the Dump gate

Dump files are hashed (SHA-256) before import. `organizer.library_match` holds a file back when a library item has
(1) the same bytes, (2) once had these bytes (`comic_hashes` keeps the SHA-256 a file entered with and the one before
the first ComicInfo.xml write, a conversion, a replace or an outside change), or (3) the same pages
(`Comic.content_hash`: SHA-256 over size + CRC-32 of every page image in reading order, from the archive directory;
metadata members and page names do not count). The Dump page explains why and offers: keep the library copy, replace
the library file (`replace.replace_from_dump`), or keep both. "Accept selected" never picks such files. The "same
issue" relation needs the same run; a cover hash `COVER_FAR` bits or more away turns a sure match into a note (variant
art). The Dump list reads only the database and queues proposals for files without one.

## Jobs, lanes and locks

Background work runs in-process as jobs (`backend/app/jobs.py`), shown in the jobs dock (`components/JobsDock.tsx`,
the only jobs poller). Job progress lives in memory (`jobs._live`); never write to the DB from a progress callback
while the handler's session holds a write transaction.

- **Lanes.** One *main* worker on purpose (sequential disk access, one writing job). Beside it: the *fast* lane
  (`FAST_LANE`: `dump_apply`, `dump_actions`, the trash jobs, `back_to_dump`) for jobs of milliseconds, so an accept never waits behind
  a long rewrite; the *AI* lane (`AI_LANE`) for jobs that mostly wait for an AI and read covers from the thumbnails
  cache only; the *media* lane (`MEDIA_LANE`) for ffmpeg / Whisper / yt-dlp work, saved web pages (`article_fetch`)
  and YouTube downloads (`watch_later_download`), one at a time. `jobs.lane_status` is
  a heartbeat per lane (Diagnostics).
- **Tiers.** The main and AI lanes are `PriorityLane`s, ordered by (tier, job id): 1 = file-exclusive jobs, 2 = the
  user's requests (`enqueue(..., by_owner=True)`) and `scan_paths`, 3 = everything the scheduler and follow-ups queue.
  Tier-3 handlers with an item loop call `ctx.yield_point(rest, db, before)` per item: with a more urgent job waiting
  they commit, record what is done and raise `JobYielded`; the same row goes back to "queued" with the items left
  (`REST_IDS`) and its counts so far (`DONE_BEFORE`). A new long item loop gets a yield point.
- **Locks.** `locks.DUMP_LOCK` keeps the fast lane and the main lane apart on the Dump: held for the whole job by
  `DUMP_EXCLUSIVE` jobs, per item only for the short write elsewhere (the slow part runs without it after
  `jobs.file_stamp`; `jobs.dump_write` writes only when the item is still the same file at the same place). Never
  hold it around slow work. `locks.FILES_LOCK` keeps the trash jobs and the main lane's file-changing jobs apart (always
  taken before `DUMP_LOCK`); request-side moves take it with a 1 s wait, then answer 409. The user goes first: requests
  wait through `locks.acquire_for_owner`, background work yields (`locks.background_hold`). Take a lock before the
  session's first write, never with a write open.
- **The user's Dump edits and trash** (`services/dump_actions.py`) are stored and applied in order: at once when the
  lock comes quickly, else by the `dump_actions` job (202, shown as pending); 409 only for a real conflict.
- **Item states.** proposed → queued (accepted, `dump_apply` lists it) → applied, or error (back in the list with the
  reason). An item is "queued" only while a queued or running `dump_apply` lists it; `jobs.release_items` gives
  orphans back. After a burst of accepts the follow-up (`_follow_up`: proposals of affected Dump files, duplicates,
  tag suggestions, previews, AI fill ...) runs once when the fast lane has been quiet for 15 s; it re-proposes only the
  Dump files the accepted items may change (`organizer.reproposal_ids`). A full `dump_analyze` runs daily.
- **Retryable and resumable.** Record per-item failures with `ctx.fail_item(id, error)`; add a preflight branch in
  `services/retry.py` for a job that changes files; keep handlers idempotent. Only side-effect-free types belong in
  `jobs.AUTO_RESUME`; `jobs.FILE_CHANGING` lists the ones that move, delete or rewrite files (a test keeps them
  apart). Waiting jobs merge their lists (`MERGE_LISTS`).
- **Pause background work** (`services/background_pause.py`): main-lane tier 3 and the automatic AI jobs
  (`BACKGROUND_AI_JOBS`) are held; a new automatic AI job joins that set and checks `jobs.held_by_pause` between items.
- **Stop.** On shutdown every job steps aside at its next yield point and the lanes are joined for 15 s. The user's
  Stop on a media job gives status `stopped` (never auto-resumed); also on a library move and an EPUB copy of a PDF
  (`jobs.STOPPABLE`).
- **ETA** (`services/job_eta.py`): progress samples in memory, history medians per type, `starts_in` per lane.

### Moving a library

`services/library_move.py` (user guide: [MOVING.md](MOVING.md)). A `LibraryMove` row per attempt (mode `copy` or
`manual`, status `measuring` → `planned` → `copying` → `switched` → `done`, or `checking` → `checked` → `done`, or
`cancelled`) and a `LibraryMoveFile` row per entry (relative path, kind file/link/dir/other, size, mtime_ns, mode as
last seen in the source, with `ctime_ns` and `ino` (`_i64`: an inode at or above 2**63 is stored wrapped to a
negative number, one-to-one and idempotent, so comparisons stay exact), state (`pending`, `done`, `failed`, `gone`:
left the source with nothing of it in the target, `kept`: left the source after the move copied it, the copy stays,
`damaged`: a kept copy that no longer matches what the move wrote, never deleted, switched only when confirmed),
`vanish_ok` = a vanish the user confirmed, `at_switch` = verified at the switch, `placeholder_dev`/`placeholder_ino`/`placeholder_ctime_ns`
= the placeholder a copy reserves its name with, recorded right after it was created) with two separate
records: the copy in the target (`created`, `copy_kind`, `copy_size`/`copy_mtime_ns` read back from the target after
the write, `sha256` of the bytes written) and the source when that hash was taken (the hash basis
`hash_size`/`hash_mtime_ns`/`hash_ctime_ns`/`hash_ino`, `hashed_at_ns`). The move itself keeps `source_json` (the
measured library folder: device, inode, mount point or not, the device above it, and each mount point `walk` met
inside the library (`Walk.mounts`) with its own device and inode; `root_identity`) and `guard_json` (a stop waiting
for the user's look at the library's folder or at changed kept copies, with its `token`, the first paths it showed,
every path of its set (`rels`: the route `guard-list` offers them as a download; the page payload carries only the
sample) and whether it was confirmed).
The rows ARE the durable state: committed per file, so a stop, a crash, a full disk or a vanished disk loses nothing.

- **Jobs.** `library_move_scan` (read-only, main lane, the user's tier): the measurement (an `lstat` walk of
  everything under the library folder, not only what the database knows; `SKIP_NAMES` system folders are left and
  reported; a file the database lists inside one blocks the start, `tracked_excluded`) and the manual mode's check. `library_move` (`FILE_CHANGING`, so tier 1 holding `FILES_LOCK` for the
  whole job): the copy and its switch, "Check again", the cancel that removes a partial copy, the removal of the old
  copy. Both are in `STOPPABLE`; the user's Stop and an app stop end between two files (`ctx.yield_point`). Neither
  is in `AUTO_RESUME`: an interrupted copy waits for "Continue" on the Libraries page.
- **Read-only while copying.** `library_move._active` (library id → folder) is set only while the copy job runs:
  `upload_guard` (every upload into a library) answers 409, `organizer.apply_item` refuses Dump accepts into or out
  of it, the watcher drops the library from its roots; `FILES_LOCK` keeps the trash and every other file-changing
  job off; the main lane is busy anyway. Reading continues from the old folder. The library's path cannot be edited
  and the library cannot be removed while a move is open. `claim_problem` (used by `admin._check_path` for every
  library add or path edit, and by the trash folder setting) refuses a folder at, inside or around the new folder
  of an open move or the old copy of a switched one.
- **Where a path really is.** Every overlap check (`check_target`, `create`, `claim_problem`, `remove_old_problem`,
  `_target_problem`) uses `_overlap`: the paths as written, with links resolved (`realpath`), and the folders'
  device and inode compared with the other side and every folder above it (a bind mount or a disk mounted twice
  shows one folder under two names). A target that is itself a symbolic link is refused.
- **Copy.** Folders first, then files by path; rows that left the source (`gone`, `kept`) are never worked on.
  Each file: free space checked (`RESERVE` kept free), streamed into `.rc-move-<token>-<row id>.part` (`_temp_for`:
  the move's own random token is in the name, so a file of that name is this move's leftover and nothing else is
  ever removed as a temp) in the target folder with
  SHA-256 over the bytes read (the source disk is read once), fsync, mtime/permissions set, pages dropped
  (`posix_fadvise DONTNEED`) and read back to compare the hash (the new disk's bytes are proved), size/mtime/ctime
  of the source compared again on the open file (changed → pending), the temp's own size and date `lstat`ed (what the target
  stored: a FAT clock rounds), the row noted as `created` with its hash, the source's hash basis at the read and the
  copy's record, then `safe_move.rename_noreplace` into place (its placeholder on a file system without
  RENAME_NOREPLACE and hard links holds the move's token and the row id, `_placeholder`; a crash between the
  placeholder and the rename leaves one that the next run proves its own, `_own_placeholder`, and replaces; the
  placeholder's device, inode and status change time are recorded on the row by `rename_noreplace(on_reserve=...)`
  right after it was created and before it is written, so a half-written one at exactly that device and inode (its
  content the start of the placeholder) is the move's own too, and an empty one only with that status change time as
  well (a freed inode number given to a user's new empty file has another one; a row without it proves no empty
  file); one without the record is never removed: the row names the file and says what to do, `PLACEHOLDER_LEFT`), the
  copy's record checked once more, then `done`.
  **What makes a row verified** (nothing else does): that fresh copy, or a copy already in the target (a stop, a
  crash after the rename, a cancelled move taken up again) when `_source_unchanged` (the source's size, date, status change time and
  inode, just `lstat`ed, are exactly the hash basis: no slack anywhere, a row without the full basis never) and the target re-reads to the hash with
  an unchanged `lstat` around the read. A changed source always means a real copy; the old hash only lets `_ours`
  recognise the move's own outdated copy. A target name the move did not write is never replaced, and one it wrote
  is replaced or removed only while `_ours` holds (exactly the recorded copy size and date, or still the hash it was
  written with), asked again right before the unlink; otherwise the row fails with a message. An entry that changed
  kind (a folder now a file) has its old copy dropped first (`_drop_own`: a folder only when empty; a folder copy holding kept copies fails
  the row with `KEPT_INSIDE`). A leftover temp of this move
  is thrown away. Taking up a cancelled move again (`create` finds its marker) sets its verified file rows back to
  pending, so every copy left there is hashed again before it counts, and its measurement reads every `kept` copy
  back (`_look_at_kept(read_back=True)`). A `gone` row that still claims a copy (a shape a run
  never makes) stops a run with `LEGACY_ROWS` (cancel keeping the partial copy, start again); taking the move up
  again turns such rows into `kept` (unsure) copies, read back like the others. Progress is
  published at least every `SHOW_EVERY` seconds, also inside one big file. Links are recreated as links
  (`_link_problem`: an absolute link into the library or a relative link out of it is a problem, never rewritten).
  ENOSPC/EDQUOT, a vanished target (`MARKER` file with the move's token) or a source root that is not the measured
  one stop the run with a `StoppedResult`; other errors fail the one file. Failed files block the switch. Every
  "is it there" decision uses `_lkind` (`lstat`; only ENOENT/ENOTDIR mean absent, any other error is raised and
  fails the row or keeps the entry). The copy is recorded (`_record_copy`) before `rename_noreplace` gives it its
  name, so a crash after the rename finds the move's own file; a rename that does not happen restores the previous
  record (`RECORD`, or none when the move's own outdated copy was removed for it).
- **Never "gone" from a folder it cannot prove** (`_run_measure`, `_Run.check_source`, `sync_rows`, `_known_check`).
  `root_identity` of the library folder is recorded at the measurement and compared before every comparison, before
  every copy pass, before each copy of a gone entry is dropped, around every walk and twice right before the switch;
  a mismatch is a `_GuardStop` (`SOURCE_OTHER`), an unreadable root `SOURCE_GONE`, a move without the record
  (`LEGACY`) is refused with instructions. `walk` lists folders it cannot read in `unlisted`: rows under them keep
  their state, and a copy run stops naming the folder (`UNLISTED`). **A vanish never deletes a copy**: `sync_rows`
  marks a vanished row `kept` when the move made a copy of it (`created`; the copy stays in the target, the row's
  error says so, the log names it) and `gone` otherwise. **Kept copies are looked at like verified ones**
  (`_look_at_kept`): in every `_check_copies` (kind, size and date against the copy record) and, with their bytes read
  back against `sha256`, by "Check again" and by the measurement of a move taken up again; only while the target
  carries the move's marker, before and after the look (an unmounted new disk changes no record); a kept copy no longer in
  the target becomes `gone` (nothing claimed), one that changed becomes `damaged` (never deleted, never taken as
  good). A copy that cannot be looked at or read (an `OSError`, as opposed to a mismatch) keeps its row as it is and
  stops the step once the others are looked at (`KEPT_UNREADABLE`, every reason logged). `damaged` is not one-way:
  with `read_back` a damaged copy is read again (`_read_copy`), and one with the recorded `sha256` again is `kept`
  again (`KEPT_NOTE` or `KEPT_UNSURE` by `_source_unchanged`, its size and date as found recorded; a `DAMAGED_OK` it
  had is gone with it). `_damaged_check` stops the switch (`DAMAGED_STOP`, every path logged) until the user
  confirms exactly that set, each copy with its size and date (`_damaged_seen` in the token: a copy changed after the
  confirmation asks again); the rows then carry `DAMAGED_OK`, so a later stop of the same move asks only about
  others; a cancel (the route or the cancel job) and a move taken up again (`create`) drop it (`drop_damaged_ok`).
  Confirmed damaged copies of files the database lists become missing files at the switch, and `switch` refuses
  while an unconfirmed one is left. A kept file copy whose name comes back as another kind of entry (a
  folder) is never dropped to make room (`KEPT_RETURNED`: the row fails until the user moves the copy away). The
  mass-vanish rule is cumulative per move: `sync_rows` counts every
  file row that vanished now or earlier and is not `vanish_ok`, against every file row the move ever had, and raises
  `_Vanish` (before writing anything) when `_vanish_trips` (more than `VANISH_FILES` and more than `VANISH_SHARE`, or
  half of a small library and at least two, or an empty walk while file rows exist). A file that vanishes under
  `_copy_row` stays pending for the next comparison (never marked there). Right before the switch `_known_check`
  looks up every `known_files` path in the source and the target: a `kept` one whose copy is in the target exactly as
  written (`_same_copy`) stays in the library from there (one that changed becomes `damaged` and stops); one that a
  walk of this move saw, with no copy, stops the switch (`KNOWN_GONE`). The run's result and
  `result_json["vanished"]` (`_vanished`) count and name, each group apart, the sound kept copies, the kept copies
  that were not verified against the file's last version (`unsure`: the new folder may hold an older version), the
  confirmed damaged ones and the gone files (also those under the limit); the files route lists them
  (`state=vanished`). Every stop that asks for a confirmation about files logs each of its paths. **Confirmations are bound to the exact stop**: every guard
  stop stores a `token` (`_token`: the kind with the sorted set of paths, or the folder identity seen) and the first
  `SAMPLE` paths; `confirm_gone` (route `confirm-gone`, admin, CSRF) needs kind, count and that token, and the run
  that uses it derives the token again from what it sees: another set (even as large) or another folder stops again
  with the new list. Every job step takes the stop off the move at its start (`_take_confirmation`; only the copy and
  the measurement use a confirmation), and the continue, verify, measure and cancel routes drop one that waits
  (`drop_confirmation`). A confirmed identity becomes the recorded one, a confirmed vanish set becomes `vanish_ok`,
  confirmed known files become missing files at the switch (`switch(missing=...)`). The measurement applies the same
  rule to the files the database lists that its walk did not find (`_known_absent`, `KNOWN_ABSENT`): a first
  measurement of an empty mount point never plans a move of "0 files".
- **Final passes and the switch.** After the copy, `_settle` compares: the source walked again (`sync_rows`: new →
  pending, changed → pending (also a pending row whose file changed again, or changed kind), vanished → kept or gone,
  never a copy dropped), every verified copy `lstat`ed in the target against its copy record
  (`_check_copies`, every round), verified rows whose record does not prove them demoted (`_demote_unproved`: copied
  again), sources whose date lies within `RECENT_NS` of the moment their hash was taken read again and hashed, and
  every verified link's text compared (`_recheck_recent`: a rewrite in the same clock tick keeps size and dates; a
  difference clears the hash basis, so a real copy follows); rows still pending count as changes, so another pass
  copies them. Every copy pass is followed by a comparison, up to `FINAL_ROUNDS` passes, then `KEEP_CHANGING` (a
  source whose status change time keeps moving ends there too: each change only costs a copy). Then, under
  `DUMP_LOCK` (`locks.background_hold`), up to `HOLD_ROUNDS` more: compare (and copy if needed), `check_target`,
  `tracked_excluded`, this move's temp files removed by row id (`_drop_temps`), once more `_check_copies` +
  `_unsettled`, the source identity, `_damaged_check`, `_known_check`, the source identity again, every check that
  can refuse the switch (`switch_problem`: the library's folder, `_unsettled`, unconfirmed damaged copies,
  `path_clash`), and only then the folders' dates and permissions (`_settle_dirs`: only folders the move made,
  `created`, never through a link; a folder that was in the target before keeps its own; nothing is written into them
  afterwards; a switch refused after all gives them back the owner's write permission, `undo=True`) and `switch`. `switch` refuses a copy move
  while `_unsettled` (NULL-safe: `IS DISTINCT FROM`, `coalesce`) finds any row that is not verified or kept, gone
  while claiming a copy, or verified with an incomplete record or a hash basis that does not describe the source as
  last seen: no library switches with a file that is not proved in the new folder. It also refuses, before writing,
  when `path_clash` finds a row of a unique path column (`UNIQUE_PATHS`) already at a path a rewritten row would get
  (a stale row under the target); the copy run turns that into a stop with the message.
  `at_switch` is set only on rows whose hash describes their source. A failure after the switch's commit (marker,
  caches, watcher) is logged and the switch still reported. It rewrites every stored path in one transaction (`rewrite_root`), records
  the old folder's resolved path (`old_real` in the result), removes the marker (a crash before that: removed at the
  next start by `drop_stale_markers`), invalidates the Dump and Home caches, the folder-exists cache and the Dump
  cover counts, and restarts the watcher (its catch-up scan only `stat`s: dates were kept, nothing is read again).
- **Old copy.** Removed only on the user's request. `remove_old_problem` (API and job, and shown on the page)
  refuses the whole step when the old and new folders overlap (`_overlap`), when the old folder leads elsewhere than
  at the switch (`old_real`, kept in `result_json` across reports), when it cannot be read or its `root_identity` is
  not the recorded one, when the new folder is missing, or when any library or app folder (data, reader cache,
  thumbnails, trash) overlaps the old folder. An old file that is not found counts as removed only when
  `_old_root_ok` holds at the end of the run (never for a move without the record). Then file by file, each check right before its `unlink`: the row's hash describes
  its source (`hash_size`/`hash_mtime_ns` = size/mtime), no link on the way to the old file (`realpath` of its
  folder), the old file is on the device the measurement recorded for its place (`_devices`: the library folder's,
  or that of the deepest recorded mount point holding it; a disk mounted inside the old copy later is never
  emptied, `OTHER_DISK`), the old file still has exactly that size and mtime (a link: its text's hash), its device and inode differ
  from the new file's, the new file reads back with the recorded SHA-256 (`_hash_of`), the OLD file reads back with
  it too (a same-size rewrite with the date kept is caught; both sides are read), and its `lstat` is unchanged after
  those reads (its status change time too); then empty folders of the move (never through a link, never the new
  copy's own folder). The recorded basis is compared by size and date only: the old file's bytes are read anyway,
  and a status change time moved by the removal itself (a hard link's count) must not keep files forever. The
  library root folder is never removed. Removed rows lose `at_switch`; while any verified file is kept the move
  stays `switched` with a message (remove again, or keep it), else `done`. Kept rows (no source left) have no
  `at_switch`: there is nothing to remove for them.
- **Cancel with the removal of the partial copy** (`_run_cancel`). `cancel_problem` (the route answers 409 with it,
  the job checks again and stops with it, the move stays open): while the move wrote copies, the library's folder
  must be the recorded one and readable, else nothing is removed (an unmounted or dying source disk: the copies may
  be the only bytes left). Then file by file: only a copy whose original provably still holds the same bytes
  (`_original_problem`: the cheap look first, an entry of the copy's kind whose `lstat` is exactly the row's hash
  basis and that opens for reading with the same `fstat`, a link whose text has the hash; then, for a copy `_ours`
  still recognises, the original is read in full from the disk (`read=True`, `_sha_fd` with the cache dropped) and
  must have the row's SHA-256 and the same basis after the read; no basis, another kind, a changed, truncated or
  replaced file, a read error, other bytes or any other error keeps the copy, listed with the reason); the source
  identity (`_source_problem`, one look at the folder) is checked right before every removal (a change keeps every
  copy not removed yet). The job reads about as much as the copy did: `ctx.yield_point` before every file (the
  user's Stop leaves the move open with `CANCEL_STOPPED`), `_live` with `step: "cancel"` (files and bytes read) for
  the page. The move's own temp files are removed (`_drop_temps`) even when the library's folder stopped being the
  measured one during the removal: a temp is an unfinished write of this move in the new folder, never a verified
  copy, so it holds no file the user could lose.
- **Manual mode.** `known_files` (comics, variant covers, audiobook tracks, video lessons with their subtitle files
  and attachments, podcast episodes' audio and video files and extracted audio) checked in the new folder by path and
  size (`_manual_state`: a size the library does not know, stored as None or 0, never accepts an empty file,
  `EMPTY_FILE`), optionally by content against the old folder; by default contents are not compared, and the switch
  dialog says so and offers the comparison first; files a requested comparison could not reach (the old copy gone or
  unreadable) are counted (`not_compared`) and the dialog keeps the "names and sizes only" warning for them. The switch is a request (`FILES_LOCK` + `DUMP_LOCK`) that runs
  `check_target` again and `stat`s every known file once more: a file the check found fine that is missing or
  different now refuses the switch ("check again"); accepted missing files get `Comic.missing`, and an audiobook,
  course or podcast whose own file or folder is missing gets `missing` (`_flag_missing_items`); a single missing
  track, lesson, subtitle, attachment, episode or variant cover is left to the next scan.

**Where absolute paths are stored** (all rewritten by `library_move.rewrite_root`, which `maintenance.fix_moved_mount`
uses too; a new column that stores a library path must be added to `PATH_COLUMNS` or `JSON_COLUMNS`):
`libraries.path`, `comics.path`, `comics.unpack_note` (the folder a Dump ZIP was unpacked into), `audiobooks.path`,
`video_courses.path`, `podcasts.path`, `variant_covers.path`, `own_places.path`, `trash_items.original_path`, `trash_items.trash_path`,
`organize_items.dest_path`; inside JSON: `own_places.pending_json`, `trash_items.snapshot_json` (a trashed lesson's
`folder`), `dump_actions.payload_json` (a stored Dump edit's file stamp), `jobs.params_json` of every job (an interrupted,
stopped or failed one may be resumed or retried with its parameters, e.g. `scan_paths`), and every value of the
`settings` table; dictionary keys are rewritten too (`_unzip_depth` is keyed by path). Relative paths (`audio_tracks.rel_path`,
`video_lessons.rel_path`, `podcast_episodes.audio_rel`/`video_rel`, `podcast_extracts.audio_rel`/`video_rel`, `video_courses.attachments_json`, `thumbs_json`, subtitle rows) need nothing. Caches are
keyed by comic id + mtime (reader cache, covers, previews, offline bundles) or by content (KOReader hashes), so a copy
that keeps mtimes keeps them valid. A move is refused while the data folder or a cache folder lies inside the library
(their settings would follow the paths, their files would not; the trash folder can never be inside one), and a
target overlapping any of them is refused too.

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
  `migrations.py` (`ADD_COLUMNS` append-only, idempotent steps).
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
  `notices.NEW_VERSION`, Admin -> Updates shows it too.
- `services/notices.py` - "Hide this notice" for the admins' notices above every page (reader cache disk, thumbnails
  disk, updates, AI sign-in, a new version): a signature of what the notice said is stored per user (`notice_dismissals`), and
  `/auth/status` lists the hidden ones (`notices_hidden`) while the present signature holds nothing new. A new notice
  of that kind gets an id and a signature there, and a `NoticeBar` in `Layout.tsx`.

Files, scanning and caches:

- `services/scanner.py` - scans (`stat` only; contents for new or changed files), `process_file`, sidecars;
  `watcher.py` inotify / polling watcher (debounced). Scanner write order: the read (sidecar, archive, e-book) runs with
  autoflush off and no flush before it; `_writing(db)` starts the one short write.
- `services/archive.py` (CBZ/CBR/CB7/CBT/PDF), `services/pages.py` (page and cover cache, extraction gate),
  `services/images.py` (WebP encoder; registers JPEG XL via `pillow-jxl-plugin`), `services/atomic.py` (every cache,
  cover and preview write = hidden temp + `os.replace`; fsync helpers).
- `services/reader_cache.py` - the reader cache and thumbnails locations (admin-chosen disks with markers, fallback to
  `<data>/cache` with a notice, moves as jobs). The reader cache is disposable; the thumbnails folder (covers, page
  previews) is built once and moved, never rebuilt from the library during a fallback.
- `services/previews.py` - page previews ("Allow spoilers"): three stable inside pages per comic, built once by a job.
- `services/hashes.py` - content hash, hash history, quick/full hashes. `services/duplicates.py` - duplicate groups,
  "Keep the best"; `services/quality.py` - the best version (`version_key`, page resolution, sources, size).
- `services/unreadable.py` - read failures per file (only real archive/decoder errors, never ENOSPC/EMFILE or our own
  bugs); Diagnostics "Unreadable files" and the `read_retry` job. A new reader of files records its failures there.
- `services/unzip.py` - Dump ZIPs holding comics/books are unpacked by a job with zip-slip, symlink, password, size,
  ratio and free-space checks, into a hidden folder first; the ZIP goes to the trash; resumable by a marker.
- `services/upload_guard.py` - upload limit and a 10 GB free-space floor, checked before and while streaming.
- `services/disk_cleanup.py` - junk (AppleDouble `._*` only when it really is one), old `.rc-*` working files, empty
  folders; never anything else in the trash folder.
- `services/reorganize.py` - "Tidy up folders" (plan from the DB, moves as a job); `services/folders.prune_empty`
  after every move out of a folder; `services/book_folders.py` - Books filed by author / cycle templates.
- `services/library_move.py` + `api/library_moves.py` - moving a library to another folder or disk (see *Moving a
  library* below and the user guide [MOVING.md](MOVING.md)).
- `services/maintenance.py` (forget missing, DB cleanup), `services/health.py` (diagnostics), `services/backup.py`
  (consistent SQLite snapshot + settings in a ZIP, written as `.part` and renamed), `services/stats.py`.

The Dump (inbox):

- `services/organizer.py` - proposals (`propose`), frames (`dump_group_keys`), destinations (`build_destination`),
  accepts (`apply_item`), "Restore original name".
- `services/dump_cache.py` - the Dump grouping kept between requests; session events note what a write touched and the
  next request regroups only those keys (`_patch`); an unknown write means a full pass. A write that bypasses the ORM
  must call `dump_cache.invalidate()` (or pass `described(...)` execution options on a bulk statement). `GET /dump`
  answers 304 to an unchanged ETag and pages by 20 frames. `services/dump_search.py` searches the snapshot.
- `services/back_to_dump.py` - "Back to the Dump" of a library item (see *The Dump flow* in *Product rules*).
- `services/dump_actions.py` (stored user edits), `services/dump_extras.py` (`Covers/` and `Attachments/` folders of a
  series), `services/dump_attachments.py` (a ZIP/RAR/7Z next to a Dump book is its attachment; marker words),
  `services/dump_book_frames.py` (every Dump file of ONE book - formats, versions, attachments - is one frame:
  union-find over name and metadata links, with guards for other editions, languages and volume numbers),
  `services/text_pdf.py` (a lone Dump PDF: book or comic by the strong votes, else by the text on its pages),
  `services/kind_evidence.py` (1.4: the votes of every source on what a Dump file is, `combine`, the card's chips),
  `services/dump_kind_check.py` (1.4: the job `dump_kind_check`: a ComicVine search of book-looking Dump files and the
  AI's kind question, setting `ai_kind_vote`),
  `services/dump_book_folders.py` (a book's folder name as its cycle when it reads like one), `services/dump_books.py`
  (formats of one book share a name; a Dump book that IS a library book joins it), `services/dump_publishers.py` (AI
  publisher lookup for frames without one).
- `services/ai_frames.py` - "AI Assist" for a whole Dump frame (one call per frame, larger frames in batches); the
  user's click applies the answer and keeps an Undo; run proposals never become series names.
- `services/run_check.py` - the AI run check: frames or library series whose collected editions may be several runs
  (volume order, year spread, unnumbered books, other titles, no writer in common) are asked to an AI with web search;
  "several" becomes a split proposal; the accept asks for an unchecked frame. `services/mixed_runs.py` gives
  deterministic evidence for series of single issues; `services/run_split.py` ("Split by runs", with undo),
  `services/run_join.py` ("Join runs"), `services/run_info.py` (a run's start year; until 1.3 a run of collected
  editions started with its first edition), `services/series_fixes.py` ("Series to put right": click-to-accept
  proposals for annual series and collected-only series made under older rules; the decided ones left out).

Series, names and tags:

- `services/library.py` - metadata application, `assign_series`, `_pick_run` and the run rules above.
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
  (missing volumes as grey placeholders; 1.3: issues an owned collected edition reprints are a placeholder of source
  "collected", not missing), `coverage.reprints` (a collected edition's "#7–12" on its card, from
  `collected_json`, a `SUMMARY_COLS` column).
- `services/tags.py` (delete with the ignored list, the tag page's add / remove, the bulk delete job
  `tag_cleanup_apply`; kind "tag" only since 1.3), `tag_merge.py` (AI duplicate-tag proposals, merges with undo,
  aliases every tag path maps; `of_kind` for the Tags page's rename), `tag_filter.py` (junk tags skipped, the plain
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
  row; transient errors retry the same provider first; a failing provider is skipped for a while. A content-filter
  refusal (`ai.ContentFiltered`) is asked once more without the cover, then detours to the next provider for that item.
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
- `services/isbn.py` (ISBNs read from the files, check digit verified, ISBN-13), `isbn_names.py`, `issn.py` (a
  magazine's ISSN from its file), `isbn_lookup.py` (online lookups - Open Library, Google Books with the user's key,
  the Polish National Library - one request at a time per source, a pause on 403/429/5xx, cache `isbn_cache`; fills
  empty unlocked fields only; covers kept in `<data>/isbn_covers/`; off by default; 1.4: every Dump file with an ISBN
  is asked too, a file not proposed as a book only for its records, the kind vote: `kind_only`, `kind_waiting`).
- `services/language.py` + `detect_language` job - language from metadata, names, publisher, EPUB text and OCR.
- `services/releases.py` - new manga volumes from ComicVine, stored on the series; pages read the DB only.

Books:

- `services/books.py` - e-book metadata and covers (EPUB OPF, MOBI/AZW EXTH, FB2, PDF info), `parse_book_filename`,
  `people` (the ONE rule for a book's authors: split on ";", "&", "/", " and ", ", " between full names; "Family,
  Given" turned round; translators, roles and life years out). Comic archives in a Books library are read like comics
  with book naming.
- `services/book_files.py` (one book, several files: other formats and attachments point at the book's row via
  `Comic.book_id`), `book_versions.py` + `book_quality.py` (quality versions per format family; the served version
  is the user's pick, else the best score), `book_duplicates.py` (ISBN / title / edition groups; editions are never
  one book), `book_pages.py` (real pages vs EPUB chapters vs estimated pages from the text length; never compare
  them with each other), `book_titles.py` (clean titles from shop slugs, `SHOP_SUFFIXES`, Anna's-Archive-style names;
  cycles), `book_file_names.py` (tidy also renames Books files, logged with undo), `book_authors.py` +
  `book_author_names.py` (authors as entities, aliases, merge proposals, undo), `book_cycles.py` (a cycle IS the Books
  series; totals and gaps), `book_universes.py`, `book_types.py` (one type per book from the admin's list, the AI
  picks only from it), `shelves.py` + `reading_log.py` + `reading_stats.py` (statuses, shelves, reading days, goals),
  `queue.py` (favourites and the read-later queue; the queue IS "Want to read").
- `services/browse_sort.py` - the orders of `GET /comics` (the Covers layout, Home's search results) and `GET /series`:
  best match, run start (each run kept together in number order), the item's own release year, added, title; items
  without a year last, every order ends with the id (stable paging). `services/saved_views.py` + `api/saved_views.py`:
  saved views of a library page (`saved_views`: user, library, name, position, the page's checked URL parameters):
  a query, not a list of items, so a table of its own and no kind of shelf; per user, only libraries the user may
  open, removed with the library or the user (`ON DELETE CASCADE`).
- `services/fulltext.py` - "Search inside books": its own SQLite FTS5 file `<data>/fulltext.db` (a rebuildable cache,
  not in backups), text folded so snippets highlight the original. Never "rebuild" it from its content table.
- `services/send_reader.py` - "Send to Kindle" through the admin's SMTP server; "Download for Kobo" via kepubify;
  calibre's `ebook-convert` only when it is on PATH. `services/highlights.py` + `highlight_parsers.py` - highlights
  from KOReader and Kindle "My Clippings" (a data-only Lua reader, nothing executed).
- 1.4: "Make an EPUB copy" of a book's PDF: `services/pdf_epub.py` (the plan, the jobs `pdf_epub` (main lane: it reads
  the PDF) and `pdf_epub_ai` (AI lane, only with "Improve the structure with AI"; it gets the rebuilt text as JSON in
  `<data>/pdf-epub/job-<id>/`, never reads the library), the filing under `FILES_LOCK` + `DUMP_LOCK` through
  `safe_move.move_file` + `scanner.process_file` + `book_files.link`; when the PDF was the book's main file by default
  (not locked "book" by the user's "make main") the EPUB becomes the main file (`take_over` moves the book's metadata,
  locks and tags, then `book_files.make_main`), else the book row is locked so the name rules keep it the book; a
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
  and finished or undone at start (`recover_moves`); a move is refused while files are still being copied. Streams via
  the session or signed URLs (`_audio_url_secret`, "Open in player" M3U). `audiobook_covers.py` (a picture file next
  to the audiobook from a linked book or online catalogues, only on a title + author match; off by default),
  `audiobook_merge.py` (parts of one audiobook via a `.audiobook-parts.json` marker), `audiobook_series.py`,
  `audiobook_links.py` (links to books).
- `services/videos.py` - library kind `video` (training courses): recognition of courses, chapters and attachments;
  lesson lengths read from container headers (MP4, Matroska, AVI, FLV, ASF; ffprobe for MPEG streams); progress per
  lesson; "watched" only on the user's answer; signed URLs for players and the attachment folder (HTML/SVG
  attachments served sandboxed). `video_subtitles.py` (a LOCAL Whisper server only - private, loopback or link-local
  addresses, checked on every request - and embedded text subtitle streams via ffprobe/ffmpeg; only on the user's
  request; generated files tracked so "overwrite" never replaces a file the app did not write), `video_youtube.py`
  (EXPERIMENTAL "Subtitles from YouTube": yt-dlp as a subprocess with `--ignore-config --no-cache-dir
  --skip-download`, subtitles only, one run at a time, only on the user's press; author tracks rank above automatic
  captions above machine translations), `video_thumbs.py` (frame covers and lesson thumbnails by ffmpeg on the media
  lane, never inside a scan), `video_categories.py` + `video_category_ai.py` (categories from the admin's list; the AI
  only proposes).
- `services/podcasts.py` + `api/podcasts.py` - library kind `podcast` (optional), intake `Dump/Podcasts`, rows
  `Podcast`/`PodcastEpisode`/`PodcastProgress`/`PodcastView`/`PodcastExtract`. ONE FOLDER = ONE PODCAST: the audio
  files (the audiobooks' `AUDIO_EXTS`) and video files (the video courses' `VIDEO_EXTS`) directly in a folder are its
  episodes; an audio and a video file of the same stem are one episode (`pair_files`); subfolders are visited on their
  own; loose files at a root belong to no podcast. An episode's identity is its `key` (the file stem): progress
  (per user, shared by its audio and video) and the extract record follow it; all paths below the podcast folder are
  relative. Order (`order_episodes`, oldest = `idx` 0): the date in the names/tags when every episode has one, else the
  number when every episode has one, else by name when the names carry numbers, else by file date (the video
  courses' rule); each user picks newest or oldest first per podcast (`PodcastView`). Scans list + `stat`; tags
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
  or running (409). Not done (yet): offline copies, own notes, lists/favourites, links to books.
- `services/articles.py` + `api/articles.py` - library kind `article` (optional, one per install, always managed;
  the setup wizard asks about it), rows `Article` / `ArticleState` (read state and progress per user). ONE FOLDER = ONE
  ARTICLE: `<library>/<year>/<YYYY-MM-DD> <title>/` with `article.md` (YAML front matter + the text, pictures as
  `images/NNN.ext`), `images/`, `article.json` (the record a scan rebuilds the row from, `uid` = the identity that
  follows a folder moved by hand) and the original (`original.mhtml`, or a dropped file with the pictures it links under
  `original/`); notes in `My notes/` (own_files kind `article`). New folders are written in a hidden `.rc-article-*`
  staging folder and renamed into place (`file_article`; a failure moves a dropped file back). The inbox (`Inbox` /
  `Do zapisania`) is watched: `scan_library` hands ready files to `article_import` (main lane, `FILE_CHANGING`, a
  retry preflight); a file still being copied waits (`scanner.note_copying`). `services/article_html.py`: `prepare`
  (lazy pictures, absolute addresses, no scripts), `page_info` + `extract` (JSON-LD / meta, readability), `localize`
  (`Pictures`: checked by Pillow or as an SVG document, one copy per content, `MAX_IMAGES` / `MAX_IMAGE_BYTES` /
  `MAX_IMAGES_TOTAL`), `sanitize` (nh3 allow-list), `to_markdown` (markdownify), `render` (markdown-it, sanitized
  again; a picture with a web address becomes a link: the reader never loads anything from another site).
  `services/mhtml.py` reads and writes MHTML with the standard library. Saving a page (`POST /api/articles`, the
  bookmarklet's `POST /api/articles/capture` with the page the browser shows, a `BIG_BODIES` entry of 9 MB, the page
  kept in `<data>/articles/incoming/` for the job) runs the job `article_fetch` (media lane, the user's tier, never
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
  or deletes; notes are the admins' like every own file.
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
  detection from known title codes and generic patterns ("Title Vol. 1 No. 1" / "v01n01" = `Comic.volume` + issue,
  never a special); site tags (`SITE_TAGS`) are noise. `special` follows the current name and place on every scan
  and Dump proposal unless the user set it (`magazines.set_special`, the `special` locked field).
- `services/own_files.py` - the user's own notes and files per course, chapter, lesson, series or item, in an own
  folder inside the collection: one Markdown note + a pictures folder + a files folder. The names follow the install
  language (`own_files.NAMES`, `own_names()`): `My notes/` with `Note.md`, `Images/`, `Files/` (English), `Moje/` with
  `Notatka.md`, `Obrazy/`, `Pliki/` (Polish); never both in one install. `scanner.SKIP_DIRS` holds the own folder of
  every language (`OWN_DIRS`). The browser gets the names from the API (`names` in the level and in `/own-notes`) and
  never hard-codes them. Places are remembered (`OwnPlace`) and follow tidy-ups and merges; note writes carry a base
  version (409 on conflict). Editor: TipTap (`components/NoteEditor.tsx`, lazy chunk).
- `install_language.py` - the install language (`install_language` setting, "en" | "pl"): set once by the setup
  wizard's Finish, "pl" for an install set up before it existed, "en" without an answer; never changed afterwards.
  It names the folders the app writes (`own_files`), picks the AI's book-tag vocabulary (`services/book_tags.py`:
  the prompt sentence, the starter tags, the ISBN subjects table, the tag cleanup's English-to-Polish rule), the
  default book types (`settings_store.default_book_types`) and the default OCR languages
  (`settings_store.default_ocr_langs`). `auto_ai_language` (descriptions) is separate and
  editable.
- `services/data_lists.py` + `app/data/*.json` - the shipped name-recognition lists (shop suffixes of book file names,
  tag stop-words, tool markers, scan words, source tags of file names, starter book tags per language, the
  publisher list and the values that are no publisher; plus the default book types per language, which have no overlay) and their per-install overlays (`extra_*` settings, Admin → Settings → Name recognition lists). Consumers
  call `merged(name)` / `merged_set(name)` (shipped + overlay); `load_all()` checks every file at start. See
  *Contributing data*.

Reading and devices:

- `api/comics.py` (detail, pages, cover, progress, edit, match), `api/library.py` (libraries, series, Home, releases,
  search links), `api/manage.py` (Dump, upload, duplicates, ComicVine search, jobs), `api/admin.py`.
- `services/home_cache.py` - the whole `GET /home` answer per user, invalidated by session events. List queries use
  `models.list_load()` / `SUMMARY_COLS`; `GET /series` reads `CARD_COLS` (a new series-card field needs its column
  there). `GET /api/admin/badges` reads SQL counts only.
- `api/opds.py` - OPDS 1.2 + PSE (`/opds`, `/opds/key/{key}`) with per-device keys (stored hashed, shown once; a key
  may limit file types); `/odps*` redirects. `api/kosync.py` + `services/kosync.py` - KOReader sync server;
  `api/crosspoint.py` + `services/crosspoint.py` - the CrossPoint Sync API (progress per device, bookmarks,
  clippings, stats). A "home network only" short device password works only from private addresses
  (`services/client_ip.is_lan`), with throttling.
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
  the stored ZIP, offline progress queue); `frontend/public/sw.js` keeps the app shell (HTTPS only).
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
  (`useSettings`, `Toggle`, `NumberSetting`, `reg(key, section)`).
- Shared components: `Modal` (+ async `Confirm`), `Toast` (`useRun()` wraps API calls and shows errors), `Cards`,
  `BulkSelect` + `BulkEditDialog`, `ComicDialogs`, `CoverZoom`, `JobsDock`, `JobTiming`, `DescriptionPanel`,
  `TagGroups`, `OfflineButton`, `ComboInput`, `AuthorLinks`, `SeriesRef`, `ServiceAlerts`, `WebSources`, `FoldedList`.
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

## Gotchas

- **Migrations:** `create_all` only creates missing tables. New columns on existing tables go into
  `app/migrations.py` (`ADD_COLUMNS`, append-only, idempotent); anything more complex needs a real migration step.
- **Ids come back:** tables use a plain INTEGER PRIMARY KEY (no AUTOINCREMENT), so SQLite reuses the highest freed id
  (an emptied trash starts at 1). An image address the browser caches must name its content, not only the id
  (`?v=cover_page-file_mtime`, `trash.cover_version`).
- **SQLite concurrency:** several job threads and the request threads write (WAL, `busy_timeout` 30 s): keep write
  transactions short, commit before slow file work, never wait for `DUMP_LOCK` with a write open. Committing
  thousands of rows in one transaction keeps the database locked for every other writer: commit per item.
- **One process:** the container runs `python -m app.serve`, not uvicorn directly (it owns the HTTP/HTTPS switch and
  the restart). Never add a second uvicorn worker: jobs, caches and the watcher are in-process.
- **PDFium** (pypdfium2) is not thread-safe: use `archive.PDF_LOCK`.
- **Image and unrar:** the Dockerfile installs `unrar` unless built with `--build-arg WITH_UNRAR=0` (it is freeware,
  not free software; its licence allows distribution inside other packages and stays in the image under
  `/usr/share/doc/unrar/`). `.github/workflows/image.yml` builds amd64 + arm64 on a
  `v<VERSION>` tag and pushes to ghcr.io; kepubify is pinned per architecture (`TARGETARCH`). Its actions are pinned
  by major tag (`@v4`); pinning them by commit SHA (with Dependabot updates) is a planned hardening step.
- **RAR:** `bsdtar` (libarchive-tools) is the first choice and extracts pages in one pass; RARLAB `unrar` is the
  FALLBACK only, after bsdtar fails (solid RAR4, old compression); rarfile's tool is pinned to bsdtar
  (`tests/test_rar_unrar.py` checks the order). `unar` returned short pages for some RAR5 archives: never install or use
  it. 7-Zip alone has no RAR codec. unrar quirks: members always go through `-scfl -n@list` (a UTF-8 list file), even a
  single one (a name starting with "@" is read as a list file); `-p-` never asks for a password. Neither tool fails for
  a member it did not find: `RarContainer._check_extracted` and `pages._extract` check the files. Extractor exits for
  no room, memory or permissions are `OSError`s, never an unreadable file. 7z uses py7zr.
- **File names** the app makes are capped in UTF-8 bytes, not characters (`safe_move.fit_name`, 255 minus the sidecar
  suffix).
- **Empty paths:** pydantic-settings turns an empty `RC_*` path into `Path(".")`; optional path settings need the
  "empty is unset" validator in `config.py`.
- **Caches that a raw SQL write bypasses:** `dump_cache` and `home_cache` are invalidated by ORM session events; a
  write that bypasses the ORM must invalidate them.
- **Non-admin users:** comics of the Dump and switched-off libraries answer 404 (`common.readable_by_all`); detail has
  no `path`; `/jobs` is admin-only; `/api/docs` and `/api/openapi.json` need an admin.
- **Signed URLs and keys** are redacted in logs (token paths, `?key=`); keep it so for new ones.
- **Time:** the app log is local time, DB timestamps are UTC.
- **Debugging what happened in the Dump:** there is no log line per accept; the uvicorn access lines
  (`POST /api/dump/apply`), the `FILE` audit lines and the DB (`organize_items`, `comics.added_at`, `jobs`) tell it.
