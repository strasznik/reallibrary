#!/usr/bin/env python3
"""Browser check: saved articles end to end, on a throw-away instance (it WRITES: it saves articles).

* The bookmarklet on a page with a strict Content-Security-Policy (``default-src 'none'``, no connect-src, served by
  this script on another origin): a request from the page to RealLibrary is refused by the page's policy, while the
  bookmarklet (taken from My account, run in the page like a click on a bookmark) opens the app's popup, hands it the
  page, and the article is saved only after the click on Save. The page's ``data:`` picture is stored; its picture on
  a loopback address is refused by the server's address check.
* The setup wizard's "Turn on Articles?" screen (only with RC_WIZARD_URL: a fresh instance whose setup is not done;
  the account is made there, the default answers taken up to that screen, Yes chosen): the fetch switch shows.
* The Articles list and the article page at a phone (360 px) and a tablet (820 px) width: nothing scrolls sideways.
* The saved MHTML copy opens in Chromium from a file (``file://``), with its picture; served over http the browser
  does not render it as a page (why the app shows the original in a sandboxed page of its own).

    backend/.venv/bin/python scripts/ui_articles.py --i-know-this-writes

``page.evaluate`` runs the bookmarklet's code with the browser's own rights, as a bookmark does: the check proves
the popup path (opening the window, postMessage to the app's origin, the user's click), not the click on the bookmark
itself. Environment: RC_FRONTEND_URL (default http://127.0.0.1:8765), RC_USER / RC_PASS (default admin /
adminpass123), RC_SHOTS (default ./shots), RC_PAGE_PORT (the test page, default 8766). The instance needs an Articles
library. Every page here is invented.
"""

import base64
import http.server
import io
import os
import sys
import threading
import time
import urllib.parse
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
PORT = int(os.environ.get("RC_PAGE_PORT", "8766"))
H = {"X-Requested-With": "RealLibrary"}
CSP = "default-src 'none'; img-src data: http://127.0.0.1:9; style-src 'unsafe-inline'"


def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 24), (30, 120, 60)).save(buf, "PNG")
    return buf.getvalue()


PAGE = ("<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Night Trains of the Coast | Example</title>"
        "<meta property='og:site_name' content='Example Travel'></head><body><nav>Home · Trips</nav><article>"
        "<h1>Night Trains of the Coast</h1>"
        "<p>The night train leaves the capital at ten and follows the coast until dawn. Members who are signed in see "
        "this paragraph, which a server fetch without the browser's session would never get.</p>"
        "<p>The sleeping cars have four berths, a small washbasin and a window that opens a little.</p>"
        f"<p><img src='data:image/png;base64,{base64.b64encode(_png()).decode()}' alt='a carriage'></p>"
        "<p><img src='http://127.0.0.1:9/private.png' alt='a picture on a private address'></p>"
        "<p>Breakfast is served in the restaurant car between seven and nine.</p></article>"
        "<footer>Footer</footer></body></html>")


class Handler(http.server.BaseHTTPRequestHandler):
    mhtml: bytes = b""

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/copy.mhtml"):
            body, ctype = self.mhtml, "multipart/related"
        else:
            body, ctype = PAGE.encode(), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def overflow(page) -> list:
    return page.evaluate(MEASURE) if MEASURE else []


def wizard(p, url: str) -> list[str]:
    """The wizard's Articles screen on a fresh instance: its account is made here (or signed in to), then "Next step"
    with the default answers until the question shows."""
    out = []
    with httpx.Client(base_url=url, headers=H, timeout=30) as api:
        if api.post("/api/setup/account", json={"username": USER, "password": PASS}).status_code == 409:
            api.post("/api/auth/login", json={"username": USER, "password": PASS}).raise_for_status()
        cookies = [{"name": c.name, "value": c.value, "url": url} for c in api.cookies.jar]
    browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    ctx.add_cookies(cookies)
    page = ctx.new_page()
    page.goto(url + "/")
    question = page.get_by_text("Turn on Articles?").first
    for _ in range(30):
        page.wait_for_timeout(400)
        if question.count() and question.is_visible():
            break
        page.get_by_role("button", name="Next step").first.click()
    else:
        page.screenshot(path=str(OUT / "articles-wizard-question.png"))
        browser.close()
        return ["the wizard did not reach the Articles question"]
    page.screenshot(path=str(OUT / "articles-wizard-question.png"))
    page.get_by_text("Yes, turn on Articles").first.click()
    page.wait_for_timeout(500)
    page.screenshot(path=str(OUT / "articles-wizard-yes.png"))
    if not page.get_by_text("Fetch saved pages and their pictures").count():
        out.append("the fetch switch did not show after Yes")
    browser.close()
    return out


def main() -> None:
    write_guard.require(write_guard.parser(__doc__.split("\n\n")[0]).parse_args(), "ui_articles.py")
    OUT.mkdir(parents=True, exist_ok=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # another site than the app (127.0.0.1); a new address per run, so a second run is no duplicate
    test_page = f"http://localhost:{PORT}/posts/night-trains?run={int(time.time())}"
    problems: list[str] = []
    if os.environ.get("RC_WIZARD_URL"):
        with sync_playwright() as p:
            problems += wizard(p, os.environ["RC_WIZARD_URL"].rstrip("/"))
    with httpx.Client(base_url=FRONT, headers=H, timeout=30) as api:
        api.post("/api/auth/login", json={"username": USER, "password": PASS}).raise_for_status()
        before = {i["id"] for i in api.get("/api/articles").json()["items"]}
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
            ctx = browser.new_context(viewport={"width": 1100, "height": 900})
            page = ctx.new_page()
            page.goto(f"{FRONT}/login")
            page.fill("input[autocomplete=username]", USER)
            page.fill("input[type=password]", PASS)
            page.keyboard.press("Enter")
            page.wait_for_url(lambda u: "/login" not in u, timeout=15000)
            page.goto(f"{FRONT}/account")
            link = page.locator("a.bookmarklet, a[data-testid=bookmarklet]").first
            link.wait_for(timeout=15000)
            href = link.get_attribute("href") or ""
            assert href.startswith("javascript:"), href[:80]
            code = urllib.parse.unquote(href[len("javascript:"):])
            page.screenshot(path=str(OUT / "articles-account-bookmarklet.png"))
            site = ctx.new_page()
            site.goto(test_page)
            # a no-cors request would reach the app from a page without the policy (an opaque answer); here the
            # page's policy refuses it, and the browser reports the violation
            blocked = site.evaluate(f"""async () => {{
                const seen = [];
                document.addEventListener('securitypolicyviolation', e => seen.push(e.violatedDirective));
                let result;
                try {{ await fetch({FRONT!r} + '/api/articles', {{mode: 'no-cors'}}); result = 'reached'; }}
                catch (e) {{ result = 'blocked'; }}
                await new Promise(r => setTimeout(r, 200));
                return result + ' (violations: ' + seen.join(',') + ')'; }}""")
            print("A request from the page itself:", blocked)
            if not blocked.startswith("blocked") or "connect-src" not in blocked:
                problems.append(f"the test page's policy did not block a direct request: {blocked}")
            with ctx.expect_page(timeout=15000) as popup_info:
                site.evaluate(code)  # what a click on the bookmark runs
            popup = popup_info.value
            popup.wait_for_load_state()
            save = popup.locator("[data-testid=save-article-save]")
            save.wait_for(timeout=15000)
            popup.wait_for_function("document.querySelector('[data-testid=save-article-save]') && "
                                    "!document.querySelector('[data-testid=save-article-save]').disabled", timeout=15000)
            time.sleep(1.0)
            if {i["id"] for i in api.get("/api/articles").json()["items"]} - before:
                problems.append("an article was saved before the click on Save")
            popup.screenshot(path=str(OUT / "articles-popup.png"))
            save.click()
            saved = None
            for _ in range(120):
                items = api.get("/api/articles").json()["items"]
                saved = next((i for i in items if i["id"] not in before and "Night Trains" in i["title"]), None)
                if saved:
                    break
                time.sleep(0.5)
            if saved is None:
                sys.exit("the article was not saved (see the server log)")
            detail = api.get(f"/api/articles/{saved['id']}").json()
            print("Saved:", detail["title"], "| source:", detail["source"], "| pictures:", detail["images"],
                  "| skipped:", detail["images_skipped"], "| remote:", detail["remote_images"])
            text = api.get(f"/api/articles/{saved['id']}/content").json()["html"]
            if "Members who are signed in" not in text:
                problems.append("the page the browser showed was not the one saved")
            if detail["title"] != "Night Trains of the Coast":
                problems.append(f"the title kept the site's name: {detail['title']!r}")
            if detail["images"] != 1 or detail["source"] != "bookmarklet":
                problems.append(f"unexpected pictures or source: {detail}")
            for width, height in ((360, 780), (820, 1180)):
                view = ctx.new_page()
                view.set_viewport_size({"width": width, "height": height})
                for path, name in ((f"/library/{api.get('/api/articles').json()['library_id']}", "list"),
                                   (f"/article/{saved['id']}", "article")):
                    view.goto(FRONT + path)
                    view.wait_for_load_state("networkidle")
                    view.screenshot(path=str(OUT / f"articles-{name}-{width}.png"), full_page=True)
                    wide = view.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                    if wide > 1:
                        problems.append(f"{name} at {width}px scrolls sideways by {wide}px: {overflow(view)[:3]}")
                view.close()
            # the MHTML copy: from a file it opens as the page with its picture; over http it is no page
            mhtml = api.get(f"/api/articles/{saved['id']}/original/download").content
            local = OUT / "night-trains.mhtml"
            local.write_bytes(mhtml)
            Handler.mhtml = mhtml
            view = ctx.new_page()
            view.goto(local.resolve().as_uri())
            ok = view.evaluate("""() => ({text: document.body ? document.body.innerText : '',
                                          pics: [...document.images].map(i => i.naturalWidth)})""")
            view.screenshot(path=str(OUT / "articles-mhtml-file.png"))
            print("MHTML from file:", "text ok" if "night train leaves" in ok["text"] else "TEXT MISSING",
                  "| picture widths:", ok["pics"])
            if "night train leaves" not in ok["text"] or not any(w > 0 for w in ok["pics"]):
                problems.append("the MHTML copy did not open with its text and picture from a file")
            served = ctx.new_page()
            result = "rendered"
            try:
                with served.expect_download(timeout=5000):
                    served.goto(f"http://localhost:{PORT}/copy.mhtml")
                result = "downloaded"
            except Exception as exc:  # noqa: BLE001 - goto raises when the response becomes a download
                body = served.evaluate("document.body ? document.body.innerText.slice(0, 80) : ''") \
                    if not served.is_closed() else ""
                result = "downloaded" if "Download is starting" in str(exc) else f"not rendered ({body!r})"
            print("MHTML over http:", result)
            browser.close()
    server.shutdown()
    if problems:
        print("PROBLEMS:\n- " + "\n- ".join(problems))
        sys.exit(1)
    print("ok: screenshots in", OUT)


if __name__ == "__main__":
    main()
