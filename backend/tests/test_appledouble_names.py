"""0.27: the disk cleanup removes a "._*" file only when it is a real AppleDouble file, and
names made by the app (template folders and files, " (n)" for a taken name, uploads) fit the file system's
255-byte limit with their sidecar, also for Japanese or Chinese names (120 characters were up to 360 bytes)."""

import os
import time
from pathlib import Path

from app import settings_store
from app.db import session_scope
from app.services import disk_cleanup, folders, organizer, reorganize, safe_move
from app.services.sidecar import SUFFIX
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

APPLEDOUBLE = b"\x00\x05\x16\x07\x00\x02\x00\x00" + bytes(74)
CJK = "鬼滅の刃" * 60  # 240 characters, 720 bytes
MAX = 255


def _bytes(name: str) -> int:
    return len(name.encode("utf-8"))


def _old(path: Path) -> Path:
    t = time.time() - 2 * 86400
    os.utime(path, (t, t))
    return path


def test_only_real_appledouble_files_are_junk(libs):  # noqa: F811
    folder = libs / "Comics" / "Apple" / "Double"
    comic = make_cbz(folder / "Double 001.cbz")
    real = folder / "._Double 001.cbz"
    real.write_bytes(APPLEDOUBLE)
    users = make_cbz(folder / "._Not A Resource Fork.cbz")  # a comic whose name starts with "._"
    big = folder / "._big"
    big.write_bytes(b"\x00\x05\x16\x07" + bytes(1024 * 1024))  # the magic, but far too big for one
    for p in (real, users, big):
        _old(p)
    assert folders.is_appledouble(real) and not folders.is_appledouble(users) and not folders.is_appledouble(big)
    with session_scope() as db:
        import_file(db, comic)
        found = disk_cleanup.scan(db)
        assert real in found["junk"] and users not in found["junk"] and big not in found["junk"]
        disk_cleanup.run(db)
    assert not real.exists() and users.exists() and big.exists() and comic.exists()


def test_a_folder_with_a_user_file_named_like_appledouble_is_not_empty(libs):  # noqa: F811
    root = libs / "Comics"
    folder = root / "Apple" / "Kept"
    folder.mkdir(parents=True)
    users = folder / "._notes.txt"
    users.write_bytes(b"my notes")
    folders.prune_empty(folder, root)
    assert users.exists()
    (folder / "._fork").write_bytes(APPLEDOUBLE)
    users.unlink()
    folders.prune_empty(folder, root)
    assert not folder.exists()  # only a real AppleDouble file left: empty


def test_components_fit_in_bytes_not_characters():
    part = organizer._safe_component(CJK)
    assert _bytes(part) <= MAX and len(part) <= 120 and part.startswith("鬼滅の刃")
    name = organizer.safe_file_name(CJK, ".cbz")
    assert name.endswith(".cbz") and _bytes(name) + _bytes(" (999)") + _bytes(SUFFIX) <= MAX
    assert _bytes(organizer._safe_component("a" * 300)) <= 120  # plain ASCII keeps the 120-character cap


def test_a_template_name_and_its_folders_fit(libs):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "rename_files", True)
        try:
            comic = import_file(db, make_cbz(libs / "Dump" / "cjk" / "Long Name 001.cbz"))
            item = organizer.propose(db, comic)
            organizer.update_item(db, item, {"series": CJK, "publisher": CJK, "title": CJK}, propagate=False)
            dest = Path(item.dest_path)
            assert all(_bytes(p) <= MAX for p in dest.parts)
            assert _bytes(dest.name) + _bytes(SUFFIX) <= MAX
            organizer.apply_item(db, item)  # really moved: the file system takes the names
            assert Path(comic.path).exists() and Path(comic.path).parent.name.startswith("鬼滅の刃")
            db.commit()
        finally:
            settings_store.set_setting(db, "rename_files", False)


def test_a_taken_long_name_gets_its_number_within_the_limit(tmp_path):
    stem = "進撃の巨人" * 16  # 240 bytes
    folder = tmp_path / "taken"
    folder.mkdir()
    first = folder / safe_move.fit_name(stem, ".cbz", limit=safe_move.file_name_limit())
    first.write_bytes(b"one")
    src = tmp_path / "incoming.cbz"
    src.write_bytes(b"two")
    moved = safe_move.move_file(src, folder / (stem + ".cbz"))
    assert moved != first and moved.exists() and first.read_bytes() == b"one"
    assert " (2)" in moved.name and _bytes(moved.name) + _bytes(SUFFIX) <= MAX


def test_tidy_up_folder_names_fit(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Tidy" / "Tidy CJK 001.cbz"))
        comic.series_name, comic.publisher_name, comic.title = CJK, CJK, CJK
        parts = reorganize._folder_parts(db, comic, "{publisher}/{series} ({year})/{title}")
        assert parts and all(_bytes(p) <= MAX for p in parts)
        db.rollback()
