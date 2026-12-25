#!/usr/bin/env python3
"""Browser check (0.57): nothing on the phone scrolls sideways. Opens the pages and states the 0.5x versions touched
at phone widths (360 and 412 CSS px, Polish UI) and fails when the page is wider than the screen
(document.scrollingElement.scrollWidth > clientWidth) or an element reaches past the right edge (a fixed one too,
e.g. the jobs dock). Prints the offending elements (the outermost one that leaves a parent which still fits) and
saves a screenshot per state. Changes nothing: every write is avoided, the AI answer, the jobs, the pause, the
"Tidy series names" plan, the authors to merge and the run split are made-up answers the browser gets instead of
the server's (Playwright routes).

States: the Dump (a comics frame with long names and its series list open, a single item, a book item with the
0.56 fields, the frame's AI panel and its edit mode, a split frame), the jobs dock (folded, open, long messages, the
0.51 pause row), a book page (send to reader, highlights, shelves, ISBN), a book cycle's series page, Reading,
Search inside books, Admin -> Libraries -> Naming (Tidy series names with its split dialog, Authors to merge), a
series page's "Split by runs" dialog, a library's Covers layout (format chips, saved views with long names, the save and the edit
dialogs of saved views) and its Series layout while selecting, Home's search results with their sort, its comic hits as
volumes with formats ticked and with several "Open in" buttons of long library names, and a series page as covers and as a table and Diagnostics' missing
files with a long path: the tables of these two must fit the phone, not scroll inside .table-wrap.

Needs a running app on the sample library (scripts/make_sample_library.py; its Dump has the long-named
"Example Archives - The Amazing Paper Knight v20/v21 ..." frame; scan and let `dump_analyze` finish first), an admin
account and Playwright (see scripts/ui_smoke.py). Never against a library in use.

    backend/.venv/bin/python scripts/ui_phone_overflow.py --i-know-this-writes

It signs in as an admin: it runs only with --i-know-this-writes (or RC_ALLOW_DESTRUCTIVE=1), scripts/write_guard.py.

Environment: RC_FRONTEND_URL (default http://localhost:8765), RC_URL (API, default the same), RC_USER / RC_PASS
(default admin / adminpass123), RC_SHOTS (default ./shots), RC_ONLY (comma-separated state names), RC_FONT_SCALE
(default 1; 1.3 = Android's text scaling at 130 %, as a bigger root font size).
"""

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from playwright.sync_api import Page, Route, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import write_guard  # noqa: E402

FRONT = os.environ.get("RC_FRONTEND_URL", "http://localhost:8765")
API = os.environ.get("RC_URL", FRONT)
USER = os.environ.get("RC_USER", "admin")
PASS = os.environ.get("RC_PASS", "adminpass123")
OUT = Path(os.environ.get("RC_SHOTS", "shots"))
ONLY = {s for s in os.environ.get("RC_ONLY", "").split(",") if s}
# Android's "Text scaling" (Settings -> Accessibility) makes every text bigger; 1.3 = 130 %
FONT_SCALE = float(os.environ.get("RC_FONT_SCALE", "1"))
SIZES = {"360": (360, 780), "412": (412, 915)}

# the outermost element past the right edge whose parent still fits (or a fixed one); elements inside a box that
# clips or scrolls sideways do not widen the page and are left out
MEASURE = """() => {
  const vw = document.documentElement.clientWidth;
  const se = document.scrollingElement;
  const name = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    const cls = typeof el.className === 'string' ? el.className.trim().split(/\\s+/).filter(Boolean).slice(0, 3) : [];
    if (cls.length) s += '.' + cls.join('.');
    return s;
  };
  const path = (el) => {
    const parts = [];
    for (let e = el; e && e !== document.body && parts.length < 4; e = e.parentElement) parts.unshift(name(e));
    return parts.join(' > ');
  };
  const clipped = (el) => {
    for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const o = getComputedStyle(p).overflowX;
      if (o !== 'visible') return p.getBoundingClientRect().right <= vw + 0.5;
    }
    return false;
  };
  const out = [];
  for (const el of document.body.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'contents') continue;
    if (r.right <= vw + 0.5 && r.left >= -0.5) continue;
    if (r.right <= 0.5) continue;  // wholly left of the screen: a closed drawer (the sidebar), no sideways scroll
    if (clipped(el)) continue;
    const pr = el.parentElement ? el.parentElement.getBoundingClientRect() : null;
    const parentFits = !pr || (pr.right <= vw + 0.5 && pr.left >= -0.5);
    if (!parentFits && st.position !== 'fixed') continue;
    out.push({ el: path(el), left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width),
               fixed: st.position === 'fixed', text: (el.innerText || el.value || '').trim().slice(0, 60) });
  }
  return { scrollWidth: se.scrollWidth, clientWidth: se.clientWidth, offenders: out };
}"""


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def fulfill_json(route: Route, body) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


class Ctx:
    """What the made-up answers need from the real library (ids, frame keys)."""

    def __init__(self, api: httpx.Client):
        dump = api.get("/api/dump", params={"size": 200}).json()
        self.items = dump["items"]
        # the AI answer goes to the frame of names without spaces (as downloaded files often have)
        mw = [i for i in self.items if i["comic"]["file_name"].startswith("Amazing_Paper_Knight_Archives")]
        if len(mw) < 2 or not any(i["comic"]["file_name"].startswith("Example Archives") for i in self.items):
            sys.exit("the Dump lacks the long-named Archives frames: regenerate the sample library and let dump_analyze run")
        self.frame = mw
        self.frame_key = mw[0]["group"]
        books = next(lib for lib in dump["libraries"] if lib["kind"] == "book")
        self.book_lib = books["id"]
        series = api.get("/api/series", params={"library_id": books["id"], "size": 100}).json()
        rows = series.get("items", series) if isinstance(series, dict) else series
        self.cycle = next((s for s in rows if s["name"] == "Sampleworld"), rows[0])
        comics = api.get("/api/comics", params={"series_id": self.cycle["id"]}).json()
        rows = comics.get("items", comics) if isinstance(comics, dict) else comics
        self.book = rows[0]
        libs = {lib["name"]: lib["id"] for lib in dump["libraries"]}
        series = api.get("/api/series", params={"library_id": libs["Comics"], "size": 100}).json()
        rows = series.get("items", series) if isinstance(series, dict) else series
        self.comic_series = next((s for s in rows if "Remarkably" in s["name"]), rows[0])


def mock_ai(page: Page, c: Ctx) -> None:
    def status(route: Route) -> None:
        res = route.fetch()
        body = res.json()
        body["ai_providers"] = [{"id": "mock", "kind": "openai", "label": "Mock AI", "model": "mock-model-with-a-long-name"}]
        fulfill_json(route, body)

    ids = [m["id"] for m in c.frame]
    long = "Example Archives: The Amazing Paper Knight"
    suggestion = {
        "id": 1, "frame_key": c.frame_key, "item_ids": ids, "status": "ready", "error": None, "job_id": None,
        "payload": {
            "series": long + " (Example Archives Hardcover Line, 2018 printing)",
            "publisher": "Example Press Worldwide, Incorporated, a subsidiary of Example Entertainment",
            "library_series": None,
            "notes": "Both files are hardcover Archives volumes; the numbering follows the line, not the issues "
                     "(https://example.org/a/very/long/path/without/any/spaces/that/would/never/wrap/by/itself/at/all)",
            "files": {str(i): {"number": str(20 + n), "year": 2018 + n, "format": "omnibus"} for n, i in enumerate(ids)},
            "web": {"fields": ["publisher", "year"], "sources": [
                {"url": "https://example.com/comics/collection/" + "example_archives_the_amazing_paper_knight_vol_20_hardcover" * 2,
                 "title": "Example_Archives_The_Amazing_Paper_Knight_Vol._20_(Hardcover)_|_Comic_Books_|_Comics_|_Example.com"},
                {"url": "https://example.org/x", "title": None}]},
            "_auto": {"at": iso(datetime.now(UTC)), "by": "admin", "planned": {str(ids[0]): {"number": "20"}},
                      "pending": False, "skipped": [{"item_id": ids[1], "file": c.frame[1]["comic"]["file_name"],
                                                      "reason": "The file is locked by another job"}]},
            "runs": [
                {"name": long + " Volume Twenty Collected Edition", "start_year": 2018, "file_ids": ids[:1],
                 "collects": "The Amazing Paper Knight #197-206, Annual #13 and Example Treasury Edition #22",
                 "evidence_url": None, "writers": ["Jan Example", "Ada Sample"], "join": None, "joined_by": None,
                 "refused": None, "claimed": None},
                {"name": long + " Volume Twenty-One Collected Edition", "start_year": 2019, "file_ids": ids[1:],
                 "collects": "The Amazing Paper Knight #207-218 and Annual #14", "evidence_url": None,
                 "writers": ["Ada Sample"], "join": None, "joined_by": None, "refused": None, "claimed": None},
            ],
        },
    }
    page.route("**/api/auth/status", status)
    page.route("**/api/dump/ai-frames", lambda r: fulfill_json(r, [suggestion]))


def mock_jobs(page: Page, paused: bool) -> None:
    now = datetime.now(UTC)
    labels = [
        ("running", "Analysing the Dump: proposals for new files", 37, 412,
         "Example Archives - The Amazing Paper Knight v20 (2018) (Digital) (Sample-Scans).cbz"),
        ("queued", "Search inside books: indexing the text of the e-books", 0, 0, None),
        ("queued", "AI: fill empty fields of new comics and manga (series, number, year, publisher)", 0, 0,
         "/library/Comics/Example Press/Example_Archives_The_Amazing_Paper_Knight_Volume_20_Hardcover.cbz"),
        ("running", "Checking files", 3, 9, "Waiting for the Dump: another job is moving files"),
    ]
    jobs = [
        {"id": 900 + n, "type": "dump_analyze", "label": label, "status": status, "progress": done, "total": total,
         "message": msg, "created_at": iso(now - timedelta(minutes=5)), "started_at": iso(now - timedelta(minutes=4)),
         "finished_at": None, "server_now": iso(now), "held": paused and status == "queued", "failed_items": 0,
         "failed_examples": [], "retry_of": None, "attempt": 1, "retryable": False}
        for n, (status, label, done, total, msg) in enumerate(labels)
    ]
    pause = {"paused": paused, "until": iso(now + timedelta(minutes=47)) if paused else None,
             "seconds_left": 47 * 60 if paused else 0, "server_now": iso(now), "default_minutes": 60, "max_minutes": 240}
    running, waiting = ([j for j in jobs if j["status"] == status] for status in ("running", "queued"))
    dock = {"now": int(now.timestamp() * 1000), "running": running, "waiting": waiting, "waiting_count": len(waiting),
            "ended": [], "finished": []}
    page.route("**/api/jobs/dock?*", lambda r: fulfill_json(r, dock))
    page.route("**/api/jobs/pause", lambda r: fulfill_json(r, pause) if r.request.method == "GET" else r.abort())


def mock_naming(page: Page, c: Ctx) -> None:
    lib = c.comic_series.get("library_id", 1)
    row = lambda i, name, n=3: {"id": i, "name": name, "year": 2018, "comics": n, "library_id": lib, "library": "Comics"}
    long = "Example Archives: The Amazing Paper Knight"
    plan = {
        "renames": [dict(row(c.comic_series["id"], c.comic_series["name"]), to=c.comic_series["name"] + " (Treasury Edition)",
                         why="comicvine"),
                    dict(row(99001, "Amazing_Paper_Knight_Archives_Hardcover_Collection_2018_Digital_Sample-Scans"),
                         to=long, why="style")],
        "merges": [{"target": row(99002, long), "sources": [row(99003, long + " - Volume Twenty Hardcover", 1)],
                    "why": "line", "name": long, "title": "Volume Twenty Hardcover"}],
        "kept": [{"key": "examplearchivesamazingpaperknightvolumetwentyhardcovercollection",
                  "names": [long, long + " Hardcover"], "reason": "other_title"}],
        "splits": [dict(row(99004, "Example Archives", 4), groups=[
            {"name": long, "key": "a", "comic_ids": [1, 2], "joins": {"id": 99002, "name": long}},
            {"name": "Example Archives: The Uncanny Star Wardens and the Mighty Five Annuals", "key": "b",
             "comic_ids": [3, 4], "joins": None}])],
    }
    authors = {"proposals": [{
        "key": "k1",
        "target": {"id": 1, "name": "Longname Authorson-Featherstonehaugh", "books": 3,
                   "spellings": ["Longname Authorson-Featherstonehaugh", "Authorson-Featherstonehaugh, Longname",
                                 "L. Authorson-Featherstonehaugh"]},
        "source": {"id": 2, "name": "L.A.Featherstonehaugh", "books": 1, "spellings": ["L.A.Featherstonehaugh"]},
        "why": "initials", "ambiguous": True}]}
    page.route("**/api/admin/series-names", lambda r: fulfill_json(r, plan))
    page.route("**/api/books/author-merges", lambda r: fulfill_json(r, authors))


def mock_run_split(page: Page, c: Ctx) -> None:
    sid = c.comic_series["id"]
    long = c.comic_series["name"]

    def series(route: Route) -> None:
        body = route.fetch().json()
        body["mixed_runs"] = True
        fulfill_json(route, body)

    books = [{"id": 1, "number": "1", "year": 2024, "title": "A very long title of the first collected edition volume",
              "format": "tpb"}]
    plan = {"mixed": True, "pinned": False, "groups": [
        {"kind": "volumes", "numbers": "1-12", "count": 12, "cv_volume_id": 123456, "year": 2024, "language": "en",
         "stays": True, "name": long, "comic_ids": [1], "books": books, "target": None,
         "authors": ["Longname Authorson-Featherstonehaugh", "Another Remarkably Long Artist Name"]},
        {"kind": "issues", "numbers": "1-6", "count": 6, "cv_volume_id": None, "years": [2026, 2027], "year": 2026,
         "language": "en", "stays": False, "name": long + " (2026)", "comic_ids": [2], "books": books, "target": None,
         "authors": []},
    ]}
    page.route(f"**/api/series/{sid}", series)
    page.route(f"**/api/series/{sid}/run-split", lambda r: fulfill_json(r, plan))


def settle(page: Page) -> None:
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(400)


def dump_frame(page: Page, c: Ctx) -> None:
    page.goto(FRONT + "/dump")
    settle(page)
    frame = page.locator(".dump-group").filter(has_text="Example Archives").first
    frame.scroll_into_view_if_needed()
    # the user edits the series: the field gets focus and its list of library series opens
    box = frame.locator(".dump-group-edit .field.wide input, .dump-group-edit .field.wide textarea").first
    box.click()
    box.fill("Example Archives: The Amazing Paper Knight")
    page.wait_for_timeout(300)


def dump_item(page: Page, c: Ctx) -> None:
    page.goto(FRONT + "/dump")
    settle(page)
    item = page.locator(".dump-item:not(.dump-group)").filter(has_text="Remarkably Long-Winded").first
    item.scroll_into_view_if_needed()
    item.locator(".field.wide input, .field.wide textarea").first.click()
    page.wait_for_timeout(300)


def dump_book(page: Page, c: Ctx) -> None:
    page.goto(FRONT + "/dump")
    settle(page)
    item = page.locator(".dump-item").filter(has_text="Waiting Novel.epub").first
    item.scroll_into_view_if_needed()
    item.locator(".field.wide input, .field.wide textarea").first.click()
    page.wait_for_timeout(300)


def dump_split(page: Page, c: Ctx) -> None:
    page.goto(FRONT + "/dump")
    settle(page)
    frame = page.locator(".dump-group").filter(has_text="Example Archives").first
    frame.get_by_role("button", name="Rozdziel").click()
    page.wait_for_timeout(300)
    page.locator(".dump-split").first.scroll_into_view_if_needed()


def dump_ai(page: Page, c: Ctx) -> None:
    mock_ai(page, c)
    page.goto(FRONT + "/dump")
    settle(page)
    page.locator(".frame-ai").first.scroll_into_view_if_needed()
    page.locator(".frame-ai .web-sources > summary").first.click()  # phones open the list of pages with a tap
    page.wait_for_timeout(200)


def dump_ai_edit(page: Page, c: Ctx) -> None:
    dump_ai(page, c)
    panel = page.locator(".frame-ai").first
    panel.get_by_role("button", name="Edytuj").click()
    page.wait_for_timeout(300)
    panel.scroll_into_view_if_needed()


def dock_folded(page: Page, c: Ctx) -> None:
    mock_jobs(page, paused=False)
    page.goto(FRONT + "/dump")
    settle(page)


def dock_open(page: Page, c: Ctx) -> None:
    mock_jobs(page, paused=True)
    page.goto(FRONT + "/dump")
    settle(page)
    page.locator(".jobs-dock-head").click()
    page.wait_for_timeout(300)


def book_page(page: Page, c: Ctx) -> None:
    page.goto(FRONT + f"/comic/{c.book['id']}")
    settle(page)


def cycle_page(page: Page, c: Ctx) -> None:
    page.goto(FRONT + f"/series/{c.cycle['id']}")
    settle(page)


def reading(page: Page, c: Ctx) -> None:
    page.goto(FRONT + "/reading")
    settle(page)


def book_search(page: Page, c: Ctx) -> None:
    page.goto(FRONT + "/search-books?q=sample")
    settle(page)


def naming(page: Page, c: Ctx) -> None:
    mock_naming(page, c)
    for panel in ("authors-to-merge", "series-names"):  # each address opens its folded panel
        page.goto(FRONT + "/admin/tools#" + panel)
        settle(page)
    show = page.get_by_role("button", name="Pokaż propozycje")
    for i in range(show.count()):
        show.nth(i).click()
    page.get_by_role("button", name="Rozdziel", exact=True).first.wait_for()  # the made-up proposals are on the page
    page.wait_for_timeout(500)


def naming_split(page: Page, c: Ctx) -> None:
    naming(page, c)
    page.get_by_role("button", name="Rozdziel", exact=True).first.click()
    page.get_by_role("dialog").wait_for()
    page.wait_for_timeout(300)


def run_split(page: Page, c: Ctx) -> None:
    mock_run_split(page, c)
    page.goto(FRONT + f"/series/{c.comic_series['id']}")
    settle(page)
    page.get_by_role("button", name="Podziel na serie").first.click()
    page.wait_for_timeout(500)


def series_table(page: Page, c: Ctx) -> None:
    page.goto(FRONT + f"/series/{c.comic_series['id']}")
    settle(page)
    page.locator(".series-view-bar [role=radio]").nth(1).click()  # Table
    page.wait_for_timeout(300)


def series_covers(page: Page, c: Ctx) -> None:
    page.goto(FRONT + f"/series/{c.comic_series['id']}")
    settle(page)
    page.locator(".series-view-bar [role=radio]").nth(0).click()  # Covers
    page.wait_for_timeout(300)


def library_covers(page: Page, c: Ctx) -> None:
    """The Covers layout with two formats ticked, a search text and saved views with long names (made-up answers)."""
    lib = c.comic_series.get("library_id", 1)
    long = "Example Archives: The Amazing Paper Knight · TPB + Omnibus + Story arc (Hardcover Line, every printing)"
    views = [{"id": 99001 + n, "name": name, "library_id": lib, "library_name": "Comics", "library_kind": "comic",
              "position": n, "params": {"view": "comics", "format": "tpb,omnibus", "q": q}}
             for n, (name, q) in enumerate(((long, "Knight"), ("Amazing_Paper_Knight_Archives_Hardcover_Collection", "x"),
                                            ("Star Wardens · TPB", "Star Wardens")))]
    page.route("**/api/saved-views", lambda r: fulfill_json(r, views) if r.request.method == "GET" else r.abort())
    page.goto(FRONT + f"/library/{lib}?view=comics&format=tpb,omnibus&q=Knight&sort=release_asc")
    settle(page)


def library_save_view(page: Page, c: Ctx) -> None:
    """The "Save this view" dialog with a long proposed name (nothing saved)."""
    lib = c.comic_series.get("library_id", 1)
    page.route("**/api/saved-views", lambda r: fulfill_json(r, []) if r.request.method == "GET" else r.abort())
    page.goto(FRONT + f"/library/{lib}?view=comics&format=tpb,omnibus,story_arc&q=Example%20Archives%20The%20Amazing%20"
              "Paper%20Knight%20Hardcover%20Collection")
    settle(page)
    page.get_by_role("button", name="Zapisz ten widok").click()
    page.wait_for_timeout(300)


def library_views_edit(page: Page, c: Ctx) -> None:
    """The dialog that renames, moves and deletes saved views, with long names (made-up answers)."""
    library_covers(page, c)
    page.get_by_role("button", name="Edytuj zapisane widoki").click()
    page.wait_for_timeout(300)


def home_search(page: Page, c: Ctx) -> None:
    """Home's search results with the sort picker next to the heading."""
    page.goto(FRONT + "/?q=Paper%20Knight")
    settle(page)
    page.get_by_test_id("search-sort").select_option("release_desc")
    settle(page)


def home_search_volumes(page: Page, c: Ctx) -> None:
    """Home's comic hits as volumes with three formats ticked (the switch, the chips, the Open in button)."""
    page.goto(FRONT + "/?q=Paper%20Knight&view=comics&format=issue,tpb,omnibus")
    settle(page)
    page.get_by_test_id("search-comics").scroll_into_view_if_needed()


def home_search_open_in(page: Page, c: Ctx) -> None:
    """Home's comic hits in the Series layout with an "Open in" button per comic and manga library, each with a long
    name (made-up answers: the library names and the counts per library)."""
    long = "Example Archives: The Amazing Paper Knight Hardcover Collection "
    own: list[int] = []

    def libraries(route: Route) -> None:
        body = route.fetch().json()
        for lib in body:
            if lib["kind"] in ("comic", "manga") and not lib.get("is_dump"):
                lib["name"] = long + lib["name"]
                own.append(lib["id"])
        fulfill_json(route, body)

    def counted(route: Route) -> None:
        body = route.fetch().json()
        body["libraries"] = [{"library_id": i, "count": 1} for i in own]
        fulfill_json(route, body)

    def series(route: Route) -> None:
        body = route.fetch().json()
        for n, s in enumerate(body):  # the hits spread over every comic and manga library
            s["library_id"] = own[n % len(own)] if own else s["library_id"]
        fulfill_json(route, body)

    page.route(lambda url: url.split("?")[0].endswith("/api/libraries"), libraries)
    page.route(lambda url: "per_library=true" in url, counted)
    page.route(lambda url: "/api/series?" in url and "kind=comic" in url, series)
    page.goto(FRONT + "/?q=Knight&view=series")
    settle(page)
    page.get_by_test_id("search-comics").scroll_into_view_if_needed()


def library_selecting(page: Page, c: Ctx) -> None:
    """The Series layout while selecting (the bar with "Merge"), started from the Select button."""
    lib = c.comic_series.get("library_id", 1)
    page.goto(FRONT + f"/library/{lib}?view=series")
    settle(page)
    page.get_by_role("button", name="Zaznacz", exact=True).first.click()
    cards = page.locator(".grid .card")
    for i in range(min(2, cards.count())):
        cards.nth(i).click()
    page.wait_for_timeout(300)


def diagnostics(page: Page, c: Ctx) -> None:
    long = "Amazing_Paper_Knight_Archives_Hardcover_Collection_Volume_020_(2018)_(Digital)_(Sample-Scans)"
    page.route("**/api/admin/missing", lambda r: fulfill_json(r, {"total": 1, "items": [
        {"id": 99001, "path": f"/library/Comics/Example Press/{long}/{long}.cbz", "library": "Comics",
         "missing_since": iso(datetime.now(UTC) - timedelta(days=1))}]}))
    page.goto(FRONT + "/admin/diagnostics#missing")
    settle(page)


STATES = {
    "dump-frame": dump_frame, "dump-item": dump_item, "dump-book": dump_book, "dump-split": dump_split,
    "dump-ai": dump_ai, "dump-ai-edit": dump_ai_edit, "dock-folded": dock_folded, "dock-open": dock_open,
    "book-page": book_page, "cycle-page": cycle_page, "reading": reading, "book-search": book_search,
    "naming": naming, "naming-split": naming_split, "run-split": run_split,
    "series-table": series_table, "series-covers": series_covers, "diagnostics": diagnostics,
    "library-covers": library_covers, "library-selecting": library_selecting,
    "library-save-view": library_save_view, "library-views-edit": library_views_edit, "home-search": home_search,
    "home-search-volumes": home_search_volumes, "home-search-open-in": home_search_open_in,
}
# in these states a list table fits the phone (long titles wrap) instead of scrolling inside
# .table-wrap
TABLES_FIT = {"series-table", "diagnostics"}
TABLE_SCROLL = """() => [...document.querySelectorAll('.table-wrap')].filter((w) => w.scrollWidth > w.clientWidth + 1)
  .map((w) => `${w.scrollWidth} > ${w.clientWidth}`)"""


def main() -> int:
    write_guard.require(write_guard.parser(__doc__.split("\n\n")[0]).parse_args(), "ui_phone_overflow.py")
    OUT.mkdir(parents=True, exist_ok=True)
    api = httpx.Client(base_url=API, headers={"X-Requested-With": "RealLibrary"})
    if api.post("/api/auth/login", json={"username": USER, "password": PASS}).status_code != 200:
        sys.exit("cannot sign in: set RC_USER / RC_PASS")
    c = Ctx(api)
    failures: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        for size, (w, h) in SIZES.items():
            ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=2.6, is_mobile=True,
                                      has_touch=True, locale="pl-PL")
            ctx.add_init_script("localStorage.setItem('rc-lang', 'pl')")
            if FONT_SCALE != 1:
                ctx.add_init_script("document.addEventListener('DOMContentLoaded', () => document.documentElement.style"
                                    f".fontSize = '{FONT_SCALE * 100:.0f}%')")
            page = ctx.new_page()
            page.goto(FRONT + "/login", wait_until="networkidle")
            page.locator("input").first.fill(USER)
            page.locator("input[type=password]").first.fill(PASS)
            page.keyboard.press("Enter")
            page.wait_for_url(lambda u: not u.endswith("/login"), timeout=15000)
            page.close()
            for name, setup in STATES.items():
                if ONLY and name not in ONLY:
                    continue
                page = ctx.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)[:200]))
                try:
                    setup(page, c)
                    m = page.evaluate(MEASURE)
                    scrolls = page.evaluate(TABLE_SCROLL) if name in TABLES_FIT else []
                except Exception as e:  # noqa: BLE001 - a state that cannot be reached is a failure too, the others still run
                    failures.append(f"{size} {name}: {type(e).__name__}: {str(e).splitlines()[0][:200]}")
                    page.close()
                    continue
                page.screenshot(path=OUT / f"phone-{size}-{name}.png")
                wide = m["scrollWidth"] > m["clientWidth"]
                print(f"{size} {name}: scrollWidth {m['scrollWidth']} / clientWidth {m['clientWidth']}"
                      f"{'  WIDE' if wide else ''}, {len(m['offenders'])} element(s) past the edge")
                for o in m["offenders"]:
                    print(f"    {o['el']}  left {o['left']} right {o['right']} width {o['width']}"
                          f"{' fixed' if o['fixed'] else ''}  {o['text']!r}")
                if wide or m["offenders"]:
                    failures.append(f"{size} {name}: scrollWidth {m['scrollWidth']} > {m['clientWidth']} or "
                                    f"{len(m['offenders'])} element(s) past the edge")
                if scrolls:
                    failures.append(f"{size} {name}: a table scrolls sideways ({', '.join(scrolls)})")
                if errors:
                    failures.append(f"{size} {name}: page errors {errors}")
                page.close()
            ctx.close()
        browser.close()
    for f in failures:
        print("FAIL", f)
    print("ok" if not failures else f"{len(failures)} failure(s)", "- screenshots in", OUT)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
