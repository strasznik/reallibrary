# Developing RealLibrary

Self-hosted comic, manga, e-book, audiobook, video-course, magazine and podcast library (called RealComics until 0.03):
a FastAPI + SQLite backend, a React (Vite) single-page app, shipped as one Docker image. This document is for
contributors: the mission, the layout, the product rules every change must keep, how jobs and locks work, and the
gotchas learned the hard way. The user-facing documents are [`README.md`](../README.md), [`setup.md`](setup.md),
[`settings.md`](settings.md), [`SERVER.md`](SERVER.md) and [`NOW_READING.md`](NOW_READING.md).

A note on words: in the code and comments, "owner" means the person who runs the instance (the administrator), as
opposed to automatic work. Identifiers such as `by_owner`, `OWNER_AI_TYPES`, `acquire_for_owner` or the lock value
`"owner"` mean "decided or requested by a human", never a particular person.

[Architecture](architecture.md) · [Data safety](data-safety.md) · [Jobs](jobs.md) · [Metadata](metadata.md) ·
[AI providers](ai-providers.md) · [Readers](readers.md) · [Deployment](deployment.md) · [Tests](testing.md)

## Mission

Give every item a proper home (good metadata, a great tablet reader, an honest picture of what the user has) without
ever taking anything away from the collection, and without waking hard drives for nothing. Every change is judged by
four questions, in this order:

1. Does it keep the user's files intact (no delete / rename / convert / overwrite without consent)?
2. Does it respect the disk-access budget?
3. Does the user stay in control (the app proposes, the user decides; long work is visible as a job)?
4. Is it comfortable on a tablet and a phone, in English and Polish?

## Repository layout

- `backend/app/` - the FastAPI app ([module maps](architecture.md)). `backend/tests/` - pytest (`conftest.py` points the app at a
  temporary directory). `backend/requirements.in` / `requirements.txt` - pinned dependencies (compiled with uv).
- `frontend/src/` - React 19 + TanStack Query + react-router 8, plain CSS in `styles.css` (colour tokens for light and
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

# frontend (Node 24), from the repository root
cd frontend
npm ci
npm run dev            # http://localhost:5173, proxies /api to :8765
npm run build          # type-check + production build
npm run i18n:check     # every t("...") string has a Polish entry
npm test               # all frontend logic checks

# image, from the repository root
docker build -t reallibrary:local . && docker compose up -d
```

An empty `RC_DATA_DIR` starts the first-run setup wizard; nothing is created or scanned before its Finish.
`python ../scripts/make_sample_library.py /tmp/rc/library` makes a fake library (CBZ/CB7/PDF, TPBs with indicia
pages, manga, e-books, Dump items) to point a dev instance at.

## Testing

See [Test guide](testing.md).

## Versioning and history

- Every user-visible change gets a line in `HISTORY.md` under **Unreleased** in the same commit, in `### Features` (new
  or changed behaviour) or `### Fixes` (something that did not work as it should). A version heading keeps both
  subsections (an empty one is left out). `services/history.py` parses the file for Admin → Gaps after updates → Version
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
- **What an admin tool can undo or change is counted, never cut off in silence:** a log of what was applied answers
  `{total, items}`, takes `before` (an id) and is shown with `components/useLog.tsx` ("Show older"), so every run can
  be undone; a button that acts on many files says the number the server will act on and is loaded with that number
  alone, the list when it is opened (`/api/admin/convertible/count`, the `total` of `/api/admin/missing`).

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
install's overlay in Admin → Files and disks → Own words for file names and tags instead: it is added to the shipped list on
that install only. `source_tags.json` lists edition and content texts ("Deluxe Edition", "Fan Made") under `editions`:
the data file's rules never drop those from a file name; its `patterns` hold quality and format markers and the naming
conventions of families of groups ("... Scans", "Name-Empire"), never one group's or one person's handle.

`book_types_en.json` and `book_types_pl.json` are not name-recognition lists: they are the default of the
`book_types` setting (the list of Admin → Libraries → Book types) for each install language, the same types in the same
order. They have no overlay because the setting itself is each install's own list: once saved it is never replaced,
and books keep their type by name. A change there reaches only installs that never saved their list, so change both
files together and prefer adding a type to renaming one.

`isbn_words.json` says which ISBN printed in a file is the book's own (`services/isbn_pages.py`): the words of an imprint
page in kinds ("published by", "wydawca" and "Verlag" are one kind), the words of adverts, the marks of print editions,
e-books, sets and volumes. Its `_about` explains the notation. A new language's word goes into the kind that says the
same; leave out words that ordinary sentences use, because three kinds on one page make it an imprint page. Add the page
of an invented book, and an advert of one, to the table in `tests/test_isbn_pages.py`.

`word_endings.json` holds the grammatical endings of three letters by which the search knows two forms of a short word
(`services/word_forms.py`: "różane" / "różanych").

`search_number_words.json` holds the words the search box skips in front of a number ("Dune tom 5" asks for the same volume as
"Dune 5"), `search_skip_words.json` the little words it does not look for ("the", "and"). Leave out words that change
what is meant ("annual", "omnibus") or that names turn on ("of", "no"); add a row to `tests/test_search_index.py`.

`article_banner_words.json` holds the words in class names and ids of consent banners, `article_extra_words.json` those
of the boxes a page puts around its text ("related", "newsletter"); saving a page leaves such boxes out. A word belongs
there only when an article's own text never sits in a box of that name; add a page to `tests/test_article_shape.py`.

`collection_lines.json` holds the lines of collected editions that are paperbacks however thick they are ("Epic
Collection"). A line belongs there when its books regularly pass 450 pages and are sold as paperbacks; leave out words
that ordinary series names use.

`edition_words.json` holds the words that say which edition of a work a name is: `collection` ("Omnibus") marks a tag as
an edition, `behind` ("Classic", "Master") says so only after a name. A plain-word universe is read in front of both
("Invincible Compendium"). Leave out words that also belong to names.

`genre_names.json` holds the English and Polish names of one genre per entry, the main name of each language first (the
starter genres use the same names: a test ties them together). A library that uses several names of an entry gets them
as a merge to confirm. Only names that mean the same: "Crime" and "Kryminał", not "Crime" and "Thriller".

`video_words.json` holds what the video course rules know (`services/video_names.py`, `services/video_sub_files.py`):
course platforms, the words that make a numbered folder a chapter ("Section 2"), the names of folders with exercise
files and with subtitles, and languages in their own spelling. A platform is a place that publishes courses of many
teachers, never one teacher or channel. A chapter word must not be a word that courses are named after. Add a row to
`tests/test_video_names.py` for a name that should and one that should not be caught.

`volume_words.json` holds the words and signs for "volume" and "chapter" in other languages and scripts
(`services/volume_words.py`). A word that is also a word of titles ("Band", "Tome") goes into `ordinary` with the places
where it counts all the same. Add rows to `backend/tests/fixtures/volume_words.tsv` for a name the word should be read in
and for titles it must not change.

### Names of people

`given_names.json`, `author_words.json` and `junk_titles.json` help to read the authors and titles of books
(`services/person_names.py`, `services/book_readings.py`). `given_names.json` holds given names in general use, with two
marks: `surnames` (the word is a common family name too: "Thomas"; it never turns a name round) and `words` (an ordinary
word too: "Hope"; it is no person inside a title). Add names of a language the list covers poorly, never a person.
`author_words.json` holds the words around names (placeholders such as "Unknown author", computer accounts, collectives,
degrees), `junk_titles.json` the titles programs write into files. They have no overlay: a wrong author is corrected on
the book itself. Add a row to the tables of `tests/test_person_names.py` or `tests/test_book_readings.py` for what a new
word should and should not change.

`release_markers.json` holds the words that say how a file was made ("Digital", "c2c", "Fixed"), so that the last bracket
of a name that says something else is its release tag (`services/release_tags.py`). General words only: never a group's
or a person's name, an install learns those from its own files.

`number_words.json` holds the numbers that book titles and file names write as words ("Book Two", "część druga"): the
words that stand next to such a number (`units`) and the words per number, in any language. A number word counts only
next to a unit, so a common word ("first") does no harm; a unit must not be an ordinary word in front of a number.

### Magazine titles

`magazine_titles.json` holds the periodicals the Dump knows (`services/magazines.py`). A title there needs an issue
number or a cover date after it. `"specials": true` goes further: every name that begins with the title is a magazine,
so set it only for a title that publishes bookazines under its own name and starts no book ("Retro Gamer"). Leave out
common words ("Edge") and titles that begin books ("... Guide to ..."). `codes` are the short codes some publishers put
on their files; `publishers` are companies that publish periodicals and almost no books or comics. Add a row to the
table in `tests/test_magazine_names.py` for what a new title should and should not catch.

### Words of magazine names

`magazine_words.json` holds the words an issue's file name is read by, one block per language: months and seasons, what
stands before an issue number ("nr", "Heft"), weekdays, the words of specials, what a periodical calls itself. The
reader (`services/magazine_facts.py`) knows no language of its own, so a new language is one more block. Leave out a form
that is also a common word of titles; write a one-letter word with its dot ("č."), then it counts only with it. Add rows to
`tests/fixtures/magazine_names.txt` (name, title, number, year, month; invented titles) for every habit the change is for,
and run `tests/test_magazine_habits.py`: the rows of the other languages must stay as they are.


### Languages

`languages.json` holds the words the app tells a file's language by (`services/language.py`); its `_about` explains
every part. What decides whether a word belongs there:

- `names` are codes and names that label a file ("[ENG]", "Example 012 GERMAN"). One that is also a word or a part of
  names ("raw", "por", "chi") goes into `in_brackets` too, so that it counts only there. A name in the middle of a
  title is what the book is about and is never read as a label.
- `common` are small words of running text. Add only words that no neighbouring language shares: a Czech or Croatian
  text must not come out as Polish. `tests/test_language.py` has made-up sentences for that.
- `publishers`, `publisher_words`, `countries` and `isbn_groups` are evidence for a language other than English. English
  ones are only a guess (`publishers.en`, `isbn_guess`), because translations often keep the original's metadata.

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
   made (Merge on the Publishers page), a spelling merge and a book publisher name picked in Admin -> Tools ->
   Publisher names win over the list, also for the list's other spellings of that publisher.
2. A value of `non_publishers.json` ("Unknown", "[s.n.]", "Independently published", "CreateSpace", a shop) means
   no publisher. Self-publishing and print-on-demand services count as none on purpose: as a publisher they would put
   unrelated books of many authors under one name. So does a login name ("reader0427").
3. A text naming two companies the list knows ("Marvel Comics / Dynamite Entertainment") becomes the first one: an
   item has one publisher (`Comic.publisher_name`, `OrganizeItem.publisher`, `Series.publisher_id`, the
   `{publisher}` folder), and the company named first leads the edition. A text whose parts are not all listed stays
   whole ("Smith & Sons"). "Company - Imprint" and "Company (Imprint)" are the imprint when the list has it under that
   company ("Scholastic - Graphix" is Graphix), else the company ("Image - Example Studio" is Image).
4. A legal form at the end goes; a spelling of the list becomes its name. Generic words are never taken off a name the
   list does not know ("DC Books", "Image Books" and "Marvel Press" are other companies).
5. If the library already writes that publisher another way (another of its spellings, no row of the list's name
   yet), new items keep the library's spelling, so one publisher's comics never end up in two folders.
6. A library file that sits in a folder named with one of the publisher's spellings keeps its own name
   (`assign_series` passes the file's folders): a library pointed at an existing `<Publisher>/<Series>/` tree keeps
   the folder's spelling from the first scan, and a Dump volume filed with its series (which takes the publisher of the
   run it joins, `organizer.run_publisher`) keeps it on accept, also when the list's name is another publisher row here.

Existing names are never rewritten on upgrade: Admin -> Tools -> Publisher names proposes the list's names (book
publishers under "Merges to approve", rule "the shared publisher list", applied and undone like the other merges;
comic publishers under "Comic publishers in the shared list", where a click queues the publisher merge, which may move
files). Values that are no publisher or name two, and publishers that contradict the file name, the language, ComicVine
or the run, are offered in Admin -> Tools -> Corrections (`services/publisher_corrections.py`). A fresh install uses the
list from the first file, except for the publisher folders it finds (rule 6).

An install adds its own spellings in Admin -> Files and disks -> Own words for file names and tags -> "Publisher spellings",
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
path upgrades an automatic link it touches, an automatic path never downgrades a manual one. A merge stays inside one
kind: a universe tag never becomes a character or a genre of the name (`tag_merge.MIXED`), and the AI looks for
duplicates in one kind at a time. A merged name counts for its kind only (`tag_merge.aliases(db, kind)`; an entry of an
older version, stored without a kind, for every kind). A merge (`tag_merge.merge`) gives the kept tag `manual` when any merged tag link was
manual, else `auto`; `TagMergeEntry.source` and `TagCleanupChange.source` keep each removed link's source so the undos put it back as it was. The sidecar lists the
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
yet) a tag naming no universe (`book_types.has_themes`), so it is not asked again. An automatic genre takes the
spelling the library uses already ("fantasy" -> "Fantasy", `genre_names.spelling`); "Tidy tags" joins genres that differ
only in case, but for those of an item whose genres the user edited, and offers several names of one genre ("History",
"Historia") as merges. The user confirms those.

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
  `extras/<kind>-<id>/`). The database gives a freed id again: whatever is kept under an id without a foreign key (these
  folders, `own_places`, `variant_covers`, the comics of reading plans) is let go with its row by `services/left_behind.py`,
  also when a library is removed; a new one goes there too. Metadata there follows tags and file names before folder hints (no publisher from a folder;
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
  the trash folder, and never delete files anywhere else. An audiobook, course, podcast, article or saved video whose
  library was removed from the app has no row left: its files go back to where they came from when a library holds that
  place again, and a scan makes the row (`trash.put_files_back`). Ids come back after a delete: a row added after the
  item went to the trash is another item.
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
  the `proposals` table; Admin → Gaps after updates lists them and only "Apply" writes them. AI endpoints only return suggestions;
  the UI applies ticked fields. Two deliberate exceptions. **Filling new items:** what Admin → Metadata and AI →
  "Automatic filling of new items" switches on (the AI, ComicVine, the ISBN lookup) writes into the empty, unlocked
  fields of NEW library items without a question; for a book the AI also replaces a title, an author or a series that is
  only a guess from the file name. It never changes what a user typed, nor items that were filled before. The setup
  wizard asks about the AI's part (`auto_ai_fill`, preselected), and the texts there and in the README say that it
  writes by itself and that every new file is a request. **MCP**, the maintainer's decision of 1.7: an AI client
  connected through it (below, "AI never applies anything by itself") applies its changes directly.
- **Files first, ComicVine second.** Metadata priority, low to high: folders → file name → ComicInfo.xml (a book: its
  own metadata, then the `metadata.opf` beside it) → sidecar →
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
  silently re-scanning or re-matching. Admins see it in Admin → Gaps after updates; nothing runs until they press "Fill in". A
  task that takes hours goes into `jobs.LONG_JOBS` (tier 4): at tier 3 it would hold the scans and lookups.
- **A better rule offers its corrections.** When a rule reads names, numbers, titles or people better, items filed
  before keep what the old rule stored. The rule's module registers a kind of correction next to it instead of rewriting
  the library: `corrections.register(Kind(key, label, hint, propose))`, its name in `corrections.PROVIDERS`, the Polish
  words for the label, the hint and the reasons in `pl.ts`. `propose(db)` reads the database only (no file, no
  network, no AI) and yields a `Fix` per item: the stored value, the value of today's rule, a short reason, `sure=False`
  when a person should look first. Linear time: it goes through the whole library (`corrections.in_portions`). The
  administrator sees them in Admin → Tools → "Corrections" (after an update also in Admin → Gaps after updates); nothing is
  written until they apply it, a field they set by hand is never ticked, every run can be undone, what they leave alone
  is not offered again. Plain columns need nothing more (`services/correction_writes.py` writes them as the editors
  do); links and other tables need the kind's own `current`, `apply` and `undo`.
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
  Dump frame, which then shows an Undo - a value the user typed there before the click stays and is listed,
  `ai_frames.keep_typed` -, and except the automatic filling of new items described under "Proposals, not
  automation"). Keys never leave the server (`has_key`/`key_hint`). One deliberate exception,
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
- **Offline reading** works over plain HTTP (IndexedDB); a copy opens only for the user who downloaded it
  (`copyOwners.ts`) and only when the server does not answer (`patience.serverGone`), never on a refusal; progress made offline (or refused by a server that is
  down, restarting or signed the user out) is queued per user, sent later with its age in seconds, stored under the time
  it was read, and the server keeps the newer state. Anything the reader needs offline comes from the stored record.
- **File names are kept** when filing Dump → library (setting `rename_files`, default off); only the folder comes from
  the template.
- **Search links** are plain user-configured links. Built-in defaults stay limited to metadata sites (ComicVine,
  AniList). Do not hardcode other third-party sites, and do not add scraping or download integrations (saved
  articles are the one exception, see below).
- **Series catalogue plugins** are optional external services, separate from search links. An administrator
  can send a comic or manga title and number ranges to a configured service on demand. The app accepts listing metadata
  and links on the configured site only. No plugin code runs inside the app. See [the protocol](series-plugins.md).
- **No telemetry.** External calls exist only for features the user switched on, with the user's own keys. One
  deliberate exception, the maintainer's decision of 1.3: the new-version notice (`services/update_check.py`) asks
  GitHub's public API for the app's version tags once a day, on by default (setting `update_check`). It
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
  (`ENOUGH`, `LEAD`; one point more for a run the library holds no file of, `UNSEEN`). A single issue joins the
  series that holds the issues next to it (`_neighbours`: the same years, no copy of its number from another year),
  else the run that could have reached its number in its year. The runs of a title are the library's series and the cached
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
    picks one (`run_choice`: `s:<series id>` / `y:<start year>`) or types a start year. The last edit wins: another
    series name or library typed later drops the pick (`run_match.forget_choice`). `POST /dump/apply` leaves
    such files out (`{"uncertain": n}`) and `apply_item` refuses them (`run_match.CHOOSE`). A collected list that has
    not been read yet is a reason to ask when several runs are candidates.
  - *Nothing to say* (one known run and nothing against it, the first files of a title, or a question with one
    answer, `run_match._nothing_to_choose`): the older rules below file it.
  - *What the card showed* (`organizer.shown_stamp`): every card carries a mark of the values an accept files; the page
    sends it back with the accept (`shown`), and a file whose proposal a background job changed since stays in the Dump
    (`{"changed": [ids]}`) with a note on its card. The user's own edit drops the marks until the next list,
    also those of an accept waiting for its undo (a value typed right before the click is saved after it;
    `frontend/src/dumpShown.ts`); a file without a mark is not compared.
  - *The accept check* (`series_match.check`, `run_match.before_accept`): the answer is asked again against the
    library as it is now; a run the file cannot belong to raises `RunMismatch` unless the user confirmed "accept
    anyway" (`allow_runs`); what merely speaks against the run is a warning on the card. A decided run that changed
    since the proposal is refused once (`run_match.CHANGED`). What the same accept made itself is no such change:
    the files of a new monthly dated next year follow its #1 into the series that accept started
    (`before_accept(filed=...)`), and the earliest file of an accept is filed first (`run_match.filing_order`), so a new
    series gets its first issue's year whatever order the list had.
  - *A failed accept* (`OrganizeItem.status == "error"`) keeps its reason on the card through every re-proposal
    (`organizer._keep_reason`) until the user changes the proposal or accepts again. Reasons that are asked anew each
    time (a copy in the library, an unconfirmed book, a ZIP not unpacked) go as soon as they no longer hold.
  - *A match on ComicVine* made by hand on a card replaces what was typed there before, for the fields ComicVine
    gives (`organizer.follow_match`); written under `DUMP_LOCK` on the comic as it is after ComicVine answered.
- **Membership is durable.** An edition filed into a run whose name is not its own takes the run's name as
  `Comic.series_name` and keeps its own as `Comic.edition_line` (shown on its card and page). A later scan, match
  or sidecar that reads the line name again does not take it out: `library._assign_series` keeps a comic with an
  `edition_line` in its run's series and restores the run's name (`run_match.stays_in_run`). Only the user's
  actions move it. The line is written to the sidecar (only when set) and read back by a scan; "Back to the Dump"
  gives the comic its line's name again.
- **The run picker**: `GET /api/suggest/series` returns one row per series (id, name, years, issues and editions),
  so two runs of one name are two options; the editors send the picked `series_id` and the Dump card stores it as
  the proposal's `run_choice` (`frontend/src/seriesRuns.ts`, `ComboInput`).
- **What a book collects names its run** (`services/contents.py`, plain records like the matcher): "Example Hero: The
  Long Night" that reprints "Example Hero (1974) #12-17" belongs to that run, although no series has the book's name.
  The matcher looks among the runs of the file's own title only; this module takes the title most listed issues come from
  (`main_title`: a known title, a misread one is matched to a known spelling or to the book's own name; a title nobody
  knows only when the list names its year too, and then never without a question) and asks the matcher as if the book
  had that title. *Sure* needs all of: the list names one run year, something else confirms that run (the library,
  ComicVine, other books' lists, or a book of its first issues printed when they came out), the book's name begins with
  the run's title, a clear majority, no second character in the name. No answer at all: two years for one title, a past
  year ComicVine has no run for, single issues picked from many years, a book whose own name is a run's title, lines that
  follow a character's whole history (`LINES`). The volumes of a line are asked together (`lines`): split lines are
  never sure, a volume without a readable list follows two others.
  - *Dump* (`run_match.by_contents`): a sure answer is the proposal (the series takes the run's title, the book's name
    stays as its line); an unsure one is a line on the card with "File it there" (`run_choice` "c"). Not asked when the
    library has a series of the book's own name; only shown when the user typed the series.
  - *Series report*: unsure answers are groups of their own, so the certain group of the same run stays certain. A book
    in a series the user decided is offered with `by_hand` when its own list names another run.
  - *Two runs a year apart* (`contents.two_runs`): ComicVine lists both, or several books' lists name each.
- **Where the lists come from.** `services/collected_text.py` reads a list from a page's text and scores it; the best
  page of the file wins (`collected.find_in_file`: the PDF text, else OCR of the first and last pages, else the names of
  the pages, else a closer look at three pages in enlarged parts). `services/page_contents.py` reads the names of the
  pages: "Example Hero 012-003.jpg" is a page of #12. `services/collected_names.py` compares the titles of a list with
  the names the book has in the library (`own`): it mends a cut or misspelt title and tells a list of this book from an
  advert for another. The page texts are kept (`contents_texts`, `services/contents_text.py`): after a change of the
  reader raise `collected_text.VERSION`, and Admin -> Gaps after updates offers the job `contents_reread`, which opens a file only
  when its texts are not kept yet, or when only a passage is kept and it was cut short (`_is_cut`) or its list is no
  longer certain. OCR takes nearly all of its time:
  `services/ocr.py` starts tesseract on one thread with a low priority, and an English book is read with English alone.
- **Fan-made collections** (`services/fan_made.py`, known by a word in the name, nothing stored) are filed in the run they
  reprint like a published book, but their year is no printing's (`Rec.year` is empty), they are numbered apart from the
  published books of the series, they are no duplicate or better version of one, no ISBN is read from their pages and
  ComicVine is asked only on request.
- **One title, two spellings.** `series_names.joined_key` drops "and", "&", "+" and "the": a Dump proposal takes the
  spelling of the library's only series of that title (`library_spelling`), and the report offers series that differ only
  so, with one start year, as one ("check first"). The stored keys (`series_key`) stay as they are.
- **The series consistency report** (`services/series_report.py`, Admin -> Tools -> "Series and their runs", job
  `series_report`): on request and from the database only, it takes the files whose run is certain as a clean
  reference, asks the matcher about the rest and lists where the library differs as groups with one target each:
  MERGE, MOVE, NEW SERIES, BACK TO DUMP, CHECK SERIES RUN. Nothing is applied by itself; an accepted group changes
  the database only (folders follow at the next "Tidy up folders"), is logged (`SeriesFix`) and can be undone;
  Back to the Dump uses the `back_to_dump` job. What a user decided is only listed (a book whose own list names another run: offered with `by_hand`): merged or pinned series, a start
  year typed in the Dump or set on a series, a run picked among the candidates on a Dump card, a series name set in
  the editor, an applied run check. A series name
  typed on a Dump card is *not* a run decision (it says what the edition is called): such files are part of the
  proposals and the typed name stays as their line name.
- **One title and one start year is one series.** A single issue filed as "a series of its own"
  (`organizer.own_series`) joins the series of that title and year when that series can hold its number; only an
  issue it cannot hold gets the next key (`name@year-2`). The report finds runs already stored as several such series
  (`series_report._same_run`) and proposes a merge: "certain" for single issues whose number and date fit the run,
  "check first" for editions alone (a book's year may be its printing's) and for a date that denies the start year;
  a series that shows a year most of its files deny takes nothing in. A start-year lock alone does not keep a piece out (every piece
  carries the same year), while a pinned name, a merge, an applied run check, a file filed by hand, another ComicVine
  volume or a clashing number does.
- The benchmark `scripts/series_bench` (synthetic libraries with a known answer) scores the app's own Dump path and
  the matcher; run it after any change to the matcher's rules.

#### Titles: the level above the runs

A library of collected editions has thousands of runs, most holding one book. The Titles layout (comic libraries, their
first layout; `GET /api/titles`, `GET /api/series?title=<key>`) shows one card per character or title and lists its
series in three parts: runs, collection lines, single books. `services/title_groups.py` works the groups out from the
database (series names, file titles, collected lists; kept in memory per library until a series or a comic changes).
It is a view only: it changes no series and moves no file, so its rules may guess where the run matcher may not.
A series can be in several groups. The user's choice (`Series.title_group`, the series editor) stands alone.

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
  the issue's numbering (`api.common.numbering`, which other issues may join): the reading order, "next", the missing-number lists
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
- A manga is one numbering whatever its years: in a manga library a file joins the one series of its name, a chapter
  published after the last volume and a volume printed again years later (another version of that volume) too. Another
  series starts only for another work of the same title: file and series matched to two ComicVine volumes, and the
  number already there from the other one (`library._another_work`).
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
- A series that goes and may come back (a merge, an accepted group of the series report, the trash, a correction or a
  book's new name that empties it: `series_row.whole`, `series_row.bring_back`) is stored whole
  (`services/series_row.py`: every column, read from the table) with its places in the users' favourites and read-later
  queues (`queue.series_places`, `queue.give_places`). Never list its columns by hand.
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
comics out of a merged series, and the split/join hints do not show on it. It also covers the files that come later
(`services/merged_names.py`): a file named like the merged series goes to the target while the merge is active, when the
years fit the merged series as they would between runs of one name; it is then one of the merge's comics, so the undo
gives it back. The Dump proposes the target and says why. A series name typed on a comic and a start year typed in the
Dump are the user's own and win. A ComicVine match of one of its comics gives
a series the user merged or named no other start year, and a merged one no volume either (`series_rules.merged`; a
renamed series still gets its first link): the issue count and an empty description are only filled from the volume the
series itself is linked to. A description the user cleared stays empty (`wants_description`: every automatic writer
asks it); only the user's own "Describe" writes one again. Start years are never changed by themselves: `GET /series/{id}` sends a `year_hint` and the
page offers "Set start year to YYYY".

Series keys never change by themselves. When the rule of `series_key` changes, a migration brings the stored keys over
(`migrations._doctor_keys`, `_masterworks_keys`, `_letter_keys`): `series.key`, and with it every key kept elsewhere -
the rows an undo makes a series from, the renames, the magazines kept apart, the answers about creative runs
(`services/stored_keys.py`). A new place that stores a series key belongs there.

A series id is never given twice (`services/series_ids.py`, a `before_insert` hook): run checks, merges, report groups,
renames and variant covers keep ids without a foreign key, and SQLite would give the id of a removed newest series to
the next one. An undo brings a series back under its own id.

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
Audiobooks/Videos). It reads paths only; a PDF it leaves as "comic" or "artbook" (Dump root or a series folder, not its
extras) gets `text_pdf.verdict`: first the stored catalogue records of its ISBN (`isbn_cache`, filled only by
the user's ISBN lookup; comic/graphic novel/manga subjects say comic or manga, other subjects say book, an ISBN alone
says nothing), else its pages (`text_pdf.book_sign`), sampled when the scanner opens it (a few pages spread over the
file, median characters and image objects in `comics.pdf_page_chars` / `pdf_page_images`, how much of the page its
pictures cover and, without text, how white and how coloured it is under "look" in `comics.kind_votes_json`). A
magazine issue's name is asked first; then a book is: `TEXT_PAGE_CHARS` characters or more, whatever pictures lie
between them; `SOME_TEXT` or more when no picture fills the page (a scanned comic with recognised lettering has text
over a picture of the whole page); (almost) no text but a book shop's or book archive's file name (`store_name`); or
(almost) no text and white pages without colour (a scanned book; the pages are drawn small from the PDF that is open
anyway). A file read by an older version has no "look": those rules skip it until it is read again. A book verdict is read as a book and proposed for Books, with the
reason on the Dump card; other scanned PDFs stay comics, library files are never sampled, and the user's library or format
choice on the card wins (`text_pdf.follow_format`; a heuristic, so no "confirm the book" question, unlike
`organizer.evident_book`). The ISBN lookup re-proposes a Dump file whenever it found a record.

**One evidence model for the Dump's kind (1.4, `services/kind_evidence.py`).** Every source votes on what a Dump file
is (`Vote(source, kind, strength, reason)`), and the sources run whatever the current guess is, so they check each
other. Strong votes, each enough alone: ComicVine (the file is linked to a ComicVine issue or volume; or the search of
a book-looking file found a volume of its name that its publisher or an issue of its number and year confirms: a name
alone is weak, novels and their comic adaptations share titles), the ISBN's catalogue record with a category (a
"book" is weak for a comic archive and next to artbook words: catalogues often file collected comics under their genre
only and have no word for an artbook), the AI's answer
from `AI_STRONG` confidence. Weak votes (chips only, they decide what 1.3 decided): a PDF's pages, the file type,
the hint folder, artbook and magazine names, and *grey pages* (`FILE_GREY`: an archive named as a volume, 140 to 260
pages, no colour on three inside pages, read with the cover). Black and white comics look like manga, so grey pages
alone only put "manga?" and a button on the card; together with a second sign that is weak on its own (the AI unsure,
a ComicVine series of the name only, a release tag) they count as a strong vote, unless a strong vote speaks already.
The *release tag* (`services/release_tags.py`) is the last bracket of a file name that says who made the file; when at
least `MIN_FILES` files of other series in the user's own Comics and Manga libraries end in it and `MANGA_SHARE` of them
are manga, it is a sign of a manga, and the card names the numbers. The app ships no tag of anybody: a fresh install
learns only from what its user files. `combine`: strong votes that agree decide, the certainty is how many of
the three strong sources agree (comic and manga agree; manga wins when one says it); strong votes of different kinds
are a conflict: nothing is decided, the proposal keeps the library it has (`organizer.propose`), an EPUB is then no
evident book (`organizer.evident_book`), and the card offers the kinds as buttons (an ordinary library edit). Votes
decide only where `applies` (a Dump file outside the hint folders and a series folder's extras, a PDF, EPUB or comic
archive, no format the user locked), and artbook words ("The Art of ...") decide where no strong vote does; hint folders, book-only file types and the user's library or
format choice keep their priority, and the card hides the chips once the user chose. The network sources store their
answers first: the ISBN lookup asks every Dump file with an ISBN (a file not proposed as a book only for its records,
`isbn_lookup.kind_only`: nothing filled, `Comic.isbn_lookup` untouched), the job `dump_kind_check` (AI lane, hourly
from the scheduler, `Comic.kind_checked`) searches ComicVine for a book-looking file only when the other votes leave it
open or argue (a capped number per run, through the client's budget, pauses and cache, nothing applied to the file)
and then asks the AI by the setting `ai_kind_vote` (always / unsure, the default: only where a doubt is left,
`asks_when_unsure`: the votes argue, one strong source and the file's pages contradict each other, the pages of a PDF or
an EPUB are pictures, or a volume has a manga's grey pages; one question per series of the Dump, and never about a novel
full of text or a plain comic archive / click / off; the setting alone decides, with a provider; a daily
cap for the background questions and "Pause background work", no file read, no cover). A new vote re-proposes the file,
and the series' other files when it moved to another library. This changes 0.28's "books never use
ComicVine" for one thing only: a search by name to tell a book-looking Dump file from a comic.
Artbook words ("art of") do not count in a name with an issue number (`scanner.artbook_name`). A `.pdb` in the Dump is
a file for the app only with a Palm book's header (`books.palm_book`): programs' debug symbols have the same file type.

**Chapters, volumes and files of several.** A name that says "chapter" (`ParsedName.number_kind`) is a single issue
however long it is: a webtoon's chapter has more than a hundred image slices. A file that holds a range ("c001-010",
"v01-03") keeps both ends: `Comic.number` is the first, `Comic.number_last` the last (`services/number_range.py`; shown
as "1–10", also typed that way). Rules that ask which numbers the collection has read the whole range (missing numbers,
coverage, new volumes), rules that ask whether two files are one book compare both ends (versions, duplicates,
replacing). "v01-03" of a manga is still the format `manga`; an edition that binds several volumes ("3-in-1", a "Deluxe"
as thick as an omnibus) is `omnibus`. A series with numbered volumes and chapters misses no chapter before the first one
owned (the volumes hold them), and ComicVine's list of volumes is compared with the volumes only.

**Reading direction.** `services/reading_direction.py`: the user's choice, then ComicInfo `<Manga>` ("YesAndRightToLeft"
or "No"), then a webtoon (the word in the file name or the ComicInfo, or pages that are tall strips in most of the
file), then the library's default. What the file says is kept in `Comic.file_direction`.

**Titles.** A title that only repeats the number ("v01", "Volume 4") is not taken from a file or from ComicVine
(`volume_words.repeats_number`).

**What makes a manga (`library.looks_like_manga`).** The folder Dump/Manga, "Manga: Yes" or right-to-left pages in the
ComicInfo.xml, a "manga" tag, a comic archive's Japanese or Korean name or "(Manga)" in it (`kind_evidence.manga_name`),
or a publisher of manga only (`kind_evidence.manga_publisher`: the setting `manga_publishers`, or an entry of the shared
publisher list whose only kind is manga; a house that has comics too says nothing). A publisher found later in the
background counts as well (`organizer._found_manga_publisher`). The reading direction and the format the app itself gives
such a file are a result, never evidence: `library.read_as_manga` notes them and `forget_manga` takes them back when the
file is proposed again and nothing says manga any more; the user's own (locked) direction stays.

**Whose series leads a file (`organizer.series_lead`).** A library series of the same name sets the library of a Dump
file only within its family of kinds (`_lead_kinds`: comics and manga, books and artbooks, magazines alone; an artbook
name follows a series of any of the first two; Artbooks never lead a numbered issue), and not when a strong vote that can
tell the two kinds apart says otherwise (`kind_evidence.denies`), unless its ComicVine volume or publisher is the file's
too. A sibling in the Dump leads to Manga only by its own evidence. The user's edit of a sibling wins over all of it.

**Audio and video outside their folders.** Only `Dump/Audiobooks`, `Dump/Videos` and `Dump/Podcasts` are read for them. A
Dump scan counts such files elsewhere while it walks the folder (`services/dump_strays.py`), and the Dump page says how
many there are and where they belong; nothing is moved.

**Omnibus or TPB.** From `OMNIBUS_MIN_PAGES` pages a file without a format word is an omnibus, except in the lines of
thick paperbacks (`collection_lines.json`, `formats.collection_line`): a TPB. The library series' most common format
fills in what a Dump file does not say itself (`organizer.series_lead`, `keeps_own_format`), but never "omnibus" for a
shorter volume or such a line: one thick book used to make its series omnibuses, and then every volume accepted later.
A format the user picks for one file of a title still reaches the others. `models.KIND_FORMATS` lists the formats per kind; `COLLECTED_FORMATS` (tpb, omnibus: issues
inside → OCR, coverage) vs `VOLUME_FORMATS` (+ manga). `NO_COMICVINE_KINDS` = artbook, book, audiobook, video,
magazine. Libraries can be switched off (`Library.enabled`: hidden everywhere, not scanned, not watched, not a Dump
target); the Dump cannot. Dump files proposed for a library that is switched off, made in-place or removed get a new
proposal (`organizer.dump_files_for`), a library picked on a card by hand included, and an accept that still names one
that is off is refused (`organizer.LIBRARY_OFF`). A kind switch to or from `book` forces a rescan.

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

See [Background work and file locking](jobs.md).

## Backend map

See [Application architecture](architecture.md).

## Frontend map

See [Frontend map](architecture.md#frontend-map).

## Gotchas

- **Migrations:** `create_all` only creates missing tables. New columns on existing tables go into
  `app/migrations.py` (`ADD_COLUMNS`, append-only, idempotent); anything more complex needs a real migration step.
  The server answers only after them, at every start. A repair of rows an older version may write again in between runs
  at every start and finds them by an index instead of reading every comic (`ix_comics_start`, its condition is
  `models.LOOKED_AT_AT_START`; a changed condition needs a new index name; `test_start_reads_little.py`).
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
  `v<VERSION>` tag and pushes to ghcr.io; kepubify is pinned per architecture (`TARGETARCH`). The actions of
  every workflow are pinned by commit SHA; Dependabot proposes the updates.
- **RAR:** `bsdtar` (libarchive-tools) is the first choice and extracts pages in one pass; RARLAB `unrar` is the
  FALLBACK only, after bsdtar fails (solid RAR4, old compression); rarfile's tool is pinned to bsdtar
  (`tests/test_rar_unrar.py` checks the order). `unar` returned short pages for some RAR5 archives: never install or use
  it. 7-Zip alone has no RAR codec. unrar quirks: members always go through `-scfl -n@list` (a UTF-8 list file), even a
  single one (a name starting with "@" is read as a list file); `-p-` never asks for a password. Neither tool fails for
  a member it did not find: `RarContainer._check_extracted` and `pages._extract` check the files. A damaged member fails
  the whole extraction (a conversion must copy every page or none), except for a caller that passes `damaged` and goes
  on without it (reading). Extractor exits for no room, memory or permissions are `OSError`s, never an unreadable file. 7z uses py7zr.
- **File names** the app makes are capped in UTF-8 bytes, not characters (`safe_move.fit_name`, 255 minus the sidecar
  suffix).
- **Empty paths:** pydantic-settings turns an empty `RC_*` path into `Path(".")`; optional path settings need the
  "empty is unset" validator in `config.py`.
- **No database connection while bytes go out** (`db.ReleaseDb`): the sessions of `get_db` are closed when the answer
  begins, or a few downloads over slow lines leave no connection for anybody else. A route that streams reads all it
  needs from the database before it returns; a generator that needs more opens its own short session
  (`test_downloads_db.py`).
- **Caches that a raw SQL write bypasses:** `dump_cache` and `home_cache` are invalidated by ORM session events; a
  write that bypasses the ORM must invalidate them. `services/unchanged.py` (the numbers of the admin pages) needs
  nothing: it asks SQLite whether anybody committed.
- **Non-admin users:** the Dump and switched-off libraries, their series and items answer 404
  (`common.open_library`, `common.readable_by_all`), and lists leave out names that exist only there; an item's detail
  and an error text have no path (`pages.shown_error`); `/jobs` is admin-only; `/api/docs` and `/api/openapi.json`
  need an admin.
- **Signed URLs and keys** are redacted in logs (token paths, `?key=`); keep it so for new ones.
- **Time:** the app log is local time, DB timestamps are UTC.
- **Debugging what happened in the Dump:** there is no log line per accept; the uvicorn access lines
  (`POST /api/dump/apply`), the `FILE` audit lines and the DB (`organize_items`, `comics.added_at`, `jobs`) tell it.
