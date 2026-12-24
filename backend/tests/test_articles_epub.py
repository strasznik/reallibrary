"""Saved articles on e-readers: the EPUB (links, lists, quotes, code, tables and pictures kept; WebP converted to an
EPUB core type; the same bytes when made again, so KOSync "Binary" matching finds it), its download, the OPDS feed,
KOSync / CrossPoint progress marking an article read, Send to Kindle. epubcheck runs when it is installed
(``java -jar <epubcheck>``; RC_EPUBCHECK names the jar); every article here is invented."""

import hashlib
import io
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Article, ArticleState, User
from app.services import articles, send_reader
from app.services.kosync import partial_md5
from tests.test_articles import Ctx, _aged, _import_inbox, article_library, png
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

RICH = """---
title: A Field Guide to Clouds
source: https://example.com/clouds
author: Cy Example
created: 2025-04-01T09:00:00Z
published: 2025-03-30
lang: en
---

Clouds come in **many** shapes, see [the atlas](https://example.com/atlas) & more.

## Kinds

- Cumulus
- Stratus <sup>1</sup>

1. First
2. Second

> A quoted line about the sky.

```
code   keeps  its spaces
```

| Name | Height |
|------|--------|
| Cirrus | high |

![a photo](photo.webp) ![a diagram](diagram.svg) ![a chart](chart.png)

![remote](https://img.example.net/remote.jpg)

### Notes

The end.
"""


def webp() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (6, 4), (10, 120, 200)).save(buf, "WEBP")
    return buf.getvalue()


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'


@pytest.fixture
def article(libs):  # noqa: F811
    with article_library(libs) as root:
        inbox = root / "Inbox"
        (inbox / "photo.webp").write_bytes(webp())
        (inbox / "diagram.svg").write_bytes(SVG)
        (inbox / "chart.png").write_bytes(png())
        (inbox / "Clouds.md").write_text(RICH, encoding="utf-8")
        for p in inbox.iterdir():
            _aged(p)
        with session_scope() as db:
            assert not _import_inbox(db).failed
            aid = db.scalar(select(Article.id).where(Article.title == "A Field Guide to Clouds"))
        yield aid


def _epubcheck() -> list[str] | None:
    jar = os.environ.get("RC_EPUBCHECK") or shutil.which("epubcheck")
    if not jar or not shutil.which("java"):
        return None
    with open(jar, "rb") as fh:
        head = fh.read(2)
    return ["java", "-jar", jar] if head == b"PK" else [jar]


def test_the_epub_keeps_the_structure_and_converts_pictures(article):
    with session_scope() as db:
        a = db.get(Article, article)
        path = articles.epub_for(db, a)
        assert a.ko_hash == partial_md5(path) and a.epub_name == "2025-04-01 A Field Guide to Clouds.epub"
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        assert names[0] == "mimetype" and z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        text = "".join(z.read(n).decode() for n in names if n.endswith(".xhtml") and "/text/" in n)
        opf = z.read("OEBPS/content.opf").decode()
    assert '<a href="https://example.com/atlas">the atlas</a>' in text and "&amp; more" in text
    assert "<li>Cumulus</li>" in text and "<blockquote>" in text and "<table>" in text
    assert "code   keeps  its spaces" in text and "<sup>1</sup>" in text
    assert "OEBPS/images/001.jpg" in names and "OEBPS/images/002.svg" in names and "OEBPS/images/003.png" in names
    assert "image/svg+xml" in opf and "image/webp" not in opf  # WebP became JPEG (EPUB 3.2 core types)
    assert "img.example.net/remote.jpg" in text and 'src="https://' not in text  # a link, not a remote picture
    assert "RealLibrary article" in opf and "Cy Example" in opf and "urn:uuid:" in opf
    cmd = _epubcheck()
    if cmd is None:
        pytest.skip("epubcheck is not installed (the rest of the test ran)")
    run = subprocess.run([*cmd, str(path)], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    assert "No errors or warnings detected" in run.stdout + run.stderr


def test_the_epub_is_the_same_bytes_when_made_again(article):
    with session_scope() as db:
        a = db.get(Article, article)
        first = articles.epub_for(db, a).read_bytes()
        ko = a.ko_hash
        shutil.rmtree(articles.epub_dir())  # the data folder's copy lost
        a.epub_stamp = None
        db.commit()
        again = articles.epub_for(db, a).read_bytes()
        assert hashlib.sha256(first).digest() == hashlib.sha256(again).digest() and a.ko_hash == ko


def test_two_requests_at_the_same_time_make_it_once_each(article, monkeypatch):
    from app.services import epub_writer

    real, others = epub_writer.write_epub, []

    def write(tmp, *args, **kwargs):
        real(tmp, *args, **kwargs)
        if not others:  # the second request comes in between the first one's file and its place
            others.append(None)
            with session_scope() as db:
                others.append(articles.epub_for(db, db.get(Article, article)).read_bytes())
    monkeypatch.setattr(epub_writer, "write_epub", write)
    with session_scope() as db:
        path = articles.epub_for(db, db.get(Article, article))
        assert path.read_bytes() == others[1]
    assert [p.name for p in articles.epub_dir().iterdir()] == [path.name]


def test_a_failed_epub_leaves_nothing_behind(article, monkeypatch):
    from app.services import epub_writer

    def write(tmp, *_args, **_kwargs):
        tmp.write_bytes(b"half")
        raise OSError("No space left on device")
    monkeypatch.setattr(epub_writer, "write_epub", write)
    with session_scope() as db, pytest.raises(OSError):
        articles.epub_for(db, db.get(Article, article))
    assert not list(articles.epub_dir().iterdir())


@pytest.fixture
def reader():
    from app.main import app

    _user("art-reader", "art-reader-pass")
    with TestClient(app) as client:
        _signed_in(client, "art-reader", "art-reader-pass")
        key = client.post("/api/keys", json={"name": "e-reader", "formats": "epub"}, headers=H).json()["key"]
        cbz_key = client.post("/api/keys", json={"name": "comics", "formats": "cbz"}, headers=H).json()["key"]
    return {"key": key, "cbz_key": cbz_key,
            "sync": {"x-auth-user": "art-reader", "x-auth-key": hashlib.md5(key.encode()).hexdigest()}}


def test_download_opds_and_kosync(article, reader):
    from app.main import app

    with TestClient(app) as client:
        _signed_in(client, "art-reader", "art-reader-pass")
        dl = client.get(f"/api/articles/{article}/epub")
        assert dl.status_code == 200 and dl.headers["content-type"] == "application/epub+zip"
        assert "A%20Field%20Guide%20to%20Clouds.epub" in dl.headers["content-disposition"]
        key = reader["key"]
        root = client.get(f"/opds/key/{key}/").text
        assert f"/opds/key/{key}/articles" in root
        feed = client.get(f"/opds/key/{key}/articles").text
        assert "A Field Guide to Clouds" in feed and f"/articles/{article}/file" in feed and "Cy Example" in feed
        got = client.get(f"/opds/key/{key}/articles/{article}/file")
        assert got.status_code == 200 and got.content == dl.content  # the same bytes as the download
        cbz = reader["cbz_key"]
        assert "/articles" not in client.get(f"/opds/key/{cbz}/").text  # a key for comics only: no articles
        assert client.get(f"/opds/key/{cbz}/articles/{article}/file").status_code == 404
        with session_scope() as db:
            doc = db.get(Article, article).ko_hash
        # an e-reader reports its place: the article's progress, then read at the end
        r = client.put("/kosync/syncs/progress", headers=reader["sync"],
                       json={"document": doc, "progress": "/body/DocFragment[2]", "percentage": 0.4,
                             "device": "Reader", "device_id": "R1"})
        assert r.status_code == 200, r.text
        with session_scope() as db:
            uid = db.scalar(select(User.id).where(User.username == "art-reader"))
            st = db.get(ArticleState, (uid, article))
            assert st.percentage == pytest.approx(0.4) and st.read_at is None
        client.put("/kosync/syncs/progress", headers=reader["sync"],
                   json={"document": doc, "progress": "x", "percentage": 0.99, "device": "Reader", "device_id": "R1"})
        assert client.get(f"/api/articles/{article}").json()["read"] is True
        # the browser read further later: the device gets the app's place
        client.put(f"/api/articles/{article}/state", json={"read": False, "percentage": 0.5}, headers=H)
        with session_scope() as db:
            st = db.get(ArticleState, (uid, article))
            from datetime import timedelta

            st.updated_at = st.updated_at + timedelta(minutes=5)
            db.commit()
        back = client.get(f"/kosync/syncs/progress/{doc}", headers=reader["sync"]).json()
        assert back["device"] == "RealLibrary" and back["percentage"] == pytest.approx(0.5)


def test_send_to_kindle_mails_the_epub(article, reader, monkeypatch):
    sent = {}

    def fake_mail(cfg, to, subject, body, attachment=None, attachment_name=None, mime=None):
        sent.update(to=to, subject=subject, name=attachment_name, data=attachment.read_bytes(), mime=mime)

    monkeypatch.setattr(send_reader, "send_mail", fake_mail)
    from app.main import app

    with TestClient(app) as client:
        _signed_in(client, "art-reader", "art-reader-pass")
        check = client.get(f"/api/articles/{article}/kindle").json()
        assert check["ok"] is False and check["setup"] in ("smtp", "address")
        with session_scope() as db:
            send_reader.save_smtp(db, {"host": "smtp.example.org", "port": 587, "security": "starttls", "user": "",
                                       "password": "", "from_addr": "library@example.org", "max_mb": 25})
            uid = db.scalar(select(User.id).where(User.username == "art-reader"))
            send_reader.set_kindle_address(db, uid, "reader@kindle.example.com")
            db.commit()
        try:
            assert client.get(f"/api/articles/{article}/kindle").json()["ok"] is True
            r = client.post(f"/api/articles/{article}/kindle", headers=H)
            assert r.status_code == 200 and r.json()["job_id"]
            with session_scope() as db:
                out = send_reader.run_send_kindle(db, Ctx(), {"article_id": article, "user_id": uid})
            assert out.startswith("Sent to Kindle: A Field Guide to Clouds")
            assert sent["to"] == "reader@kindle.example.com" and sent["name"].endswith(".epub")
            assert sent["data"][:2] == b"PK" and sent["mime"] == ("application", "epub+zip")
            # at most 20 of one user's mails wait
            codes = [client.post(f"/api/articles/{article}/kindle", headers=H).status_code for _ in range(20)]
            assert codes == [200] * 19 + [429]
        finally:
            with session_scope() as db:
                from app import settings_store

                settings_store.set_setting(db, send_reader.SETTING, dict(send_reader.DEFAULT_SMTP))
                from app.models import Job

                for job in db.scalars(select(Job).where(Job.type == "send_to_kindle", Job.status == "queued")):
                    job.status = "done"
                db.commit()


def test_the_epub_does_not_depend_on_the_process(article):
    """Two processes with other hash seeds (a set's order) make the same bytes."""
    import sys

    from app.config import get_config

    code = ("import hashlib, sys; from app.db import session_scope, init_engine; from app.models import Article; "
            "from app.services import articles; init_engine()\n"
            "with session_scope() as db:\n"
            f"    a = db.get(Article, {article}); a.epub_stamp = None; p = articles.epub_for(db, a)\n"
            "    print(hashlib.sha256(p.read_bytes()).hexdigest())")
    digests = set()
    for seed in ("1", "2"):
        env = os.environ | {"PYTHONHASHSEED": seed, "RC_DATA_DIR": str(get_config().data_dir),
                            "RC_LIBRARY_DIR": str(get_config().library_dir)}
        out = subprocess.run([sys.executable, "-c", code], env=env, cwd=Path(__file__).resolve().parents[1],
                             capture_output=True, text=True, timeout=120)
        assert out.returncode == 0, out.stderr[-2000:]
        digests.add(out.stdout.strip().splitlines()[-1])
    assert len(digests) == 1
