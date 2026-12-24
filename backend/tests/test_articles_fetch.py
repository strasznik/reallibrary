"""Saved articles, the one content fetch (services/net_fetch.py, articles.save_page, the article_fetch job, the
saving endpoints): the SSRF guard (public addresses only, every DNS answer checked, the connection made to the checked
address, every redirect and picture checked again, no proxy from the environment, caps after decompression), saving a
page with its pictures and its MHTML copy, the bookmarklet's page, the switch that turns every request off, duplicates.
No test touches the network: names are resolved by a fake resolver and requests answered by httpx.MockTransport;
a real connection attempt fails the test."""

import gzip
import shutil
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import Article, Job, Library
from app.services import article_html, articles, mhtml, net_fetch
from tests.test_articles import PAGE, Ctx, article_library, png
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

PUBLIC = {"example.com": ["1.1.1.1"], "cdn.example.org": ["1.0.0.1"], "img.example.com": ["1.1.1.2"],
          "inside.example.com": ["10.0.0.7"], "mixed.example.com": ["1.1.1.3", "192.168.1.20"],
          "v6.example.com": ["2606:4700:4700::1111"]}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(net_fetch, "default_resolver", refuse)


def resolver(calls=None):
    def resolve(host, port):
        if calls is not None:
            calls.append(host)
        return list(PUBLIC.get(host, []))
    return resolve


class Site:
    """A fake web: (host, path) -> (status, headers, body); every request is recorded with the address it went to."""

    def __init__(self, pages):
        self.pages = pages
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        key = (request.headers["host"], request.url.path)
        status, headers, body = self.pages.get(key, (404, {"content-type": "text/plain"}, b"nope"))
        return httpx.Response(status, headers=headers, content=body)

    def fetcher(self, **kw):
        return REAL_FETCHER(resolver=resolver(kw.pop("calls", None)), transport=httpx.MockTransport(self), **kw)


HTML = {"content-type": "text/html; charset=utf-8"}
REAL_FETCHER = net_fetch.Fetcher
REAL_NETWORK = socket.socket.connect, socket.getaddrinfo


# --- the guard ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "172.16.5.4", "192.168.1.1", "169.254.169.254", "100.64.0.1",
                                "0.0.0.0", "224.0.0.1", "240.0.0.1", "255.255.255.255", "::1", "fe80::1", "fc00::1",
                                "::ffff:127.0.0.1", "::ffff:10.1.2.3", "64:ff9b::7f00:1", "2002:7f00:1::1",
                                "2001::1", "::", "ff02::1", "198.51.100.7"])
def test_non_public_addresses_are_refused(ip):
    with pytest.raises(net_fetch.Refused):
        net_fetch.check_ip(ip)


@pytest.mark.parametrize("ip", ["1.1.1.1", "2606:4700:4700::1111", "::ffff:1.1.1.1", "64:ff9b::101:101"])
def test_public_addresses_pass(ip):
    net_fetch.check_ip(ip)


@pytest.mark.parametrize("url", ["ftp://example.com/x", "javascript:alert(1)", "file:///etc/passwd",
                                 "https://user:pw@example.com/", "https:///nohost", "https://" + "a" * 2050 + ".com/",
                                 "data:text/html,hi"])
def test_addresses_that_are_never_asked(url):
    with pytest.raises(net_fetch.Refused):
        net_fetch.check_url(url)


def test_loopback_literal_is_refused_before_any_request():
    site = Site({})
    with site.fetcher() as f:
        for url in ("http://127.0.0.1/", "http://127.0.0.1:8765/api/admin", "http://[::1]/", "http://10.0.0.1/"):
            with pytest.raises(net_fetch.Refused):
                f.get(url, max_bytes=1000)
    assert site.seen == []


def test_a_name_with_one_private_answer_is_refused():
    site = Site({})
    with site.fetcher() as f:
        for url in ("https://inside.example.com/", "https://mixed.example.com/"):
            with pytest.raises(net_fetch.Refused):
                f.get(url, max_bytes=1000)
    assert site.seen == []


def test_the_connection_goes_to_the_checked_address_with_the_name_in_host_and_sni():
    calls = []
    site = Site({("example.com", "/post"): (200, HTML, b"<html><body>hi</body></html>")})
    with site.fetcher(calls=calls) as f:
        got = f.get("https://example.com/post?a=1", max_bytes=10_000)
        assert f.client.trust_env is False  # no proxy from the environment
    (req,) = site.seen
    assert req.url.host == "1.1.1.1" and req.headers["host"] == "example.com" and req.url.query == b"a=1"
    assert req.extensions.get("sni_hostname") == "example.com"  # the certificate is checked against the name
    assert got.url == "https://example.com/post?a=1" and got.text().startswith("<html>")
    assert calls == ["example.com"]  # resolved once: a second (rebinding) answer is never asked for


def test_ipv6_target_and_port():
    site = Site({("v6.example.com:8443", "/"): (200, HTML, b"<html></html>")})
    with site.fetcher() as f:
        f.get("https://v6.example.com:8443/", max_bytes=1000)
    assert site.seen[0].url.host == "2606:4700:4700::1111" and site.seen[0].url.port == 8443


def test_a_redirect_to_a_private_address_is_refused():
    site = Site({("example.com", "/a"): (302, {"location": "http://10.0.0.1/admin"}, b""),
                 ("example.com", "/b"): (301, {"location": "https://inside.example.com/x"}, b""),
                 ("example.com", "/c"): (307, {"location": "http://127.0.0.1:8765/api/admin/settings"}, b"")})
    with site.fetcher() as f:
        for path in ("/a", "/b", "/c"):
            with pytest.raises(net_fetch.Refused):
                f.get(f"https://example.com{path}", max_bytes=1000)
    assert [r.url.path for r in site.seen] == ["/a", "/b", "/c"]  # never a request to the private target


def test_redirects_are_capped_and_followed_relative():
    pages = {("example.com", f"/r{i}"): (302, {"location": f"/r{i + 1}"}, b"") for i in range(10)}
    pages[("example.com", "/r3")] = (200, HTML, b"<html>end</html>")
    site = Site(pages)
    with site.fetcher() as f:
        assert f.get("https://example.com/r0", max_bytes=1000).url == "https://example.com/r3"
        with pytest.raises(net_fetch.FetchError):
            f.get("https://example.com/r4", max_bytes=1000)  # r4 -> r10: more than MAX_REDIRECTS


def test_size_is_capped_after_decompression_and_types_are_checked():
    bomb = gzip.compress(b"\0" * (5 * 1024 * 1024))
    site = Site({("example.com", "/bomb"): (200, HTML | {"content-encoding": "gzip"}, bomb),
                 ("example.com", "/pdf"): (200, {"content-type": "application/pdf"}, b"%PDF"),
                 ("example.com", "/img"): (200, {"content-type": "text/html"}, b"<html>")})
    with site.fetcher() as f:
        with pytest.raises(net_fetch.FetchError, match="too big"):
            f.get("https://example.com/bomb", max_bytes=1024 * 1024)
        with pytest.raises(net_fetch.FetchError, match="Not a web page"):
            f.get("https://example.com/pdf", max_bytes=1000)
        with pytest.raises(net_fetch.FetchError, match="Not a picture"):
            f.get("https://example.com/img", kind="image", max_bytes=1000)
        with pytest.raises(net_fetch.FetchError, match="404"):
            f.get("https://example.com/missing", max_bytes=1000)
    assert len(bomb) < 1024 * 1024  # the cap counts the bytes after decompression


def _dripping_site(first: bytes):
    """A server that sends ``first`` and then a byte every tenth of a second, for four seconds."""
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.recv(4096)
            try:
                conn.sendall(first)
                for _ in range(40):
                    time.sleep(0.1)
                    conn.sendall(b"a")
            except OSError:
                pass  # the app hung up

    threading.Thread(target=serve, daemon=True).start()
    return server


@pytest.mark.parametrize("first", [b"", b"HTTP/1.1 200 OK\r\nX-Long: ",
                                   b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 5000\r\n\r\n"])
def test_a_site_that_sends_a_byte_at_a_time_is_left_when_the_time_is_up(first, monkeypatch):
    monkeypatch.setattr(net_fetch, "REQUEST_SECONDS", 0.6)
    monkeypatch.setattr(net_fetch, "check_ip", lambda ip: None)  # the test's server is this machine
    monkeypatch.setattr(socket.socket, "connect", REAL_NETWORK[0])
    monkeypatch.setattr(socket, "getaddrinfo", REAL_NETWORK[1])
    with _dripping_site(first) as server, REAL_FETCHER() as f:
        started = time.monotonic()
        with pytest.raises(net_fetch.FetchError, match="did not answer in time"):
            f.get(f"http://127.0.0.1:{server.getsockname()[1]}/", max_bytes=100_000)
        assert time.monotonic() - started < 2.5


@pytest.mark.parametrize("encoding", ["br", "zstd", "gzip, gzip", "gzip, br", "deflate, gzip"])
def test_only_one_layer_of_gzip_or_deflate_is_unpacked(encoding, monkeypatch):
    """Brotli, zstd and a doubly packed answer unpack one network chunk to gigabytes, before the cap is looked at:
    never asked for, and refused before a byte is unpacked when a site sends them anyway."""
    monkeypatch.setattr(httpx.Response, "iter_bytes", lambda *a, **k: pytest.fail("unpacked"))
    asked = []

    def packed(request):  # a stream: httpx would unpack a ready body itself
        asked.append(request.headers["accept-encoding"])
        return httpx.Response(200, headers=HTML | {"content-encoding": encoding}, stream=httpx.ByteStream(b"packed"))

    with REAL_FETCHER(resolver=resolver(), transport=httpx.MockTransport(packed)) as f:
        with pytest.raises(net_fetch.FetchError, match="packed"):
            f.get("https://example.com/packed", max_bytes=1024)
    assert asked == ["gzip, deflate"]


# --- saving a page --------------------------------------------------------------------------------------------------

PAGE_PAGES = {
    ("example.com", "/posts/lighthouses"): (200, HTML, PAGE.encode()),
    ("example.com", "/img/lens.png"): (200, {"content-type": "image/png"}, png()),
    ("cdn.example.org", "/pixel.png"): (200, {"content-type": "image/png"}, png((9, 9, 9))),
}


@pytest.fixture
def lib(libs):  # noqa: F811
    with article_library(libs) as root:
        yield root


def test_save_page_fetches_the_page_and_its_pictures_and_keeps_an_mhtml_copy(lib):
    pages = dict(PAGE_PAGES)
    pages[("cdn.example.org", "/pixel.png")] = (302, {"location": "http://169.254.169.254/latest"}, b"")
    site = Site(pages)
    with session_scope() as db, site.fetcher() as f:
        library = db.scalar(select(Library).where(Library.kind == "article"))
        a = articles.save_page(db, library, "https://example.com/posts/lighthouses", fetcher=f, user_id=None)
        folder = Path(a.path)
        assert a.title == "How Lighthouses Work" and a.source == "url" and a.has_mhtml
        assert a.image_count == 1 and a.images_skipped == 0  # the redirect to a private address: not stored,
        assert a.remote_images == 1  # it stays a link (never loaded by the reader)
        assert a.site == "example.com" and a.published_at is not None
        text = (folder / "article.md").read_text(encoding="utf-8")
        assert "](images/001.png)" in text
        arc = mhtml.parse((folder / "original.mhtml").read_bytes())
        assert arc.url == "https://example.com/posts/lighthouses" and "lighthouse is a tower" in arc.html
        assert arc.resources["https://example.com/img/lens.png"] == ("image/png", png())
        assert "<script" not in arc.html
    hosts = [r.headers["host"] for r in site.seen]
    assert "169.254.169.254" not in hosts and all(r.url.host in ("1.1.1.1", "1.0.0.1") for r in site.seen)
    assert not any(r.url.path in ("/", "/about", "/optics") for r in site.seen)  # links are never followed


def test_the_bookmarklets_page_is_saved_without_fetching_it(lib):
    site = Site(PAGE_PAGES)
    page = PAGE.replace("Modern lights", "Only the logged-in reader sees this. Modern lights")
    with session_scope() as db, site.fetcher() as f:
        library = db.scalar(select(Library).where(Library.kind == "article"))
        a = articles.save_page(db, library, "https://example.com/posts/lighthouses", html=page, title="Tab title",
                               source="bookmarklet", fetcher=f)
        assert a.source == "bookmarklet" and "logged-in reader" in articles.body_of(a)
    assert ("example.com", "/posts/lighthouses") not in [(r.headers["host"], r.url.path) for r in site.seen]


def test_with_fetching_off_nothing_is_asked(lib, monkeypatch):
    made = []
    monkeypatch.setattr(net_fetch, "Fetcher", lambda *a, **k: made.append(1))
    page = PAGE.replace('data-src="/img/lens.png"', 'data-src="data:image/png;base64,' +
                        __import__("base64").b64encode(png()).decode() + '"')
    with session_scope() as db:
        settings_store.set_setting(db, "article_fetch", False)
        db.commit()
        try:
            library = db.scalar(select(Library).where(Library.kind == "article"))
            with pytest.raises(ValueError, match="switched off"):
                articles.save_page(db, library, "https://example.com/posts/lighthouses")
            a = articles.save_page(db, library, "https://example.com/posts/lighthouses", html=page,
                                   source="bookmarklet")
            assert a.image_count == 1  # the picture inside the page
            assert a.remote_images == 1 and "https://cdn.example.org/pixel.png" in articles.body_of(a)  # a link
        finally:
            settings_store.set_setting(db, "article_fetch", True)
            db.commit()
    assert not made


def test_store_the_pictures_later(lib):
    note = lib / "Inbox" / "Remote.md"
    note.write_text("# Remote\n\nText. ![x](https://img.example.com/a.png) ![y](https://inside.example.com/b.png)\n",
                    encoding="utf-8")
    import os
    import time

    os.utime(note, (time.time() - 3600,) * 2)
    from tests.test_articles import _import_inbox

    site = Site({("img.example.com", "/a.png"): (200, {"content-type": "image/png"}, png((1, 99, 1)))})
    with session_scope() as db:
        _import_inbox(db)
        a = db.scalar(select(Article).where(Article.title == "Remote"))
        assert a.remote_images == 2 and a.image_count == 0
        with site.fetcher() as f:
            stored, left = articles.store_pictures(db, a, fetcher=f)
        assert (stored, left) == (1, 1)  # the private host stays a link
        assert a.image_count == 1 and a.remote_images == 1
        assert "](images/001.png)" in articles.body_of(a)
        assert articles.body_of(a).count("inside.example.com") == 1


# --- the endpoints and the job -----------------------------------------------------------------------------------

def test_endpoints_queue_the_job_check_duplicates_and_the_switch(lib, monkeypatch):
    from app.main import app

    client = _client(app, "article-saver", admin=False)
    r = client.post("/api/articles", json={"url": "javascript:alert(1)"}, headers=H)
    assert r.status_code == 400 and "http" in r.json()["detail"]
    r = client.post("/api/articles", json={"url": "https://example.com/posts/lighthouses"}, headers=H)
    assert r.status_code == 200 and r.json()["job_id"]
    with session_scope() as db:
        job = db.get(Job, r.json()["job_id"])
        assert job.type == "article_fetch" and "incoming" not in job.params_json
    big = "x" * (2 * 1024 * 1024)  # over the usual 1 MB body limit: the capture route takes more
    r = client.post("/api/articles/capture", json={"url": "https://example.com/other", "title": "T",
                                                   "html": PAGE + "<!--" + big + "-->"}, headers=H)
    assert r.status_code == 200, r.text[:200]
    with session_scope() as db:
        params = __import__("json").loads(db.get(Job, r.json()["job_id"]).params_json)
        assert params["bookmarklet"] is True and (articles.incoming_dir() / params["incoming"]).is_file()
        # the job saves the page the browser sent (pictures through the fake web)
        site = Site(PAGE_PAGES)
        monkeypatch.setattr(net_fetch, "Fetcher", lambda **kw: site.fetcher(**kw))
        ctx = Ctx()
        out = articles.run_fetch(db, ctx, params)
        assert out.startswith("Saved: ")
        assert db.get(Article, ctx.result_extra["article_id"]).title in out  # what "Open it" opens
        assert not (articles.incoming_dir() / params["incoming"]).exists()  # the kept page goes after the save
    r = client.post("/api/articles/capture", json={"url": "https://www.example.com/other/?utm_source=feed",
                                                   "html": PAGE}, headers=H)
    assert r.status_code == 409 and r.json()["existing"]  # the same page, saved already
    r = client.post("/api/articles/capture", json={"url": "https://example.com/other", "html": PAGE, "again": True},
                    headers=H)
    assert r.status_code == 200
    with session_scope() as db:
        settings_store.set_setting(db, "article_fetch", False)
        db.commit()
    try:
        assert client.post("/api/articles", json={"url": "https://example.com/new"}, headers=H).status_code == 400
        r = client.post("/api/articles/capture", json={"url": "https://example.com/new2", "html": PAGE}, headers=H)
        assert r.status_code == 200  # the page from the browser is still kept
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "article_fetch", True)
            db.commit()
    with session_scope() as db:
        for job in db.scalars(select(Job).where(Job.type == "article_fetch", Job.status == "queued")):
            job.status = "done"
    import shutil

    shutil.rmtree(articles.incoming_dir(), ignore_errors=True)


def test_the_browsers_page_survives_a_save_that_failed(lib, monkeypatch):
    """The page of a member, sent by the bookmarklet: the server would get the login page at that address."""
    import json

    from app.services import retry

    site = Site({("example.com", "/members/tides"): (200, HTML, b"<html><body><p>Please log in.</p></body></html>")})
    monkeypatch.setattr(net_fetch, "Fetcher", lambda **kw: site.fetcher(**kw))
    params = {"url": "https://example.com/members/tides", "incoming": articles.keep_incoming(PAGE), "bookmarklet": True}
    kept = articles.incoming_dir() / params["incoming"]
    with session_scope() as db:
        job = Job(type="article_fetch", status="failed", params_json=json.dumps(params))
        db.add(job)
        db.commit()
        with monkeypatch.context() as full:
            def no_room(*a, **kw):
                raise OSError(28, "No space left on device")

            full.setattr(articles, "file_article", no_room)
            with pytest.raises(OSError):
                articles.run_fetch(db, Ctx(), params)
        assert kept.is_file()
        assert retry.preflight(db, job)["retryable"]
        saved = articles.run_fetch(db, Ctx(), params)
        assert "lighthouse" in saved.lower() and not kept.exists()

        # once more (or after the page was cleared away): no visit to the address instead
        with pytest.raises(ValueError, match="no longer kept"):
            articles.run_fetch(db, Ctx(), params)
        again = retry.preflight(db, job)
        assert not again["items"] and again["skipped"][0]["reason"] == articles.PAGE_NOT_KEPT
        assert "/members/tides" not in [r.url.path for r in site.seen]
        db.delete(job)
        db.commit()


def test_pages_wait_in_a_limited_number_and_never_fill_the_disk(lib, monkeypatch):
    from app.api import articles as api
    from app.main import app
    from app.services import upload_guard

    client, other = (_client(app, name, admin=False) for name in ("many-pages", "few-pages"))

    def capture(who, n):
        return who.post("/api/articles/capture", json={"url": f"https://example.com/many/{n}", "html": PAGE}, headers=H)

    def kept():
        return len(list(articles.incoming_dir().glob("*.html")))

    try:
        assert [capture(client, n).status_code for n in range(20)] == [200] * 20
        waiting = kept()
        r = capture(client, 20)
        assert r.status_code == 429 and r.json()["detail"] == api.MANY_WAITING and kept() == waiting
        assert capture(other, 21).status_code == 200  # another user's do not count
        # an address for the server to fetch keeps no page
        assert client.post("/api/articles", json={"url": "https://example.com/many/22"}, headers=H).status_code == 200
        with session_scope() as db:
            db.scalar(select(Job).where(Job.type == "article_fetch", Job.status == "queued")).status = "done"
        assert capture(client, 23).status_code == 200
        waiting = kept()
        monkeypatch.setattr(upload_guard, "free_bytes", lambda folder: 1024 ** 3 - 1)
        for r in (capture(other, 24),
                  other.post("/api/articles", json={"url": "https://example.com/many/25"}, headers=H)):
            assert r.status_code == 507 and r.json()["detail"] == api.NO_SPACE
        assert kept() == waiting
    finally:
        with session_scope() as db:
            for job in db.scalars(select(Job).where(Job.type == "article_fetch", Job.status == "queued")):
                job.status = "done"
        shutil.rmtree(articles.incoming_dir(), ignore_errors=True)


# --- redirects inside the page, the Referer of pictures, the job's answer -------------------------------------------

def _refresh(target: str, delay: int = 0) -> tuple:
    return (200, HTML, f'<html><head><meta http-equiv="refresh" content="{delay}; url={target}"></head>'
                       f"<body>Redirecting to: {target}</body></html>".encode())


def test_a_meta_refresh_is_followed_like_a_redirect_and_checked_the_same_way():
    site = Site({("example.com", "/old"): _refresh("/posts/lighthouses"),
                 ("example.com", "/posts/lighthouses"): (200, HTML, PAGE.encode()),
                 ("example.com", "/inside"): _refresh("http://10.0.0.1/admin"),
                 ("example.com", "/loop"): _refresh("/loop"),
                 ("example.com", "/slow"): _refresh("/posts/lighthouses", delay=30)})
    with site.fetcher() as f:
        got = f.get("https://example.com/old", max_bytes=1_000_000)
        assert got.url == "https://example.com/posts/lighthouses" and b"lighthouse is a tower" in got.body
        with pytest.raises(net_fetch.Refused):
            f.get("https://example.com/inside", max_bytes=10_000)
        with pytest.raises(net_fetch.FetchError, match="Too many redirects"):
            f.get("https://example.com/loop", max_bytes=10_000)
        slow = f.get("https://example.com/slow", max_bytes=10_000)  # a long refresh is no redirect
        assert slow.url == "https://example.com/slow"
    assert "10.0.0.1" not in [r.url.host for r in site.seen]


def test_refresh_targets_as_pages_write_them():
    def tag(content):
        return article_html.meta_refresh(f"<html><head><META HTTP-EQUIV='Refresh' content={content}></head>")

    for content in ('"0; url=/next"', '"0;URL=/next"', '"0, /next"', '" 0 ;  url = /next  "', '"0;url=\'/next\'"',
                    '"0;url=\'/next\'; x"', '"0;url=/next\'"', "'0;url=\"/next\"'"):
        assert tag(content) == (0.0, "/next"), content
    assert tag('"2.5; url=/a?b=1&amp;c=2"') == (2.5, "/a?b=1&c=2")
    for content in ('"5"', '"5;"', '"5; url="', '"5; url=\'\'"', '"soon; url=/next"', '""'):
        assert tag(content) is None, content


@pytest.mark.parametrize("read, text", [
    (article_html.meta_refresh, '<meta http-equiv="refresh" content="0;' + " " * 110 + "'a'b\">"),
    (article_html.meta_refresh, "<meta " + "a" * 16_000 + ">"),
    (article_html.words, "(" * 25_000),
    (article_html.first_heading, "# a" + " " * 1000 + "b"),
])
def test_odd_text_in_a_page_is_read_once_not_over_and_over(read, text):
    start = time.thread_time()
    read(text)
    assert time.thread_time() - start < 0.5


def test_words_and_the_first_heading():
    assert article_html.words("One [two three](https://example.com/a_(b)) ![four](images/a-b.png) five (six)") == 5
    assert article_html.words("") == article_html.words("()") == 0
    assert article_html.first_heading("text\n### Small\n##  The Lighthouse  ##  \n# Later") == "The Lighthouse"
    assert article_html.first_heading("#\n#Tag\n") is None


def test_a_page_that_is_still_a_redirect_stub_is_not_saved(lib):
    site = Site({("example.com", "/slow"): _refresh("/posts/lighthouses", delay=30),
                 ("example.com", "/js"): (200, HTML, b"<html><script>location.replace('/next')</script>"
                                                    b"<body>Redirecting to /next</body></html>")})
    with session_scope() as db, site.fetcher() as f:
        library = db.scalar(select(Library).where(Library.kind == "article"))
        for path in ("/slow", "/js"):
            with pytest.raises(ValueError, match="only a redirect"):
                articles.save_page(db, library, f"https://example.com{path}", fetcher=f)
        assert db.scalar(select(Article.id).where(Article.url.like("https://example.com/%"))) is None
    assert not [p for p in lib.rglob("article.json")]


def test_pictures_are_asked_with_the_pages_origin_as_referer(lib):
    site = Site(PAGE_PAGES)
    with session_scope() as db, site.fetcher() as f:
        library = db.scalar(select(Library).where(Library.kind == "article"))
        articles.save_page(db, library, "https://example.com/posts/lighthouses", fetcher=f)
    pictures = [r for r in site.seen if r.url.path.endswith(".png")]
    assert pictures and all(r.headers.get("referer") == "https://example.com/" for r in pictures)
    page = next(r for r in site.seen if r.url.path == "/posts/lighthouses")
    assert "referer" not in page.headers
    assert net_fetch.referer_for("https://user:pw@example.com/x") is None
    site2 = Site({("img.example.com", "/a.png"): (200, {"content-type": "image/png"}, png())})
    with site2.fetcher() as f:
        f.get("http://img.example.com/a.png", kind="image", max_bytes=10_000, referer="https://example.com/")
    assert "referer" not in site2.seen[0].headers  # never from https to http


def test_a_site_error_ends_the_job_with_a_message_not_an_error(lib, monkeypatch, caplog):
    from app import jobs

    site = Site({})
    monkeypatch.setattr(net_fetch, "Fetcher", lambda **kw: site.fetcher(**kw))
    with pytest.raises(jobs.JobRefused, match="HTTP 404"):
        jobs.HANDLERS["article_fetch"](Ctx(), {"url": "https://example.com/missing", "user_id": None})
    assert any(r.levelname == "WARNING" and "not saved" in r.getMessage() for r in caplog.records)
