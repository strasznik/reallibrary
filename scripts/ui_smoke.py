#!/usr/bin/env python3
"""Browser smoke test: signs in, opens every page at tablet, portrait and phone sizes,
takes screenshots, and fails on console errors, page errors, horizontal overflow, an element or a dialog wider than
the screen (the AI suggestion dialog is opened with a made-up long answer; no AI is called), text squeezed to a few
letters per line, a book's file names squeezed by their buttons on a phone, or the jobs dock (made-up jobs) covering
the last button of the book page.

Needs a running backend and frontend (dev server or the built app), an existing admin
account (scripts/smoke_api.py creates one) and Playwright:

    uv pip install --python backend/.venv/bin/python playwright && backend/.venv/bin/playwright install chromium
    backend/.venv/bin/python scripts/ui_smoke.py --i-know-this-writes

It signs in as an admin: it runs only with --i-know-this-writes (or RC_ALLOW_DESTRUCTIVE=1), scripts/write_guard.py.

Environment: RC_FRONTEND_URL (default http://localhost:5173), RC_URL (API, default
http://localhost:8765), RC_USER / RC_PASS (default admin / adminpass123), RC_SHOTS
(screenshot folder, default ./shots). Set RC_BROWSER=chrome to use an installed Google
Chrome instead of Playwright's Chromium.
"""

import json
import os
import re
import sys
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import write_guard  # noqa: E402

write_guard.require(write_guard.parser(__doc__.split("\n\n")[0]).parse_args(), "ui_smoke.py")

FRONT = os.environ.get("RC_FRONTEND_URL", "http://localhost:5173")
API = os.environ.get("RC_URL", "http://localhost:8765")
USER = os.environ.get("RC_USER", "admin")
PASS = os.environ.get("RC_PASS", "adminpass123")
OUT = Path(os.environ.get("RC_SHOTS", "shots"))
OUT.mkdir(parents=True, exist_ok=True)

api = httpx.Client(base_url=API, headers={"X-Requested-With": "RealLibrary"})
if api.post("/api/auth/login", json={"username": USER, "password": PASS}).status_code != 200:
    sys.exit("cannot sign in — run scripts/smoke_api.py first or set RC_USER / RC_PASS")
libs = api.get("/api/libraries").json()
first_lib = next(lib for lib in libs if not lib["is_dump"] and lib["comic_count"])
series = api.get("/api/series", params={"library_id": first_lib["id"]}).json()
comics = api.get("/api/comics", params={"limit": 50}).json()["items"]
comic = next((x for x in comics if x["page_count"] > 5), comics[0])
arcs = api.get("/api/arcs").json()
# a book with several files (EPUB + PDF + attachment in the sample library): its file list must fit a phone
book = None
books_lib = next((lib for lib in libs if lib["kind"] == "book" and not lib["is_dump"] and lib["comic_count"]), None)
if books_lib:
    for item in api.get("/api/comics", params={"limit": 100, "library_id": books_lib["id"]}).json()["items"]:
        detail = api.get(f"/api/comics/{item['id']}").json()
        if len((detail.get("book_files") or {}).get("files") or []) > 1:
            book = detail
            break

SIZES = {"tablet": (1024, 768), "portrait": (768, 1024), "phone": (390, 844), "android": (412, 915)}
PAGES = [
    ("home", "/"),
    ("library", f"/library/{first_lib['id']}"),
    ("series", f"/series/{series[0]['id']}"),
    ("comic", f"/comic/{comic['id']}"),
    ("tags", "/tags"),
    ("arcs", "/arcs"),
    ("offline", "/offline"),
    *([("arc", f"/arcs/{arcs[0]['id']}")] if arcs else []),
    *([("book", f"/comic/{book['id']}")] if book else []),
    *([("book-series", f"/series/{book['series_id']}")] if book and book.get("series_id") else []),
    ("dump", "/dump"),
    ("duplicates", "/duplicates"),
    ("trash", "/trash"),
    ("account", "/account"),
    ("admin", "/admin"),
]
# Text forced into a column a few pixels wide (e.g. a form control stretched next to it): one letter per line.
SQUEEZED_JS = """() => {
  const out = [];
  for (const el of document.querySelectorAll('body *')) {
    const own = [...el.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim().length > 3);
    if (!own.length) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 24 && r.height > 120) out.push(own[0].textContent.trim().slice(0, 30));
  }
  return out.slice(0, 3).join(' | ');
}"""
# Text a few characters wide that wraps (a file name next to four buttons: "Dr/ag/an/An/drz/ej"): narrower than
# ~3.5 letters, taller than ~3 lines.
NARROW_TEXT_JS = """() => {
  const out = [];
  for (const el of document.querySelectorAll('main *')) {
    const own = [...el.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim().length >= 6);
    if (!own.length) continue;
    const r = el.getBoundingClientRect(), fs = parseFloat(getComputedStyle(el).fontSize);
    if (r.width && r.width < fs * 3.5 && r.height > fs * 3) out.push(`${Math.round(r.width)}px "${own[0].textContent.trim().slice(0, 24)}"`);
  }
  return out.slice(0, 3).join(' | ');
}"""
# Anything reaching past the screen edge ("Start reading: <a long title>"), unless a scrolling or clipping box holds it.
WIDE_JS = """() => {
  const vw = document.documentElement.clientWidth, out = [];
  const held = (el) => {
    for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
      const s = getComputedStyle(a);
      if (s.overflowX !== 'visible' || s.position === 'fixed') return true;
    }
    return false;
  };
  for (const el of document.querySelectorAll('main *')) {
    const r = el.getBoundingClientRect();
    if (r.width && r.height && (r.right > vw + 1 || r.left < -1) && !held(el))
      out.push(`${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]} ${Math.round(r.left)}..${Math.round(r.right)} of ${vw} "${el.textContent.trim().slice(0, 30)}"`);
  }
  return out.slice(0, 3).join(' | ');
}"""
# A book's files on a phone or tablet: each name keeps at least 40 % of its row (the buttons go under it).
FILE_NAMES_JS = """() => [...document.querySelectorAll('.book-file-name')].map(n => {
  const row = n.closest('.book-file').getBoundingClientRect().width;
  return {name: n.textContent.trim().slice(0, 30), share: n.getBoundingClientRect().width / row};
}).filter(x => x.share < 0.4).map(x => `${Math.round(x.share * 100)}% "${x.name}"`).join(' | ')"""
# The floating jobs dock over the page's last button (scrolled to the bottom): the page must leave room for it.
DOCK_OVERLAP_JS = """() => {
  const dock = document.querySelector('.jobs-dock');
  if (!dock) return 'no jobs dock shown';
  const d = dock.getBoundingClientRect();
  const items = [...document.querySelectorAll('main a, main button, main input, main select, main [role=button]')]
    .filter(e => e.offsetParent && e.getBoundingClientRect().height);
  const last = items[items.length - 1];
  if (!last) return '';
  const l = last.getBoundingClientRect();
  const hit = l.bottom > d.top && l.top < d.bottom && l.right > d.left && l.left < d.right;
  return hit ? `covers "${last.textContent.trim().slice(0, 30)}"` : '';
}"""
FAKE_JOBS = [{"id": 900000 + i, "type": "scan", "label": "Scanning libraries for changes",
              "status": "running" if i == 0 else "queued", "failed_items": 0, "failed_examples": [], "retry_of": None,
              "attempt": 1, "retryable": False, "progress": 3, "total": 10, "message": None,
              "created_at": "2026-01-01T00:00:00Z", "started_at": None, "finished_at": None} for i in range(8)]


def check_jobs_dock(page, size_name: str, errors: list[str]) -> None:
    """Eight made-up running jobs (no job is started): the dock must not cover the book page's last button."""
    if not book:
        return
    page.route("**/api/jobs/active", lambda route: route.fulfill(json=FAKE_JOBS))
    # a made-up job leaving the list is looked up once: answer "done" (a 404 would be a console error)
    page.route("**/api/jobs/9000*", lambda route: route.fulfill(json=FAKE_JOBS[0] | {"status": "done"}))
    page.goto(FRONT + f"/comic/{book['id']}", wait_until="networkidle")
    page.wait_for_selector(".jobs-dock", timeout=10000)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(300)
    page.screenshot(path=OUT / f"{size_name}-book-jobs.png")
    bad = page.evaluate(DOCK_OVERLAP_JS)
    if bad:
        errors.append(f"jobs dock over the book page's last button: {bad}")
    page.unroute("**/api/jobs/active")


# Text fields whose value does not fit and would have to be scrolled sideways (a long series name in an <input>);
# name-like fields are WrapInput textareas that grow instead.
CUT_FIELDS_JS = """() => {
  const out = [];
  for (const el of document.querySelectorAll('input:not([type]), input[type=text], input[type=search], textarea.wrap-input')) {
    if (!el.value || !el.offsetParent) continue;
    if (el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2) out.push(el.value.slice(0, 40));
  }
  return out.slice(0, 3).join(' | ');
}"""
# An open dialog (or its footer buttons) reaching past the screen edge: on a phone the "Apply" button was cut off.
DIALOG_FIT_JS = """() => {
  const out = [];
  const vw = document.documentElement.clientWidth;
  for (const el of document.querySelectorAll('.modal, .modal-foot .btn')) {
    const r = el.getBoundingClientRect();
    if (r.width && (r.left < -1 || r.right > vw + 1)) out.push(`${el.className.split(' ')[0]} ${Math.round(r.left)}..${Math.round(r.right)} of ${vw}`);
  }
  for (const el of document.querySelectorAll('.modal-body')) {
    if (el.scrollWidth > el.clientWidth + 2) out.push(`modal-body scrolls sideways +${el.scrollWidth - el.clientWidth}px`);
  }
  return out.slice(0, 4).join(' | ');
}"""
LONG = ("Kwartalnik zbiorczy przygód drużyny bohaterów, czyli wydanie specjalne z dodatkami i szkicami autorów")
FAKE_SUGGESTION = {
    "provider": "fake", "label": "Fake AI", "model": "smoke",
    "suggestion": {"series": LONG, "number": "1", "volume": 2020, "year": 2020, "month": 5, "title": LONG,
                   "publisher": "Wydawnictwo z bardzo długą nazwą handlową", "format": "tpb", "kind": "comic",
                   "language": "pl", "summary": LONG * 3, "tags": ["superbohaterowie", "przygoda"],
                   "collected": [LONG + " #1-6"], "writer": ["Autor Z Długim Nazwiskiem"], "artist": [],
                   "confidence": 0.8, "notes": "Smoke test: " + LONG},
}


def check_ai_dialog(page, size_name: str, errors: list[str]) -> None:
    """Opens the AI suggestion dialog on the comic page with a made-up long answer (no AI is called) and checks it
    fits the screen."""
    def status(route):
        res = route.fetch()
        body = res.json() | {"ai_providers": [{"id": "fake", "label": "Fake AI"}], "ai_ask_provider": False}
        body["features"] = {**body.get("features", {}), "ai": True}
        route.fulfill(response=res, json=body)

    page.route("**/api/auth/status", status)
    page.route("**/api/comics/*/ai-suggest*", lambda route: route.fulfill(json=FAKE_SUGGESTION))
    page.goto(FRONT + f"/comic/{comic['id']}", wait_until="networkidle")
    button = page.locator("button", has_text=re.compile(r"^\s*(AI assist|Podpowiedź AI)\s*$")).first
    if not button.count():
        errors.append("AI assist button not found on the comic page")
    else:
        button.click()
        page.wait_for_selector(".modal .ai-table", timeout=10000)
        page.wait_for_timeout(300)
        page.screenshot(path=OUT / f"{size_name}-ai-dialog.png")
        bad = page.evaluate(DIALOG_FIT_JS)
        if bad:
            errors.append(f"AI suggestion dialog wider than the screen: {bad}")
        page.keyboard.press("Escape")
    page.unroute("**/api/auth/status")
    page.unroute("**/api/comics/*/ai-suggest*")


problems: dict[str, list[str]] = {}

with sync_playwright() as p:
    launch = {"headless": True}
    if os.environ.get("RC_BROWSER") == "chrome":
        launch["channel"] = "chrome"
    browser = p.chromium.launch(**launch)
    for size_name, (w, h) in SIZES.items():
        ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=size_name in ("phone", "android"),
                                  has_touch=size_name != "tablet")
        page = ctx.new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text[:200]}") if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {str(e)[:200]}"))

        page.goto(FRONT + "/login", wait_until="networkidle")
        page.screenshot(path=OUT / f"{size_name}-login.png")
        page.locator("input").first.fill(USER)
        page.locator("input[type=password]").first.fill(PASS)
        page.keyboard.press("Enter")
        page.wait_for_url(lambda u: not u.endswith("/login"), timeout=15000)

        for name, path in PAGES:
            page.goto(FRONT + path, wait_until="networkidle")
            page.wait_for_timeout(300)
            page.screenshot(path=OUT / f"{size_name}-{name}.png", full_page=True)
            overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            if overflow > 2:
                errors.append(f"horizontal overflow on {name}: +{overflow}px")
            squeezed = page.evaluate(SQUEEZED_JS)
            if squeezed:
                errors.append(f"text squeezed into a narrow column on {name}: {squeezed}")
            narrow = page.evaluate(NARROW_TEXT_JS)
            if narrow:
                errors.append(f"text a few letters wide on {name}: {narrow}")
            wide = page.evaluate(WIDE_JS)
            if wide:
                errors.append(f"element wider than the screen on {name}: {wide}")
            if size_name in ("phone", "android") or name == "book":
                names = page.evaluate(FILE_NAMES_JS)
                if names:
                    errors.append(f"book file name squeezed by its buttons on {name}: {names}")
            cut = page.evaluate(CUT_FIELDS_JS)
            if cut:
                errors.append(f"text field too narrow for its value on {name}: {cut}")
            bad_dialog = page.evaluate(DIALOG_FIT_JS)
            if bad_dialog:
                errors.append(f"dialog wider than the screen on {name}: {bad_dialog}")
            if name == "admin":
                hrefs = []
                for a in page.locator("a[href^='/admin']").all():
                    href = a.get_attribute("href")
                    if href and href not in hrefs:
                        hrefs.append(href)
                for href in hrefs:
                    page.goto(FRONT + href, wait_until="networkidle")
                    page.wait_for_timeout(200)
                    page.screenshot(path=OUT / f"{size_name}-admin{href.replace('/', '_')}.png", full_page=True)
                    overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                    if overflow > 2:
                        errors.append(f"horizontal overflow on {href}: +{overflow}px")

        check_ai_dialog(page, size_name, errors)
        check_jobs_dock(page, size_name, errors)

        page.goto(FRONT + f"/read/{comic['id']}", wait_until="networkidle")
        page.wait_for_timeout(2500)
        page.screenshot(path=OUT / f"{size_name}-reader.png")
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(500)
        page.mouse.click(w // 2, h // 2)  # reveal the toolbars
        page.wait_for_timeout(500)
        page.screenshot(path=OUT / f"{size_name}-reader-ui.png")
        page.keyboard.press("?")  # shortcuts overlay
        page.wait_for_timeout(300)
        page.screenshot(path=OUT / f"{size_name}-reader-shortcuts.png")
        page.keyboard.press("Escape")
        problems[size_name] = errors
        ctx.close()
    browser.close()

print(json.dumps(problems, indent=1, ensure_ascii=False))
print(f"{len(list(OUT.glob('*.png')))} screenshots in {OUT}/")
if any(problems.values()):
    sys.exit(1)
print("OK: no console errors, page errors or horizontal overflow")
