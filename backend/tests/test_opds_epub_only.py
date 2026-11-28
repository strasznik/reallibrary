"""A device key that opens only EPUB (for example an e-paper reader running the CrossPoint firmware)."""

import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import session_scope
from app.models import ApiKey, Comic, Library, User
from app.api.opds import hash_key
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def test_an_epub_key_sees_only_epub(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        books = db.scalar(select(Library).where(Library.kind == "book"))
        if books is None:
            books = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
            db.add(books)
            db.flush()
        epub = Path(books.path) / "Epub Only" / "Epub Only Novel.epub"
        epub.parent.mkdir(parents=True, exist_ok=True)
        bookfiles.make_epub(epub, "Epub Only Novel", ["Ann Author"])
        e = import_file(db, epub)
        comic = import_file(db, make_cbz(libs / "Comics" / "EpubTest" / "Not For Ereader 001.cbz"))
        user = db.scalar(select(User))
        db.add(ApiKey(user_id=user.id, name="e-reader", key_hash=hash_key("rc_epubonlykey1"), prefix="rc_epubon",
                      formats=".epub"))
        db.add(ApiKey(user_id=user.id, name="iPad", key_hash=hash_key("rc_everything1"), prefix="rc_everyt"))
        db.commit()
        epub_id, cbz_id, books_id = e.id, comic.id, books.id
        comics_lib = comic.library_id
    with TestClient(app) as client:
        root = client.get("/opds/key/rc_epubonlykey1/").text
        assert f"/libraries/{books_id}" in root and f"/libraries/{comics_lib}\"" not in root
        recent = client.get("/opds/key/rc_epubonlykey1/recent").text
        assert f"/comics/{epub_id}/file" in recent and f"/comics/{cbz_id}/file" not in recent
        assert "Not For Ereader" not in client.get("/opds/key/rc_epubonlykey1/search?q=Ereader").text
        assert client.get(f"/opds/key/rc_epubonlykey1/comics/{cbz_id}/file").status_code == 404
        assert client.get(f"/opds/key/rc_epubonlykey1/comics/{epub_id}/file").status_code == 200
        # 0.45: no cover or thumbnail of a CBZ for an EPUB-only key either; its own books' covers still answer
        for img in ("cover.jpg", "thumb.jpg"):
            assert client.get(f"/opds/key/rc_epubonlykey1/comics/{cbz_id}/{img}").status_code == 404
            assert client.get(f"/opds/key/rc_epubonlykey1/comics/{epub_id}/{img}").status_code == 200
            assert client.get(f"/opds/key/rc_everything1/comics/{cbz_id}/{img}").status_code == 200
        # the same through HTTP Basic (CrossPoint's username/password fields)
        assert f"/comics/{cbz_id}/file" not in client.get("/opds/recent", auth=("u", "rc_epubonlykey1")).text
        # a key without formats sees everything
        assert f"/comics/{cbz_id}/file" in client.get("/opds/key/rc_everything1/recent?page=0").text \
            or f"/comics/{cbz_id}/file" in client.get("/opds/key/rc_everything1/search?q=Ereader").text
