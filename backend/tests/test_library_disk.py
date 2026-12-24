"""A library whose disk is not there (an empty mount point, another folder, none): nothing is written to it, none of
its items is taken for missing, the start of the app makes no folder in its place; a new library still works, and an
admin can say that a folder without its old files is right (services/library_disk.py). Made-up names only."""

import json
import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, update

from app import jobs, main
from app.db import session_scope
from app.models import Audiobook, Comic, Job, Library, OrganizeItem, Podcast, TrashItem, VideoCourse
from app.services import audiobooks, health, library_disk, organizer, podcasts, scanner, trash, videos
from tests.test_ai_providers import Ctx
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


class Shelf:
    """A library of its own on a "disk" that can be taken away: its folder is swapped for an empty one."""

    def __init__(self, root: Path, kind: str = "comic", files: int = 4):
        self.root, self.kept = root, root.with_name(root.name + " (disk)")
        root.mkdir(parents=True)
        for i in range(files):
            make_cbz(root / "Pub" / "Lamplight (2001)" / f"Lamplight {i + 1:03} (2001).cbz")
        with session_scope() as db:
            db.add(lib := Library(name=root.name, path=str(root), kind=kind, sort_order=80))
            db.flush()
            self.id = lib.id
        self.scan()

    def unmount(self, *, folder: bool = True) -> None:
        self.root.rename(self.kept)
        if folder:
            self.root.mkdir()

    def mount(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        self.kept.rename(self.root)

    def scan(self) -> dict:
        with session_scope() as db:
            return scanner.scan_library(db, db.get(Library, self.id))

    def missing(self) -> int:
        with session_scope() as db:
            return db.scalar(select(func.count(Comic.id)).where(Comic.library_id == self.id, Comic.missing))

    def written(self) -> list[str]:
        """What lies in the folder of a library whose disk is away."""
        return [p.name for p in self.root.rglob("*")] if self.root.is_dir() else []


@pytest.fixture
def shelf(libs):  # noqa: F811
    made = []

    def make(name: str, **kw) -> Shelf:
        made.append(Shelf(libs / name, **kw))
        return made[-1]

    yield make
    with session_scope() as db:
        for s in made:
            db.execute(update(Comic).where(Comic.library_id == s.id).values(book_id=None, series_id=None))
            db.execute(delete(Audiobook).where(Audiobook.library_id == s.id))
            ids = select(Comic.id).where(Comic.library_id == s.id)
            db.execute(delete(OrganizeItem).where(OrganizeItem.comic_id.in_(ids)))
            db.execute(delete(TrashItem).where(TrashItem.comic_id.in_(ids)))
            db.execute(delete(Comic).where(Comic.library_id == s.id))
            db.delete(db.get(Library, s.id))
            for folder in (s.root, s.kept):
                shutil.rmtree(folder, ignore_errors=True)


def _dump_item(libs: Path, name: str, library_id: int) -> tuple[int, Path]:  # noqa: F811
    path = make_cbz(libs / "Dump" / "Away" / f"{name} 001 (2005).cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        organizer.ensure_full_hash(comic)
        item = organizer.propose(db, comic)
        organizer.update_item(db, item, {"publisher": "Pub", "series": name, "library_id": library_id})
        item.status = "queued"
        return item.id, path


@pytest.mark.parametrize("folder", [True, False])
def test_an_accept_waits_for_the_disk(libs, shelf, folder):  # noqa: F811
    s = shelf(f"Away accept {folder}")
    item_id, path = _dump_item(libs, "Tidewatch", s.id)
    s.unmount(folder=folder)
    jobs.HANDLERS["dump_apply"](Ctx(), {"item_ids": [item_id]})
    assert path.is_file() and s.written() == [] and s.root.exists() is folder
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert item.status != "applied" and item.message == library_disk.REASON
    assert s.missing() == 0
    s.mount()
    with session_scope() as db:  # the disk is back: nothing to repair, the same accept works
        item = db.get(OrganizeItem, item_id)
        organizer.apply_item(db, item)
        assert item.status == "applied" and not path.exists()
        assert Path(db.get(Comic, item.comic_id).path).is_relative_to(s.root)


@pytest.mark.parametrize("folder", [True, False])
def test_a_scan_of_an_empty_mount_point_marks_nothing_missing(shelf, folder):
    s = shelf(f"Away scan {folder}")
    s.unmount(folder=folder)
    assert s.scan()["skipped"] and s.missing() == 0
    with session_scope() as db:  # the watcher saw every file go
        gone = [Path(p) for p in db.scalars(select(Comic.path).where(Comic.library_id == s.id))]
        assert scanner.scan_paths(db, list(db.scalars(select(Library))), gone)["missing"] == 0
    assert s.missing() == 0
    s.mount()
    stats = s.scan()
    assert stats["seen"] == 4 and not stats.get("skipped") and s.missing() == 0


def test_a_disk_that_goes_away_during_the_scan(shelf, monkeypatch):
    s = shelf("Away during")
    real = scanner.library_files

    def walk(*a, **kw):
        found = list(real(*a, **kw))
        s.unmount()
        return found[:1]

    monkeypatch.setattr(scanner, "library_files", walk)
    assert s.scan()["skipped"] and s.missing() == 0


@pytest.mark.parametrize("folder", [True, False])
def test_the_start_makes_no_folder_in_place_of_a_disk(shelf, folder):
    s = shelf(f"Away start {folder}")
    s.unmount(folder=folder)
    main.bootstrap()
    assert s.root.exists() is folder and s.written() == []
    assert s.scan()["skipped"] and s.missing() == 0


def test_a_new_library_gets_its_folder_at_the_start(shelf):
    s = shelf("Away new", files=0)
    s.root.rmdir()
    main.bootstrap()
    assert s.root.is_dir()
    make_cbz(s.root / "Pub" / "Firstlight" / "Firstlight 001.cbz")
    assert s.scan()["new_or_changed"] == 1
    with session_scope() as db:
        assert db.get(Library, s.id).folder_ino == library_disk.folder_ino(s.root)


def test_files_deleted_by_the_user_are_missing(shelf):
    s = shelf("Away emptied")
    shutil.rmtree(s.root / "Pub")  # the same folder, only emptied: no disk went away
    assert not s.scan().get("skipped") and s.missing() == 4


def test_the_admin_confirms_a_replaced_folder(shelf):
    from app.main import app

    s = shelf("Away replaced")
    s.unmount()
    make_cbz(s.root / "Pub" / "Newcomer" / "Newcomer 001.cbz")
    with session_scope() as db:
        check = next(c for c in health.run_checks(db) if c["key"] == f"lib_{s.id}")
        assert check["status"] == "error" and check["note"] == library_disk.AWAY_NOTE
    client = _client(app, "disk-admin", admin=True)
    row = next(r for r in client.get("/api/admin/libraries").json() if r["id"] == s.id)
    assert row["disk"] == "away"
    job_id = client.post(f"/api/admin/libraries/{s.id}/accept-folder", headers=H).json()["job_id"]
    with session_scope() as db:
        params = json.loads(db.get(Job, job_id).params_json)
        db.delete(db.get(Job, job_id))
    message = jobs.HANDLERS["scan"](Ctx(), params)
    assert "missing: 4" in message and "Skipped" not in message and s.missing() == 4
    with session_scope() as db:
        assert library_disk.state(db, db.get(Library, s.id)) == "here"
        assert db.scalar(select(func.count(Comic.id)).where(Comic.library_id == s.id, Comic.missing.is_(False))) == 1


def test_many_files_gone_from_the_same_folder_wait_for_the_admin(shelf):
    """Disks mounted inside the library's folder: the folder stays the same, none of its files is there."""
    s = shelf("Away inside", files=library_disk.FEW_KNOWN + 1)
    (s.root / "Pub").rename(s.root.with_name("inside kept"))
    (s.root / "Pub").mkdir()
    assert s.scan()["skipped"] and s.missing() == 0
    with session_scope() as db:
        assert library_disk.state(db, db.get(Library, s.id)) == "no_files"
        assert library_disk.accept_folder(db, db.get(Library, s.id)) == library_disk.FEW_KNOWN + 1
    assert not s.scan().get("skipped")
    shutil.rmtree(s.root.with_name("inside kept"))


def test_a_restore_waits_in_the_trash_for_its_disk(libs, shelf):  # noqa: F811
    s = shelf("Away restore")
    with session_scope() as db:
        comic = db.scalar(select(Comic).where(Comic.library_id == s.id).order_by(Comic.id))
        item = trash.move_to_trash(db, comic)
        db.flush()
        item_id, kept = item.id, Path(item.trash_path)
    s.unmount(folder=False)
    with session_scope() as db, pytest.raises(library_disk.LibraryAway):
        trash.restore_item(db, db.get(TrashItem, item_id))
    assert kept.is_file() and not s.root.exists()
    s.mount()
    with session_scope() as db:
        assert Path(trash.restore_item(db, db.get(TrashItem, item_id)).path).is_relative_to(s.root)


def test_notes_and_uploads_are_refused_with_the_reason(shelf):
    from app.main import app

    s = shelf("Away notes")
    client = _client(app, "disk-admin", admin=True)
    with session_scope() as db:
        comic_id = db.scalar(select(Comic.id).where(Comic.library_id == s.id))
    s.unmount()
    r = client.put(f"/api/comics/{comic_id}/replace", params={"name": "x.cbz"}, content=b"PK", headers=H)
    assert r.status_code == 409 and r.json()["detail"] == library_disk.REASON
    with pytest.raises(library_disk.LibraryAway):
        from app.services.atomic import write_bytes

        write_bytes(s.root / "note.md", b"x")
    assert s.written() == []


def test_audiobooks_of_a_disk_that_is_away_stay(shelf):
    s = shelf("Away audio", kind="audiobook", files=0)
    for n in (1, 2):
        folder = s.root / "Author" / f"Tide {n}"
        folder.mkdir(parents=True)
        (folder / "01.mp3").write_bytes(b"ID3" + os.urandom(200))
    assert s.scan()["new_or_changed"] == 2
    s.unmount()
    assert s.scan()["skipped"]
    with session_scope() as db:
        from app.services import audiobooks

        out = audiobooks.scan_paths(db, list(db.scalars(select(Library))), [s.root / "Author" / "Tide 1"])
        assert out["missing"] == 0
        assert db.scalars(select(Audiobook.missing).where(Audiobook.library_id == s.id)).all() == [False, False]


def test_reading_a_file_again_never_takes_it_for_missing(shelf):
    s = shelf("Away again", files=2)
    with session_scope() as db:
        first, second = db.scalars(select(Comic).where(Comic.library_id == s.id).order_by(Comic.path)).all()
        first.error, first.read_stamp, ids = "Cannot read it", "1:1", (first.id, second.id)
    s.unmount()
    ctx = Ctx()
    jobs.HANDLERS["read_retry"](ctx, {"comic_ids": [ids[0]]})
    assert ctx.failed == [(ids[0], library_disk.REASON)]
    with pytest.raises(library_disk.LibraryAway):
        jobs.HANDLERS["refresh_comic"](ctx, {"comic_id": ids[1]})
    assert s.missing() == 0


@pytest.mark.parametrize("media, model", [(audiobooks, Audiobook), (videos, VideoCourse), (podcasts, Podcast)])
def test_the_dumps_media_folders_are_not_taken_for_deleted(shelf, media, model):
    """The watcher reports the Dump's Audiobooks folder gone together with its disk."""
    s = shelf(f"Away dump {model.__name__}")
    with session_scope() as db:
        db.get(Library, s.id).is_dump = True
        db.add(row := model(library_id=s.id, path=str(s.root / "Inbox" / "Slow Tide"), title="Slow Tide"))
        db.flush()
        row_id = row.id
    s.unmount()
    try:
        with session_scope() as db:
            assert media.scan_dump(db, db.get(Library, s.id))["skipped"]
            assert not db.get(model, row_id).missing
    finally:
        s.mount()
        with session_scope() as db:
            db.get(Library, s.id).is_dump = False
            db.delete(db.get(model, row_id))
