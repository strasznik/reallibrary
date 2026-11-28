"""An EPUB opened from the Dump on a phone went to the page reader, which extracted the EPUB and
served its XHTML chapters as "page images" (200, an image the browser cannot show; the reader retried page 0).
The frontend now opens such a file in the EPUB reader (frontend/src/readerChoice.ts); the server answers the page
reader's requests for an e-book with a clear message instead of extracting it, and still serves the file for the
EPUB reader and keeps it whole offline. A Dump CBZ and an EPUB of images in a comic library keep their pages."""

import shutil
import sys
from pathlib import Path

from app.db import session_scope
from app.models import Comic
from app.services import pages
from tests.test_file_safety_0_26 import _admin
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _drop(ids: list[int]) -> None:
    with session_scope() as db:
        for cid in ids:
            c = db.get(Comic, cid)
            if c is not None:
                Path(c.path).unlink(missing_ok=True)
                c.tags = []
                db.delete(c)


def test_dump_epub_has_no_page_images_and_says_so(libs):  # noqa: F811
    path = libs / "Dump" / "Books" / "Zzepub Reader Book.epub"
    path.parent.mkdir(parents=True, exist_ok=True)
    bookfiles.make_epub(path, "Zzepub Reader Book", ["Zzepub Author"], chapters=4)
    cbz = make_cbz(libs / "Dump" / "Zzepub Reader Comic 001.cbz")
    with session_scope() as db:
        book, comic = import_file(db, path), import_file(db, cbz)
        db.commit()
        book_id, comic_id = book.id, comic.id
        assert book.format == "book" and book.library.is_dump and book.library.kind == "comic"
        assert pages.has_no_page_images(book) and not pages.has_no_page_images(comic)
    client = _admin()
    try:
        detail = client.get(f"/api/comics/{book_id}").json()
        # what frontend/src/readerChoice.ts decides on: a Dump file the server read as an e-book
        assert (detail["is_dump"], detail["format"], detail["file_ext"]) == (True, "book", ".epub")
        res = client.get(f"/api/comics/{book_id}/prepare")
        assert res.status_code == 200
        assert res.json()["state"] == "error" and res.json()["error"] == pages.NOT_PAGES
        for url in (f"/api/comics/{book_id}/pages/0?w=1200", f"/api/comics/{book_id}/thumbs/0"):
            res = client.get(url)
            assert res.status_code == 415 and res.json()["detail"] == pages.NOT_PAGES
        # nothing was extracted to the reader cache for it
        assert not pages.is_cached(_row(book_id))
        # the EPUB reader's file, and "Download to browser" keeps it whole (services/offline.mode "file")
        res = client.get(f"/api/comics/{book_id}/file")
        assert res.status_code == 200 and res.content[:2] == b"PK"
        assert client.get(f"/api/comics/{book_id}/offline").json() == {
            "state": "ready", "source": "original", "size": path.stat().st_size, "pages": []}
        # a Dump CBZ still reads page by page
        assert client.get(f"/api/comics/{comic_id}/prepare").json()["state"] in ("extracting", "ready")
        res = client.get(f"/api/comics/{comic_id}/pages/0?w=1200")
        assert res.status_code == 200 and res.headers["content-type"].startswith("image/")
    finally:
        client.__exit__(None, None, None)
        _drop([book_id, comic_id])


def test_epub_of_images_in_a_comic_library_keeps_its_pages(libs):  # noqa: F811
    cbz = make_cbz(libs / "Comics" / "Zzepub" / "Zzepub Picture 001.cbz")
    path = cbz.with_suffix(".epub")
    shutil.move(cbz, path)
    with session_scope() as db:
        comic = import_file(db, path)
        db.commit()
        cid = comic.id
        assert comic.format != "book" and not pages.has_no_page_images(comic)
    client = _admin()
    try:
        assert client.get(f"/api/comics/{cid}/prepare").json()["state"] in ("extracting", "ready")
        res = client.get(f"/api/comics/{cid}/pages/0?w=1200")
        assert res.status_code == 200 and res.headers["content-type"].startswith("image/")
    finally:
        client.__exit__(None, None, None)
        _drop([cid])


def test_mobi_has_no_page_images():
    from types import SimpleNamespace

    assert pages.has_no_page_images(SimpleNamespace(file_ext=".mobi", pages_json="[]", format="book"))
    assert not pages.has_no_page_images(SimpleNamespace(file_ext=".pdf", pages_json="[]", format="book"))
    assert not pages.has_no_page_images(SimpleNamespace(file_ext=".cbz", pages_json='["a.xhtml"]', format="issue"))


def _row(cid: int) -> Comic:
    with session_scope() as db:
        c = db.get(Comic, cid)
        db.expunge(c)
        return c
