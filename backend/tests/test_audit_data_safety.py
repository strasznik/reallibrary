"""0.73 data-safety checks, each reproduced as a test:

"remove an empty folder" listed the folder twice and unlinked what the second listing showed (a file copied
        in between was deleted); the disk cleanup rmtree'd a folder it judged empty; deleting from the trash held
        only DUMP_LOCK while the fast-lane trash jobs move files into the trash under FILES_LOCK.
A file that moved while its row was not missing yet (an accept killed between the move and its commit, a
        file moved by hand to a library scanned first) got a new row; the old one (edits, progress) went missing.
The "looks unmounted" guard counted trashed rows, so an emptied Dump was skipped (and its audiobooks).
``forget_missing`` at 0 days forgot every missing row; no guard against a vanished share (also not in the
        watcher's ``_mark_gone``).
"""

import os
import shutil
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select, update

from app import jobs, locks, settings_store
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, ReadProgress, TrashItem, User, utcnow
from app.services import disk_cleanup, folders, maintenance, organizer, safe_move, scanner, trash
from tests.test_fast_accept import H, _admin_client, _Ctx
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _race_on_listing(monkeypatch, folder: Path, arrival: Path, *, rglob: bool = False) -> None:
    """The first listing of ``folder`` (iterdir, or rglob below it) returns what was there, then ``arrival`` is
    written: a file copied in at that instant, between the listing and whatever the caller does next."""
    real_iterdir, real_rglob = Path.iterdir, Path.rglob
    done = []

    def arrive():
        if not done:
            done.append(True)
            arrival.write_bytes(b"a new file")

    def fake_iterdir(self):
        entries = list(real_iterdir(self))
        if self == folder:
            arrive()
        return iter(entries)

    def fake_rglob(self, pattern):
        entries = list(real_rglob(self, pattern))
        if self == folder or folder in self.parents or self in folder.parents:
            arrive()
        return iter(entries)

    monkeypatch.setattr(Path, "iterdir", fake_iterdir)
    if rglob:
        monkeypatch.setattr(Path, "rglob", fake_rglob)


# --- removing folders and deleting from the trash -----------------------------------------------------------------

def test_accept_folder_removal_keeps_a_file_copied_in_meanwhile(libs, monkeypatch):  # noqa: F811
    folder = libs / "Dump" / "Race Series"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".DS_Store").write_bytes(b"junk")
    arrival = folder / "Race Series 002.cbz"
    _race_on_listing(monkeypatch, folder, arrival)
    with session_scope() as db:
        organizer._remove_empty_parents(db, folder)
    monkeypatch.undo()
    assert arrival.exists() and arrival.read_bytes() == b"a new file"
    assert folder.is_dir()
    shutil.rmtree(folder)


def test_accept_folder_removal_still_removes_an_empty_folder(libs):  # noqa: F811
    folder = libs / "Dump" / "Done Series" / "Vol 1"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Thumbs.db").write_bytes(b"junk")
    with session_scope() as db:
        organizer._remove_empty_parents(db, folder)
    assert not (libs / "Dump" / "Done Series").exists() and (libs / "Dump").is_dir()


def test_trash_folder_removal_keeps_a_file_trashed_in_meanwhile(tmp_path, monkeypatch):
    root = tmp_path / "_Trash"
    folder = root / "Comics" / "Pub" / "Series"
    folder.mkdir(parents=True)
    (folder / ".DS_Store").write_bytes(b"junk")
    arrival = folder / "Series 003.cbz"
    _race_on_listing(monkeypatch, folder, arrival)
    trash._remove_empty_dirs(folder, root)
    monkeypatch.undo()
    assert arrival.exists() and folder.is_dir()
    trash._remove_empty_dirs(folder, root)  # nothing changed meanwhile: a folder with a file stays
    assert arrival.exists()
    arrival.unlink()
    trash._remove_empty_dirs(folder, root)
    assert not (root / "Comics").exists() and root.is_dir()


def test_disk_cleanup_never_rmtrees_a_folder_judged_empty(tmp_path, monkeypatch):
    comics = tmp_path / "collection" / "Comics"
    top = comics / "Gone"
    sub = top / "Series"
    sub.mkdir(parents=True)
    (sub / "Thumbs.db").write_bytes(b"junk")
    own = [Library(name="Comics", path=str(comics), kind="comic", is_dump=False, enabled=True)]
    monkeypatch.setattr(disk_cleanup, "_libraries", lambda db: own)
    monkeypatch.setattr(disk_cleanup, "_skip_dirs", lambda db: set())
    from app.services import reorganize

    monkeypatch.setattr(reorganize, "plan", lambda db, *a, **kw: [])
    arrival = sub / "Series 001.cbz"
    real_scan = disk_cleanup.scan

    def scan_then_race(db, now=None):
        found = real_scan(db, now)
        assert found["empty"] == [top]
        _race_on_listing(monkeypatch, sub, arrival, rglob=True)  # the file arrives after the folder is checked
        return found

    monkeypatch.setattr(disk_cleanup, "scan", scan_then_race)
    with session_scope() as db:
        result = disk_cleanup.run(db)
    monkeypatch.undo()
    assert arrival.exists() and arrival.read_bytes() == b"a new file"
    assert result["folders"] == 0


def test_remove_empty_tree_removes_a_junk_only_branch(tmp_path):
    top = tmp_path / "lib" / "A"
    (top / "B" / "C").mkdir(parents=True)
    (top / "B" / ".DS_Store").write_bytes(b"x")
    (top / "desktop.ini").write_bytes(b"x")
    assert folders.remove_empty_tree(top)
    assert not top.exists()
    keep = tmp_path / "lib" / "K"
    (keep / "Sub").mkdir(parents=True)
    (keep / "Sub" / "real.cbz").write_bytes(b"x")
    assert not folders.remove_empty_tree(keep)
    assert (keep / "Sub" / "real.cbz").exists()


def _trash_item(libs: Path, name: str) -> tuple[int, Path]:
    path = make_cbz(libs / "Comics" / "Lock Pub" / name / f"{name} 001.cbz")
    with session_scope() as db:
        item = trash.move_to_trash(db, import_file(db, path))
        return item.id, Path(item.trash_path)


def _hold_files_lock():
    held, release = threading.Event(), threading.Event()

    def holder():
        with locks.FILES_LOCK:  # a fast-lane trash job moving files into the trash
            held.set()
            release.wait(10)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert held.wait(5)
    return release, thread


def test_trash_delete_and_empty_wait_for_files_lock(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(locks, "FILES_REQUEST_WAIT", 0.2)
    item_id, trash_file = _trash_item(libs, "Locked Delete")
    client = _admin_client(app)
    release, thread = _hold_files_lock()
    try:
        res = client.delete(f"/api/trash/{item_id}", headers=H)
        assert res.status_code == 409, res.text
        assert trash_file.exists()
        res = client.post("/api/trash/empty", headers=H)
        assert res.status_code == 409, res.text
        assert trash_file.exists()
        with session_scope() as db:
            assert db.get(TrashItem, item_id) is not None
    finally:
        release.set()
        thread.join(5)
    res = client.delete(f"/api/trash/{item_id}", headers=H)
    assert res.status_code == 200, res.text
    assert not trash_file.exists()
    client.__exit__(None, None, None)


# --- a file that moved before its row went missing ----------------------------------------------------------------

@pytest.fixture
def own_libs(tmp_path):
    """Libraries of this test only (scan_library sees only their folders); rows and libraries go at the end."""
    made: list[int] = []

    def make(name: str, *, is_dump: bool = False, kind: str = "comic") -> Library:
        folder = tmp_path / name
        folder.mkdir(parents=True, exist_ok=True)
        with session_scope() as db:
            lib = Library(name=f"ds-{name}-{tmp_path.name}", path=str(folder), kind=kind, is_dump=is_dump,
                          enabled=True, sort_order=900 + len(made))
            db.add(lib)
            db.flush()
            made.append(lib.id)
            db.expunge(lib)
            return lib

    yield make
    with session_scope() as db:
        ids = list(db.scalars(select(Comic.id).where(Comic.library_id.in_(made))))
        if ids:
            db.execute(delete(ReadProgress).where(ReadProgress.comic_id.in_(ids)))
            db.execute(delete(Comic).where(Comic.id.in_(ids)))
        db.execute(delete(Library).where(Library.id.in_(made)))


def _scan(lib_id: int) -> dict:
    with session_scope() as db:
        return scanner.scan_library(db, db.get(Library, lib_id))


def _progress(comic_id: int, page: int = 5) -> None:
    with session_scope() as db:
        user = db.scalar(select(User).limit(1))
        db.add(ReadProgress(user_id=user.id, comic_id=comic_id, page=page))


class _Killed(BaseException):
    """The process stopped (a container stop or a deploy): no except clause runs, nothing is committed."""


def test_accept_killed_after_the_move_keeps_the_row(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    src = make_cbz(libs / "Dump" / "Killed" / "Killed Accept 001.cbz")
    with session_scope() as db:
        comic = import_file(db, src)
        organizer.ensure_full_hash(comic)
        comic.title = "The user's title"  # a manual edit: the field is locked
        comic.locked_fields_json = '["title"]'
        item = organizer.propose(db, comic)
        organizer.update_item(db, item, {"publisher": "Kill Pub", "series": "Killed Accept"})
        db.flush()
        comic_id, item_id, dest = comic.id, item.id, Path(item.dest_path)
    _progress(comic_id)

    def killed(*_a, **_kw):
        raise _Killed

    monkeypatch.setattr(safe_move, "move_sidecar", killed)  # right after move_file, before the checkpoint commit
    with pytest.raises(_Killed):
        with session_scope() as db:
            organizer.apply_item(db, db.get(OrganizeItem, item_id))
    monkeypatch.undo()
    assert dest.exists() and not src.exists()
    with session_scope() as db:
        row = db.get(Comic, comic_id)
        assert row.path == str(src) and not row.missing  # the database never learned of the move
        comics = db.scalar(select(Library).where(Library.name == "Comics"))
        # a full scan reads the libraries before the Dump: the moved file is met first in Comics
        found = scanner.process_file(db, comics, dest, dest.stat())
        found_id = found.id
    with session_scope() as db:
        assert found_id == comic_id
        row = db.get(Comic, comic_id)
        assert row.path == str(dest) and not row.missing and row.title == "The user's title"
        assert db.scalar(select(ReadProgress.page).where(ReadProgress.comic_id == comic_id)) == 5
        assert list(db.scalars(select(Comic.id).where(Comic.path == str(dest)))) == [comic_id]
        dump = organizer.dump_library(db)
        scanner.scan_paths(db, [dump, comics], [src])  # the Dump's side of the scan: nothing left to mark missing
        assert not db.get(Comic, comic_id).missing


def test_file_moved_by_hand_to_a_library_scanned_first_keeps_its_row(own_libs):
    comics, manga = own_libs("Comics"), own_libs("Manga")  # Comics is scanned first
    old = make_cbz(Path(manga.path) / "Moved" / "Moved by Hand 001.cbz")
    make_cbz(Path(manga.path) / "Stays" / "Stays 001.cbz")
    _scan(manga.id)
    with session_scope() as db:
        comic_id = db.scalar(select(Comic.id).where(Comic.path == str(old)))
    _progress(comic_id, 7)
    new = Path(comics.path) / "Moved" / "Moved by Hand 001.cbz"
    new.parent.mkdir(parents=True)
    os.rename(old, new)
    _scan(comics.id)
    _scan(manga.id)
    with session_scope() as db:
        row = db.get(Comic, comic_id)
        assert row.path == str(new) and row.library_id == comics.id and not row.missing
        assert db.scalar(select(ReadProgress.page).where(ReadProgress.comic_id == comic_id)) == 7
        assert db.scalar(select(Comic.id).where(Comic.path == str(old))) is None


def test_a_copy_never_takes_the_row_of_a_file_still_there(own_libs):
    comics, manga = own_libs("Comics"), own_libs("Manga")
    original = make_cbz(Path(manga.path) / "Twin" / "Twin 001.cbz")
    _scan(manga.id)
    copy = Path(comics.path) / "Twin" / "Twin 001.cbz"
    copy.parent.mkdir(parents=True)
    shutil.copy2(original, copy)
    _scan(comics.id)
    with session_scope() as db:
        rows = {c.path: c for c in db.scalars(select(Comic).where(Comic.path.in_([str(original), str(copy)])))}
        assert set(rows) == {str(original), str(copy)} and not any(c.missing for c in rows.values())


def test_a_vanished_share_keeps_its_rows(own_libs, tmp_path):
    comics, manga = own_libs("Comics"), own_libs("Manga")
    files = [make_cbz(Path(manga.path) / "Many" / f"Many {n:03d}.cbz") for n in range(12)]
    _scan(manga.id)
    with session_scope() as db:
        ids = {str(p): db.scalar(select(Comic.id).where(Comic.path == str(p))) for p in files}
    away = tmp_path / "unmounted"
    os.rename(manga.path, away)  # the share is gone: an empty mount point is left
    Path(manga.path).mkdir()
    copy = Path(comics.path) / "Many 000.cbz"  # an identical copy elsewhere must not take the row
    shutil.copy2(away / "Many" / "Many 000.cbz", copy)
    _scan(comics.id)
    assert _scan(manga.id).get("skipped")
    with session_scope() as db:
        for path, comic_id in ids.items():
            row = db.get(Comic, comic_id)
            assert row.path == path and not row.missing and row.library_id == manga.id
        assert db.scalar(select(Comic.library_id).where(Comic.path == str(copy))) == comics.id


# --- the "looks unmounted" guard ----------------------------------------------------------------------------------

def _rows(lib_id: int, root: Path, count: int, **flags) -> list[int]:
    with session_scope() as db:
        made = [Comic(path=str(root / f"row {n:03d}.cbz"), file_name=f"row {n:03d}.cbz", file_ext="cbz",
                      library_id=lib_id, added_at=utcnow(), **flags) for n in range(count)]
        db.add_all(made)
        db.flush()
        return [c.id for c in made]


def test_trashed_rows_do_not_make_an_empty_dump_look_unmounted(own_libs, monkeypatch):
    dump = own_libs("Dump", is_dump=True)
    _rows(dump.id, Path("/elsewhere/_Trash"), 12, trashed=True, missing=True)
    (Path(dump.path) / "Audiobooks" / "Author" / "Book").mkdir(parents=True)
    called = []
    monkeypatch.setattr(scanner.audiobooks, "scan_dump", lambda db, lib, progress=None: (
        called.append(lib.id), {"new_or_changed": 1})[1])
    stats = _scan(dump.id)
    assert not stats.get("skipped") and called == [dump.id]


def test_dump_audiobooks_scanned_when_the_comic_part_looks_unmounted(own_libs, monkeypatch):
    dump = own_libs("Dump", is_dump=True)
    _rows(dump.id, Path(dump.path) / "gone", 12)  # live rows, their files gone
    called = []
    monkeypatch.setattr(scanner.audiobooks, "scan_dump", lambda db, lib, progress=None: (
        called.append(lib.id), {"new_or_changed": 0})[1])
    assert _scan(dump.id).get("skipped") and called == []  # an empty mount point: nothing is scanned
    (Path(dump.path) / "Audiobooks").mkdir()  # the share is there: only the comic files are gone
    _scan(dump.id)
    assert called == [dump.id]


# --- forget_missing and a vanished share --------------------------------------------------------------------------

def _set_days(days: int) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, "forget_missing_after_days", days)


def test_forget_missing_job_does_nothing_at_zero_days(own_libs):
    lib = own_libs("Comics")
    [comic_id] = _rows(lib.id, Path(lib.path), 1, missing=True)  # missing since a second ago
    _progress(comic_id)
    _set_days(0)
    try:
        msg = jobs.HANDLERS["forget_missing"](_Ctx(), {})
    finally:
        _set_days(0)
    assert msg.startswith("Not run")
    with session_scope() as db:
        assert db.get(Comic, comic_id) is not None
        assert maintenance.forget_missing_auto(db, 0) == (0, [])
        assert db.get(Comic, comic_id) is not None


def _age(ids: list[int], days: int) -> None:
    with session_scope() as db:
        db.execute(update(Comic).where(Comic.id.in_(ids)).values(updated_at=utcnow() - timedelta(days=days)))


def test_forget_missing_job_refuses_a_mass_missing_library(own_libs):
    vanished, normal = own_libs("Vanished"), own_libs("Normal")
    gone = _rows(vanished.id, Path(vanished.path), 60, missing=True)
    _age(gone, 40)
    _rows(normal.id, Path(normal.path) / "live", 30)
    deleted = _rows(normal.id, Path(normal.path) / "deleted", 3, missing=True)
    _age(deleted, 40)
    _set_days(30)
    try:
        msg = jobs.HANDLERS["forget_missing"](_Ctx(), {})
    finally:
        _set_days(0)
    assert vanished.name in msg and "Forget missing files" in msg
    with session_scope() as db:
        assert all(db.get(Comic, i) is not None for i in gone)
        assert all(db.get(Comic, i) is None for i in deleted)
        # the manual action (Admin -> Forget missing, with its confirmation) still removes them
        assert maintenance.forget_missing(db, comic_ids=gone) == 60


def test_watcher_never_marks_a_vanished_share_missing(own_libs, tmp_path):
    lib = own_libs("Comics")
    files = [make_cbz(Path(lib.path) / "W" / f"W {n:03d}.cbz") for n in range(12)]
    _scan(lib.id)
    os.rename(lib.path, tmp_path / "away")
    Path(lib.path).mkdir()
    with session_scope() as db:
        library = db.get(Library, lib.id)
        stats = scanner.scan_paths(db, [library], [Path(lib.path) / "W", files[0]])
        assert stats["missing"] == 0
        assert not any(c.missing for c in db.scalars(select(Comic).where(Comic.library_id == lib.id)))
    shutil.rmtree(lib.path)
    os.rename(tmp_path / "away", lib.path)
    files[0].unlink()  # mounted: a file deleted by hand still goes missing
    with session_scope() as db:
        library = db.get(Library, lib.id)
        assert scanner.scan_paths(db, [library], [files[0]])["missing"] == 1


def test_a_file_name_at_the_limit_gets_its_sidecar_and_notes(tmp_path):
    """240 bytes is the longest name of a comic that leaves room for its sidecar's name; the working file the sidecar
    is written through has to fit as well."""
    from app.models import Comic
    from app.services import atomic, sidecar

    name = "Zażółć" + "x" * (240 - len("Zażółć.cbz".encode())) + ".cbz"
    comic = Comic(path=str(tmp_path / name), file_name=name, file_ext=".cbz", series_name="Long", format="issue")
    assert sidecar.write(comic, "comic") and sidecar.read(comic.path)["series"]
    longest = tmp_path / ("y" * 255)
    atomic.write_bytes(longest, b"note")
    assert longest.read_bytes() == b"note"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([name + ".comicvine.json", longest.name])
