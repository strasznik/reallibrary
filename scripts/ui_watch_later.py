#!/usr/bin/env python3
"""Browser check: the EXPERIMENTAL YouTube section's pages (kind watch_later) on a throw-away instance (it signs in as an admin; it changes
nothing but the browser's own remembered list style).

* The list in every style of the registry (``frontend/src/watchStyles.ts``: Study rows, the Video grid), chosen on the
  page's style switch, at phone widths (360 and 412 px, Polish UI) and a tablet width (820 px): nothing scrolls
  sideways; the Video grid has two columns on a phone; the pick is remembered after a reload.
* A video's page (the player, the description, the actions) at the same widths.
* The bookmarklet's window on a YouTube address (opened directly, so only the address arrives): it offers the Watch
  later form (quality, Save) to an administrator; nothing is saved.
* Admin -> Libraries, the YouTube group at 360 px (Polish): the warning, the switches, a made-up cookies file
  uploaded and deleted again (its content never shows).
* With RC_WIZARD_URL (a fresh instance whose setup is not done): the wizard's "Turn on the YouTube section?" screen at 360 px
  (English)
  (the warning, Yes, the style choice); then that instance's setup is finished through the API without the YouTube section
  and Admin -> Libraries shows the warning when the YouTube type is picked in the add form (nothing is added).

    backend/.venv/bin/python scripts/ui_watch_later.py --i-know-this-writes

Needs a running app with a YouTube library holding at least one downloaded video (the DEV placeholders of
``dev/manifest.example.json`` do: two video folders the scan finds). Environment: RC_FRONTEND_URL (default
http://127.0.0.1:8765), RC_USER / RC_PASS (default admin / adminpass123), RC_SHOTS (default ./shots).
"""

import os
import sys
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import write_guard
from ui_phone_overflow import MEASURE

FRONT = os.environ.get("RC_FRONTEND_URL", "http://127.0.0.1:8765").rstrip("/")
USER = os.environ.get("RC_USER", "admin")
PASS = os.environ.get("RC_PASS", "adminpass123")
OUT = Path(os.environ.get("RC_SHOTS", "shots"))
H = {"X-Requested-With": "RealLibrary"}
SIZES = {"360": (360, 780), "412": (412, 915), "820": (820, 1180)}
COOKIES = ("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t1999999999\tPREF\tmade-up-value\n")
STYLES = ("study", "video")


def wide(page) -> list[str]:
    m = page.evaluate(MEASURE)
    out = []
    if m["scrollWidth"] > m["clientWidth"]:
        out.append(f"page {m['scrollWidth']} px wide on {m['clientWidth']}")
    out += [f"{o['el']} reaches {o['right']} px ({o['text']!r})" for o in m["offenders"][:5]]
    return out


def phone(browser, cookies, lang="pl"):
    ctx = browser.new_context(viewport={"width": 360, "height": 780})
    ctx.add_cookies(cookies)
    ctx.add_init_script(f"localStorage.setItem('rc-lang', '{lang}')")
    return ctx, ctx.new_page()


def settings_group(browser, cookies) -> list[str]:
    """Admin -> Libraries -> Articles and YouTube: the warning, a made-up cookies file uploaded and deleted."""
    out = []
    ctx, page = phone(browser, cookies)
    page.goto(f"{FRONT}/admin#set-watch_later_download")
    try:
        page.wait_for_selector("[data-testid=watch-later-settings-warning]", timeout=10000)
    except Exception:  # noqa: BLE001
        page.screenshot(path=str(OUT / "watch-settings.png"), full_page=True)
        ctx.close()
        return ["Admin -> Libraries did not open the YouTube group"]
    page.set_input_files("#watch-later-cookies input[type=file]",
                         files=[{"name": "cookies.txt", "mimeType": "text/plain", "buffer": COOKIES.encode()}])
    page.wait_for_timeout(1200)
    text = page.inner_text("#watch-later-cookies")
    if "made-up-value" in page.content():
        out.append("the cookies' content shows on the page")
    if "1" not in text:
        out.append("the uploaded cookies file is not shown as in use")
    out += [f"settings: {x}" for x in wide(page)]
    page.screenshot(path=str(OUT / "watch-settings.png"), full_page=True)
    page.locator("#watch-later-cookies button").last.click()  # "Delete the cookies"
    page.wait_for_timeout(800)
    ctx.close()
    return out


def wizard_and_libraries(browser, url: str) -> list[str]:
    out = []
    with httpx.Client(base_url=url, headers=H, timeout=30) as api:
        if api.post("/api/setup/account", json={"username": USER, "password": PASS}).status_code == 409:
            api.post("/api/auth/login", json={"username": USER, "password": PASS}).raise_for_status()
        cookies = [{"name": c.name, "value": c.value, "url": url} for c in api.cookies.jar]
        ctx, page = phone(browser, cookies, "en")  # the wizard in English (its language is a question of its own)
        page.goto(url + "/")
        question = page.get_by_text("Turn on the YouTube section? (experimental)").first
        for _ in range(40):
            page.wait_for_timeout(400)
            if question.count() and question.is_visible():
                break
            page.get_by_role("button", name="Next step").first.click()
        else:
            page.screenshot(path=str(OUT / "watch-wizard.png"), full_page=True)
            ctx.close()
            return ["the wizard did not reach the YouTube question"]
        if not page.locator("[data-testid=setup-watch-warning]").count():
            out.append("the wizard's YouTube question has no warning")
        page.get_by_text("Yes, I understand: turn it on").first.click()
        page.wait_for_timeout(400)
        if not page.get_by_role("radio", name="Video").count():
            out.append("the style choice did not show after Yes")
        out += [f"wizard: {x}" for x in wide(page)]
        page.screenshot(path=str(OUT / "watch-wizard.png"), full_page=True)
        ctx.close()
        lib = api.get("/api/setup/status").json()["prefills"]["library_dir"]
        body = {"libraries": [{"kind": "comic", "name": "Comics", "path": lib + "/Comics", "enabled": True}],
                "dump_path": lib + "/Dump", "trash_path": lib + "/_Trash", "storage_mode": "all_ssd",
                "sources": {"comicvine_auto": False, "isbn_lookup_auto": False, "audiobook_web_covers": False},
                "watch": {"force_polling": False, "poll_seconds": 600}, "allow_registration": False,
                "scan_now": False, "language": "en", "watch_later": {"enabled": False}}
        api.post("/api/setup/finish", json=body).raise_for_status()
        cookies = [{"name": c.name, "value": c.value, "url": url} for c in api.cookies.jar]
    ctx, page = phone(browser, cookies)
    page.goto(url + "/admin/libraries")
    add = page.locator("section.panel", has=page.locator(".panel-title", has_text="Dodaj bibliotekę"))
    picker = add.locator("select:has(option[value=watch_later])")  # the add form only: a row's select would save
    picker.wait_for()
    picker.select_option("watch_later")
    page.wait_for_timeout(300)
    if not page.locator("[data-testid=watch-later-warning]").count():
        out.append("Admin -> Libraries shows no warning for the YouTube kind")
    out += [f"libraries: {x}" for x in wide(page)]
    page.screenshot(path=str(OUT / "watch-libraries.png"), full_page=True)
    ctx.close()
    return out


def main() -> None:
    write_guard.require(write_guard.parser(__doc__.split("\n\n")[0]).parse_args(), "ui_watch_later.py")
    OUT.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    with httpx.Client(base_url=FRONT, headers=H, timeout=30) as api:
        api.post("/api/auth/login", json={"username": USER, "password": PASS}).raise_for_status()
        listing = api.get("/api/watch-later").json()
        lib_id = listing["library_id"]
        ready = [i for i in listing["items"] if i["status"] == "ready"]
        if lib_id is None or not ready:
            sys.exit("ui_watch_later.py: needs a YouTube library with a downloaded video")
        cookies = [{"name": c.name, "value": c.value, "url": FRONT} for c in api.cookies.jar]
    vid = ready[0]["id"]
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        for size, (w, h) in SIZES.items():
            ctx = browser.new_context(viewport={"width": w, "height": h})
            ctx.add_cookies(cookies)
            ctx.add_init_script("localStorage.setItem('rc-lang', 'pl')")
            page = ctx.new_page()
            for style in STYLES:
                page.goto(f"{FRONT}/library/{lib_id}")
                page.wait_for_selector("[data-testid=watch-style]")
                page.click(f"[data-testid=watch-style] [data-style={style}]")
                page.wait_for_timeout(400)
                if style == "video" and page.locator(".watch-grid").count() == 0:
                    problems.append(f"{size}: the Video style shows no grid")
                if style == "study" and page.locator(".watch-study").count() == 0:
                    problems.append(f"{size}: the Study style shows no rows")
                if style == "video" and w <= 412:
                    tops = page.eval_on_selector_all(".watch-grid > .watch-item", "els => els.slice(0, 2).map(e => e.getBoundingClientRect().top)")
                    if len(tops) == 2 and abs(tops[0] - tops[1]) > 1:
                        problems.append(f"{size}: the Video grid is not two columns on a phone")
                problems += [f"{size} list ({style}): {x}" for x in wide(page)]
                page.screenshot(path=str(OUT / f"watch-list-{style}-{size}.png"), full_page=True)
            page.reload()  # the pick (video, the last one) is remembered in this browser
            page.wait_for_selector("[data-testid=watch-list]")
            if page.locator(".watch-grid").count() == 0:
                problems.append(f"{size}: the picked style was not remembered after a reload")
            page.goto(f"{FRONT}/watch-later/{vid}")
            page.wait_for_selector("[data-testid=video-player]")
            page.wait_for_timeout(500)
            problems += [f"{size} video page: {x}" for x in wide(page)]
            page.screenshot(path=str(OUT / f"watch-video-{size}.png"), full_page=True)
            if size == "412":
                page.goto(f"{FRONT}/save-article?url=" + "https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DAa1Bb2Cc3Dd"
                          + "&title=How%20Tide%20Clocks%20Work%20-%20YouTube")
                try:
                    page.wait_for_selector("[data-testid=save-watch]", timeout=8000)
                except Exception:  # noqa: BLE001 - reported below
                    problems.append("the bookmarklet's window did not offer the YouTube section on a YouTube address")
                problems += [f"bookmarklet window: {x}" for x in wide(page)]
                page.screenshot(path=str(OUT / "watch-bookmarklet.png"), full_page=True)
            ctx.close()
        problems += settings_group(browser, cookies)
        if os.environ.get("RC_WIZARD_URL"):
            problems += wizard_and_libraries(browser, os.environ["RC_WIZARD_URL"].rstrip("/"))
        browser.close()
    if problems:
        print("\n".join(problems))
        sys.exit(1)
    print(f"ui_watch_later: ok (screenshots in {OUT})")


if __name__ == "__main__":
    main()
