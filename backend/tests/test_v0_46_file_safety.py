"""0.46 (lane B), file safety items of the 0.45 audits: (a) atomic writes, (b) fsync of the ComicInfo.xml
rewrite, (d) files in the trash folder without an item, (e) the Duplicates keep-one check, (f) the replace upload's
working file, (g) FILE audit lines."""

import os
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import TrashItem
from app.services import atomic, backup, comicinfo_writer, pages, trash
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

DAY_AGO = time.time() - 2 * 86400
H = {"X-Requested-With": "RealLibrary"}


@contextmanager
def _client(username: str, *, admin: bool):
    """A signed-in TestClient of a user of this file (made once)."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models import User
    from app.security import hash_password

    password = f"{username}-pass-1"
    with session_scope() as db:
        if db.scalar(select(User).where(User.username == username)) is None:
            db.add(User(username=username, password_hash=hash_password(password), is_admin=admin))
    with TestClient(app) as client:
        client.headers.update(H)
        assert client.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200
        yield client


# --- a) atomic writes of covers, previews, cache pages and backups --------------------------------------------------

def test_atomic_write_leaves_the_old_file_or_the_new_one_never_a_part(tmp_path, monkeypatch):
    target = tmp_path / "1_0_5.webp"
    target.write_bytes(b"old cover")
    atomic.write_bytes(target, b"new cover")
    assert target.read_bytes() == b"new cover" and [p.name for p in tmp_path.iterdir()] == ["1_0_5.webp"]

    def boom(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(atomic.os, "replace", boom)
    with pytest.raises(OSError):
        atomic.write_bytes(target, b"half")
    assert target.read_bytes() == b"new cover" and [p.name for p in tmp_path.iterdir()] == ["1_0_5.webp"]


def test_covers_previews_and_cache_pages_go_through_the_atomic_write():
    """The four writers (pages.read_page's PDF render, page_thumbnail, store_cover and
    previews.build) call atomic.write_bytes, never Path.write_bytes."""
    import inspect

    from app.services import previews

    for fn in (pages.read_page, pages.page_thumbnail, pages.store_cover, previews.build):
        src = inspect.getsource(fn)
        assert "atomic.write_bytes(" in src and ".write_bytes(" not in src.replace("atomic.write_bytes(", ""), fn


def test_cache_cleanup_keeps_a_temp_in_flight_and_drops_a_stale_one(tmp_path, monkeypatch):
    from app.services import maintenance

    covers = tmp_path / "thumbs" / "covers"
    covers.mkdir(parents=True)
    fresh = covers / f"{atomic.TEMP_PREFIX}0123456789ab-5_0_7.webp"
    stale = covers / f"{atomic.TEMP_PREFIX}ba9876543210-6_0_7.webp"
    fresh.write_bytes(b"x")
    stale.write_bytes(b"x")
    os.utime(stale, (DAY_AGO, DAY_AGO))
    cfg = maintenance.get_config()
    monkeypatch.setattr(type(cfg), "thumbs_root", property(lambda self: tmp_path / "thumbs"))
    monkeypatch.setattr(type(cfg), "reader_root", property(lambda self: tmp_path / "reader"))
    maintenance._cache_cleanup({}, set())
    assert fresh.exists() and not stale.exists()


def test_backup_is_written_as_part_and_renamed(monkeypatch):
    seen = []
    real_replace = os.replace

    def spy(src, dst):
        seen.append((Path(src).name, Path(dst).name))
        return real_replace(src, dst)

    monkeypatch.setattr(backup.os, "replace", spy)
    path = backup.create_backup("atomic-test")
    try:
        assert path.exists() and not path.with_name(path.name + ".part").exists()
        assert seen == [(path.name + ".part", path.name)]
        backup.validate(path)
    finally:
        path.unlink(missing_ok=True)


def test_a_failed_backup_leaves_no_zip_and_no_part(monkeypatch):
    before = set(backup.backup_dir().iterdir())

    def boom(*a, **kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup.zipfile.ZipFile, "writestr", boom)
    with pytest.raises(OSError):
        backup.create_backup("fails")
    assert set(backup.backup_dir().iterdir()) == before


def test_prune_ignores_parts_and_removes_stale_ones():
    folder = backup.backup_dir()
    fresh = folder / "reallibrary-backup-20990101-000000.zip.part"
    stale = folder / "reallibrary-backup-20000101-000000.zip.part"
    other = folder / "notes.part"  # not a backup's
    for p in (fresh, stale, other):
        p.write_bytes(b"half")
    os.utime(stale, (DAY_AGO, DAY_AGO))
    os.utime(other, (DAY_AGO, DAY_AGO))
    try:
        assert all(not b["name"].endswith(".part") for b in backup.list_backups())
        backup.prune(1000)
        assert fresh.exists() and not stale.exists() and other.exists()
    finally:
        for p in (fresh, stale, other):
            p.unlink(missing_ok=True)


# --- b) fsync before the ComicInfo.xml rewrite takes the name, and of the folder after -------------------------------

def test_comicinfo_rewrite_is_on_disk_before_and_after_the_rename(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Durable" / "Durable 001.cbz")
    order = []
    real_replace = os.replace
    monkeypatch.setattr(comicinfo_writer.atomic, "fsync_file", lambda p: order.append(("fsync", Path(p).name)))
    monkeypatch.setattr(comicinfo_writer.atomic, "fsync_dir", lambda p: order.append(("fsync_dir", Path(p))))

    def spy(src, dst):
        order.append(("replace", Path(src).name))
        return real_replace(src, dst)

    monkeypatch.setattr(comicinfo_writer.os, "replace", spy)
    with session_scope() as db:
        comic = import_file(db, path)
        comic.summary = "Durable."
        assert comicinfo_writer.write_into_cbz(comic) == "written"
    tmp = f".{path.name}.rc-tmp"
    order = [o for o in order if o[0] != "replace" or o[1].endswith(".rc-tmp")]  # the cover's and sidecar's own
    assert order == [("fsync", tmp), ("replace", tmp), ("fsync_dir", path.parent)]
    with zipfile.ZipFile(path) as zf:
        assert b"Durable." in zf.read("ComicInfo.xml")


# --- d) files in the trash folder without a trash item -----------------------------------------------------------------

def test_untracked_trash_files_are_listed_and_never_touched(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Tracked" / "Tracked 001.cbz")
    with session_scope() as db:
        item = trash.move_to_trash(db, import_file(db, path), commit=True)
        tracked = Path(item.trash_path)
        root = settings_store.trash_dir(db)
    (tracked.parent / (tracked.name + ".comicvine.json")).write_text("{}")  # its sidecar: belongs to it
    by_hand = root / "Comics" / "Tracked" / "Put here by hand.cbz"
    by_hand.write_bytes(b"user's")
    (root / "Thumbs.db").write_bytes(b"junk")
    (root / ".rc-move-0123456789ab.cbz").write_bytes(b"temp")  # the disk cleanup's
    with session_scope() as db:
        found = trash.untracked_files(db)
    paths = [i["path"] for i in found["items"]]
    assert str(by_hand.relative_to(root)) in paths
    mine = str(tracked.relative_to(root))
    assert mine not in paths and mine + ".comicvine.json" not in paths
    assert not any(p.endswith("Thumbs.db") or ".rc-move-" in p for p in paths)
    assert found["count"] == len(paths) and found["root"] == str(root)
    assert by_hand.exists() and tracked.exists()
    with session_scope() as db:
        assert db.scalar(select(TrashItem).where(TrashItem.trash_path == str(by_hand))) is None
    by_hand.unlink()


def test_untracked_trash_files_endpoint_is_admin_only():
    with _client("low46-reader", admin=False) as reader, _client("low46-admin", admin=True) as admin:
        assert reader.get("/api/admin/trash/untracked").status_code == 403
        assert admin.get("/api/admin/trash/untracked").json()["count"] >= 0


# --- e) Duplicates: the copy that stays is re-read before the last other copy goes ---------------------------------

def test_keep_one_check_reads_the_kept_copy_again(libs):  # noqa: F811
    """Two deletes at once (each sure the other copy stays) must never trash both: the second one re-reads the copy
    it keeps from the database, under the guard, and refuses."""
    from app.models import Comic, DuplicateGroup, DuplicateMember
    from app.services import duplicates

    a = make_cbz(libs / "Comics" / "Keepone" / "Keepone 001.cbz")
    b = make_cbz(libs / "Comics" / "Keepone" / "Keepone 001 (b).cbz")
    with session_scope() as db:
        ca, cb = import_file(db, a), import_file(db, b)
        g = DuplicateGroup(reason="identical", signature=f"identical:{ca.id},{cb.id}")
        g.members = [DuplicateMember(comic_id=ca.id), DuplicateMember(comic_id=cb.id)]
        db.add(g)
        db.commit()
        gid, ida, idb = g.id, ca.id, cb.id
    with session_scope() as first:
        group = first.get(DuplicateGroup, gid)
        assert all(not m.comic.trashed for m in group.members)  # loaded now: B looks alive in this session
        with session_scope() as other:  # meanwhile another delete takes B
            trash.move_to_trash(other, other.get(Comic, idb), reason="duplicate", commit=True)
        out = duplicates.trash_selected(first, [{"group_id": gid, "comic_ids": [ida]}])
    assert out["trashed"] == 0 and out["skipped"][0]["reason"] == "Keep at least one copy"
    with session_scope() as db:
        assert not db.get(Comic, ida).trashed and a.exists()


# --- f) a replace upload's working file is per request ---------------------------------------------------------------

def test_replace_upload_names_its_working_file_per_request(libs, monkeypatch):  # noqa: F811
    from app.services import disk_cleanup, upload_guard

    path = make_cbz(libs / "Comics" / "Replaced" / "Replaced 001.cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
    parts = []

    async def fake_stream(request, part, guard):  # the upload is refused after its name was chosen
        parts.append(Path(part))
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(upload_guard, "stream_to_file", fake_stream)
    with _client("low46-admin", admin=True) as admin:
        for _ in range(2):
            r = admin.put(f"/api/comics/{comic_id}/replace?name=new.cbz", content=b"x" * 10)
            assert r.status_code == 400 and r.json()["detail"] == "Cannot replace the file: No space left on device"
    assert len(parts) == 2 and parts[0] != parts[1]
    for part in parts:
        assert part.name.startswith(f".rc-replace-{comic_id}-") and part.name.endswith(".cbz.part")
        assert disk_cleanup.is_app_temp(part.name) and not part.exists()


def test_a_replace_upload_never_runs_beside_a_job_moving_files(libs, monkeypatch):  # noqa: F811
    import threading

    from app import locks
    from app.api import comics as comics_api
    from app.models import Comic
    from app.services import replace, upload_guard

    path = make_cbz(libs / "Comics" / "Replaced" / "Replaced 002.cbz")
    new = make_cbz(libs.parent / "elsewhere" / "better.cbz", pages=5).read_bytes()
    with session_scope() as db:
        comic_id = import_file(db, path).id
    old, uploads, held, free = path.read_bytes(), [], [], threading.Event()
    stream, swap = upload_guard.stream_to_file, replace.replace_file

    def hold() -> threading.Thread:
        """A job that moves files, until ``free``."""
        busy = threading.Event()

        def job():
            with locks.FILES_LOCK:
                busy.set()
                free.wait(30)

        thread = threading.Thread(target=job)
        thread.start()
        assert busy.wait(5)
        return thread

    async def streamed(request, part, guard):
        uploads.append(part)
        size = await stream(request, part, guard)
        if len(uploads) == 1:
            jobs_now.append(hold())  # a job starts while the file is uploaded
        return size

    def swapped(*args, **kw):
        held.append(locks.FILES_LOCK._is_owned())  # noqa: SLF001
        return swap(*args, **kw)

    monkeypatch.setattr(upload_guard, "stream_to_file", streamed)
    monkeypatch.setattr(replace, "replace_file", swapped)
    monkeypatch.setattr(comics_api, "REPLACE_WAIT", 0.1, raising=False)
    url = f"/api/comics/{comic_id}/replace?name=new.cbz"
    with _client("low46-admin", admin=True) as admin:
        jobs_now = [hold()]
        try:
            r = admin.put(url, content=new)
            assert (r.status_code, r.json()["detail"], uploads) == (409, locks.FILES_MOVING, [])  # before the upload
            free.set()
            jobs_now.pop().join()
            free.clear()
            r = admin.put(url, content=new)
            assert (r.status_code, r.json()["detail"], held) == (409, locks.FILES_MOVING, [])
            assert path.read_bytes() == old and not uploads[0].exists()
        finally:
            free.set()
            for thread in jobs_now:
                thread.join()
        assert admin.put(url, content=new).status_code == 200 and held == [True]
    with session_scope() as db:
        assert db.get(Comic, comic_id).page_count == 5


# --- g) FILE audit lines for tidy-up, publisher merge and ComicInfo.xml rewrites --------------------------------------

def _file_lines(caplog, action: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "app.audit" and r.getMessage().startswith(f"FILE {action} ")]


def test_tidy_up_publisher_merge_and_comicinfo_write_leave_file_lines(libs, caplog):  # noqa: F811
    import logging

    from app.models import Comic
    from app.services import publishers, reorganize
    from app.services.library import assign_series, save_sidecar

    caplog.set_level(logging.INFO, logger="app.audit")
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Unknown Publisher" / "Audit Saga" / "Audit Saga 001.cbz"))
        c.publisher_name = "Audit Comics"
        assign_series(db, c, c.library)
        db.flush()
        save_sidecar(db, c)
        db.commit()
        cid, old = c.id, Path(c.path)
        reorganize.apply(db)
        tidy = db.get(Comic, cid).path
    lines = _file_lines(caplog, "tidy up")
    assert any(f"comic={cid} " in m and f'from="{old}"' in m and f'to="{tidy}"' in m for m in lines), lines

    with session_scope() as db:
        publishers.merge(db, "Audit Press", ["Audit Comics"])
        merged = db.get(Comic, cid).path
    assert merged != tidy and "Audit Press" in merged
    lines = _file_lines(caplog, "publisher merge")
    assert any(f"comic={cid} " in m and f'from="{tidy}"' in m and f'to="{merged}"' in m for m in lines), lines

    with session_scope() as db:
        comic = db.get(Comic, cid)
        comic.summary = "Audited."
        assert comicinfo_writer.write_into_cbz(comic) == "written"
    lines = _file_lines(caplog, "comicinfo write")
    assert any(f"comic={cid} " in m and f'to="{merged}"' in m for m in lines), lines
