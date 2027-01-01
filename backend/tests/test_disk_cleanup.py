"""Disk cleanup: junk, the app's leftover working files and empty folders go, by hand or
once a day; comics, fresh working files and the Dump's folders stay.

0.46 (item n): every test works on its own library folders under ``tmp_path`` (the cleanup sees only those, through
``disk_cleanup._libraries`` / ``_skip_dirs``), so no folder of another test file (``Comics/Gone`` of
test_trash_and_dump.py) and no leftover of another test changes what a scan finds."""

import os
import time
from pathlib import Path

import pytest

from app import jobs, settings_store
from app.db import session_scope
from app.models import Library
from app.services import disk_cleanup, folders
from tests.test_trash_and_dump import make_cbz

DAY_AGO = time.time() - 2 * 86400


@pytest.fixture
def libs(tmp_path, monkeypatch):
    """A Comics library, a Dump and a trash folder of this test only."""
    root = tmp_path / "collection"
    comics, dump, trash = root / "Comics", root / "Dump", root / "_Trash"
    for p in (comics, dump, trash):
        p.mkdir(parents=True)
    own = [Library(name="Comics", path=str(comics), kind="comic", is_dump=False, enabled=True),
           Library(name="Dump", path=str(dump), kind="comic", is_dump=True, enabled=True)]
    monkeypatch.setattr(disk_cleanup, "_libraries", lambda db: own)
    monkeypatch.setattr(disk_cleanup, "_skip_dirs", lambda db: {trash})
    from app.services import reorganize

    monkeypatch.setattr(reorganize, "plan", lambda db, *a, **kw: [])  # the shared database's comics are not ours
    return root


def _old(path: Path) -> Path:
    os.utime(path, (DAY_AGO, DAY_AGO))
    return path


def _old_file(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return _old(path)


def _mess(libs: Path) -> dict:
    comics = libs / "Comics"
    comic = make_cbz(comics / "Pub" / "Saga" / "Saga 001.cbz")
    (comics / "Pub" / "Saga" / ".DS_Store").write_bytes(b"x")
    (comics / "Pub" / "Saga" / "._Saga 001.cbz").write_bytes(b"\x00\x05\x16\x07" + bytes(80))  # real AppleDouble
    old_tmp = _old_file(comics / "Pub" / "Saga" / ".Saga 001.cbz.rc-tmp", b"half")
    fresh_tmp = comics / "Pub" / "Saga" / ".Saga 002.cbz.rc-tmp"
    fresh_tmp.write_bytes(b"being written")
    conv = comics / "Pub" / "Saga" / ".rc-convert-7"
    conv.mkdir()
    (conv / "001.jpg").write_bytes(b"x")
    _old(conv)
    old_sidecar = _old_file(comics / "Pub" / "Saga" / "Saga 003.cbz.comicvine.json.tmp", b"{}")
    (comics / "Gone" / "Series").mkdir(parents=True, exist_ok=True)
    (comics / "Gone" / "Series" / "Thumbs.db").write_bytes(b"x")
    (comics / "Empty").mkdir(exist_ok=True)
    users_part = comics / "Pub" / "Saga" / "download.part"  # not ours: stays, however old
    _old_file(users_part, b"x")
    dump_folder = libs / "Dump" / "Artbooks"
    dump_folder.mkdir(parents=True, exist_ok=True)
    old_upload = _old_file(libs / "Dump" / ".rc-upload-abc123.part", b"x")
    return {"comic": comic, "old_tmp": old_tmp, "fresh_tmp": fresh_tmp, "conv": conv, "old_sidecar": old_sidecar,
            "users_part": users_part, "dump_folder": dump_folder, "old_upload": old_upload}


def test_scan_lists_and_run_removes_only_what_is_safe(libs):
    m = _mess(libs)
    with session_scope() as db:
        found = disk_cleanup.scan(db)
        names = {p.name for p in found["junk"]}
        assert names == {".DS_Store", "._Saga 001.cbz", "Thumbs.db"}
        assert set(found["temps"]) == {m["old_tmp"], m["conv"], m["old_sidecar"], m["old_upload"]}
        assert set(found["empty"]) == {libs / "Comics" / "Gone", libs / "Comics" / "Empty"}  # only the branch tops
        preview = disk_cleanup.summary(db, found)
        assert preview["temps"] == 4 and "Comics/Gone" in preview["paths"]["empty"]

        result = disk_cleanup.run(db)
    assert result["temps"] == 4 and result["folders"] == 2
    assert m["comic"].exists() and m["fresh_tmp"].exists() and m["users_part"].exists()
    assert not m["old_tmp"].exists() and not m["conv"].exists() and not m["old_upload"].exists()
    assert not (libs / "Comics" / "Gone").exists() and m["dump_folder"].exists()
    assert (libs / "Comics" / "Pub" / "Saga").exists()
    with session_scope() as db:
        assert not disk_cleanup.found_anything(disk_cleanup.scan(db))


def test_a_folder_that_got_a_file_after_the_scan_stays(libs, monkeypatch):
    (libs / "Comics" / "Late").mkdir(parents=True)
    with session_scope() as db:
        found = disk_cleanup.scan(db)
        assert found["empty"] == [libs / "Comics" / "Late"]
        make_cbz(libs / "Comics" / "Late" / "Late 001.cbz")
        monkeypatch.setattr(disk_cleanup, "scan", lambda db, now=None: found)
        disk_cleanup.run(db)
    assert (libs / "Comics" / "Late" / "Late 001.cbz").exists()


def test_an_empty_hidden_folder_of_another_program_stays(libs):
    comics = libs / "Comics"
    for folder in (".stfolder", "Synced/.stfolder", "Synced/.versions/Old", "Gone/Series"):
        (comics / folder).mkdir(parents=True)
    (comics / ".stfolder" / ".DS_Store").write_bytes(b"x")
    with session_scope() as db:
        found = disk_cleanup.scan(db)
        assert found["empty"] == [comics / "Gone"]
        disk_cleanup.run(db)
        # a marker that came after the scan keeps its folder too
        assert not folders.remove_empty_tree(comics / "Synced")
    assert (comics / ".stfolder").is_dir() and (comics / "Synced" / ".stfolder").is_dir()
    assert (comics / "Synced" / ".versions" / "Old").is_dir() and not (comics / "Gone").exists()


def test_daily_run_follows_the_settings(libs, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "_schedule", lambda t, p=None: queued.append((t, p)))
    with session_scope() as db:
        assert settings_store.get_setting(db, "auto_disk_cleanup") is True
        assert settings_store.get_setting(db, "auto_tidy_folders") is False
    jobs._auto_disk_cleanup()
    assert queued == []  # nothing to clean: no job
    (libs / "Comics" / "Empty again").mkdir(parents=True)
    jobs._auto_disk_cleanup()
    assert queued == [("disk_cleanup", {"move_files": False, "auto": True})]
    try:
        with session_scope() as db:
            settings_store.set_setting(db, "auto_disk_cleanup", False)
        queued.clear()
        jobs._auto_disk_cleanup()
        assert queued == []
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "auto_disk_cleanup", True)


def test_move_temps_are_seen_in_libraries_and_in_the_trash_folder(libs):
    """0.46 (item c): ``.rc-move-<12 hex>`` is the copy of a move to another disk (services/safe_move.py) cut short
    before it took its name; the original is still in place then. Stale ones go, in a library folder and in the
    trash folder (which the cleanup otherwise never walks); nothing else in the trash folder is touched."""
    in_lib = _old_file(libs / "Comics" / "Pub" / ".rc-move-0123456789ab.cbz", b"copy")
    in_trash = _old_file(libs / "_Trash" / "Comics" / "Pub" / ".rc-move-abcdefabcdef.cbr", b"copy")
    fresh = libs / "_Trash" / ".rc-move-ffffffffffff.cbz"
    fresh.write_bytes(b"being copied")
    users = _old_file(libs / "_Trash" / "Comics" / "Pub" / "Hand placed.cbz", b"x")
    not_ours = _old_file(libs / "_Trash" / ".rc-move-short.cbz", b"x")  # not 12 hex digits
    junk = _old_file(libs / "_Trash" / "Thumbs.db", b"x")
    assert disk_cleanup.is_app_temp(in_lib.name) and disk_cleanup.is_app_temp(".rc-move-0123456789ab")
    with session_scope() as db:
        found = disk_cleanup.scan(db)
        assert set(found["temps"]) == {in_lib, in_trash}
        assert junk not in found["junk"]  # the trash folder is never cleaned of anything but our temps
        disk_cleanup.run(db)
    assert not in_lib.exists() and not in_trash.exists()
    assert fresh.exists() and users.exists() and not_ours.exists() and junk.exists()
