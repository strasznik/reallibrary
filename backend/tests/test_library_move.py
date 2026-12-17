"""Moving a library to another folder or disk (services/library_move.py, api/library_moves.py): the plan, the copy
with verification, resuming an interrupted copy, files changed during the copy, the switch of every stored path,
cancel, the manual mode, the removal of the old copy, and the whole flow through the API."""

import errno
import json
import os
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import jobs
from app.db import session_scope
from app.models import (Comic, Job, Library, LibraryMove, LibraryMoveFile, OrganizeItem, OwnPlace, ReadProgress,
                        Setting, TrashItem, User)
from app.services import library_move as lm
from app.services import scanner
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture: the shared Comics and Dump libraries first)

H = {"X-Requested-With": "RealLibrary"}


def _cbz(path: Path, tag: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("001.jpg", b"\xff\xd8\xff" + str(path).encode() + tag.encode())
        zf.writestr("source.txt", str(path) + tag)
    return path


class Ctx(jobs.JobContext):
    """A job context without a lane; ``stop_after``: the user's Stop once that many files were done."""

    def __init__(self, stop_after: int | None = None):
        super().__init__(990_000 + id(self) % 9999, None)
        self.stop_after, self.points = stop_after, 0

    def yield_point(self, rest_ids, db=None, before=None, done=None):
        self.points += 1
        if self.stop_after is not None and self.points > self.stop_after:
            if db is not None:
                db.commit()
            raise jobs.JobStopped()


@pytest.fixture
def lib(tmp_path, libs):  # noqa: F811
    """A Comics library with tracked comics, untracked files (notes, a sidecar, a cover folder), an empty folder and
    a relative link inside it; removed with its rows afterwards."""
    src = tmp_path / "src"
    _cbz(src / "Publisher" / "Hero" / "Hero 001 (2020).cbz")
    _cbz(src / "Publisher" / "Hero" / "Hero 002 (2020).cbz")
    (src / "Publisher" / "Hero" / "Hero 001 (2020).cbz.comicvine.json").write_text('{"x": 1}')
    (src / "My notes").mkdir()
    (src / "My notes" / "Note.md").write_text("my own note")
    (src / "Publisher" / "Hero" / "Covers").mkdir()
    (src / "Publisher" / "Hero" / "Covers" / "alt.jpg").write_bytes(b"jpeg" * 100)
    (src / "Empty folder").mkdir()
    os.symlink("Publisher/Hero/Hero 001 (2020).cbz", src / "first.cbz")
    (src / "#recycle").mkdir()
    (src / "#recycle" / "junk.bin").write_bytes(b"x")
    with session_scope() as db:
        library = Library(name=f"Move test {tmp_path.name}", path=str(src), kind="comic", sort_order=99)
        db.add(library)
        db.flush()
        ids = []
        for f in sorted((src / "Publisher" / "Hero").glob("*.cbz")):
            ids.append(scanner.process_file(db, library, f, f.stat()).id)
        lib_id = library.id
    yield {"id": lib_id, "src": src, "root": tmp_path, "comics": ids}
    lm._active.clear()
    with session_scope() as db:
        db.execute(delete(LibraryMove).where(LibraryMove.library_id == lib_id))
        db.execute(delete(Comic).where(Comic.library_id == lib_id))
        db.execute(delete(Library).where(Library.id == lib_id))


def _move(lib, target: Path, mode="copy", **kw) -> int:
    with session_scope() as db:
        move = lm.create(db, db.get(Library, lib["id"]), str(target), mode, **kw)
        return move.id


def _measure(move_id: int) -> dict:
    lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
    with session_scope() as db:
        return json.loads(db.get(LibraryMove, move_id).plan_json)


def _start(move_id: int) -> None:
    with session_scope() as db:
        lm.start(db, db.get(LibraryMove, move_id))


def _copy(move_id: int, ctx=None) -> str:
    return lm.run_job(ctx or Ctx(), {"move_id": move_id, "step": "copy"})


def _states(move_id: int) -> dict[str, str]:
    with session_scope() as db:
        return dict(db.execute(select(LibraryMoveFile.rel, LibraryMoveFile.state)
                               .where(LibraryMoveFile.move_id == move_id)).all())


def _status(move_id: int) -> LibraryMove:
    with session_scope() as db:
        return db.get(LibraryMove, move_id)


# --- the plan -------------------------------------------------------------------------------------------------------

def test_the_plan_measures_every_file_on_disk_not_only_the_database(lib):
    move_id = _move(lib, lib["root"] / "new")
    plan = _measure(move_id)
    files = {"Publisher/Hero/Hero 001 (2020).cbz", "Publisher/Hero/Hero 002 (2020).cbz",
             "Publisher/Hero/Hero 001 (2020).cbz.comicvine.json", "My notes/Note.md", "Publisher/Hero/Covers/alt.jpg",
             "first.cbz"}
    states = _states(move_id)
    assert files <= set(states) and "Empty folder" in states
    assert "#recycle" not in states and "#recycle/junk.bin" not in states and plan["excluded"] == ["#recycle"]
    on_disk_files = [os.path.relpath(os.path.join(d, f), lib["src"]) for d, dirs, fs in os.walk(lib["src"])
                     for f in fs + [x for x in dirs if os.path.islink(os.path.join(d, x))] if "#recycle" not in d]
    assert plan["files"] == len(on_disk_files) == len(files) + 1  # + the sidecar the scan wrote for #2
    on_disk = sum(os.lstat(lib["src"] / f).st_size for f in on_disk_files)
    assert plan["bytes"] == on_disk and plan["need"] >= on_disk and plan["free"] > 0
    assert plan["required"] == plan["need"] + lm.margin(plan["need"])
    assert (lib["root"] / "new" / lm.MARKER).exists()  # nothing copied, only the marker
    assert sorted(os.listdir(lib["root"] / "new")) == [lm.MARKER]
    assert _status(move_id).status == lm.PLANNED


def test_the_plan_refuses_too_little_free_space(lib, monkeypatch):
    move_id = _move(lib, lib["root"] / "new")
    _measure(move_id)
    monkeypatch.setattr(lm, "_free", lambda path: 10)
    with pytest.raises(lm.MoveError, match="Not enough free space"):
        _start(move_id)
    with session_scope() as db:
        assert lm.describe(db, db.get(LibraryMove, move_id))["plan"]["fits"] is False


@pytest.mark.parametrize("where, message", [
    ("inside", "inside the library"), ("holds", "inside the library"), ("other", "overlaps library"),
    ("relative", "absolute path"), ("trash", "overlaps one of the app.s own folders"), ("same", "folder already"),
])
def test_target_overlap_rules(lib, where, message):
    with session_scope() as db:
        other = Library(name=f"Other {lib['root'].name}", path=str(lib["root"] / "other"), kind="comic")
        db.add(other)
        db.flush()
        other_id = other.id
    try:
        from app import settings_store

        with session_scope() as db:
            trash = settings_store.trash_dir(db)
        target = {"inside": str(lib["src"] / "sub"), "holds": str(lib["root"]), "other": str(lib["root"] / "other" / "x"),
                  "relative": "relative/folder", "trash": str(trash / "x"), "same": str(lib["src"])}[where]
        with pytest.raises(lm.MoveError, match=message):
            _move(lib, target)
    finally:
        with session_scope() as db:
            db.execute(delete(Library).where(Library.id == other_id))


def test_a_folder_with_foreign_files_is_refused(lib):
    (lib["root"] / "busy").mkdir()
    (lib["root"] / "busy" / "someone.txt").write_text("x")
    with pytest.raises(lm.MoveError, match="not empty"):
        _move(lib, lib["root"] / "busy")


def test_problems_block_the_start(lib):
    os.symlink(str(lib["src"] / "My notes" / "Note.md"), lib["src"] / "abs-link")  # absolute, into the library
    os.mkfifo(lib["src"] / "pipe")
    move_id = _move(lib, lib["root"] / "new")
    _measure(move_id)
    with session_scope() as db:
        move = db.get(LibraryMove, move_id)
        failed = {r["rel"]: r["error"] for r in lm.file_list(db, move, (lm.FAILED,))}
        assert "absolute link" in failed["abs-link"] and "pipe" in failed["pipe"]
        assert lm.describe(db, move)["actions"] == ["measure", "cancel"]
    with pytest.raises(lm.MoveError, match="cannot be moved"):
        _start(move_id)


def test_names_that_clash_on_a_case_insensitive_target_are_problems(lib, monkeypatch):
    _cbz(lib["src"] / "publisher" / "x.cbz")  # "publisher" next to "Publisher"
    monkeypatch.setattr(lm, "_case_insensitive", lambda folder: True)
    move_id = _move(lib, lib["root"] / "new")
    _measure(move_id)
    with session_scope() as db:
        failed = {r["rel"]: r["error"] for r in lm.file_list(db, db.get(LibraryMove, move_id), (lm.FAILED,))}
    assert any("upper/lower case" in e for e in failed.values())


def test_a_path_too_long_for_the_target_is_a_problem(lib, monkeypatch):
    monkeypatch.setattr(lm, "PATH_MAX", len(str(lib["root"] / "new")) + 20)
    move_id = _move(lib, lib["root"] / "new")
    _measure(move_id)
    with session_scope() as db:
        failed = lm.file_list(db, db.get(LibraryMove, move_id), (lm.FAILED,))
    assert failed and all("too long" in r["error"] for r in failed)


# --- the copy -------------------------------------------------------------------------------------------------------

def _full_copy(lib, target=None) -> int:
    move_id = _move(lib, target or lib["root"] / "new")
    _measure(move_id)
    _start(move_id)
    return move_id


def test_the_copy_verifies_keeps_dates_and_switches_every_stored_path(lib, request):
    src, new = lib["src"], lib["root"] / "new"
    comic_id = lib["comics"][0]
    old_path = str(src / "Publisher" / "Hero" / "Hero 001 (2020).cbz")
    with session_scope() as db:
        user = db.scalar(select(User)) or User(username="mover", password_hash="x")
        db.add(user)
        db.flush()
        db.merge(ReadProgress(user_id=user.id, comic_id=comic_id, page=2))
        db.add(OwnPlace(kind="comic", entity_id=comic_id, path=str(src / "My notes"),
                        pending_json=json.dumps([str(src / "My notes" / "x")])))
        db.add(TrashItem(original_path=str(src / "gone.cbz"), trash_path="/elsewhere/gone.cbz", file_name="gone.cbz",
                         snapshot_json=json.dumps({"folder": str(src / "Publisher")})))
        db.add(Setting(key="_move_test_setting", value=json.dumps({"where": [str(src / "a")]})))
        scan = Job(type="scan_paths", status="queued", params_json=json.dumps({"paths": [str(src / "b.cbz")]}))
        db.add(scan)
        db.flush()
        scan_id = scan.id

    def cleanup_scan():
        # A failed copy must not leave a queued path for the next watcher test.
        with session_scope() as db:
            db.execute(delete(Job).where(Job.id == scan_id))

    request.addfinalizer(cleanup_scan)
    move_id = _full_copy(lib)
    result = _copy(move_id)
    assert result.startswith("Copied 7 files"), result
    move = _status(move_id)
    assert move.status == lm.SWITCHED and not (new / lm.MARKER).exists()
    for rel in ("Publisher/Hero/Hero 002 (2020).cbz", "My notes/Note.md", "Publisher/Hero/Covers/alt.jpg"):
        a, b = os.stat(src / rel), os.stat(new / rel)
        assert (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)
        assert (src / rel).read_bytes() == (new / rel).read_bytes()
    assert os.readlink(new / "first.cbz") == "Publisher/Hero/Hero 001 (2020).cbz"
    assert (new / "Empty folder").is_dir() and not (new / "#recycle").exists()
    assert (src / "Publisher").is_dir()  # the old copy stays
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(new)
        comic = db.get(Comic, comic_id)
        assert comic.path == old_path.replace(str(src), str(new))
        assert db.get(ReadProgress, (user.id, comic_id)).page == 2
        place = db.scalar(select(OwnPlace).where(OwnPlace.entity_id == comic_id, OwnPlace.kind == "comic"))
        assert place.path == str(new / "My notes") and json.loads(place.pending_json) == [str(new / "My notes" / "x")]
        item = db.scalar(select(TrashItem).where(TrashItem.file_name == "gone.cbz"))
        assert item.original_path == str(new / "gone.cbz") and item.trash_path == "/elsewhere/gone.cbz"
        assert json.loads(item.snapshot_json)["folder"] == str(new / "Publisher")
        assert json.loads(db.get(Setting, "_move_test_setting").value) == {"where": [str(new / "a")]}
        job = db.get(Job, scan_id)
        assert job.status == "queued"
        assert json.loads(job.params_json)["paths"] == [str(new / "b.cbz")]
        db.delete(place)
        db.delete(item)
        db.delete(db.get(Setting, "_move_test_setting"))
        db.execute(delete(ReadProgress).where(ReadProgress.comic_id == comic_id))


def test_the_dump_moves_with_its_proposals(lib):
    """A regular library's move rewrites the Dump proposals that point into it."""
    with session_scope() as db:
        item = OrganizeItem(comic_id=lib["comics"][1], library_id=lib["id"],
                            dest_path=str(lib["src"] / "Publisher" / "Hero" / "x.cbz"))
        db.add(item)
        db.flush()
        item_id = item.id
    move_id = _full_copy(lib)
    _copy(move_id)
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).dest_path == str(lib["root"] / "new" / "Publisher" / "Hero" / "x.cbz")
        db.execute(delete(OrganizeItem).where(OrganizeItem.id == item_id))


def test_a_stopped_copy_continues_with_only_the_rest(lib, monkeypatch):
    move_id = _full_copy(lib)
    with pytest.raises(jobs.JobStopped):
        _copy(move_id, Ctx(stop_after=4))
    move = _status(move_id)
    assert move.status == lm.COPYING and "Stopped by you" in move.message
    assert lm.PENDING in _states(move_id).values()
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(lib["src"])  # still the old folder
        assert lm.describe(db, db.get(LibraryMove, move_id))["actions"] == ["continue", "verify", "cancel"]
    done_before = {r for r, s in _states(move_id).items() if s == lm.VERIFIED}
    copied = []
    real = lm.copy_file
    monkeypatch.setattr(lm, "copy_file", lambda src, temp, progress=None: copied.append(src) or real(src, temp, progress))
    assert _copy(move_id).startswith("Copied")
    assert not {str(lib["src"] / r) for r in done_before} & {str(p) for p in copied}  # never copied twice
    assert _status(move_id).status == lm.SWITCHED


def test_a_truncated_and_a_missing_copy_are_found_by_check_again_and_redone(lib):
    move_id = _full_copy(lib)
    rows = len(_states(move_id))
    with pytest.raises(jobs.JobStopped):
        _copy(move_id, Ctx(stop_after=rows - 1))  # everything copied, stopped right after the last file
    new = lib["root"] / "new"
    damaged = new / "Publisher" / "Hero" / "Hero 001 (2020).cbz"
    st = damaged.stat()
    with open(damaged, "r+b") as fh:
        fh.write(b"XX")  # same size, other content
    os.utime(damaged, ns=(st.st_atime_ns, st.st_mtime_ns))
    (new / "My notes" / "Note.md").unlink()
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    assert result == "Checked 7 copied files: 2 to copy again", result
    states = _states(move_id)
    assert states["Publisher/Hero/Hero 001 (2020).cbz"] == lm.PENDING and states["My notes/Note.md"] == lm.PENDING
    _copy(move_id)
    assert damaged.read_bytes() == (lib["src"] / "Publisher" / "Hero" / "Hero 001 (2020).cbz").read_bytes()
    assert (new / "My notes" / "Note.md").read_text() == "my own note"


def test_a_cut_off_temp_file_and_a_copy_put_in_place_before_a_crash(lib, monkeypatch):
    """A run cut off mid-file leaves a hidden temp (removed and redone); one cut off after the rename but before the
    row was marked verified is checked by its hash, not copied again."""
    move_id = _full_copy(lib)
    new = lib["root"] / "new"
    with pytest.raises(jobs.JobStopped):
        _copy(move_id, Ctx(stop_after=5))
    with session_scope() as db:
        rows = {r.rel: r for r in db.scalars(select(LibraryMoveFile).where(LibraryMoveFile.move_id == move_id))}
        done = next(r for r in rows.values() if r.state == lm.VERIFIED and r.kind == "file")
        db.execute(LibraryMoveFile.__table__.update().where(LibraryMoveFile.id == done.id).values(state=lm.PENDING))
        pending = next(r for r in rows.values() if r.state == lm.PENDING and r.kind == "file")
        (new / pending.rel).parent.mkdir(parents=True, exist_ok=True)
        lm._temp_for(new / pending.rel, pending.id, db.get(LibraryMove, move_id).token).write_bytes(b"half")
        done_rel, pending_rel = done.rel, pending.rel
    copied = []
    real = lm.copy_file
    monkeypatch.setattr(lm, "copy_file",
                        lambda src, temp, progress=None: copied.append(str(src)) or real(src, temp, progress))
    _copy(move_id)
    assert str(lib["src"] / done_rel) not in copied and str(lib["src"] / pending_rel) in copied
    assert not list(new.rglob(f"{lm.TEMP_PREFIX}*"))


def test_disk_full_stops_cleanly_and_continue_finishes(lib, monkeypatch):
    move_id = _full_copy(lib)
    real = lm.copy_file
    calls = []

    def full(src, temp, progress=None):
        calls.append(src)
        if len(calls) == 3:
            temp.write_bytes(b"part")
            temp.unlink()
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(src, temp, progress)

    monkeypatch.setattr(lm, "copy_file", full)
    result = _copy(move_id)
    assert result == lm.DISK_FULL and jobs.is_stopped_result(result)
    move = _status(move_id)
    assert move.status == lm.COPYING and move.message == lm.DISK_FULL
    assert not list((lib["root"] / "new").rglob(f"{lm.TEMP_PREFIX}*.part"))
    monkeypatch.setattr(lm, "copy_file", real)
    assert _copy(move_id).startswith("Copied")


def test_free_space_running_out_is_noticed_before_a_file(lib, monkeypatch):
    move_id = _full_copy(lib)
    monkeypatch.setattr(lm, "_free", lambda path: lm.RESERVE)  # less than any file needs on top of the reserve
    assert _copy(move_id) == lm.DISK_FULL


def test_the_target_vanishing_stops_the_copy(lib, monkeypatch):
    move_id = _full_copy(lib)
    import shutil

    shutil.rmtree(lib["root"] / "new")
    assert _copy(move_id) == lm.TARGET_GONE
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(lib["src"])


def test_an_unreadable_file_is_reported_and_blocks_the_switch(lib, monkeypatch):
    move_id = _full_copy(lib)
    real = lm.copy_file

    def unreadable(src, temp, progress=None):
        if src.name == "Note.md":
            raise PermissionError(errno.EACCES, "Permission denied", str(src))
        return real(src, temp, progress)

    monkeypatch.setattr(lm, "copy_file", unreadable)
    result = _copy(move_id)
    assert result == "Stopped: 1 files could not be copied; see Admin → Libraries"
    with session_scope() as db:
        move = db.get(LibraryMove, move_id)
        assert move.status == lm.COPYING and db.get(Library, lib["id"]).path == str(lib["src"])
        assert [r["rel"] for r in lm.file_list(db, move, (lm.FAILED,))] == ["My notes/Note.md"]


def test_a_file_changed_or_added_during_the_copy_is_caught_before_the_switch(lib, monkeypatch):
    move_id = _full_copy(lib)
    real = lm._copy_pass
    runs = []

    def change_after_first(run, failed_too=True):
        out = real(run, failed_too)
        if not runs:
            note = lib["src"] / "My notes" / "Note.md"
            note.write_text("edited during the copy")
            os.utime(note, ns=(1, 1_700_000_000_000_000_000))
            (lib["src"] / "My notes" / "New.md").write_text("new during the copy")
            (lib["src"] / "Publisher" / "Hero" / "Covers" / "alt.jpg").unlink()
        runs.append(1)
        return out

    monkeypatch.setattr(lm, "_copy_pass", change_after_first)
    assert _copy(move_id).startswith("Copied")
    new = lib["root"] / "new"
    assert (new / "My notes" / "Note.md").read_text() == "edited during the copy"
    assert (new / "My notes" / "New.md").read_text() == "new during the copy"
    # gone from the source after its copy was verified: the copy stays (it may be the only one left)
    assert (new / "Publisher" / "Hero" / "Covers" / "alt.jpg").read_bytes() == b"jpeg" * 100
    assert _states(move_id)["Publisher/Hero/Covers/alt.jpg"] == lm.KEPT


def test_the_library_is_read_only_while_the_copy_runs(lib, monkeypatch):
    seen = {}
    real = lm._copy_pass

    def look(run, failed_too=True):
        seen["busy"] = lm.library_busy(lib["id"])
        try:
            lm.refuse_writes(lib["src"] / "Publisher" / "upload.cbz")
        except lm.MoveConflict as exc:
            seen["refused"] = str(exc)
        return real(run, failed_too)

    monkeypatch.setattr(lm, "_copy_pass", look)
    move_id = _full_copy(lib)
    _copy(move_id)
    assert seen == {"busy": True, "refused": lm.LOCKED}
    assert not lm.library_busy(lib["id"])
    lm.refuse_writes(lib["src"])  # free again


def test_cancel_removes_only_the_files_of_this_move(lib):
    move_id = _full_copy(lib)
    with pytest.raises(jobs.JobStopped):
        _copy(move_id, Ctx(stop_after=5))
    new = lib["root"] / "new"
    (new / "Publisher" / "Hero" / "someone else.txt").write_text("not ours")
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"})
    assert result.startswith("Cancelled; removed ")
    left = sorted(str(p.relative_to(new)) for p in new.rglob("*"))
    assert left == ["Publisher", "Publisher/Hero", "Publisher/Hero/someone else.txt"]
    move = _status(move_id)
    assert move.status == lm.CANCELLED
    assert {"rel": "Publisher/Hero/", "error": "Not empty"} in json.loads(move.result_json)["kept"]
    assert {"Covers", "Hero 001 (2020).cbz", "Hero 002 (2020).cbz"} <= set(os.listdir(lib["src"] / "Publisher" / "Hero"))


def test_a_cancel_that_keeps_the_partial_copy_is_taken_up_again(lib):
    move_id = _full_copy(lib)
    with pytest.raises(jobs.JobStopped):
        _copy(move_id, Ctx(stop_after=5))
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.CANCELLED
    again = _move(lib, lib["root"] / "new")
    assert again == move_id  # the same move, its verified files are kept
    _measure(move_id)
    assert any(s == lm.VERIFIED for s in _states(move_id).values())
    _start(move_id)
    assert _copy(move_id).startswith("Copied")


# --- the old copy -------------------------------------------------------------------------------------------------

def test_removing_the_old_copy_removes_only_verified_unchanged_files(lib):
    move_id = _full_copy(lib)
    _copy(move_id)
    src = lib["src"]
    (src / "after-switch.txt").write_text("written to the old folder later")
    note = src / "My notes" / "Note.md"
    note.write_text("changed after the switch")
    with session_scope() as db:
        old = lm.describe(db, db.get(LibraryMove, move_id))
    assert old["old_bytes"] > 0 and old["actions"] == ["remove_old", "keep_old"]
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert result.startswith("Removed 6 files of the old copy; 1 kept (see Admin → Libraries); 3 left in "), result
    assert note.exists() and (src / "after-switch.txt").exists() and (src / "#recycle" / "junk.bin").exists()
    assert not (src / "Publisher").exists() and src.is_dir()  # emptied folders go, the library root stays
    report = json.loads(_status(move_id).result_json)
    assert report["kept"] == [{"rel": "My notes/Note.md", "error": "Changed after the switch: kept"}]
    # a verified file is still there: the old copy stays tracked (remove again, or keep it)
    assert report["left_files"] == 3 and _status(move_id).status == lm.SWITCHED
    note.unlink()
    assert lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"}).startswith("Removed 0 files")
    assert _status(move_id).status == lm.DONE
    assert (lib["root"] / "new" / "Publisher" / "Hero" / "Hero 001 (2020).cbz").exists()


def test_the_old_copy_is_kept_when_the_new_copy_is_missing(lib):
    move_id = _full_copy(lib)
    _copy(move_id)
    (lib["root"] / "new" / "Publisher" / "Hero" / "Hero 002 (2020).cbz").unlink()
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert (lib["src"] / "Publisher" / "Hero" / "Hero 002 (2020).cbz").exists()


# --- the manual mode ------------------------------------------------------------------------------------------------

def _manual(lib, target, accept=False, content=False):
    move_id = _move(lib, target, "manual", content_check=content)
    lm.run_scan(Ctx(), {"move_id": move_id, "step": "check"})
    with session_scope() as db:
        move = db.get(LibraryMove, move_id)
        return move_id, json.loads(move.result_json)


def test_manual_mode_with_every_file_there_switches_without_touching_the_old_folder(lib):
    import shutil

    target = lib["root"] / "by-hand"
    shutil.copytree(lib["src"], target, symlinks=True)
    before = sorted(str(p) for p in lib["src"].rglob("*"))
    move_id, result = _manual(lib, target, content=True)
    assert result["missing"] == 0 and result["different"] == 0 and result["compared"] == 2
    with session_scope() as db:
        lm.switch_manual(db, db.get(LibraryMove, move_id), accept_missing=False)
        assert db.get(Library, lib["id"]).path == str(target)
        assert db.get(Comic, lib["comics"][0]).path.startswith(str(target) + "/")
    assert sorted(str(p) for p in lib["src"].rglob("*")) == before
    assert _status(move_id).status == lm.DONE


def test_manual_mode_lists_missing_and_different_files_and_switches_only_when_accepted(lib):
    import shutil

    target = lib["root"] / "by-hand"
    shutil.copytree(lib["src"], target, symlinks=True)
    (target / "Publisher" / "Hero" / "Hero 001 (2020).cbz").unlink()
    with open(target / "Publisher" / "Hero" / "Hero 002 (2020).cbz", "ab") as fh:
        fh.write(b"more")
    move_id, result = _manual(lib, target)
    assert (result["missing"], result["different"]) == (1, 1)
    with session_scope() as db:
        move = db.get(LibraryMove, move_id)
        listed = {r["rel"]: r["state"] for r in lm.file_list(db, move, (lm.MISSING, lm.DIFFERENT))}
        assert listed == {"Publisher/Hero/Hero 001 (2020).cbz": lm.MISSING,
                          "Publisher/Hero/Hero 002 (2020).cbz": lm.DIFFERENT}
        with pytest.raises(lm.MoveError, match="missing or different"):
            lm.switch_manual(db, move, accept_missing=False)
        lm.switch_manual(db, move, accept_missing=True)
        missing = db.get(Comic, lib["comics"][0])
        assert missing.missing and missing.path == str(target / "Publisher" / "Hero" / "Hero 001 (2020).cbz")


# --- the shared rewrite and the API ---------------------------------------------------------------------------------

def test_rewrite_root_never_touches_a_neighbour_with_the_same_prefix(lib):
    with session_scope() as db:
        neighbour = Library(name=f"Neighbour {lib['root'].name}", path=str(lib["src"]) + "-2", kind="comic")
        db.add(neighbour)
        db.flush()
        comic = db.get(Comic, lib["comics"][0])
        db.add(Comic(library_id=neighbour.id, path=str(lib["src"]) + "-2/Other 001.cbz", file_name="Other 001.cbz",
                     file_ext="cbz", file_size=1, file_mtime=1.0))
        db.flush()
        changed = lm.rewrite_root(db, str(lib["src"]), str(lib["root"] / "new"))
        from sqlalchemy import text

        # read back from the database, not from the objects in the session (the rewrite is plain SQL)
        paths = dict(db.execute(text("SELECT id, path FROM libraries WHERE id IN (:a, :b)"),
                                {"a": lib["id"], "b": neighbour.id}).all())
        assert paths == {lib["id"]: str(lib["root"] / "new"), neighbour.id: str(lib["src"]) + "-2"}
        comic_paths = [p for (p,) in db.execute(text("SELECT path FROM comics WHERE library_id IN (:a, :b) "
                                                     "ORDER BY path"), {"a": lib["id"], "b": neighbour.id})]
        assert str(lib["src"]) + "-2/Other 001.cbz" in comic_paths
        assert comic.path not in comic_paths and comic.path.replace(str(lib["src"]), str(lib["root"] / "new")) \
            in comic_paths
        assert changed["libraries.path"] == 1
        db.rollback()


def test_api_flow_copy_mode(lib, monkeypatch):
    from app.main import app
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "mover-admin")) is None:
            db.add(User(username="mover-admin", password_hash=hash_password("mover-admin-pass-1"), is_admin=True))
    queued: list[tuple[str, dict]] = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append((t, p)) or 0)
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "mover-admin", "password": "mover-admin-pass-1"},
                           headers=H).status_code == 200
        url = f"/api/admin/libraries/{lib['id']}/move"
        assert client.post(url, json={"target": str(lib["root"] / "new"), "mode": "copy"}).status_code == 403  # CSRF
        res = client.post(url, json={"target": str(lib["root"] / "new"), "mode": "copy"}, headers=H)
        assert res.status_code == 200, res.text
        move_id = res.json()["id"]
        assert queued[-1] == ("library_move_scan", {"move_id": move_id, "step": "measure"})
        assert client.post(url, json={"target": str(lib["root"] / "x"), "mode": "copy"}, headers=H).status_code == 409
        lm.run_scan(Ctx(), queued[-1][1])
        page = client.get("/api/admin/library-moves", headers=H).json()
        mine = next(m for m in page if m["id"] == move_id)
        assert mine["status"] == "planned" and mine["actions"] == ["start", "measure", "cancel"]
        assert mine["plan"]["files"] == 7
        # the library's path cannot be edited meanwhile
        assert client.patch(f"/api/admin/libraries/{lib['id']}", json={"path": str(lib["root"] / "y")},
                            headers=H).status_code == 409
        assert client.post(f"/api/admin/library-moves/{move_id}/start", headers=H).status_code == 200
        assert queued[-1] == ("library_move", {"move_id": move_id, "step": "copy"})
        lm.run_job(Ctx(), queued[-1][1])
        detail = client.get(f"/api/admin/library-moves/{move_id}", headers=H).json()
        assert detail["status"] == "switched" and detail["actions"] == ["remove_old", "keep_old"]
        libs = client.get("/api/admin/libraries", headers=H).json()
        assert next(x for x in libs if x["id"] == lib["id"])["path"] == str(lib["root"] / "new")
        comic = client.get(f"/api/comics/{lib['comics'][0]}", headers=H).json()
        assert comic["path"].startswith(str(lib["root"] / "new"))
        assert client.post(f"/api/admin/library-moves/{move_id}/remove-old", headers=H).status_code == 200
        lm.run_job(Ctx(), queued[-1][1])
        assert client.get(f"/api/admin/library-moves/{move_id}", headers=H).json()["status"] == "done"
        files = client.get(f"/api/admin/library-moves/{move_id}/files?state=failed&download=1", headers=H)
        assert files.status_code == 200 and files.text == ""


def test_api_manual_mode_lists_and_downloads_missing_files(lib, monkeypatch):
    from app.main import app
    from app.security import hash_password

    target = lib["root"] / "by-hand"
    (target / "Publisher" / "Hero").mkdir(parents=True)
    (target / "Publisher" / "Hero" / "Hero 002 (2020).cbz").write_bytes(
        (lib["src"] / "Publisher" / "Hero" / "Hero 002 (2020).cbz").read_bytes())
    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "mover-admin")) is None:
            db.add(User(username="mover-admin", password_hash=hash_password("mover-admin-pass-1"), is_admin=True))
    queued = []

    def enqueue(job_type, params=None, **kw):
        """Writes a row in a session of its own, as jobs.enqueue does (a request holding a write open would make it
        wait for SQLite's busy timeout); stored as done so no later test runs it."""
        queued.append((job_type, params))
        with session_scope() as other:
            job = Job(type=job_type, status="done", params_json=json.dumps(params))
            other.add(job)
            other.flush()
            return job.id

    monkeypatch.setattr(jobs, "enqueue", enqueue)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "mover-admin", "password": "mover-admin-pass-1"}, headers=H)
        res = client.post(f"/api/admin/libraries/{lib['id']}/move", json={"target": str(target), "mode": "manual"},
                          headers=H)
        move_id = res.json()["id"]
        lm.run_scan(Ctx(), queued[-1][1])
        listed = client.get(f"/api/admin/library-moves/{move_id}/files?state=missing", headers=H).json()["files"]
        assert [f["rel"] for f in listed] == ["Publisher/Hero/Hero 001 (2020).cbz"]
        text_ = client.get(f"/api/admin/library-moves/{move_id}/files?state=missing&download=1", headers=H).text
        assert text_.startswith("Publisher/Hero/Hero 001 (2020).cbz\tmissing\t")
        # "Check again" with the content comparison switched on (a write in the request before the job is queued)
        res = client.post(f"/api/admin/library-moves/{move_id}/verify", json={"content_check": True}, headers=H)
        assert res.status_code == 200 and queued[-1] == ("library_move_scan", {"move_id": move_id, "step": "check"})
        lm.run_scan(Ctx(), queued[-1][1])
        assert client.post(f"/api/admin/library-moves/{move_id}/switch", json={}, headers=H).status_code == 400
        res = client.post(f"/api/admin/library-moves/{move_id}/switch", json={"accept_missing": True}, headers=H)
        assert res.status_code == 200 and res.json()["status"] == "done"


def test_uploads_and_dump_accepts_into_a_library_being_copied_are_refused(lib):
    from fastapi import HTTPException
    from starlette.requests import Request

    from app.services import organizer, upload_guard

    request = Request({"type": "http", "headers": [], "method": "PUT", "path": "/"})
    with session_scope() as db:
        lm._active[lib["id"]] = str(lib["src"])
        try:
            with pytest.raises(HTTPException) as refused:
                upload_guard.UploadGuard(db, request, lib["src"] / "Publisher")
            assert refused.value.status_code == 409 and refused.value.detail == lm.LOCKED
            item = OrganizeItem(comic_id=lib["comics"][0], library_id=lib["id"], status="queued")
            with pytest.raises(RuntimeError, match="being moved"):
                organizer.apply_item(db, item)
            db.rollback()
        finally:
            lm._active.clear()
        upload_guard.UploadGuard(db, request, lib["src"] / "Publisher")  # free again


def test_a_library_holding_an_app_folder_is_not_moved(lib, monkeypatch):
    from pathlib import Path as P

    monkeypatch.setattr(lm, "_app_folders", lambda db: [("the reader cache", P(lib["src"]) / "reallibrary-cache")])
    with pytest.raises(lm.MoveError, match="app's own folders is inside"):
        _move(lib, lib["root"] / "new")


# --- data safety: the old copy is never the live copy -------------------------------------------------------------

def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder`` (links not followed) with its bytes; links as their text."""
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_symlink():
            out[str(p.relative_to(folder))] = os.readlink(p).encode()
        elif p.is_file():
            out[str(p.relative_to(folder))] = p.read_bytes()
    return out


def _switched(lib) -> tuple[int, Path]:
    move_id = _full_copy(lib)
    assert _copy(move_id).startswith("Copied")
    assert _status(move_id).status == lm.SWITCHED
    return move_id, lib["root"] / "new"


def test_remove_old_deletes_nothing_when_the_old_folder_became_a_link_to_the_new_one(lib):
    import shutil

    move_id, new = _switched(lib)
    before = _tree(new)
    shutil.rmtree(lib["src"])
    os.symlink(new, lib["src"])  # e.g. a link left so that old paths keep working
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert _tree(new) == before  # every file of the library is still there
    assert jobs.is_stopped_result(result) and "same place on disk" in result
    with session_scope() as db:
        problem = lm.describe(db, db.get(LibraryMove, move_id))["old_copy_problem"]
    assert problem and "same place on disk" in problem
    move = _status(move_id)
    assert move.status == lm.SWITCHED and "same place on disk" in move.message


def test_remove_old_keeps_files_of_a_subfolder_that_leads_into_the_new_copy(lib):
    import shutil

    move_id, new = _switched(lib)
    before = _tree(new)
    shutil.rmtree(lib["src"] / "Publisher")
    os.symlink(new / "Publisher", lib["src"] / "Publisher")  # a partial alias: one subfolder only
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert _tree(new) == before
    report = json.loads(_status(move_id).result_json)
    kept = {k["rel"]: k["error"] for k in report["kept"]}
    assert "Publisher/Hero/Hero 001 (2020).cbz" in kept and "link" in kept["Publisher/Hero/Hero 001 (2020).cbz"]
    assert not (lib["src"] / "My notes").exists()  # the rest of the old copy did go
    assert "kept" in result and _status(move_id).status == lm.SWITCHED  # still tracked: not reported as done


def test_remove_old_never_deletes_a_name_of_the_new_file_itself(lib):
    """The same file under both names (here a hard link; a bind mount or the new disk mounted at the old place show
    the same): device and inode are compared, never only size and date."""
    move_id, new = _switched(lib)
    old_note = lib["src"] / "My notes" / "Note.md"
    old_note.unlink()
    os.link(new / "My notes" / "Note.md", old_note)
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert old_note.exists()
    kept = {k["rel"]: k["error"] for k in json.loads(_status(move_id).result_json)["kept"]}
    assert "same file as the new copy" in kept["My notes/Note.md"]


def test_remove_old_refuses_while_a_library_uses_the_old_folder_again(lib):
    move_id, new = _switched(lib)
    before = _tree(lib["src"])
    with session_scope() as db:
        db.get(Library, lib["id"]).path = str(lib["src"])  # e.g. restored from a backup or edited back
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert _tree(lib["src"]) == before
    assert jobs.is_stopped_result(result) and "uses a folder" in result
    with session_scope() as db:
        db.get(Library, lib["id"]).path = str(new)


def test_remove_old_refuses_when_the_old_folder_leads_elsewhere_than_at_the_switch(lib, tmp_path):
    import shutil

    move_id, new = _switched(lib)
    elsewhere = tmp_path / "a backup"
    shutil.copytree(lib["src"], elsewhere, symlinks=True)  # same sizes and dates
    before = _tree(elsewhere)
    shutil.rmtree(lib["src"])
    os.symlink(elsewhere, lib["src"])
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert jobs.is_stopped_result(result) and "leads somewhere else" in result
    assert _tree(elsewhere) == before


def test_remove_old_reads_the_new_copy_back_before_deleting_the_original(lib):
    """A new copy damaged after the switch (same size and date, other bytes): the original is kept."""
    move_id, new = _switched(lib)
    damaged = new / "Publisher" / "Hero" / "Hero 002 (2020).cbz"
    st = damaged.stat()
    with open(damaged, "r+b") as fh:
        fh.write(b"XX")
    os.utime(damaged, ns=(st.st_atime_ns, st.st_mtime_ns))
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert (lib["src"] / "Publisher" / "Hero" / "Hero 002 (2020).cbz").exists()
    kept = {k["rel"]: k["error"] for k in json.loads(_status(move_id).result_json)["kept"]}
    assert "differs from the verified copy" in kept["Publisher/Hero/Hero 002 (2020).cbz"]


def test_remove_old_again_after_a_partial_run_and_keep_old_closes_it(lib, monkeypatch):
    from app.main import app

    move_id, new = _switched(lib)
    note = lib["src"] / "My notes" / "Note.md"
    note.write_text("changed after the switch")
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert _status(move_id).status == lm.SWITCHED and note.exists()
    with session_scope() as db:
        rows = db.scalars(select(LibraryMoveFile).where(LibraryMoveFile.move_id == move_id,
                                                        LibraryMoveFile.at_switch, LibraryMoveFile.kind != "dir"))
        assert [r.rel for r in rows] == ["My notes/Note.md"]  # removed files are no longer tracked
    _admin_user()
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: 0)
    with TestClient(app) as client:
        _login(client)
        res = client.post(f"/api/admin/library-moves/{move_id}/keep-old", headers=H)
        assert res.status_code == 200 and res.json()["status"] == "done" and res.json()["result"]["kept_old"]
    assert note.exists()


# --- data safety: no switch with a file that is not proved in the new folder -------------------------------------

def _grow_during_read(monkeypatch, name: str, times: int = 1):
    """The source file ``name`` gets bytes appended while it is being copied (``times`` copies, then it is quiet)."""
    real = lm.copy_file
    seen = {"n": 0}

    def copy(src, temp, progress=None):
        if src.name != name or seen["n"] >= times:
            return real(src, temp, progress)
        seen["n"] += 1
        grown = []

        def grow(n):
            if progress:
                progress(n)
            if not grown:  # once per copy, after the first chunk was read
                grown.append(1)
                with open(src, "ab") as fh:
                    fh.write(b"GROWN")
                os.utime(src, ns=(1, 1_600_000_000_000_000_000 + seen["n"] * 1_000_000_000))
        return real(src, temp, grow)

    monkeypatch.setattr(lm, "copy_file", copy)
    return seen


def test_a_file_changing_while_it_is_read_is_copied_again_before_the_switch(lib, monkeypatch):
    move_id = _full_copy(lib)
    _grow_during_read(monkeypatch, "Hero 002 (2020).cbz")
    assert _copy(move_id).startswith("Copied")
    rel = "Publisher/Hero/Hero 002 (2020).cbz"
    new = lib["root"] / "new"
    assert (new / rel).read_bytes() == (lib["src"] / rel).read_bytes()
    assert set(_states(move_id).values()) <= {lm.VERIFIED, lm.GONE}


def test_a_file_that_keeps_changing_stops_the_run_and_the_library_stays(lib, monkeypatch):
    move_id = _full_copy(lib)
    _grow_during_read(monkeypatch, "Hero 002 (2020).cbz", times=1000)
    result = _copy(move_id)
    assert result == lm.KEEP_CHANGING and jobs.is_stopped_result(result)
    move = _status(move_id)
    assert move.status == lm.COPYING
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(lib["src"])
    assert _states(move_id)["Publisher/Hero/Hero 002 (2020).cbz"] == lm.PENDING


def test_the_switch_refuses_a_move_with_rows_not_verified(lib):
    move_id = _full_copy(lib)
    with pytest.raises(jobs.JobStopped):
        _copy(move_id, Ctx(stop_after=3))
    with session_scope() as db:
        with pytest.raises(lm.MoveConflict, match="not verified"):
            lm.switch(db, db.get(LibraryMove, move_id))
        db.rollback()
        assert db.get(Library, lib["id"]).path == str(lib["src"])


def test_the_final_passes_copy_rows_left_pending(lib, monkeypatch):
    """A pass that leaves a row pending (its file changed while it was read) is followed by another pass."""
    move_id = _full_copy(lib)
    real = lm._copy_row
    left = {"once": False}

    def leave_one_pending(run, row):
        if row.rel == "My notes/Note.md" and not left["once"]:
            left["once"] = True
            lm._set(run.db, row.id, state=lm.PENDING, error="Changed while it was copied: copied again later")
            return
        return real(run, row)

    monkeypatch.setattr(lm, "_copy_row", leave_one_pending)
    assert _copy(move_id).startswith("Copied")
    assert (lib["root"] / "new" / "My notes" / "Note.md").read_text() == "my own note"


def test_disk_full_keeps_every_verified_row(lib, monkeypatch):
    move_id = _full_copy(lib)
    real = lm.copy_file
    calls = []

    def full(src, temp, progress=None):
        calls.append(src)
        if len(calls) == 3:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(src, temp, progress)

    monkeypatch.setattr(lm, "copy_file", full)
    assert _copy(move_id) == lm.DISK_FULL
    verified = {r for r, s in _states(move_id).items() if s == lm.VERIFIED}
    assert len([c for c in calls[:2]]) == 2 and verified
    with session_scope() as db:
        rows = {r.rel: r for r in db.scalars(select(LibraryMoveFile).where(LibraryMoveFile.move_id == move_id))}
    assert all(rows[r].sha256 and rows[r].created for r in verified if rows[r].kind == "file")
    copied = []
    monkeypatch.setattr(lm, "copy_file", lambda src, temp, progress=None: copied.append(src) or real(src, temp, progress))
    assert _copy(move_id).startswith("Copied")
    assert not {str(lib["src"] / r) for r in verified} & {str(p) for p in copied}


def test_progress_moves_while_one_big_file_is_copied(lib, monkeypatch):
    move_id = _full_copy(lib)
    with session_scope() as db:
        move = db.get(LibraryMove, move_id)
        run = lm._Run(Ctx(), db, move)
        start = lm._live[move_id]["bytes_done"]
        clock = {"t": 1000.0}
        monkeypatch.setattr(lm.time, "monotonic", lambda: clock["t"])
        run._shown = 0.0
        clock["t"] += 5
        run.add_bytes(4096)  # one chunk of a big file, seconds after the last update
        assert lm._live[move_id]["bytes_done"] == start + 4096
        lm._live.pop(move_id, None)


# --- the target folder: resolved paths, never a link ----------------------------------------------------------------

def test_a_target_that_is_a_link_is_refused(lib):
    os.symlink(lib["src"] / "Empty folder", lib["root"] / "into-source")
    with pytest.raises(lm.MoveError, match="symbolic link|inside the library"):
        _move(lib, lib["root"] / "into-source")
    (lib["root"] / "elsewhere").mkdir()
    os.symlink(lib["root"] / "elsewhere", lib["root"] / "to-elsewhere")
    with pytest.raises(lm.MoveError, match="symbolic link"):
        _move(lib, lib["root"] / "to-elsewhere")
    assert sorted(os.listdir(lib["src"] / "Empty folder")) == []


def test_a_target_reached_through_a_linked_parent_is_checked_where_it_really_is(lib):
    os.symlink(lib["src"], lib["root"] / "alias")  # /alias/new is really inside the library
    with pytest.raises(lm.MoveError, match="inside the library"):
        _move(lib, lib["root"] / "alias" / "new")
    assert not (lib["src"] / "new").exists()


def test_a_library_reached_through_a_link_is_checked_where_it_really_is(lib):
    real = lib["root"] / "real-src"
    lib["src"].rename(real)
    os.symlink(real, lib["src"])  # the library's path is a link
    with pytest.raises(lm.MoveError, match="inside the library"):
        _move(lib, real / "new")
    with pytest.raises(lm.MoveError, match="folder already"):
        _move(lib, real)


def test_a_library_path_with_a_trailing_slash_switches(lib):
    with session_scope() as db:
        db.get(Library, lib["id"]).path = str(lib["src"]) + "/"
    move_id = _full_copy(lib)
    assert _copy(move_id).startswith("Copied")
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path.rstrip("/") == str(lib["root"] / "new")


# --- a cancelled move taken up again ------------------------------------------------------------------------------

def test_a_reopened_move_never_replaces_a_file_changed_in_the_kept_partial_copy(lib):
    move_id = _full_copy(lib)
    rows = len(_states(move_id))
    with pytest.raises(jobs.JobStopped):
        _copy(move_id, Ctx(stop_after=rows - 1))
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.CANCELLED  # cancelled, the partial copy kept
    new = lib["root"] / "new"
    mine = new / "My notes" / "Note.md"
    mine.write_text("the user's own, longer text put here after the cancel")
    damaged = new / "Publisher" / "Hero" / "Hero 001 (2020).cbz"
    st = damaged.stat()
    with open(damaged, "r+b") as fh:
        fh.write(b"XX")  # same size and date, other bytes: the copy kept there is not trusted
    os.utime(damaged, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert _move(lib, new) == move_id
    _measure(move_id)
    _start(move_id)
    result = _copy(move_id)
    assert result == "Stopped: 1 files could not be copied; see Admin → Libraries"
    assert mine.read_text() == "the user's own, longer text put here after the cancel"
    with session_scope() as db:
        failed = lm.file_list(db, db.get(LibraryMove, move_id), (lm.FAILED,))
        assert [f["rel"] for f in failed] == ["My notes/Note.md"] and "never replaced" in failed[0]["error"]
        assert db.get(Library, lib["id"]).path == str(lib["src"])
    assert damaged.read_bytes() == (lib["src"] / "Publisher" / "Hero" / "Hero 001 (2020).cbz").read_bytes()


# --- the switch: every stored path, markers, the manual check ------------------------------------------------------

def test_the_switch_rewrites_paths_of_every_job_and_path_keys(lib):
    src, new = lib["src"], lib["root"] / "new"
    with session_scope() as db:
        job = Job(type="scan_paths", status="interrupted", params_json=json.dumps({"paths": [str(src / "b.cbz")]}))
        db.add(job)
        db.add(Setting(key="_move_test_keys", value=json.dumps({str(src / "x.zip"): 1, "/elsewhere/y.zip": 2})))
        db.flush()
        job_id = job.id
    move_id = _full_copy(lib)
    _copy(move_id)
    with session_scope() as db:
        assert json.loads(db.get(Job, job_id).params_json)["paths"] == [str(new / "b.cbz")]
        assert json.loads(db.get(Setting, "_move_test_keys").value) == {str(new / "x.zip"): 1, "/elsewhere/y.zip": 2}
        db.delete(db.get(Job, job_id))
        db.delete(db.get(Setting, "_move_test_keys"))


def test_a_marker_left_by_a_cut_off_switch_is_removed_at_the_next_start(lib):
    move_id, new = _switched(lib)
    with session_scope() as db:
        lm._write_marker(db.get(LibraryMove, move_id))  # the crash came between the commit and the removal
    assert (new / lm.MARKER).exists()
    with session_scope() as db:
        assert lm.drop_stale_markers(db) >= 1
    assert not (new / lm.MARKER).exists()


def test_the_manual_switch_looks_at_the_new_folder_again(lib):
    import shutil

    target = lib["root"] / "by-hand"
    shutil.copytree(lib["src"], target, symlinks=True)
    move_id, result = _manual(lib, target)
    assert result["missing"] == 0
    (target / "Publisher" / "Hero" / "Hero 002 (2020).cbz").unlink()  # gone after the check
    with session_scope() as db:
        with pytest.raises(lm.MoveError, match="changed since the check"):
            lm.switch_manual(db, db.get(LibraryMove, move_id), accept_missing=True)
        db.rollback()
        assert db.get(Library, lib["id"]).path == str(lib["src"])


# --- the old copy stays apart from libraries and the app's folders ------------------------------------------------

def _admin_user():
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "mover-admin")) is None:
            db.add(User(username="mover-admin", password_hash=hash_password("mover-admin-pass-1"), is_admin=True))
        if db.scalar(select(User).where(User.username == "mover-reader")) is None:
            db.add(User(username="mover-reader", password_hash=hash_password("mover-reader-pass-1"), is_admin=False))


def _login(client, who="mover-admin"):
    res = client.post("/api/auth/login", json={"username": who, "password": f"{who}-pass-1"}, headers=H)
    assert res.status_code == 200, res.text


def test_a_library_cannot_be_pointed_at_or_added_in_a_tracked_old_copy(lib, monkeypatch):
    from app.main import app

    move_id, new = _switched(lib)
    _admin_user()
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: 0)
    with TestClient(app) as client:
        _login(client)
        res = client.patch(f"/api/admin/libraries/{lib['id']}", json={"path": str(lib["src"])}, headers=H)
        assert res.status_code == 409 and "old copy" in res.json()["detail"]
        res = client.post("/api/admin/libraries", json={"name": "Again", "path": str(lib["src"] / "Publisher")},
                          headers=H)
        assert res.status_code == 409 and "old copy" in res.json()["detail"]
        res = client.post("/api/admin/libraries", json={"name": "Around", "path": str(lib["root"])}, headers=H)
        assert res.status_code in (400, 409)  # holds the old copy (and the new folder)
        with session_scope() as db:
            assert db.get(Library, lib["id"]).path == str(new)
        res = client.post(f"/api/admin/library-moves/{move_id}/keep-old", headers=H)
        assert res.status_code == 200
        res = client.patch(f"/api/admin/libraries/{lib['id']}", json={"path": str(lib["src"])}, headers=H)
        assert res.status_code == 200  # not tracked any more: the user's folder again
    with session_scope() as db:
        db.get(Library, lib["id"]).path = str(new)


def test_remove_old_is_refused_by_the_api_with_the_reason(lib, monkeypatch):
    import shutil

    from app.main import app

    move_id, new = _switched(lib)
    shutil.rmtree(lib["src"])
    os.symlink(new, lib["src"])
    _admin_user()
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append(p) or 0)
    with TestClient(app) as client:
        _login(client)
        res = client.post(f"/api/admin/library-moves/{move_id}/remove-old", headers=H)
        assert res.status_code == 409 and "same place on disk" in res.json()["detail"]
        assert not [p for p in queued if isinstance(p, dict) and p.get("move_id") == move_id]
        page = client.get(f"/api/admin/library-moves/{move_id}", headers=H).json()
        assert "same place on disk" in page["old_copy_problem"]


def test_every_move_route_needs_an_admin(lib, monkeypatch):
    from app.api import library_moves
    from app.main import app

    _admin_user()
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: 0)
    routes = [(m, r.path) for r in library_moves.router.routes for m in r.methods]
    assert len(routes) >= 12
    with TestClient(app) as client:
        for method, path in routes:
            url = path.replace("{library_id}", str(lib["id"])).replace("{move_id}", "1")
            res = client.request(method, url, json={}, headers=H)
            assert res.status_code == 401, (method, url, res.status_code)
        _login(client, "mover-reader")
        for method, path in routes:
            url = path.replace("{library_id}", str(lib["id"])).replace("{move_id}", "1")
            res = client.request(method, url, json={"target": "/x", "mode": "copy"}, headers=H)
            assert res.status_code == 403, (method, url, res.status_code)
    with session_scope() as db:
        assert db.scalar(select(LibraryMove).where(LibraryMove.library_id == lib["id"])) is None


# --- the verification model: a copy counts only while it holds the source's bytes as they are now ------------------

def _first_pass(move_id: int) -> None:
    """One copy pass only (as a run stopped right after it): every entry copied and verified, no final passes."""
    with session_scope() as db:
        run = lm._Run(Ctx(), db, db.get(LibraryMove, move_id))
        lm._copy_pass(run)


def _rewrite_same_size(path: Path, data: bytes, mtime_ns: int | None = None) -> None:
    """``path`` gets other bytes of the same length; its date is set to ``mtime_ns`` (None: kept exactly, as a
    rewrite within one tick of a coarse clock, or a tool that restores dates, leaves it)."""
    st = os.stat(path)
    assert len(data) == st.st_size
    path.write_bytes(data)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns if mtime_ns is None else mtime_ns))


NOTE = "My notes/Note.md"


def test_a_source_rewritten_with_the_same_size_a_second_later_is_copied_again(lib):
    """The copy in the new folder was made from the old bytes; the source then got other bytes of the same size and
    a date one second later. "Continue" must copy it again, never confirm the old copy by a loose date compare."""
    move_id = _full_copy(lib)
    _first_pass(move_id)
    note = lib["src"] / NOTE
    _rewrite_same_size(note, b"MY OWN NOTE", os.stat(note).st_mtime_ns + 1_000_000_000)
    assert _copy(move_id).startswith("Copied")
    assert _status(move_id).status == lm.SWITCHED
    assert (lib["root"] / "new" / NOTE).read_bytes() == b"MY OWN NOTE"


def test_remove_old_never_deletes_the_only_copy_of_newer_bytes(lib):
    """The same rewrite, then "Remove the old copy": the old file may go only when the new folder holds its bytes."""
    move_id = _full_copy(lib)
    _first_pass(move_id)
    note = lib["src"] / NOTE
    _rewrite_same_size(note, b"MY OWN NOTE", os.stat(note).st_mtime_ns + 1_000_000_000)
    assert _copy(move_id).startswith("Copied")
    new = lib["root"] / "new" / NOTE
    assert new.read_bytes() == b"MY OWN NOTE"  # the newer bytes are in the library's folder now
    # the new copy is then changed behind the app's back (same size, its date restored): the old file is the only
    # place left with those bytes, so remove-old's own read of the new copy must keep it
    _rewrite_same_size(new, b"XX OWN NOTE")
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert note.read_bytes() == b"MY OWN NOTE"
    kept = {k["rel"]: k["error"] for k in json.loads(_status(move_id).result_json)["kept"]}
    assert "missing or differs" in kept[NOTE] and _status(move_id).status == lm.SWITCHED


def test_a_rewrite_with_the_same_size_and_date_during_the_copy_is_caught_by_the_final_pass(lib):
    """A source rewritten within the same clock tick (same size, same date: stat sees nothing) right after it was
    copied: its date lies close to the moment it was hashed, so the final pass reads it again and copies it again."""
    move_id = _full_copy(lib)
    _first_pass(move_id)
    _rewrite_same_size(lib["src"] / NOTE, b"MY OWN NOTE")
    assert _copy(move_id).startswith("Copied")
    assert (lib["root"] / "new" / NOTE).read_bytes() == b"MY OWN NOTE"


def test_the_final_pass_reads_again_only_recently_written_sources(lib, monkeypatch):
    for p in lib["src"].rglob("*"):
        if p.is_file() and not p.is_symlink() and "#recycle" not in str(p):
            os.utime(p, ns=(1_500_000_000_000_000_000, 1_500_000_000_000_000_000))  # written long ago
    os.utime(lib["src"] / NOTE)  # written just now
    move_id = _full_copy(lib)
    _first_pass(move_id)
    read = []
    real = lm._sha_of
    monkeypatch.setattr(lm, "_sha_of", lambda path: read.append(Path(path)) or real(path))
    with session_scope() as db:
        assert lm._recheck_recent(lm._Run(Ctx(), db, db.get(LibraryMove, move_id))) == 0
    assert read == [lib["src"] / NOTE]


def test_remove_old_reads_the_old_file_too(lib):
    """An old file rewritten after the switch with the same size and its date restored (a tool that keeps dates, a
    coarse clock): size and date agree with the record, the bytes do not; it is kept."""
    move_id, new = _switched(lib)
    note = lib["src"] / NOTE
    _rewrite_same_size(note, b"MY OWN NOTE")
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert note.read_bytes() == b"MY OWN NOTE" and (new / NOTE).read_bytes() == b"my own note"
    kept = {k["rel"]: k["error"] for k in json.loads(_status(move_id).result_json)["kept"]}
    assert "content differs" in kept[NOTE]
    assert _status(move_id).status == lm.SWITCHED


def test_a_target_that_stores_coarse_dates_is_compared_with_what_it_stored(lib, monkeypatch):
    """A file system with a 2-second clock (FAT/exFAT) rounds the copy's date: the move records the date read back
    from the target and compares that exactly, so the copy is neither lost nor copied again round after round."""
    real = os.utime

    def coarse(path, *a, ns=None, **kw):
        if ns is not None and lm.TEMP_PREFIX in os.fspath(path):
            ns = tuple(v // 2_000_000_000 * 2_000_000_000 for v in ns)
        return real(path, *a, ns=ns, **kw) if ns is not None else real(path, *a, **kw)

    monkeypatch.setattr(os, "utime", coarse)
    copied = []
    real_copy = lm.copy_file
    monkeypatch.setattr(lm, "copy_file",
                        lambda src, temp, progress=None: copied.append(src) or real_copy(src, temp, progress))
    move_id = _full_copy(lib)
    assert _copy(move_id).startswith("Copied")
    assert len(copied) == len(set(copied))  # every file copied once
    with session_scope() as db:
        row = db.scalar(select(LibraryMoveFile).where(LibraryMoveFile.move_id == move_id, LibraryMoveFile.rel == NOTE))
        assert row.copy_mtime_ns == os.lstat(lib["root"] / "new" / NOTE).st_mtime_ns
        assert row.copy_mtime_ns % 2_000_000_000 == 0 and row.hash_mtime_ns == os.lstat(lib["src"] / NOTE).st_mtime_ns
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert not (lib["src"] / NOTE).exists() and (lib["root"] / "new" / NOTE).read_text() == "my own note"


def test_a_copy_damaged_in_a_later_round_is_noticed_before_the_switch(lib, monkeypatch):
    """Copies are looked at in every final round and once more right before the switch, not only in the first. A
    copy changed by someone else is never replaced: the library stays where it is and the file is listed."""
    move_id = _full_copy(lib)
    new = lib["root"] / "new"
    calls = {"n": 0}
    real = lm._sync_source

    def damage_later(run):
        calls["n"] += 1
        if calls["n"] == 2:  # after the first comparison found everything settled
            with open(new / NOTE, "r+b") as fh:
                fh.truncate(3)
        return real(run)

    monkeypatch.setattr(lm, "_sync_source", damage_later)
    assert _copy(move_id) == _failed_message_one()
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(lib["src"])
        failed = lm.file_list(db, db.get(LibraryMove, move_id), (lm.FAILED,))
    assert [f["rel"] for f in failed] == [NOTE] and "never replaced" in failed[0]["error"]
    assert (new / NOTE).read_bytes() == b"my "


def _failed_message_one() -> str:
    return "Stopped: 1 files could not be copied; see Admin → Libraries"


def test_a_copy_deleted_right_before_the_switch_is_copied_again(lib, monkeypatch):
    """Deleted inside the hold after the last comparison (where the temp files are cleared, right before the last
    look at every copy)."""
    new = lib["root"] / "new"
    real = lm._drop_temps
    done = []

    def delete_once(db, move):
        if not done:
            done.append(1)
            (new / NOTE).unlink()
        return real(db, move)

    monkeypatch.setattr(lm, "_drop_temps", delete_once)
    move_id = _full_copy(lib)
    assert _copy(move_id).startswith("Copied")
    assert _status(move_id).status == lm.SWITCHED and (new / NOTE).read_text() == "my own note"


def _change_once_at_first_comparison(monkeypatch, change, at):
    """``change`` runs once, at the first final comparison: before the source is walked (``_sync_source``) or right
    after it (``_check_copies``), so the walk of that round has not seen it."""
    real = getattr(lm, at)
    calls = {"n": 0}

    def hook(run):
        calls["n"] += 1
        if calls["n"] == 1:
            change()
        return real(run)

    monkeypatch.setattr(lm, at, hook)


KIND_CHANGE_AT = pytest.mark.parametrize("at", ["_sync_source", "_check_copies"])


@KIND_CHANGE_AT
def test_a_folder_that_became_a_file_between_rounds_is_copied_as_a_file(lib, monkeypatch, at):
    import shutil

    src, new = lib["src"], lib["root"] / "new"

    def change():
        shutil.rmtree(src / "Publisher" / "Hero" / "Covers")
        (src / "Publisher" / "Hero" / "Covers").write_text("now a file")

    _change_once_at_first_comparison(monkeypatch, change, at)
    move_id = _full_copy(lib)
    # the folder's file left the library: its copy is kept inside the folder's copy, which therefore cannot make
    # room for the file; the move says so and never deletes the kept copy
    result = _copy(move_id)
    assert jobs.is_stopped_result(result), result
    assert _rows(move_id)["Publisher/Hero/Covers"].error == lm.KEPT_INSIDE
    assert (new / "Publisher" / "Hero" / "Covers" / "alt.jpg").read_bytes() == b"jpeg" * 100
    (new / "Publisher" / "Hero" / "Covers" / "alt.jpg").unlink()  # the user moves the kept copy away
    assert _copy(move_id).startswith("Copied"), _status(move_id).message
    assert (new / "Publisher" / "Hero" / "Covers").read_text() == "now a file"
    assert _tree(new) == {k: v for k, v in _tree(src).items() if not k.startswith("#")}


@KIND_CHANGE_AT
def test_a_file_that_became_a_folder_between_rounds_is_copied_as_a_folder(lib, monkeypatch, at):
    src, new = lib["src"], lib["root"] / "new"

    def change():
        (src / NOTE).unlink()
        (src / NOTE).mkdir()
        (src / NOTE / "inside.txt").write_text("inside")

    _change_once_at_first_comparison(monkeypatch, change, at)
    move_id = _full_copy(lib)
    assert _copy(move_id).startswith("Copied"), _status(move_id).message
    assert (new / NOTE / "inside.txt").read_text() == "inside"
    assert _tree(new) == {k: v for k, v in _tree(src).items() if not k.startswith("#")}


def test_cancel_removes_the_copy_of_an_entry_that_changed_kind(lib):
    import shutil

    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    shutil.rmtree(src / "Publisher" / "Hero" / "Covers")
    (src / "Publisher" / "Hero" / "Covers").write_text("now a file")
    with session_scope() as db:
        lm._sync_source(lm._Run(Ctx(), db, db.get(LibraryMove, move_id)))
    lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"})
    # the copy of the folder's file has no original any more (the folder is a file now): kept and listed
    assert sorted(str(p.relative_to(new)) for p in new.rglob("*")) == ["Publisher", "Publisher/Hero",
                                                                         "Publisher/Hero/Covers",
                                                                         "Publisher/Hero/Covers/alt.jpg"]
    kept = json.loads(_status(move_id).result_json)["kept"]
    assert {"rel": "Publisher/Hero/Covers/alt.jpg", "error": lm.NO_ORIGINAL} in kept
    assert (src / "Publisher" / "Hero" / "Covers").read_text() == "now a file"


def test_check_again_never_promotes_a_row_that_is_not_verified(lib):
    """A source changed after its copy (same size, a later date): the comparison sets the row pending with the new
    size and date; "Check again" must not call the old copy good because it matches the old hash."""
    move_id = _full_copy(lib)
    _first_pass(move_id)
    note = lib["src"] / NOTE
    _rewrite_same_size(note, b"MY OWN NOTE", os.stat(note).st_mtime_ns + 1_000_000_000)
    with session_scope() as db:
        lm._sync_source(lm._Run(Ctx(), db, db.get(LibraryMove, move_id)))
    assert _states(move_id)[NOTE] == lm.PENDING
    lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    assert _states(move_id)[NOTE] == lm.PENDING
    _copy(move_id)
    assert (lib["root"] / "new" / NOTE).read_bytes() == b"MY OWN NOTE"


def test_the_last_round_settles_when_nothing_changed_after_it(lib, monkeypatch):
    """A file that changes after each of the first FINAL_ROUNDS copy passes and then stays quiet: the comparison
    after the last pass finds nothing, and the library switches."""
    note = lib["src"] / NOTE
    real = lm._copy_pass
    passes = {"n": 0}

    def change_after(run, failed_too=True):
        out = real(run, failed_too)
        passes["n"] += 1
        if passes["n"] <= lm.FINAL_ROUNDS:
            note.write_text(f"version {passes['n']} of the note, longer each time" + "!" * passes["n"])
        return out

    monkeypatch.setattr(lm, "_copy_pass", change_after)
    move_id = _full_copy(lib)
    result = _copy(move_id)
    assert result.startswith("Copied"), result
    assert (lib["root"] / "new" / NOTE).read_bytes() == note.read_bytes()


def test_a_file_the_library_lists_inside_a_folder_a_move_leaves_behind_blocks_the_start(lib):
    hidden = _cbz(lib["src"] / "#recycle" / "Hero 003 (2020).cbz")
    with session_scope() as db:
        comic = Comic(library_id=lib["id"], path=str(hidden), file_name=hidden.name, file_ext="cbz",
                      file_size=hidden.stat().st_size, file_mtime=hidden.stat().st_mtime)
        db.add(comic)
    move_id = _move(lib, lib["root"] / "new")
    plan = _measure(move_id)
    listed = {u["rel"]: u["error"] for u in plan["unstorable"]}
    assert "system folder a move leaves behind" in listed.get("#recycle/Hero 003 (2020).cbz", "")
    with pytest.raises(lm.MoveError, match="cannot be moved"):
        _start(move_id)


def test_an_error_after_the_switch_commit_still_reports_the_switch(lib, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("a cache could not be cleared")

    monkeypatch.setattr(lm, "_after_switch", broken)
    move_id = _full_copy(lib)
    assert _copy(move_id).startswith("Copied")
    assert _status(move_id).status == lm.SWITCHED
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(lib["root"] / "new")


# --- the manual mode: every kind of file the database lists ---------------------------------------------------------

@pytest.fixture
def media(lib):
    """An audiobook folder, a video course folder (a lesson with a subtitle file, an attachment) and a podcast
    folder (an episode with audio and video, an extracted audio file) in the library, with their rows."""
    from app.models import (Audiobook, AudioTrack, Podcast, PodcastEpisode, PodcastExtract, VideoCourse,
                            VideoLesson)

    src = lib["src"]
    files = {"Audio/Tale/01.mp3": b"a" * 10, "Courses/Basics/01 Intro.mp4": b"v" * 20,
             "Courses/Basics/01 Intro.en.srt": b"1\n", "Courses/Basics/slides.pdf": b"%PDF",
             "Shows/Talk/Ep 1.mp3": b"e" * 30, "Shows/Talk/Ep 1.mp4": b"E" * 40, "Shows/Talk/Ep 2.m4a": b"x" * 5}
    for rel, data in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(data)
    with session_scope() as db:
        book = Audiobook(library_id=lib["id"], path=str(src / "Audio" / "Tale"), title="Tale", is_folder=True)
        course = VideoCourse(library_id=lib["id"], path=str(src / "Courses" / "Basics"), title="Basics",
                             attachments_json=json.dumps([{"rel_path": "slides.pdf", "size": 4}]))
        show = Podcast(library_id=lib["id"], path=str(src / "Shows" / "Talk"), title="Talk")
        db.add_all([book, course, show])
        db.flush()
        db.add_all([AudioTrack(audiobook_id=book.id, idx=0, rel_path="01.mp3", size=10),
                    VideoLesson(course_id=course.id, rel_path="01 Intro.mp4", size=20,
                                subtitles_json=json.dumps([{"rel_path": "01 Intro.en.srt", "lang": "en"}])),
                    PodcastEpisode(podcast_id=show.id, key="Ep 1", audio_rel="Ep 1.mp3", audio_size=30,
                                   video_rel="Ep 1.mp4", video_size=40),
                    PodcastExtract(podcast_id=show.id, key="Ep 2", video_rel="Ep 2.mp4", audio_rel="Ep 2.m4a")])
        ids = (book.id, course.id, show.id)
    yield {"files": files, "ids": ids}
    with session_scope() as db:
        for model, rid in zip((Audiobook, VideoCourse, Podcast), ids):
            row = db.get(model, rid)
            if row is not None:
                db.delete(row)


def test_known_files_lists_tracks_lessons_subtitles_attachments_and_podcast_episodes(lib, media):
    with session_scope() as db:
        known = lm.known_files(db, lib["id"], lib["src"])
    for rel, data in media["files"].items():
        assert rel in known, rel
    assert known["Shows/Talk/Ep 1.mp4"] == 40 and known["Shows/Talk/Ep 1.mp3"] == 30
    assert known["Courses/Basics/slides.pdf"] == 4 and known["Audio/Tale/01.mp3"] == 10


def test_manual_mode_flags_missing_podcast_episodes_and_marks_missing_items(lib, media):
    import shutil

    from app.models import Podcast, VideoCourse

    target = lib["root"] / "by-hand"
    shutil.copytree(lib["src"], target, symlinks=True)
    (target / "Shows" / "Talk" / "Ep 1.mp4").unlink()
    shutil.rmtree(target / "Courses")
    move_id, result = _manual(lib, target)
    with session_scope() as db:
        listed = {r["rel"] for r in lm.file_list(db, db.get(LibraryMove, move_id), (lm.MISSING,))}
    assert {"Shows/Talk/Ep 1.mp4", "Courses/Basics/01 Intro.mp4", "Courses/Basics/01 Intro.en.srt",
            "Courses/Basics/slides.pdf"} <= listed
    with session_scope() as db:
        lm.switch_manual(db, db.get(LibraryMove, move_id), accept_missing=True)
    with session_scope() as db:
        assert db.get(VideoCourse, media["ids"][1]).missing  # its whole folder is missing
        assert not db.get(Podcast, media["ids"][2]).missing  # one file of it: found by the next scan


def test_a_copy_changed_by_someone_while_its_replacement_is_made_is_kept(lib, monkeypatch):
    """The move's own outdated copy is replaced only if it is still the move's when the new copy is ready: a copy
    that takes hours leaves time for someone to write into the new folder."""
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (lib["src"] / NOTE).write_text("a longer version of my own note")
    theirs = lib["root"] / "new" / NOTE
    real = lm.copy_file

    def copy(src, temp, progress=None):
        out = real(src, temp, progress)
        if src.name == "Note.md":
            theirs.write_text("written into the new folder by someone during the copy")
        return out

    monkeypatch.setattr(lm, "copy_file", copy)
    result = _copy(move_id)
    assert result == _failed_message_one()
    assert theirs.read_text() == "written into the new folder by someone during the copy"
    assert not list((lib["root"] / "new").rglob(f"{lm.TEMP_PREFIX}*.part"))
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(lib["src"])


# --- the source must stay the folder the move measured: an emptied or swapped folder never makes files "gone" -------

def _swap_for_empty(folder: Path, away: Path) -> None:
    """What an unmounted disk looks like: the library's folder is still a folder, but an empty one (another inode)."""
    os.rename(folder, away)
    folder.mkdir()


def _put_back(folder: Path, away: Path) -> None:
    folder.rmdir()
    os.rename(away, folder)


def _rows(move_id: int) -> dict[str, LibraryMoveFile]:
    with session_scope() as db:
        return {r.rel: r for r in db.scalars(select(LibraryMoveFile).where(LibraryMoveFile.move_id == move_id))}


def _guard(move_id: int) -> dict:
    return json.loads(getattr(_status(move_id), "guard_json", None) or "{}")


def _confirm(move_id: int) -> str:
    """The user's "these files were removed on purpose" / "the folder is right" for the stop the page shows."""
    with session_scope() as db:
        move = db.get(LibraryMove, move_id)
        guard = json.loads(move.guard_json)
        return lm.confirm_gone(db, move, guard["kind"], int(guard.get("count") or 0), guard.get("token"))


def _after_first_pass(monkeypatch, change):
    """``change`` runs once, right after the first copy pass (every file is copied and verified by then)."""
    real = lm._copy_pass
    n = {"i": 0}

    def hook(run, failed_too=True):
        out = real(run, failed_too)
        n["i"] += 1
        if n["i"] == 1:
            change()
        return out

    monkeypatch.setattr(lm, "_copy_pass", hook)


def test_an_emptied_source_folder_stops_the_copy_and_drops_no_copy(lib, monkeypatch):
    """The disk under the library's folder goes away during the copy: only an empty folder is left at its place.
    The run stops, the copies in the new folder stay, no row is marked gone, the library stays where it is; with the
    disk back, "Continue" finishes the move."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "disk-elsewhere"
    move_id = _full_copy(lib)
    seen = {}
    _after_first_pass(monkeypatch, lambda: (seen.update(tree=_tree(new)), _swap_for_empty(src, away)))
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "not the folder this move started with" in result, result
    assert _status(move_id).status == lm.COPYING
    assert _tree(new) == seen["tree"]  # nothing dropped from the copy
    assert lm.GONE not in _states(move_id).values()
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(src)
    monkeypatch.undo()
    _put_back(src, away)
    assert _copy(move_id).startswith("Copied")
    assert _status(move_id).status == lm.SWITCHED
    assert _tree(new) == {k: v for k, v in _tree(src).items() if not k.startswith("#")}


def test_the_source_swapped_inside_the_hold_stops_before_the_switch(lib, monkeypatch):
    """The last check right before the switch: the folder the library uses must still be the measured one."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "disk-elsewhere"
    move_id = _full_copy(lib)
    real = lm.tracked_excluded
    calls = {"n": 0}

    def swap_once(db, move):  # called inside the hold, after the last comparison
        calls["n"] += 1
        if calls["n"] == 1:
            _swap_for_empty(src, away)
        return real(db, move)

    monkeypatch.setattr(lm, "tracked_excluded", swap_once)
    result = _copy(move_id)
    assert calls["n"] >= 1 and jobs.is_stopped_result(result), result
    assert "not the folder this move started with" in result
    assert _status(move_id).status == lm.COPYING and (new / NOTE).read_text() == "my own note"
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(src)
    assert lm.GONE not in _states(move_id).values()
    monkeypatch.undo()
    _put_back(src, away)
    assert _copy(move_id).startswith("Copied")
    assert _status(move_id).status == lm.SWITCHED


def _bulk(lib, n: int = 30) -> None:
    for i in range(n):
        (lib["src"] / "Bulk").mkdir(exist_ok=True)
        (lib["src"] / "Bulk" / f"part {i:02d}.bin").write_bytes(b"b" * (100 + i))


def test_many_files_vanishing_at_once_stop_until_the_user_confirms(lib, monkeypatch):
    """A whole subfolder (more than 20 files and more than a tenth of the library) disappears between two rounds (a
    disk mounted inside the library that went away, a share that dropped): nothing is marked gone, no copy is
    dropped, the message names the numbers. "Continue" compares again; the user's confirmation lets them go."""
    _bulk(lib)
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / "Bulk", lib["root"] / "bulk-elsewhere"))
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "30 of " in result, result
    assert len(list((new / "Bulk").iterdir())) == 30 and lm.GONE not in _states(move_id).values()
    guard = _guard(move_id)
    assert guard["kind"] == "vanish" and guard["count"] == 30 and not guard.get("confirmed")
    with session_scope() as db:
        assert "confirm_gone" in lm.describe(db, db.get(LibraryMove, move_id))["actions"]
    monkeypatch.undo()
    assert "30 of " in _copy(move_id)  # Continue: compared again, still gone, still nothing dropped
    assert len(list((new / "Bulk").iterdir())) == 30
    _confirm(move_id)
    assert _copy(move_id).startswith("Copied")
    # confirmed: the files left the library, their copies stay in the new folder (named in the result)
    assert _status(move_id).status == lm.SWITCHED and len(list((new / "Bulk").iterdir())) == 30
    assert _states(move_id)["Bulk/part 00.bin"] == lm.KEPT


def test_an_empty_walk_stops_even_when_few_files_were_measured(lib, monkeypatch):
    """Everything inside the library's folder vanishes while the folder itself stays (its inode is the same)."""
    import shutil

    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    hold = lib["root"] / "hold"

    def empty_it():
        hold.mkdir()
        for p in src.iterdir():
            shutil.move(str(p), str(hold / p.name))

    seen = {}
    _after_first_pass(monkeypatch, lambda: (seen.update(tree=_tree(new)), empty_it()))
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "empty" in result, result
    assert _tree(new) == seen["tree"] and lm.GONE not in _states(move_id).values()
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(src)


@pytest.mark.parametrize("gone, files, empty, trips", [
    (0, 100, False, False), (5, 100, False, False), (20, 100, False, False), (21, 100, False, True),
    (21, 1000, False, False), (101, 1000, False, True), (1, 2, False, False), (2, 3, False, True),
    (3, 10, False, False), (5, 10, False, True), (1, 1, True, True), (1, 50, True, True)])
def test_the_mass_vanish_rule(gone, files, empty, trips):
    assert lm._vanish_trips(gone, files, empty) is trips


def test_a_tracked_file_that_vanished_stops_the_switch_until_confirmed(lib, monkeypatch):
    """One comic the library lists vanishes during the copy before it was copied (too few for the mass rule): the
    library would switch to a folder without it and nobody would be told. The run stops before the switch and names
    it; confirmed, the switch happens and the comic is marked missing."""
    src, new = lib["src"], lib["root"] / "new"
    rel = "Publisher/Hero/Hero 002 (2020).cbz"
    move_id = _full_copy(lib)
    real = lm._copy_row

    def vanish_first(run, row):
        if row.rel == rel and (src / rel).exists():
            (src / rel).unlink()
        return real(run, row)

    monkeypatch.setattr(lm, "_copy_row", vanish_first)
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "the library lists" in result, result
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(src)
    assert _guard(move_id)["kind"] == "known"
    monkeypatch.undo()
    _confirm(move_id)
    assert _copy(move_id).startswith("Copied")
    with session_scope() as db:
        comic = db.get(Comic, lib["comics"][1])
        assert comic.path == str(new / rel) and comic.missing


def test_measure_again_with_an_emptied_folder_marks_nothing_gone(lib):
    """A cancelled move taken up again (its copies kept) is measured while its disk is away: the measurement stops,
    no row becomes gone and the copy cannot start (it would drop every kept copy)."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "disk-elsewhere"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.CANCELLED
    kept = _tree(new)
    _swap_for_empty(src, away)
    assert _move(lib, new) == move_id
    plan = _measure(move_id)
    assert plan.get("error"), plan
    assert lm.GONE not in _states(move_id).values()
    with pytest.raises(lm.MoveError):
        _start(move_id)
    assert _tree(new) == kept
    _put_back(src, away)


def test_an_unreadable_subfolder_keeps_its_copies_and_is_named(lib, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    src, new = lib["src"], lib["root"] / "new"
    folder = src / "Publisher" / "Hero" / "Covers"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.chmod(folder, 0))
    try:
        result = _copy(move_id)
        assert jobs.is_stopped_result(result) and "Publisher/Hero/Covers" in result and "keep changing" not in result
        assert (new / "Publisher" / "Hero" / "Covers" / "alt.jpg").read_bytes() == b"jpeg" * 100
        assert _states(move_id)["Publisher/Hero/Covers/alt.jpg"] == lm.VERIFIED
    finally:
        os.chmod(folder, 0o755)
    monkeypatch.undo()
    assert _copy(move_id).startswith("Copied")


# --- the hash basis: status change time and inode -------------------------------------------------------------------

OLD_NS = 1_500_000_000_000_000_000


def test_a_same_size_rewrite_with_its_date_restored_long_after_the_hash_is_copied_again(lib):
    """A tool that restores dates rewrites a file long after it was copied: size and date are as before, its status
    change time is not."""
    for p in lib["src"].rglob("*"):
        if p.is_file() and not p.is_symlink():
            os.utime(p, ns=(OLD_NS, OLD_NS))
    move_id = _full_copy(lib)
    _first_pass(move_id)
    _rewrite_same_size(lib["src"] / NOTE, b"MY OWN NOTE", OLD_NS)
    assert _copy(move_id).startswith("Copied")
    assert (lib["root"] / "new" / NOTE).read_bytes() == b"MY OWN NOTE"


def test_a_file_replaced_by_another_with_the_same_size_and_date_is_copied_again(lib):
    for p in lib["src"].rglob("*"):
        if p.is_file() and not p.is_symlink():
            os.utime(p, ns=(OLD_NS, OLD_NS))
    move_id = _full_copy(lib)
    _first_pass(move_id)
    note = lib["src"] / NOTE
    other = note.with_name("other.tmp")
    other.write_bytes(b"MY OWN NOTE")
    os.utime(other, ns=(OLD_NS, OLD_NS))
    os.rename(other, note)  # a sync tool's "write a temp file, rename it over the old one"
    assert _copy(move_id).startswith("Copied")
    assert (lib["root"] / "new" / NOTE).read_bytes() == b"MY OWN NOTE"


def test_a_link_replaced_by_another_of_the_same_length_and_date_is_copied_again(lib):
    src = lib["src"]
    os.symlink("Publisher/Hero/Hero 002 (2020).cbz", src / "second.cbz")
    os.utime(src / "second.cbz", ns=(OLD_NS, OLD_NS), follow_symlinks=False)
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / "second.cbz").unlink()
    os.symlink("Publisher/Hero/Hero 001 (2020).cbz", src / "second.cbz")  # same length, other target
    os.utime(src / "second.cbz", ns=(OLD_NS, OLD_NS), follow_symlinks=False)
    assert _copy(move_id).startswith("Copied")
    assert os.readlink(lib["root"] / "new" / "second.cbz") == "Publisher/Hero/Hero 001 (2020).cbz"


def test_the_copy_never_changes_the_status_time_of_a_source_file(lib):
    """Reading does not change a file's status change time; the move never chmods, dates or links a source file.
    Otherwise every round would find every file changed and the final passes would never end."""
    def ctimes():
        return {str(p): os.lstat(p).st_ctime_ns for p in lib["src"].rglob("*")}

    before = ctimes()
    move_id = _full_copy(lib)
    assert _copy(move_id).startswith("Copied")
    assert ctimes() == before


def test_a_status_time_that_keeps_changing_ends_the_rounds_without_an_error(lib, monkeypatch):
    """Something touches a source file's attributes in every round (a backup tool, chmod by another program): each
    change means "copy again"; the rounds end with the "keep changing" stop, never a failure, and the library stays."""
    note = lib["src"] / NOTE
    real = lm._sync_source

    def touch(run):
        os.chmod(note, 0o644 if os.stat(note).st_mode & 0o777 != 0o644 else 0o640)
        return real(run)

    monkeypatch.setattr(lm, "_sync_source", touch)
    move_id = _full_copy(lib)
    assert _copy(move_id) == lm.KEEP_CHANGING
    assert lm.FAILED not in _states(move_id).values()
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(lib["src"])
    monkeypatch.undo()
    assert _copy(move_id).startswith("Copied")


# --- the copy's record, temp files, the switch's last steps ----------------------------------------------------------

def test_a_refused_rename_restores_the_previous_record(lib, monkeypatch):
    """A file appears at the final name while the copy is made: the rename is refused, and the row must not say that
    the move wrote what is there (a cancel would remove the stranger's file)."""
    new = lib["root"] / "new"
    move_id = _full_copy(lib)
    real = lm.rename_noreplace

    def refuse(temp, final, **kw):
        if str(final).endswith(NOTE):
            st = os.stat(temp)
            final.write_bytes(b"X" * st.st_size)
            os.utime(final, ns=(st.st_atime_ns, st.st_mtime_ns))
            raise FileExistsError(errno.EEXIST, "File exists", str(final))
        return real(temp, final, **kw)

    monkeypatch.setattr(lm, "rename_noreplace", refuse)
    _copy(move_id)
    monkeypatch.undo()
    row = _rows(move_id)[NOTE]
    assert row.state == lm.FAILED and not row.created and row.copy_size is None and row.sha256 is None
    lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"})
    assert (new / NOTE).read_bytes() == b"X" * len(b"my own note")


def test_a_cut_off_temp_of_a_file_that_left_the_library_is_removed_before_the_switch(lib):
    new = lib["root"] / "new"
    move_id = _full_copy(lib)
    rid = _rows(move_id)[NOTE].id
    (new / "My notes").mkdir(parents=True, exist_ok=True)
    lm._temp_for(new / NOTE, rid, _status(move_id).token).write_bytes(b"half" * 100)  # a killed run's leftover
    (lib["src"] / NOTE).unlink()
    assert _copy(move_id).startswith("Copied")
    assert not [p for p in new.rglob("*") if lm.TEMP_PREFIX in p.name]


def test_cancel_with_a_folder_named_like_a_temp_file_does_not_fail(lib):
    new = lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    rid = _rows(move_id)[NOTE].id
    odd = lm._temp_for(new / NOTE, rid, _status(move_id).token)
    odd.mkdir()
    (odd / "inside.txt").write_text("someone's")
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"})
    assert result.startswith("Cancelled"), result
    assert (odd / "inside.txt").read_text() == "someone's"


def test_read_only_source_folders_do_not_block_a_later_round_of_the_hold(lib, monkeypatch):
    """Folder permissions are set from the source only after the last check: a round that copies again inside the
    hold still writes into folders whose source is read-only."""
    if os.geteuid() == 0:
        pytest.skip("root writes into read-only folders")
    src = lib["src"]
    hero = src / "Publisher" / "Hero"
    rel = "Publisher/Hero/Hero 002 (2020).cbz"
    move_id = _full_copy(lib)
    os.chmod(hero, 0o555)
    real = lm.tracked_excluded
    calls = {"n": 0}

    def change_once(db, move):  # inside the hold, after the comparison found nothing
        calls["n"] += 1
        if calls["n"] == 1:
            with open(src / rel, "ab") as fh:
                fh.write(b"more")
            rid = _rows(move_id)[rel].id
            with session_scope() as other:
                lm._set(other, rid, state=lm.PENDING)
        return real(db, move)

    monkeypatch.setattr(lm, "tracked_excluded", change_once)
    try:
        result = _copy(move_id)
        assert result.startswith("Copied"), result
        assert (lib["root"] / "new" / rel).read_bytes() == (src / rel).read_bytes()
        assert os.stat(lib["root"] / "new" / "Publisher" / "Hero").st_mode & 0o777 == 0o555
    finally:
        os.chmod(hero, 0o755)
        os.chmod(lib["root"] / "new" / "Publisher" / "Hero", 0o755)


VERIFIED_ROW = {"state": "done", "kind": "file", "size": 10, "mtime_ns": 5, "ctime_ns": 7, "ino": 9, "created": True,
                "copy_kind": "file", "copy_size": 10, "copy_mtime_ns": 5, "sha256": "a" * 64, "hash_size": 10,
                "hash_mtime_ns": 5, "hash_ctime_ns": 7, "hash_ino": 9, "hashed_at_ns": 1}


@pytest.mark.parametrize("change", [
    {}, {"state": "pending"}, {"state": "failed"}, {"state": "gone"}, {"sha256": None}, {"hash_size": None},
    {"copy_size": None}, {"hash_size": 11}, {"hash_mtime_ns": 6}, {"hash_mtime_ns": None}, {"copy_kind": None},
    {"copy_kind": "link"}, {"created": False}, {"hash_ctime_ns": None}, {"hash_ctime_ns": 8},
    {"hash_ino": None}, {"hash_ino": 10}, {"ctime_ns": None}, {"ino": None}, {"copy_mtime_ns": None}])
def test_unsettled_counts_every_row_that_is_not_proved(lib, change):
    """Every clause of ``_unsettled``, NULL included: only a fully recorded verified row (or a gone row whose copy
    was dropped) lets the library switch."""
    move_id = _move(lib, lib["root"] / "new")
    with session_scope() as db:
        values = {**VERIFIED_ROW, **change}
        if values["state"] == "gone":
            values["created"] = True  # gone with its copy not dropped yet
        db.execute(LibraryMoveFile.__table__.insert().values(move_id=move_id, rel="probe.bin", **values))
        db.commit()
        assert lm._unsettled(db, move_id) == (0 if not change else 1)
        db.execute(delete(LibraryMoveFile).where(LibraryMoveFile.move_id == move_id))


def test_drop_own_never_forgets_a_copy_it_cannot_look_at(lib, monkeypatch):
    """A copy whose place cannot be looked at (an I/O error, no permission) is not "gone": it stays recorded."""
    move_id = _full_copy(lib)
    _first_pass(move_id)
    new = lib["root"] / "new"
    row = _rows(move_id)[NOTE]
    real_lstat, real_stat = os.lstat, os.stat

    def broken(path, *a, **kw):
        if os.fspath(path) == str(new / NOTE):
            raise OSError(errno.EIO, "Input/output error", os.fspath(path))
        return (real_lstat if broken.lstat else real_stat)(path, *a, **kw)

    def lst(path, *a, **kw):
        broken.lstat = True
        return broken(path, *a, **kw)

    def st(path, *a, **kw):
        broken.lstat = False
        return broken(path, *a, **kw)

    monkeypatch.setattr(os, "lstat", lst)
    monkeypatch.setattr(os, "stat", st)
    try:
        why = lm._drop_own(new / NOTE, row)
    except OSError:
        why = "raised"
    monkeypatch.undo()
    assert why and why != "raised", why
    assert (new / NOTE).exists()


def test_remove_old_with_an_emptied_old_folder_does_not_end_done(lib):
    """After the switch the old disk goes away and an empty folder is left at the old place: no old file is "gone
    already"; the old copy stays tracked."""
    move_id, _new = _switched(lib)
    _swap_for_empty(lib["src"], lib["root"] / "old-disk")
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert _status(move_id).status == lm.SWITCHED, result
    with session_scope() as db:
        assert db.scalar(select(func_count()).where(LibraryMoveFile.move_id == move_id, LibraryMoveFile.at_switch,
                                                    LibraryMoveFile.kind == "file"))
    _put_back(lib["src"], lib["root"] / "old-disk")
    assert lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"}).startswith("Removed 7 files")
    assert _status(move_id).status == lm.DONE


def func_count():
    from sqlalchemy import func

    return func.count()


def test_remove_old_of_a_move_without_a_recorded_old_folder_keeps_missing_files_tracked(lib):
    """A move switched by an earlier build of this feature has no record of its old folder: an old file that is not
    found is never counted as removed."""
    move_id, _new = _switched(lib)
    with session_scope() as db:
        db.get(LibraryMove, move_id).source_json = None
    (lib["src"] / NOTE).unlink()
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert _status(move_id).status == lm.SWITCHED
    kept = {k["rel"]: k["error"] for k in json.loads(_status(move_id).result_json)["kept"]}
    assert NOTE in kept


def test_remove_old_leaves_a_marker_that_is_not_this_moves(lib):
    move_id, new = _switched(lib)
    (new / lm.MARKER).write_text(json.dumps({"token": "someone-else"}))
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert json.loads((new / lm.MARKER).read_text()) == {"token": "someone-else"}


def test_an_open_move_without_a_recorded_folder_is_refused_with_instructions(lib):
    move_id = _full_copy(lib)
    _first_pass(move_id)
    with session_scope() as db:
        db.get(LibraryMove, move_id).source_json = None
    states = _states(move_id)
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "start the move again" in result, result
    assert _states(move_id) == states


def test_rows_verified_without_status_time_and_inode_are_copied_again(lib):
    """Rows of a move taken over from an earlier build lack the new parts of the hash basis: never trusted."""
    move_id = _full_copy(lib)
    _first_pass(move_id)
    with session_scope() as db:
        db.execute(LibraryMoveFile.__table__.update().where(LibraryMoveFile.move_id == move_id)
                   .values(hash_ctime_ns=None, hash_ino=None))
    copied = []
    real = lm.copy_file
    import app.services.library_move as mod

    mod_copy = mod.copy_file
    try:
        mod.copy_file = lambda s, t, progress=None: copied.append(s) or real(s, t, progress)
        assert _copy(move_id).startswith("Copied")
    finally:
        mod.copy_file = mod_copy
    assert len(copied) >= 6


def test_the_confirm_route_is_admin_only_and_checks_what_was_shown(lib, monkeypatch):
    from app.main import app

    _bulk(lib)
    move_id = _full_copy(lib)
    _first_pass(move_id)
    import shutil

    shutil.move(str(lib["src"] / "Bulk"), str(lib["root"] / "bulk-elsewhere"))
    _copy(move_id)
    _admin_user()
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append(p) or 0)
    token = _guard(move_id)["token"]
    shown = {"kind": "vanish", "count": 30, "token": token}
    url = f"/api/admin/library-moves/{move_id}/confirm-gone"
    with TestClient(app) as client:
        _login(client, "mover-reader")
        assert client.post(url, json=shown, headers=H).status_code == 403
        _login(client)
        assert client.post(url, json=shown).status_code in (401, 403)  # no CSRF header
        assert client.post(url, json={**shown, "count": 12}, headers=H).status_code == 409  # not what was shown
        assert client.post(url, json={**shown, "token": "0" * 32}, headers=H).status_code == 409  # another stop's
        assert client.post(url, json={"kind": "vanish", "count": 30}, headers=H).status_code in (400, 422)
        res = client.post(url, json=shown, headers=H)
        assert res.status_code == 200, res.text
        assert queued and queued[-1] == {"move_id": move_id, "step": "copy"}
        assert _guard(move_id)["confirmed"] is True
        assert client.post(url, json=shown, headers=H).status_code == 409  # used once
        # any other action drops a confirmation that waits for its run
        res = client.post(f"/api/admin/library-moves/{move_id}/continue", headers=H)
        assert res.status_code == 200, res.text
    assert not _guard(move_id).get("confirmed")


def test_a_folder_confirmed_as_right_after_an_identity_stop_is_taken_and_copied_again(lib, monkeypatch):
    """The disk comes back as another device (here: the same files in another folder put at the library's place):
    the run stops; "Continue" stops again; the user's confirmation makes it the measured folder, and since every
    file is another inode now, every file is copied again before the switch. A confirmation covers only the folder
    it was given for: another swap stops again."""
    import shutil

    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    os.rename(src, lib["root"] / "first-disk")
    shutil.copytree(lib["root"] / "first-disk", src, symlinks=True, copy_function=shutil.copy2)
    result = _copy(move_id)
    assert "not the folder this move started with" in result and _guard(move_id)["kind"] == "identity"
    assert "not the folder this move started with" in _copy(move_id)
    _confirm(move_id)
    os.rename(src, lib["root"] / "second-disk")  # and then yet another folder before the run
    shutil.copytree(lib["root"] / "second-disk", src, symlinks=True, copy_function=shutil.copy2)
    assert "not the folder this move started with" in _copy(move_id)
    _confirm(move_id)
    copied = []
    real = lm.copy_file
    monkeypatch.setattr(lm, "copy_file", lambda s, t, progress=None: copied.append(s) or real(s, t, progress))
    assert _copy(move_id).startswith("Copied")
    assert len(copied) == 6  # every file (the link is no file): the hash basis names other inodes now
    assert _tree(new) == {k: v for k, v in _tree(src).items() if not k.startswith("#")}


def test_a_first_measurement_of_a_library_whose_disk_is_not_mounted_stops(lib):
    """The library's disk is not mounted when the move begins: its folder is empty, the database lists its comics.
    Measured as "0 files" the move would switch the library to an empty folder; it stops instead and names them."""
    src, away = lib["src"], lib["root"] / "disk-elsewhere"
    _swap_for_empty(src, away)
    move_id = _move(lib, lib["root"] / "new")
    plan = _measure(move_id)
    assert "files the library lists are not in its folder" in plan.get("error", ""), plan
    assert _guard(move_id)["kind"] == "known" and _guard(move_id)["count"] == 2
    with pytest.raises(lm.MoveError):
        _start(move_id)
    _put_back(src, away)
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.MEASURING
    plan = _measure(move_id)  # measured again with the disk back: identity recorded now, nothing missing
    assert not plan.get("error") and not [w for w in plan["warnings"] if "files the library lists" in w]
    _start(move_id)
    assert _copy(move_id).startswith("Copied")


def test_known_files_removed_on_purpose_before_the_move_are_confirmed_and_become_missing(lib):
    """Both comics were deleted outside the app before the move: the measurement stops (a library of two comics with
    none left looks like an unmounted disk); confirmed, the move goes on and they are missing files after it."""
    src, new = lib["src"], lib["root"] / "new"
    for f in (src / "Publisher" / "Hero").glob("*.cbz"):
        f.unlink()
    move_id = _move(lib, new)
    plan = _measure(move_id)
    both = ["Publisher/Hero/Hero 001 (2020).cbz", "Publisher/Hero/Hero 002 (2020).cbz"]
    assert plan.get("error") and _guard(move_id) == {"kind": "known", "count": 2, "first": both[0], "sample": both,
                                                     "rels": both, "token": lm._token("known", both),
                                                     "confirmed": False}
    assert _confirm(move_id) == "measure"
    plan = _measure(move_id)
    assert not plan.get("error") and any("2 files the library lists" in w for w in plan["warnings"])
    _start(move_id)
    assert _copy(move_id).startswith("Copied")
    with session_scope() as db:
        assert all(db.get(Comic, cid).missing for cid in lib["comics"])
        assert db.get(Library, lib["id"]).path == str(new)


def test_a_disk_mounted_inside_the_library_that_goes_away_stops_the_copy(lib, monkeypatch):
    """A folder inside the library is the mount point of another disk (seen as another device by the measurement;
    simulated here). When that disk goes away, the library's own folder is unchanged but that folder is empty: the
    run stops before any of its files counts as gone, however few they are."""
    src, new = lib["src"], lib["root"] / "new"
    real_walk = lm.walk

    def walk_with_a_mount(source, skip=None):
        out = real_walk(source, skip)
        if (Path(source) / "Publisher" / "Hero").is_dir():
            out.mounts.add("Publisher/Hero")
        return out

    monkeypatch.setattr(lm, "walk", walk_with_a_mount)
    move_id = _full_copy(lib)
    assert json.loads(_status(move_id).source_json)["nested"].keys() == {"Publisher/Hero"}
    hero, away = src / "Publisher" / "Hero", lib["root"] / "hero-disk"
    seen = {}
    _after_first_pass(monkeypatch, lambda: (seen.update(tree=_tree(new)), _swap_for_empty(hero, away)))
    result = _copy(move_id)
    assert "not the folder this move started with" in result, result
    assert _tree(new) == seen["tree"] and lm.GONE not in _states(move_id).values()
    _put_back(hero, away)
    assert _copy(move_id).startswith("Copied")  # the disk is back: the move finishes


def test_check_again_on_an_emptied_source_folder_changes_nothing(lib):
    """"Check again" compares the sources too: on the empty folder an unmounted disk leaves, every row would go back
    to pending with its hash basis cleared (everything copied again later). It stops instead."""
    src, away = lib["src"], lib["root"] / "disk-elsewhere"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    before = {rel: (r.state, r.hash_size) for rel, r in _rows(move_id).items()}
    _swap_for_empty(src, away)
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    assert "not the folder this move started with" in result, result
    assert {rel: (r.state, r.hash_size) for rel, r in _rows(move_id).items()} == before
    _put_back(src, away)


# --- copies of vanished files stay, confirmations bound to the exact stop, cancel and the source ----------

def _many(lib, n: int, folder: str) -> None:
    d = lib["src"] / folder
    d.mkdir(exist_ok=True)
    for i in range(n):
        (d / f"f{i:03d}.bin").write_bytes(b"x" * (100 + i))


def test_files_vanishing_below_the_rule_keep_their_copies_and_are_named(lib, monkeypatch):
    """Files that are not tracked (notes, sidecars) vanish from the source after they were copied, too few for the
    mass rule: their verified copies stay in the new folder (they may be the only bytes left), each row says so, and
    the result names them; the old copy's removal has nothing to remove for them."""
    _many(lib, 200, "Bulk")
    _many(lib, 19, "Gone")
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "elsewhere"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / "Gone", away))
    result = _copy(move_id)
    assert result.startswith("Copied") and "19 files were no longer in the old folder" in result, result
    assert "Gone/f000.bin" in result
    assert _status(move_id).status == lm.SWITCHED
    assert _tree(new / "Gone") == _tree(away)  # every copy kept, byte for byte
    states = _states(move_id)
    assert all(states[f"Gone/f{i:03d}.bin"] == lm.KEPT for i in range(19))
    vanished = json.loads(_status(move_id).result_json)["vanished"]
    assert vanished["kept"] == 19 and vanished["kept_first"][0] == "Gone/f000.bin" and vanished["gone"] == 0
    monkeypatch.undo()
    assert lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"}).startswith("Removed")
    assert _status(move_id).status == lm.DONE and _tree(new / "Gone") == _tree(away)
    assert json.loads(_status(move_id).result_json)["vanished"]["kept"] == 19  # kept across the later report


def test_a_tracked_file_that_vanished_after_its_copy_stays_in_the_library_from_the_new_folder(lib, monkeypatch):
    """A comic vanishes from the source after its copy was verified: the copy is kept and the library switches with
    it (the file IS in the new folder); it is not a missing file."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "away.cbz"
    rel = "Publisher/Hero/Hero 002 (2020).cbz"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / rel, away))
    result = _copy(move_id)
    assert result.startswith("Copied") and "1 files were no longer in the old folder" in result, result
    assert (new / rel).read_bytes() == away.read_bytes()
    assert _states(move_id)[rel] == lm.KEPT
    with session_scope() as db:
        comic = db.get(Comic, lib["comics"][1])
        assert comic.path == str(new / rel) and not comic.missing


def test_vanishes_add_up_over_comparisons(lib):
    """Ten files per comparison never trip the rule alone; the rule counts every file this move saw go: the third
    comparison (30 of 107) stops, and writes nothing."""
    _many(lib, 100, "Bulk")
    src = lib["src"]
    move_id = _full_copy(lib)
    _first_pass(move_id)
    stopped = None
    for rnd in range(8):
        for victim in sorted((src / "Bulk").glob("*"))[:10]:
            victim.unlink()
        with session_scope() as db:
            try:
                lm.sync_rows(db, db.get(LibraryMove, move_id), lm.walk(src))
            except lm._Vanish as v:
                stopped = (rnd, v.gone, v.files)
                break
    assert stopped == (2, 30, 107)
    assert sum(1 for s in _states(move_id).values() if s in (lm.GONE, lm.KEPT)) == 20


def test_a_file_that_vanished_and_came_back_changed_is_copied_again(lib):
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / NOTE).unlink()
    with session_scope() as db:
        lm.sync_rows(db, db.get(LibraryMove, move_id), lm.walk(src))
    assert _states(move_id)[NOTE] == lm.KEPT and (new / NOTE).read_text() == "my own note"
    (src / NOTE).write_text("a newer note, longer than the first one")
    assert _copy(move_id).startswith("Copied")
    assert (new / NOTE).read_text() == "a newer note, longer than the first one"
    assert _states(move_id)[NOTE] == lm.VERIFIED and _rows(move_id)[NOTE].at_switch


def test_a_kept_copy_removed_from_the_new_folder_is_not_claimed(lib, monkeypatch):
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: ((src / NOTE).unlink(), (new / NOTE).unlink()))
    result = _copy(move_id)
    assert result.startswith("Copied") and "1 files were no longer in the old folder and are not in the new one" \
        in result, result
    assert _states(move_id)[NOTE] == lm.GONE and not _rows(move_id)[NOTE].created


def test_a_confirmation_covers_exactly_the_files_it_was_given_for(lib, monkeypatch):
    """The user confirms that folder A was removed; before the run, A is back and folder B (as many files, never
    shown) is gone: the run stops again and names B. B's copies stay; confirmed, B's copies stay too."""
    _many(lib, 40, "A")
    _many(lib, 40, "B")
    src, new = lib["src"], lib["root"] / "new"
    away_a, away_b = lib["root"] / "away-a", lib["root"] / "away-b"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / "A", away_a))
    _copy(move_id)
    first = _guard(move_id)
    assert first["kind"] == "vanish" and first["count"] == 40 and first["sample"][0] == "A/f000.bin"
    monkeypatch.undo()
    _confirm(move_id)
    os.rename(away_a, src / "A")
    os.rename(src / "B", away_b)
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "first: B/f000.bin" in result, result
    again = _guard(move_id)
    assert again["count"] == 40 and again["token"] != first["token"] and not again["confirmed"]
    assert len(list((new / "B").iterdir())) == 40
    _confirm(move_id)
    assert _copy(move_id).startswith("Copied")
    assert _tree(new / "B") == _tree(away_b) and _states(move_id)["B/f000.bin"] == lm.KEPT


def test_a_confirmation_for_a_larger_set_never_covers_more(lib, monkeypatch):
    _many(lib, 30, "A")
    _many(lib, 60, "B")
    src = lib["src"]
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / "A", lib["root"] / "away-a"))
    _copy(move_id)
    monkeypatch.undo()
    assert _guard(move_id)["count"] == 30
    _confirm(move_id)
    os.rename(src / "B", lib["root"] / "away-b")
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "90 of " in result, result


def test_a_confirmation_from_an_older_stop_is_refused(lib):
    """Identity stop #1 is on one tab; the folder changes again (stop #2): the first stop's confirmation is refused."""
    import shutil

    src = lib["src"]
    move_id = _full_copy(lib)
    _first_pass(move_id)
    os.rename(src, lib["root"] / "d1")
    shutil.copytree(lib["root"] / "d1", src, symlinks=True, copy_function=shutil.copy2)
    _copy(move_id)
    old = _guard(move_id)
    os.rename(src, lib["root"] / "d2")
    src.mkdir()
    _copy(move_id)
    assert _guard(move_id)["seen"] != old["seen"]
    with session_scope() as db:
        with pytest.raises(lm.MoveConflict):
            lm.confirm_gone(db, db.get(LibraryMove, move_id), old["kind"], int(old.get("count") or 0), old["token"])
    assert not _guard(move_id)["confirmed"]


def test_any_other_step_clears_a_confirmation(lib, monkeypatch):
    _bulk(lib)
    src = lib["src"]
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / "Bulk", lib["root"] / "b"))
    _copy(move_id)
    monkeypatch.undo()
    _confirm(move_id)
    lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})  # "Check again" ran first
    assert not _guard(move_id).get("confirmed")
    assert "30 of " in _copy(move_id)  # the copy asks again


def test_the_confirmation_is_used_once(lib, monkeypatch):
    _bulk(lib)
    src = lib["src"]
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / "Bulk", lib["root"] / "b"))
    _copy(move_id)
    monkeypatch.undo()
    _confirm(move_id)
    os.rename(lib["root"] / "b", src / "Bulk")  # back: the run takes the confirmation without needing it
    assert _copy(move_id).startswith("Copied")
    assert _status(move_id).guard_json is None


def test_cancel_removes_nothing_while_the_library_folder_is_not_the_measured_one(lib):
    """The library's disk is gone (an empty folder at its place): the partial copy may hold the only bytes left, so
    "remove the partial copy" removes nothing and says so; the move stays open (cancel keeping the copy is still
    possible). With the disk back, the same request removes the copy."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "disk-elsewhere"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    before = _tree(new)
    _swap_for_empty(src, away)
    with session_scope() as db:
        assert "nothing was removed" in lm.cancel_problem(db, db.get(LibraryMove, move_id))
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"})
    assert jobs.is_stopped_result(result) and "nothing was removed" in result, result
    assert _tree(new) == before and _status(move_id).status == lm.COPYING
    _put_back(src, away)
    assert lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"}).startswith("Cancelled")
    assert _tree(new) == {}


def test_cancel_keeps_a_copy_whose_original_is_not_in_the_library_folder(lib):
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / NOTE).unlink()
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"})
    assert result.startswith("Cancelled"), result
    assert (new / NOTE).read_text() == "my own note"
    kept = json.loads(_status(move_id).result_json)["kept"]
    assert [k["rel"] for k in kept if k["rel"] == NOTE] == [NOTE]
    assert not (new / "Publisher" / "Hero" / "Hero 001 (2020).cbz").exists()


def test_the_cancel_route_refuses_to_remove_while_the_library_folder_is_not_the_measured_one(lib, monkeypatch):
    from app.main import app

    src, away = lib["src"], lib["root"] / "disk-elsewhere"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    _swap_for_empty(src, away)
    _admin_user()
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: 0)
    with TestClient(app) as client:
        _login(client)
        res = client.post(f"/api/admin/library-moves/{move_id}/cancel", json={"remove_partial": True}, headers=H)
        assert res.status_code == 409 and "nothing was removed" in res.text
        res = client.post(f"/api/admin/library-moves/{move_id}/cancel", json={"remove_partial": False}, headers=H)
        assert res.status_code == 200
    _put_back(src, away)


def test_inode_numbers_beyond_signed_64_bits_are_stored_and_compared_exactly(lib, monkeypatch):
    assert [lm._i64(v) for v in (5, 2 ** 63 - 1, 2 ** 63, 2 ** 64 - 1)] == [5, 2 ** 63 - 1, -2 ** 63, -1]
    assert lm._i64(lm._i64(2 ** 64 - 1)) == -1 and lm._i64(None) is None
    real = lm.walk

    def big(source, skip=None):
        out = real(source, skip)
        for e in out.entries.values():
            if e.ino is not None:
                e.ino += 2 ** 63
        return out

    monkeypatch.setattr(lm, "walk", big)
    move_id = _move(lib, lib["root"] / "new")
    plan = _measure(move_id)
    assert not plan.get("error") and _status(move_id).status == lm.PLANNED
    with session_scope() as db:
        assert lm.sync_rows(db, db.get(LibraryMove, move_id), lm.walk(lib["src"]))["changed"] == 0


def test_a_file_named_like_a_temp_that_the_move_did_not_write_is_kept(lib):
    new = lib["root"] / "new"
    move_id = _full_copy(lib)
    rid = _rows(move_id)[NOTE].id
    (new / "My notes").mkdir()
    strangers = [new / "My notes" / f"{lm.TEMP_PREFIX}{rid}.part",
                 new / "My notes" / f"{lm.TEMP_PREFIX}0123456789abcdef-{rid}.part"]
    for s in strangers:
        s.write_text("a user's file that happens to have this name")
    assert _copy(move_id).startswith("Copied")
    assert all(s.read_text().startswith("a user's file") for s in strangers)


def test_a_folder_that_was_in_the_new_folder_keeps_its_permissions_and_date(lib):
    new = lib["root"] / "new"
    (lib["src"] / "My notes").chmod(0o700)
    os.utime(lib["src"] / "My notes", ns=(OLD_NS, OLD_NS))
    move_id = _full_copy(lib)
    (new / "My notes").mkdir()
    (new / "My notes").chmod(0o751)
    assert _copy(move_id).startswith("Copied")
    after = (new / "My notes").stat()
    # its own permissions, and the date the copy's writes gave it, never the source folder's
    assert after.st_mode & 0o7777 == 0o751 and after.st_mtime_ns != OLD_NS
    assert stat_mode(new / "Publisher") == stat_mode(lib["src"] / "Publisher")  # a folder the move made: the source's


def stat_mode(path: Path) -> int:
    return os.stat(path).st_mode & 0o7777


def test_manual_mode_reports_empty_files_of_unknown_size_and_truncated_files_as_different(lib, media):
    import shutil

    target = lib["root"] / "by-hand"
    shutil.copytree(lib["src"], target, symlinks=True)
    (target / "Courses" / "Basics" / "01 Intro.en.srt").write_bytes(b"")  # no size known: an empty file
    (target / "Publisher" / "Hero" / "Hero 001 (2020).cbz").write_bytes(b"")
    move_id, result = _manual(lib, target)
    assert result["different"] == 2 and result["missing"] == 0
    with session_scope() as db:
        listed = {r["rel"]: r["state"] for r in lm.file_list(db, db.get(LibraryMove, move_id), (lm.DIFFERENT,))}
        assert set(listed) == {"Courses/Basics/01 Intro.en.srt", "Publisher/Hero/Hero 001 (2020).cbz"}
        with pytest.raises(lm.MoveError):
            lm.switch_manual(db, db.get(LibraryMove, move_id), accept_missing=False)
        lm.switch_manual(db, db.get(LibraryMove, move_id), accept_missing=True)  # the stat again agrees


def test_a_placeholder_left_by_a_crash_on_a_share_without_atomic_rename_is_recognised(lib, monkeypatch):
    """No RENAME_NOREPLACE and no hard links: the name is reserved by a placeholder first. A crash right after it
    leaves the placeholder at the final name; the next run recognises its own placeholder (it holds the move's
    token) and finishes, instead of failing the file for good."""
    from app.services import safe_move

    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)

    class Crash(BaseException):
        pass

    def no_link(*a, **kw):
        raise OSError(errno.EPERM, "Operation not permitted")

    def crash(*a, **kw):
        raise Crash()

    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    monkeypatch.setattr(os, "link", no_link)
    monkeypatch.setattr(os, "rename", crash)
    with pytest.raises(Crash):
        _copy(move_id)
    monkeypatch.undo()
    lm._active.clear()
    left = [p for p in new.rglob("*") if p.is_file() and p.stat().st_size and lm.TEMP_PREFIX not in p.name
            and p.name != lm.MARKER and p.read_bytes().startswith(b"RealLibrary move placeholder")]
    assert len(left) == 1, left
    result = _copy(move_id)
    assert result.startswith("Copied"), result
    assert _tree(new) == {k: v for k, v in _tree(src).items() if not k.startswith("#")}


def test_a_stale_row_at_a_new_path_stops_the_switch_with_a_message(lib, libs):  # noqa: F811
    new = lib["root"] / "new"
    rel = "Publisher/Hero/Hero 001 (2020).cbz"
    move_id = _full_copy(lib)
    with session_scope() as db:
        other = db.scalar(select(Library).where(Library.id != lib["id"], Library.is_dump.is_(False)))
        stale = Comic(library_id=other.id, path=str(new / rel), file_name="Hero 001 (2020).cbz", file_ext="cbz")
        db.add(stale)
        db.flush()
        stale_id = stale.id
    try:
        result = _copy(move_id)
        assert jobs.is_stopped_result(result) and "already" in result and rel in result, result
        with session_scope() as db:
            assert db.get(Library, lib["id"]).path == str(lib["src"])
    finally:
        with session_scope() as db:
            db.execute(delete(Comic).where(Comic.id == stale_id))
    assert _copy(move_id).startswith("Copied")


def test_remove_old_keeps_files_on_another_disk_mounted_inside_the_old_copy(lib, monkeypatch):
    """A disk mounted at a folder of the old copy after the switch (another device than the folder the move
    measured there): its files are never removed, even when they match the copy."""
    move_id, new = _switched(lib)
    hero = lib["src"] / "Publisher" / "Hero"
    real = os.lstat

    class Other:
        def __init__(self, st):
            self._st = st

        def __getattr__(self, name):
            return getattr(self._st, name)

        @property
        def st_dev(self):
            return self._st.st_dev + 1

    def lstat(path, *a, **kw):
        st = real(path, *a, **kw)
        return Other(st) if str(path).startswith(str(hero) + "/") else st

    monkeypatch.setattr(os, "lstat", lstat)
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    monkeypatch.undo()
    assert (hero / "Hero 001 (2020).cbz").exists() and not (lib["src"] / NOTE).exists()
    kept = json.loads(_status(move_id).result_json)["kept"]
    assert any(k["rel"] == "Publisher/Hero/Hero 001 (2020).cbz" and "another disk" in k["error"] for k in kept)


# --- guards no earlier test caught ---------------------------------------------------------------

def test_remove_old_refuses_a_foreign_folder_with_identical_files(lib):
    import shutil

    move_id, new = _switched(lib)
    src, away = lib["src"], lib["root"] / "old-disk"
    os.rename(src, away)
    shutil.copytree(away, src, symlinks=True, copy_function=shutil.copy2)  # a backup disk with the same files
    lm.run_job(Ctx(), {"move_id": move_id, "step": "remove_old"})
    assert _tree(src) == _tree(away)


def test_drop_temps_never_reaches_through_a_linked_folder(lib):
    import shutil

    new = lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    row = _rows(move_id)["Publisher/Hero/Hero 001 (2020).cbz"]
    outside = lib["root"] / "outside"
    outside.mkdir()
    victim = lm._temp_for(outside / "x", row.id, _status(move_id).token)
    victim.write_text("user data")
    shutil.rmtree(new / "Publisher" / "Hero")
    os.symlink(outside, new / "Publisher" / "Hero")
    with session_scope() as db:
        lm._drop_temps(db, db.get(LibraryMove, move_id))
    assert victim.read_text() == "user data"


def test_measure_again_with_an_unreadable_subfolder_keeps_its_rows(lib):
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    src = lib["src"]
    move_id = _full_copy(lib)
    _first_pass(move_id)
    covers = src / "Publisher" / "Hero" / "Covers"
    os.chmod(covers, 0)
    try:
        with session_scope() as db:
            db.get(LibraryMove, move_id).status = lm.MEASURING
        lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
        assert _states(move_id)["Publisher/Hero/Covers/alt.jpg"] == lm.VERIFIED
    finally:
        os.chmod(covers, 0o755)


def test_a_folder_swapped_while_it_is_walked_decides_nothing(lib, monkeypatch):
    """The disk drops while the comparison walks it (a file listed as missing, the folder another one right after):
    the identity check after the walk stops the run before any row is marked."""
    src, away = lib["src"], lib["root"] / "disk-elsewhere"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    real = lm.walk

    def dropping(source, skip=None):
        out = real(source, skip)
        out.entries.pop(NOTE, None)
        _swap_for_empty(src, away)
        return out

    monkeypatch.setattr(lm, "walk", dropping)
    result = _copy(move_id)
    monkeypatch.undo()
    assert "not the folder this move started with" in result, result
    assert not {lm.GONE, lm.KEPT} & set(_states(move_id).values())
    _put_back(src, away)


def test_a_target_swapped_for_an_empty_folder_stops(lib, monkeypatch):
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: _swap_for_empty(new, lib["root"] / "target-disk"))
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "new folder is gone" in result, result
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(src)


def test_measure_again_on_a_swapped_source_stops(lib):
    import shutil

    src = lib["src"]
    move_id = _full_copy(lib)
    _first_pass(move_id)
    os.rename(src, lib["root"] / "first-disk")
    shutil.copytree(lib["root"] / "first-disk", src, symlinks=True, copy_function=shutil.copy2)
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.MEASURING
    lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
    assert _guard(move_id).get("kind") == "identity"
    assert not {lm.GONE, lm.KEPT} & set(_states(move_id).values())


def test_cancel_keeps_a_copy_changed_by_the_user(lib):
    new = lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (new / NOTE).write_text("MY NEW TEXT, a different length than before")
    lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"})
    assert (new / NOTE).read_text().startswith("MY NEW TEXT")


def test_a_known_files_confirmation_covers_exactly_its_files(lib, monkeypatch):
    """The stop for files the library lists that left without a copy is confirmed for exactly those files: a
    confirmation of another set (even as large) stops again; the right one lets the switch mark them missing."""
    src = lib["src"]
    rel = "Publisher/Hero/Hero 002 (2020).cbz"
    move_id = _full_copy(lib)
    real = lm._copy_row

    def vanish_first(run, row):
        if row.rel == rel and (src / rel).exists():
            (src / rel).unlink()
        return real(run, row)

    monkeypatch.setattr(lm, "_copy_row", vanish_first)
    assert "the library lists" in _copy(move_id)
    monkeypatch.undo()
    other = {"kind": "known", "count": 1, "token": lm._token("known", ["Publisher/Hero/Other (2020).cbz"]),
             "confirmed": True}
    with session_scope() as db:
        run = lm._Run(Ctx(), db, db.get(LibraryMove, move_id), other)
        with pytest.raises(lm._GuardStop):
            lm._known_check(run)
        run.confirmed = {**other, "token": lm._token("known", [rel])}
        assert lm._known_check(run) == [rel]


def test_a_kept_row_is_never_worked_on(lib):
    """Both layers that keep a vanished file's copy: the copy pass never lists the row, and the row's own step does
    nothing with it."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / NOTE).unlink()
    with session_scope() as db:
        lm.sync_rows(db, db.get(LibraryMove, move_id), lm.walk(src))
    rid = _rows(move_id)[NOTE].id
    with session_scope() as db:
        assert rid not in lm._todo(db, move_id)
        run = lm._Run(Ctx(), db, db.get(LibraryMove, move_id))
        lm._copy_row(run, db.get(LibraryMoveFile, rid))
    assert (new / NOTE).read_text() == "my own note" and _states(move_id)[NOTE] == lm.KEPT


# --- kept copies are verified like any copy, cancel's proof per file, rows of earlier builds, placeholders ----------

HERO2 = "Publisher/Hero/Hero 002 (2020).cbz"


def _cancel(move_id: int) -> str:
    return lm.run_job(Ctx(), {"move_id": move_id, "step": "cancel"})


def _kept(move_id: int) -> dict[str, str]:
    return {k["rel"]: k["error"] for k in json.loads(_status(move_id).result_json)["kept"]}


def _before_nth_pass(monkeypatch, n: int, change):
    """``change`` runs once, right before the ``n``-th copy pass (wraps what ``lm._copy_pass`` is now)."""
    real = lm._copy_pass
    count = {"i": 0}

    def hook(run, failed_too=True):
        count["i"] += 1
        if count["i"] == n:
            change()
        return real(run, failed_too)

    monkeypatch.setattr(lm, "_copy_pass", hook)


def _sync(move_id: int, src: Path, **kw) -> dict:
    with session_scope() as db:
        return lm.sync_rows(db, db.get(LibraryMove, move_id), lm.walk(src), **kw)


def test_cancel_removes_a_copy_only_while_its_original_provably_holds_the_same_bytes(lib, monkeypatch):
    """"Remove the partial copy": a copy goes only while its original is an entry of the copy's kind, exactly at
    the state the copy's checksum was taken from, and can be opened. An original made unreadable, cut to zero
    bytes, replaced by another file of the same size and date, rewritten with its date restored, or failing to open
    keeps its copy (it may be the only one of those bytes), listed with the reason; every other copy goes."""
    _many(lib, 12, "Bulk")
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    bulk = sorted((src / "Bulk").glob("*"))
    unreadable, truncated, replaced, rewritten, failing = bulk[:5]
    os.chmod(unreadable, 0)
    truncated.write_bytes(b"")
    st = os.stat(replaced)
    other = lib["root"] / "other.bin"
    other.write_bytes(b"y" * st.st_size)
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(other, replaced)  # same name, size and date: another file
    _rewrite_same_size(rewritten, b"z" * os.stat(rewritten).st_size)
    real_open = os.open

    def bad_disk(path, *a, **kw):  # the entry looks fine, the disk refuses to open it
        if str(path) == str(failing):
            raise OSError(errno.EIO, "Input/output error")
        return real_open(path, *a, **kw)

    monkeypatch.setattr(os, "open", bad_disk)
    try:
        assert _cancel(move_id).startswith("Cancelled")
    finally:
        monkeypatch.undo()
        os.chmod(unreadable, 0o644)
    kept = _kept(move_id)
    for f in (unreadable, truncated, replaced, rewritten):
        rel = str(f.relative_to(src))
        assert (new / rel).exists() and kept.get(rel) == lm.ORIGINAL_CHANGED, (rel, kept.get(rel))
    rel = str(failing.relative_to(src))
    assert (new / rel).exists() and kept[rel] == "Its original cannot be read (Input/output error): kept"
    assert (new / str(unreadable.relative_to(src))).read_bytes() == b"x" * 100  # the bytes the original had
    for f in bulk[5:]:
        assert not (new / f.relative_to(src)).exists()
    assert not (new / HERO2).exists() and not (new / NOTE).exists()


def test_cancel_looks_at_the_library_folder_before_every_removal(lib, monkeypatch):
    """The library's folder becomes another one on disk right after the first copy was removed (its files look the
    same: a disk that came back as another device with its file details kept): nothing else is removed, every
    other copy is kept and listed."""
    _many(lib, 30, "Bulk")
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    files = len([k for k in _tree(new) if k != lm.MARKER])
    removed = {"n": 0}
    real_record, real_identity = lm.iostats.record, lm.root_identity

    def record(kind, *a, **kw):
        if kind == "file_delete":
            removed["n"] += 1
        return real_record(kind, *a, **kw)

    def identity(path, nested=()):
        got = real_identity(path, nested)
        if removed["n"] and os.path.normpath(str(path)) == str(src):
            got = {**got, "dev": got["dev"] + 1}
        return got

    monkeypatch.setattr(lm.iostats, "record", record)
    monkeypatch.setattr(lm, "root_identity", identity)
    assert _cancel(move_id).startswith("Cancelled; removed 1 files")
    assert removed["n"] == 1 and len([k for k in _tree(new) if k != lm.MARKER]) == files - 1
    kept = _kept(move_id)
    assert sum(1 for e in kept.values() if e == lm.CANCEL_OTHER) == files - 1


def test_cancel_with_an_unreadable_library_folder_removes_nothing(lib):
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    before = _tree(new)
    os.chmod(src, 0)
    try:
        result = _cancel(move_id)
    finally:
        os.chmod(src, 0o755)
    assert jobs.is_stopped_result(result) and "cannot be read" in result, result
    assert _tree(new) == before and _status(move_id).status == lm.COPYING


def test_a_kept_copy_changed_in_the_new_folder_stops_the_switch_until_confirmed(lib, monkeypatch):
    """A comic leaves the library after its copy was verified (kept), then its copy is cut short in the new folder
    before the switch: it is the only copy, so it is neither deleted nor switched onto silently. The run stops and
    names it; confirmed, the library switches and the comic is marked missing; the result says so."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "away.cbz"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / HERO2, away))
    _before_nth_pass(monkeypatch, 2, lambda: os.truncate(new / HERO2, 10))
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and "copies kept of them in the new folder changed" in result, result
    assert HERO2 in result
    guard = _guard(move_id)
    assert guard["kind"] == "damaged" and guard["rels"] == [HERO2] and not guard["confirmed"]
    assert _states(move_id)[HERO2] == lm.DAMAGED and (new / HERO2).stat().st_size == 10
    assert _status(move_id).status == lm.COPYING
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(src)
    monkeypatch.undo()
    assert _copy(move_id).startswith("Stopped")  # "Continue" is not the confirmation
    assert _confirm(move_id) == "copy"
    result = _copy(move_id)
    assert result.startswith("Copied") and "changed in the new folder, switched as you confirmed" in result, result
    assert (new / HERO2).stat().st_size == 10  # never deleted, never replaced
    assert _rows(move_id)[HERO2].error == lm.DAMAGED_OK
    with session_scope() as db:
        comic = db.get(Comic, lib["comics"][1])
        assert comic.path == str(new / HERO2) and comic.missing
    vanished = json.loads(_status(move_id).result_json)["vanished"]
    assert vanished["damaged"] == 1 and vanished["damaged_first"] == [HERO2] and vanished["kept"] == 0


def test_a_kept_copy_of_a_file_the_library_does_not_list_is_looked_at_too(lib, monkeypatch):
    """A note (not listed by the library) leaves the library after its copy was verified, then its kept copy is
    changed in the new folder: the run stops before the switch and names it, as for a listed file."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: (src / NOTE).unlink())
    _before_nth_pass(monkeypatch, 2, lambda: (new / NOTE).write_text("someone wrote over it, longer"))
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and NOTE in result, result
    assert _states(move_id)[NOTE] == lm.DAMAGED and _guard(move_id)["rels"] == [NOTE]
    assert (new / NOTE).read_text() == "someone wrote over it, longer"


def test_check_again_reads_kept_copies_back(lib):
    """A kept copy rewritten in the new folder with its size and date kept: only reading it back shows it, as for a
    verified copy. "Check again" marks it changed (never deletes it)."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / NOTE).unlink()
    _sync(move_id, src)
    assert _states(move_id)[NOTE] == lm.KEPT
    _rewrite_same_size(new / NOTE, b"MY OWN NOTE")
    with session_scope() as db:
        run = lm._Run(Ctx(), db, db.get(LibraryMove, move_id))
        lm._check_copies(run)  # size and date only: cannot see it
    assert _states(move_id)[NOTE] == lm.KEPT
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    assert "1 kept copies changed in the new folder" in result, result
    assert _states(move_id)[NOTE] == lm.DAMAGED and (new / NOTE).read_bytes() == b"MY OWN NOTE"
    assert json.loads(_status(move_id).result_json)["damaged"] == 1


def test_a_move_taken_up_again_reads_its_kept_copies_back(lib):
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / NOTE).unlink()
    _sync(move_id, src)
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.CANCELLED  # cancelled, keeping the partial copy
    _rewrite_same_size(new / NOTE, b"MY OWN NOTE")  # out of the move's hands meanwhile
    assert _move(lib, new) == move_id
    plan = _measure(move_id)
    assert _states(move_id)[NOTE] == lm.DAMAGED
    assert any("changed there since they were written" in w for w in plan["warnings"]), plan["warnings"]


def test_kept_copies_keep_their_record_while_the_new_folder_is_not_the_moves(lib):
    """A move taken up again is measured while the new folder's disk is not mounted (an empty folder without the
    marker at its place): nothing there proves that a kept copy is gone, so every kept copy keeps its record and is
    found again when the disk is back."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "new-disk-elsewhere"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / NOTE).unlink()
    _sync(move_id, src)
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.CANCELLED
    assert _move(lib, new) == move_id
    _swap_for_empty(new, away)
    _measure(move_id)
    assert _states(move_id)[NOTE] == lm.KEPT and _rows(move_id)[NOTE].created
    _put_back(new, away)
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.MEASURING
    _measure(move_id)
    assert _states(move_id)[NOTE] == lm.KEPT and (new / NOTE).read_text() == "my own note"


def test_kept_copies_keep_their_record_when_the_new_folder_goes_away_during_the_look(lib, monkeypatch):
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "new-disk-elsewhere"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / NOTE).unlink()
    _sync(move_id, src)
    real_owns, calls = lm._owns, {"n": 0}

    def owns(move):  # the new disk is there at the first look and gone by the end of it
        calls["n"] += 1
        if calls["n"] == 1:
            got = real_owns(move)
            _swap_for_empty(new, away)
            return got
        return real_owns(move)

    monkeypatch.setattr(lm, "_owns", owns)
    with session_scope() as db:
        assert lm._look_at_kept(db, db.get(LibraryMove, move_id)) == []
    assert calls["n"] == 2 and _states(move_id)[NOTE] == lm.KEPT and _rows(move_id)[NOTE].created
    _put_back(new, away)


def test_the_check_of_listed_files_looks_at_a_kept_copy_itself(lib):
    """Right before the switch a listed file's kept copy is looked at, not only its kind: a copy cut short after the
    last look at the copies stops the switch as a changed copy."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    os.rename(src / HERO2, lib["root"] / "away.cbz")
    _sync(move_id, src)
    assert _states(move_id)[HERO2] == lm.KEPT
    os.truncate(new / HERO2, 10)
    with session_scope() as db:
        run = lm._Run(Ctx(), db, db.get(LibraryMove, move_id))
        with pytest.raises(lm._GuardStop) as stop:
            lm._known_check(run)
    assert stop.value.guard["kind"] == "damaged" and stop.value.guard["rels"] == [HERO2]
    assert _states(move_id)[HERO2] == lm.DAMAGED and (new / HERO2).stat().st_size == 10


def test_the_result_tells_kept_copies_of_an_older_version_apart(lib, monkeypatch):
    """A file rewritten and then gone before its new version was copied: its copy stays (the older version), and
    the result says so in a line of its own instead of counting it with the sound kept copies."""
    src = lib["src"]
    move_id = _full_copy(lib)
    flag = {"on": False}

    def rewrite():
        (src / HERO2).write_bytes(b"A NEWER VERSION, longer than before " * 40)
        flag["on"] = True

    _after_first_pass(monkeypatch, rewrite)
    real = lm._copy_row

    def row_hook(run, row):
        if flag["on"] and row.rel == HERO2 and (src / HERO2).exists():
            (src / HERO2).unlink()  # gone between the comparison that saw the rewrite and its copy
        return real(run, row)

    monkeypatch.setattr(lm, "_copy_row", row_hook)
    result = _copy(move_id)
    assert result.startswith("Copied"), result
    assert "1 files left the old folder before their copies were verified against their last version" in result
    assert "may hold an older version" in result and "their copies stay in the new one" not in result
    vanished = json.loads(_status(move_id).result_json)["vanished"]
    assert vanished["unsure"] == 1 and vanished["unsure_first"] == [HERO2] and vanished["kept"] == 0


def test_a_kept_copy_is_never_deleted_when_its_name_comes_back_as_a_folder(lib, monkeypatch):
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: (src / NOTE).unlink())

    def back():
        (src / NOTE).mkdir()
        (src / NOTE / "inner.txt").write_text("hi")

    _before_nth_pass(monkeypatch, 2, back)
    result = _copy(move_id)
    assert jobs.is_stopped_result(result), result
    assert (new / NOTE).read_text() == "my own note"
    row = _rows(move_id)[NOTE]
    assert row.state == lm.FAILED and row.error == lm.KEPT_RETURNED
    monkeypatch.undo()
    assert jobs.is_stopped_result(_copy(move_id))  # continuing without moving it away changes nothing
    assert (new / NOTE).read_text() == "my own note"
    os.rename(new / NOTE, lib["root"] / "rescued.md")
    result = _copy(move_id)
    assert result.startswith("Copied"), result
    assert (new / NOTE / "inner.txt").read_text() == "hi" and (lib["root"] / "rescued.md").read_text() == "my own note"


def test_a_move_left_open_by_an_earlier_build_stops_with_instructions_and_starts_again(lib):
    """An earlier build left a "gone" row that still claims its copy (it dropped such copies in its next pass): a
    run stops with what to do instead of "files keep changing" after many rounds; cancelled (keeping the partial
    copy) and started again into the same folder, the copy is kept and checked and the move finishes."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / NOTE).unlink()
    with session_scope() as db:
        rid = db.scalar(select(LibraryMoveFile.id).where(LibraryMoveFile.move_id == move_id,
                                                         LibraryMoveFile.rel == NOTE))
        db.get(LibraryMoveFile, rid).state = lm.GONE  # as the earlier build left it, still created
    result = _copy(move_id)
    assert result == lm.LEGACY_ROWS and jobs.is_stopped_result(result)
    assert lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"}) == lm.LEGACY_ROWS
    assert (new / NOTE).read_text() == "my own note"
    with session_scope() as db:
        db.get(LibraryMove, move_id).status = lm.CANCELLED
    assert _move(lib, new) == move_id
    _measure(move_id)
    assert _states(move_id)[NOTE] == lm.KEPT and _rows(move_id)[NOTE].error == lm.KEPT_UNSURE
    _start(move_id)
    result = _copy(move_id)
    assert result.startswith("Copied") and "may hold an older version" in result, result
    assert (new / NOTE).read_text() == "my own note"


@pytest.mark.parametrize("step", ["copy", "cancel"])
def test_temp_files_named_by_an_earlier_build_are_never_taken_as_this_moves(lib, step):
    new = lib["root"] / "new"
    move_id = _full_copy(lib)
    rid = _rows(move_id)[HERO2].id
    stray = new / "Publisher" / "Hero" / f"{lm.TEMP_PREFIX}{rid}.part"  # the earlier pattern, without the token
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"x" * 1000)
    if step == "copy":
        assert _copy(move_id).startswith("Copied")
    else:
        _first_pass(move_id)
        assert _cancel(move_id).startswith("Cancelled")
    assert stray.read_bytes() == b"x" * 1000


def test_every_path_of_a_stop_that_asks_is_logged_and_can_be_downloaded(lib, monkeypatch, caplog):
    import logging

    from app.main import app

    caplog.set_level(logging.WARNING, logger="app.services.library_move")
    ghosts = [f"Publisher/Hero/ghost{i:02d}.cbz" for i in range(30)]
    with session_scope() as db:
        for rel in ghosts:
            db.add(Comic(library_id=lib["id"], path=str(lib["src"] / rel), file_name=rel.rsplit("/", 1)[1],
                         file_ext="cbz"))
    move_id = _move(lib, lib["root"] / "new")
    lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
    guard = _guard(move_id)
    assert guard["kind"] == "known" and guard["count"] == 30 and len(guard["sample"]) == lm.SAMPLE
    assert guard["rels"] == ghosts
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert all(rel in logged for rel in ghosts)
    with session_scope() as db:
        assert "rels" not in lm.describe(db, db.get(LibraryMove, move_id))["guard"]  # the page gets the sample
    _admin_user()
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: 0)
    with TestClient(app) as client:
        _login(client, "mover-reader")
        assert client.get(f"/api/admin/library-moves/{move_id}/guard-list").status_code == 403
        _login(client)
        res = client.get(f"/api/admin/library-moves/{move_id}/guard-list")
        assert res.status_code == 200 and res.text.splitlines() == ghosts
        assert "attachment" in res.headers["content-disposition"]


def test_a_switch_refused_at_the_last_moment_leaves_the_new_folders_writable(lib, libs, monkeypatch):  # noqa: F811
    """A stale entry already holds a path the library would get: the switch is refused BEFORE the folders get the
    source folders' permissions (a read-only source folder), so a file that appears there meanwhile is still
    copied once the entry is gone. A refusal by the switch itself (after the permissions) gives them back too."""
    src, new = lib["src"], lib["root"] / "new"
    (src / "Ro").mkdir()
    (src / "Ro" / "a.txt").write_text("a")
    os.chmod(src / "Ro", 0o555)
    rel = "Publisher/Hero/Hero 001 (2020).cbz"
    try:
        move_id = _full_copy(lib)
        with session_scope() as db:
            other = db.scalar(select(Library).where(Library.id != lib["id"], Library.is_dump.is_(False)))
            stale = Comic(library_id=other.id, path=str(new / rel), file_name="Hero 001 (2020).cbz", file_ext="cbz")
            db.add(stale)
            db.flush()
            stale_id = stale.id
        try:
            result = _copy(move_id)
            assert result.startswith("Stopped: Another entry in the database"), result
            assert os.stat(new / "Ro").st_mode & 0o200
        finally:
            with session_scope() as db:
                db.execute(delete(Comic).where(Comic.id == stale_id))
        os.chmod(src / "Ro", 0o755)
        (src / "Ro" / "b.txt").write_text("b new")
        os.chmod(src / "Ro", 0o555)
        calls = {"n": 0}
        real_clash = lm.path_clash

        def clash_in_the_switch(db, old, new_):
            calls["n"] += 1
            return "a clash found by the switch itself" if calls["n"] == 2 else real_clash(db, old, new_)

        monkeypatch.setattr(lm, "path_clash", clash_in_the_switch)
        assert _copy(move_id) == "Stopped: a clash found by the switch itself"
        assert os.stat(new / "Ro").st_mode & 0o200 and (new / "Ro" / "b.txt").read_text() == "b new"
        monkeypatch.undo()
        assert _copy(move_id).startswith("Copied")
        assert stat_mode(new / "Ro") == 0o555
    finally:
        for p in (src / "Ro", new / "Ro"):
            if p.exists():
                os.chmod(p, 0o755)


def test_manual_mode_says_when_contents_asked_for_could_not_be_compared(lib):
    import shutil

    target = lib["root"] / "by-hand"
    shutil.copytree(lib["src"], target, symlinks=True)
    shutil.rmtree(lib["src"])  # the old folder is gone already
    lib["src"].mkdir()
    move_id, result = _manual(lib, target, content=True)
    assert result["content_check"] and result["compared"] == 0
    assert result["not_compared"] == result["checked"] == 2


def _no_atomic_rename(monkeypatch):
    from app.services import safe_move

    def no_link(*a, **kw):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    monkeypatch.setattr(os, "link", no_link)


@pytest.mark.parametrize("cut", [0, 12])
def test_an_empty_or_half_written_placeholder_the_move_recorded_is_its_own(lib, monkeypatch, cut):
    """A crash while the placeholder is written (nothing, or its first bytes): the move recorded the placeholder's
    identity before writing it, so the next run removes it and finishes the file."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)

    class Crash(BaseException):
        pass

    real_write = os.write

    def write(fd, data):
        if bytes(data).startswith(b"RealLibrary move placeholder"):
            real_write(fd, bytes(data)[:cut])
            raise Crash()
        return real_write(fd, data)

    _no_atomic_rename(monkeypatch)
    monkeypatch.setattr(os, "write", write)
    with pytest.raises(Crash):
        _copy(move_id)
    monkeypatch.undo()
    lm._active.clear()
    left = [p for p in new.rglob("*") if p.is_file() and p.stat().st_size == cut and not p.name.startswith(".")]
    assert len(left) == 1, left
    result = _copy(move_id)
    assert result.startswith("Copied"), result
    assert _tree(new) == {k: v for k, v in _tree(src).items() if not k.startswith("#")}


def test_an_empty_placeholder_the_move_could_not_record_is_named_with_what_to_do(lib, monkeypatch):
    """A crash right after the placeholder was created, before its identity was recorded: an empty file proves
    nothing, so it is never removed; the row names the file and says what to do. Removed by hand, the move goes on."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)

    class Crash(BaseException):
        pass

    real_rename = lm.rename_noreplace

    def crash_before_record(temp, final, placeholder=b"", on_reserve=None):
        def crash(st):
            raise Crash()

        return real_rename(temp, final, placeholder=placeholder, on_reserve=crash)

    _no_atomic_rename(monkeypatch)
    monkeypatch.setattr(lm, "rename_noreplace", crash_before_record)
    with pytest.raises(Crash):
        _copy(move_id)
    monkeypatch.undo()
    lm._active.clear()
    left = [p for p in new.rglob("*") if p.is_file() and p.stat().st_size == 0 and not p.name.startswith(".")]
    assert len(left) == 1, left
    assert jobs.is_stopped_result(_copy(move_id))
    failed = {r.rel: r.error for r in _rows(move_id).values() if r.state == lm.FAILED}
    rel = str(left[0].relative_to(new))
    assert failed == {rel: lm.PLACEHOLDER_LEFT.format(path=left[0])}
    assert left[0].exists()
    left[0].unlink()
    result = _copy(move_id)
    assert result.startswith("Copied"), result
    assert _tree(new) == {k: v for k, v in _tree(src).items() if not k.startswith("#")}


def test_a_confirmation_marks_the_earlier_files_it_covered(lib):
    """Files gone over several comparisons add up to a stop; its confirmation covers all of them, also those an
    earlier comparison found gone, so the next comparison does not ask about them again."""
    _many(lib, 100, "Bulk")
    src = lib["src"]
    move_id = _full_copy(lib)
    _first_pass(move_id)
    stop = None
    for _round in range(8):
        for victim in sorted((src / "Bulk").glob("*"))[:10]:
            victim.unlink()
        try:
            _sync(move_id, src)
        except lm._Vanish as v:
            stop = v
            break
    assert stop is not None and stop.gone == 30
    _sync(move_id, src, confirmed=lm._token("vanish", stop.rels))
    assert sum(1 for r in _rows(move_id).values() if r.vanish_ok) == 30
    _sync(move_id, src)  # nothing new went: no stop


def test_a_confirmed_file_that_comes_back_and_goes_again_is_counted_again(lib):
    _many(lib, 100, "Bulk")
    src = lib["src"]
    move_id = _full_copy(lib)
    _first_pass(move_id)
    victims = sorted((src / "Bulk").glob("*"))[:30]
    data = {v: v.read_bytes() for v in victims}
    for v in victims:
        v.unlink()
    with pytest.raises(lm._Vanish) as stop:
        _sync(move_id, src)
    _sync(move_id, src, confirmed=lm._token("vanish", stop.value.rels))
    for v in victims:
        v.write_bytes(data[v])
    _sync(move_id, src)
    assert not any(r.vanish_ok for r in _rows(move_id).values())  # the confirmation is not carried over
    for v in victims:
        v.unlink()
    with pytest.raises(lm._Vanish):
        _sync(move_id, src)


def test_the_measurements_known_files_confirmation_covers_exactly_its_set(lib):
    def ghosts(tag):
        with session_scope() as db:
            for i in range(30):
                db.add(Comic(library_id=lib["id"], path=str(lib["src"] / "Publisher" / "Hero" / f"{tag}{i:02d}.cbz"),
                             file_name=f"{tag}{i:02d}.cbz", file_ext="cbz"))

    def drop(tag):
        with session_scope() as db:
            db.execute(delete(Comic).where(Comic.library_id == lib["id"], Comic.file_name.like(f"{tag}%")))

    ghosts("aaa")
    move_id = _move(lib, lib["root"] / "new")
    lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
    assert _guard(move_id)["kind"] == "known" and _guard(move_id)["count"] == 30
    _confirm(move_id)
    drop("aaa")
    ghosts("bbb")  # as many other files are missing now
    lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
    guard = _guard(move_id)
    assert _status(move_id).status == lm.PLANNED and guard["kind"] == "known" and not guard["confirmed"]
    assert guard["sample"][0] == "Publisher/Hero/bbb00.cbz"


def test_the_manual_switch_looks_again_with_the_checks_own_rule(lib):
    import shutil

    target = lib["root"] / "by-hand"
    shutil.copytree(lib["src"], target, symlinks=True)
    move_id, result = _manual(lib, target)
    assert result["missing"] == 0 and result["different"] == 0
    (target / HERO2).write_bytes(b"x")  # changed after the check, still a file
    with session_scope() as db:
        with pytest.raises(lm.MoveError, match="changed since the check"):
            lm.switch_manual(db, db.get(LibraryMove, move_id), accept_missing=False)


# --- cancel reads the originals, damaged confirmations bound to the files, placeholder status change time --

def _undo(monkeypatch) -> None:
    """``monkeypatch.undo()`` without undoing the suite's own guard (conftest ``_no_background_threads``): a later
    ``with TestClient(app)`` in the same test must not start the real job threads."""
    from app import watcher

    monkeypatch.undo()
    monkeypatch.setattr(jobs, "start", lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "stop", lambda *a, **kw: None)
    monkeypatch.setattr(watcher, "start", lambda *a, **kw: None)


def _failing_reads(monkeypatch, under: Path, only: set[str] | None = None) -> list[str]:
    """Every read of a file under ``under`` (or only of the paths in ``only``) fails with EIO, as a bad sector does
    while the entry itself looks fine (opens, same size and dates). Returns the paths whose reads were attempted."""
    attempts: list[str] = []
    real_read = os.read

    def read(fd, n):
        try:
            path = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            path = ""
        if path.startswith(str(under) + "/") and (only is None or path in only):
            attempts.append(path)
            raise OSError(errno.EIO, "Input/output error")
        return real_read(fd, n)

    monkeypatch.setattr(os, "read", read)
    return attempts


def test_cancel_reads_every_original_before_its_copy_goes_and_keeps_the_copy_when_it_cannot(lib, monkeypatch):
    """An original whose entry looks unchanged but whose reads fail (bad sectors): before a copy is removed its
    original is read in full and compared with the copy's checksum, so the copy stays, listed with the reason. The
    other copies go."""
    _many(lib, 4, "Bulk")
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    failing = str(src / HERO2)
    attempts = _failing_reads(monkeypatch, src, {failing})
    try:
        assert _cancel(move_id).startswith("Cancelled")
    finally:
        _undo(monkeypatch)
    assert attempts, "the original was never read"
    assert (new / HERO2).exists()
    assert _kept(move_id)[HERO2] == "Its original cannot be read (Input/output error): kept"
    assert not (new / NOTE).exists() and not any((new / "Bulk").glob("*"))


def test_cancel_keeps_a_copy_whose_original_holds_other_bytes_at_the_recorded_state(lib):
    """An original whose bytes changed while size, dates, status change time and inode stayed as recorded (silent
    corruption, or a tool that restores every date): only reading it shows it. The copy stays."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    _rewrite_same_size(src / HERO2, b"q" * os.stat(src / HERO2).st_size)
    st = os.lstat(src / HERO2)
    with session_scope() as db:  # the record as if the copy's checksum had been taken at this very state
        row = db.scalar(select(LibraryMoveFile).where(LibraryMoveFile.move_id == move_id, LibraryMoveFile.rel == HERO2))
        row.hash_size, row.hash_mtime_ns, row.hash_ctime_ns, row.hash_ino = (st.st_size, st.st_mtime_ns,
                                                                           st.st_ctime_ns, lm._i64(st.st_ino))
    assert _cancel(move_id).startswith("Cancelled")
    assert (new / HERO2).exists() and _kept(move_id)[HERO2] == lm.ORIGINAL_DIFFERS
    assert not (new / NOTE).exists()


def test_cancel_never_reads_an_original_the_cheap_look_already_refuses(lib, monkeypatch):
    """A changed original (another size) keeps its copy by the look at its entry alone: it is not read at all."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    (src / HERO2).write_bytes(b"shorter")
    attempts = _failing_reads(monkeypatch, src, {str(src / HERO2)})
    try:
        assert _cancel(move_id).startswith("Cancelled")
    finally:
        _undo(monkeypatch)
    assert attempts == [] and _kept(move_id)[HERO2] == lm.ORIGINAL_CHANGED and (new / HERO2).exists()


def test_cancel_shows_its_progress_while_it_reads_and_can_be_stopped(lib, monkeypatch):
    """The removal reads every original: the page sees its progress (files and bytes read) while it reads, the
    user's Stop ends it between two files with the move still open and a note, and a second cancel removes the
    rest."""
    _many(lib, 4, "Bulk")
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    seen = []
    real = lm._sha_fd

    def watch(fd, progress=None):
        out = real(fd, progress)
        with lm._lock:
            seen.append(dict(lm._live.get(move_id) or {}))
        return out

    monkeypatch.setattr(lm, "_sha_fd", watch)
    monkeypatch.setattr(lm, "SHOW_EVERY", 0)
    with pytest.raises(jobs.JobStopped):
        lm.run_job(Ctx(stop_after=2), {"move_id": move_id, "step": "cancel"})
    assert seen and all(s.get("step") == "cancel" for s in seen)
    assert seen[-1]["bytes_done"] > 0 and seen[-1]["files_total"] > 0
    assert lm._live.get(move_id) is None  # nothing left on the page once the job ended
    move = _status(move_id)
    assert move.status == lm.COPYING and move.message == lm.CANCEL_STOPPED
    left = [p for p in new.rglob("*") if p.is_file() and not p.name.startswith(".")]
    assert left  # stopped part way: the rest is still there
    _undo(monkeypatch)
    assert _cancel(move_id).startswith("Cancelled")
    assert not [p for p in new.rglob("*") if p.is_file()]


def _kept_copy_damaged(lib, monkeypatch) -> int:
    """HERO2 leaves the library after its copy was verified (its copy is kept), then the kept copy is cut to 10 bytes
    in the new folder: the copy run stops before the switch and asks about it (kind "damaged")."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "away.cbz"
    move_id = _full_copy(lib)
    _after_first_pass(monkeypatch, lambda: os.rename(src / HERO2, away))
    _before_nth_pass(monkeypatch, 2, lambda: os.truncate(new / HERO2, 10))
    result = _copy(move_id)
    _undo(monkeypatch)
    assert jobs.is_stopped_result(result) and _guard(move_id)["kind"] == "damaged", result
    return move_id


def _cancel_keeping(move_id: int, monkeypatch) -> None:
    """"Cancel the move" keeping the partial copy, through the route the page uses."""
    from app.main import app

    _admin_user()
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: 0)
    with TestClient(app) as client:
        _login(client)
        res = client.post(f"/api/admin/library-moves/{move_id}/cancel", json={"remove_partial": False}, headers=H)
        assert res.status_code == 200, res.text
    _undo(monkeypatch)


@pytest.mark.parametrize("change", ["other size", "same size, other date"])
def test_a_damaged_copy_changed_after_its_confirmation_asks_again(lib, monkeypatch, change):
    """The confirmation covers each damaged copy as the page showed it (path, size and date): a copy replaced or
    rewritten between the confirmation and the run stops the run again, and the library stays where it is."""
    new = lib["root"] / "new"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    assert _confirm(move_id) == "copy"
    st = os.stat(new / HERO2)
    if change == "other size":
        (new / HERO2).write_bytes(b"other bytes of another size")
    else:
        os.utime(new / HERO2, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    result = _copy(move_id)
    assert jobs.is_stopped_result(result), result
    assert _guard(move_id)["kind"] == "damaged" and not _guard(move_id).get("confirmed")
    assert _status(move_id).status == lm.COPYING
    with session_scope() as db:
        assert db.get(Library, lib["id"]).path == str(lib["src"])
    assert _confirm(move_id) == "copy"  # confirmed as it is now: the move switches
    assert _copy(move_id).startswith("Copied")


@pytest.mark.parametrize("how", ["cancel keeping the copy", "cancel removing the copy", "cancelled elsewhere"])
def test_a_damaged_confirmation_does_not_survive_a_cancel(lib, monkeypatch, how):
    """Confirmed, then the switch is refused for another reason, then the move is cancelled (the confirmation is
    dropped either way) and, keeping the copy, started again into the same folder: the switch asks again about the
    damaged copy (the confirmation belonged to the cancelled move), and the copy is still there, untouched."""
    new = lib["root"] / "new"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    assert _confirm(move_id) == "copy"
    monkeypatch.setattr(lm, "path_clash", lambda *a: "CLASH")
    assert _copy(move_id) == "Stopped: CLASH"
    _undo(monkeypatch)
    assert _rows(move_id)[HERO2].error == lm.DAMAGED_OK
    if how == "cancel keeping the copy":
        _cancel_keeping(move_id, monkeypatch)
    elif how == "cancelled elsewhere":  # e.g. by an earlier build: taking the move up again drops it all the same
        with session_scope() as db:
            db.get(LibraryMove, move_id).status = lm.CANCELLED
    else:
        assert _cancel(move_id).startswith("Cancelled")  # its original is gone: the damaged copy stays
    if how != "cancelled elsewhere":
        assert _rows(move_id)[HERO2].error != lm.DAMAGED_OK
    assert (new / HERO2).stat().st_size == 10
    if how == "cancel removing the copy":
        return  # its marker is gone with the rest: the folder is not this move's to take up again
    assert _move(lib, new) == move_id
    _measure(move_id)
    _start(move_id)
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and _guard(move_id)["kind"] == "damaged", result
    assert (new / HERO2).stat().st_size == 10


def test_a_damaged_copy_that_reads_back_as_written_again_is_kept_again(lib, monkeypatch):
    """A damaged kept copy put back byte for byte (the user had it elsewhere): "Check again" reads it, it is kept
    again (no confirmation needed, any it had is dropped), and the switch keeps the file in the library."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "away.cbz"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    assert _confirm(move_id) == "copy"
    monkeypatch.setattr(lm, "path_clash", lambda *a: "CLASH")
    assert _copy(move_id) == "Stopped: CLASH"  # confirmed, then refused for another reason
    _undo(monkeypatch)
    assert _rows(move_id)[HERO2].error == lm.DAMAGED_OK
    (new / HERO2).write_bytes(away.read_bytes())  # put back, with today's date
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    assert not jobs.is_stopped_result(result), result
    row = _rows(move_id)[HERO2]
    assert row.state == lm.KEPT and row.error == lm.KEPT_NOTE
    assert row.copy_mtime_ns == os.stat(new / HERO2).st_mtime_ns
    assert _copy(move_id).startswith("Copied")
    with session_scope() as db:
        comic = db.get(Comic, lib["comics"][1])
        assert not comic.missing and comic.path == str(new / HERO2)


def test_a_damaged_copy_with_other_bytes_stays_damaged_at_check_again(lib, monkeypatch):
    new = lib["root"] / "new"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    assert _states(move_id)[HERO2] == lm.DAMAGED and (new / HERO2).stat().st_size == 10


@pytest.mark.parametrize("state", ["kept", "damaged"])
@pytest.mark.parametrize("step", ["verify", "measure"])
def test_a_kept_copy_that_cannot_be_read_stops_the_run_and_keeps_its_state(lib, monkeypatch, state, step):
    """A read error is not a mismatch: a kept (or damaged) copy whose reads fail stays as it is, the run stops with
    "could not be read", and once it reads again nothing of it was lost."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "away.cbz"
    if state == "kept":
        move_id = _full_copy(lib)
        _first_pass(move_id)
        os.rename(src / HERO2, away)
        _sync(move_id, src)
    else:
        move_id = _kept_copy_damaged(lib, monkeypatch)
    before = _rows(move_id)[HERO2]
    assert before.state == state
    if step == "measure":
        _cancel_keeping(move_id, monkeypatch)
        assert _move(lib, new) == move_id
    _failing_reads(monkeypatch, new, {str(new / HERO2)})
    if step == "verify":
        result = lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    else:
        result = lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
    _undo(monkeypatch)
    assert jobs.is_stopped_result(result) and "could not be read" in str(result), result
    after = _rows(move_id)[HERO2]
    assert (after.state, after.error, after.sha256) == (before.state, before.error, before.sha256)
    if state == "kept":
        result = lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"}) if step == "verify" else \
            lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
        assert not jobs.is_stopped_result(result) and _states(move_id)[HERO2] == lm.KEPT, result


def test_the_switch_logs_every_confirmed_damaged_copy_the_library_lists(lib, monkeypatch, caplog):
    """A confirmed damaged copy of a file the library lists is flagged missing at the switch, and nothing remembers
    it after that (a later scan shows the file again): the log names each one with what to do."""
    import logging

    new = lib["root"] / "new"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    assert _confirm(move_id) == "copy"
    with caplog.at_level(logging.WARNING, logger=lm.log.name):
        assert _copy(move_id).startswith("Copied")
    lines = [r.getMessage() for r in caplog.records if "flagged missing" in r.getMessage()]
    assert len(lines) == 1 and str(new / HERO2) in lines[0] and "replace it with a good copy or delete it" in lines[0]
    with session_scope() as db:
        assert db.get(Comic, lib["comics"][1]).missing


def _crash_right_after_the_placeholder(lib, monkeypatch) -> tuple[int, Path]:
    """A run cut off right after the empty placeholder was created and recorded (nothing written into it yet), on a
    share without atomic rename and hard links. Returns the move and the empty placeholder."""
    new = lib["root"] / "new"
    move_id = _full_copy(lib)

    class Crash(BaseException):
        pass

    real_write = os.write

    def write(fd, data):
        if bytes(data).startswith(b"RealLibrary move placeholder"):
            raise Crash()
        return real_write(fd, data)

    _no_atomic_rename(monkeypatch)
    monkeypatch.setattr(os, "write", write)
    with pytest.raises(Crash):
        _copy(move_id)
    _undo(monkeypatch)
    lm._active.clear()
    left = [p for p in new.rglob("*") if p.is_file() and p.stat().st_size == 0 and not p.name.startswith(".")]
    assert len(left) == 1, left
    return move_id, left[0]


def _placeholder_row(move_id: int, final: Path, new: Path) -> LibraryMoveFile:
    return _rows(move_id)[str(final.relative_to(new))]


def test_an_empty_file_of_the_user_at_a_reused_inode_number_is_never_taken_for_the_placeholder(lib, monkeypatch):
    """The user removed the empty placeholder and made an own empty file of that name, and the file system gave it
    the freed inode number (stood in for by writing that number into the record): the status change time the
    placeholder had when it was created does not match, so the file is never removed; the row names it."""
    new = lib["root"] / "new"
    move_id, ph = _crash_right_after_the_placeholder(lib, monkeypatch)
    assert _placeholder_row(move_id, ph, new).placeholder_ctime_ns == ph.stat().st_ctime_ns
    ph.unlink()
    ph.write_bytes(b"")
    st = ph.stat()
    with session_scope() as db:  # inode reuse: the user's file has the recorded device and inode
        row = db.get(LibraryMoveFile, _placeholder_row(move_id, ph, new).id)
        row.placeholder_dev, row.placeholder_ino = st.st_dev, lm._i64(st.st_ino)
    result = _copy(move_id)
    assert jobs.is_stopped_result(result), result
    assert ph.exists() and ph.stat().st_size == 0 and ph.stat().st_ino == st.st_ino
    assert _placeholder_row(move_id, ph, new).error.startswith("An empty or partly written file is at this name")


def test_an_empty_placeholder_recorded_without_its_status_change_time_is_named_with_what_to_do(lib, monkeypatch):
    """A row recorded by an earlier build (device and inode, no status change time) never proves an empty file:
    the row names the file and what to do, and removed by hand the move goes on."""
    src, new = lib["src"], lib["root"] / "new"
    move_id, ph = _crash_right_after_the_placeholder(lib, monkeypatch)
    with session_scope() as db:
        db.get(LibraryMoveFile, _placeholder_row(move_id, ph, new).id).placeholder_ctime_ns = None
    result = _copy(move_id)
    assert jobs.is_stopped_result(result) and ph.exists() and ph.stat().st_size == 0, result
    assert _placeholder_row(move_id, ph, new).error.startswith("An empty or partly written file is at this name")
    ph.unlink()
    assert _copy(move_id).startswith("Copied")
    assert _tree(new) == {k: v for k, v in _tree(src).items() if not k.startswith("#")}


def test_cancel_removes_the_moves_temp_files_even_when_the_library_folder_goes_away_during_the_removal(lib,
                                                                                                    monkeypatch):
    """The library's folder becomes another one (an empty folder) right after the first copy was removed: every
    copy not removed yet stays, but this move's own temp files go (an unfinished write of the move in the new folder,
    never a verified copy: it holds no file the user could lose)."""
    _many(lib, 5, "Bulk")
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "away"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    rel = "Bulk/f004.bin"
    temp = lm._temp_for(new / rel, _rows(move_id)[rel].id, _status(move_id).token)
    temp.write_bytes(b"x" * 50)  # what a cut-off run left
    real_unlink = Path.unlink
    swapped = {"done": False}

    def unlink(self, *a, **kw):
        out = real_unlink(self, *a, **kw)
        if not swapped["done"] and str(self).startswith(str(new)) and not self.name.endswith(".part"):
            swapped["done"] = True
            _swap_for_empty(src, away)
        return out

    monkeypatch.setattr(Path, "unlink", unlink)
    assert _cancel(move_id).startswith("Cancelled; removed 1 files")
    _undo(monkeypatch)
    _put_back(src, away)
    assert not temp.exists()
    left = sorted(str(p.relative_to(new)) for p in new.rglob("*") if p.is_file() and not p.name.startswith("."))
    assert len(left) >= 5 and rel in left
    assert all(e in (lm.NO_ORIGINAL, lm.CANCEL_OTHER) for r, e in _kept(move_id).items() if not r.endswith("/"))


def test_the_page_offers_the_full_list_only_for_a_stop_that_carries_one(lib, monkeypatch):
    """A stop written by an earlier build has no list of paths: the page is told so (``listed``) and does not offer
    the download, whose route answers 404 for it; a stop with its list offers it."""
    from app.main import app

    ghosts = [f"Publisher/Hero/ghost{i:02d}.cbz" for i in range(30)]
    with session_scope() as db:
        for rel in ghosts:
            db.add(Comic(library_id=lib["id"], path=str(lib["src"] / rel), file_name=rel.rsplit("/", 1)[1],
                         file_ext="cbz"))
    move_id = _move(lib, lib["root"] / "new")
    lm.run_scan(Ctx(), {"move_id": move_id, "step": "measure"})
    _admin_user()
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: 0)
    with TestClient(app) as client:
        _login(client)
        page = client.get(f"/api/admin/library-moves/{move_id}").json()
        assert page["guard"]["kind"] == "known" and page["guard"]["listed"] is True
        assert client.get(f"/api/admin/library-moves/{move_id}/guard-list").status_code == 200
        with session_scope() as db:  # as an earlier build wrote it: no paths
            move = db.get(LibraryMove, move_id)
            guard = json.loads(move.guard_json)
            guard.pop("rels")
            move.guard_json = json.dumps(guard)
        page = client.get(f"/api/admin/library-moves/{move_id}").json()
        assert "confirm_gone" in page["actions"] and page["guard"]["listed"] is False
        assert client.get(f"/api/admin/library-moves/{move_id}/guard-list").status_code == 404


def test_a_repaired_copy_of_a_file_not_verified_against_its_last_version_is_kept_as_unsure_again(lib, monkeypatch):
    """A damaged copy put back as written is kept again with what the move knew before: here the file's last
    version seen was not the one its copy was verified against, so the copy is "kept, maybe older" again."""
    new, away = lib["root"] / "new", lib["root"] / "away.cbz"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    with session_scope() as db:  # the source was last seen at another state than the copy's checksum was taken at
        row = db.get(LibraryMoveFile, _rows(move_id)[HERO2].id)
        row.size = row.size + 1
    (new / HERO2).write_bytes(away.read_bytes())
    lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    row = _rows(move_id)[HERO2]
    assert row.state == lm.KEPT and row.error == lm.KEPT_UNSURE


def test_cancel_keeps_a_copy_whose_original_changed_while_it_was_read(lib, monkeypatch):
    """The original is written to right after its bytes were read (they matched): it is no longer what was read,
    so its copy stays."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    real = lm._sha_fd

    def read_then_append(fd, progress=None):
        out = real(fd, progress)
        if os.readlink(f"/proc/self/fd/{fd}") == str(src / HERO2):
            with open(src / HERO2, "ab") as fh:
                fh.write(b"more")
        return out

    monkeypatch.setattr(lm, "_sha_fd", read_then_append)
    assert _cancel(move_id).startswith("Cancelled")
    _undo(monkeypatch)
    assert (new / HERO2).exists() and _kept(move_id)[HERO2] == lm.ORIGINAL_CHANGED


@pytest.mark.parametrize("at_open", [1, 2])
def test_cancel_keeps_a_copy_whose_original_is_swapped_between_its_look_and_its_opening(lib, monkeypatch, at_open):
    """The original is replaced right after its entry was looked at and before it is opened (at the cheap look, or
    when it is opened to be read): the opened file is not the one looked at (``fstat``), so it is not read at all and
    the copy stays."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    victim = src / HERO2
    real_open = os.open
    opened = {"n": 0}

    def swap_then_open(path, flags, *a, **kw):
        if str(path) == str(victim):
            opened["n"] += 1
            if opened["n"] == at_open:
                os.unlink(victim)
                victim.write_bytes(b"OTHER BYTES")
        return real_open(path, flags, *a, **kw)

    monkeypatch.setattr(os, "open", swap_then_open)
    real_sha = lm._sha_fd
    read = []
    monkeypatch.setattr(lm, "_sha_fd", lambda fd, progress=None: read.append(os.readlink(f"/proc/self/fd/{fd}"))
                        or real_sha(fd, progress))
    assert _cancel(move_id).startswith("Cancelled")
    _undo(monkeypatch)
    assert (new / HERO2).exists() and _kept(move_id)[HERO2] == lm.ORIGINAL_CHANGED
    assert str(victim) not in read


def test_a_second_damaged_copy_after_the_confirmation_asks_again_for_both(lib, monkeypatch):
    """The confirmation covers the set it was given for: another kept copy damaged before the confirmed run makes
    the run stop again, naming both."""
    src, new = lib["src"], lib["root"] / "new"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    assert _confirm(move_id) == "copy"
    (src / NOTE).unlink()
    _before_nth_pass(monkeypatch, 2, lambda: os.truncate(new / NOTE, 3))
    result = _copy(move_id)
    _undo(monkeypatch)
    assert jobs.is_stopped_result(result) and _status(move_id).status == lm.COPYING, result
    assert sorted(_guard(move_id)["rels"]) == sorted([HERO2, NOTE])


def test_a_confirmed_damaged_copy_is_not_asked_about_again_after_a_later_refusal(lib, monkeypatch):
    """Confirmed, then the switch refused for another reason: the next Continue of the same move does not ask
    about the same, unchanged copy again, and does not read it (it is read again only by Check again or a move
    taken up again)."""
    new = lib["root"] / "new"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    assert _confirm(move_id) == "copy"
    monkeypatch.setattr(lm, "path_clash", lambda *a: "CLASH")
    assert _copy(move_id) == "Stopped: CLASH"
    _undo(monkeypatch)
    attempts = _failing_reads(monkeypatch, new, {str(new / HERO2)})
    result = _copy(move_id)
    _undo(monkeypatch)
    assert result.startswith("Copied"), result
    assert attempts == []


def test_the_switch_itself_refuses_an_unconfirmed_damaged_copy(lib, monkeypatch):
    move_id = _kept_copy_damaged(lib, monkeypatch)
    with session_scope() as db:
        with pytest.raises(lm.MoveConflict):
            lm.switch(db, db.get(LibraryMove, move_id))
        assert db.get(Library, lib["id"]).path == str(lib["src"])


def test_the_confirmation_route_takes_a_damaged_confirmation_once(lib, monkeypatch):
    from app.main import app

    move_id = _kept_copy_damaged(lib, monkeypatch)
    guard = _guard(move_id)
    _admin_user()
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: 0)
    body = {"kind": "damaged", "count": guard["count"], "token": guard["token"]}
    with TestClient(app) as client:
        _login(client)
        res = client.post(f"/api/admin/library-moves/{move_id}/confirm-gone", json=body, headers=H)
        assert res.status_code == 200, res.text
        res = client.post(f"/api/admin/library-moves/{move_id}/confirm-gone", json=body, headers=H)
        assert res.status_code == 409
    assert _guard(move_id)["confirmed"] is True


def test_a_kept_copy_that_cannot_be_looked_at_keeps_its_state(lib, monkeypatch):
    """An error looking at a kept copy (not "no such file") proves nothing: the row is neither dropped nor marked
    damaged, and the step stops saying so."""
    src, new, away = lib["src"], lib["root"] / "new", lib["root"] / "away.cbz"
    move_id = _full_copy(lib)
    _first_pass(move_id)
    os.rename(src / HERO2, away)
    _sync(move_id, src)
    before = _rows(move_id)[HERO2]
    real_lstat = os.lstat

    def lstat(path, *a, **kw):
        if str(path) == str(new / HERO2):
            raise OSError(errno.EIO, "Input/output error")
        return real_lstat(path, *a, **kw)

    monkeypatch.setattr(os, "lstat", lstat)
    result = lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    _undo(monkeypatch)
    assert jobs.is_stopped_result(result) and "could not be read" in str(result), result
    after = _rows(move_id)[HERO2]
    assert (after.state, after.created, after.sha256) == (lm.KEPT, True, before.sha256)


@pytest.mark.parametrize("when", ["swapped before it is opened", "changed right after it was read"])
def test_a_damaged_copy_is_kept_again_only_when_the_file_read_is_the_file_looked_at(lib, monkeypatch, when):
    """A damaged copy whose good bytes are read from another file than the one looked at (swapped before it was
    opened) or that changed right after it was read is not taken as repaired: it stays damaged."""
    new, away = lib["root"] / "new", lib["root"] / "away.cbz"
    move_id = _kept_copy_damaged(lib, monkeypatch)
    good = away.read_bytes()
    target = new / HERO2
    read: list[str] = []  # files read by the check: the swapped-in file is not read at all
    if when == "swapped before it is opened":
        real_open = os.open
        done = {"x": False}

        def swap_then_open(path, flags, *a, **kw):
            if not done["x"] and str(path) == str(target):
                done["x"] = True
                os.unlink(target)
                target.write_bytes(good)
            return real_open(path, flags, *a, **kw)

        monkeypatch.setattr(os, "open", swap_then_open)
        real_sha = lm._sha_fd
        monkeypatch.setattr(lm, "_sha_fd", lambda fd, progress=None: read.append(os.readlink(f"/proc/self/fd/{fd}"))
                            or real_sha(fd, progress))
    else:
        target.write_bytes(good)
        real = lm._sha_fd

        def read_then_change(fd, progress=None):
            out = real(fd, progress)
            if os.readlink(f"/proc/self/fd/{fd}") == str(target):
                with open(target, "ab") as fh:
                    fh.write(b"more")
            return out

        monkeypatch.setattr(lm, "_sha_fd", read_then_change)
    lm.run_job(Ctx(), {"move_id": move_id, "step": "verify"})
    _undo(monkeypatch)
    assert _states(move_id)[HERO2] == lm.DAMAGED and str(target) not in read
