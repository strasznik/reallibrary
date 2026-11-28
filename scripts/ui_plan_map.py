#!/usr/bin/env python3
"""Browser check of the reading-plan map (0.43): the map scrolls inside a box no taller than the screen (both
scrollbars in view), a mouse drag pans it both ways, a press that barely moves still opens a step, a drag that
starts on a step does not open it, the wheel scrolls the box natively, touch keeps the browser's own scrolling.
Opens and scrolls only; changes nothing in the app. Screenshots in the Polish UI at desktop and phone sizes.

Needs a running app (the built frontend served by the backend) with a reading plan wider and taller than the screen,
an admin account and Playwright (see scripts/ui_smoke.py). Plans come from an AI job, so for a local check seed a
made-up one into the test database first (needs at least one comic; uses the first comics it finds):

    backend/.venv/bin/python scripts/ui_plan_map.py --i-know-this-writes --seed-db /tmp/rltest/data/reallibrary.db
    backend/.venv/bin/python scripts/ui_plan_map.py --i-know-this-writes

Never against a library in use (and never --seed-db on the database of one). Both forms run only with
--i-know-this-writes (or RC_ALLOW_DESTRUCTIVE=1): scripts/write_guard.py.

Environment: RC_FRONTEND_URL (default http://localhost:8765), RC_URL (API, default the same), RC_USER / RC_PASS
(default admin / adminpass123), RC_SHOTS (default ./shots), RC_PLAN_ID (default the newest plan).
"""

import json
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import write_guard  # noqa: E402

FRONT = os.environ.get("RC_FRONTEND_URL", "http://localhost:8765")
API = os.environ.get("RC_URL", FRONT)
USER = os.environ.get("RC_USER", "admin")
PASS = os.environ.get("RC_PASS", "adminpass123")
OUT = Path(os.environ.get("RC_SHOTS", "shots"))


def seed(db_path: str) -> int:
    """A made-up plan: one start, a row of 10 steps, a row of 10 more, one end (wide and tall on any screen)."""
    con = sqlite3.connect(db_path)
    ids = [r[0] for r in con.execute("SELECT id FROM comics WHERE NOT missing AND NOT trashed ORDER BY id LIMIT 4")]
    if not ids:
        sys.exit("the database has no comics to put in a plan")
    nodes = [{"key": "start", "label": "Start here", "note": None, "phase": "Start", "comic_ids": [ids[0]]}]
    edges = []
    for i in range(10):
        nodes.append({"key": f"a{i}", "label": f"Branch {i + 1}", "note": "A side story", "phase": "Middle",
                      "comic_ids": [ids[i % len(ids)]] if i % 3 else []})
        nodes.append({"key": f"b{i}", "label": f"Follow-up {i + 1}", "note": None, "phase": "Later",
                      "comic_ids": ids[:2] if i == 4 else [ids[(i + 1) % len(ids)]]})
        edges += [{"from": "start", "to": f"a{i}", "optional": i % 2 == 1},
                  {"from": f"a{i}", "to": f"b{i}", "optional": False},
                  {"from": f"b{i}", "to": "end", "optional": False}]
    nodes.append({"key": "end", "label": "The end", "note": None, "phase": "End", "comic_ids": [ids[-1]]})
    cur = con.execute(
        "INSERT INTO reading_plans (universe, kind, title, summary, focus, plan_json, source, language, created_at)"
        " VALUES (?, 'comic', ?, ?, NULL, ?, 'ai:test', 'en', ?)",
        ("Test Universe", "Map check plan", "A made-up plan for the map check.",
         json.dumps({"nodes": nodes, "edges": edges}), datetime.now(UTC).replace(tzinfo=None).isoformat(" ")),
    )
    con.commit()
    return cur.lastrowid


def box_state(page) -> dict:
    return page.evaluate("""() => {
      const b = document.querySelector('.plan-map-scroll');
      const r = b.getBoundingClientRect();
      const cs = getComputedStyle(b);
      return {top: r.top, bottom: r.bottom, height: r.height, vh: innerHeight, sl: b.scrollLeft, st: b.scrollTop,
              bar: (() => { const t = document.querySelector('.topbar');
                            return t && getComputedStyle(t).display !== 'none' ? t.getBoundingClientRect().height : 0; })(),
              sw: b.scrollWidth, cw: b.clientWidth, sh: b.scrollHeight, ch: b.clientHeight,
              touch: cs.touchAction, cursor: cs.cursor};
    }""")


def main() -> int:
    ap = write_guard.parser(__doc__.split("\n\n")[0])
    ap.add_argument("--seed-db", help="insert a made-up wide plan into this SQLite database, print its id and stop")
    args = ap.parse_args()
    write_guard.require(args, "ui_plan_map.py")
    if args.seed_db:
        print(seed(args.seed_db))
        return 0

    import httpx
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    api = httpx.Client(base_url=API, headers={"X-Requested-With": "RealLibrary"})
    if api.post("/api/auth/login", json={"username": USER, "password": PASS}).status_code != 200:
        sys.exit("cannot sign in: set RC_USER / RC_PASS")
    plan_id = os.environ.get("RC_PLAN_ID") or next((p["id"] for p in api.get("/api/plans").json()), None)
    if plan_id is None:
        sys.exit("no reading plan: seed one with --seed-db")
    url = f"{FRONT}/plans/{plan_id}"
    failures: list[str] = []

    def check(ok: bool, what: str, size: str, detail) -> None:
        print(("ok   " if ok else "FAIL ") + f"[{size}] {what}: {detail}")
        if not ok:
            failures.append(f"[{size}] {what}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        for size, (w, h) in {"desktop": (1366, 900), "tablet": (820, 1180), "phone": (390, 844)}.items():
            touch = size != "desktop"
            ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=size == "phone", has_touch=touch)
            ctx.add_init_script("localStorage.setItem('rc-lang', 'pl')")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)[:200]))
            page.goto(FRONT + "/login", wait_until="networkidle")
            page.locator("input").first.fill(USER)
            page.locator("input[type=password]").first.fill(PASS)
            page.keyboard.press("Enter")
            page.wait_for_url(lambda u: not u.endswith("/login"), timeout=15000)
            page.goto(url, wait_until="networkidle")
            box = page.locator(".plan-map-scroll")
            box.wait_for()
            box.evaluate("b => b.scrollIntoView({block: 'start'})")
            page.wait_for_timeout(200)
            s = box_state(page)
            # the box's top just under the sticky top bar (phones, tablets) or at the top: its bottom is on screen
            check(s["height"] + s["bar"] <= s["vh"] + 1, "box bottom (both scrollbars) inside the screen", size,
                  f"top bar {s['bar']:.0f} + box {s['height']:.0f}, screen {s['vh']}")
            check(s["height"] >= 0.6 * s["vh"] - 1, "box at least 60% of the screen tall", size,
                  f"{s['height']:.0f} of {s['vh']}")
            check(s["sw"] > s["cw"] and s["sh"] > s["ch"], "the map scrolls both ways inside the box", size,
                  f"scroll {s['sw']}x{s['sh']} in {s['cw']}x{s['ch']}")
            check(s["touch"] == "pan-x pan-y", "touch-action pan-x pan-y", size, s["touch"])
            page.screenshot(path=str(OUT / f"plan-map-{size}.png"))

            if not touch:
                check(s["cursor"] == "grab", "grab cursor", size, s["cursor"])
                r = box.bounding_box()
                # an empty spot: the gap between the first row (start node) and the left edge
                x, y = r["x"] + 30, r["y"] + 60
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x - 40, y - 10, steps=4)
                grabbing = box.evaluate("b => b.classList.contains('dragging') && getComputedStyle(b).cursor")
                page.mouse.move(x - 260, y - 180, steps=10)
                page.mouse.up()
                a = box_state(page)
                check(grabbing == "grabbing", "grabbing cursor while dragging", size, grabbing)
                check(a["sl"] - s["sl"] >= 200 and a["st"] - s["st"] >= 120, "a mouse drag pans the box", size,
                      f"scrollLeft {s['sl']}->{a['sl']}, scrollTop {s['st']}->{a['st']}")
                sel = page.evaluate("() => String(getSelection())")
                check(sel == "", "no text selected after the drag", size, repr(sel[:40]))

                before = page.url
                link = page.locator("a.plan-node").first
                link.scroll_into_view_if_needed()
                lb = link.bounding_box()
                cx, cy = lb["x"] + lb["width"] / 2, lb["y"] + 40
                page.mouse.move(cx, cy)
                page.mouse.down()
                page.mouse.move(cx + 60, cy + 30, steps=8)
                page.mouse.up()
                page.wait_for_timeout(300)
                check(page.url == before, "a drag that starts on a step does not open it", size, page.url)

                lb = link.bounding_box()
                cx, cy = lb["x"] + lb["width"] / 2, lb["y"] + 40
                page.mouse.move(cx, cy)
                page.mouse.down()
                page.mouse.move(cx + 3, cy + 2, steps=2)
                page.mouse.up()
                try:
                    page.wait_for_url(lambda u: "/comic/" in u, timeout=5000)
                    check(True, "a press that moves 3 px opens the step", size, page.url)
                except PlaywrightTimeout:
                    check(False, "a press that moves 3 px opens the step", size, page.url)

                page.goto(url, wait_until="networkidle")
                box.wait_for()
                box.evaluate("b => b.scrollIntoView({block: 'start'})")
                r = box.bounding_box()
                st0 = box.evaluate("b => b.scrollTop")
                page.mouse.move(r["x"] + 30, r["y"] + 60)
                page.mouse.wheel(0, 300)
                page.wait_for_timeout(400)
                st1 = box.evaluate("b => b.scrollTop")
                check(st1 > st0, "the wheel scrolls the box", size, f"scrollTop {st0}->{st1}")
            else:
                before = page.url
                page.locator("a.plan-node").first.tap()
                try:
                    page.wait_for_url(lambda u: "/comic/" in u, timeout=5000)
                    check(True, "a tap opens the step", size, page.url)
                except PlaywrightTimeout:
                    check(False, "a tap opens the step", size, before)
            check(not errors, "no page errors", size, errors)
            ctx.close()
        browser.close()
    print("FAILED: " + ", ".join(failures) if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
