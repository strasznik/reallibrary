# Test guide

From the repository root run `backend/.venv/bin/python scripts/check_environment.py` after installing the
[development environment](DEVELOPMENT.md#commands). The checker reads installed versions without changing them.
CI uses Linux, Python 3.13 and Node 24. Pull requests and pushes to main or next run the checks. The image
workflow runs the same checks before publishing. Use a case-sensitive Linux filesystem for library move tests.

Exercise upgrades on a disposable instance. Verify the backup badge, change a sample reader's libraries,
check a direct link after signing in again and pause the queue during a running job. Confirm that the old
job finishes or yields and new work starts only after resuming. Never point either smoke script at a real server.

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
