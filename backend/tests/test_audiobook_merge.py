"""Merging Dump audiobooks into one: a folder whose numbered subfolders are each an audiobook
becomes one audiobook in place (a parts file, nothing moves), unrelated ones move into a new folder (never over
anything, moved back on a failure), a rescan and the accept keep it one, the library too, and a split gives the parts
back. Made-up names only."""

import json
import logging
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Audiobook, AudioProgress, User
from app.services import audiobook_merge, audiobooks
from tests.test_audiobooks import _admin, _audio_lib, _dump, _row, _scan
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402

AUTHOR = "Zed Quillwright"


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _saga(dump_root: Path, counts=(2, 1, 3, 1, 2, 2), names=None, series: str = "Zsaga") -> Path:
    """A typical shape: <series>/<volume>/1 .. 6, one story per part folder, tags naming the story. The
    database and the library folder live for the whole test session: every test takes its own ``series``."""
    parent = dump_root / "Audiobooks" / series / f"{series} - Tom I - First Wish"
    names = names or [str(i) for i in range(1, len(counts) + 1)]
    for i, (name, n) in enumerate(zip(names, counts), 1):
        for k in range(1, n + 1):
            audiofiles.make_mp3(parent / name / f"{k:02d}.mp3", 0.4, title=f"Track {k}",
                                album=f"Story {i} - First Wish", artist=AUTHOR)
    return parent


def _dump_rows(db) -> list[Audiobook]:
    dump = _dump(db)
    return list(db.scalars(select(Audiobook).where(Audiobook.library_id == dump.id, Audiobook.trashed.is_(False),
                                                   Audiobook.missing.is_(False)).order_by(Audiobook.path)))


def _listed(admin) -> dict[int, dict]:
    return {i["id"]: i for i in admin.get("/api/dump/audiobooks").json()["items"]}


# --- the typical case: a folder of numbered part folders, merged in place --------------------------------

def test_numbered_parts_merge_in_place_stay_one_through_rescan_accept_and_library_rescan(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        dump = _dump(db)
        parent = _saga(Path(dump.path))
        _scan(db, dump)
        parts = [_row(db, parent / str(i)) for i in range(1, 7)]
        assert all(parts) and len({p.id for p in parts}) == 6
        ids = [p.id for p in parts]
        lib_root = Path(lib.path)
    admin = _admin()
    listed = _listed(admin)
    # the hint: on every part, the folder and the parts in natural order
    assert all(listed[i]["suggest"] == {"parent": "Audiobooks/Zsaga/Zsaga - Tom I - First Wish", "ids": ids} for i in ids)
    preview = admin.post("/api/dump/audiobooks/merge-preview", json={"ids": list(reversed(ids))}, headers=H)
    assert preview.status_code == 200, preview.text
    pv = preview.json()
    assert pv["mode"] == "in_place" and pv["folder"] == "Audiobooks/Zsaga/Zsaga - Tom I - First Wish"
    assert [p["id"] for p in pv["parts"]] == ids  # natural order of the paths, whatever the ticking order
    assert pv["author"] == AUTHOR and pv["title"] == "Zsaga - Tom I - First Wish"
    assert [p["title"] for p in pv["parts"]] == [f"Story {i} - First Wish" for i in range(1, 7)]
    before = _files(parent)
    res = admin.post("/api/dump/audiobooks/merge", headers=H,
                     json={"ids": ids, "title": "First Wish", "author": AUTHOR})
    assert res.status_code == 200, res.text
    merged = res.json()
    assert merged["id"] == ids[0] and merged["path"] == str(parent) and merged["track_count"] == 11
    # nothing moved: only the parts file came
    assert _files(parent) == before | {audiobooks.PARTS_FILE}
    rels = [t for t in json.loads((parent / audiobooks.PARTS_FILE).read_text())["parts"]]
    assert [p["dir"] for p in rels] == [str(i) for i in range(1, 7)]
    with session_scope() as db:
        a = db.get(Audiobook, ids[0])
        assert [t.rel_path for t in a.tracks] == ["1/01.mp3", "1/02.mp3", "2/01.mp3", "3/01.mp3", "3/02.mp3",
                                                  "3/03.mp3", "4/01.mp3", "5/01.mp3", "5/02.mp3", "6/01.mp3",
                                                  "6/02.mp3"]
        chapters = json.loads(a.chapters_json)
        assert [c["title"] for c in chapters] == [f"Story {i} - First Wish" for i in range(1, 7)]
        assert [c["track"] for c in chapters] == [0, 2, 3, 6, 7, 9]
        assert (a.title, a.author) == ("First Wish", AUTHOR) and {"title", "author"} <= audiobooks.locked(a)
        assert all(db.get(Audiobook, i) is None for i in ids[1:])
        stamp = a.stamp
        # a rescan keeps it one audiobook (nothing read again: the stamp matches)
        _scan(db, _dump(db))
        rows = _dump_rows(db)
        assert [r.id for r in rows if str(r.path).startswith(str(parent))] == [ids[0]]
        assert db.get(Audiobook, ids[0]).stamp == stamp
    listed = _listed(admin)
    assert listed[ids[0]]["parts"][0] == {"dir": "1", "title": "Story 1 - First Wish"}
    assert listed[ids[0]]["suggest"] is None
    # the accept moves the folder whole (parts file included) into Author/Title
    res = admin.post(f"/api/dump/audiobooks/{ids[0]}/accept", headers=H)
    assert res.status_code == 200, res.text
    dest = lib_root / AUTHOR / "First Wish"
    assert res.json()["path"] == str(dest) and not parent.exists()
    assert (dest / audiobooks.PARTS_FILE).is_file() and (dest / "3" / "03.mp3").is_file()
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        _scan(db, lib)
        audiobooks.scan_library(db, lib, force=True)  # read again from the files: still one, parts in order
        db.commit()
        rows = [r for r in db.scalars(select(Audiobook).where(Audiobook.library_id == lib.id))
                if str(r.path).startswith(str(dest))]
        assert [r.id for r in rows] == [ids[0]]
        a = rows[0]
        assert a.track_count == 11 and [t.rel_path for t in a.tracks][:3] == ["1/01.mp3", "1/02.mp3", "2/01.mp3"]
        assert [c["title"] for c in json.loads(a.chapters_json)][0] == "Story 1 - First Wish"
        assert (a.title, a.author) == ("First Wish", AUTHOR)


def test_custom_order_and_part_titles_and_ten_after_nine(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        names = [str(i) for i in range(1, 11)]
        parent = _saga(Path(dump.path), counts=(1,) * 10, names=names, series="Zten")
        _scan(db, dump)
        ids = [_row(db, parent / n).id for n in names]
    admin = _admin()
    pv = admin.post("/api/dump/audiobooks/merge-preview", json={"ids": ids}, headers=H).json()
    assert [p["rel_path"].rsplit("/", 1)[1] for p in pv["parts"]] == names  # "10" after "9"
    order = [ids[1], ids[0]] + ids[2:]
    res = admin.post("/api/dump/audiobooks/merge", headers=H,
                     json={"ids": order, "title": "Ten Stories", "part_titles": {str(ids[1]): "The Prologue"}})
    assert res.status_code == 200, res.text
    assert res.json()["id"] == ids[1]  # the first part in the chosen order keeps its row
    with session_scope() as db:
        a = db.get(Audiobook, ids[1])
        assert [t.rel_path for t in a.tracks][:3] == ["2/01.mp3", "1/01.mp3", "3/01.mp3"]
        assert [c["title"] for c in json.loads(a.chapters_json)][:2] == ["The Prologue", "Story 1 - First Wish"]


def test_existing_library_folders_with_numbered_subfolders_are_not_regrouped(tmp_path):
    root = tmp_path / "lib"
    for name in ("1", "2"):
        audiofiles.make_mp3(root / "Zauthor" / "Zbook" / name / "01.mp3", 0.3)
    units = audiobooks.discover(root)
    assert sorted(u.path.name for u in units) == ["1", "2"]  # no parts file: two audiobooks as before
    # a parts file at a root is never read (the root is no audiobook)
    (root / audiobooks.PARTS_FILE).write_text(json.dumps({"parts": [{"dir": "Zauthor"}]}))
    assert sorted(u.path.name for u in audiobooks.discover(root)) == ["1", "2"]
    # a damaged parts file: the folder is read as before
    (root / "Zauthor" / "Zbook" / audiobooks.PARTS_FILE).write_text("{not json")
    assert sorted(u.path.name for u in audiobooks.discover(root)) == ["1", "2"]


# --- unrelated audiobooks: moved into a new folder ---------------------------------------------------------

def _scattered(dump_root: Path, box: str) -> dict[str, Path]:
    intake = dump_root / "Audiobooks" / box  # each test its own folder (the session shares the Dump)
    a = intake / "Zalpha Part One"
    b = intake / "Zother" / "Zbeta Part Two"
    keep = intake / "Zother" / "Zkeep Separate"
    loose = intake / "Zgamma Part Three.mp3"
    for folder, story in ((a, "One"), (b, "Two"), (keep, "Keep")):
        for k in (1, 2):
            audiofiles.make_mp3(folder / f"{k:02d}.mp3", 0.3, album=f"Zstory {story}", artist=AUTHOR)
    audiofiles.make_mp3(loose, 0.3, title="Zstory Three", artist=AUTHOR)
    (intake / "Zgamma Part Three.txt").write_text("notes of the loose file")  # stays: not a file the unit owns
    return {"a": a, "b": b, "keep": keep, "loose": loose, "intake": intake, "root": dump_root / "Audiobooks"}


def test_unrelated_parts_move_into_a_new_folder_never_over_anything(libs, caplog):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        p = _scattered(Path(dump.path), "Zbox Move")
        _scan(db, dump)
        ids = [_row(db, p[k]).id for k in ("a", "b", "loose")]
        keep_id = _row(db, p["keep"]).id
    taken = p["root"] / "Zmoved Whole"
    taken.mkdir()
    (taken / "note.txt").write_text("a user's")
    admin = _admin()
    pv = admin.post("/api/dump/audiobooks/merge-preview", json={"ids": ids}, headers=H).json()
    assert pv["mode"] == "moved" and pv["author"] == AUTHOR
    assert [x["name"] for x in pv["parts"]] == ["Zalpha Part One", "Zgamma Part Three", "Zbeta Part Two"]
    with caplog.at_level(logging.INFO, logger="app.audit"):
        res = admin.post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Zmoved Whole"})
    assert res.status_code == 200, res.text
    target = p["root"] / "Zmoved Whole (2)"  # the taken name stays as it was
    assert res.json()["path"] == str(target)
    assert (taken / "note.txt").read_text() == "a user's"
    assert _files(target) == {audiobooks.PARTS_FILE, "Zalpha Part One/01.mp3", "Zalpha Part One/02.mp3",
                              "Zbeta Part Two/01.mp3", "Zbeta Part Two/02.mp3",
                              "Zgamma Part Three/Zgamma Part Three.mp3"}
    assert not p["a"].exists() and not p["b"].exists() and not p["loose"].exists()
    assert _files(p["keep"]) == {"01.mp3", "02.mp3"}  # the other audiobook of that folder stays
    assert sum("FILE audiobook merge" in r.getMessage() for r in caplog.records) == 3
    with session_scope() as db:
        a = db.get(Audiobook, ids[0])
        assert [t.rel_path for t in a.tracks] == ["Zalpha Part One/01.mp3", "Zalpha Part One/02.mp3",
                                                  "Zbeta Part Two/01.mp3", "Zbeta Part Two/02.mp3",
                                                  "Zgamma Part Three/Zgamma Part Three.mp3"]
        _scan(db, _dump(db))
        rows = _dump_rows(db)
        mine = [r.id for r in rows if r.path.startswith((str(p["intake"]) + "/", str(target)))]
        assert sorted(mine) == sorted([ids[0], keep_id])  # a rescan keeps it one
    assert not list(audiobooks.pending_moves())


def test_parts_of_the_same_name_get_their_own_subfolders(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        intake = Path(dump.path) / "Audiobooks" / "Zsame Names"
        for top in ("Zfirst Box", "Zsecond Box"):
            audiofiles.make_mp3(intake / top / "1" / "01.mp3", 0.3)
            audiofiles.make_mp3(intake / top / "Zextra" / "01.mp3", 0.3)  # so "1" is not the whole folder
        _scan(db, dump)
        ids = [_row(db, intake / top / "1").id for top in ("Zfirst Box", "Zsecond Box")]
    res = _admin().post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Zboth Boxes"})
    assert res.status_code == 200, res.text
    assert _files(intake.parent / "Zboth Boxes") == {audiobooks.PARTS_FILE, "1/01.mp3", "1 (2)/01.mp3"}


def test_a_failed_merge_moves_everything_back(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        p = _scattered(Path(dump.path), "Zbox Fail")
        _scan(db, dump)
        ids = [_row(db, p[k]).id for k in ("a", "b", "loose")]
    before = _files(p["intake"])

    def broken(*_a, **_k):
        raise OSError("disk went away")

    monkeypatch.setattr(audiobook_merge, "_carry_links", broken)
    res = _admin().post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Zbroken Whole"})
    assert res.status_code == 400 and "disk went away" in res.text
    assert _files(p["intake"]) == before  # every part back where it was, no new folder
    assert not (p["root"] / "Zbroken Whole").exists()
    with session_scope() as db:
        assert all(db.get(Audiobook, i) is not None and db.get(Audiobook, i).path == str(p[k])
                   for i, k in zip(ids, ("a", "b", "loose")))
    assert not list(audiobooks.pending_moves())


def test_refusals(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        parent = _saga(Path(dump.path), counts=(1, 1), series="Zrefuse")
        _scan(db, dump)
        ids = [_row(db, parent / n).id for n in ("1", "2")]
    admin = _admin()
    one = admin.post("/api/dump/audiobooks/merge-preview", json={"ids": [ids[0], ids[0]]}, headers=H)
    assert one.status_code in (400, 422)
    assert admin.post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "  "}).status_code == 400
    assert admin.post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Zok"}).status_code == 200
    again = admin.post("/api/dump/audiobooks/merge-preview", json={"ids": [ids[0], ids[0] + 999]}, headers=H)
    assert again.status_code == 400


# --- listening positions ----------------------------------------------------------------------------------

def test_listening_positions_follow_their_track(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        parent = _saga(Path(dump.path), counts=(2, 2, 2), series="Zlisten")
        _scan(db, dump)
        ids = [_row(db, parent / n).id for n in ("1", "2", "3")]
    admin = _admin()
    # an older position in part 1, the newest in part 2 (second track, 0.2 s in)
    assert admin.post(f"/api/audiobooks/{ids[0]}/progress", headers=H,
                      json={"track": 0, "position": 0.1, "age": 300}).status_code == 200
    assert admin.post(f"/api/audiobooks/{ids[1]}/progress", headers=H,
                      json={"track": 1, "position": 0.2}).status_code == 200
    pv = admin.post("/api/dump/audiobooks/merge-preview", json={"ids": ids}, headers=H).json()
    assert pv["listeners"] == 1
    res = admin.post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Zthree"})
    assert res.status_code == 200, res.text
    with session_scope() as db:
        rows = list(db.scalars(select(AudioProgress).where(AudioProgress.audiobook_id.in_(ids))))
        assert [(r.audiobook_id, r.track, r.position, r.completed) for r in rows] == [(ids[0], 3, 0.2, False)]
    # split back: the position goes with its track to part 2
    res = admin.post(f"/api/dump/audiobooks/{ids[0]}/split", headers=H)
    assert res.status_code == 200, res.text
    new_ids = res.json()["ids"]
    with session_scope() as db:
        rows = list(db.scalars(select(AudioProgress).where(AudioProgress.audiobook_id.in_(new_ids))))
        assert [(r.audiobook_id, r.track, r.position) for r in rows] == [(new_ids[1], 1, 0.2)]


def test_a_part_listened_to_the_end_points_at_the_next_part(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        parent = _saga(Path(dump.path), counts=(1, 2), series="Zend")
        _scan(db, dump)
        ids = [_row(db, parent / n).id for n in ("1", "2")]
    admin = _admin()
    assert admin.post(f"/api/audiobooks/{ids[0]}/progress", headers=H,
                      json={"track": 0, "position": 0.4, "completed": True}).status_code == 200
    assert admin.post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Ztwo"}).status_code == 200
    with session_scope() as db:
        p = db.scalar(select(AudioProgress).where(AudioProgress.audiobook_id == ids[0]))
        assert (p.track, p.position, p.completed) == (1, 0.0, False)


# --- the hint ----------------------------------------------------------------------------------------------

def test_hint_for_numbered_part_folders_only(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        intake = Path(dump.path) / "Audiobooks" / "Zhints"
        for name in ("1 - Zopening", "2 - Zmiddle", "03"):
            audiofiles.make_mp3(intake / "Zseries Box" / name / "01.mp3", 0.3)
        for name in ("Zbook One", "Zbook Two"):  # an author folder with real books
            audiofiles.make_mp3(intake / "Zauthor Person" / name / "01.mp3", 0.3)
        for name in ("1", "2"):  # numbered, but the folder has audio of its own
            audiofiles.make_mp3(intake / "Zmixed" / name / "01.mp3", 0.3)
        audiofiles.make_mp3(intake / "Zmixed" / "intro.mp3", 0.3)
        audiofiles.make_mp3(intake / "Zmixed" / "outro.mp3", 0.3)
        for name in ("1984 Zstory", "2001 Zstory"):  # years, not part numbers
            audiofiles.make_mp3(intake / "Zyears" / name / "01.mp3", 0.3)
        _scan(db, dump)
        box = [_row(db, intake / "Zseries Box" / n).id for n in ("1 - Zopening", "2 - Zmiddle", "03")]
        others = [r.id for r in _dump_rows(db) if r.id not in box and r.path.startswith(str(intake) + "/")]
        assert len(others) == 7  # 2 books, 2 + 1 (the two loose files are one folder audiobook), 2 years
    listed = _listed(_admin())
    assert all(listed[i]["suggest"] == {"parent": "Audiobooks/Zhints/Zseries Box", "ids": box} for i in box)
    assert all(listed[i]["suggest"] is None for i in others)


def test_numbered_pattern():
    ok = ["1", "02", "1 - Name", "3. Name", "4) Name", "05_Name", "6 Name", "7."]
    bad = ["1984 Name", "Name 1", "Tom 1", "CD1", "Part 2", "2001"]
    assert all(audiobook_merge.NUMBERED.match(n) for n in ok)
    assert not any(audiobook_merge.NUMBERED.match(n) for n in bad)


# --- split back ------------------------------------------------------------------------------------------

def test_split_back_in_place_gives_the_parts_their_names_back(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        parent = _saga(Path(dump.path), counts=(1, 2, 1), series="Zsplit")
        _scan(db, dump)
        ids = [_row(db, parent / n).id for n in ("1", "2", "3")]
        db.get(Audiobook, ids[2]).narrator = "Zreader Voice"
        audiobooks.lock(db.get(Audiobook, ids[2]), ["narrator"])
        db.commit()
    admin = _admin()
    assert admin.post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Zwhole"}).status_code == 200
    res = admin.post(f"/api/dump/audiobooks/{ids[0]}/split", headers=H)
    assert res.status_code == 200, res.text
    new_ids = res.json()["ids"]
    assert new_ids[0] == ids[0] and len(new_ids) == 3
    assert not (parent / audiobooks.PARTS_FILE).exists()
    with session_scope() as db:
        rows = [db.get(Audiobook, i) for i in new_ids]
        assert [r.path for r in rows] == [str(parent / n) for n in ("1", "2", "3")]
        assert [r.title for r in rows] == [f"Story {i} - First Wish" for i in (1, 2, 3)]
        assert rows[2].narrator == "Zreader Voice" and "narrator" in audiobooks.locked(rows[2])
        assert "title" not in audiobooks.locked(rows[0])  # the merge's lock went with it
        assert [t.rel_path for t in rows[1].tracks] == ["01.mp3", "02.mp3"] and rows[0].parts_json is None
        _scan(db, _dump(db))
        mine = [r.id for r in _dump_rows(db) if r.path.startswith(str(parent))]
        assert sorted(mine) == sorted(new_ids)  # a rescan finds the same three
    assert _listed(admin)[new_ids[0]]["suggest"]["ids"] == new_ids  # the hint is back


def test_split_back_after_a_move_puts_every_part_where_it_was(libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        p = _scattered(Path(dump.path), "Zbox Split")
        _scan(db, dump)
        ids = [_row(db, p[k]).id for k in ("a", "b", "loose")]
    before = _files(p["intake"])
    admin = _admin()
    res = admin.post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Zsplit Whole"})
    assert res.status_code == 200, res.text
    merged = Path(res.json()["path"])
    assert merged == p["root"] / "Zsplit Whole"
    # the old place of one part is taken meanwhile: refused, nothing changes
    audiofiles.make_mp3(p["b"] / "new.mp3", 0.3)
    refused = admin.post(f"/api/dump/audiobooks/{ids[0]}/split", headers=H)
    assert refused.status_code == 400 and merged.is_dir() and (merged / audiobooks.PARTS_FILE).is_file()
    (p["b"] / "new.mp3").unlink()
    p["b"].rmdir()
    res = admin.post(f"/api/dump/audiobooks/{ids[0]}/split", headers=H)
    assert res.status_code == 200, res.text
    assert _files(p["intake"]) == before and not merged.exists()
    with session_scope() as db:
        rows = [db.get(Audiobook, i) for i in res.json()["ids"]]
        assert [r.path for r in rows] == [str(p[k]) for k in ("a", "b", "loose")]
        assert rows[2].is_folder is False and rows[2].track_count == 1
    assert not list(audiobooks.pending_moves())


class Died(BaseException):
    """The process is gone: nothing after this line runs."""


def _die(patch, when: str) -> None:
    """The app dies while the files are read, or right after the commit: no undo, no clean-up."""
    from app.services import atomic

    def die(*_args, **_kwargs):
        patch.setattr(audiobooks.Move, "undo", lambda self: None)
        patch.setattr(Path, "unlink", lambda self, missing_ok=False: None)
        patch.setattr(atomic, "write_bytes", lambda *a, **k: None)
        raise Died
    patch.setattr(*((audiobooks, "apply_read") if when == "before the commit" else (audiobooks.Move, "finish")), die)


@pytest.mark.parametrize("place", ["in place", "moved"])
@pytest.mark.parametrize("when", ["before the commit", "after the commit"])
@pytest.mark.parametrize("step", ["merge", "split"])
def test_an_app_that_dies_leaves_one_or_all_parts_never_both(libs, monkeypatch, step, when, place):  # noqa: F811
    series = f"Zdied {step} {when} {place}"
    with session_scope() as db:
        dump = _dump(db)
        parent = _saga(Path(dump.path), counts=(1, 2), series=series)
        parts = [parent / "1", parent / "2"]
        if place == "moved":
            parts[1] = Path(dump.path) / "Audiobooks" / f"{series} - Tom II"
            (parent / "2").rename(parts[1])
        _scan(db, dump)
        ids = [_row(db, p).id for p in parts]
        user = db.scalar(select(User).order_by(User.id))
        db.add(AudioProgress(user_id=user.id, audiobook_id=ids[1], track=1, position=0.2))
        db.commit()
        if step == "split":
            audiobook_merge.merge(db, ids, title=f"{series} whole")
        with monkeypatch.context() as patch, pytest.raises(Died):
            _die(patch, when)
            if step == "merge":
                audiobook_merge.merge(db, ids, title=f"{series} whole")
            else:
                audiobook_merge.split(db, db.get(Audiobook, ids[0]))
        db.rollback()
        db.expire_all()
        audiobooks.recover_moves(db)  # the next start
        _scan(db, dump)
        mine = [a for a in db.scalars(select(Audiobook)) if series in a.path]
        assert not any(a.missing for a in mine)
        at = {p.user_id: (p.audiobook_id, db.get(Audiobook, p.audiobook_id).tracks[p.track].rel_path, p.position)
              for p in db.scalars(select(AudioProgress).where(AudioProgress.audiobook_id.in_([a.id for a in mine])))}
        if (step == "merge") == (when == "after the commit"):
            assert [a.id for a in mine] == [ids[0]] and mine[0].parts_json
            assert at == {user.id: (ids[0], f"{parts[1].name}/02.mp3", 0.2)}
        else:
            assert {a.path for a in mine} == {str(p) for p in parts} and not any(a.parts_json for a in mine)
            second = next(a for a in mine if a.path == str(parts[1]))
            assert at == {user.id: (second.id, "02.mp3", 0.2)}
        assert not audiobooks.pending_moves()
        for a in mine:
            db.delete(a)
        db.commit()


def test_split_is_refused_outside_the_dump_and_for_a_plain_audiobook(libs):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        parent = _saga(Path(dump.path), counts=(1, 1), series="Zoutside")
        audiofiles.make_mp3(Path(dump.path) / "Audiobooks" / "Zplain" / "01.mp3", 0.3)
        _scan(db, dump)
        ids = [_row(db, parent / n).id for n in ("1", "2")]
        plain = _row(db, Path(dump.path) / "Audiobooks" / "Zplain").id
    admin = _admin()
    assert admin.post(f"/api/dump/audiobooks/{plain}/split", headers=H).status_code == 400
    assert admin.post("/api/dump/audiobooks/merge", headers=H, json={"ids": ids, "title": "Zpair"}).status_code == 200
    assert admin.post(f"/api/dump/audiobooks/{ids[0]}/accept", headers=H).status_code == 200
    assert admin.post(f"/api/dump/audiobooks/{ids[0]}/split", headers=H).status_code == 400


@pytest.mark.parametrize("bad", [[{"dir": "../x"}], [{"dir": "a/b"}], "nope", []])
def test_a_bad_parts_file_is_ignored(tmp_path, bad):
    folder = tmp_path / "lib" / "Zauthor" / "Zbook"
    for name in ("1", "2"):
        audiofiles.make_mp3(folder / name / "01.mp3", 0.3)
    (folder / audiobooks.PARTS_FILE).write_text(json.dumps({"parts": bad}))
    assert sorted(u.path.name for u in audiobooks.discover(tmp_path / "lib")) == ["1", "2"]
