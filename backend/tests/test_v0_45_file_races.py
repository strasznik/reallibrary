"""0.45: files must never end up in limbo when a trash, a tidy-up, a conversion,
a restore or "Empty trash" meet. Real threads where the race is between threads. Made-up names only."""

import threading
from pathlib import Path

from fastapi.responses import JSONResponse
from sqlalchemy import select

from app import jobs, locks
from app.api import comics as comics_api
from app.db import session_scope
from app.models import Comic, Job, TrashItem, User
from app.services import bulk_trash, reorganize, safe_move
from tests.test_fast_accept import _finish
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _shelf_comic(libs, folder: str, name: str, **fields) -> int:  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / folder / name))
        for k, v in fields.items():
            setattr(c, k, v)
        db.commit()
        return c.id


class _TidyUp(threading.Thread):
    """A tidy-up (reorganize_folders, as the main lane runs it: FILES_LOCK and DUMP_LOCK for the whole job) that
    stops between its move_file and its commit until ``go`` is set."""

    def __init__(self, comic_id: int, monkeypatch):
        super().__init__(daemon=True)
        self.comic_id = comic_id
        self.moved, self.go, self.out, self.error = threading.Event(), threading.Event(), None, None
        real_plan, real_move = reorganize.plan, safe_move.move_file

        def plan(db, library_id=None):
            return [i for i in real_plan(db, library_id) if i["comic_id"] == comic_id]

        def move_file(*a, **kw):
            dest = real_move(*a, **kw)
            if threading.current_thread() is self:
                self.moved.set()
                self.go.wait(10)
            return dest

        monkeypatch.setattr(reorganize, "plan", plan)
        monkeypatch.setattr(safe_move, "move_file", move_file)

    def run(self):
        try:
            with locks.FILES_LOCK, locks.DUMP_LOCK, session_scope() as db:
                self.out = reorganize.apply(db)
        except BaseException as exc:  # noqa: BLE001 - reported by the test
            self.error = exc


def test_a_trash_between_a_tidy_ups_move_and_its_commit_is_queued(libs, monkeypatch):  # noqa: F811
    cid = _shelf_comic(libs, "Race Shelf", "Race Tidy 001.cbz", series_name="Race Tidy", publisher_name="Race Press")
    other = _shelf_comic(libs, "Race Shelf", "Race Tidy 002.cbz", series_name="Race Tidy",
                         publisher_name="Race Press")
    with session_scope() as db:
        before = Path(db.get(Comic, cid).path)
        user = db.scalar(select(User))
    tidy = _TidyUp(cid, monkeypatch)
    tidy.start()
    queued: list[int] = []
    try:
        assert tidy.moved.wait(10)  # the file is at its new place, the database does not know yet
        assert not before.exists()
        with session_scope() as db:  # the single "Move to trash" button
            res = comics_api.trash(cid, with_files=False, db=db, user=user)
        assert isinstance(res, JSONResponse) and res.status_code == 202
        with session_scope() as db:  # the selection's "Move to trash" (a few comics: inline)
            out = bulk_trash.trash_many(db, [other], with_files=True, by="u")
        assert out["trashed"] == 0 and out["job_id"] and out["queued_files"] == 1
        with session_scope() as db:
            queued = [j.id for j in db.scalars(select(Job).where(Job.type == "trash_comics",
                                                                   Job.status == "queued"))]
            assert db.get(Comic, cid).trashed is False  # nothing moved under the tidy-up
            assert db.scalar(select(TrashItem.id).where(TrashItem.comic_id.in_([cid, other]))) is None
    finally:
        tidy.go.set()
        tidy.join(10)
    assert tidy.error is None and tidy.out["moved"] == 1
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert not c.trashed and Path(c.path).is_file() and Path(c.path) != before  # where the database says
    with session_scope() as db:  # the queued job does the trash once the tidy-up is done
        msg = jobs.HANDLERS["trash_comics"](_Ctx(), {"comic_ids": [cid], "with_files": False, "by": "u"})
        c = db.get(Comic, cid)
        item = db.scalar(select(TrashItem).where(TrashItem.comic_id == cid))
        assert "Moved 1" in msg and c.trashed and item is not None and Path(item.trash_path).is_file()
    _finish(*queued)


def test_a_library_trash_from_a_request_waits_for_a_replace_holding_the_dump(libs, monkeypatch):  # noqa: F811
    """A replace or a conversion swaps the file under DUMP_LOCK: a library trash from a request does not move it
    meanwhile; after OWNER_INLINE_WAIT it is queued as a job."""
    monkeypatch.setattr(locks, "OWNER_INLINE_WAIT", 0.2)
    cid = _shelf_comic(libs, "Race Swap", "Race Swap 001.cbz")
    held, release = threading.Event(), threading.Event()

    def replace():
        with locks.DUMP_LOCK:
            held.set()
            release.wait(10)

    t = threading.Thread(target=replace, daemon=True)
    t.start()
    queued = []
    try:
        assert held.wait(5)
        with session_scope() as db:
            res = comics_api.trash(cid, with_files=False, db=db, user=db.scalar(select(User)))
            assert res.status_code == 202 and db.get(Comic, cid).trashed is False
            queued = [j.id for j in db.scalars(select(Job).where(Job.type == "trash_comics", Job.status == "queued"))]
            assert queued
    finally:
        release.set()
        t.join(5)
        _finish(*queued)
    with session_scope() as db:  # with the Dump free, the button trashes at once again
        res = comics_api.trash(cid, with_files=False, db=db, user=db.scalar(select(User)))
        assert res["ok"] and res["trash_id"] and db.get(Comic, cid).trashed


class _Ctx:
    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        raise AssertionError((item_id, error))


def test_inline_delete_selected_on_duplicates_is_queued_while_files_move(libs):  # noqa: F811
    from app.api import manage
    from tests.test_duplicates_bulk import _group

    with session_scope() as db:
        group, (keep, drop) = _group(db, libs, "Racefrog")
    held, release = threading.Event(), threading.Event()

    def tidy():
        with locks.FILES_LOCK:
            held.set()
            release.wait(10)

    t = threading.Thread(target=tidy, daemon=True)
    t.start()
    job_id = None
    try:
        assert held.wait(5)
        with session_scope() as db:
            out = manage.trash_selected_duplicates(manage.TrashSelectedIn(groups=[{"group_id": group,
                                                                                   "comic_ids": [drop]}]),
                                                   db=db, user=db.scalar(select(User)))
            job_id = out["job_id"]
            assert out["queued"] == 1 and db.get(Comic, drop).trashed is False
            assert db.get(Job, job_id).type == "trash_duplicates"
    finally:
        release.set()
        t.join(5)
        if job_id:
            _finish(job_id)


def _cb7(libs, folder: str, name: str) -> Path:  # noqa: F811
    import io

    import py7zr
    from PIL import Image

    path = libs / "Comics" / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(path, "w") as zf:
        for i in range(3):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (20, 20 + i * 40, 20)).save(buf, "JPEG")
            zf.writestr(buf.getvalue(), f"{i:03d}.jpg")
    return path


def test_a_trash_during_a_conversion_stops_the_swap(libs, monkeypatch):  # noqa: F811
    """The conversion takes a while; a user trashes the comic meanwhile (another thread). The swap must not
    happen: the trash item keeps the original, no CBZ appears in the library, the row stays trashed."""
    import pytest

    from app.services import comicinfo_writer
    from app.services.comicinfo_writer import WriteError, convert_to_cbz

    path = _cb7(libs, "Race Convert", "Race Convert 001.cb7")
    with session_scope() as db:
        cid = import_file(db, path).id
    real_verify = comicinfo_writer.verify_conversion

    def verify_then_trash(*a, **kw):
        real_verify(*a, **kw)
        t = threading.Thread(target=_trash_in_own_session, args=(cid,))
        t.start()
        t.join(10)

    monkeypatch.setattr(comicinfo_writer, "verify_conversion", verify_then_trash)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        with pytest.raises(WriteError, match="meanwhile"):
            convert_to_cbz(db, comic)
    with session_scope() as db:
        c = db.get(Comic, cid)
        item = db.scalar(select(TrashItem).where(TrashItem.comic_id == cid))
        assert c.trashed and item is not None and Path(item.trash_path).is_file()
        assert Path(item.trash_path).suffix == ".cb7" and c.path == item.trash_path
    assert not path.exists() and not path.with_suffix(".cbz").exists()
    assert not list(path.parent.glob(".rc-*"))  # no staged or working file left behind


def _trash_in_own_session(cid: int) -> None:
    with session_scope() as db:
        bulk_trash.trash_comic(db, db.get(Comic, cid), with_files=False, by="u")


def test_a_file_rewritten_during_a_conversion_is_not_swapped(libs, monkeypatch):  # noqa: F811
    import os

    import pytest

    from app.services import comicinfo_writer
    from app.services.comicinfo_writer import WriteError, convert_to_cbz

    path = _cb7(libs, "Race Convert", "Race Convert 002.cb7")
    with session_scope() as db:
        cid = import_file(db, path).id
    real_verify = comicinfo_writer.verify_conversion

    def verify_then_touch(*a, **kw):
        real_verify(*a, **kw)
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))  # another program wrote it

    monkeypatch.setattr(comicinfo_writer, "verify_conversion", verify_then_touch)
    with session_scope() as db:
        with pytest.raises(WriteError, match="meanwhile"):
            convert_to_cbz(db, db.get(Comic, cid))
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert not c.trashed and c.path == str(path) and path.is_file()
        assert db.scalar(select(TrashItem.id).where(TrashItem.comic_id == cid)) is None
    assert not path.with_suffix(".cbz").exists()


def test_empty_trash_never_deletes_a_comic_a_restore_brings_back(libs, monkeypatch):  # noqa: F811
    """Forced interleaving: a restore holds the Dump lock and has moved the file back; "Empty trash" in another
    thread waits for it, then finds the item gone and the comic alive: nothing is deleted."""
    from app.services import trash

    cid = _shelf_comic(libs, "Race Restore", "Race Restore 001.cbz")
    with session_scope() as db:
        item = trash.move_to_trash(db, db.get(Comic, cid), commit=True)
        item_id, original = item.id, Path(item.original_path)
    moved_back, go = threading.Event(), threading.Event()
    real_revive = trash._revive

    def revive(*a, **kw):  # the file is back in the library; the row is not revived yet
        moved_back.set()
        go.wait(10)
        return real_revive(*a, **kw)

    monkeypatch.setattr(trash, "_revive", revive)
    errors: list = []

    def restore():
        try:
            with session_scope() as db:
                trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    out: dict = {}

    def empty():
        try:
            with session_scope() as db:
                db.get(TrashItem, item_id)  # the item as "Empty trash" first saw it
                out["result"] = trash.empty(db)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    r = threading.Thread(target=restore, daemon=True)
    r.start()
    assert moved_back.wait(10)
    e = threading.Thread(target=empty, daemon=True)
    e.start()
    e.join(0.5)
    assert e.is_alive()  # waits for the restore's Dump lock
    go.set()
    r.join(10)
    e.join(10)
    assert errors == []
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c is not None and not c.trashed and Path(c.path) == original and original.is_file()
        assert db.get(TrashItem, item_id) is None


def test_delete_now_of_an_item_restored_meanwhile_deletes_nothing(libs):  # noqa: F811
    """The item object a request holds is stale: under the lock it is read again; gone -> LookupError."""
    import pytest

    from app.services import trash

    cid = _shelf_comic(libs, "Race Restore", "Race Restore 002.cbz")
    with session_scope() as db:
        item_id = trash.move_to_trash(db, db.get(Comic, cid), commit=True).id
    with session_scope() as stale_db:
        stale = stale_db.get(TrashItem, item_id)
        stale_db.get(Comic, cid)  # trashed, as the request saw it
        with session_scope() as db:
            trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
        with pytest.raises(LookupError):
            trash.delete_item(stale_db, stale)
        stale_db.rollback()
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c is not None and not c.trashed and Path(c.path).is_file()


def test_empty_trash_commits_item_by_item(libs, monkeypatch):  # noqa: F811
    """One item that cannot be deleted does not undo the ones before it."""
    from app.services import trash

    ids = [_shelf_comic(libs, "Race Empty", f"Race Empty {i:03d}.cbz") for i in range(3)]
    with session_scope() as db:
        items = [trash.move_to_trash(db, db.get(Comic, cid), commit=True).id for cid in ids]
    real = trash._delete_item

    def flaky(db, item, action):
        if item.id == items[1]:
            raise OSError("disk says no")
        return real(db, item, action)

    monkeypatch.setattr(trash, "_delete_item", flaky)
    with session_scope() as db:
        count, _freed = trash.empty(db)
    assert count >= 2
    with session_scope() as db:
        assert db.get(TrashItem, items[0]) is None and db.get(TrashItem, items[2]) is None
        assert db.get(TrashItem, items[1]) is not None
