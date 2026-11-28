#!/usr/bin/env python3
"""Browser check of the Duplicates page (0.34): a copy already in a library is marked ("In library: <name>"), and
ticking every copy of a group asks first ("Keep one (recommended)" unticks the best copy; "Delete all" leaves
them ticked and the page warns). Deletes nothing. Screenshots in the Polish UI at desktop and phone sizes.

Needs a running app (the built frontend served by the backend, or the dev server) with at least one pending
duplicates group that holds a library copy and a Dump copy (the sample library has one: "APK 1 copy.cbz" in the
Dump is the same file as "The Amazing Paper Knight 001" in Comics; run "Find duplicates" first), an admin account
and Playwright (see scripts/ui_smoke.py). Never against a library in use.

    backend/.venv/bin/python scripts/ui_duplicates.py --i-know-this-writes

It signs in as an admin: it runs only with --i-know-this-writes (or RC_ALLOW_DESTRUCTIVE=1), scripts/write_guard.py.

Environment: RC_FRONTEND_URL (default http://localhost:8765), RC_URL (API, default the same), RC_USER / RC_PASS
(default admin / adminpass123), RC_SHOTS (default ./shots).
"""

import os
import sys
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import write_guard  # noqa: E402

FRONT = os.environ.get("RC_FRONTEND_URL", "http://localhost:8765")
API = os.environ.get("RC_URL", FRONT)
USER = os.environ.get("RC_USER", "admin")
PASS = os.environ.get("RC_PASS", "adminpass123")
OUT = Path(os.environ.get("RC_SHOTS", "shots"))


def main() -> int:
    write_guard.require(write_guard.parser(__doc__.split("\n\n")[0]).parse_args(), "ui_duplicates.py")
    OUT.mkdir(parents=True, exist_ok=True)
    api = httpx.Client(base_url=API, headers={"X-Requested-With": "RealLibrary"})
    if api.post("/api/auth/login", json={"username": USER, "password": PASS}).status_code != 200:
        sys.exit("cannot sign in: set RC_USER / RC_PASS")
    groups = api.get("/api/duplicates").json()
    group = next((g for g in groups if {m["is_dump"] for m in g["members"]} == {True, False}), None)
    if group is None:
        sys.exit("no pending duplicates group with a library copy and a Dump copy")
    best = group["best_id"] or group["members"][0]["id"]
    failures: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        for size, (w, h) in {"desktop": (1366, 900), "phone": (390, 844)}.items():
            ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=size == "phone",
                                      has_touch=size == "phone")
            ctx.add_init_script("localStorage.setItem('rc-lang', 'pl')")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)[:200]))
            page.goto(FRONT + "/login", wait_until="networkidle")
            page.locator("input").first.fill(USER)
            page.locator("input[type=password]").first.fill(PASS)
            page.keyboard.press("Enter")
            page.wait_for_url(lambda u: not u.endswith("/login"), timeout=15000)
            page.goto(FRONT + "/duplicates", wait_until="networkidle")

            section = page.locator("section.dup-group").filter(has=page.locator(f'a[href="/comic/{best}"]')).first
            cards = section.locator(".dup-member")
            library_cards = section.locator(".dup-member.in-library")
            expect(library_cards).to_have_count(sum(1 for m in group["members"] if not m["is_dump"]))
            expect(library_cards.first.locator(".fmt-library")).to_contain_text("W bibliotece")
            dump_bg = cards.filter(has_not=page.locator(".fmt-library")).first.evaluate(
                "e => getComputedStyle(e).backgroundColor")
            lib_bg = library_cards.first.evaluate("e => getComputedStyle(e).backgroundColor")
            if dump_bg == lib_bg:
                failures.append(f"{size}: the library copy looks like the Dump copy ({lib_bg})")
            section.scroll_into_view_if_needed()
            section.screenshot(path=OUT / f"dup-{size}-library-copy.png")
            for theme in ("dark",):
                page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
                section.screenshot(path=OUT / f"dup-{size}-library-copy-{theme}.png")
                page.evaluate("document.documentElement.dataset.theme = 'light'")

            boxes = section.locator("input[type=checkbox]")
            for i in range(boxes.count()):
                boxes.nth(i).check()
            dialog = page.get_by_role("dialog")
            expect(dialog).to_contain_text("Zaznaczasz wszystkie kopie tego pliku")
            page.screenshot(path=OUT / f"dup-{size}-dialog.png")
            dialog.get_by_role("button", name="Zostaw jedną (zalecane)").click()
            expect(dialog).to_have_count(0)
            best_box = section.locator(".dup-member").filter(has=page.locator(f'a[href="/comic/{best}"]')) \
                .locator("input[type=checkbox]")
            if best_box.is_checked():
                failures.append(f"{size}: 'Keep one' left the best copy ticked")
            if section.locator("input[type=checkbox]:checked").count() != boxes.count() - 1:
                failures.append(f"{size}: 'Keep one' should untick exactly one copy")

            best_box.check()  # every copy again: this time "Delete all"
            dialog.get_by_role("button", name="Usuń wszystkie").click()
            expect(section.locator(".dup-warning")).to_contain_text("Nie zostanie żadna kopia")
            expect(page.locator(".bulk-bar .dup-warning")).to_contain_text("Grupy bez pozostawionej kopii: 1")
            page.locator(".bulk-bar .btn-danger").click()
            confirm = page.get_by_role("dialog")
            expect(confirm).to_contain_text("Te grupy tracą wszystkie kopie")
            page.screenshot(path=OUT / f"dup-{size}-confirm-all.png")
            confirm.get_by_role("button", name="Anuluj").click()  # nothing is deleted
            if errors:
                failures.append(f"{size}: page errors {errors}")
            ctx.close()
        browser.close()
    for f in failures:
        print("FAIL", f)
    print("ok" if not failures else f"{len(failures)} failure(s)", "- screenshots in", OUT)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
