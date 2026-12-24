"""Regression tests of 0.04 (trash slots, moves, watcher order, metadata job locks, uploads, sessions, logs, ...).
One test per problem, named after what the user would notice."""

import asyncio
import io
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app import jobs, settings_store
from app.config import get_config
from app.db import session_scope
from app.models import ApiKey, Comic, CvCache, Job, Library, ReadProgress, Series, TrashItem, User
from app.services import comicvine, organizer, replace, scanner, sidecar, trash
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


class Ctx:
    job_id = 0

    def __init__(self):
        self.failed: list = []

    def update(self, **_kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))


def _write_lock_free() -> bool:
    """Can another connection write right now? (what the web UI and ComicVine's cache writes need)"""
    con = sqlite3.connect(get_config().db_path, timeout=0.2)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.rollback()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        con.close()


def _library(db, name: str, kind: str = "comic") -> Library:
    lib = db.scalar(select(Library).where(Library.name == name))
    if lib is None:
        lib = Library(name=name, path=str(get_config().library_dir / name), kind=kind)
        db.add(lib)
        db.flush()
    Path(lib.path).mkdir(parents=True, exist_ok=True)
    return lib


@pytest.fixture
def extra_libraries():
    """Libraries a test adds are removed afterwards (with their comics): the database is shared, and other test
    files look libraries up by kind or order."""
    names: list[str] = []
    yield names
    with session_scope() as db:
        for lib in db.scalars(select(Library).where(Library.name.in_(names))):
            for comic in db.scalars(select(Comic).where(Comic.library_id == lib.id)):
                db.delete(comic)
            db.flush()
            db.delete(lib)
            shutil.rmtree(lib.path, ignore_errors=True)


# --- trash -------------------------------------------------------------------------------------------------

def test_trashing_a_comic_whose_file_is_gone_never_deletes_another_file_later(libs):  # noqa: F811
    path = libs / "Comics" / "Phantom" / "Phantom 001.cbz"
    make_cbz(path)
    with session_scope() as db:
        a = import_file(db, path)
        path.unlink()  # deleted outside the app, before the watcher noticed
        first = trash.move_to_trash(db, a)
        assert not trash.has_file(first)
        first_id, first_slot = first.id, first.trash_path
    make_cbz(path)  # a new file with the same name arrives and is trashed too
    with session_scope() as db:
        b = import_file(db, path)
        assert b.id != a.id
        second = trash.move_to_trash(db, b)
        assert second.trash_path != first_slot  # the slot of the first item is taken, even with no file there
        b_file = Path(second.trash_path)
        assert b_file.is_file() and db.get(Comic, b.id).path == str(b_file)
    with session_scope() as db:
        with pytest.raises(FileNotFoundError):
            trash.restore_item(db, db.get(TrashItem, first_id))
    with session_scope() as db:
        trash.delete_item(db, db.get(TrashItem, first_id))  # "Delete now" on the first item
    assert b_file.is_file()  # the second comic's file is untouched


def test_a_phantom_item_from_before_the_fix_never_deletes_the_file_that_reused_its_slot(libs, monkeypatch):  # noqa: F811
    path = libs / "Comics" / "Legacy" / "Legacy 001.cbz"
    make_cbz(path)
    with session_scope() as db:
        a = import_file(db, path)
        path.unlink()
        first = trash.move_to_trash(db, a)
        snapshot = json.loads(first.snapshot_json)
        snapshot.pop("file_missing")  # recorded by an older version: no flag
        first.snapshot_json = json.dumps(snapshot)
        first.comic_id = None  # its comic row is gone (the item keeps the row's snapshot): the slot looks free
        db.delete(a)
        first_id, slot = first.id, first.trash_path
    make_cbz(path)
    # the older version checked only the disk for a free trash slot
    real_move = trash.safe_move.move_file
    monkeypatch.setattr(trash.safe_move, "move_file", lambda src, dest, db=None, unique=True:
                        real_move(src, dest, unique=unique))
    with session_scope() as db:
        second = trash.move_to_trash(db, import_file(db, path))
        assert second.trash_path == slot and Path(slot).is_file()
        second_id = second.id
    monkeypatch.undo()
    with session_scope() as db:
        with pytest.raises(FileNotFoundError):
            trash.restore_item(db, db.get(TrashItem, first_id))  # would hand the second comic's file to the first
    with session_scope() as db:
        assert trash.delete_item(db, db.get(TrashItem, first_id)) == 0
    assert Path(slot).is_file()  # the second comic's file is untouched
    with session_scope() as db:
        assert trash.delete_item(db, db.get(TrashItem, second_id)) > 0  # its own item still deletes it
    assert not Path(slot).exists()


def test_trashing_an_already_trashed_comic_returns_its_item(libs):  # noqa: F811
    path = make_cbz(libs / "Dump" / "Double Tap 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        first = trash.move_to_trash(db, comic, reason="dump")
        trashed_at = Path(first.trash_path)
        again = trash.move_to_trash(db, comic, reason="dump")  # double tap
        assert again.id == first.id and trashed_at.is_file()
        assert len(list(db.scalars(select(TrashItem).where(TrashItem.comic_id == comic.id)))) == 1


def test_empty_trash_never_touches_files_put_there_by_hand(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Tracked" / "Tracked 001.cbz")
    with session_scope() as db:
        trash_root = settings_store.trash_dir(db)
        item = trash.move_to_trash(db, import_file(db, path))
        tracked = Path(item.trash_path)
    untracked = trash_root / "Comics" / "Tracked" / "my own file.cbz"
    make_cbz(untracked)
    by_hand = make_cbz(trash_root / "Handmade" / "kept.cbz")
    with session_scope() as db:
        trash.empty(db)
    assert not tracked.exists()
    assert untracked.is_file() and by_hand.is_file()  # and their folders stay


# --- moves into the library ----------------------------------------------------------------------------------

def test_accepting_onto_the_path_of_a_missing_comic_keeps_both(libs):  # noqa: F811
    with session_scope() as db:
        old_path = make_cbz(libs / "Comics" / "Image" / "Onto" / "Onto 001.cbz")
        old = import_file(db, old_path)
        dump_file = make_cbz(libs / "Dump" / "Onto 001.cbz")
        new = import_file(db, dump_file)
        item = organizer.propose(db, new)
        organizer.update_item(db, item, {"publisher": "Image", "series": "Onto", "library_id": old.library_id})
        assert Path(item.dest_path) == old_path
        old_path.unlink()  # the bad copy deleted in the file manager; a scan marks the row missing, it keeps its path
        old.missing = True
        db.commit()
        organizer.apply_item(db, item)
        db.commit()
        assert Path(new.path) != old_path and Path(new.path).is_file() and not dump_file.exists()
        assert Path(new.path).name == "Onto 001 (2).cbz"
        assert db.get(Comic, old.id).path == str(old_path) and db.get(Comic, old.id).missing


def _make_tar(path: Path) -> Path:
    """0.51: a comic archive a Books library never holds (a CBZ/CBR/CB7/CBT can be a book since 0.51; a plain TAR
    cannot)."""
    import io
    import tarfile

    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w") as tf:
        for i in range(3):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (i * 40, 20, 20)).save(buf, "JPEG", comment=str(path).encode())
            info = tarfile.TarInfo(f"{i:03d}.jpg")
            info.size = len(buf.getvalue())
            tf.addfile(info, io.BytesIO(buf.getvalue()))
    return path


def test_a_comic_cannot_be_moved_into_a_library_that_cannot_hold_it(libs, extra_libraries):  # noqa: F811
    extra_libraries.append("Audit Books")
    path = _make_tar(libs / "Comics" / "Kinds" / "Kinds 001.tar")
    with session_scope() as db:
        books = _library(db, "Audit Books", "book")
        comic = import_file(db, path)
        with pytest.raises(ValueError, match="cannot hold this file type"):
            organizer.move_to_library(db, comic, books)
        assert path.is_file() and comic.path == str(path)


def test_the_edit_dialog_is_offered_only_libraries_that_can_hold_the_file(libs, extra_libraries):  # noqa: F811
    from app.api.comics import move_targets

    extra_libraries.append("Audit Books")
    path = _make_tar(libs / "Comics" / "Offered" / "Offered 001.tar")
    with session_scope() as db:
        books = _library(db, "Audit Books", "book")
        comic = import_file(db, path)
        targets = move_targets(db, comic)
        # the other kinds hold no comic file either (magazines come only from the Dump)
        others = ("book", "audiobook", "video", "magazine", "podcast", "article", "watch_later")
        comic_libs = {lib.id for lib in db.scalars(select(Library).where(Library.kind.not_in(others),
                                                                         Library.is_dump.is_(False)))}
        dump_ids = {lib.id for lib in db.scalars(select(Library).where(Library.is_dump.is_(True)))}
        assert comic.library_id in targets and comic_libs <= set(targets)
        assert books.id not in targets and not dump_ids & set(targets)


def test_dump_apply_refuses_a_library_of_another_kind(libs, extra_libraries):  # noqa: F811
    extra_libraries.append("Audit Books")
    path = _make_tar(libs / "Dump" / "Wrong Kind 001.tar")
    with session_scope() as db:
        books = _library(db, "Audit Books", "book")
        comic = import_file(db, path)
        item = organizer.propose(db, comic)
        item.library_id = books.id
        with pytest.raises(ValueError, match="cannot hold this file type"):
            organizer.apply_item(db, item)
        assert path.is_file()
        db.rollback()


def test_a_series_name_with_a_leading_dot_is_not_a_hidden_folder():
    assert organizer._safe_component(".hack//Legend of the Twilight") == "hack--Legend of the Twilight"
    assert organizer._safe_component("...") == "_"


def test_unique_names_keep_double_extensions(tmp_path):
    (tmp_path / "Title.fb2.zip").write_bytes(b"x")
    assert organizer._unique_path(tmp_path / "Title.fb2.zip").name == "Title (2).fb2.zip"
    (tmp_path / "Saga 001.cbz").write_bytes(b"x")
    assert organizer._unique_path(tmp_path / "Saga 001.cbz").name == "Saga 001 (2).cbz"


def test_restoring_the_original_name_keeps_one_double_extension(libs, extra_libraries):  # noqa: F811
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import bookfiles

    extra_libraries.append("Audit Books")
    with session_scope() as db:
        books_lib = _library(db, "Audit Books", "book")
        renamed = Path(books_lib.path) / "Author" / "Renamed Title.fb2.zip"
        renamed.parent.mkdir(parents=True, exist_ok=True)
        fb2 = bookfiles.make_fb2(renamed.parent / "inner.tmp", "Packed", [("P.", "Acker")])
        with zipfile.ZipFile(renamed, "w") as zf:
            zf.write(fb2, "Packed.fb2")
        fb2.unlink()
        comic = import_file(db, renamed)
        assert comic.file_ext == ".fb2.zip"
        comic.original_name = "Original Title.fb2.zip"
        restored = organizer.restore_original_name(db, comic)
        assert restored.name == "Original Title.fb2.zip" and restored.is_file() and not renamed.exists()
        assert comic.file_name == "Original Title.fb2.zip"


# --- replace ------------------------------------------------------------------------------------------------

def test_a_failed_replace_keeps_the_new_dump_file_and_its_sidecar(libs, monkeypatch):  # noqa: F811
    old = make_cbz(libs / "Comics" / "Marvel" / "Better" / "Better 001.cbz")
    new = make_cbz(libs / "Dump" / "Better 001 (better scan).cbz")
    sidecar.sidecar_path(new).write_text("{}")
    with session_scope() as db:
        target = import_file(db, old)
        source = import_file(db, new)

        def refuse(*_a, **_kw):
            raise PermissionError("trash not writable")

        monkeypatch.setattr(replace, "_trash_old_file", refuse)
        with pytest.raises(PermissionError):
            replace.replace_from_dump(db, source, target)
        db.rollback()
    assert new.is_file() and sidecar.sidecar_path(new).is_file()  # the user's file is back, nothing deleted
    assert old.is_file()


# --- HTTPS ports ----------------------------------------------------------------------------------------------

def test_https_listens_on_the_container_port_whatever_the_host_port_is(monkeypatch):
    import importlib

    from app import env_values, healthcheck, serve

    assert env_values.listen_ports({"RC_HTTPS_PORT": "9443", "RC_HTTP_PORT": "9080"}) == (8080, 8443)
    assert env_values.listen_ports({"RC_HTTPS_LISTEN_PORT": "9443"}) == (8080, 9443)
    monkeypatch.setenv("RC_HTTPS_PORT", "9443")  # the deployment .env: the host port, passed in through env_file
    try:
        assert importlib.reload(healthcheck).HTTPS_PORT == 8443
        reloaded = importlib.reload(serve)
        assert reloaded.HTTPS_PORT == 8443 and reloaded.PUBLIC_HTTPS_PORT == 9443
        assert "8443" in reloaded._uvicorn_cmd(True)
    finally:
        monkeypatch.delenv("RC_HTTPS_PORT")
        importlib.reload(healthcheck)
        importlib.reload(serve)


# --- watcher / scanner ----------------------------------------------------------------------------------------

def test_a_rename_that_sorts_first_keeps_the_comic(libs):  # noqa: F811
    old = make_cbz(libs / "Comics" / "Order" / "Order 002.cbz")
    with session_scope() as db:
        comic = import_file(db, old)
        comic_id = comic.id
        db.commit()
    new = old.with_name("Order #002.cbz")
    old.rename(new)
    with session_scope() as db:
        libraries = list(db.scalars(select(Library)))
        stats = scanner.scan_paths(db, libraries, sorted([new, old]))  # "#" sorts before "0": the new name first
        assert stats["processed"] == 1  # the old path is marked missing first, then the new one re-attaches to it
        assert db.get(Comic, comic_id).path == str(new) and not db.get(Comic, comic_id).missing
        assert db.scalar(select(Comic.id).where(Comic.path == str(new))) == comic_id  # no second row


def test_deleting_a_folder_with_an_underscore_hides_only_its_comics(libs):  # noqa: F811
    keep = make_cbz(libs / "Comics" / "Web-Head" / "Web-Head 001.cbz")
    gone = make_cbz(libs / "Comics" / "Web_Head" / "junk 001.cbz")
    upper = make_cbz(libs / "Comics" / "Caseman" / "Caseman 001.cbz")
    with session_scope() as db:
        ids = [import_file(db, p).id for p in (keep, gone, upper)]
        db.commit()
    shutil.rmtree(gone.parent)  # the folder, with the file's sidecar
    with session_scope() as db:
        libraries = list(db.scalars(select(Library)))
        stats = scanner.scan_paths(db, libraries, [gone.parent, libs / "Comics" / "caseman"])
        assert stats["missing"] == 1
        assert [db.get(Comic, i).missing for i in ids] == [False, True, False]


def test_a_number_only_file_takes_its_series_from_the_folder(libs):  # noqa: F811
    with session_scope() as db:
        batman = import_file(db, make_cbz(libs / "Comics" / "Marvel" / "Hintman (2016)" / "001.cbz"))
        assert batman.series_name == "Hintman" and batman.number == "1" and batman.year == 2016
        berserk = import_file(db, make_cbz(libs / "Comics" / "Dark Horse" / "Hintserk" / "Vol. 01.cbz"))
        assert berserk.series_name == "Hintserk" and berserk.number == "1"


def test_a_partial_copy_does_not_freeze_the_format_as_unknown(libs):  # noqa: F811
    path = libs / "Dump" / "Absolute Frozen Omnibus (2026).cbz"
    path.write_bytes(b"PK\x03\x04 broken, still being copied")
    old = time.time() - 3600
    os.utime(path, (old, old))
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error and comic.format == "unknown"
        assert json.loads(sidecar.sidecar_path(path).read_text()).get("format") == "unknown"
        make_cbz(path, pages=5)  # the copy finished
        comic = import_file(db, path)
        assert comic.error is None and comic.format == "omnibus"


def test_reading_one_rar_member_stops_at_the_first_match(monkeypatch, tmp_path):
    from app.services import archive

    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=b"data", stderr=b"")

    monkeypatch.setattr(archive, "BSDTAR", "/usr/bin/bsdtar")
    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    container = archive.RarContainer.__new__(archive.RarContainer)
    container.path = tmp_path / "x.cbr"
    assert container.read("ComicInfo.xml") == b"data"
    assert "-q" in calls[0]
    container._extract_with_bsdtar(tmp_path / "out", ["ComicInfo.xml", "001.jpg"])
    assert "-q" in calls[1]  # several members: stop once each is found, not at the end of the archive


def _solid_cbz(path: Path, *, front_cover: int | None = None) -> Path:
    make_cbz(path, pages=4)
    with zipfile.ZipFile(path, "a") as zf:
        pages = f'<Pages><Page Image="{front_cover}" Type="FrontCover"/></Pages>' if front_cover is not None else ""
        zf.writestr("ComicInfo.xml", f"<ComicInfo><Series>One Pass</Series>{pages}</ComicInfo>")
    return path


def test_a_new_rar_gives_its_comicinfo_and_cover_in_one_pass(libs, monkeypatch):  # noqa: F811
    from app.services import archive

    passes: list[list[str]] = []

    class SolidZip(archive.ZipContainer):  # stands in for a RAR: every read decompresses from the start
        solid = True

        def read(self, name):
            passes.append([name])
            return super().read(name)

        def read_many(self, names, damaged=None):
            passes.append(list(names))
            return {n: archive.ZipContainer.read(self, n) for n in names}

    monkeypatch.setattr(scanner, "open_container", SolidZip)
    with session_scope() as db:
        comic = import_file(db, _solid_cbz(libs / "Comics" / "OnePass" / "One Pass 001.cbz"))
        assert comic.error is None and comic.series_name == "One Pass" and comic.cover_page == 0
        # one pass (0.39: page 0 and the page after the cover guess come along in it)
        assert len(passes) == 1 and {"ComicInfo.xml", "000.jpg"} <= set(passes[0])
        passes.clear()
        other = import_file(db, _solid_cbz(libs / "Comics" / "OnePass" / "One Pass 002.cbz", front_cover=2))
        assert other.error is None and other.cover_page == 2
        assert len(passes) == 2 and passes[1] == ["002.jpg"]  # only another front cover costs a second pass


# --- metadata job ---------------------------------------------------------------------------------------------

def _pending(db, *paths) -> list[int]:
    ids = []
    for p in paths:
        comic = import_file(db, p)
        comic.meta_status = "pending"
        ids.append(comic.id)
    return ids


def test_a_comicvine_error_on_one_comic_does_not_lock_the_database(libs, monkeypatch):  # noqa: F811
    folder = libs / "Comics" / "ErrLock"
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        ids = _pending(db, make_cbz(folder / "ErrLock 001.cbz"), make_cbz(folder / "ErrLock 002.cbz"))
    probes = []

    def auto_match(cv, **kw):
        if not probes:
            probes.append(None)
            raise comicvine.ComicVineError("ComicVine: Object Not Found")
        probes.append(_write_lock_free())
        return None

    monkeypatch.setattr(comicvine, "auto_match", auto_match)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    try:
        jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": ids})
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
    assert probes[1:] == [True]
    with session_scope() as db:
        assert sorted(db.get(Comic, i).meta_status for i in ids) == ["error", "unmatched"]


def test_a_comicvine_outage_keeps_comics_pending_and_continues_later(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        ids = _pending(db, make_cbz(libs / "Comics" / "Outage" / "Outage 001.cbz"),
                       make_cbz(libs / "Comics" / "Outage" / "Outage 002.cbz"))

    def down(cv, **kw):
        raise comicvine.ComicVineUnavailable("Cannot connect to ComicVine: timed out")

    monkeypatch.setattr(comicvine, "auto_match", down)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    try:
        out = jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": ids})
        with session_scope() as db:
            assert "continues by itself" in out
            assert [db.get(Comic, i).meta_status for i in ids] == ["pending", "pending"]
            deferred = settings_store.get_setting(db, "_cv_deferred")
            assert any(d["type"] == "metadata" and set(d["params"]["comic_ids"]) == set(ids) for d in deferred)
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
            settings_store.set_setting(db, "_cv_deferred", [])


def test_comicvine_server_errors_are_an_outage(monkeypatch):
    class Resp:
        status_code = 502

        @staticmethod
        def json():
            raise ValueError("not json")

    monkeypatch.setattr(comicvine, "MIN_INTERVAL", 0)
    monkeypatch.setattr(comicvine.httpx, "get", lambda *a, **kw: Resp())
    with pytest.raises(comicvine.ComicVineUnavailable):
        comicvine.ComicVine("test-key")._get("issue/4000-424242", {}, ttl=comicvine.timedelta(0))


def test_comics_matched_before_a_limit_still_get_their_comicinfo(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        ids = _pending(db, make_cbz(libs / "Comics" / "Limit" / "Limit 001.cbz"),
                       make_cbz(libs / "Comics" / "Limit" / "Limit 002.cbz"))
    calls = []

    def auto_match(cv, **kw):
        calls.append(kw["number"])
        if len(calls) == 1:
            return comicvine.CvMetadata(cv_issue_id=91001, cv_volume_id=91000, series="Limit", number=kw["number"])
        raise comicvine.ComicVineLimit()

    queued = []
    monkeypatch.setattr(comicvine, "auto_match", auto_match)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids_, *a, **kw: queued.extend(ids_))
    try:
        jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": ids})
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
            settings_store.set_setting(db, "_cv_deferred", [])
        comicvine._paused_until = 0.0
    assert len(queued) == 1 and queued[0] in ids


def test_a_volume_matched_before_its_siblings_gets_a_second_try(libs, monkeypatch):  # noqa: F811
    folder = libs / "Dump"
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        v1, v2, v3 = _pending(db, *(make_cbz(folder / f"Sibling Blade v0{n} (2025).cbz") for n in (1, 2, 3)))
        for cid in (v1, v2, v3):
            db.get(Comic, cid).series_name = "Sibling Blade"
    asked = []

    def auto_match(cv, **kw):
        asked.append((kw["number"], kw["prefer_volume"]))
        if kw["number"] == "3" and kw["prefer_volume"] != 176743:
            return None  # alone, v03 scores below the guard
        return comicvine.CvMetadata(cv_volume_id=176743, series="Sibling Blade", number=kw["number"])

    monkeypatch.setattr(comicvine, "auto_match", auto_match)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    try:
        jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": [v3, v2, v1]})
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
    with session_scope() as db:
        assert db.get(Comic, v3).cv_volume_id == 176743 and db.get(Comic, v3).meta_status != "unmatched"
    assert ("3", 176743) in asked


def test_the_metadata_job_honours_cv_overwrite(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Overwrite" / "Own Name 001 (2001).cbz")
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        (cid,) = _pending(db, path)
        comic = db.get(Comic, cid)
        comic.title = "My own title"
        organizer.lock(comic, "title")
    meta = comicvine.CvMetadata(cv_issue_id=92001, cv_volume_id=92000, series="ComicVine Name", number="1",
                                year=1999, title="ComicVine title")
    monkeypatch.setattr(comicvine, "auto_match", lambda cv, **kw: meta)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    try:
        jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": [cid]})
        with session_scope() as db:
            comic = db.get(Comic, cid)
            assert comic.series_name == "Own Name" and comic.year == 2001  # default: blanks only
            comic.meta_status = "pending"
            settings_store.set_setting(db, "cv_overwrite", True)
        jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": [cid]})
        with session_scope() as db:
            comic = db.get(Comic, cid)
            assert comic.series_name == "ComicVine Name" and comic.year == 1999  # with consent
            assert comic.title == "My own title"  # a locked field survives even then
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
            settings_store.set_setting(db, "cv_overwrite", False)


def test_a_linked_run_does_not_swallow_a_new_run_of_the_same_name():
    class FakeCv:
        volumes = {1997: {"id": 1997, "name": "Deadpool", "start_year": "1997", "count_of_issues": 69,
                          "publisher": {"name": "Marvel"}},
                   2026: {"id": 2026, "name": "Deadpool", "start_year": "2026", "count_of_issues": 3,
                          "publisher": {"name": "Marvel"}}}
        lookups: list = []

        def volume(self, vid):
            return self.volumes[vid]

        def search_volumes(self, _name):
            return list(self.volumes.values())

        def find_issue(self, vid, number):
            self.lookups.append((vid, number))
            return {"id": vid * 1000 + int(number)}

        def issue(self, iid):
            vid = iid // 1000
            return {"id": iid, "issue_number": str(iid % 1000), "volume": {"id": vid, "name": "Deadpool"},
                    "cover_date": f"{vid}-01-01"}

    cv = FakeCv()
    new_run = comicvine.auto_match(cv, series="Deadpool", number="1", year=2026, publisher="Marvel", fmt="issue",
                                   pin_volume=1997)
    assert new_run.cv_volume_id == 2026
    old_run = comicvine.auto_match(cv, series="Deadpool", number="50", year=2001, publisher="Marvel", fmt="issue",
                                   pin_volume=1997)
    assert old_run.cv_volume_id == 1997 and cv.lookups[-1] == (1997, "50")
    assert comicvine.pin_fits_run({"start_year": "2012"}, year=2015, number="2", fmt="tpb")  # volumes always may


def test_a_paused_run_keeps_its_pin_when_its_own_issue_has_that_date():
    class FakeCv:
        volumes = {2012: {"id": 2012, "name": "Saga", "start_year": "2012", "count_of_issues": 72,
                          "publisher": {"name": "Image"}},
                   2099: {"id": 2099, "name": "Saga", "start_year": "2023", "count_of_issues": 70,
                          "publisher": {"name": "Image"}}}  # a look-alike the search would rank higher
        searched = False

        def volume(self, vid):
            return self.volumes[vid]

        def search_volumes(self, _name):
            self.searched = True
            return list(self.volumes.values())

        def find_issue(self, vid, number):
            # Saga #66 came out in 2023 after a three-year break; #1 in 2012
            return {"id": vid * 1000 + int(number), "cover_date": "2023-10-01" if number == "66" else "2012-03-01"}

        def issue(self, iid):
            return {"id": iid, "issue_number": str(iid % 1000), "volume": {"id": iid // 1000, "name": "Saga"},
                    "cover_date": "2023-10-01"}

    assert not comicvine.pin_fits_run(FakeCv.volumes[2012], year=2023, number="66", fmt="issue")  # the guess says no
    cv = FakeCv()
    meta = comicvine.auto_match(cv, series="Saga", number="66", year=2023, publisher="Image", fmt="issue",
                                pin_volume=2012)
    assert meta.cv_volume_id == 2012 and not cv.searched  # the accepted edition stays
    cv = FakeCv()
    late_one = comicvine.auto_match(cv, series="Saga", number="1", year=2023, publisher="Image", fmt="issue",
                                    pin_volume=2012)
    assert cv.searched and late_one.cv_volume_id == 2099  # its #1 is from 2012: not this run


def test_ai_writer_proposals_do_not_hold_the_lock_during_ai_calls(libs, monkeypatch):  # noqa: F811
    from app.services import upgrades

    folder = libs / "Comics" / "AiLock"
    with session_scope() as db:
        ids = [import_file(db, make_cbz(folder / f"AiLock {n:03d}.cbz")).id for n in (1, 2, 3)]
        db.commit()
        candidates = [i for i in upgrades.creators_missing_for_ai(db) if i in ids]
    probes = []

    def refine(settings, comic, kind, draft, instruction):
        probes.append(_write_lock_free())
        return {"writer": ["Ann"]}

    monkeypatch.setattr(jobs.settings_store, "provider_settings", lambda db, provider: {"_provider_id": "p1"})
    monkeypatch.setattr(upgrades, "creators_missing_for_ai", lambda db: candidates)
    monkeypatch.setattr("app.services.ai.refine_proposal", refine)
    jobs.HANDLERS["fill_creators"](Ctx(), {"source": "ai", "provider": "p1"})
    assert probes == [True, True, True]


def test_series_texts_reach_volumes_after_fifty_without_text(libs):  # noqa: F811
    with session_scope() as db:
        lib_id = db.scalar(select(Library.id).where(Library.is_dump.is_(False)))
        for vid in range(70000, 70050):  # ComicVine has no text for these: cached as such
            db.add(Series(name=f"Silent {vid}", key=f"silent {vid}", library_id=lib_id, cv_volume_id=vid))
            db.add(CvCache(key=comicvine.volume_cache_key(vid), payload=json.dumps({"deck": None})))
        db.add(Series(name="Talkative", key="talkative", library_id=lib_id, cv_volume_id=70100))
    asked = []

    class Cv:
        def volume(self, vid):
            asked.append(vid)
            payload = {"id": vid, "deck": f"Text of {vid}." if vid == 70100 else None}
            with session_scope() as own:  # cached, as ComicVine._get does
                if own.get(CvCache, comicvine.volume_cache_key(vid)) is None:
                    own.add(CvCache(key=comicvine.volume_cache_key(vid), payload=json.dumps(payload)))
            return payload

    with session_scope() as db:
        jobs._fill_series_descriptions(db, Cv())
        db.commit()
        assert 70100 in asked and not set(asked) & set(range(70000, 70050))
        assert db.scalar(select(Series).where(Series.cv_volume_id == 70100)).description == "Text of 70100."


# --- scheduler and queue --------------------------------------------------------------------------------------

def test_a_failing_condition_job_is_not_started_every_minute(monkeypatch):
    started = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: started.append(job_type) or 1)
    monkeypatch.setattr(jobs, "_last_scheduled", {})
    assert jobs._schedule("backup", {"label": "auto"}) == 1
    assert jobs._schedule("backup", {"label": "auto"}) is None  # the next tick: still due, not again
    assert jobs._schedule("trash_purge") == 1
    jobs._last_scheduled["backup"] -= jobs.SCHEDULED_RETRY_SECONDS + 1
    assert jobs._schedule("backup", {"label": "auto"}) == 1
    assert started == ["backup", "trash_purge", "backup"]


def test_watcher_paths_never_merge_into_a_job_the_worker_already_took(monkeypatch):
    monkeypatch.setattr(jobs._queue, "put", lambda *_a: None)
    first = jobs.enqueue("scan_paths", {"paths": ["/x/a.cbz"]})
    try:
        assert jobs.enqueue("scan_paths", {"paths": ["/x/b.cbz"]}) == first  # still waiting: merged
        with session_scope() as db:
            db.get(Job, first).status = "running"  # the worker claimed it
        second = jobs.enqueue("scan_paths", {"paths": ["/x/c.cbz"]})
        assert second != first
        with session_scope() as db:
            assert json.loads(db.get(Job, first).params_json)["paths"] == ["/x/a.cbz", "/x/b.cbz"]
            assert json.loads(db.get(Job, second).params_json)["paths"] == ["/x/c.cbz"]
    finally:
        with session_scope() as db:
            for job in db.scalars(select(Job).where(Job.type == "scan_paths", Job.status.in_(["queued", "running"]))):
                job.status = "done"


def test_settled_waits_for_a_file_still_being_written(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "_stop", threading.Event())  # this worker is running, even after shutdown tests
    monkeypatch.setattr(jobs, "SETTLE_SECONDS", 1)
    path = tmp_path / "Fresh 001.cbz"
    path.write_bytes(b"PK")
    start = time.time()
    jobs._settled(path)
    assert time.time() - start >= 0.9  # written moments ago: waits until it has been quiet for a while


# --- web API ----------------------------------------------------------------------------------------------------

def _user(username: str, password: str, *, admin: bool = False) -> int:
    from app.security import hash_password

    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username, password_hash=hash_password(password), is_admin=admin)
            db.add(user)
            db.flush()
        return user.id


def _signed_in(client: TestClient, username: str, password: str) -> None:
    assert client.post("/api/auth/login", json={"username": username, "password": password}, headers=H).status_code == 200


def test_mutating_api_calls_need_the_app_header():
    from app.main import app

    with TestClient(app) as client:
        creds = {"username": "nobody-here", "password": "wrong-password-1"}
        assert client.post("/api/auth/login", json=creds).status_code == 403
        assert client.post("/api/auth/login", json=creds, headers=H).status_code == 401
        assert client.put("/api/upload?name=x.cbz", content=b"x").status_code == 403
        assert client.get("/api/auth/status").status_code == 200  # reading needs no header


def test_only_admins_upload_and_long_names_fit(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 1)
    _user("audit-guest", "guest-pass-1")
    _user("audit-admin", "admin-pass-1", admin=True)
    with TestClient(app) as client:
        _signed_in(client, "audit-guest", "guest-pass-1")
        assert client.put("/api/upload?name=guest.cbz", content=b"PK", headers=H).status_code == 403
        client.cookies.clear()
        _signed_in(client, "audit-admin", "admin-pass-1")
        for name in ("a" * 247 + ".cbz", "ż" * 124 + ".cbz", "ż" * 124 + ".cbz"):  # 251 / 252 bytes, then again
            res = client.put("/api/upload", params={"name": name}, content=b"PK upload", headers=H)
            assert res.status_code == 200, res.text
            saved = Path(res.json()["path"])
            assert saved.is_file() and len(saved.name.encode()) <= 255 and saved.suffix == ".cbz"
        assert not list(saved.parent.glob(".rc-upload-*"))


def test_an_upload_never_replaces_a_file_that_appeared_meanwhile(libs, tmp_path):  # noqa: F811
    from app.api.manage import publish_upload

    folder = tmp_path / "Dump"
    folder.mkdir()
    (folder / "race.cbz").write_bytes(b"USER FILE COPIED OVER SMB")
    part = folder / ".rc-upload-1.part"
    part.write_bytes(b"uploaded")
    target = publish_upload(part, folder, "race", ".cbz")
    assert target.name == "race (2).cbz" and target.read_bytes() == b"uploaded"
    assert (folder / "race.cbz").read_bytes() == b"USER FILE COPIED OVER SMB" and not part.exists()


def test_a_password_change_signs_the_account_out_elsewhere():
    from app.main import app

    uid = _user("audit-phone", "old-password-1")
    _user("audit-boss", "boss-password-1", admin=True)
    with TestClient(app) as here, TestClient(app) as lost_phone:
        _signed_in(here, "audit-phone", "old-password-1")
        _signed_in(lost_phone, "audit-phone", "old-password-1")
        res = here.post("/api/auth/password", json={"current_password": "old-password-1",
                                                     "new_password": "new-password-1"}, headers=H)
        assert res.status_code == 200
        assert here.get("/api/auth/me").status_code == 200  # this device stays signed in
        assert lost_phone.get("/api/auth/me").status_code == 401
    with TestClient(app) as admin, TestClient(app) as phone:
        _signed_in(phone, "audit-phone", "new-password-1")
        _signed_in(admin, "audit-boss", "boss-password-1")
        assert admin.patch(f"/api/admin/users/{uid}", json={"password": "reset-password-1"}, headers=H).status_code == 200
        assert phone.get("/api/auth/me").status_code == 401  # an admin reset ends every session of the account
        assert admin.get("/api/auth/me").status_code == 200


def test_an_interrupted_backup_upload_leaves_no_backup_behind():
    from starlette.requests import ClientDisconnect

    from app.api import admin
    from app.services import backup

    class Broken:
        async def stream(self):
            yield b"PK\x03\x04 half a zip"
            raise ClientDisconnect()

    before = set(backup.backup_dir().iterdir())
    with pytest.raises(ClientDisconnect):
        asyncio.run(admin.upload_backup(Broken(), None))
    assert set(backup.backup_dir().iterdir()) == before


def test_a_self_signed_certificate_takes_a_polish_host_name():
    from app import tls
    from app.api import admin

    req = SimpleNamespace(url=SimpleNamespace(hostname="server.example", scheme="http"))
    try:
        admin.make_self_signed(admin.SelfSignedIn(names=["zażółć.lan"]), req, None)
        assert "xn--" in " ".join(tls.info()["names"])
        with pytest.raises(HTTPException) as err:
            admin.make_self_signed(admin.SelfSignedIn(names=["ż" * 80]), req, None)  # too long a label
        assert err.value.status_code == 400
    finally:
        tls.remove()


def test_settings_refuse_values_of_the_wrong_type():
    from app.api import admin

    with session_scope() as db:
        for body in ({"folder_template": None}, {"default_language": 5}, {"trash_path": 3}):
            with pytest.raises(HTTPException) as err:
                admin.put_settings(body, db, None)
            assert err.value.status_code == 400
            db.rollback()
        assert settings_store.get_setting(db, "folder_template") == "{publisher}/{series}"


def test_the_manual_metadata_job_retries_comics_left_as_error(monkeypatch):
    from app.api import manage

    asked = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: asked.append((job_type, params)) or 1)
    manage.start_job(manage.JobIn(type="metadata", params={}), None)
    manage.start_job(manage.JobIn(type="metadata", params={"comic_ids": [5]}), None)
    assert asked == [("metadata", {"include_errors": True}), ("metadata", {"comic_ids": [5]})]


# --- logs -------------------------------------------------------------------------------------------------------

def test_logs_never_show_the_comicvine_key_or_an_opds_key():
    from app.logs import RedactFilter

    f = RedactFilter()
    record = logging.LogRecord("httpx", logging.INFO, __file__, 1, 'HTTP Request: %s %s "%s"',
                               ("GET", "https://comicvine.gamespot.com/api/issues/?filter=x&api_key=SECRET123&format=json",
                                "HTTP/1.1 200 OK"), None)
    assert f.filter(record) and "SECRET123" not in record.getMessage() and "api_key=***" in record.getMessage()
    access = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/opds/key/rc_SECRETKEY/comics/5/page/3", "1.1", 200), None)
    f.filter(access)
    assert "rc_SECRETKEY" not in access.getMessage() and len(access.args) == 5  # uvicorn unpacks five args


def test_httpx_request_lines_stay_out_of_the_log():
    from app import logs

    logs.install("info")
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert any(isinstance(f, logs.RedactFilter) for f in logging.getLogger("uvicorn.access").filters)


# --- OPDS -------------------------------------------------------------------------------------------------------

def test_opds_keys_are_hashed_pse_records_progress_and_disabled_libraries_are_hidden(libs, extra_libraries):  # noqa: F811
    from app.main import app

    extra_libraries.append("Audit Hidden")
    path = make_cbz(libs / "Comics" / "Opds" / "Opds Pse 001.cbz", pages=4)
    with session_scope() as db:
        comic_id = import_file(db, path).id
        hidden_lib = _library(db, "Audit Hidden")
        hidden_id = import_file(db, make_cbz(Path(hidden_lib.path) / "Hidden" / "Hidden 001.cbz")).id
        hidden_lib.enabled = False
    uid = _user("audit-opds", "opds-password-1")
    with TestClient(app) as client:
        _signed_in(client, "audit-opds", "opds-password-1")
        key = client.post("/api/keys", json={"name": "tablet"}, headers=H).json()["key"]
        client.cookies.clear()
        with session_scope() as db:
            rows = list(db.scalars(select(ApiKey).where(ApiKey.user_id == uid)))
            assert rows and all(key not in (r.key_hash, r.prefix, r.name) for r in rows)
        assert client.get(f"/opds/comics/{comic_id}/page/2", auth=("audit-opds", key)).status_code == 200
        with session_scope() as db:
            assert db.get(ReadProgress, (uid, comic_id)).page == 2
        feed = client.get("/opds/recent", auth=("audit-opds", key)).text
        assert f"/comics/{comic_id}/" in feed and f"/comics/{hidden_id}/" not in feed


# --- conversions ------------------------------------------------------------------------------------------------

def _work(tmp_path: Path, n: int = 3) -> tuple[Path, list[str]]:
    work = tmp_path / "work"
    work.mkdir()
    names = []
    for i in range(n):
        buf = io.BytesIO()
        Image.new("RGB", (40, 60), (i * 60, 10, 10)).save(buf, "JPEG")
        (work / f"{i:03d}.jpg").write_bytes(buf.getvalue())
        names.append(f"{i:03d}.jpg")
    return work, names


def _zip(target: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(target, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return target


def test_verify_conversion_refuses_every_kind_of_bad_copy(tmp_path):
    from app.services.comicinfo_writer import WriteError, verify_conversion

    work, names = _work(tmp_path)
    good = {n: (work / n).read_bytes() for n in names}
    verify_conversion(_zip(tmp_path / "ok.cbz", good), work, names)  # the control passes

    truncated = good | {names[1]: good[names[1]][:-10]}
    with pytest.raises(WriteError, match="differs in size"):
        verify_conversion(_zip(tmp_path / "short.cbz", truncated), work, names)

    garbage = good | {names[1]: b"\0" * len(good[names[1]])}
    with pytest.raises(WriteError, match="cannot be decoded"):
        verify_conversion(_zip(tmp_path / "garbage.cbz", garbage), work, names)

    damaged = _zip(tmp_path / "crc.cbz", {n: good[n] for n in names})
    raw = bytearray(damaged.read_bytes())
    offset = raw.find(good[names[2]][100:120])
    raw[offset] ^= 0xFF  # one flipped byte inside a stored member: the CRC no longer matches
    damaged.write_bytes(bytes(raw))
    with pytest.raises(WriteError, match="damaged"):
        verify_conversion(damaged, work, names)

    with pytest.raises(WriteError, match="pages instead of|missing"):
        verify_conversion(_zip(tmp_path / "order.cbz", {"a.jpg": good[names[0]]} | good), work, names)


def test_volumes_of_one_comic_series_in_dump_share_a_publisher_folder(libs):  # noqa: F811
    with session_scope() as db:
        v1, v2, v3 = (import_file(db, make_cbz(libs / "Dump" / f"Shared Blade v0{n} (2025).cbz")) for n in (1, 2, 3))
        for comic in (v1, v2):
            comic.publisher_name = "Titan Comics"  # matched on ComicVine
        v3.publisher_name = None  # not matched
        items = [organizer.propose(db, c) for c in (v3, v1, v2)]  # the unmatched one first
        assert {it.publisher for it in items} == {"Titan Comics"}
        assert len({Path(it.dest_path).parent for it in items}) == 1
        organizer.update_item(db, items[0], {"publisher": "Own Press"}, propagate=False)
        organizer.propose(db, v1)
        assert items[0].publisher == "Own Press"  # a publisher the user typed is never replaced


def test_a_comic_that_comes_back_unchanged_is_not_read_again(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Back" / "Back Again 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        comic.series_name = "Name From ComicVine"  # a value the file does not carry (write_sidecars may be off)
        comic.missing = True  # e.g. the share was not mounted during a scan
        db.commit()

        def no_read(*_a, **_kw):
            raise AssertionError("the archive must not be read again")

        monkeypatch.setattr(scanner, "_read_contents", no_read)
        again = import_file(db, path)
        assert again.id == comic.id and not again.missing and again.series_name == "Name From ComicVine"
        assert again.error is None  # process_file catches exceptions: a forbidden re-read would land here


def test_a_rejected_api_key_fails_each_comic_once(libs, monkeypatch):  # noqa: F811
    folder = libs / "Comics" / "KeyOnce"
    paths = [make_cbz(folder / f"Key Once {n:03d} (2001).cbz") for n in (1, 2)]
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "test-key-123456")
        ids = _pending(db, *paths)

    def rejected(cv, **kw):
        raise comicvine.ComicVineError("Invalid ComicVine API key.")

    monkeypatch.setattr(comicvine, "auto_match", rejected)
    monkeypatch.setattr(jobs, "auto_match", rejected, raising=False)
    ctx = Ctx()
    try:
        jobs.HANDLERS["metadata"](ctx, {"comic_ids": ids})
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
    failed = [cid for cid, _ in ctx.failed]
    assert sorted(failed) == sorted(ids)  # every comic in the failed list exactly once
