"""KOSync for e-paper readers: the KOReader partial MD5, auth by device key, progress both ways."""

import hashlib
import sys
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import session_scope
from app.models import Library, ReadProgress, User
from app.services.kosync import partial_md5
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _reference_partial_md5(path: Path) -> str:
    """KOReader's own algorithm (frontend/util.lua partialMD5), written out independently."""
    md5 = hashlib.md5()
    data = path.read_bytes()
    step, size = 1024, 1024
    for i in range(-1, 11):
        offset = step << (2 * i) if i >= 0 else 0
        if offset >= len(data):
            break
        md5.update(data[offset:offset + size])
    return md5.hexdigest()


def test_partial_md5_matches_koreader(tmp_path):
    for n in (10, 5000, 300_000, 3_000_000):
        f = tmp_path / f"f{n}.bin"
        f.write_bytes(bytes((i * 31 + n) % 251 for i in range(n)))
        assert partial_md5(f) == _reference_partial_md5(f)


def test_a_page_file_opens_at_the_devices_page(libs):  # noqa: F811
    """On page n of N the device sends n / N (rounded): the browser opens page n, stored as n - 1."""
    from app.api.kosync import _to_reading
    from app.models import Comic, utcnow
    from tests.test_trash_and_dump import make_cbz

    _user("page-reader", "reader-pass-2")
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Paged" / "Paged 001.cbz", pages=11))
        user = db.scalar(select(User).where(User.username == "page-reader"))
        for count in (11, 337, 1200):
            comic.page_count = count
            for n in {1, 2, 5, 6, 7, count // 2, count - 1, count}:
                _to_reading(db, user, comic, round(n / count, 4), utcnow())
                db.flush()
                p = db.get(ReadProgress, (user.id, comic.id))
                assert p.page == n - 1, (n, count)
        _to_reading(db, user, comic, 0, utcnow())
        assert p.page == 0
        book = _book(db, libs, "Paged Novel")  # chapters as before: the one the share falls into
        assert isinstance(book, Comic) and book.page_count > 4
        for pct, page in ((0, 0), (0.5 / book.page_count, 0), (1 / book.page_count + 0.001, 1), (1, book.page_count - 1)):
            _to_reading(db, user, book, pct, utcnow())
            db.flush()
            assert db.get(ReadProgress, (user.id, book.id)).page == page
        db.rollback()


def _book(db, libs, name):  # noqa: F811
    books = db.scalar(select(Library).where(Library.kind == "book"))
    if books is None:
        books = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        db.add(books)
        db.flush()
    path = Path(books.path) / name / f"{name}.epub"
    path.parent.mkdir(parents=True, exist_ok=True)
    bookfiles.make_epub(path, name, ["Ann Author"], chapters=6)
    return import_file(db, path)


def test_sync_both_ways(libs):  # noqa: F811
    from app.main import app

    _user("sync-reader", "reader-pass-1")
    with session_scope() as db:
        book = _book(db, libs, "Synced Novel")
        db.commit()
        book_id, doc = book.id, partial_md5(book.path)
    with TestClient(app) as client:
        _signed_in(client, "sync-reader", "reader-pass-1")
        key = client.post("/api/keys", json={"name": "e-reader", "formats": "epub"}, headers=H).json()["key"]
        dev = {"x-auth-user": "Sync-Reader", "x-auth-key": hashlib.md5(key.encode()).hexdigest()}
        assert client.get("/kosync/users/auth", headers=dev).status_code == 200
        assert client.get("/kosync/users/auth", headers=dev | {"x-auth-key": "0" * 32}).status_code == 401
        assert client.post("/kosync/users/create", json={"username": "x", "password": "y"}).status_code == 402
        nothing = client.get(f"/kosync/syncs/progress/{doc}", headers=dev)
        assert nothing.status_code == 200 and nothing.json() == {}  # nothing yet (0.70: the stock answer, was 204)

        # the device reads 40 %: RealLibrary knows it (Continue reading, the browser opens there)
        r = client.put("/kosync/syncs/progress", headers=dev, json={
            "document": doc, "progress": "/body/DocFragment[3]/body/p[2]/text().0", "percentage": 0.4,
            "device": "Reader", "device_id": "abc"})
        assert r.status_code == 200
        with session_scope() as db:
            p = db.get(ReadProgress, (db.scalar(select(User.id).where(User.username == "sync-reader")), book_id))
            assert p.percentage == 0.4 and p.location is None and not p.completed
        back = client.get(f"/kosync/syncs/progress/{doc}", headers=dev).json()
        assert back["progress"].startswith("/body/DocFragment[3]") and back["device"] == "Reader"  # its own place

        # later the browser reads to 70 %: the device gets the browser's percentage
        with session_scope() as db:
            uid = db.scalar(select(User.id).where(User.username == "sync-reader"))
            p = db.get(ReadProgress, (uid, book_id))
            p.updated_at = p.updated_at + timedelta(minutes=5)
            db.commit()
        assert client.post(f"/api/comics/{book_id}/progress", headers=H,
                           json={"page": 3, "location": "epubcfi(/6/8!/4/2)", "percentage": 0.7}).status_code == 200
        with session_scope() as db:
            p = db.get(ReadProgress, (uid, book_id))
            p.updated_at = p.updated_at + timedelta(minutes=10)
            db.commit()
        back = client.get(f"/kosync/syncs/progress/{doc}", headers=dev).json()
        assert back["percentage"] == 0.7 and back["device"] == "RealLibrary" and back["progress"] == ""

        # the device finishes the book: read
        client.put("/kosync/syncs/progress", headers=dev, json={"document": doc, "progress": "", "percentage": 1.0,
                                                                "device": "Reader", "device_id": "abc"})
        with session_scope() as db:
            assert db.get(ReadProgress, (uid, book_id)).completed
        # "Filename" matching on the device: the MD5 of the file name
        name_doc = hashlib.md5(b"Synced Novel.epub").hexdigest()
        assert client.put("/kosync/syncs/progress", headers=dev, json={"document": name_doc, "percentage": 0.2,
                                                                       "device": "Reader"}).status_code == 200
