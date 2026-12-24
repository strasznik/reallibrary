"""Saved articles (services/articles.py, article_html.py, mhtml.py, api/articles.py): the page to safe Markdown with
local pictures, files dropped into the inbox (Markdown and MHTML) filed as article folders, the scan rebuilding rows
from ``article.json``, the list / detail / text / pictures API, read states per user, the original in a sandboxed
tab, delete through the trash and restore. Every page and file here is invented; nothing touches the network."""

import io
import json
import os
import shutil
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app import watcher
from app.db import session_scope
from app.models import KIND_ARTICLE, Article, ArticleState, Library, TrashItem
from app.services import article_html as ah
from app.services import articles, mhtml, trash
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def png(color=(200, 30, 30), size=(4, 3)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


PAGE = """<!doctype html><html lang="en-GB"><head><title>Ignored title | Example Site</title>
<meta property="og:title" content="How Lighthouses Work">
<meta property="og:site_name" content="Example Site">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"NewsArticle",
 "headline":"How Lighthouses Work","datePublished":"2024-03-05T10:00:00+01:00","author":{"@type":"Person","name":"Ada Example"}}
</script><script>alert('page script')</script></head>
<body><nav><a href="/">Home</a> <a href="/about">About</a></nav>
<article><h1>How Lighthouses Work</h1>
<p>A lighthouse is a tower that sends out light to help ships at sea. This paragraph is long enough to count as the
main text of the page, so the readability step keeps it together with the others below.</p>
<p>The lamp turns <a href="/optics?utm_source=x">inside a lens</a> and the beam sweeps across the water, every few
seconds, visible for many kilometres on a clear night. Keepers once wound the clockwork by hand.</p>
<figure><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" data-src="/img/lens.png" alt="The lens"><figcaption>The lens</figcaption></figure>
<p onclick="steal()">Modern lights run by themselves, and many old towers are museums now. <img src="https://cdn.example.org/pixel.png" alt="remote"></p>
<p><a href="javascript:alert(1)">bad link</a></p>
</article><footer>Footer text that is not part of the article.</footer></body></html>"""


@contextmanager
def article_library(libs):  # noqa: F811
    """An Articles library in the shared test database for one test, and nothing of it afterwards (other test files
    remember library ids)."""
    root = libs / "Articles test"
    with session_scope() as db:
        row = db.scalar(select(Library).where(Library.kind == KIND_ARTICLE))
        if row is None:
            row = Library(name="Articles", path=str(root), kind=KIND_ARTICLE, sort_order=20)
            db.add(row)
            db.commit()
        lib_id = row.id
    (root / "Inbox").mkdir(parents=True, exist_ok=True)
    try:
        yield root
    finally:
        with session_scope() as db:
            for item in db.scalars(select(TrashItem).where(TrashItem.article_id.is_not(None))):
                db.delete(item)
            for a in db.scalars(select(Article)):
                db.delete(a)
            db.flush()
            row = db.get(Library, lib_id)
            if row is not None:
                db.delete(row)
        shutil.rmtree(root, ignore_errors=True)
        from app import settings_store
        from app.config import get_config

        with session_scope() as db:
            shutil.rmtree(settings_store.trash_dir(db) / "Articles", ignore_errors=True)
        shutil.rmtree(get_config().data_dir / "articles", ignore_errors=True)


@pytest.fixture
def lib(libs):  # noqa: F811
    with article_library(libs) as root:
        yield root


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


def _library(db) -> Library:
    return db.scalar(select(Library).where(Library.kind == KIND_ARTICLE))


def _aged(path: Path) -> Path:
    old = time.time() - 3600
    os.utime(path, (old, old))
    return path


def _import_inbox(db) -> Ctx:
    ready, _busy = articles.inbox_files(_library(db))
    ctx = Ctx()
    articles.run_import(db, ctx, {"paths": [str(p) for p in ready]})
    return ctx


# --- the page to Markdown -------------------------------------------------------------------------------------------

def test_url_key_and_site():
    assert ah.url_key("https://www.Example.com/a/b/?utm_source=x&b=2&a=1#top") == "https://example.com/a/b?a=1&b=2"
    assert ah.url_key("http://example.com") == ah.url_key("https://example.com/")
    assert ah.url_key("ftp://example.com/x") is None and ah.url_key("javascript:alert(1)") is None
    assert ah.site_of("https://www.news.example.org:8443/x") == "news.example.org"


def test_parse_date_forms():
    assert ah.parse_date("2024-03-05T10:00:00+01:00") == datetime(2024, 3, 5, 9, 0)
    assert ah.parse_date("2024-03-05") == datetime(2024, 3, 5)
    assert ah.parse_date("Tue, 05 Mar 2024 10:00:00 +0000") == datetime(2024, 3, 5, 10, 0)
    assert ah.parse_date("yesterday") is None and ah.parse_date("0001-01-01") is None


def test_prepare_takes_the_real_picture_and_drops_scripts():
    page = ah.prepare(PAGE, "https://example.com/posts/lighthouses")
    assert "alert('page script')" not in page and "onclick" not in page
    assert 'src="https://example.com/img/lens.png"' in page  # the lazy loader's address, made absolute
    assert 'href="https://example.com/optics?utm_source=x"' in page


def test_page_info_reads_json_ld_and_meta():
    info = ah.page_info(PAGE, "https://example.com/posts/lighthouses")
    assert info.title == "How Lighthouses Work" and info.byline == "Ada Example"
    assert info.published_at == datetime(2024, 3, 5, 9, 0) and info.language == "en"
    assert info.site_name == "Example Site"


@pytest.mark.parametrize("bad", [
    "<script>alert(1)</script>", '<img src=x onerror="alert(1)">', '<a href="javascript:alert(1)">x</a>',
    '<svg onload="alert(1)"><circle/></svg>', '<iframe src="https://example.com"></iframe>',
    "<style>body{display:none}</style>", '<form action="/x"><input name="a"></form>',
    '<object data="x.swf"></object>', '<p style="position:fixed">x</p>', '<a href="data:text/html,<script>">x</a>',
    '<math><mi xlink:href="javascript:alert(1)">x</mi></math>', '<img src="javascript:alert(1)">',
])
def test_sanitize_removes_what_could_run(bad):
    out = ah.sanitize(bad + "<p>kept</p>")
    low = out.lower()
    for word in ("<script", "onerror", "onload", "javascript:", "<iframe", "<style", "<form", "<input", "<object",
                 "style=", "data:text", "<svg", "<math"):
        assert word not in low, (bad, out)
    assert "kept" in out


def test_render_shows_remote_pictures_as_links_only():
    html = ah.render("Text ![a lens](images/001.png) and ![tracker](https://cdn.example.org/p.png) [x](https://a.example)",
                     lambda name: f"/api/articles/1/images/{name}")
    assert 'src="/api/articles/1/images/001.png"' in html
    assert "cdn.example.org/p.png" in html and 'src="https://cdn.example.org' not in html  # a link, never loaded
    assert 'target="_blank"' in html and "noopener" in html


def test_pictures_are_checked_deduplicated_and_capped(tmp_path, monkeypatch):
    pics = ah.Pictures(tmp_path / "images")
    a = pics.add(png(), "https://example.com/a.png")
    assert a == "images/001.png" and pics.add(png(), "https://example.com/copy.png") == a  # one copy per content
    with pytest.raises(ah.Refused):
        pics.add(b"<html>not a picture</html>", "https://example.com/x.png")
    monkeypatch.setattr(ah, "MAX_IMAGES", 2)
    pics.add(png((1, 2, 3)), "b")
    with pytest.raises(ah.Refused):
        pics.add(png((4, 5, 6)), "c")
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4"/></svg>'
    assert ah.sniff(svg) == ".svg"
    assert ah.sniff(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><html/>') is None


def test_from_page_keeps_the_text_and_stores_pictures(tmp_path):
    pics = ah.Pictures(tmp_path / "images")
    asked = []

    def resolve(src):
        asked.append(src)
        return png() if src.endswith("/img/lens.png") else None

    new, prepared = articles.from_page(PAGE, "https://example.com/posts/lighthouses", pics, resolve)
    assert new.title == "How Lighthouses Work" and new.byline == "Ada Example"
    assert new.published_at == datetime(2024, 3, 5, 9, 0) and new.site_name == "Example Site"
    assert "Footer text" not in new.markdown and "Home" not in new.markdown  # the readable part only
    assert "lighthouse is a tower" in new.markdown
    assert "](images/001.png)" in new.markdown and (tmp_path / "images" / "001.png").is_file()
    assert "https://cdn.example.org/pixel.png" in new.markdown and new.remote_images == 1  # no fetcher: a link
    assert "javascript:" not in new.markdown and "page script" not in prepared
    assert not new.markdown.lstrip().startswith("# How Lighthouses Work")  # the title is shown above the text


def test_a_title_with_the_sites_name_takes_the_pages_heading(tmp_path):
    page = PAGE.replace('<meta property="og:title" content="How Lighthouses Work">', "").replace(
        '"headline":"How Lighthouses Work",', "").replace("Ignored title | Example Site", "How Lighthouses Work | Example Site")
    new, _ = articles.from_page(page, "https://example.com/posts/lighthouses", ah.Pictures(tmp_path / "i"), None)
    assert new.title == "How Lighthouses Work" and "# How Lighthouses Work" not in new.markdown


def _story(title: str, body: str, head: str = "") -> str:
    text = ("<p>This paragraph is long enough to be the text of the page, it has commas, several clauses, and it goes "
            "on for a while, so that the readable part is found.</p>")
    return (f"<html><head><title>{title}</title>{head}</head><body>{body.replace('TEXT', text * 2)}</body></html>")


@pytest.mark.parametrize("title, heading", [
    ("Python lists and tuples", "Lists"), ("The art of rope", "Art"), ("Ownership explained", "Ownership"),
    ("Overview of tides", "Overview"), ("Ferries - a history", "History"),
])
def test_a_section_heading_is_never_the_title(title, heading):
    page = _story(title, f"<header><h1>{title}</h1></header><article>TEXT<h2>{heading}</h2>TEXT</article>")
    new, _ = articles.from_page(page, "https://x.example/a", None, None)
    assert new.title == title and f"## {heading}" in new.markdown
    # not when the text opens with it either: it is a word of the title, nothing sets it off
    page = _story(title, f"<article><h2>{heading}</h2>TEXT</article>")
    assert articles.from_page(page, "https://x.example/a", None, None)[0].title == title


@pytest.mark.parametrize("title, h1, url, expected", [
    ("Lantern care | Harbour Post", "Lantern care", "https://x.example/a", "Lantern care"),
    ("Harbour Post | Lantern care", "Lantern care", "https://x.example/a", "Lantern care"),
    ("The Harbour Post - The real headline", "The Harbour Post", "https://www.harbourpost.example/a", "The real headline"),
    ("The real headline - The Harbour Post", "Harbour Post", "https://www.harbourpost.example/a", "The real headline"),
    ("Harbour Post", "The Harbour Post", "https://harbourpost.example/", "Harbour Post"),  # nothing else to show
    ("Harbour | A quiet place", "A quiet place", "https://harbour.example/a", "A quiet place"),
])
def test_a_sites_name_is_no_title(title, h1, url, expected):
    page = _story(title, f"<h1 class='logo'>{h1}</h1><article>TEXT TEXT</article>")
    assert articles.from_page(page, url, None, None)[0].title == expected


def test_a_heading_is_read_as_plain_text():
    assert ah.heading("## About *old* `Vec\\<T>` and [ropes](https://x.example/a_b) \\_here\\_ ##") == (
        2, "About old Vec\\<T> and ropes _here_")
    assert ah.heading("# Vec\\<T> \\&amp; <script>alert(1)</script>") == (1, "Vec<T> &amp;")
    assert ah.heading("#no heading") is None and ah.heading("text") is None
    assert ah.first_heading("text\n### small\n## The [first](x) one\n# later") == "The first one"
    page = _story("Vec&lt;T&gt; and _names_ | Example", "<article><h2>Vec&lt;T&gt; and _names_</h2>TEXT</article>")
    new, _ = articles.from_page(page, "https://x.example/a", None, None)
    assert new.title == "Vec<T> and _names_" and "Vec" not in new.markdown


# --- files dropped into the inbox -----------------------------------------------------------------------------------

def test_dropped_markdown_becomes_an_article_folder(lib, monkeypatch):
    calls = []
    monkeypatch.setattr("socket.create_connection", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(OSError))
    inbox = lib / "Inbox"
    (inbox / "assets").mkdir(parents=True, exist_ok=True)
    (inbox / "assets" / "chart.png").write_bytes(png((0, 90, 0)))
    note = inbox / "Garden notes.md"
    note.write_text("---\ntitle: Tomatoes on a Balcony\nsource: https://example.net/tomatoes\nauthor: [Bo Example]\n"
                    "created: 2025-06-01T08:30:00Z\npublished: 2025-05-20\n---\n\n# Tomatoes on a Balcony\n\n"
                    "Grow them in big pots. ![chart](assets/chart.png)\n\n![remote](https://img.example.net/x.jpg)\n"
                    "\n<script>alert(1)</script>\n", encoding="utf-8")
    _aged(note)
    _aged(inbox / "assets" / "chart.png")
    with session_scope() as db:
        ctx = _import_inbox(db)
        assert not ctx.failed
        a = db.scalar(select(Article).where(Article.title == "Tomatoes on a Balcony"))
        folder = Path(a.path)
        assert folder.parent.name == "2025" and folder.name == "2025-06-01 Tomatoes on a Balcony"
        assert a.saved_at == datetime(2025, 6, 1, 8, 30) and a.published_at == datetime(2025, 5, 20)
        assert a.url == "https://example.net/tomatoes" and a.site == "example.net" and a.byline == "Bo Example"
        assert a.source == "file-md" and a.original_name == "original/Garden notes.md" and not a.has_mhtml
        text = (folder / "article.md").read_text(encoding="utf-8")
        assert text.startswith("---\ntitle: Tomatoes on a Balcony")
        assert "](images/001.png)" in text and "https://img.example.net/x.jpg" in text and "<script" not in text
        assert (folder / "images" / "001.png").read_bytes() == png((0, 90, 0))
        # the dropped file and the picture it links moved in unchanged, the inbox is empty again
        assert (folder / "original" / "Garden notes.md").read_text(encoding="utf-8").startswith("---\ntitle:")
        assert (folder / "original" / "assets" / "chart.png").is_file()
        assert not note.exists() and not (inbox / "assets").exists() and inbox.is_dir()
        rec = json.loads((folder / "article.json").read_text(encoding="utf-8"))
        assert rec["uid"] == a.uid and rec["images"] == {"001.png": "assets/chart.png"} and rec["remote_images"] == 1
    assert not calls  # a dropped file never makes the server fetch anything


def _mhtml_file(path: Path) -> Path:
    page = PAGE.replace('data-src="/img/lens.png"', 'data-src="https://example.com/img/lens.png"')
    data = mhtml.build(page, "https://example.com/posts/lighthouses", "How Lighthouses Work",
                       datetime(2025, 7, 1, 12, 0), [("https://example.com/img/lens.png", "image/png", png())])
    path.write_bytes(data)
    return _aged(path)


def test_dropped_mhtml_uses_its_own_parts_and_shows_the_original_sandboxed(lib):
    _mhtml_file(lib / "Inbox" / "lighthouses.mhtml")
    with session_scope() as db:
        assert not _import_inbox(db).failed
        a = db.scalar(select(Article).where(Article.source == "file-mhtml"))
        assert a.has_mhtml and a.original_name == "original/lighthouses.mhtml" and a.image_count == 1
        assert a.saved_at == datetime(2025, 7, 1, 12, 0) and a.published_at == datetime(2024, 3, 5, 9, 0)
        aid = a.id
    from app.main import app

    client = _client(app, "article-reader", admin=False)
    link = client.post(f"/api/articles/{aid}/original/link", headers=H).json()["url"]
    anon = _client(app, "article-anon", admin=False)
    anon.cookies.clear()
    page = anon.get(link)  # the sandboxed tab sends no cookie: the signed address is enough
    assert page.status_code == 200
    csp = page.headers["content-security-policy"]
    assert csp.startswith("sandbox") and "allow-scripts" not in csp and "allow-same-origin" not in csp
    assert "<script" not in page.text and 'src="part/1"' in page.text
    part = anon.get(link.replace("/page", "/part/1"))
    assert part.status_code == 200 and part.content == png() and part.headers["content-type"] == "image/png"
    assert anon.get(link.replace(f"/{aid}/page", f"/{aid + 1}/page")).status_code in (403, 404)
    dl = client.get(f"/api/articles/{aid}/original/download")
    assert dl.status_code == 200 and dl.content.startswith(b"Content-Type: multipart/related")
    assert "attachment" in dl.headers["content-disposition"]


def test_a_file_still_being_copied_waits(lib, monkeypatch):
    from app.services import scanner

    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 60)
    (lib / "Inbox" / "fresh.md").write_text("# Fresh\n\ntext", encoding="utf-8")
    with session_scope() as db:
        ready, busy = articles.inbox_files(_library(db))
    assert not ready and [p.name for p, _st in busy] == ["fresh.md"]


def test_watcher_reports_inbox_files_and_article_files(lib):
    snap = [watcher._snapshot(Library(id=99, name="A", path=str(lib), kind=KIND_ARTICLE, is_dump=False,
                                      mode="managed"))]
    assert watcher._interesting(None, str(lib / "Inbox" / "x.md"), snap)
    assert watcher._interesting(None, str(lib / "Inbox" / "y.mhtml"), snap)
    assert watcher._interesting(None, str(lib / "2025" / "2025-01-01 X" / "article.json"), snap)
    assert not watcher._interesting(None, str(lib / ".rc-article-abc" / "article.md"), snap)  # being written


# --- the scan -------------------------------------------------------------------------------------------------------

def _one_article(lib: Path, title="Bridges of the North", created="2025-02-03T00:00:00Z") -> int:
    note = lib / "Inbox" / f"{title}.md"
    note.write_text(f"---\ntitle: {title}\ncreated: {created}\n---\n\nSome text about {title}.\n", encoding="utf-8")
    _aged(note)
    with session_scope() as db:
        assert not _import_inbox(db).failed
        return db.scalar(select(Article.id).where(Article.title == title))


def test_scan_rebuilds_rows_from_the_records_and_follows_a_moved_folder(lib):
    aid = _one_article(lib)
    with session_scope() as db:
        a = db.get(Article, aid)
        uid, folder = a.uid, Path(a.path)
    moved = lib / "2024" / folder.name
    moved.parent.mkdir(parents=True, exist_ok=True)
    folder.rename(moved)  # moved by hand
    with session_scope() as db:
        articles.scan_library(db, _library(db))
        a = db.get(Article, aid)
        assert a.path == str(moved) and not a.missing and a.uid == uid  # the same row, its id kept
        db.delete(a)
        db.commit()
    with session_scope() as db:
        articles.scan_library(db, _library(db))  # a lost row comes back from article.json
        a = db.scalar(select(Article).where(Article.uid == uid))
        assert a is not None and a.title == "Bridges of the North" and a.saved_at == datetime(2025, 2, 3)


# --- the API --------------------------------------------------------------------------------------------------------

def test_list_detail_text_states_and_permissions(lib):
    from app.main import app

    older = _one_article(lib, "Older Article", "2025-01-01T00:00:00Z")
    newer = _one_article(lib, "Newer Article", "2025-03-01T00:00:00Z")
    reader = _client(app, "article-reader", admin=False)
    other = _client(app, "article-other", admin=False)
    with session_scope() as db:
        from app.models import User

        db.get(Article, newer).saved_by = db.scalar(select(User.id).where(User.username == "article-reader"))
    res = reader.get("/api/articles").json()
    titles = [i["title"] for i in res["items"]]
    assert titles.index("Newer Article") < titles.index("Older Article")  # newest saved first
    item = next(i for i in res["items"] if i["id"] == newer)
    assert item["read"] is False and item["saved_at"].startswith("2025-03-01")
    assert reader.put(f"/api/articles/{newer}/state", json={"read": True}, headers=H).json()["read"] is True
    assert [i["id"] for i in reader.get("/api/articles?filter=read").json()["items"]] == [newer]
    assert newer not in [i["id"] for i in reader.get("/api/articles?filter=unread").json()["items"]]
    assert newer in [i["id"] for i in other.get("/api/articles?filter=unread").json()["items"]]  # per user
    assert [i["id"] for i in reader.get("/api/articles?q=older").json()["items"]] == [older]
    assert reader.put(f"/api/articles/{older}/state", json={"percentage": 0.99}, headers=H).json()["read"] is True
    detail = reader.get(f"/api/articles/{newer}").json()
    assert detail["can_change"] is True and detail["path"] is None
    assert other.get(f"/api/articles/{newer}").json()["can_change"] is False
    text = reader.get(f"/api/articles/{newer}/content").json()["html"]
    assert "Some text about Newer Article" in text
    assert reader.get("/api/articles?sort=nonsense").status_code == 400
    # only the person who saved it (or an admin) renames or deletes it
    assert other.patch(f"/api/articles/{newer}", json={"title": "Taken"}, headers=H).status_code == 403
    assert other.delete(f"/api/articles/{newer}", headers=H).status_code == 403
    assert reader.patch(f"/api/articles/{newer}", json={"title": "Renamed Article"}, headers=H).status_code == 200
    with session_scope() as db:
        a = db.get(Article, newer)
        rec = json.loads((Path(a.path) / "article.json").read_text(encoding="utf-8"))
        assert rec["title"] == "Renamed Article" and rec["locked"] == ["title"]
    res = reader.delete(f"/api/articles/{newer}", headers=H)
    assert res.status_code == 200, res.text
    assert reader.get(f"/api/articles/{newer}").status_code == 404


def test_pictures_are_served_with_a_sandbox_policy(lib):
    from app.main import app

    inbox = lib / "Inbox"
    (inbox / "p.png").write_bytes(png())
    note = inbox / "Pictured.md"
    note.write_text("# Pictured\n\n![p](p.png)\n", encoding="utf-8")
    _aged(note), _aged(inbox / "p.png")
    with session_scope() as db:
        _import_inbox(db)
        aid = db.scalar(select(Article.id).where(Article.title == "Pictured"))
    client = _client(app, "article-reader", admin=False)
    html = client.get(f"/api/articles/{aid}/content").json()["html"]
    assert f"/api/articles/{aid}/images/001.png?v=" in html
    res = client.get(f"/api/articles/{aid}/images/001.png")
    assert res.status_code == 200 and res.content == png() and "sandbox" in res.headers["content-security-policy"]
    assert client.get(f"/api/articles/{aid}/images/..%2Farticle.json").status_code == 404
    assert client.get(f"/api/articles/{aid}/images/001.exe").status_code == 404


def test_trash_restore_and_delete_for_good(lib):
    aid = _one_article(lib, "Trashed Article")
    with session_scope() as db:
        a = db.get(Article, aid)
        folder = Path(a.path)
        db.add(ArticleState(user_id=db.scalar(select(__import__("app.models", fromlist=["User"]).User.id).limit(1)),
                            article_id=aid, read_at=datetime(2025, 1, 1)))
        db.commit()
        item = articles.trash(db, a)
        assert not folder.exists() and Path(item.trash_path).is_dir() and a.trashed
        trash.restore_item(db, item, commit=True)
        a = db.get(Article, aid)
        assert not a.trashed and Path(a.path) == folder and folder.is_dir()
        assert db.scalar(select(ArticleState).where(ArticleState.article_id == aid)) is not None  # states kept
        item = articles.trash(db, a)
        where = Path(item.trash_path)
        trash.delete_item(db, item)
        db.commit()
        assert not where.exists() and db.get(Article, aid) is None


def test_a_note_lives_in_the_article_folder_and_travels_with_it(lib):
    from app.main import app

    aid = _one_article(lib, "Noted Article")
    admin = _client(app, "article-admin", admin=True)
    res = admin.put(f"/api/own/article/{aid}/note", json={"text": "My thoughts.", "base": ""}, headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        a = db.get(Article, aid)
        note = Path(a.path) / "My notes" / "Note.md"
        assert note.read_text(encoding="utf-8").startswith("My thoughts.")
        articles.scan_library(db, _library(db))  # the notes folder is no article and no inbox file
        assert db.scalar(select(Article.id).where(Article.title == "Noted Article")) == aid
        item = articles.trash(db, a)
        assert (Path(item.trash_path) / "My notes" / "Note.md").is_file()  # moved with the article
    got = admin.get(f"/api/own/article/{aid}").json()
    assert got["title"] == "Noted Article"


def test_a_note_in_a_subfolder_links_pictures_beside_its_folder(lib):
    inbox = lib / "Inbox"
    (inbox / "sub").mkdir(parents=True, exist_ok=True)
    (inbox / "assets").mkdir(parents=True, exist_ok=True)
    (inbox / "assets" / "x.png").write_bytes(png((5, 5, 200)))
    note = inbox / "sub" / "Deep.md"
    note.write_text("# Deep\n\n![x](../assets/x.png) ![outside](../../../etc.png)\n", encoding="utf-8")
    _aged(note), _aged(inbox / "assets" / "x.png")
    with session_scope() as db:
        assert not _import_inbox(db).failed
        a = db.scalar(select(Article).where(Article.title == "Deep"))
        folder = Path(a.path)
        assert a.original_name == "original/sub/Deep.md" and a.image_count == 1
        assert (folder / "original" / "assets" / "x.png").is_file() and not (inbox / "assets").exists()


def test_a_file_that_fails_waits_until_it_changes(lib):
    bad = lib / "Inbox" / "broken.mhtml"
    bad.write_bytes(b"not an archive at all")
    _aged(bad)
    with session_scope() as db:
        ctx = _import_inbox(db)
        assert ctx.failed and bad.exists()  # left where it is
        assert bad not in articles.inbox_files(_library(db))[0]  # not asked again at every scan
        bad.write_bytes(b"still not an archive, but changed")
        _aged(bad)
        assert bad in articles.inbox_files(_library(db))[0]
    bad.unlink()


WIKI_LIKE = """<!doctype html><html lang="en"><head><title>Foo - Example wiki</title>
<meta property="og:title" content="Foo - Example wiki">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Article","name":"Foo",
 "headline":"a small device that does one thing and is described here in one sentence"}</script></head>
<body><main><h1>Foo</h1><p>Foo is an invented thing used in this test. It has a long enough paragraph to count as the
main text of the page for the readability step, with a second sentence for good measure.</p>
<p>Another paragraph about Foo, also invented, so the page has some body to keep.</p></main></body></html>"""


def test_a_json_ld_headline_never_beats_the_title_the_page_shows():
    info = ah.page_info(WIKI_LIKE, "https://wiki.example.org/wiki/Foo")
    assert info.title == "Foo"  # og:title, <h1> and <title> agree (minus " - Example wiki"); the headline is a sentence
    # the headline counts only when the page says nothing else
    bare = WIKI_LIKE.replace("<title>Foo - Example wiki</title>", "").replace(
        '<meta property="og:title" content="Foo - Example wiki">', "").replace("<h1>Foo</h1>", "")
    assert ah.page_info(bare, "https://wiki.example.org/wiki/Foo").title.startswith("a small device")
    assert ah.strip_site("Release notes - Example", None, "https://example.com/x") == "Release notes"
    assert ah.strip_site("Cats - Dogs", None, "https://example.com/x") == "Cats - Dogs"  # not the site's name


def test_redirect_stubs_are_recognised():
    assert ah.meta_refresh("<meta http-equiv=\"Refresh\" content=\"0; URL='/next?a=1&amp;b=2'\">") == (0.0, "/next?a=1&b=2")
    assert ah.meta_refresh('<meta content="5;url=https://example.com/x" http-equiv="refresh">') == (5.0, "https://example.com/x")
    assert ah.meta_refresh('<meta http-equiv="refresh" content="60">') is None  # a reload, no target
    assert ah.redirect_stub("<html><head><script>window.location.href = '/next';</script></head>"
                            "<body>Redirecting to: /next</body></html>")
    assert ah.redirect_stub(PAGE) is None


def test_a_stop_comes_between_two_dropped_files(lib, monkeypatch):
    """A stop of the app cut the job in the middle of a file and ended it as "interrupted"."""
    from app import jobs
    from app.models import Job

    paths = [lib / "Inbox" / f"Harbour note {n}.md" for n in (1, 2, 3)]
    for n, path in enumerate(paths):
        path.write_text(f"# Harbour note {n}\n\nThe tide came in {n} hours late.\n", encoding="utf-8")
        _aged(path)
    stop = [True]
    monkeypatch.setattr(jobs.JobContext, "should_yield",
                        lambda _ctx: stop[0] and sum(p.exists() for p in paths) == 2)
    job_id = jobs.enqueue("article_import", {"paths": [str(p) for p in paths]}, dedupe=False)
    jobs._run(job_id)
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == "queued" and json.loads(job.params_json)[jobs.REST_IDS] == [str(p) for p in paths[1:]]
    stop[0] = False
    jobs._run(job_id)
    with session_scope() as db:
        assert db.get(Job, job_id).message == "Articles saved: 3, failed: 0"
    assert not any(p.exists() for p in paths)
