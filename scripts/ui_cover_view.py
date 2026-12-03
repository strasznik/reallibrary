#!/usr/bin/env python3
"""Browser check: the library page's Covers layout, saved views, the search results' sort and the long press that
starts the selection (on the sample library, scripts/make_sample_library.py).

At 1280 px (English UI):

* Comics -> "Covers": every item as a cover, no series; the format chips TPBs + Omnibuses and the search text
  "Star Wardens" leave only that series' TPBs and omnibuses; "Release year (oldest)" orders them by their own year;
* "Save this view" proposes "Star Wardens · TPB + Omnibus" and saves it; its chip is marked as the page shown;
* the library opened again without parameters comes back in the Covers layout (remembered in this browser), the
  chip is not marked; a click on it brings the layout and every filter back;
* My reading lists the view; Home's search results take a sort, and it is still chosen after a reload;
* Home's comic hits switch between Series and Volumes; the chips TPBs + Omnibuses narrow both (the address keeps
  the layout and the formats); "Open in <library>" lands on the library page with the same layout, formats, search
  text and sort, ready for "Save this view"; Back brings the results again, and the layout picked last comes back
  on a new search;
* a held mouse button on a cover starts the selection with that cover ticked, without opening it.

On a phone (412 px, touch, Polish UI):

* a long press on a series card starts the selection with that series ticked (the page stays where it is); a
  second tap ticks another; "Merge (2)" opens the merge dialog with the two series;
* a finger that moves (a scroll) starts nothing.

Screenshots go to RC_SHOTS. It WRITES (a saved view of the signed-in user; the merge dialog is closed unused): run
it on a throw-away sample library only, with --i-know-this-writes (or RC_ALLOW_DESTRUCTIVE=1, scripts/write_guard.py).

    backend/.venv/bin/python scripts/ui_cover_view.py --i-know-this-writes

Environment: RC_FRONTEND_URL (default http://localhost:8765), RC_URL (API, default the same), RC_USER / RC_PASS
(default admin / adminpass123), RC_SHOTS (default ./shots).
"""

import os
import sys
from pathlib import Path

import httpx
from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import write_guard  # noqa: E402

FRONT = os.environ.get("RC_FRONTEND_URL", "http://localhost:8765")
API = os.environ.get("RC_URL", FRONT)
USER = os.environ.get("RC_USER", "admin")
PASS = os.environ.get("RC_PASS", "adminpass123")
OUT = Path(os.environ.get("RC_SHOTS", "shots"))
SERIES = "Star Wardens"
VIEW_NAME = "Star Wardens · TPB + Omnibus"

problems: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        problems.append(what)


def settle(page: Page) -> None:
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(300)


def card_texts(page: Page) -> list[str]:
    return page.locator(".grid .card").all_inner_texts()


def desktop(p, cookies, comics_id: int, api: httpx.Client) -> None:
    browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.add_init_script("localStorage.setItem('rc-lang', 'en')")
    ctx.add_cookies(cookies)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)[:200]))
    page.goto(f"{FRONT}/library/{comics_id}")
    settle(page)
    page.get_by_role("button", name="Covers", exact=True).click()
    settle(page)
    check("view=comics" in page.url, "the Covers tab opens the layout without series")
    chips = page.locator(".format-chips")
    chips.get_by_role("button", name="TPBs", exact=True).click()
    settle(page)
    chips.get_by_role("button", name="Omnibuses", exact=True).click()
    settle(page)
    page.locator(".search input").fill(SERIES)
    page.wait_for_timeout(600)
    settle(page)
    check("format=tpb%2Comnibus" in page.url or "format=tpb,omnibus" in page.url, f"two formats ticked: {page.url}")
    page.locator("select[aria-label=Sort]").select_option("release_asc")
    settle(page)
    texts = card_texts(page)
    check(len(texts) >= 2 and all(SERIES in t for t in texts), f"only {SERIES} items: {texts}")
    comics = api.get("/api/comics", params={"library_id": comics_id, "q": SERIES, "format": "tpb,omnibus",
                                            "sort": "release_asc"}).json()["items"]
    check({c["format"] for c in comics} <= {"tpb", "omnibus"} and len(comics) == len(texts),
          f"the grid shows the TPBs and omnibuses ({[c['format'] for c in comics]})")
    years = [c["year"] for c in comics if c["year"]]
    check(years == sorted(years), f"release year, oldest first: {years}")
    page.screenshot(path=OUT / "cover-view-covers.png")

    page.get_by_role("button", name="Save this view").click()
    name = page.get_by_test_id("view-name")
    check(name.input_value() == VIEW_NAME, f"proposed name: {name.input_value()!r}")
    page.screenshot(path=OUT / "cover-view-save.png")
    page.get_by_test_id("save-view").click()
    settle(page)
    chip = page.locator(".saved-view-chip", has_text=VIEW_NAME)
    check(chip.count() == 1 and chip.get_attribute("aria-current") == "page", "the saved view's chip marks the page")

    page.goto(f"{FRONT}/library/{comics_id}")
    page.reload()
    settle(page)
    covers_tab = page.get_by_role("button", name="Covers", exact=True)
    check(covers_tab.get_attribute("aria-pressed") == "true", "the layout is remembered after a reload")
    chip = page.locator(".saved-view-chip", has_text=VIEW_NAME)
    check(chip.get_attribute("aria-current") is None, "the chip is not marked on the plain page")
    every = len(card_texts(page))
    chip.click()
    settle(page)
    texts = card_texts(page)
    check("q=Star" in page.url and "release_asc" in page.url and len(texts) == len(comics) < every,
          f"the chip brings the view back ({page.url}, {len(texts)} of {every})")
    check(page.locator(".search input").input_value() == SERIES, "the search text is back")
    page.screenshot(path=OUT / "cover-view-opened.png")

    page.goto(f"{FRONT}/reading")
    settle(page)
    panel = page.get_by_test_id("saved-views-panel")
    check(panel.get_by_text(VIEW_NAME).count() == 1, "My reading lists the saved view")
    page.screenshot(path=OUT / "cover-view-reading.png", full_page=True)

    page.goto(f"{FRONT}/?q={SERIES.replace(' ', '%20')}")
    settle(page)
    page.get_by_test_id("search-sort").select_option("release_desc")
    settle(page)
    page.reload()
    settle(page)
    check(page.get_by_test_id("search-sort").input_value() == "release_desc", "the search sort is remembered")
    page.screenshot(path=OUT / "cover-view-search.png", full_page=True)
    search_views(page, comics_id, api)

    # a held mouse button on a cover: the selection starts with that cover, the cover does not open
    page.goto(f"{FRONT}/library/{comics_id}?view=comics")
    settle(page)
    box = page.locator(".grid .card").first.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 3)
    page.mouse.down()
    page.wait_for_timeout(800)
    page.mouse.up()
    settle(page)
    check("/library/" in page.url and page.locator(".bulk-bar").count() == 1, "a long mouse press starts the selection")
    check(page.locator(".grid .card.is-selected").count() == 1, "with the pressed cover ticked")
    page.screenshot(path=OUT / "cover-view-mouse-press.png")
    # held much longer: the click after the lift is still not a tap on the new selection button
    page.locator(".bulk-bar").get_by_role("button", name="Cancel").click()
    settle(page)
    box = page.locator(".grid .card").nth(1).bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 3)
    page.mouse.down()
    page.wait_for_timeout(2500)
    page.mouse.up()
    settle(page)
    check(page.locator(".grid .card.is-selected").count() == 1, "a 2.5 s mouse press still leaves its cover ticked")
    check(not errors, f"no page errors {errors}")
    browser.close()


def search_views(page: Page, comics_id: int, api: httpx.Client) -> None:
    """Home's comic hits: Series / Volumes, the format chips, "Open in"."""
    block = page.get_by_test_id("search-comics")
    check(block.count() == 1, "the comic and manga hits have a block of their own")
    block.locator("[data-layout=comics]").click()
    settle(page)
    every = len(card_texts(block))
    check("view=comics" in page.url and every >= 4, f"Volumes: every matching item as a cover ({every})")
    formats = page.get_by_test_id("search-formats")
    formats.get_by_role("button", name="TPBs", exact=True).click()
    settle(page)
    formats.get_by_role("button", name="Omnibuses", exact=True).click()
    settle(page)
    check("format=tpb%2Comnibus" in page.url or "format=tpb,omnibus" in page.url, f"two formats in the address: {page.url}")
    texts = card_texts(block)
    want = api.get("/api/comics", params={"q": SERIES, "kind": "comic,manga", "format": "tpb,omnibus", "limit": 100}).json()
    check(0 < len(texts) == want["total"] < every and all(SERIES in t for t in texts),
          f"Volumes narrowed to the TPBs and omnibuses ({len(texts)} of {every}, API {want['total']})")
    page.screenshot(path=OUT / "cover-view-search-volumes.png", full_page=True)
    # on a slow answer the switch and the chips stay on the page (the previous results stay until the new ones come)
    page.evaluate("""() => { window.__chipsLost = 0; new MutationObserver(() => {
      if (!document.querySelector('[data-testid=search-formats]')) window.__chipsLost++; })
      .observe(document.body, { childList: true, subtree: true }); }""")
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    slow = {"offline": False, "latency": 700, "downloadThroughput": -1, "uploadThroughput": -1}
    cdp.send("Network.emulateNetworkConditions", slow)
    formats.get_by_role("button", name="Issues", exact=True).click()
    page.wait_for_timeout(300)
    busy = block.get_attribute("aria-busy") == "true"
    settle(page)
    formats.get_by_role("button", name="Issues", exact=True).click()
    settle(page)
    cdp.send("Network.emulateNetworkConditions", {**slow, "latency": 0})
    check(page.evaluate("window.__chipsLost") == 0 and busy, "a slow answer keeps the chips on the page (marked busy)")
    block.locator("[data-layout=series]").click()
    settle(page)
    series = card_texts(block)
    check("view=series" in page.url and len(series) >= 1 and all(SERIES in t for t in series),
          f"Series: the series holding those formats ({series})")
    block.locator("[data-layout=comics]").click()
    settle(page)
    home = page.url
    link = page.get_by_test_id("open-in")
    check(link.count() == 1 and "Comics" in link.inner_text(), f"one Open in button: {link.all_inner_texts()}")
    link.click()
    settle(page)
    check(f"/library/{comics_id}?" in page.url and "view=comics" in page.url and "q=Star" in page.url
          and "sort=release_desc" in page.url, f"the library page with the same search: {page.url}")
    check(page.get_by_role("button", name="Covers", exact=True).get_attribute("aria-pressed") == "true", "in Covers")
    lib_chips = page.locator(".format-chips")
    check(all(lib_chips.get_by_role("button", name=n, exact=True).get_attribute("aria-pressed") == "true"
              for n in ("TPBs", "Omnibuses")), "TPBs and Omnibuses ticked on the library page")
    check(page.locator(".search input").input_value() == SERIES, "the search text came along")
    check(len(card_texts(page)) == len(texts), f"the same items ({len(card_texts(page))} / {len(texts)})")
    check(page.get_by_role("button", name="Save this view").is_enabled(), "the view can be saved from there")
    page.screenshot(path=OUT / "cover-view-open-in.png")
    page.go_back()
    settle(page)
    check(page.url == home and len(card_texts(page.get_by_test_id("search-comics"))) == len(texts),
          f"Back brings the narrowed volumes again ({page.url})")
    page.goto(f"{FRONT}/?q=Paper%20Knight")
    settle(page)
    check(page.get_by_test_id("search-layout").locator("[data-layout=comics]").get_attribute("aria-pressed") == "true",
          "a new search opens in the layout picked last")


def long_press(page: Page, cdp, x: float, y: float, move: float = 0, hold: int = 800) -> None:
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    if move:
        for step in range(1, 6):
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y - move * step / 5}]})
    page.wait_for_timeout(hold)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    page.wait_for_timeout(400)


def phone(p, cookies, comics_id: int) -> None:
    browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 412, "height": 915}, device_scale_factor=2.6, is_mobile=True,
                              has_touch=True, locale="pl-PL")
    ctx.add_init_script("localStorage.setItem('rc-lang', 'pl')")
    ctx.add_cookies(cookies)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)[:200]))
    cdp = ctx.new_cdp_session(page)
    page.goto(f"{FRONT}/library/{comics_id}?view=series")
    settle(page)
    url = page.url
    cards = page.locator(".grid .card")
    check(cards.count() >= 2, f"series cards: {cards.count()}")

    # a scroll: the finger moves, nothing starts
    box = cards.first.bounding_box()
    long_press(page, cdp, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, move=40)
    check(page.locator(".bulk-bar").count() == 0 and page.url == url, "a moving finger starts no selection")

    box = cards.first.bounding_box()
    long_press(page, cdp, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    check(page.url == url, "the long press did not open the series")
    check(page.locator(".bulk-bar").count() == 1, "a long press starts the selection")
    check(page.locator(".grid .card.is-selected").count() == 1, "with the pressed series ticked")
    page.screenshot(path=OUT / "cover-view-phone-pressed.png")
    second = page.locator(".grid .card").nth(1).bounding_box()
    page.touchscreen.tap(second["x"] + second["width"] / 2, second["y"] + second["height"] / 2)
    page.wait_for_timeout(300)
    check(page.locator(".grid .card.is-selected").count() == 2, "a second tap ticks another series")
    merge = page.locator(".bulk-bar").get_by_role("button", name="Połącz (2)")
    check(merge.count() == 1 and merge.is_enabled(), "Merge (2) is offered")
    page.screenshot(path=OUT / "cover-view-phone-two.png")
    merge.click()
    page.wait_for_timeout(600)
    dialog = page.locator(".modal-backdrop")
    check(dialog.count() >= 1, "the merge dialog opens")
    page.screenshot(path=OUT / "cover-view-phone-merge.png")
    # a finger held 2.5 s: the series stays ticked after the lift
    page.goto(f"{FRONT}/library/{comics_id}?view=series")
    settle(page)
    third = page.locator(".grid .card").nth(2)
    third.scroll_into_view_if_needed()
    box = third.bounding_box()
    long_press(page, cdp, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, hold=2500)
    check(page.url.endswith("view=series") and page.locator(".grid .card.is-selected").count() == 1,
          "a 2.5 s touch press leaves its series ticked")
    check(not errors, f"no page errors {errors}")
    browser.close()


def main() -> int:
    write_guard.require(write_guard.parser(__doc__.split("\n\n")[0]).parse_args(), "ui_cover_view.py")
    OUT.mkdir(parents=True, exist_ok=True)
    api = httpx.Client(base_url=API, headers={"X-Requested-With": "RealLibrary"}, timeout=30)
    if api.post("/api/auth/login", json={"username": USER, "password": PASS}).status_code != 200:
        sys.exit("cannot sign in: set RC_USER / RC_PASS")
    cookies = [{"name": c.name, "value": c.value, "url": FRONT} for c in api.cookies.jar]
    comics = next((lib["id"] for lib in api.get("/api/libraries").json() if lib["kind"] == "comic" and not lib.get("is_dump")
                   and lib["name"] == "Comics"), None)
    if comics is None:
        sys.exit("no Comics library: set up the sample library first")
    for v in api.get("/api/saved-views").json():  # a second run starts clean
        if v["name"] == VIEW_NAME:
            api.delete(f"/api/saved-views/{v['id']}")
    with sync_playwright() as p:
        desktop(p, cookies, comics, api)
        phone(p, cookies, comics)
    print("ok" if not problems else f"{len(problems)} problem(s)", "- screenshots in", OUT)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
