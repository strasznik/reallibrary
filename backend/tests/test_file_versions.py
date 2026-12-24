"""A file replaced under its place: the reader, the browser's cache and an OPDS app get the new pages, never the old
ones or a mix (the addresses name the file's version, api/common.py ``file_version``)."""

import io
import os
import time
import zipfile

import pytest
from PIL import Image

from app.db import session_scope
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

RED, BLUE = (200, 0, 0), (0, 0, 200)
LONG_AGO = time.time() - 700 * 86400  # a browser keeps an undated answer for a tenth of its file's age


def _comic(path, colour, count, size=(60, 90)):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for n in range(count):
            page = io.BytesIO()
            Image.new("RGB", (size[0], size[1] + n), colour).save(page, "PNG")
            zf.writestr(f"p{n:03}.png", page.getvalue())
    os.utime(path, (LONG_AGO, LONG_AGO))
    return path


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    name = f"versions-{time.time_ns()}"
    _user(name, "versions-pass-1")
    with TestClient(app) as c:
        _signed_in(c, name, "versions-pass-1")
        c.reader = name
        yield c


def _colour(client, detail, index):
    r = client.get(f"/api/comics/{detail['id']}/pages/{index}?w=1800&v={detail['file_version']}")
    assert r.status_code == 200, r.text
    return Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((0, 0))


def test_a_file_changed_on_disk_with_the_same_date_is_read_anew(libs, client):  # noqa: F811
    path = _comic(libs / "Comics" / "Versions" / "Paper Lantern 001 (2020).cbz", RED, 6)
    with session_scope() as db:
        cid = import_file(db, path).id
    before = client.get(f"/api/comics/{cid}").json()
    assert _colour(client, before, 2) == RED

    _comic(path, BLUE, 9)
    with session_scope() as db:
        assert import_file(db, path).id == cid
    after = client.get(f"/api/comics/{cid}").json()
    assert after["page_count"] == 9 and after["file_version"] != before["file_version"]
    assert [_colour(client, after, n) for n in (2, 8)] == [BLUE, BLUE]


def test_the_browser_asks_again_for_a_file(libs, client):  # noqa: F811
    with session_scope() as db:
        cid = import_file(db, _comic(libs / "Comics" / "Versions" / "Paper Lantern 002 (2020).cbz", RED, 5)).id
    for url in (f"/api/comics/{cid}/file", f"/api/comics/{cid}/offline/file?source=original"):
        r = client.get(url)
        assert r.status_code == 200 and "no-cache" in r.headers["cache-control"] and r.headers["etag"], url


def test_the_streamed_pages_of_an_opds_app_name_the_version_too(libs, client):  # noqa: F811
    with session_scope() as db:
        cid = import_file(db, _comic(libs / "Comics" / "Versions" / "Paper Lantern 003 (2020).cbz", RED, 5)).id
    version = client.get(f"/api/comics/{cid}").json()["file_version"]
    key = client.post("/api/keys", json={"name": "tablet"}, headers=H).json()["key"]
    feed = client.get("/opds/recent", auth=(client.reader, key))
    assert feed.status_code == 200, feed.text
    assert f"/comics/{cid}/page/{{pageNumber}}?width={{maxWidth}}&amp;v={version}" in feed.text
