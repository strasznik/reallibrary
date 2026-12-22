"""Operational controls use an isolated catalog with invented files, without workers or network."""
import errno
import threading
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import iostats, jobs, maintenance_mode as mode
from app.db import session_scope
from app.main import app
from app.models import Comic, Library, LibraryGrant, User
from app.security import hash_password
from app.services import backup, images
from tests.test_fast_accept import H, _admin_client


@pytest.fixture
def accounts(tmp_path):
    admin = _admin_client(app)
    try:
        with session_scope() as db:
            user = User(username="sample_reader", password_hash=hash_password("reader-pass-test"))
            a = Library(name="OpenShelf", path=str(tmp_path / "One"), kind="book")
            b = Library(name="OtherShelf", path=str(tmp_path / "Two"), kind="comic")
            db.add_all([user, a, b])
            db.flush()
            def item(lib, name, parent=None):
                c = Comic(file_name=name, file_ext=".cbz", series_name=name, page_count=3, library_id=lib.id,
                          path=lib.path + "/" + name, book_id=parent)
                db.add(c)
                db.flush()
                return c.id
            first, second = item(a, "AllowedTitle"), item(b, "OtherTitle")
            extra = item(a, "AlternateFormat", first)
        yield admin, user.id, a.id, b.id, first, second, extra
    finally:
        mode.status(False)
        with session_scope() as db:
            for obj in [db.get(User, user.id), db.get(Library, a.id), db.get(Library, b.id)]:
                if obj:
                    db.delete(obj)
        admin.__exit__(None, None, None)


def test_scoped_catalog_and_revocation(accounts):
    admin, uid, a, b, first, second, _ = accounts
    reader = TestClient(app)
    def login():
        assert reader.post("/api/auth/login", headers=H, json={
            "username": "sample_reader", "password": "reader-pass-test"}).status_code == 200
    def allow(ids):
        result = admin.patch(f"/api/admin/users/{uid}", json={"library_ids": ids}, headers=H)
        assert result.status_code == 200, result.text
    login()
    assert reader.get(f"/api/comics/{second}").status_code == 200
    allow([a])
    assert reader.get(f"/api/comics/{second}").status_code == 401
    login()
    assert reader.get(f"/api/comics/{first}").status_code == 200
    assert reader.get(f"/api/comics/{second}").status_code == 404
    assert reader.post(f"/api/comics/{second}/progress", headers=H, json={"page": 1}).status_code == 404
    assert reader.post(f"/api/comics/{first}/progress", headers=H, json={"page": 1}).status_code == 200
    assert reader.get("/api/admin/maintenance").status_code == 403
    assert [r["id"] for r in reader.get("/api/libraries").json()] == [a]
    for path in ("/api/home", "/api/comics", "/api/series", "/api/tags", "/api/arcs", "/api/plans",
                 "/api/audiobooks", "/api/videos", "/api/articles", "/api/podcasts", "/opds", "/opds/recent"):
        response = reader.get(path)
        assert response.status_code == 200, (path, response.text)
        assert "OtherTitle" not in response.text and "OtherShelf" not in response.text
    assert reader.get(f"/opds/libraries/{b}").status_code == 404
    assert admin.get(f"/api/comics/{second}").status_code == 200
    allow([])
    login()
    assert reader.get("/api/libraries").json() == []
    assert reader.get(f"/api/comics/{first}").status_code == 404
    allow(None)
    login()
    assert reader.get(f"/api/comics/{second}").status_code == 200


def test_grant_does_not_follow_reused_id(accounts):
    admin, uid, a, b, *_ = accounts
    assert admin.patch(f"/api/admin/users/{uid}", json={"library_ids": [a]}, headers=H).status_code == 200
    with session_scope() as db:
        db.delete(db.get(Library, a))
        db.flush()
        assert not db.scalar(select(LibraryGrant).where(LibraryGrant.user_id == uid))


def test_preview_is_read_only_and_includes_attached_formats(accounts):
    admin, _, a, b, first, second, extra = accounts
    def files(action, cid):
        r = admin.post("/api/comics/bulk-preview", headers=H, json={"action": action, "comic_ids": [cid, cid]})
        assert r.status_code == 200, r.text
        return {f["id"] for f in r.json()["files"]}
    assert files("trash", first) == files("dump", extra) == {first, extra}
    assert files("edit", first) == {first}
    with session_scope() as db:
        assert not db.get(Comic, first).trashed
        assert db.get(Comic, extra).book_id == first


def test_wait_for_existing_work_and_hold_new_jobs(accounts, monkeypatch):
    admin, *_ = accounts
    url = "/api/admin/maintenance"
    from app import watcher

    batcher = watcher._Batcher(1)
    assert mode.enter("scheduler")
    try:
        assert not admin.put(url, headers=H, json={"enabled": True}).json()["ready"]
        assert not watcher._hand_over(batcher, ["pending"], 10, lambda *_: pytest.fail("enqueued"))
        assert batcher.feed([], 11) == ["pending"]
        assert admin.get("/api/home").status_code == 503
        assert admin.post("/api/admin/backups", headers=H).status_code == 503
        assert admin.get("/api/auth/status").json()["maintenance"]
        assert admin.get("/api/health").status_code == 200
    finally:
        mode.leave("scheduler")
    assert admin.get(url).json()["ready"]
    called = threading.Event()
    monkeypatch.setattr(jobs, "_run", lambda *args, **kwargs: called.set())
    monkeypatch.setattr(jobs, "_stop", threading.Event())
    worker = threading.Thread(target=jobs._run_guarded, args=(999, jobs._fast_queue), daemon=True)
    worker.start()
    assert not called.wait(.1)
    assert not admin.put(url, headers=H, json={"enabled": False}).json()["enabled"]
    worker.join(3)
    assert called.is_set()


def test_restore_trial_and_corruption(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "backup_dir", lambda: tmp_path)
    path = backup.create_backup("trial")
    assert backup.list_backups()[0]["verified"]
    backup.verify_backup(path)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", '{"app":"RealLibrary"}')
        archive.writestr("reallibrary.db", b"invalid")
    assert not backup.list_backups()[0]["verified"]
    with pytest.raises(ValueError):
        backup.verify_backup(path)
    with session_scope() as db:
        db.scalar(select(User.id))
    assert not list(tmp_path.glob("*.part"))


def test_measured_library_bytes(tmp_path):
    path = tmp_path / "fixture"
    path.write_bytes(b"fixture")
    token = iostats.set_source("operations-test")
    try:
        images.quick_hash(path)
        images.full_hash(path)
        iostats.record("archive_open")
        iostats.record("file_write", written=10)
    finally:
        iostats.reset_source(token)
    row = next(r for r in iostats.summary()["rows"] if r["source"] == "operations-test")
    assert (row["read"], row["written"], row["measured"], row["total"]) == (14, 10, 3, 4)


def _no_room_for_sqlite(monkeypatch):
    real = backup.sqlite3.connect

    def connect(path, *a, **k):
        conn = real(path, *a, **k)
        if str(path).endswith("trial.db"):
            conn.execute("PRAGMA max_page_count=3")  # what a full disk gives: SQLITE_FULL
        return conn

    monkeypatch.setattr(backup.sqlite3, "connect", connect)


def _no_room_for_the_file(monkeypatch):
    def extract(self, member, path=None, pwd=None):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(zipfile.ZipFile, "extract", extract)


@pytest.mark.parametrize("full", [_no_room_for_sqlite, _no_room_for_the_file])
def test_a_full_temporary_disk_is_not_a_bad_backup(tmp_path, monkeypatch, full):
    monkeypatch.setattr(backup, "backup_dir", lambda: tmp_path)
    good = backup.create_backup("good")
    with monkeypatch.context() as mp:
        full(mp)
        with pytest.raises(backup.NoRoom, match="Not enough room"):
            backup.verify_backup(good)
        with pytest.raises(backup.NoRoom):
            backup.restore_backup(good)  # never restored unchecked
        new = backup.create_backup("new")  # kept, and shown as not verified
    shown = {b["name"]: b["verified"] for b in backup.list_backups()}
    assert shown == {good.name: True, new.name: False}
    backup.verify_backup(new)
