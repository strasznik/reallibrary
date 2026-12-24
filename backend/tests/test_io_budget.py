"""Disk-access budget: the app must read and write as little as possible (slow-disk rule)."""

import io
import json
from pathlib import Path

import py7zr
import pytest
from PIL import Image

from app.services import archive
from app.watcher import _Batcher
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _jpeg(color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (20, 30), color).save(buf, "JPEG")
    return buf.getvalue()


def test_batcher_releases_one_batch_after_the_quiet_period():
    b = _Batcher(quiet_s=30)
    assert b.feed([("added", "/lib/a.cbz")], now=0) is None
    assert b.feed([("added", "/lib/b.cbz")], now=10) is None  # still copying
    assert b.feed(set(), now=35) is None  # quiet for 25 s only
    assert b.feed(set(), now=41) == ["/lib/a.cbz", "/lib/b.cbz"]  # quiet for 31 s -> one batch
    assert b.feed(set(), now=100) is None  # nothing pending any more
    b.quiet_s = 2  # a restart with new settings keeps what was collected
    assert b.feed([("added", "/lib/c.cbz")], now=100) is None
    assert b.feed(set(), now=102) == ["/lib/c.cbz"]


def test_solid_archive_is_decompressed_once_for_many_pages(tmp_path, monkeypatch):
    path = tmp_path / "solid.cb7"
    with py7zr.SevenZipFile(path, "w") as zf:
        for i in range(6):
            zf.writestr(_jpeg((i * 30, 10, 10)), f"{i:03d}.jpg")
    calls = []
    original = archive.SevenZipContainer.extract_pages

    def counted(self, dest, names, on_progress=None, damaged=None):
        calls.append(list(names))
        return original(self, dest, names, on_progress, damaged)

    monkeypatch.setattr(archive.SevenZipContainer, "extract_pages", counted)
    with archive.open_container(path) as container:
        assert container.solid
        data = container.read_many(["001.jpg", "003.jpg", "005.jpg"])
    assert sorted(data) == ["001.jpg", "003.jpg", "005.jpg"]
    assert all(v.startswith(b"\xff\xd8") for v in data.values())
    assert len(calls) == 1 and calls[0] == ["001.jpg", "003.jpg", "005.jpg"]


def test_random_access_archive_reads_members_directly(tmp_path):
    import zipfile

    path = tmp_path / "plain.cbz"
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(3):
            zf.writestr(f"{i:03d}.jpg", _jpeg((10, i * 40, 10)))
    with archive.open_container(path) as container:
        assert not container.solid
        data = container.read_many(["000.jpg", "002.jpg"])
    assert set(data) == {"000.jpg", "002.jpg"}


def test_scanner_renders_the_sidecar_cover_in_one_pass(tmp_path, monkeypatch):
    """A sidecar that names another cover page must not cost a second archive open."""
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Comic, Library
    from app.services import pages, scanner, sidecar
    from tests.test_trash_and_dump import import_file, make_cbz

    from app.config import get_config

    lib_dir = get_config().library_dir
    with session_scope() as db:
        if db.scalar(select(Library.id).limit(1)) is None:
            db.add(Library(name="Comics", path=str(lib_dir / "Comics"), kind="comic"))
            db.add(Library(name="Dump", path=str(lib_dir / "Dump"), kind="comic", is_dump=True))
    path = make_cbz(lib_dir / "Comics" / "Cover" / "Cover Pass 001.cbz", pages=4)
    with session_scope() as db:
        comic = import_file(db, path)
        comic.cover_page = 2
        db.flush()
        assert sidecar.write(comic, "comic")
        db.delete(comic)  # forget it; the next scan must rebuild everything from the file + sidecar
    opens = []
    original = scanner.open_container

    def counted(p):
        opens.append(p)
        return original(p)

    monkeypatch.setattr(scanner, "open_container", counted)
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.cover_page == 2
        assert pages.cover_path(comic).exists()
        pages.cover_bytes(comic)  # served from the cache, not from the archive
    assert len(opens) == 1



def test_cache_folders_unused_for_30_days_are_removed():
    import os
    import time as _time

    from app.config import get_config
    from app.services.pages import expire_unused

    root = get_config().cache_dir
    old, fresh = root / "extract" / "991-1", root / "thumbs" / "992-1"
    for folder in (old, fresh):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "0.jpg").write_bytes(b"x")
    past = _time.time() - 31 * 86400
    os.utime(old, (past, past))
    assert expire_unused(0) == 0 and old.exists()  # 0 = off
    assert expire_unused(30) >= 1
    assert not old.exists() and fresh.exists()



def test_reader_cache_can_live_on_another_disk(tmp_path, monkeypatch):
    from app.config import get_config
    from app.services import pages

    from app import config as config_mod
    from app.services import reader_cache

    cfg = get_config()
    reader_cache.mark(tmp_path / "ssd")
    monkeypatch.setattr(cfg, "reader_cache_dir", tmp_path / "ssd")
    config_mod._reader_check.update(at=0.0)
    assert pages._cache_root("extract") == tmp_path / "ssd" / "extract"
    assert pages._cache_root("thumbs") == tmp_path / "ssd" / "thumbs"
    assert pages._cache_root("covers") == cfg.cache_dir / "covers"  # covers follow the thumbnails folder
    assert pages._cache_root("previews") == cfg.cache_dir / "previews"


def test_thumbnails_folder_can_live_on_another_disk(tmp_path, monkeypatch):
    from app import config as config_mod
    from app.config import get_config
    from app.services import pages, reader_cache

    cfg = get_config()
    reader_cache.mark(tmp_path / "thumbs-ssd", "thumbs")
    monkeypatch.setattr(cfg, "thumbs_dir", tmp_path / "thumbs-ssd")
    config_mod._thumbs_check.update(at=0.0)
    assert pages._cache_root("covers") == tmp_path / "thumbs-ssd" / "covers"
    assert pages._cache_root("previews") == tmp_path / "thumbs-ssd" / "previews"
    assert pages._cache_root("extract") == cfg.reader_root / "extract"  # the reader cache is its own choice
    assert not cfg.thumbs_fallback


def _run_job(job_id: int) -> None:
    from app import jobs

    jobs._run(job_id)  # what the worker does, synchronously


def test_admin_moves_the_reader_cache_to_another_disk(tmp_path, monkeypatch):
    from app import config as config_mod
    from app.api import admin
    from app.config import get_config
    from app.db import session_scope
    from app.models import Job
    from app.services import reader_cache

    cfg = get_config()
    ssd = tmp_path / "ssd"
    ssd.mkdir()
    monkeypatch.setattr(reader_cache, "_mount_points", lambda: [str(ssd)])
    old_copy = cfg.reader_root / "extract" / "5-1"
    old_copy.mkdir(parents=True, exist_ok=True)
    (old_copy / "0.jpg").write_bytes(b"x")
    cover = cfg.thumbs_root / "covers" / "5_0_1.webp"
    cover.parent.mkdir(parents=True, exist_ok=True)
    cover.write_bytes(b"cover")
    try:
        with session_scope() as db:
            state = admin.reader_cache_state(db, None)
            assert {d["mount"] for d in state["disks"]} >= {str(cfg.data_dir), str(ssd)}
            queued = admin.move_reader_cache(admin.ReaderCacheIn(mount=str(ssd)), db, None)
            # answered at once: the move is a job, nothing switched yet
            assert queued["job_id"] and queued["moving"] and cfg.reader_root == cfg.cache_dir and old_copy.exists()
        _run_job(queued["job_id"])
        with session_scope() as db:
            moved = admin.reader_cache_state(db, None)
            assert moved["path"] == str(ssd / "reallibrary-cache") and moved["source"] == "admin" and not moved["moving"]
            assert db.get(Job, queued["job_id"]).status == "done"
        assert cfg.reader_root == ssd / "reallibrary-cache" and not old_copy.exists()  # old copies dropped
        assert cover.read_bytes() == b"cover"  # covers are not the reader cache's: left alone
        with session_scope() as db:
            back = admin.move_reader_cache(admin.ReaderCacheIn(mount=str(cfg.data_dir)), db, None)
        _run_job(back["job_id"])
        with session_scope() as db:
            assert admin.reader_cache_state(db, None)["source"] == "default" and cfg.reader_root == cfg.cache_dir
    finally:
        config_mod.set_reader_override(None)
        cover.unlink(missing_ok=True)


@pytest.mark.parametrize("killed", [False, True])
def test_a_cut_off_move_of_the_reader_cache_leaves_no_copies(tmp_path, monkeypatch, killed):
    """The new folder counts from the start of the job: the next run saw nothing to move, and the old copies the first
    had not reached (up to the cache's whole size) stayed on the old disk for good."""
    from app import config as config_mod
    from app import jobs, settings_store
    from app.config import get_config
    from app.db import session_scope
    from app.models import Job

    cfg, new = get_config(), tmp_path / "ssd" / "reallibrary-cache"
    new.mkdir(parents=True)
    old = tmp_path / "hdd"
    copies = [old / "extract" / f"{n}-1" for n in (1, 2, 3)]
    for copy in copies:
        copy.mkdir(parents=True)
        (copy / "0.jpg").write_bytes(b"x")
    for root in (old, new):
        (root / config_mod.READER_MARKER).touch()
    config_mod.set_reader_override(str(old))
    remove, removed = archive.rmtree_quiet, []

    class Killed(BaseException):
        pass

    def dropped(path):
        if killed and len(removed) == 1:
            removed.append("killed")
            raise Killed
        remove(path)
        removed.append(path)

    monkeypatch.setattr(archive, "rmtree_quiet", dropped)
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda _ctx: not killed and len(removed) == 1)
    params = {"folder": str(new), "value": str(new)}
    try:
        job_id = jobs.enqueue("move_reader_cache", params, dedupe=False)
        if killed:
            with pytest.raises(Killed):
                jobs.HANDLERS["move_reader_cache"](jobs.JobContext(job_id, "move_reader_cache"), params)
        else:
            jobs._run(job_id)
            removed.append("the app started again")
        assert cfg.reader_root == new and sum(c.exists() for c in copies) == 2
        jobs._run(job_id)
        assert not (old / "extract").exists()
        with session_scope() as db:
            job = db.get(Job, job_id)
            assert job.message == f"Reader cache: {new}; removed {2 if killed else 3} working copies from {old}"
            assert settings_store.get_setting(db, "_reader_cache_left") == []
    finally:
        config_mod.set_reader_override(None)
        with session_scope() as db:
            settings_store.set_setting(db, "reader_cache_path", "")


def test_admin_moves_covers_and_previews_to_another_disk(tmp_path, monkeypatch):
    from app import config as config_mod
    from app import settings_store
    from app.api import admin
    from app.config import get_config
    from app.db import session_scope
    from app.services import reader_cache

    cfg = get_config()
    ssd = tmp_path / "thumbs-ssd"
    ssd.mkdir()
    monkeypatch.setattr(reader_cache, "_mount_points", lambda: [str(ssd)])
    cover = cfg.thumbs_root / "covers" / "7_0_1.webp"
    preview = cfg.thumbs_root / "previews" / "7_4_1.webp"
    for f in (cover, preview):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(f.name.encode())
    extract = cfg.reader_root / "extract" / "7-1"
    extract.mkdir(parents=True, exist_ok=True)
    try:
        with session_scope() as db:
            queued = admin.move_thumbs(admin.ReaderCacheIn(mount=str(ssd)), db, None)
            assert queued["job_id"] and queued["moving"] and cfg.thumbs_root == cfg.cache_dir
            assert cover.exists()  # still served from the old place until the job switches
        _run_job(queued["job_id"])
        new = ssd / "reallibrary-thumbs"
        assert cfg.thumbs_root == new
        assert (new / "covers" / cover.name).read_bytes() == cover.name.encode()
        assert (new / "previews" / preview.name).read_bytes() == preview.name.encode()
        assert not cover.exists() and not preview.exists()  # moved, not copied twice
        assert extract.is_dir()  # the reader cache stays where it is
        with session_scope() as db:
            state = admin.thumbs_state(db, None)
            assert state["source"] == "admin" and not state["moving"] and state["used"] > 0
            assert settings_store.get_setting(db, "thumbs_path") == str(new)
            again = admin.move_thumbs(admin.ReaderCacheIn(mount=str(ssd)), db, None)
        _run_job(again["job_id"])  # a second run is a no-op
        assert (new / "covers" / cover.name).exists() and cfg.thumbs_root == new
        with session_scope() as db:
            back = admin.move_thumbs(admin.ReaderCacheIn(mount=str(cfg.data_dir)), db, None)
        _run_job(back["job_id"])
        assert cfg.thumbs_root == cfg.cache_dir and cover.exists() and not (new / "covers" / cover.name).exists()
    finally:
        config_mod.set_thumbs_override(None)
        cover.unlink(missing_ok=True)
        preview.unlink(missing_ok=True)


def test_thumbs_move_keeps_the_old_folder_when_a_file_cannot_be_copied(tmp_path, monkeypatch):
    """Covers and previews are never dropped: a file that cannot be carried keeps the app on the old folder
    (first pass) or keeps the old folder (final sweep); a retry finishes the move."""
    import os
    import shutil

    from app import config as config_mod
    from app import jobs, settings_store
    from app.api import admin
    from app.config import get_config
    from app.db import session_scope
    from app.models import Job
    from app.services import reader_cache

    cfg = get_config()
    ssd = tmp_path / "thumbs-broken"
    ssd.mkdir()
    new = ssd / "reallibrary-thumbs"
    monkeypatch.setattr(reader_cache, "_mount_points", lambda: [str(ssd)])
    good = cfg.thumbs_root / "covers" / "21_0_1.webp"
    bad = cfg.thumbs_root / "covers" / "22_0_1.webp"
    late = cfg.thumbs_root / "covers" / "23_0_1.webp"
    for f in (good, bad):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(f.name.encode())
    broken = {bad.name}
    real_link, real_copy = os.link, shutil.copy2

    def link(src, dst, *a, **kw):
        if Path(src).name in broken:
            raise OSError("Input/output error")
        return real_link(src, dst, *a, **kw)

    def copy2(src, dst, *a, **kw):
        if Path(src).name in broken:
            raise OSError("Input/output error")
        return real_copy(src, dst, *a, **kw)

    monkeypatch.setattr(os, "link", link)
    monkeypatch.setattr(shutil, "copy2", copy2)

    def job(job_id):
        with session_scope() as db:
            j = db.get(Job, job_id)
            return j.message, json.loads(j.result_json or "{}").get("failed", [])

    try:
        with session_scope() as db:
            queued = admin.move_thumbs(admin.ReaderCacheIn(mount=str(ssd)), db, None)
        _run_job(queued["job_id"])
        message, failed = job(queued["job_id"])
        assert "1 could not be copied" in message and failed and failed[0]["id"] == 22
        assert cfg.thumbs_root == cfg.cache_dir and good.exists() and bad.exists()  # nothing dropped
        with session_scope() as db:
            assert settings_store.get_setting(db, "thumbs_path") == ""

        broken.clear()  # the read error is gone: a retry finishes the move
        real_carry = jobs._carry_thumbs

        def carry_while_a_cover_is_written(ctx, old, folder):
            out = real_carry(ctx, old, folder)
            if not late.exists():  # a cover written meanwhile, which then cannot be read by the sweep
                late.write_bytes(b"late")
                broken.add(late.name)
            return out

        monkeypatch.setattr(jobs, "_carry_thumbs", carry_while_a_cover_is_written)
        retry = jobs.enqueue("move_thumbs", {"folder": str(new), "value": str(new)}, dedupe=False)
        _run_job(retry)
        message, _failed = job(retry)
        assert "the old folder" in message and "was kept" in message
        assert cfg.thumbs_root == new and (new / "covers" / bad.name).exists()
        assert late.exists() and good.exists()  # the old folder is kept, not dropped

        broken.clear()
        monkeypatch.setattr(jobs, "_carry_thumbs", real_carry)
        last = jobs.enqueue("move_thumbs", {"folder": str(new), "value": str(new)}, dedupe=False)
        _run_job(last)
        assert job(last)[0].startswith("Moved ")
        assert (new / "covers" / late.name).read_bytes() == b"late"
        assert not good.exists() and not late.exists()  # everything carried: the old copies are dropped
        with session_scope() as db:
            assert settings_store.get_setting(db, "_thumbs_left_in") == ""
    finally:
        config_mod.set_thumbs_override(None)
        with session_scope() as db:
            settings_store.set_setting(db, "thumbs_path", "")
            settings_store.set_setting(db, "_thumbs_left_in", "")
        for f in (good, bad, late):
            f.unlink(missing_ok=True)


def test_missing_reader_cache_disk_falls_back_to_the_data_folder(tmp_path, monkeypatch):
    from app import config as config_mod
    from app.config import get_config
    from app.services import reader_cache

    cfg = get_config()
    ssd = tmp_path / "ssd-cache"
    reader_cache.mark(ssd)
    config_mod.set_reader_override(ssd)
    try:
        assert cfg.reader_root == ssd and not cfg.reader_fallback
        (ssd / config_mod.READER_MARKER).unlink()  # the disk is gone: an empty folder is left
        config_mod._reader_check.update(at=0.0)
        assert cfg.reader_root == cfg.cache_dir and cfg.reader_fallback
    finally:
        config_mod.set_reader_override(None)


def test_missing_thumbnails_disk_never_rebuilds_covers_from_the_library(tmp_path, libs):  # noqa: F811
    from fastapi import HTTPException

    from app import config as config_mod
    from app import iostats
    from app.api import comics as comics_api
    from app.config import get_config
    from app.db import session_scope
    from app.services import pages, reader_cache
    from tests.test_trash_and_dump import import_file, make_cbz

    cfg = get_config()
    path = make_cbz(libs / "Comics" / "Thumbs" / "Thumbs Gone 001.cbz")
    ssd = tmp_path / "thumbs-gone"
    reader_cache.mark(ssd, "thumbs")
    config_mod.set_thumbs_override(ssd)
    try:
        with session_scope() as db:
            comic = import_file(db, path)
            assert pages.cover_path(comic).parent == ssd / "covers" and pages.cover_path(comic).exists()
            (ssd / config_mod.THUMBS_MARKER).unlink()  # the disk is gone
            config_mod._thumbs_check.update(at=0.0)
            assert cfg.thumbs_fallback
            # the case under test: the fallback root has no cover of this comic. Comic ids are reused after
            # rolled-back rows of other tests, whose cover files may still sit there under the same id.
            for stale in (cfg.cache_dir / "covers").glob(f"{comic.id}_*"):
                stale.unlink()
            before = iostats.summary()["totals"]["archive_open"]
            with pytest.raises(HTTPException) as err:
                comics_api.get_cover(comic.id, db, None)
            assert err.value.status_code == 404
            assert iostats.summary()["totals"]["archive_open"] == before  # no library read
    finally:
        config_mod.set_thumbs_override(None)


def test_download_to_browser_counts_library_reads_but_not_the_bundle(libs):  # noqa: F811
    from app import iostats
    from app.api import comics as comics_api
    from app.db import session_scope
    from app.services import offline
    from tests.test_trash_and_dump import import_file, make_cbz

    path = make_cbz(libs / "Comics" / "Offline" / "Offline Count 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        before = iostats.summary()["totals"]
        assert offline.info(comic)["source"] == "original"
        after = iostats.summary()["totals"]
        assert after["archive_open"] == before["archive_open"] + 1  # one touch for kind, directory and size
        comics_api.offline_file(comic.id, "original", db, None)
        assert iostats.summary()["totals"]["file_read"] == after["file_read"] + 1
        bundle = offline.bundle_path(comic)
        bundle.parent.mkdir(parents=True, exist_ok=True)
        bundle.write_bytes(b"PK")
        try:
            comics_api.offline_file(comic.id, "bundle", db, None)  # the reader cache does not count
            assert iostats.summary()["totals"]["file_read"] == after["file_read"] + 1
        finally:
            bundle.unlink()


def test_reader_cache_chosen_in_admin_gets_a_free_space_check(tmp_path, libs):  # noqa: F811
    from app import config as config_mod
    from app.db import session_scope
    from app.services import health, reader_cache

    ssd = tmp_path / "ssd-space"
    reader_cache.mark(ssd)
    config_mod.set_reader_override(ssd)
    try:
        with session_scope() as db:
            checks = {c["key"]: c for c in health.run_checks(db)}
        assert checks["reader_space"]["detail"] == str(ssd)  # not only RC_READER_CACHE_DIR
    finally:
        config_mod.set_reader_override(None)


def test_extract_trim_spares_a_copy_a_page_bundle_is_built_from(tmp_path, monkeypatch):
    """Another comic's extraction trims the cache, but never the folder an offline bundle is being written in."""
    import os

    from app import settings_store
    from app.services import pages

    root = tmp_path / "extract"
    building, old, keep = root / "1-100", root / "2-100", root / "3-100"
    for i, folder in enumerate((building, old, keep)):
        folder.mkdir(parents=True)
        (folder / "0001.jpg").write_bytes(b"x" * 1000)
        os.utime(folder, (1000 + i, 1000 + i))  # the bundle's folder is even the oldest
    (building / pages.BUNDLE_IN_PROGRESS).write_bytes(b"PK")
    monkeypatch.setattr(settings_store, "read", lambda key: 0.0001)  # a limit of 0 bytes
    pages._trim_extract_cache(root, keep=keep)
    assert building.is_dir() and keep.is_dir() and not old.exists()
