#!/usr/bin/env python3
"""Browser check (0.59): quality versions of a book's format on a phone (390 px) and a desktop (1280 px), Polish UI.

Sets up on the sample library through the API (it WRITES: uploads two files onto one book; run it on a throw-away
sample library only, never against a library in use): the sample book "The Considerably Lengthy Sample Novel" (EPUB + PDF +
ZIP) gets another EPUB and another PDF (a scan) as quality versions, waits for the ``book_quality`` job, gives one
version a label set by hand. Then checks, at both widths:

* the book page: every format with versions shows its versions with a quality badge, "Read this version" and (admin)
  "Set as default" and the label picker; the "Read" button opens the default version; nothing scrolls sideways;
* "Read this version" remembers the choice (the reader opens /read/<that id>?version=1) and the book page's Read
  button opens it from then on;
* the drop dialog offers "Another quality version" for an EPUB;
* the Dump card's "Add as another quality version" and the Duplicates page's "Keep as quality versions" (made-up
  answers on real rows: Playwright routes, nothing accepted or kept).

Prints the elements past the right edge (scripts/ui_phone_overflow.py's measure) and saves screenshots.

    backend/.venv/bin/python scripts/ui_book_versions.py --i-know-this-writes

It runs only with --i-know-this-writes (or RC_ALLOW_DESTRUCTIVE=1): scripts/write_guard.py.

Environment: RC_FRONTEND_URL (default http://localhost:8765), RC_URL (API, default the same), RC_USER / RC_PASS
(default admin / adminpass123), RC_SHOTS (default ./shots), RC_LIBRARY_DIR (the sample library: used only when the
upload is refused for the 10 GB free-space floor, e.g. a library in a tmpfs /tmp).
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import Page, Route, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bookfiles
import write_guard
from ui_phone_overflow import MEASURE

FRONT = os.environ.get("RC_FRONTEND_URL", "http://localhost:8765")
API = os.environ.get("RC_URL", FRONT)
USER = os.environ.get("RC_USER", "admin")
PASS = os.environ.get("RC_PASS", "adminpass123")
OUT = Path(os.environ.get("RC_SHOTS", "shots"))
SIZES = {"390": (390, 844, True), "1280": (1280, 900, False)}
TITLE = "The Considerably Lengthy Sample Novel"


def setup(api: httpx.Client) -> dict:
    found = api.get("/api/comics", params={"q": TITLE, "size": 20}).json()
    rows = found.get("items", found) if isinstance(found, dict) else found
    book = next((c for c in rows if c.get("library_kind") == "book" and TITLE in (c.get("title") or "")), None)
    if book is None:
        sys.exit(f"the sample library lacks “{TITLE}”: regenerate it and scan")
    detail = api.get(f"/api/comics/{book['id']}").json()
    files = detail["book_files"]["files"]
    tmp = Path(tempfile.mkdtemp(prefix="rl-ui-versions-"))
    wanted = []
    try:
        if sum(1 for f in files if f["file_ext"] == ".epub") < 2:
            epub = bookfiles.make_epub(tmp / "v.epub", TITLE, ["Longname Authorson"], chapters=8, year=2023)
            wanted.append((f"Authorson Longname - {TITLE} (retail edition with a very long name).epub", epub))
        if sum(1 for f in files if f["file_ext"] == ".pdf") < 2:
            from PIL import Image

            pages = [Image.new("L", (1700, 2200), 240 - i * 20) for i in range(3)]
            pages[0].save(tmp / "s.pdf", "PDF", resolution=200, save_all=True, append_images=pages[1:])
            wanted.append((f"{TITLE} (scan).pdf", tmp / "s.pdf"))
        for name, path in wanted:
            add_version(api, book["id"], detail.get("path"), name, path)
    finally:
        for p in tmp.iterdir():
            p.unlink()
        tmp.rmdir()
    time.sleep(1)
    wait_jobs(api, ("book_quality",))  # the labels come from the book_quality job
    detail = api.get(f"/api/comics/{book['id']}").json()
    info = detail["book_files"]
    versions = info["versions"]
    assert "epub" in versions and "pdf" in versions, versions
    labels = {f["id"]: (f["quality"] or {}).get("auto") for f in info["files"]}
    assert all(labels[i] for fam in versions.values() for i in fam["ids"]), labels  # every version measured
    pdf_ids = versions["pdf"]["ids"]
    api.put(f"/api/comics/{pdf_ids[-1]}/version/quality", json={"label": "low"}).raise_for_status()
    return {"book": book["id"], "info": api.get(f"/api/comics/{book['id']}").json()["book_files"]}


def wait_jobs(api: httpx.Client, types: tuple[str, ...]) -> None:
    for _ in range(90):
        jobs = api.get("/api/jobs").json()
        rows = jobs.get("items", jobs) if isinstance(jobs, dict) else jobs
        if not any(j["type"] in types and j["status"] in ("queued", "running") for j in rows):
            return
        time.sleep(1)


def add_version(api: httpx.Client, book_id: int, book_path: str | None, name: str, path: Path) -> None:
    """Upload onto the book page ("Another quality version"). An upload needs 10 GB free on the library's disk: on a
    smaller one (a sample library in a tmpfs /tmp) with ``RC_LIBRARY_DIR`` set, the file is written next to the book,
    scanned and linked by hand instead (the "Add a file" dialog's path)."""
    r = api.put(f"/api/comics/{book_id}/book/upload", params={"name": name, "role": "version"}, content=path.read_bytes())
    if r.status_code != 507:
        r.raise_for_status()
        return
    if not os.environ.get("RC_LIBRARY_DIR") or not book_path:
        sys.exit("the library disk has less than 10 GB free: set RC_LIBRARY_DIR to write the files directly")
    target = Path(book_path).parent / name
    target.write_bytes(path.read_bytes())
    old = time.time() - 3600
    os.utime(target, (old, old))  # not "still being copied" for the scanner
    api.post("/api/jobs", json={"type": "scan"}).raise_for_status()
    time.sleep(1)
    wait_jobs(api, ("scan", "scan_paths"))
    found = api.get("/api/comics", params={"q": Path(name).stem[:40], "size": 50}).json()["items"]
    new = next((c for c in found if c["file_name"] == name), None)
    if new is None:  # a format of a book is not listed: look among the candidates
        cands = api.get(f"/api/comics/{book_id}/book/candidates", params={"want": "files", "q": name[:30]}).json()
        new = next(c for c in cands if c["file_name"] == name)
    api.post(f"/api/comics/{new['id']}/book", json={"book_id": book_id, "role": "format"}).raise_for_status()


def settle(page: Page) -> None:
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(400)


def fulfill_json(route: Route, body) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def book_page(page: Page, c: dict) -> None:
    page.goto(FRONT + f"/comic/{c['book']}")
    settle(page)
    page.locator(".book-versions").first.scroll_into_view_if_needed()
    assert page.locator(".book-versions").count() == 2, "two formats with versions"
    assert page.locator(".book-version .quality-badge").count() == 4
    read = page.locator(".detail-info a.btn-primary").first
    assert read.get_attribute("href") == f"/read/{c['info']['read_id']}", read.get_attribute("href")


def read_version(page: Page, c: dict) -> None:
    page.goto(FRONT + f"/comic/{c['book']}")
    settle(page)
    epub = c["info"]["versions"]["epub"]
    other = next(i for i in epub["ids"] if i != epub["default_id"])
    row = page.locator(".book-version").filter(has=page.locator(f"a[href='/comic/{other}'], .strong")).filter(
        has_text=next(f["file_name"] for f in c["info"]["files"] if f["id"] == other))
    row.get_by_role("button", name="Czytaj tę wersję").click()
    page.wait_for_url(lambda u: f"/read/{other}?version=1" in u, timeout=15000)
    page.goto(FRONT + f"/comic/{c['book']}")
    settle(page)
    href = page.locator(".detail-info a.btn-primary").first.get_attribute("href")
    assert href == f"/read/{other}", href
    page.locator(".book-versions").first.scroll_into_view_if_needed()


def drop_dialog(page: Page, c: dict) -> None:
    page.goto(FRONT + f"/comic/{c['book']}")
    settle(page)
    page.locator("input[type=file]").first.set_input_files(
        files=[{"name": f"{TITLE} (another).epub", "mimeType": "application/epub+zip", "buffer": b"PK"}])
    page.wait_for_timeout(300)
    dialog = page.locator(".modal").last
    assert dialog.get_by_role("radio", name="Inna wersja jakości").get_attribute("aria-checked") == "true"


def dump_card(page: Page, c: dict) -> None:
    def answer(route: Route) -> None:
        res = route.fetch()
        data = res.json()
        item = next((i for i in data["items"] if i["comic"]["file_name"] == "Waiting Novel.epub"), None)
        if item is not None:
            item["book_version"] = {"book_id": c["book"], "title": TITLE + " — and a subtitle that goes on and on",
                                    "family": "epub", "format": "EPUB", "versions": 2, "room": True}
        fulfill_json(route, data)

    page.route("**/api/dump?*", answer)
    page.goto(FRONT + "/dump")
    settle(page)
    box = page.locator(".book-version-box").first
    box.scroll_into_view_if_needed()
    assert box.get_by_role("button", name="Dodaj jako inną wersję jakości").is_visible()


def duplicates(page: Page, c: dict) -> None:
    files = [f for f in c["info"]["files"] if f["file_ext"] == ".epub"][:2]

    def answer(route: Route) -> None:
        detail = [httpx_get(f"/api/comics/{f['id']}") for f in files]
        members = [{**d, "path": d.get("path") or f["file_name"], "file_size": f["file_size"], "file_ext": ".epub",
                    "library_name": "Books", "is_dump": False, "quality": None, "original_date": None,
                    "protected": None, "best": n == 0} for n, (d, f) in enumerate(zip(detail, files))]
        fulfill_json(route, [{"id": 999999, "reason": "book_title", "status": "pending", "created_at": "2026-11-05T10:00:00Z",
                              "best_id": files[0]["id"], "size": files[0]["file_size"], "members": members,
                              "versions": {"ok": True, "reason": None, "book_id": files[0]["id"], "join": [files[1]["id"]]}}])

    page.route("**/api/duplicates?*", answer)
    page.route("**/api/duplicates", answer)
    page.goto(FRONT + "/duplicates")
    settle(page)
    button = page.get_by_role("button", name="Zachowaj jako wersje jakości").first
    button.scroll_into_view_if_needed()
    assert button.is_enabled()


_api: httpx.Client | None = None


def httpx_get(path: str) -> dict:
    return _api.get(path).json()


STATES = {"book_page": book_page, "read_version": read_version, "drop_dialog": drop_dialog, "dump_card": dump_card,
          "duplicates": duplicates}


def main() -> int:
    global _api
    write_guard.require(write_guard.parser(__doc__.split("\n\n")[0]).parse_args(), "ui_book_versions.py")
    OUT.mkdir(parents=True, exist_ok=True)
    api = httpx.Client(base_url=API, headers={"X-Requested-With": "RealLibrary"}, timeout=60)
    if api.post("/api/auth/login", json={"username": USER, "password": PASS}).status_code != 200:
        sys.exit("cannot sign in: set RC_USER / RC_PASS")
    _api = api
    c = setup(api)
    failures: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        for size, (w, h, phone) in SIZES.items():
            ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=2 if phone else 1,
                                      is_mobile=phone, has_touch=phone, locale="pl-PL")
            ctx.add_init_script("localStorage.setItem('rc-lang', 'pl')")
            page = ctx.new_page()
            page.goto(FRONT + "/login", wait_until="networkidle")
            page.locator("input").first.fill(USER)
            page.locator("input[type=password]").first.fill(PASS)
            page.keyboard.press("Enter")
            page.wait_for_url(lambda u: not u.endswith("/login"), timeout=15000)
            page.close()
            for name, state in STATES.items():
                page = ctx.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)[:200]))
                try:
                    state(page, c)
                    m = page.evaluate(MEASURE)
                except Exception as e:
                    failures.append(f"{size} {name}: {type(e).__name__}: {str(e).splitlines()[0][:200] if str(e) else ''}")
                    page.screenshot(path=OUT / f"versions-{size}-{name}-failed.png")
                    page.close()
                    continue
                page.screenshot(path=OUT / f"versions-{size}-{name}.png", full_page=not phone)
                wide = m["scrollWidth"] > m["clientWidth"]
                print(f"{size} {name}: scrollWidth {m['scrollWidth']} / clientWidth {m['clientWidth']}"
                      f"{'  WIDE' if wide else ''}, {len(m['offenders'])} element(s) past the edge")
                for o in m["offenders"]:
                    print(f"    {o['el']}  left {o['left']} right {o['right']} width {o['width']}  {o['text']!r}")
                if wide or m["offenders"]:
                    failures.append(f"{size} {name}: wider than the screen")
                if errors:
                    failures.append(f"{size} {name}: page errors {errors}")
                page.close()
            ctx.close()
            # the choice made by "Read this version" belongs to this check: back to the default for the next width
            api.post(f"/api/comics/{c['info']['versions']['epub']['default_id']}/version/choose")
        browser.close()
    for f in failures:
        print("FAIL", f)
    print("ok" if not failures else f"{len(failures)} failure(s)", "- screenshots in", OUT)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
