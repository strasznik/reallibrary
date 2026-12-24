"""A backup holds the texts of the data folder too (notes and the subtitles made for in-place libraries); a restore
writes back those that are missing, never over a file, never anywhere else (services/backup.py ``TEXTS``). One made by a
newer version is refused."""

import json
import shutil
import zipfile

import pytest
from sqlalchemy import text

from app.config import get_config
from app.db import get_engine, session_scope
from app.models import Comic, OwnPlace
from app.services import backup, left_behind
from tests.test_left_behind import _library, _read, _remove, _text, _write
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin


@pytest.fixture
def data():
    data = get_config().data_dir
    for name in ("own", "extras"):
        shutil.rmtree(data / name, ignore_errors=True)
    before = set(backup.backup_dir().iterdir())
    yield data
    for name in ("own", "extras"):
        shutil.rmtree(data / name, ignore_errors=True)
    for path in set(backup.backup_dir().iterdir()) - before:
        path.unlink()


def _put(root, rel, text="words"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


KEPT = ("own/comic-7/Note.md", "own/series-7/Notatka.md", "own/comic-7 (2)/Note.md",
        "own/video-3/Lessons/01 Start/Note.md", "own/watch_later-2/Note.md", "extras/video-3/01 Start/lesson.en.srt",
        "extras/video-3/intro.pl.srt")
LEFT_OUT = ("own/comic-7/Images/shot.png", "own/comic-7/Files/Note.md.pdf", "own/loose/Note.md", "own/Note.md",
            "extras/audiobook-4/cover.jpg", "extras/podcast-4/one.m4a", "extras/video-3/.rc-sub-1.srt",
            "extras/removed/video-9/old.en.srt", "extras/video-3/notes.txt")


def test_what_a_backup_holds_and_what_a_restore_writes(data, monkeypatch):
    monkeypatch.setattr(left_behind, "settle_up", lambda db: None)  # these items are not in the database (test_left_behind)
    for rel in KEPT + LEFT_OUT:
        _put(data, rel, f"text of {rel}")
    path = backup.create_backup("texts")
    with zipfile.ZipFile(path) as zf:
        assert set(zf.namelist()) == {*KEPT, "reallibrary.db", "settings.json", "manifest.json"}
    (data / KEPT[0]).write_text("written after the backup", encoding="utf-8")
    shutil.rmtree(data / "extras")
    (data / KEPT[3]).unlink()
    backup.restore_backup(path)
    for rel in KEPT:
        expected = "written after the backup" if rel == KEPT[0] else f"text of {rel}"
        assert (data / rel).read_text(encoding="utf-8") == expected
    assert not (data / LEFT_OUT[4]).exists()  # not in the backup: nothing made up
    assert not [p for p in data.rglob(".rc-tmp-*")]


def test_a_note_survives_a_new_server(libs, data):  # noqa: F811
    admin = _admin()
    lib = _library(libs, "Ztest Backup Notes", "in_place")
    cid = _read(lib, "Meadow")["Meadow"]
    _write(admin, "comic", cid, "words worth keeping")
    path = backup.create_backup("server")
    shutil.rmtree(data / "own")
    assert _text(admin, "comic", cid) == ""
    backup.restore_backup(path)
    assert _text(_admin(), "comic", cid) == "words worth keeping"
    # written after the backup for an item the backup does not know: a note without an entry, not the next item's
    later = _read(lib, "Pebble")["Pebble"]
    _write(_admin(), "comic", later, "about Pebble")
    backup.restore_backup(path)
    with session_scope() as db:
        assert db.get(Comic, later) is None
        row = db.query(OwnPlace).filter(OwnPlace.path == str(data / "own" / f"comic-{later}")).one()
        assert row.kind == "orphan-comic"
    assert _read(lib, "Quill")["Quill"] == later
    assert _text(_admin(), "comic", later) == ""
    _remove(_admin(), lib)


def test_a_restore_writes_only_texts_and_only_into_the_data_folder(data, tmp_path):
    made = backup.create_backup("made")
    outside = tmp_path / "outside"
    outside.mkdir()
    (data / "own").mkdir()
    (data / "own" / "comic-5").symlink_to(outside)
    bad = ("own/../Note.md", "own/comic-1/../../Note.md", "own/comic-1/../../../Note.md", "/own/comic-1/Note.md",
           "own//comic-1/Note.md", "own/comic-1/./Note.md", "own/comic-5/Note.md", "own/comic-5/Lessons/Note.md",
           "own/comic-1/run.sh", "own/comic-1/Note.md/", "extras/video-1/../../jwt.srt", "extras/video-1/a.py",
           "own/comic-1\\..\\Note.md/Note.md", "backups/comic-1/Note.md", "Own/comic-1/Note.md", f"{tmp_path}/Note.md")
    path = backup.backup_dir() / "reallibrary-backup-20990101-000000-uploaded.zip"
    with zipfile.ZipFile(made) as src, zipfile.ZipFile(path, "w") as out:
        for name in src.namelist():
            out.writestr(name, src.read(name))
        for name in bad:
            out.writestr(name, "bad")
        out.writestr("own/comic-2/Note.md", "good")
    before = {p for p in data.parent.rglob("*") if p.is_file()} | {p for p in tmp_path.rglob("*")}
    backup.restore_backup(path)
    after = {p for p in data.parent.rglob("*") if p.is_file()} | {p for p in tmp_path.rglob("*")}
    assert {p for p in after - before if not p.name.endswith((".verified", "-wal", "-shm"))} == {data / "own/comic-2/Note.md"}
    assert not any(outside.iterdir())


def test_a_damaged_text_fails_the_check(data):
    _put(data, KEPT[0], "x" * 500)
    path = backup.create_backup("damaged")
    with zipfile.ZipFile(path) as zf:
        info = zf.getinfo(KEPT[0])
    raw = bytearray(path.read_bytes())
    at = info.header_offset + 30 + len(info.filename.encode()) + 2
    raw[at] ^= 0xFF
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="verification failed"):
        backup.verify_backup(path)


@pytest.mark.parametrize(("made_by", "running", "fits"), [
    ("1.15", "1.15", True), ("1.9", "1.15", True), ("0.90", "1.0", True), ("1.15.3", "1.15", True), ("", "1.15", True),
    ("1.16", "1.15", False), ("2.0", "1.99", False), ("1.10", "1.9", False)])
def test_a_backup_of_a_newer_version_is_refused_with_words(tmp_path, monkeypatch, made_by, running, fits):
    path = tmp_path / "b.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("reallibrary.db", b"")
        zf.writestr("manifest.json", json.dumps({"app": "RealLibrary", "version": made_by}))
    monkeypatch.setattr(backup, "APP_VERSION", running)
    if fits:
        backup.validate(path)
    else:
        with pytest.raises(ValueError, match=f"newer version.*: {made_by}$"):
            backup.validate(path)


def test_a_version_that_knows_no_kinds_of_tag_merges_can_store_one():
    with get_engine().begin() as conn:  # without the kind, as an older version does
        conn.execute(text("INSERT INTO tag_merge_proposals (target, members_json, status, created_at) "
                          "VALUES ('zz old version', '[]', 'rejected', '2020-01-01')"))
        assert conn.execute(text("SELECT kind FROM tag_merge_proposals WHERE target = 'zz old version'")).scalar() == "tag"
        conn.execute(text("DELETE FROM tag_merge_proposals WHERE target = 'zz old version'"))
