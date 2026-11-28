"""0.27: stored Dump actions know which file they were meant for, a backup restore drops them
for good, long rewrites and AI answers never land on a comic that moved or changed meanwhile, and no job that
changes the user's files resumes on its own after a restart."""

import json
import os
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, DumpAction, OrganizeItem, utcnow
from app.services import ai_fill, comicinfo_writer, dump_actions, hashes, organizer
from tests.test_ai_fill import Ctx, _answer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _dump_item(libs, name):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / name))
        item = organizer.propose(db, comic)
        db.commit()
        return comic.id, item.id


def _drain():
    with session_scope() as db:
        return dump_actions.apply_pending(db)


# --- (a) queue identity -------------------------------------------------------------------------------------

def test_an_action_for_a_file_that_is_no_longer_there_is_dropped(libs):  # noqa: F811
    """SQLite reuses the ids of deleted rows: the action must not land on another file under the same id."""
    comic_id, item_id = _dump_item(libs, "Identity Tales 001 (2020).cbz")
    with session_scope() as db:
        action = dump_actions.record(db, dump_actions.EDIT, comic_id, item_id,
                                     {"changes": {"publisher": "Wrong File Press"}, "alone": True})
        stored = json.loads(db.get(DumpAction, action).payload_json)
        assert stored["file"]["path"].endswith("Identity Tales 001 (2020).cbz") and stored["item_id"] == item_id
        comic = db.get(Comic, comic_id)
        comic.path, comic.file_size = comic.path.replace("001", "777"), 1  # another file under the same id now
    results = _drain()
    assert isinstance(results[action][0], dump_actions.NotTheSameFile)
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).publisher != "Wrong File Press"
        assert db.get(DumpAction, action) is None


def test_an_edit_checks_the_proposal_still_belongs_to_the_comic(libs):  # noqa: F811
    comic_id, item_id = _dump_item(libs, "Identity Tales 002 (2020).cbz")
    other_id, _ = _dump_item(libs, "Identity Other 003 (2020).cbz")
    with session_scope() as db:
        action = dump_actions.record(db, dump_actions.EDIT, comic_id, item_id,
                                     {"changes": {"publisher": "Reused Press"}, "alone": True})
        db.execute(DumpAction.__table__.update().where(DumpAction.id == action).values(comic_id=other_id))
    results = _drain()
    assert isinstance(results[action][0], dump_actions.NotTheSameFile)
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).publisher != "Reused Press"


def test_a_trash_request_for_a_changed_file_is_dropped(libs):  # noqa: F811
    comic_id, _ = _dump_item(libs, "Identity Trash 001 (2020).cbz")
    with session_scope() as db:
        action = dump_actions.record(db, dump_actions.TRASH, comic_id, None, {"reason": "dump"})
        db.get(Comic, comic_id).file_mtime = 12345.0  # rescanned: another file now
    results = _drain()
    assert isinstance(results[action][0], dump_actions.NotTheSameFile)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert not comic.trashed and Path(comic.path).exists()


def test_a_restore_drops_every_stored_action_and_they_never_come_back(libs, monkeypatch):  # noqa: F811
    comic_id, item_id = _dump_item(libs, "Identity Restore 001 (2020).cbz")
    with session_scope() as db:
        dump_actions.record(db, dump_actions.EDIT, comic_id, item_id, {"changes": {"publisher": "Before"}})
        dump_actions.mark_restored(db)
        assert not dump_actions.has_pending(db)
        # a request that recorded its action while the restore ran (before the mark)
        db.add(DumpAction(kind=dump_actions.EDIT, comic_id=comic_id, item_id=item_id,
                          payload_json=json.dumps({"changes": {"publisher": "Straggler"}}),
                          created_at=utcnow() - timedelta(minutes=1)))
        db.commit()
        assert not dump_actions.has_pending(db)  # the scheduler and a restart do not queue it
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **k: queued.append(t))
    jobs._queue_dump_actions()
    assert queued == []
    assert _drain() == {}
    with session_scope() as db:
        assert db.scalar(select(DumpAction.id)) is None
        assert db.get(OrganizeItem, item_id).publisher not in ("Before", "Straggler")
        # an action recorded after the restore applies as usual
        later = dump_actions.record(db, dump_actions.EDIT, comic_id, item_id,
                                    {"changes": {"publisher": "After"}, "alone": True})
        assert dump_actions.has_pending(db)
    assert _drain()[later][0] is None
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).publisher == "After"


# --- (b) library comics changed under long jobs ---------------------------------------------------------------

def _library_cbz(libs, name):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Rewrite" / name)
    with session_scope() as db:
        comic = import_file(db, path)
        comic.title = "A title to write"
        db.commit()
        return path, comic.id


@pytest.mark.parametrize("change", ["touched", "trashed", "moved"])
def test_a_rewrite_is_dropped_when_the_comic_changed_meanwhile(libs, monkeypatch, change):  # noqa: F811
    path, comic_id = _library_cbz(libs, f"Rewrite {change} 001.cbz")
    original = path.read_bytes()
    real = hashes.before_rewrite

    def meanwhile(comic, origin, **kw):  # runs after the rewrite took the file's stamp, before the copy
        real(comic, origin, **kw)
        if change == "touched":
            os.utime(path, (1_000_000, 1_000_000))
        else:
            with session_scope() as other:
                row = other.get(Comic, comic_id)
                if change == "trashed":
                    row.trashed = True
                else:
                    row.path = str(path.with_name("Elsewhere 001.cbz"))

    monkeypatch.setattr(comicinfo_writer.hashes, "before_rewrite", meanwhile)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        with pytest.raises(comicinfo_writer.WriteError):
            comicinfo_writer.write_into_cbz(comic)
        db.rollback()
    assert path.read_bytes() == original
    assert not list(path.parent.glob(".*.rc-tmp"))


def test_a_rewrite_of_an_unchanged_comic_still_writes(libs):  # noqa: F811
    path, comic_id = _library_cbz(libs, "Rewrite plain 001.cbz")
    with session_scope() as db:
        assert comicinfo_writer.write_into_cbz(db.get(Comic, comic_id)) == "written"


def test_an_ai_answer_for_a_comic_that_moved_is_not_written(libs, monkeypatch):  # noqa: F811
    path = make_cbz(libs / "Comics" / "AiMoved" / "Ai Moved Saga 001.cbz")
    with session_scope() as db:
        comic = import_file(db, path)
        comic.meta_status, comic.summary, comic.title = "pending", None, None
        db.commit()
        comic_id = comic.id
    moved_to = path.with_name("Ai Moved Saga 001 (2).cbz")

    def slow_answer(settings, comic):
        if comic.id == comic_id:  # the comic moves while the AI thinks
            path.rename(moved_to)
            old_sidecar = Path(str(path) + ".comicvine.json")
            if old_sidecar.exists():  # a real move takes the sidecar along
                old_sidecar.rename(str(moved_to) + ".comicvine.json")
            with session_scope() as other:
                other.get(Comic, comic_id).path = str(moved_to)
        return _answer()

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr("app.services.ai.suggest", slow_answer)
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert comic.title is None and comic.meta_status == "pending"  # asked again next time, at its new place
    assert not Path(str(path) + ".comicvine.json").exists()  # no sidecar left where the file used to be


# --- (c) only side-effect-free jobs resume on their own ---------------------------------------------------------

def test_no_file_changing_job_resumes_on_its_own():
    assert "disk_cleanup" not in jobs.AUTO_RESUME and "trash_purge" not in jobs.AUTO_RESUME
    changing = {"dump_apply", "dump_actions", "restore", "trash_purge", "disk_cleanup", "write_comicinfo",
                "convert_cbz", "reorganize_folders", "merge_publishers", "trash_duplicates"}
    assert changing <= jobs.FILE_CHANGING
    assert not (jobs.AUTO_RESUME & jobs.FILE_CHANGING)
    assert jobs.FILE_CHANGING <= set(jobs.HANDLERS)  # names of real job types
