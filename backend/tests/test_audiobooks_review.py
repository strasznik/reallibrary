"""Audiobooks after the 0.73: a unit owns only its own files (trash, restore, delete and the Dump
accept never take another audiobook along), one rule for a folder with one audio file, disc folders only when the name
is just a marker and a number, moves that check for running copies and can be finished or undone after a crash."""

import json
import os
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Audiobook, Library, TrashItem
from app.services import audiobooks, scanner
from tests.test_audiobooks import _admin, _audio_lib, _dump, _folder_book, _reader, _row, _scan
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402
import bookfiles  # noqa: E402


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _every_audio_file_in_a_unit(root: Path) -> None:
    units = audiobooks.discover(root)
    owned = set()
    for u in units:
        owned |= {str(p) for p, _ in u.tracks}
    audio = {str(p) for p in root.rglob("*") if p.is_file() and audiobooks.is_audio(p)}
    assert audio <= owned, sorted(audio - owned)


# --- a unit owns only its own files ----------------------------------------------------------------------

def _nest(lib_root: Path, author: str, loose: int) -> Path:
    parent = lib_root / author
    for i in range(1, loose + 1):
        audiofiles.make_mp3(parent / f"{i:02d} Loose Story.mp3", 0.5)
    (parent / "cover.jpg").write_bytes(bookfiles.cover_jpeg(author))
    for name in ("Nested Book A", "Nested Book B"):
        for i in (1, 2):
            audiofiles.make_mp3(parent / name / f"{i:02d}.mp3", 0.5)
    return parent


@pytest.mark.parametrize("loose", [1, 2])
def test_trash_of_a_unit_in_a_folder_with_nested_audiobooks_takes_only_its_own_files(libs, loose):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        parent = _nest(Path(lib.path), f"Znest Author {loose}", loose)
        _scan(db, lib)
        units = {u.path: u for u in audiobooks.discover(Path(lib.path)) if str(u.path).startswith(str(parent))}
        nested = [parent / "Nested Book A", parent / "Nested Book B"]
        assert all(n in units for n in nested)
        own = parent if loose == 2 else parent / "01 Loose Story.mp3"
        assert own in units and len(units) == 3
        aid, nested_ids = _row(db, own).id, [_row(db, n).id for n in nested]
    admin = _admin()
    preview = admin.get(f"/api/audiobooks/{aid}/trash-preview").json()
    assert not preview["whole_folder"] and "01 Loose Story.mp3" in preview["files"]
    if loose == 2:  # a folder unit sharing its folder: the subfolders that stay are named
        assert sorted(preview["kept"]) == ["Nested Book A", "Nested Book B"]
        assert set(preview["files"]) == {"01 Loose Story.mp3", "02 Loose Story.mp3", "cover.jpg"}
    else:  # one stray file next to the books: only that file
        assert preview["files"] == ["01 Loose Story.mp3"]
    res = admin.post(f"/api/audiobooks/{aid}/trash", headers=H)
    assert res.status_code == 200, res.text
    item_id = res.json()["trash_id"]
    for n in nested:
        assert _files(n) == {"01.mp3", "02.mp3"}  # never moved
    assert not (parent / "01 Loose Story.mp3").exists()
    with session_scope() as db:
        item = db.get(TrashItem, item_id)
        trashed = Path(item.trash_path)
        moved = _files(trashed) if trashed.is_dir() else {trashed.name}
        assert not any(m.startswith("Nested Book") for m in moved)
        _scan(db, db.get(Library, db.get(Audiobook, nested_ids[0]).library_id))
        assert not any(db.get(Audiobook, i).missing for i in nested_ids)
    # restore puts them back next to the nested books
    res = admin.post(f"/api/trash/{item_id}/restore", headers=H)
    assert res.status_code == 200, res.text
    assert (parent / "01 Loose Story.mp3").is_file()
    with session_scope() as db:
        assert db.get(Audiobook, aid).path == str(own) and not db.get(Audiobook, aid).trashed
    # trash again and delete for good: only its own files go
    item_id = admin.post(f"/api/audiobooks/{aid}/trash", headers=H).json()["trash_id"]
    assert admin.delete(f"/api/trash/{item_id}", headers=H).status_code == 200
    for n in nested:
        assert _files(n) == {"01.mp3", "02.mp3"}


def test_deleting_a_trash_item_never_deletes_another_items_files_inside_it(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        parent = _nest(Path(lib.path), "Znest Order", 2)
        _scan(db, lib)
        parent_id, nested_id = _row(db, parent).id, _row(db, parent / "Nested Book A").id
    admin = _admin()
    first = admin.post(f"/api/audiobooks/{parent_id}/trash", headers=H).json()["trash_id"]
    second = admin.post(f"/api/audiobooks/{nested_id}/trash", headers=H).json()["trash_id"]
    with session_scope() as db:
        nested_trash = Path(db.get(TrashItem, second).trash_path)
    assert _files(nested_trash) == {"01.mp3", "02.mp3"}
    assert admin.delete(f"/api/trash/{first}", headers=H).status_code == 200
    assert _files(nested_trash) == {"01.mp3", "02.mp3"}  # the other trash item keeps its files
    assert admin.post(f"/api/trash/{second}/restore", headers=H).status_code == 200
    assert _files(parent / "Nested Book A") == {"01.mp3", "02.mp3"}


def test_dump_accept_of_a_folder_holding_other_audiobooks_moves_only_its_own_files(libs):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        parent = Path(dump.path) / "Audiobooks" / "Zdumpnest Author - Zdumpnest Story"
        for i in (1, 2):
            audiofiles.make_mp3(parent / f"{i:02d}.mp3", 0.5)
        for i in (1, 2):
            audiofiles.make_mp3(parent / "Zdumpnest Other" / f"{i:02d}.mp3", 0.5)
        _scan(db, dump)
        aid, other = _row(db, parent).id, _row(db, parent / "Zdumpnest Other").id
    res = _admin().post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
    assert res.status_code == 200, res.text
    assert _files(Path(res.json()["path"])) == {"01.mp3", "02.mp3"}
    assert _files(parent / "Zdumpnest Other") == {"01.mp3", "02.mp3"}
    with session_scope() as db:
        assert db.get(Audiobook, other).path == str(parent / "Zdumpnest Other")


# --- one rule for a folder with exactly one audio file --------------------------------------------------

def test_single_mp3_accepted_from_the_dump_stays_playable_after_a_library_scan(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        dump = _dump(db)
        loose = audiofiles.make_mp3(Path(dump.path) / "Audiobooks" / "zsingle_take.mp3", 1.0,
                                    title="Zsingle Title", artist="Zsingle Author", album="Zsingle Title")
        _scan(db, dump)
        aid = _row(db, loose).id
    admin = _admin()
    res = admin.post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
    assert res.status_code == 200, res.text
    folder = Path(res.json()["path"])
    assert folder.is_dir() and _files(folder) == {"zsingle_take.mp3"} and res.json()["is_folder"]
    with session_scope() as db:
        _scan(db, db.get(Library, lib.id))
        a = db.get(Audiobook, aid)
        assert a.path == str(folder) and a.is_folder and not a.missing and a.track_count == 1
    got = _reader().get(f"/api/audiobooks/{aid}/tracks/0")
    assert got.status_code == 200 and got.headers["content-type"] == "audio/mpeg"


def test_one_m4b_in_a_folder_takes_its_cover_and_accept_leaves_nothing_behind(libs):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        folder = Path(dump.path) / "Audiobooks" / "Zcover Author - Zcover Book"
        audiofiles.make_m4b(folder / "Zcover Book.m4b")
        (folder / "cover.jpg").write_bytes(bookfiles.cover_jpeg("Zcover"))
        (folder / "info.nfo").write_text("release notes")
        _scan(db, dump)
        a = _row(db, folder)
        assert a is not None and a.is_folder and a.cover_source == "folder" and a.track_count == 1
        assert len(json.loads(a.chapters_json)) == 3
        aid = a.id
    res = _admin().post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
    assert res.status_code == 200, res.text
    assert not folder.exists()
    assert _files(Path(res.json()["path"])) == {"Zcover Book.m4b", "cover.jpg", "info.nfo"}


# --- disc folders only when the name is just a marker and a number -----------------------------------------

def test_tom_folders_are_books_and_no_audio_file_is_left_out(tmp_path):
    root = tmp_path / "lib"
    for name in ("Tom 1 - Srebrne zyczenie", "Tom 2 - Kamienny most"):
        for i in (1, 2):
            audiofiles.make_mp3(root / "Zornowski" / "Wedrowiec" / name / f"{i:02d}.mp3", 0.2)
    for disc in ("Part 1", "Część 2", "CD3"):
        audiofiles.make_mp3(root / "Herbert" / "Dune" / disc / "01.mp3", 0.2)
    audiofiles.make_mp3(root / "Herbert" / "Dune" / "Part 1" / "Sub" / "01.mp3", 0.2)
    audiofiles.make_mp3(root / "Herbert" / "Dune" / "Part 1" / "Sub" / "02.mp3", 0.2)
    units = {u.path.relative_to(root).as_posix(): u for u in audiobooks.discover(root)}
    assert "Zornowski/Wedrowiec/Tom 1 - Srebrne zyczenie" in units
    assert "Zornowski/Wedrowiec/Tom 2 - Kamienny most" in units
    assert "Zornowski/Wedrowiec" not in units
    dune = units["Herbert/Dune"]
    assert dune.is_folder and len(dune.tracks) == 3  # "Part 1", "Część 2", "CD3": discs of Dune
    assert "Herbert/Dune/Part 1/Sub" in units
    _every_audio_file_in_a_unit(root)


# --- accept and trash check for a running copy and the scanned state -------------------------------------

def test_accept_refuses_a_folder_that_changed_since_the_scan_or_is_being_copied(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        folder = Path(dump.path) / "Audiobooks" / "Zcopy Author - Zcopy Book"
        for i in (1, 2):
            audiofiles.make_mp3(folder / f"{i:02d}.mp3", 0.5)
        old = time.time() - 3600
        for p in folder.iterdir():
            os.utime(p, (old, old))  # the copy tool kept the source's dates
        _scan(db, dump)
        aid = _row(db, folder).id
    audiofiles.make_mp3(folder / "03.mp3", 0.5)  # a third track arrives after the scan
    os.utime(folder / "03.mp3", (old, old))
    admin = _admin()
    res = admin.post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
    assert res.status_code == 409 and "changed" in res.json()["detail"]
    assert folder.is_dir() and len(list(folder.iterdir())) == 3
    with session_scope() as db:
        _scan(db, _dump(db))
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 3600)  # the files' ctime is fresh: still being copied
    res = admin.post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
    assert res.status_code == 409 and "copied" in res.json()["detail"]
    res = admin.post(f"/api/audiobooks/{aid}/trash", headers=H)
    assert res.status_code == 409  # trash waits for the copy as well (the files' dates say "just written")
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 0)
    assert admin.post(f"/api/dump/audiobooks/{aid}/accept", headers=H).status_code == 200


# --- the folder move fallback is undone cleanly and survives an interruption ------------------------------

def test_move_fallback_failure_leaves_no_claimed_folder(tmp_path, monkeypatch):
    from app.services import safe_move

    src = tmp_path / "src" / "Book"
    for i in range(1, 5):
        audiofiles.make_mp3(src / f"{i:02d}.mp3", 0.2)
    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    real = safe_move.move_file
    calls = []

    def flaky(a, b, **kw):
        calls.append(a)
        if len(calls) == 3:
            raise OSError(5, "I/O error")
        return real(a, b, **kw)

    monkeypatch.setattr(safe_move, "move_file", flaky)
    with pytest.raises(OSError):
        audiobooks.move_dir(src, tmp_path / "dst" / "Book")
    assert _files(src) == {"01.mp3", "02.mp3", "03.mp3", "04.mp3"}
    assert not (tmp_path / "dst" / "Book").exists()  # the next try gets the name again, not "Book (2)"
    monkeypatch.setattr(safe_move, "move_file", real)
    assert audiobooks.move_dir(src, tmp_path / "dst" / "Book") == tmp_path / "dst" / "Book"
    assert audiobooks.pending_moves() == []


def test_a_move_interrupted_midway_is_undone_at_the_next_start(libs, monkeypatch):  # noqa: F811
    from app.services import safe_move

    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        folder = Path(dump.path) / "Audiobooks" / "Zkill Author - Zkill Book"
        for i in range(1, 5):
            audiofiles.make_mp3(folder / f"{i:02d}.mp3", 0.3)
        _scan(db, dump)
        aid = _row(db, folder).id
    monkeypatch.setattr(safe_move, "_renameat2", lambda: None)
    monkeypatch.setattr(audiobooks, "_renameat2", lambda: None, raising=False)
    real = safe_move.move_file
    calls = []

    class Killed(BaseException):
        pass

    def dies(a, b, **kw):
        calls.append(a)
        if len(calls) == 3:
            raise Killed()
        return real(a, b, **kw)

    monkeypatch.setattr(safe_move, "move_file", dies)
    monkeypatch.setattr(audiobooks.Move, "undo", lambda self: None)  # killed: no rollback ran
    with session_scope() as db:
        with pytest.raises(Killed):
            audiobooks.accept(db, db.get(Audiobook, aid))
    monkeypatch.setattr(safe_move, "move_file", real)
    assert len(audiobooks.pending_moves()) == 1
    assert len(list(folder.iterdir())) == 2  # half of the book is elsewhere
    with session_scope() as db:
        assert audiobooks.recover_moves(db) == 1
        assert db.get(Audiobook, aid).path == str(folder)
    assert _files(folder) == {"01.mp3", "02.mp3", "03.mp3", "04.mp3"}
    assert not (libs / "Audiobooks" / "Zkill Author").exists()
    assert audiobooks.pending_moves() == []


def test_a_move_finished_on_disk_and_in_the_database_is_completed_at_the_next_start(tmp_path, monkeypatch):
    """The journal outlived the commit (killed right after it): the move is finished, never undone."""
    src = tmp_path / "a" / "Book"
    for i in (1, 2, 3):
        audiofiles.make_mp3(src / f"{i}.mp3", 0.2)
    move = audiobooks.move_folder(src, tmp_path / "b" / "Book", audiobook_id=None)
    target = move.target
    with session_scope() as db:
        assert audiobooks.recover_moves(db, done=lambda journal: True) == 1
    assert _files(target) == {"1.mp3", "2.mp3", "3.mp3"} and not src.exists()


# --- a library path that changed never leaves ghost rows -------------------------------------------------

def test_a_changed_library_path_keeps_one_row_with_its_progress(libs):  # noqa: F811
    import shutil

    with session_scope() as db:
        _audio_lib(db, libs)
        lib = Library(name="Zmoved Audio", path=str(libs / "Zmoved Old"), kind="audiobook", sort_order=90)
        db.add(lib)
        db.flush()
        folder = _folder_book(Path(lib.path), "Zmoved Author", "Zmoved Book", n=2)
        _scan(db, lib)
        aid, lib_id = _row(db, folder).id, lib.id
    reader = _reader()
    reader.post(f"/api/audiobooks/{aid}/progress", json={"track": 1, "position": 0.3}, headers=H)
    shutil.move(str(libs / "Zmoved Old"), str(libs / "Zmoved New"))
    with session_scope() as db:
        lib = db.get(Library, lib_id)
        lib.path = str(libs / "Zmoved New")
        db.commit()
        _scan(db, lib)
        rows = list(db.scalars(select(Audiobook).where(Audiobook.library_id == lib_id)))
        assert [(r.id, r.missing) for r in rows] == [(aid, False)]
        assert rows[0].path == str(libs / "Zmoved New" / "Zmoved Author" / "Zmoved Book")
    assert reader.get(f"/api/audiobooks/{aid}").json()["progress"]["track"] == 1
    with session_scope() as db:
        db.delete(db.get(Library, lib_id))
        db.commit()


# --- every audiobook folder of the Dump is made once and scanned ------------------------------------------

def test_dump_audiobook_hint_folder_names_are_one_folder_and_all_are_scanned(libs, tmp_path):  # noqa: F811
    from app.services.library import missing_dump_hints

    root = tmp_path / "dump"
    (root / "Audiobooki").mkdir(parents=True)
    (root / "book").mkdir()
    made = {p.name for p in missing_dump_hints(root)}
    # "Audiobooki" is the Audiobooks folder, "book" the Books folder ("Videos" is a hint folder too)
    assert made == {"Manga", "Artbooks", "Videos", "Magazines"}  # Magazines too
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        second = Path(dump.path) / "audiobooki" / "Zsecond Author - Zsecond Book"
        audiofiles.make_mp3(second / "01.mp3", 0.3)
        audiofiles.make_mp3(second / "02.mp3", 0.3)
        (Path(dump.path) / "Audiobooks").mkdir(parents=True, exist_ok=True)
        _scan(db, dump)
        row = _row(db, second)
        assert row is not None and not row.missing
        _scan(db, dump)  # scanning again never marks the other folder's books missing
        db.refresh(row)
        assert not row.missing
    import shutil

    shutil.rmtree(Path(dump.path) / "audiobooki")


# --- a 0-byte track never hides the audiobook --------------------------------------------------------------

def test_an_empty_old_track_is_skipped_with_a_visible_warning(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Zempty Author", "Zempty Book", n=2)
        (folder / "03 Track.mp3").write_bytes(b"")
        _scan(db, lib)
        a = _row(db, folder)
        assert a is not None and a.track_count == 2
        aid = a.id
    d = _reader().get(f"/api/audiobooks/{aid}").json()
    assert d["skipped_tracks"] == ["03 Track.mp3"]
    # a fresh empty file is a copy that just began: the audiobook waits for it as before
    monkeypatch.setattr(scanner, "COPY_QUIET_SECONDS", 3600)
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        fresh = _folder_book(Path(lib.path), "Zempty Author", "Zempty Fresh", n=1)
        old = time.time() - 7200
        os.utime(fresh / "01 Track.mp3", (old, old))
        (fresh / "02 Track.mp3").write_bytes(b"")
        _scan(db, lib)
        assert _row(db, fresh) is None


# --- progress and stream addresses follow the track, not its index -----------------------------------------

def test_progress_and_old_addresses_follow_the_track_when_a_rescan_shifts_the_order(libs):  # noqa: F811
    from fastapi.testclient import TestClient

    from tests.test_audiobooks import _app

    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = Path(lib.path) / "Zshift Author" / "Zshift Book"
        for n in (2, 3, 4):
            audiofiles.make_mp3(folder / f"{n:02d}.mp3", 0.3 * n, title=f"T{n}")
        _scan(db, lib)
        aid = _row(db, folder).id
    reader = _reader()
    reader.post(f"/api/audiobooks/{aid}/progress", json={"track": 1, "position": 0.2}, headers=H)
    before = reader.get(f"/api/audiobooks/{aid}").json()
    old_url = before["tracks"][1]["url"]
    m3u = reader.get(f"/api/audiobooks/{aid}/playlist.m3u?origin=http://x.test").text.splitlines()
    old_listen = next(line for line in m3u if line.startswith("http") and "/1/03.mp3" in line).removeprefix("http://x.test")
    t3 = (folder / "03.mp3").read_bytes()
    audiofiles.make_mp3(folder / "01.mp3", 0.3, title="T1")  # a track in front: every index moves by one
    with session_scope() as db:
        _scan(db, db.get(Library, db.get(Audiobook, aid).library_id))
    d = reader.get(f"/api/audiobooks/{aid}").json()
    assert d["tracks"][d["progress"]["track"]]["title"] == "T3" and d["progress"]["track"] == 2
    assert reader.get(old_url).content == t3  # the web player's old address: still the same track
    assert TestClient(_app()).get(old_listen).content == t3  # an external player's old playlist: the same track
    (folder / "03.mp3").unlink()
    with session_scope() as db:
        _scan(db, db.get(Library, db.get(Audiobook, aid).library_id))
    assert reader.get(old_url).status_code == 404  # gone: a clean error, never another track
    assert TestClient(_app()).get(old_listen).status_code == 404


# --- a stale trash item never takes over another audiobook ------------------------------------------------

def test_restoring_a_stale_trash_item_never_hijacks_a_reused_id(libs):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        lib = Library(name="Zgone Audio", path=str(libs / "Zgone Audio"), kind="audiobook", sort_order=91)
        db.add(lib)
        db.flush()
        folder = _folder_book(Path(lib.path), "Zgone Author", "Zgone Book", n=1)
        _scan(db, lib)
        aid, lib_id = _row(db, folder).id, lib.id
    admin = _admin()
    item_id = admin.post(f"/api/audiobooks/{aid}/trash", headers=H).json()["trash_id"]
    assert admin.delete(f"/api/admin/libraries/{lib_id}", headers=H).status_code == 200
    with session_scope() as db:
        assert db.get(Audiobook, aid) is None
        lib = _audio_lib(db, libs)
        other = _folder_book(Path(lib.path), "Zreuse Author", "Zreuse Book", n=1)
        db.add(Audiobook(id=aid, path=str(other), library_id=lib.id, title="Zreuse Book", is_folder=True))
        db.commit()
    res = admin.post(f"/api/trash/{item_id}/restore", headers=H)
    assert res.status_code >= 400
    with session_scope() as db:
        a = db.get(Audiobook, aid)
        assert a.path == str(other) and not a.trashed
    assert admin.delete(f"/api/trash/{item_id}", headers=H).status_code == 200
    with session_scope() as db:
        assert db.get(Audiobook, aid) is not None  # the new audiobook is not deleted with the old item
        db.delete(db.get(Audiobook, aid))
        db.commit()


# --- the narrator pattern never eats a real title ---------------------------------------------------------

def test_narrator_words_inside_a_title_stay_in_the_title():
    from app.services.audiobook_links import title_keys

    assert audiobooks.clean_name("Kobieta, ktora czyta w tramwaju") == "Kobieta, ktora czyta w tramwaju"
    assert audiobooks.clean_name("As Read by Dawn") == "As Read by Dawn"
    assert audiobooks.clean_name("The Lektor Affair part two") == "The Lektor Affair part two"
    assert audiobooks.narrator_in("Kobieta, ktora czyta w tramwaju") == ""
    assert title_keys("Lektor")[0] == "lektor" and audiobooks.clean_name("Lektor") == "Lektor"
    # the narrator forms that are meant
    assert audiobooks.clean_name("Pan Tadeusz (czyta Jan Kowalski)") == "Pan Tadeusz"
    assert audiobooks.narrator_in("Pan Tadeusz - czyta Jan Kowalski") == "Jan Kowalski"
    assert audiobooks.narrator_in("Dune [read by Scott Brick]") == "Scott Brick"
    assert audiobooks.narrator_in("Pan Tadeusz czyta Jan Lektor") == "Jan Lektor"


# --- volume numbers are part of the name match ----------------------------------------------------------

def test_volumes_of_one_series_never_suggest_each_other():
    from app.services.audiobook_links import title_keys

    assert title_keys("Wiedzmin - Tom 1")[1] != title_keys("Wiedzmin - Tom 2")[1]
    assert title_keys("Wiedźmin - Tom 1") == title_keys("Wiedzmin: tom 1")
    assert title_keys("Diuna: Mesjasz Diuny")[1] == "diuna"  # a subtitle without a number still matches the main title


def test_small_words_make_no_candidate():
    from app.services.audiobook_links import _score

    assert _score({"the", "sea", "wolf"}, {"the", "blue", "lamp"}, False) == 0
    assert _score({"w", "cieniu", "gory"}, {"w", "pustyni", "i"}, False) == 0
    assert _score({"the", "sea", "wolf"}, {"sea", "wolf"}, False) == 1
    assert _score({"the", "sea"}, {"the", "lamp"}, True) == 0.5  # the same author still counts
    assert _score({"do"}, {"do"}, False) == 1  # a title of small words only
    assert _score({"it", "security"}, {"it", "basics"}, False) > 0  # "IT" is a subject


# --- "Title ({Author}) [Year]", release-group tags, the folder's spelling ------------------------------

def test_folder_name_with_author_in_braces_and_year_in_brackets_beats_a_release_tag(libs):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        folder = Path(dump.path) / "Audiobooks" / "The Glass Harbour ({Zzyx Zorn}) [2023]"
        audiofiles.make_m4b(folder / "The Glass Harbour.m4b", title="The Glass Harbour", artist="[PZG]")
        _scan(db, dump)
        a = _row(db, folder)
        assert (a.title, a.author, a.year) == ("The Glass Harbour", "Zzyx Zorn", 2023)
    unit = audiobooks.Unit(Path("/r/Some Story (Anna Writer) [2019]"), True)
    assert audiobooks.path_hints(Path("/r"), unit)[:2] == ("Anna Writer", "Some Story")
    unit = audiobooks.Unit(Path("/r/Pan Tadeusz (wydanie drugie)"), True)
    assert audiobooks.path_hints(Path("/r"), unit)[:2] == ("", "Pan Tadeusz (wydanie drugie)")


def test_the_folders_spelling_wins_over_an_ascii_tag_and_surname_first_folders_keep_working(libs):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        folder = Path(dump.path) / "Audiobooks" / "Lasek Piotr - Moc kryształów"
        for i in (1, 2):
            audiofiles.make_mp3(folder / f"{i:03d}_Moc_krysztalow.mp3", 0.3, artist="Piotr Lasek",
                                album="Moc krysztalow", title=f"Moc krysztalow {i}")
        _scan(db, dump)
        a = _row(db, folder)
        assert (a.author, a.title) == ("Piotr Lasek", "Moc kryształów")


# --- what was accepted stays across rescans ---------------------------------------------------------------

def test_accepted_title_and_author_survive_a_library_rescan(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        dump = _dump(db)
        loose = audiofiles.make_m4b(Path(dump.path) / "Audiobooks" / "zrt_2019.m4b", title="Zreal Title",
                                    artist="Zreal Author")
        dune = Path(dump.path) / "Audiobooks" / "zreef_rip"
        audiofiles.make_mp3(dune / "01.mp3", 0.3)
        audiofiles.make_mp3(dune / "02.mp3", 0.3)
        _scan(db, dump)
        rt, dn, lib_id = _row(db, loose).id, _row(db, dune).id, lib.id
    admin = _admin()
    assert admin.patch(f"/api/audiobooks/{dn}", json={"title": "Zreef: Tides", "author": ""},
                       headers=H).status_code == 200
    for aid in (rt, dn):
        res = admin.post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
        assert res.status_code == 200, res.text
    with session_scope() as db:
        assert db.get(Audiobook, rt).path.endswith("Zreal Author/Zreal Title")
        assert db.get(Audiobook, dn).path.endswith("Unknown Author/Zreef_ Tides") \
            or db.get(Audiobook, dn).path.endswith("Unknown Author/Zreef - Tides")
        later = time.time() + 5
        for aid in (rt, dn):
            for f in Path(db.get(Audiobook, aid).path).iterdir():
                os.utime(f, (later, later))  # touched: the next scan reads them again
        _scan(db, db.get(Library, lib_id))
        a, d = db.get(Audiobook, rt), db.get(Audiobook, dn)
        assert (a.author, a.title) == ("Zreal Author", "Zreal Title")
        assert (d.author, d.title) == (None, "Zreef: Tides")
    unit = audiobooks.Unit(Path("/r/Unknown Author/Some Book"), True)
    assert audiobooks.path_hints(Path("/r"), unit)[:2] == ("", "Some Book")


# --- live saves carry the server's time; offline replays an age ------------------------------------------

def test_a_device_with_a_slow_clock_still_saves_and_offline_replays_use_an_age(libs):  # noqa: F811
    from datetime import timedelta

    from app.models import AudioProgress, utcnow

    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Zclock Author", "Zclock Book", n=3)
        _scan(db, lib)
        aid = _row(db, folder).id
    reader = _reader()
    assert reader.post(f"/api/audiobooks/{aid}/progress", json={"track": 0, "position": 0.4}, headers=H).json()["track"] == 0
    res = reader.post(f"/api/audiobooks/{aid}/progress", json={"track": 1, "position": 0.2}, headers=H).json()
    assert res["track"] == 1 and not res.get("kept")  # a live save is the newest by definition
    # a queued save listened 10 minutes ago is older than the one just made: kept out
    res = reader.post(f"/api/audiobooks/{aid}/progress", json={"track": 2, "position": 0.1, "age": 600}, headers=H).json()
    assert res["kept"] is True and res["track"] == 1
    with session_scope() as db:
        uid = db.scalar(select(AudioProgress.user_id).where(AudioProgress.audiobook_id == aid))
        p = db.get(AudioProgress, (uid, aid))
        p.updated_at = utcnow() - timedelta(hours=1)
        db.commit()
    res = reader.post(f"/api/audiobooks/{aid}/progress", json={"track": 2, "position": 0.1, "age": 60}, headers=H).json()
    assert res["track"] == 2 and not res.get("kept")  # listened a minute ago, the server's is an hour old


# --- tags never add playlist entries -----------------------------------------------------------------

def test_line_breaks_in_tags_never_reach_the_playlist(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = Path(lib.path) / "Zm3u Author" / "Zm3u Inject"
        audiofiles.make_mp3(folder / "01.mp3", 0.5, title="Part 1\r\nhttp://evil.example/x.mp3", artist="A\nB")
        audiofiles.make_mp3(folder / "02.mp3", 0.5)
        _scan(db, lib)
        a = _row(db, folder)
        assert "\n" not in a.tracks[0].title and "\r" not in a.tracks[0].title
        a.tracks[1].title = "Old row\nhttp://evil.example/y.mp3"  # a row read before this version
        a.author = "Zm3u\rAuthor"
        db.commit()
        aid = a.id
    body = _reader().get(f"/api/audiobooks/{aid}/playlist.m3u?origin=http://x.test",
                         headers={"host": "x.test"}).text  # origin counts only for the request's own host
    lines = body.split("\r\n")
    assert not any(line.startswith("http://evil") for line in lines)
    assert sum(1 for line in lines if line.startswith("http://x.test/api/listen/")) == 2
    assert all("\n" not in line and "\r" not in line for line in lines)


# --- the audiobook page is cheap for readers and shows only books that are there -------------------------

def test_reader_page_never_builds_the_book_index_and_trashed_links_are_hidden(libs, monkeypatch):  # noqa: F811
    from app.services import audiobook_links
    from tests.test_audiobooks import _book

    with session_scope() as db:
        book = _book(db, libs, "Zlinked Gone Book", "Ola Zgone")
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Ola Zgone", "Zlinked Gone Book", n=1)
        _scan(db, lib)
        aid, bid = _row(db, folder).id, book.id
    admin, reader = _admin(), _reader()
    assert admin.post("/api/audiobook-links", json={"book_id": bid, "audiobook_id": aid}, headers=H).status_code == 200
    built = []
    real = audiobook_links._build_index
    monkeypatch.setattr(audiobook_links, "_build_index", lambda db: built.append(1) or real(db))
    assert [b["id"] for b in reader.get(f"/api/audiobooks/{aid}").json()["books"]] == [bid]
    assert built == []  # readers get no suggestions: no name matching at all
    audiobook_links.forget_index()
    admin.get(f"/api/audiobooks/{aid}")
    admin.get(f"/api/audiobooks/{aid}")
    assert built == [1]  # admins: built once, then reused while the books are the same
    with session_scope() as db:
        from app.models import Comic

        db.get(Comic, bid).trashed = True
        db.commit()
    assert reader.get(f"/api/audiobooks/{aid}").json()["books"] == []
    assert admin.get(f"/api/audiobooks/{aid}").json()["books"] == []
    with session_scope() as db:
        from app.models import Comic

        db.get(Comic, bid).trashed = False
        db.commit()
    assert admin.post(f"/api/audiobooks/{aid}/trash", headers=H).status_code == 200
    assert reader.get(f"/api/comics/{bid}/audiobooks").json()["linked"] == []
    assert admin.get(f"/api/comics/{bid}/audiobooks").json()["linked"] == []
