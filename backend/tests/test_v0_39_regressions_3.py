"""0.39 fixes, third set (a-d): each test reproduces a problem (it failed on the code before the fix)."""
import json
import os
import shutil
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic
from app.services import archive, scanner, unreadable
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _cleanup(libs):  # noqa: F811
    yield
    with session_scope() as db:
        for folder in ("Dump", "Comics"):
            root = libs / folder / "Review3"
            for c in db.scalars(select(Comic).where(Comic.path.like(str(root) + "/%"))):
                c.missing = True
            shutil.rmtree(root, ignore_errors=True)


# --- a ---------------------------------------------------------------------------------------------------------

def test_a_a_record_queued_while_the_idle_thread_ends_is_still_written(monkeypatch):
    """The idle timeout fires, and a record comes in before the thread ends: the thread must take it."""
    import queue

    done = []
    monkeypatch.setattr(unreadable, "record_by_id", lambda cid, error, *, where: done.append(cid))

    class GapQueue(queue.Queue):
        timeouts = 0

        def get(self, block=True, timeout=None):
            if self.empty():
                GapQueue.timeouts += 1
                if GapQueue.timeouts == 1:  # the 30 s are over, and right then the reader hands a record over
                    self.put((2, archive.ArchiveError("x"), "reader"))
                raise queue.Empty
            return super().get(block=False)

    fresh = GapQueue()
    monkeypatch.setattr(unreadable, "_later", fresh)
    monkeypatch.setattr(unreadable, "_later_worker", threading.current_thread())
    unreadable._record_loop()  # runs here until it ends: idle with an empty queue
    assert done == [2], "the record that came in during the idle timeout was left in the queue"
    assert unreadable._later_worker is None  # the next record_later starts a new thread


# --- b ---------------------------------------------------------------------------------------------------------

def test_b_a_users_check_folder_in_the_cache_is_never_emptied():
    from app.config import get_config

    root = get_config().reader_root
    mine = root / "check" / "My Scans"
    mine.mkdir(parents=True, exist_ok=True)
    (mine / "page.jpg").write_bytes(b"a user's file")
    unreadable.remove_check_leftovers()
    assert (mine / "page.jpg").exists()
    shutil.rmtree(root / "check")
    assert unreadable.check_root().name not in ("check",)


def test_b_only_the_apps_own_folder_is_cleaned():
    unmarked = unreadable.check_root()
    shutil.rmtree(unmarked, ignore_errors=True)
    (unmarked / ".rc-check-x").mkdir(parents=True)
    unreadable.remove_check_leftovers()  # no marker: not the app's folder (e.g. copied from elsewhere)
    assert (unmarked / ".rc-check-x").exists()
    shutil.rmtree(unmarked)
    root = unreadable._check_root_ready()
    (root / ".rc-check-y").mkdir()
    (root / "notes.txt").write_text("not ours to delete")
    assert unreadable.remove_check_leftovers() == 1
    assert not (root / ".rc-check-y").exists() and (root / "notes.txt").exists()


# --- c ---------------------------------------------------------------------------------------------------------

def test_c_only_a_decoders_eof_counts():
    assert not unreadable.is_read_error(EOFError())  # e.g. input() or a pipe of ours: no broken file
    assert not unreadable.is_read_error(EOFError("Ran out of things to do"))
    assert unreadable.is_read_error(EOFError("Compressed file ended before the end-of-stream marker was reached"))


def test_c_a_missing_rar_tool_is_a_configuration_error_not_a_broken_file(monkeypatch, tmp_path):
    import rarfile

    assert not unreadable.is_read_error(rarfile.RarCannotExec("Cannot find working tool"))
    monkeypatch.setattr(archive, "BSDTAR", None)
    monkeypatch.setattr(archive, "UNRAR", None)
    c = archive.RarContainer.__new__(archive.RarContainer)
    c.path = tmp_path / "x.cbr"
    c._rf = SimpleNamespace(read=lambda name: (_ for _ in ()).throw(rarfile.RarCannotExec("Cannot find working tool")))
    with pytest.raises(Exception) as info:
        c.read("001.jpg")
    assert not unreadable.is_read_error(info.value)
    assert "install" in str(info.value).lower()


def test_c_diagnostics_warns_when_no_rar_tool_is_installed(monkeypatch):
    from app.services import health

    monkeypatch.setattr(archive, "BSDTAR", None)
    monkeypatch.setattr(archive, "UNRAR", None)
    with session_scope() as db:
        keys = {c["key"] for c in health.run_checks(db)}
    assert "rar_tool" in keys


# --- d ---------------------------------------------------------------------------------------------------------

def _jpeg(i):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (60 + i, 90), (i * 30, 10, 10)).save(buf, "JPEG", comment=b"v039c %d" % i)
    return buf.getvalue()


def test_d_a_cover_and_progress_saved_by_0_38_keep_their_image(libs):  # noqa: F811
    from app.models import ReadProgress, User
    from app.services import sidecar
    from app.services.library import save_sidecar

    path = libs / "Dump" / "Review3" / "Upgrade 001.cbz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("p000.jpg", "<?xml version='1.0'?><ComicInfo><Series>Upgrade</Series></ComicInfo>")
        for i in (1, 2, 3):
            zf.writestr(f"p00{i}.jpg", _jpeg(i))
    t = time.time() - 3600
    os.utime(path, (t, t))
    with session_scope() as db:
        comic = import_file(db, path)
        # as 0.38 left it: the XML page counted, the cover p002 = index 2, locked and in the sidecar, progress 3
        comic.pages_json = json.dumps(["p000.jpg", "p001.jpg", "p002.jpg", "p003.jpg"])
        comic.page_count, comic.cover_page = 4, 2
        comic.locked_fields_json = json.dumps(["cover_page"])
        save_sidecar(db, comic)
        user = db.scalar(select(User))
        db.merge(ReadProgress(user_id=user.id, comic_id=comic.id, page=3))  # reading p003
        db.commit()
        cid, uid = comic.id, user.id
    assert sidecar.read(path)["cover_page"] == 2
    with session_scope() as db:
        from app.models import Library

        for _ in range(2):  # the first 0.39 read, then any later one
            lib = scanner.library_for_path(list(db.scalars(select(Library))), path)
            comic = scanner.process_file(db, lib, path, path.stat(), force=True)
            db.commit()
            pages = json.loads(comic.pages_json)
            assert pages == ["p001.jpg", "p002.jpg", "p003.jpg"]
            assert pages[comic.cover_page] == "p002.jpg"
            assert pages[db.get(ReadProgress, (uid, cid)).page] == "p003.jpg"
    assert sidecar.read(path)["cover_page"] == 1  # the new numbering from now on
