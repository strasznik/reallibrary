# CLAUDE.md - RealLibrary

Guide for AI coding agents working on this repository. Human contributors: the same rules apply.

## What this is

RealLibrary is a self-hosted library and reader for comics, manga, e-books, audiobooks, video courses and magazines:
a FastAPI + SQLite backend (`backend/app/`), a React + Vite single-page app (`frontend/src/`), shipped as one Docker
image. It is built for home servers with hard drives and is careful with every file the user owns. Licence:
GPL-3.0-or-later.

## Open source: check before you commit or push

This repository is public, and everything pushed to it (code, tests, docs, commit messages) stays public for good:
history cannot be cleaned without breaking every clone.

- **Before every commit**, read the staged diff (`git diff --cached`) for secrets: API keys, tokens, passwords, `.env`
  content, private keys, signed URLs. A secret scanner in a pre-commit hook (e.g. gitleaks) is the safety net, not the
  review. Never bypass it with `--no-verify`.
- **Before every push**, review exactly what goes out (`git log -p origin/<branch>..HEAD`) for secrets and for private
  details of your own setup: internal addresses and host names, personal domains and paths, account names, personal
  data, names or numbers from a real collection. Tests and examples use invented or public-domain data.
- Do not push to `main` or create release tags as part of a feature change: work collects on `next` and is released
  from there.

## Stay within the app's purpose

Before building a change, check it against the *Mission* and *Product rules* in `docs/DEVELOPMENT.md` and the
Conventions below. If a request goes against them (downloading library content, scraping, telemetry, changing or
removing the user's files without consent, new periodic disk scans, the app deciding instead of the user), say so
before writing code: name the rule, the risk and an alternative that fits, and let the maintainer decide. A deliberate
change of purpose is recorded in those documents in the same change.

## Read first

- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) - mission, layout, product rules, jobs and locks, backend and frontend
  maps, gotchas. Read the *Product rules* and [Jobs, lanes and locks](docs/jobs.md) before changing behaviour.
- [`docs/settings.md`](docs/settings.md) (every setting), [`docs/setup.md`](docs/setup.md) (the first-run wizard),
  [`dev/README.md`](dev/README.md) (the placeholder DEV environment).

Use the [topic index](AGENTS.md) for data safety, deployment and the module guides. Every commit uses the identity in
[Commit identity](AGENTS.md#commit-identity); check it before each commit and push.

## Tests and checks

```bash
backend/.venv/bin/python scripts/check_environment.py              # installed dependencies
cd backend && .venv/bin/python -m pytest -q tests/test_<area>.py   # targeted while iterating
cd backend && .venv/bin/python -m pytest -q                         # the whole suite before you finish (long)
cd frontend && npm run build && npm run i18n:check                  # type-check, build, Polish entries
cd frontend && npm test                                            # all frontend logic checks
```

Never run `scripts/smoke_api.py` or `scripts/ui_smoke.py` against a real library: they upload, edit, trash and restore
files. Use the sample library (`scripts/make_sample_library.py`) or the DEV environment.

## Conventions

- **English in the repo:** code, comments, docs, API messages, commit messages.
- **Every user-visible UI string** goes through `t("English text")` and gets a Polish entry in
  `frontend/src/locales/pl.ts` (server messages shown in the UI too); `npm run i18n:check` must pass.
- **Every user-visible change** gets one line in `HISTORY.md` under `## Unreleased`, in `### Features` or
  `### Fixes`, in the same change. Keep the file's format: the app parses it for Admin → Gaps after updates → Version history.
- **Every `HISTORY.md` line gets its Polish twin in `HISTORY.pl.md` in the same change:** the same version heading,
  the same section, the same position (the app pairs the two by position for the "What's new" dialog;
  `tests/test_whats_new.py` fails when the files differ in versions or in the number of lines). On a release, move the
  Unreleased entries of both files under the new heading.
- **Tests next to fixes:** add or extend a test with every fix or feature (backend `backend/tests/`, frontend logic
  `frontend/scripts/test-*.mjs`).
- **The user's files are sacred:** no delete, rename, rewrite or overwrite without the user's consent; removals go to
  the trash; moves go through `services/safe_move.py`. The app proposes, the user decides.
- **Disk access is a budget:** no new periodic scans or per-request reads of the library; slow work runs as a job.
- **New settings** get a row in `docs/settings.md` and `frontend/src/settingsRegistry.ts`; new job types an entry in
  `frontend/src/jobRefresh.ts`; new columns go into `backend/app/migrations.py` (`ADD_COLUMNS`).
- **No telemetry, no content downloads:** external services only for features the user switches on or starts, with the
  user's own keys. The app downloads no library content (comics, books, audio, video; the one exception is the
  experimental YouTube section below); optional, user-triggered lookups
  fetch metadata, covers and, for video lessons, subtitles from YouTube. Do not add scraping or content download
  features; a new online service gets a row in the README's "Privacy and online services" table. One deliberate
  exception (maintainer's decision): the daily new-version check (`services/update_check.py`) is on by default; it
  sends nothing about the install, has its own switch (`update_check`) and stays quiet offline. Do not add a second
  one without the same decision.
- **Series plugins** use the [catalogue protocol](docs/series-plugins.md). Only an administrator can request a
  lookup from a service the operator configured. Keep provider implementations outside the app.
- **Saved articles are the one content fetch (maintainer's decision):** the Articles section saves a web page the user
  asks it to save (the address field or the bookmarklet's Save): the server fetches that one page and its pictures
  (`services/net_fetch.py`: public addresses only, size, time, redirect and picture caps), never follows its links,
  never fetches it again, and the setting `article_fetch` switches every such request off. A file dropped into the
  Articles inbox never makes the server fetch anything. Do not widen this (crawling, feeds, periodic re-fetch,
  downloads of other content) without the same kind of decision.
- **The YouTube section (kind `watch_later`) is the one content download (maintainer's decision, EXPERIMENTAL):** an optional section, off by
  default (the setup wizard's experimental question, or an administrator adding the library; the setting
  `watch_later_download` switches it off), downloads ONE YouTube video an administrator saves (the address field, the
  bookmarklet's Save, Retry) with yt-dlp (`services/watch_later.py`): youtube.com / youtu.be only, never a playlist, a
  channel, a feed, another site or a periodic check, never again unasked. The README says plainly that it may be
  against YouTube's terms and the law and that the user is responsible. Do not widen it (other sites, playlists,
  subscriptions, automatic downloads) without the same kind of decision.
- **AI clients through MCP may change the library (maintainer's decision, 1.7):** the one exception to "the app proposes,
  the user decides" and "AI never applies anything by itself". Off by default (`mcp_enabled`); a key changes anything
  only when the user made it with "allow changes"; the write tools change database state a user can change in the
  interface, through the same services, and log every change with its old value; they never touch files, the Dump,
  the trash, settings, users, keys or jobs (`api/mcp.py`, `services/mcp_tools.py`, `docs/mcp.md`). Do not widen it
  without the same kind of decision.
- Do not bump `VERSION` in a feature change; releases move the Unreleased entries under a new version heading.
- Branches: features and fixes go to `next` (topic branches off it are fine); `main` only receives releases.
