"""A replace or a CBR -> CBZ conversion commits a checkpoint (new path, the old file's
trash item) right after the file took its place; the later steps (file layer, sidecar, regroup) are best effort,
so a failure there can no longer roll the database back while the disk changed. A stop between the moves of
any kind (not only an OSError) puts both files back; a staged ``.rc-new-*`` file is never deleted by the
cleanup, it is listed in Diagnostics for review."""

import os
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, TrashItem
from app.services import disk_cleanup, health, replace, safe_move
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _library_comic(libs, name):  # noqa: F811
    old = make_cbz(libs / "Comics" / "Replacers" / name / f"{name} 001.cbz")
    with session_scope() as db:
        return old, import_file(db, old).id


def test_a_failing_file_layer_keeps_the_checkpoint(libs, monkeypatch):  # noqa: F811
    old, comic_id = _library_comic(libs, "Layerfail")
    new = make_cbz(libs / "upload" / "Layerfail better.cbz", pages=5)

    def broken(*a, **kw):
        raise RuntimeError("cover cannot be rendered")

    monkeypatch.setattr(replace, "_refresh_file_layer", broken)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        replace.replace_file(db, comic, new)  # no exception: the file is replaced
        db.rollback()  # whatever the caller does afterwards
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        trashed = db.scalar(select(TrashItem).where(TrashItem.original_path == str(old)))
        assert Path(comic.path) == old and old.exists() and not new.exists()
        assert trashed is not None and Path(trashed.trash_path).exists()  # restorable


def test_a_failing_checkpoint_puts_both_files_back(libs, monkeypatch):  # noqa: F811
    old, comic_id = _library_comic(libs, "Commitfail")
    new = make_cbz(libs / "upload" / "Commitfail better.cbz", pages=5)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        real_commit = db.commit

        def fail_once():
            db.commit = real_commit
            raise RuntimeError("database is locked")

        db.commit = fail_once
        with pytest.raises(RuntimeError):
            replace.replace_file(db, comic, new)
        db.rollback()
    assert old.exists() and new.exists()
    with session_scope() as db:
        assert Path(db.get(Comic, comic_id).path) == old
        assert db.scalar(select(TrashItem).where(TrashItem.original_path == str(old))) is None


class Stop(BaseException):
    """Not an OSError: a job stop, a KeyboardInterrupt, a database error in the trash record."""


def test_any_stop_between_the_moves_puts_both_files_back(libs, monkeypatch):  # noqa: F811
    old, comic_id = _library_comic(libs, "Stopped")
    new = make_cbz(libs / "upload" / "Stopped better.cbz", pages=5)
    real_move = safe_move.move_file

    def stop(src, dest, **kw):
        if Path(src).name.startswith(".rc-new") and Path(dest) == old:
            raise Stop()
        return real_move(src, dest, **kw)

    monkeypatch.setattr(replace.safe_move, "move_file", stop)
    with session_scope() as db:
        with pytest.raises(Stop):
            replace.replace_file(db, db.get(Comic, comic_id), new)
        db.rollback()
    assert old.exists() and new.exists() and not list(old.parent.glob(".rc-new-*"))


def test_a_staged_file_is_listed_for_review_never_deleted(libs):  # noqa: F811
    folder = libs / "Comics" / "Replacers" / "Leftover"
    folder.mkdir(parents=True, exist_ok=True)
    staged = folder / ".rc-new-4242.cbz"
    staged.write_bytes(b"the only copy of a user's file")
    day_ago = time.time() - 2 * 86400
    os.utime(staged, (day_ago, day_ago))
    with session_scope() as db:
        found = disk_cleanup.scan(db)
        assert staged in found["review"] and staged not in found["temps"] and staged not in found["junk"]
        disk_cleanup.run(db)
    assert staged.exists()
    with session_scope() as db:
        checks = {c["key"]: c for c in health.run_checks(db)}
        assert checks["leftovers"]["status"] == "warning" and str(staged) in checks["leftovers"]["detail"]
    staged.unlink()
    with session_scope() as db:
        assert "leftovers" not in {c["key"] for c in health.run_checks(db)}
