# CLAUDE.md - RealLibrary

Guide for AI coding agents working on this repository. Human contributors: the same rules apply.

## What this is

RealLibrary is a self-hosted library and reader for comics, manga, e-books, audiobooks, video courses and magazines:
a FastAPI + SQLite backend (`backend/app/`), a React + Vite single-page app (`frontend/src/`), shipped as one Docker
image. It is built for home servers with hard drives and is careful with every file the user owns. Licence:
GPL-3.0-or-later.

## Read first

- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) - mission, layout, product rules, jobs and locks, backend and frontend
  maps, gotchas. Read the *Product rules* and *Jobs, lanes and locks* sections before changing behaviour.
- [`docs/settings.md`](docs/settings.md) (every setting), [`docs/setup.md`](docs/setup.md) (the first-run wizard),
  [`dev/README.md`](dev/README.md) (the placeholder DEV environment).

## Tests and checks

```bash
cd backend && .venv/bin/python -m pytest -q tests/test_<area>.py   # targeted while iterating
cd backend && .venv/bin/python -m pytest -q                         # the whole suite before you finish (long)
cd frontend && npm run build && npm run i18n:check                  # type-check, build, Polish entries
cd frontend && node scripts/test-<module>.mjs                       # logic checks of the modules you touched
```

Never run `scripts/smoke_api.py` or `scripts/ui_smoke.py` against a real library: they upload, edit, trash and restore
files. Use the sample library (`scripts/make_sample_library.py`) or the DEV environment.

## Conventions

- **English in the repo:** code, comments, docs, API messages, commit messages.
- **Every user-visible UI string** goes through `t("English text")` and gets a Polish entry in
  `frontend/src/locales/pl.ts` (server messages shown in the UI too); `npm run i18n:check` must pass.
- **Every user-visible change** gets one line in `HISTORY.md` under `## Unreleased`, in `### Features` or
  `### Fixes`, in the same change. Keep the file's format: the app parses it for Admin → Updates → Version history.
- **Tests next to fixes:** add or extend a test with every fix or feature (backend `backend/tests/`, frontend logic
  `frontend/scripts/test-*.mjs`).
- **The user's files are sacred:** no delete, rename, rewrite or overwrite without the user's consent; removals go to
  the trash; moves go through `services/safe_move.py`. The app proposes, the user decides.
- **Disk access is a budget:** no new periodic scans or per-request reads of the library; slow work runs as a job.
- **New settings** get a row in `docs/settings.md` and `frontend/src/settingsRegistry.ts`; new job types an entry in
  `frontend/src/jobRefresh.ts`; new columns go into `backend/app/migrations.py` (`ADD_COLUMNS`).
- **No telemetry, no content downloads:** external services only for features the user switches on or starts, with the
  user's own keys. The app downloads no library content (comics, books, audio, video); optional, user-triggered lookups
  fetch metadata, covers and, for video lessons, subtitles from YouTube. Do not add scraping or content download
  features; a new online service gets a row in the README's "Privacy and online services" table.
- Do not bump `VERSION` in a feature change; releases move the Unreleased entries under a new version heading.
