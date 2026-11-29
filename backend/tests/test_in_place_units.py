"""In-place libraries, the parts around the proof in tests/test_in_place.py: the write guard's path rules, the change
detection choice, external changes (rename, move, delete, add) keeping ids and progress, the admin API (mode,
capabilities, refusals), and an upgrade from a database without the mode column (every library stays managed)."""

import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, ReadProgress, User
from app.services import change_detect, scanner, write_guard
from tests.test_trash_and_dump import make_cbz

H = {"X-Requested-With": "RealLibrary"}


def _aged(path: Path) -> Path:
    old = time.time() - 86400
    os.utime(path, (old, old))
    return path


@pytest.fixture
def in_place_lib(tmp_path):
    root = tmp_path / "Shelf"
    _aged(make_cbz(root / "Some Series" / "Some Series 001.cbz"))
    _aged(make_cbz(root / "Some Series" / "Some Series 002.cbz"))
    with session_scope() as db:
        lib = Library(name=f"Shelf {tmp_path.name}", path=str(root), kind="comic", mode="in_place")
        db.add(lib)
        db.flush()
        lib_id = lib.id
        if db.scalar(select(User).where(User.username == "inplace-reader")) is None:
            db.add(User(username="inplace-reader", password_hash="x"))
    write_guard.invalidate()
    yield lib_id, root
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.library_id == lib_id)):
            db.delete(c)
        db.delete(db.get(Library, lib_id))
    write_guard.invalidate()


def _scan(lib_id: int) -> dict:
    with session_scope() as db:
        return scanner.scan_library(db, db.get(Library, lib_id))


# --- the guard -----------------------------------------------------------------------------------------------------

def test_guard_matches_folders_on_their_boundaries(in_place_lib):
    _lib_id, root = in_place_lib
    assert not write_guard.writes_allowed(root)
    assert not write_guard.writes_allowed(root / "Some Series" / "x.cbz")
    assert write_guard.writes_allowed(str(root) + "2")  # /x/Shelf2 is not inside /x/Shelf
    assert write_guard.writes_allowed(root.parent / "elsewhere")
    assert write_guard.covers(root.parent)  # a folder holding the library: a tree operation there is refused
    with pytest.raises(write_guard.WriteBlocked) as err:
        write_guard.guard_write(root / "new.txt", "test")
    assert isinstance(err.value, PermissionError)  # existing "except OSError" paths treat it as a failed write


def test_guard_follows_library_changes_at_commit(in_place_lib):
    lib_id, root = in_place_lib
    assert not write_guard.writes_allowed(root)
    with session_scope() as db:
        db.get(Library, lib_id).mode = "managed"
    assert write_guard.writes_allowed(root)  # the commit dropped the cached roots
    with session_scope() as db:
        db.get(Library, lib_id).mode = "in_place"
    assert not write_guard.writes_allowed(root)


def test_safe_move_and_atomic_writes_are_refused(in_place_lib, tmp_path):
    from app.services import atomic, safe_move

    _lib_id, root = in_place_lib
    src = root / "Some Series" / "Some Series 001.cbz"
    before = src.stat().st_mtime_ns
    with pytest.raises(PermissionError):
        safe_move.move_file(src, tmp_path / "out.cbz")
    with pytest.raises(PermissionError):
        safe_move.move_file(tmp_path / "nothing.cbz", root / "in.cbz")
    with pytest.raises(PermissionError):
        atomic.write_bytes(root / "note.txt", b"x")
    assert src.stat().st_mtime_ns == before and not (root / "note.txt").exists()


# --- external changes ------------------------------------------------------------------------------------------------

def test_outside_rename_move_delete_and_add_keep_ids_and_progress(in_place_lib):
    lib_id, root = in_place_lib
    _scan(lib_id)
    with session_scope() as db:
        rows = {c.file_name: c.id for c in db.scalars(select(Comic).where(Comic.library_id == lib_id))}
        first = rows["Some Series 001.cbz"]
        user = db.scalar(select(User).where(User.username == "inplace-reader"))
        db.add(ReadProgress(user_id=user.id, comic_id=first, page=2))
    assert not any(p.name.endswith(".comicvine.json") for p in root.rglob("*"))  # no sidecar in place
    # renamed and moved into another folder outside the app: the same row, the progress kept
    new = root / "Elsewhere" / "Renamed 001.cbz"
    new.parent.mkdir()
    os.rename(root / "Some Series" / "Some Series 001.cbz", new)
    _scan(lib_id)
    with session_scope() as db:
        comic = db.get(Comic, first)
        assert comic.path == str(new) and not comic.missing
        assert db.get(ReadProgress, (db.scalar(select(User.id).where(User.username == "inplace-reader")), first)).page == 2
    # deleted outside: missing; added outside: a new item
    (root / "Some Series" / "Some Series 002.cbz").unlink()
    _aged(make_cbz(root / "New Series" / "New Series 001.cbz"))
    _scan(lib_id)
    with session_scope() as db:
        assert db.get(Comic, rows["Some Series 002.cbz"]).missing
        names = {c.file_name for c in db.scalars(select(Comic).where(Comic.library_id == lib_id,
                                                                     Comic.missing.is_(False)))}
    assert names == {"Renamed 001.cbz", "New Series 001.cbz"}


def test_folder_names_never_give_the_publisher_in_place(in_place_lib):
    lib_id, root = in_place_lib
    _aged(make_cbz(root / "Acme" / "Hero" / "Hero 001.cbz"))
    _scan(lib_id)
    with session_scope() as db:
        hero = db.scalar(select(Comic).where(Comic.library_id == lib_id, Comic.file_name == "Hero 001.cbz"))
        assert hero.series_name == "Hero" and not hero.publisher_name


# --- change detection ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fstype,method,reason", [
    ("ext4", "events", "local"), ("btrfs", "events", "local"), ("nfs4", "scheduled", "network"),
    ("cifs", "scheduled", "network"), ("fuse.sshfs", "scheduled", "network"), ("fuse.mergerfs", "scheduled", "fuse"),
    ("weirdfs", "scheduled", "unknown")])
def test_auto_detection_by_file_system(monkeypatch, fstype, method, reason):
    monkeypatch.setattr(change_detect, "fstype_of", lambda path: fstype)
    assert change_detect.auto_method("/somewhere")[:2] == (method, reason)


def test_effective_method_needs_the_watcher_for_events(monkeypatch):
    monkeypatch.setattr(change_detect, "fstype_of", lambda path: "ext4")
    lib = Library(name="x", path="/x", kind="comic", mode="in_place", change_detection="auto")
    on = {"watch_enabled": True, "watch_force_polling": False}
    off = {"watch_enabled": False, "watch_force_polling": False}
    assert change_detect.effective(lib, on)[0] == "events"
    assert change_detect.effective(lib, off)[:2] == ("scheduled", "watch_off")
    lib.change_detection = "manual"
    assert change_detect.effective(lib, on)[0] == "manual"
    lib.change_detection = "events"
    assert change_detect.effective(lib, off)[:2] == ("manual", "watch_off")
    lib.change_detection = "scheduled"
    assert change_detect.effective(lib, on)[0] == "scheduled"


def test_scheduled_check_is_due_every_n_hours_and_at_night():
    s = {"in_place_check_hours": 6}
    lib = Library(name="x", path="/x", kind="comic", mode="in_place", change_detection="scheduled")
    now = datetime(2026, 1, 10, 12, 0)
    assert change_detect.due(lib, s, now, now)  # never checked
    lib.checked_at = now - timedelta(hours=2)
    assert not change_detect.due(lib, s, now, now)
    lib.checked_at = now - timedelta(hours=7)
    assert change_detect.due(lib, s, now, now)
    # checked at 1:00, now 3:30: the night mark (3:00) has passed since
    night = datetime(2026, 1, 10, 3, 30)
    lib.checked_at = datetime(2026, 1, 10, 1, 0)
    assert change_detect.due(lib, s, night, night)


def test_scheduler_queues_the_due_check_once(in_place_lib, monkeypatch):
    from app import jobs

    lib_id, _root = in_place_lib
    with session_scope() as db:
        db.get(Library, lib_id).change_detection = "scheduled"
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append((t, p)) or len(queued))
    with session_scope() as db:
        assert change_detect.queue_due(db) == [lib_id]
    with session_scope() as db:
        assert change_detect.queue_due(db) == []  # checked now: not again before the next period
        assert db.get(Library, lib_id).checked_at is not None
    assert queued == [("scan", {"library_id": lib_id, "scheduled": True})]


def test_automatic_scans_leave_unwatched_in_place_libraries_alone(in_place_lib, monkeypatch):
    lib_id, _root = in_place_lib
    with session_scope() as db:
        lib = db.get(Library, lib_id)
        lib.change_detection = "manual"
        assert change_detect.skip_in_auto_scan(lib, {"watch_enabled": True})
        lib.change_detection = "events"
        assert not change_detect.skip_in_auto_scan(lib, {"watch_enabled": True, "watch_force_polling": False})
        managed = Library(name="m", path="/m", kind="comic")
        assert not change_detect.skip_in_auto_scan(managed, {"watch_enabled": False})


# --- admin API ---------------------------------------------------------------------------------------------------------

@pytest.fixture
def admin_client():
    from fastapi.testclient import TestClient

    from app.main import app
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "inplace-admin")) is None:
            db.add(User(username="inplace-admin", password_hash=hash_password("password123"), is_admin=True))
    with TestClient(app) as client:
        r = client.post("/api/auth/login", json={"username": "inplace-admin", "password": "password123"}, headers=H)
        assert r.status_code == 200, r.text
        yield client


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_admin_adds_a_read_only_folder_in_place_and_shows_its_capabilities(admin_client, tmp_path):
    root = tmp_path / "ReadOnly"
    _aged(make_cbz(root / "A" / "A 001.cbz"))
    os.chmod(root / "A", 0o555)
    os.chmod(root, 0o555)
    try:
        r = admin_client.post("/api/admin/libraries", json={"name": "RO shelf", "path": str(root), "kind": "comic",
                                                            "mode": "managed"}, headers=H)
        assert r.status_code == 200  # managed: the folder exists (mkdir with exist_ok); the write probe is the Finish's
        lib_id = r.json()["id"]
        admin_client.delete(f"/api/admin/libraries/{lib_id}", headers=H)
        r = admin_client.post("/api/admin/libraries", json={"name": "RO shelf", "path": str(root), "kind": "comic",
                                                            "mode": "in_place"}, headers=H)
        assert r.status_code == 200, r.text
        lib_id = r.json()["id"]
        r = admin_client.post("/api/admin/libraries", json={"name": "Nope", "path": str(tmp_path / "missing"),
                                                            "kind": "comic", "mode": "in_place"}, headers=H)
        assert r.status_code == 400 and "already there" in r.json()["detail"]
        libs = {x["id"]: x for x in admin_client.get("/api/admin/libraries", headers=H).json()}
        assert libs[lib_id]["mode"] == "in_place"
        caps = libs[lib_id]["capabilities"]
        assert caps["remove_hides"] and not caps["can_move_files"] and not caps["can_add_files"]
        assert libs[lib_id]["detection"]["method"] in ("events", "scheduled", "manual")
        public = {x["id"]: x for x in admin_client.get("/api/libraries", headers=H).json()}
        assert public[lib_id]["capabilities"]["mode"] == "in_place"
        r = admin_client.post(f"/api/admin/libraries/{lib_id}/move", json={"target": str(tmp_path / "x"),
                                                                           "mode": "copy"}, headers=H)
        assert r.status_code == 400 and "in-place" in r.json()["detail"]
        r = admin_client.patch(f"/api/admin/libraries/{lib_id}", json={"change_detection": "manual"}, headers=H)
        assert r.status_code == 200
        r = admin_client.patch(f"/api/admin/libraries/{lib_id}", json={"change_detection": "sometimes"}, headers=H)
        assert r.status_code == 400
        r = admin_client.patch(f"/api/admin/libraries/{lib_id}", json={"mode": "managed"}, headers=H)
        assert r.status_code == 200
        assert {x["id"]: x for x in admin_client.get("/api/admin/libraries", headers=H).json()}[lib_id]["mode"] \
            == "managed"
        admin_client.delete(f"/api/admin/libraries/{lib_id}", headers=H)
    finally:
        os.chmod(root, 0o755)
        os.chmod(root / "A", 0o755)


def test_the_dump_is_never_in_place(admin_client):
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        dump_id = dump.id if dump is not None else None
    if dump_id is None:
        pytest.skip("no Dump in the shared test database")
    r = admin_client.patch(f"/api/admin/libraries/{dump_id}", json={"mode": "in_place"}, headers=H)
    assert r.status_code == 400


def test_an_in_place_library_is_no_dump_target(in_place_lib):
    from app.services import organizer

    lib_id, _root = in_place_lib
    with session_scope() as db:
        assert lib_id not in {lib.id for lib in organizer.regular_libraries(db)}


# --- upgrade ---------------------------------------------------------------------------------------------------------

def test_an_upgrade_keeps_every_library_managed(tmp_path):
    """A database made before the mode existed: the column is added, every library is managed, and a scan writes
    sidecars and keeps the app's own folders skipped exactly as before."""
    from tests.test_setup_wizard import run_fresh

    seed = r'''
from app.db import init_engine, create_schema, session_scope
from sqlalchemy import text
init_engine(); create_schema()
with session_scope() as db:
    for col in ("mode", "change_detection", "checked_at"):
        db.execute(text(f"ALTER TABLE libraries DROP COLUMN {col}"))
    db.execute(text("ALTER TABLE trash_items DROP COLUMN hidden"))
    db.execute(text("INSERT INTO libraries (name, path, kind, is_dump, sort_order, enabled, created_at) VALUES "
                    "('Comics', :p, 'comic', 0, 0, 1, '2025-01-01 00:00:00')"), {"p": str(LIB / "Comics")})
    db.execute(text("INSERT INTO libraries (name, path, kind, is_dump, sort_order, enabled, created_at) VALUES "
                    "('Dump', :p, 'comic', 1, 99, 1, '2025-01-01 00:00:00')"), {"p": str(LIB / "Dump")})
    db.execute(text("INSERT INTO users (username, password_hash, is_admin, created_at) VALUES "
                    "('old', 'x', 1, '2025-01-01 00:00:00')"))
import sys
sys.path.insert(0, ''' + repr(str(Path(__file__).resolve().parents[2] / "scripts")) + r''')
from make_sample_library import cbz
cbz(LIB / "Comics" / "Acme" / "Hero" / "Hero 001.cbz", "Hero", 2, (10, 10, 10))
cbz(LIB / "Comics" / "Acme" / "Hero" / "My notes" / "Hidden 001.cbz", "Hidden", 2, (10, 10, 10))
import time as _t
for p in (LIB / "Comics").rglob("*"):
    os.utime(p, (_t.time() - 86400, _t.time() - 86400))
'''
    out = run_fresh(tmp_path, r'''
from app.models import Library, Comic
from app.services import scanner, write_guard
with session_scope() as db:
    result["modes"] = sorted({l.mode for l in db.query(Library).all()})
    lib = db.query(Library).filter(Library.name == "Comics").one()
    scanner.scan_library(db, lib)
    result["comics"] = sorted(c.file_name for c in db.query(Comic).all())
    result["publisher"] = db.query(Comic).first().publisher_name
result["sidecars"] = sorted(p.name for p in (LIB / "Comics").rglob("*.comicvine.json"))
result["allowed"] = write_guard.writes_allowed(LIB / "Comics" / "x")
libs = client.get("/api/setup/status").json()
''', seed=seed)
    assert out["modes"] == ["managed"]
    assert out["comics"] == ["Hero 001.cbz"]  # the app's own "My notes" folder stays skipped in a managed library
    assert out["publisher"] == "Acme"  # the folder still names the publisher there
    assert out["sidecars"] == ["Hero 001.cbz.comicvine.json"]
    assert out["allowed"] is True


def test_a_failed_read_never_opens_the_guard(in_place_lib, monkeypatch):
    _lib_id, root = in_place_lib
    assert not write_guard.writes_allowed(root)  # loaded once
    monkeypatch.setattr(write_guard, "_load", lambda: None)  # the database cannot be read now
    write_guard._state["at"] = 0.0  # the cache is due again
    assert not write_guard.writes_allowed(root)  # the roots known so far still hold
    assert str(write_guard.WriteBlocked(root, "x")) == write_guard.BLOCKED  # a plain reason for the API


def _listing(root: Path) -> dict:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            st = Path(dirpath, name).lstat()
            out[str(Path(dirpath, name).relative_to(root))] = (st.st_size, st.st_mtime_ns)
    st = root.lstat()
    out["."] = (st.st_size, st.st_mtime_ns)
    return out


def test_refused_clicks_answer_a_reason_and_change_nothing(in_place_lib, admin_client, tmp_path):
    lib_id, root = in_place_lib
    _scan(lib_id)
    other = tmp_path / "Managed"
    other.mkdir()
    with session_scope() as db:
        comic = db.scalar(select(Comic).where(Comic.library_id == lib_id).order_by(Comic.id))
        comic.original_name = "Older Name 001.cbz"  # as if renamed once while the library was managed
        comic_id = comic.id
        managed = Library(name=f"Managed {tmp_path.name}", path=str(other), kind="comic")
        db.add(managed)
        db.flush()
        managed_id = managed.id
    before = _listing(root)
    try:
        answers = {
            "restore-name": admin_client.post(f"/api/comics/{comic_id}/restore-name", headers=H),
            "comicinfo": admin_client.post(f"/api/comics/{comic_id}/comicinfo", headers=H),
            "replace": admin_client.put(f"/api/comics/{comic_id}/replace?name=x.cbz", content=b"PK\x03\x04data",
                                        headers=H),
            "move": admin_client.patch(f"/api/comics/{comic_id}", json={"library_id": managed_id}, headers=H),
        }
        for name, r in answers.items():
            if name == "comicinfo" and r.status_code == 200:  # queued: the job skips it (tested in the proof)
                continue
            assert 400 <= r.status_code < 500, (name, r.status_code, r.text)
            detail = str(r.json().get("detail"))
            assert "in-place" in detail or "in place" in detail, (name, detail)
            assert "Errno" not in detail and str(root) not in detail, (name, detail)
        assert _listing(root) == before
        with session_scope() as db:
            assert db.get(Comic, comic_id).library_id == lib_id
    finally:
        with session_scope() as db:
            db.delete(db.get(Library, managed_id))


def test_notes_written_while_managed_are_read_then_edited_into_the_data_folder(admin_client, tmp_path):
    from app.config import get_config

    root = tmp_path / "Switch"
    _aged(make_cbz(root / "S" / "S 001.cbz"))
    with session_scope() as db:
        lib = Library(name=f"Switch {tmp_path.name}", path=str(root), kind="comic")
        db.add(lib)
        db.flush()
        lib_id = lib.id
    write_guard.invalidate()
    try:
        _scan(lib_id)
        with session_scope() as db:
            comic_id = db.scalar(select(Comic.id).where(Comic.library_id == lib_id))
        r = admin_client.put(f"/api/own/comic/{comic_id}/note", json={"text": "written beside", "base": None},
                             headers=H)
        assert r.status_code == 200, r.text
        assert any(p.name == "Note.md" for p in root.rglob("*"))  # managed: next to the file
        r = admin_client.patch(f"/api/admin/libraries/{lib_id}", json={"mode": "in_place"}, headers=H)
        assert r.status_code == 200
        before = _listing(root)
        got = admin_client.get(f"/api/own/comic/{comic_id}", headers=H).json()
        assert got["text"] == "written beside"  # still found where it was
        r = admin_client.put(f"/api/own/comic/{comic_id}/note", json={"text": "edited", "base": got["version"]},
                             headers=H)
        assert r.status_code == 200, r.text
        assert admin_client.get(f"/api/own/comic/{comic_id}", headers=H).json()["text"] == "edited"
        assert (get_config().data_dir / "own" / f"comic-{comic_id}" / "Note.md").read_text() == "edited"
        assert _listing(root) == before  # the old note stays as the user's file, untouched
    finally:
        with session_scope() as db:
            for c in db.scalars(select(Comic).where(Comic.library_id == lib_id)):
                db.delete(c)
            db.delete(db.get(Library, lib_id))
        write_guard.invalidate()


def test_a_file_renamed_outside_keeps_its_metadata(in_place_lib):
    """No sidecar travels with an in-place file: the database is its sidecar. A rename to a meaningless name outside
    the app, and a re-read of a file whose date changed, keep series, number, title, publisher, edits and progress."""
    lib_id, root = in_place_lib
    _scan(lib_id)
    with session_scope() as db:
        comic = db.scalar(select(Comic).where(Comic.library_id == lib_id, Comic.file_name == "Some Series 001.cbz"))
        comic_id = comic.id
        comic.title, comic.publisher_name = "A Title Set By Hand", "Some Publisher"
        comic.locked_fields_json = '["title", "publisher_name"]'
        user = db.scalar(select(User).where(User.username == "inplace-reader"))
        db.add(ReadProgress(user_id=user.id, comic_id=comic_id, page=1))
        before = (comic.series_name, comic.number, comic.title, comic.publisher_name, comic.series_id)
    assert before[0] == "Some Series" and before[1] == "1"
    new = root / "zz" / "scan0042 renamed.cbz"
    new.parent.mkdir()
    os.rename(root / "Some Series" / "Some Series 001.cbz", new)
    _scan(lib_id)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert comic.path == str(new) and not comic.missing
        assert (comic.series_name, comic.number, comic.title, comic.publisher_name, comic.series_id) == before
        assert db.scalar(select(ReadProgress.page).where(ReadProgress.comic_id == comic_id)) == 1
    # the same bytes with a new date (touched, copied back): read again, the stored values stay
    os.utime(new, (time.time() - 3600, time.time() - 3600))
    with session_scope() as db:
        scanner.scan_library(db, db.get(Library, lib_id), force=True)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert (comic.series_name, comic.number, comic.title, comic.publisher_name) == before[:4]


import sys  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))  # the sample file makers


def _media_lib(tmp_path, kind: str, build) -> tuple[int, Path]:
    root = tmp_path / kind
    build(root)
    old = time.time() - 86400
    for p in [root, *root.rglob("*")]:
        os.utime(p, (old, old))
    with session_scope() as db:
        lib = Library(name=f"{kind} {tmp_path.name}", path=str(root), kind=kind, mode="in_place")
        db.add(lib)
        db.flush()
        lib_id = lib.id
    write_guard.invalidate()
    return lib_id, root


def _drop_lib(lib_id: int, model) -> None:
    with session_scope() as db:
        for row in db.scalars(select(model).where(model.library_id == lib_id)):
            db.delete(row)
        db.delete(db.get(Library, lib_id))
    write_guard.invalidate()


def test_course_lessons_and_attachments_hide_and_come_back(tmp_path):
    from app.models import TrashItem, VideoCourse
    from app.services import trash, videos

    def build(root):
        import videofiles

        videofiles.make_video(root / "Course" / "01 Intro.mp4")
        videofiles.make_video(root / "Course" / "02 Next.mp4")
        videofiles.make_video(root / "Course" / "My notes" / "03 Extra.mp4")  # the user's own folder: content here
        (root / "Course" / "Handout.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")

    lib_id, root = _media_lib(tmp_path, "video", build)
    try:
        before = _listing(root)
        with session_scope() as db:
            videos.scan_library(db, db.get(Library, lib_id))
        with session_scope() as db:
            c = db.scalar(select(VideoCourse).where(VideoCourse.library_id == lib_id))
            rels = sorted(x.rel_path for x in c.lessons)
            assert any("My notes" in r for r in rels) and len(rels) == 3, rels
            lesson = next(x for x in c.lessons if x.rel_path.endswith("02 Next.mp4"))
            item = videos.trash_lesson(db, c, lesson)
            assert item.hidden
            att = videos.trash_attachment(db, c, "Handout.pdf")
            assert att.hidden
        with session_scope() as db:
            videos.scan_library(db, db.get(Library, lib_id), force=True)
        with session_scope() as db:
            c = db.scalar(select(VideoCourse).where(VideoCourse.library_id == lib_id))
            assert sorted(x.rel_path for x in c.lessons) == [r for r in rels if not r.endswith("02 Next.mp4")]
            items = list(db.scalars(select(TrashItem).where(TrashItem.video_id == c.id)))
            for it in items:
                with pytest.raises(trash.HiddenKept):
                    trash._delete_item(db, it, "delete forever")
            for it in items:
                trash.restore_item(db, it, commit=True)
        with session_scope() as db:
            c = db.scalar(select(VideoCourse).where(VideoCourse.library_id == lib_id))
            assert sorted(x.rel_path for x in c.lessons) == rels
        assert _listing(root) == before
    finally:
        _drop_lib(lib_id, VideoCourse)


def test_audiobook_walk_takes_the_users_own_folders_in_place(tmp_path):
    from app.models import Audiobook
    from app.services import audiobooks

    def build(root):
        import audiofiles

        audiofiles.make_mp3(root / "Author" / "My notes" / "01.mp3", title="One", album="Notes Book")
        audiofiles.make_mp3(root / "Author" / "Variant covers" / "01.mp3", title="Two", album="Covers Book")

    lib_id, root = _media_lib(tmp_path, "audiobook", build)
    try:
        with session_scope() as db:
            audiobooks.scan_library(db, db.get(Library, lib_id))
            assert db.scalar(select(func_count()).select_from(Audiobook).where(Audiobook.library_id == lib_id)) == 2
    finally:
        _drop_lib(lib_id, Audiobook)


def func_count():
    from sqlalchemy import func

    return func.count()


@pytest.mark.skipif(not __import__("shutil").which("ffprobe"), reason="ffprobe reads the episodes")
def test_podcast_episode_hides_and_comes_back(tmp_path):
    from app.models import Podcast, TrashItem
    from app.services import hidden_media, podcasts, trash

    def build(root):
        import audiofiles

        audiofiles.make_mp3(root / "Show" / "Episode 1.mp3")
        audiofiles.make_mp3(root / "Show" / "Episode 2.mp3")

    lib_id, root = _media_lib(tmp_path, "podcast", build)
    try:
        before = _listing(root)
        with session_scope() as db:
            podcasts.scan_library(db, db.get(Library, lib_id))
        with session_scope() as db:
            p = db.scalar(select(Podcast).where(Podcast.library_id == lib_id))
            assert len(p.episodes) == 2
            e = next(x for x in p.episodes if x.key == "Episode 2")
            item_id = hidden_media.hide_episode(db, p, e.key, e.title).id
        with session_scope() as db:
            podcasts.scan_library(db, db.get(Library, lib_id), force=True)
        with session_scope() as db:
            p = db.scalar(select(Podcast).where(Podcast.library_id == lib_id))
            assert [x.key for x in p.episodes] == ["Episode 1"]
            trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        with session_scope() as db:
            p = db.scalar(select(Podcast).where(Podcast.library_id == lib_id))
            assert sorted(x.key for x in p.episodes) == ["Episode 1", "Episode 2"]
        assert _listing(root) == before
    finally:
        _drop_lib(lib_id, Podcast)


def test_an_all_in_place_install_adds_a_dump_with_its_trash(tmp_path):
    from tests.test_setup_wizard import run_fresh

    out = run_fresh(tmp_path, r'''
(LIB / "Shelf").mkdir(parents=True)
client.post("/api/setup/account", json={"username": "admin", "password": "password123"}, headers=H)
body = {"libraries": [{"kind": "comic", "name": "Shelf", "path": str(LIB / "Shelf"), "enabled": True}],
        "mode": "in_place", "dump_path": "", "trash_path": "", "storage_mode": "all_ssd", "sources": {},
        "watch": {}, "allow_registration": False, "scan_now": False, "language": "en"}
result["finish"] = client.post("/api/setup/finish", json=body, headers=H).status_code
with session_scope() as db:
    result["trash_before"] = settings_store.get_setting(db, "trash_path")
r = client.post("/api/admin/libraries", json={"name": "Dump", "path": str(LIB / "Dump"), "is_dump": True,
                                              "trash_path": str(LIB / "_Trash")}, headers=H)
result["add"] = [r.status_code, r.json()]
r = client.post("/api/admin/libraries", json={"name": "Dump", "path": str(LIB / "Dump2"), "is_dump": True}, headers=H)
result["second"] = r.status_code
with session_scope() as db:
    result["trash_after"] = settings_store.get_setting(db, "trash_path")
result["libraries"] = libraries()
result["folders"] = sorted(p.name for p in LIB.iterdir())
''')
    assert out["finish"] == 200
    assert out["trash_before"].endswith("/data/trash")
    assert out["add"][0] == 200 and out["add"][1]["trash_other_disk"] is None  # one disk here
    assert out["second"] == 400  # one Dump
    assert out["trash_after"] == str(tmp_path / "library" / "_Trash")
    assert [x for x in out["libraries"] if x[3]] == [["Dump", str(tmp_path / "library" / "Dump"), "comic", True]]
    assert out["folders"] == ["Dump", "Shelf", "_Trash"]
