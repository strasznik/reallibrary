"""0.70: browsing must not wake the collection disks. The library grid, a series page, Home, tags, search,
author pages, a book cycle, variant thumbnails and covers with a stored thumbnail answer from the database and the
thumbnails folder only: no open, stat, listing or archive read of anything under the library folders. Only opening a
specific comic (its page, the reader) may touch its file. The sidebar's library folder check runs at most every
15 minutes (``api.common.dir_exists``)."""

import builtins
import io
import os
import sys
import traceback
from pathlib import Path

import pytest
from sqlalchemy import select

from app import iostats, settings_store
from app.api import common
from app.db import session_scope
from app.models import Comic, ReadProgress, User
from app.services import pages
from app.services.library import assign_series
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))


@pytest.fixture
def touched(libs, monkeypatch):  # noqa: F811
    """Every open / stat / listing of a path under the library folders, with where it came from."""
    root = str(libs)
    hits: list[tuple[str, str, str]] = []

    def note(kind, p):
        try:
            s = os.fspath(p)
        except TypeError:
            return  # a file descriptor
        if isinstance(s, bytes):
            s = s.decode(errors="ignore")
        if isinstance(s, str) and s.startswith(root):
            hits.append((kind, s, "".join(traceback.format_stack(limit=8)[:-2])))

    for name in ("stat", "lstat", "scandir", "listdir"):
        orig = getattr(os, name)

        def wrapped(p=".", *a, _orig=orig, _name=name, **kw):
            note(_name, p)
            return _orig(p, *a, **kw)

        monkeypatch.setattr(os, name, wrapped)
    real_open = io.open

    def opening(f, *a, **kw):
        note("open", f)
        return real_open(f, *a, **kw)

    monkeypatch.setattr(builtins, "open", opening)
    monkeypatch.setattr(io, "open", opening)
    return hits


def _setup(libs):  # noqa: F811
    from bookfiles import make_epub

    from tests.test_file_safety_0_26 import _books_lib

    with session_scope() as db:
        lib = _comics_lib(db)
        ids = []
        for n in (1, 2):
            c = import_file(db, make_cbz(Path(lib.path) / "Browse Pub" / "Browsedisk Saga"
                                         / f"Browsedisk Saga 00{n} (2020).cbz"))
            assign_series(db, c, lib)
            c.creators_json = '{"writer": ["Jane Browsedisk"]}'
            ids.append(c.id)
        blib = _books_lib(db, libs)
        book = import_file(db, make_epub(Path(blib.path) / "Browse Author" / "Browsedisk Book.epub", "Browsedisk Book",
                                         ["Browse Author"]))
        assign_series(db, book, blib)
        db.flush()
        user = db.scalar(select(User).where(User.is_admin.is_(True)))
        if user is not None:
            db.add(ReadProgress(user_id=user.id, comic_id=ids[0], page=1))
        settings_store.set_setting(db, "allow_spoilers", True)
        for c in db.scalars(select(Comic).where(Comic.id.in_([*ids, book.id]))):
            pages.cover_bytes(c)  # the stored thumbnails the grid shows (made when the files were read)
        return {"lib": lib.id, "blib": blib.id, "series": db.get(Comic, ids[0]).series_id, "ids": ids,
                "book": book.id, "book_series": book.series_id}


def test_browsing_never_touches_the_library_files(libs, touched):  # noqa: F811
    from app.main import app

    from tests.test_v0_29 import _jpeg

    del touched[:]
    ids = _setup(libs)
    client = _admin_client(app)
    res = client.put(f"/api/series/{ids['series']}/upload", params={"name": "Browsedisk #1 variant.jpg",
                                                                     "kind": "variant"}, content=_jpeg(), headers=H)
    thumb = res.json()["variant"]["thumb_url"]
    client.get(thumb)  # built once, when the variant is added (an upload)
    client.get("/api/libraries", headers=H)  # the folder check, remembered for 15 minutes
    # a saved view of the Covers layout (services/saved_views.py): saving and listing it are database only
    view = client.post("/api/saved-views", json={"library_id": ids["lib"], "name": "Browsedisk TPB", "params": {
        "view": "comics", "format": "tpb,omnibus", "q": "Browsedisk", "sort": "release_asc"}}, headers=H)
    assert view.status_code == 200, view.text
    del touched[:]
    io_before = len([e for e in iostats._events if e[2] == "web"])
    urls = [
        "/api/libraries", "/api/home", f"/api/series?library_id={ids['lib']}", f"/api/series/{ids['series']}",
        f"/api/comics?series_id={ids['series']}", f"/api/comics?library_id={ids['lib']}", "/api/tags?limit=1000",
        "/api/comics?q=Browsedisk&limit=48", "/api/series?q=Browsedisk", "/api/authors?q=Jane",
        # Home's search results: comics and manga apart, as series or volumes, by format, counted per library
        "/api/series?q=Browsedisk&kind=comic,manga&format=issue,tpb&sort=year_asc",
        "/api/comics?q=Browsedisk&kind=comic,manga&format=issue,tpb&sort=release_asc&limit=48&per_library=true",
        "/api/series?q=Browsedisk&kind=book", "/api/comics?q=Browsedisk&kind=book&limit=48",
        "/api/authors/works?name=Jane%20Browsedisk", f"/api/libraries/{ids['lib']}/publishers", "/api/arcs",
        "/api/suggest/series?q=Brow", "/api/shelves", "/api/reading/stats", "/api/books/authors",
        f"/api/series?library_id={ids['blib']}", f"/api/series/{ids['book_series']}",
        f"/api/comics?library_id={ids['blib']}", f"/api/comics/{ids['ids'][0]}/cover", f"/api/comics/{ids['book']}/cover",
        thumb, "/api/comics?tag=Browsedisk&sort=series&limit=60",
        # the Covers layout with several formats and every sort, the search results' sorts, the saved views
        f"/api/comics?library_id={ids['lib']}&format=tpb,omnibus,issue&q=Browsedisk&sort=release_asc&limit=60",
        f"/api/comics?library_id={ids['lib']}&format=issue&sort=release_desc&offset=60&limit=60",
        "/api/comics?q=Browsedisk&sort=relevance&limit=48", "/api/comics?q=Browsedisk&sort=year_asc&limit=48",
        "/api/series?q=Browsedisk&sort=relevance", "/api/series?q=Browsedisk&sort=release_desc",
        "/api/saved-views", f"/api/saved-views?library_id={ids['lib']}",
        # the run picker's rows and the stored series consistency report
        f"/api/suggest/series?library_id={ids['lib']}", "/api/admin/series-report",
    ]
    for url in urls:
        res = client.get(url, headers=H)
        assert res.status_code == 200, (url, res.status_code, res.text[:200])
        assert not touched, (url, touched[0][0], touched[0][1], touched[0][2])
    # making the series consistency report reads the database only (services/series_report.py)
    from app.services import series_report

    with session_scope() as db:
        series_report.build(db)
    assert not touched, (touched[0][0], touched[0][1], touched[0][2])
    assert len([e for e in iostats._events if e[2] == "web"]) == io_before


def test_the_library_folder_check_is_kept_for_a_while(libs, monkeypatch):  # noqa: F811
    calls = []
    real = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: calls.append(str(self)) or real(self))
    common.forget_dirs()
    assert common.dir_exists(str(libs)) and common.dir_exists(str(libs))
    assert calls == [str(libs)] and common.DIR_TTL >= 600
    common.forget_dirs()
    common.dir_exists(str(libs))
    assert len(calls) == 2


def test_variant_reads_are_shown_in_disk_access():
    assert "variant_read" in iostats.KINDS


def test_browsing_articles_never_touches_the_library_files(libs, touched):  # noqa: F811
    """Saved articles: the list (every filter and sort), the detail and the sidebar answer from the database;
    only opening an article's text reads its folder."""
    from app.main import app

    from tests.test_articles import _one_article, article_library

    with article_library(libs) as root:
        aid = _one_article(root, "Browsedisk Article")
        client = _admin_client(app)
        client.get("/api/libraries", headers=H)  # the folder check, remembered for 15 minutes
        del touched[:]
        for url in ("/api/articles", "/api/articles?filter=unread", "/api/articles?filter=read",
                    "/api/articles?sort=published", "/api/articles?q=Browsedisk", f"/api/articles/{aid}",
                    "/api/libraries"):
            res = client.get(url, headers=H)
            assert res.status_code == 200, (url, res.status_code, res.text[:200])
            assert not touched, (url, touched[0][0], touched[0][1], touched[0][2])
        assert client.get(f"/api/articles/{aid}/content", headers=H).status_code == 200
        assert touched  # opening the text is the one read (the check above would miss nothing then)


def test_browsing_watch_later_never_touches_the_library_files(libs, touched, monkeypatch):  # noqa: F811
    """EXPERIMENTAL Watch later: the list (every filter, the search), a video's detail, its thumbnail (from the
    thumbnails cache) and the sidebar answer from the database; only playing or downloading the file reads its folder."""
    from app.main import app
    from app.services import video_youtube as vy
    from app.services import watch_later as wl

    from app import jobs
    from tests.test_watch_later import Ctx, FakeYtdlp, _queue_only, _save, watch_library

    monkeypatch.setattr(jobs, "enqueue", _queue_only)  # the test runs the download itself
    fake = FakeYtdlp()
    monkeypatch.setattr(vy, "_runner", fake.meta)
    monkeypatch.setattr(vy, "MIN_GAP_S", 0.0)
    monkeypatch.setattr(wl, "_download_runner", fake.download)
    with watch_library(libs):
        client = _admin_client(app)
        wid = _save(client)["id"]
        with session_scope() as db:
            wl.run_download(db, Ctx(), {"watch_id": wid})
        client.get("/api/libraries", headers=H)  # the folder check, remembered for 15 minutes
        detail = client.get(f"/api/watch-later/{wid}", headers=H).json()
        del touched[:]
        for url in ("/api/watch-later", "/api/watch-later?filter=unwatched", "/api/watch-later?filter=watched",
                    "/api/watch-later?q=tide", f"/api/watch-later/{wid}", detail["thumb_url"], "/api/libraries"):
            res = client.get(url, headers=H)
            assert res.status_code == 200, (url, res.status_code, res.text[:200])
            assert not touched, (url, touched[0][0], touched[0][1], touched[0][2])
        assert client.get(detail["video_url"], headers={**H, "Range": "bytes=0-3"}).status_code == 206
        assert touched  # playing the file is the read (the check above would miss nothing then)
