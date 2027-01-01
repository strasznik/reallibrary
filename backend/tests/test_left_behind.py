"""The database gives a freed id again: what the app kept under the id of a deleted item must not appear on the next one
(services/left_behind.py): own notes, variant covers, reading plans, the folders of the data folder. Removing a library
and adding it again is the common case: its items get each other's ids."""

import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, update

from app.config import get_config
from app.db import session_scope
from app.models import (Audiobook, Comic, Library, OwnPlace, Podcast, ReadingPlan, Series, TrashItem, VariantCover,
                        VideoCourse)
from app.services import left_behind, own_files, scanner, trash, variants
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_trash_and_dump import make_cbz
from tests.test_videos import _admin

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


@pytest.fixture(autouse=True)
def _no_notes_of_earlier_tests():
    with session_scope() as db:
        db.execute(delete(OwnPlace))
    shutil.rmtree(get_config().data_dir / "own", ignore_errors=True)


def _library(libs, name, mode="managed", kind="comic") -> int:  # noqa: F811
    with session_scope() as db:
        lib = Library(name=name, path=str(libs / name), kind=kind, mode=mode)
        db.add(lib)
        db.flush()
        return lib.id


def _read(library_id, *names) -> dict[str, int]:
    """The files read in this order, so the ids are given in this order. {name: comic id}"""
    out = {}
    with session_scope() as db:
        lib = db.get(Library, library_id)
        for name in names:
            path = make_cbz(Path(lib.path) / name / f"{name} 001 (2020).cbz")
            out[name] = scanner.process_file(db, lib, path, path.stat()).id
            db.commit()
    return out


def _series_of(comic_id) -> int:
    with session_scope() as db:
        return db.get(Comic, comic_id).series_id


def _write(admin, kind, item_id, text):
    res = admin.put(f"/api/own/{kind}/{item_id}/note", json={"text": text, "base": ""}, headers=H)
    assert res.status_code == 200, res.text


def _text(admin, kind, item_id) -> str:
    return admin.get(f"/api/own/{kind}/{item_id}").json()["text"]


def _remove(admin, library_id):
    res = admin.delete(f"/api/admin/libraries/{library_id}", headers=H)
    assert res.status_code == 200, res.text


# --- notes ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["managed", "in_place"])
def test_a_library_removed_and_added_again_keeps_each_note_with_its_item(libs, mode):  # noqa: F811
    admin, name = _admin(), f"Ztest Again {mode}"
    lib = _library(libs, name, mode)
    first = _read(lib, "Yonder", "Zeppelin", "Anchor")
    for title, cid in first.items():
        _write(admin, "comic", cid, f"about {title}")
        _write(admin, "series", _series_of(cid), f"the series {title}")
    _remove(admin, lib)
    with session_scope() as db:
        rows = list(db.scalars(select(OwnPlace).where(OwnPlace.kind.startswith("orphan-"), OwnPlace.entity_id < 0)))
        assert len([r for r in rows if "Yonder" in (r.gone_json or "")]) == 2
    listed = admin.get("/api/own-notes").json()
    listed = listed if isinstance(listed, list) else listed["items"]
    assert "Yonder" in {r["name"] for r in listed if r["orphan"]}  # the page names them, not "series-12"

    lib = _library(libs, name, mode)
    again = _read(lib, "Anchor", "Yonder", "Zeppelin")
    assert set(again.values()) == set(first.values()) and again != first  # the same ids, other items
    if mode == "in_place":  # before the scan ends: nothing, never another item's
        assert {_text(admin, "comic", cid) for cid in again.values()} == {""}
    with session_scope() as db:
        assert own_files.take_back(db) == 6
        db.commit()
        assert own_files.noted_ids(db, "comic", again.values()) == set(again.values())
        assert own_files.follow_all(db) == 0  # each folder stays, also under the name of the old id
    for title, cid in again.items():
        assert _text(admin, "comic", cid) == f"about {title}"
        assert _text(admin, "series", _series_of(cid)) == f"the series {title}"
    _remove(admin, lib)
    shutil.rmtree(libs / name)


def test_the_next_item_of_an_id_gets_a_folder_of_its_own(libs):  # noqa: F811
    admin = _admin()
    lib = _library(libs, "Ztest Next Id", "in_place")
    ids = _read(lib, "Beta")
    _write(admin, "comic", ids["Beta"], "private words about Beta")
    with session_scope() as db:
        db.delete(db.get(Comic, ids["Beta"]))
        db.commit()
    after = _read(lib, "Gamma")
    assert after["Gamma"] == ids["Beta"]
    assert _text(admin, "comic", after["Gamma"]) == ""
    _write(admin, "comic", after["Gamma"], "about Gamma")
    own = get_config().data_dir / "own"
    note = own_files.own_names().note
    assert (own / f"comic-{ids['Beta']}" / note).read_text() == "private words about Beta"
    assert (own / f"comic-{ids['Beta']} (2)" / note).read_text() == "about Gamma"
    with session_scope() as db:
        assert own_files.follow_all(db) == 0 == own_files.take_back(db)
    assert _text(admin, "comic", after["Gamma"]) == "about Gamma"
    _remove(admin, lib)


def test_a_trashed_own_file_never_comes_back_to_the_next_item_of_the_id(libs):  # noqa: F811
    admin = _admin()
    lib = _library(libs, "Ztest Own Trash", "in_place")
    cid = _read(lib, "Delta")["Delta"]
    up = admin.put(f"/api/own/comic/{cid}/upload", params={"name": "a.pdf"}, content=b"%PDF a", headers=H)
    assert up.status_code == 200, up.text
    with session_scope() as db:
        obj = db.get(Comic, cid)
        root = own_files.current_root(db, "comic", obj)
        item_id = own_files.trash_file(db, "comic", obj, root, up.json()["path"]).id
        db.commit()
        db.delete(obj)
        db.commit()
    assert _read(lib, "Epsilon")["Epsilon"] == cid
    with session_scope() as db:
        assert own_files.restore_target(db, db.get(TrashItem, item_id)) == root / up.json()["path"]
        db.delete(db.get(TrashItem, item_id))
    _remove(admin, lib)


# --- variant covers ---------------------------------------------------------------------------------------------------

def _cover(series_id, folder, name, comic_id=None, trashed=False) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(PNG)
    with session_scope() as db:
        v = VariantCover(series_id=series_id, comic_id=comic_id, path=str(folder / name), file_name=name, trashed=trashed)
        db.add(v)
        db.flush()
        return v.id


def test_the_variant_covers_of_a_removed_library_are_forgotten_and_their_files_stay(libs):  # noqa: F811
    admin = _admin()
    other = _library(libs, "Ztest Covers Kept")
    lib = _library(libs, "Ztest Covers")
    kept_comic = _read(other, "Harbour")["Harbour"]
    ids = _read(lib, "Yonder", "Zeppelin")
    kept = _cover(_series_of(kept_comic), libs / "Ztest Covers Kept" / "Harbour" / "Variant covers", "h.png", kept_comic)
    folder = libs / "Ztest Covers" / "Yonder" / "Variant covers"
    gone = _cover(_series_of(ids["Yonder"]), folder, "yonder.png")
    in_trash = _cover(_series_of(ids["Zeppelin"]), libs / "Ztest Trash", "z.png", ids["Zeppelin"], trashed=True)
    with session_scope() as db:
        item = TrashItem(variant_id=in_trash, original_path=str(folder / "z.png"), file_name="z.png", reason="variant",
                         trash_path=str(libs / "Ztest Trash" / "z.png"))
        db.add(item)
        db.flush()
        item_id = item.id
    _remove(admin, lib)
    assert (folder / "yonder.png").is_file()
    lib = _library(libs, "Ztest Covers")
    again = _read(lib, "Anchor", "Beacon")
    with session_scope() as db:
        assert db.get(VariantCover, gone) is None
        assert [variants.of_series(db, db.get(Comic, c).series_id) for c in again.values()] == [[], []]
        assert db.get(VariantCover, kept).comic_id == kept_comic
        with pytest.raises(ValueError, match="series of this variant cover is gone"):
            variants.restore_variant(db, db.get(TrashItem, item_id))
        assert (libs / "Ztest Trash" / "z.png").is_file()
        trash._delete_each(db, [item_id], "delete", None)
        assert db.get(VariantCover, in_trash) is None
    _remove(admin, lib)
    _remove(admin, other)


def test_the_cover_of_a_deleted_issue_becomes_one_of_the_series(libs):  # noqa: F811
    lib = _library(libs, "Ztest Issue Cover")
    cid = _read(lib, "Lantern")["Lantern"]
    sid = _series_of(cid)
    vid = _cover(sid, libs / "Ztest Issue Cover" / "Lantern" / "Variant covers", "l.png", cid)
    with session_scope() as db:
        db.delete(db.get(Comic, cid))
        db.commit()
        db.expire_all()
        v = db.get(VariantCover, vid)
        assert (v.series_id, v.comic_id) == (sid, None)
    _remove(_admin(), lib)


# --- reading plans ----------------------------------------------------------------------------------------------------

def test_the_comics_of_a_removed_library_leave_the_corrections_of_an_order(libs):  # noqa: F811
    """Their ids are given to other comics later: none of those may be out of an order, or moved in it, for them."""
    stays, goes = _library(libs, "Ztest Order A"), _library(libs, "Ztest Order B")
    here, there = _read(stays, "Meadow", "Brook"), _read(goes, "Orchard", "Quarry")
    a, d, b, c = here["Meadow"], here["Brook"], there["Orchard"], there["Quarry"]
    moves = [{"id": a, "anchor": d, "side": "after"}, {"id": d, "anchor": b, "side": "before"},
             {"id": c, "anchor": a, "side": "before"}]
    with session_scope() as db:
        plan = ReadingPlan(universe="Ztest", title="Ztest", source="published", mode="published", plan_json="{}",
                           corrections_json=json.dumps({"out": [a, b], "in": [c], "moves": moves}))
        db.add(plan)
        db.flush()
        plan_id = plan.id
    _remove(_admin(), goes)
    with session_scope() as db:
        plan = db.get(ReadingPlan, plan_id)
        assert json.loads(plan.corrections_json) == {"out": [a], "in": [], "moves": moves[:1]}
        db.delete(plan)
    _remove(_admin(), stays)


def test_the_comics_of_a_removed_library_leave_the_reading_plans(libs):  # noqa: F811
    stays, goes = _library(libs, "Ztest Plan A"), _library(libs, "Ztest Plan B")
    here, there = _read(stays, "Meadow"), _read(goes, "Orchard", "Quarry")
    a, b, c = here["Meadow"], there["Orchard"], there["Quarry"]
    steps = [{"key": "1", "label": "Both", "comic_ids": [a, b]}, {"key": "2", "label": "Only there", "comic_ids": [c]},
             {"key": "3", "label": "To get", "comic_ids": []}]
    with session_scope() as db:
        plan = ReadingPlan(universe="Ztest", title="Ztest", source="ai:x", plan_json=json.dumps({"nodes": steps, "edges": []}),
                           item_ids_json=json.dumps([a, b, c]), seen_ids_json=json.dumps([a, c]))
        whole = ReadingPlan(universe="Ztest", title="Ztest 2", source="ai:x",
                            plan_json=json.dumps({"nodes": steps[:1]}).replace(f", {b}", ""))
        db.add_all([plan, whole])
        db.flush()
        plan_id, whole_id, before = plan.id, whole.id, whole.plan_json
    _remove(_admin(), goes)
    with session_scope() as db:
        plan = db.get(ReadingPlan, plan_id)
        assert [n["comic_ids"] for n in json.loads(plan.plan_json)["nodes"]] == [[a], [], []]
        assert (json.loads(plan.item_ids_json), json.loads(plan.seen_ids_json)) == ([a], [a])
        assert db.get(ReadingPlan, whole_id).plan_json == before
        db.delete(plan)
        db.delete(db.get(ReadingPlan, whole_id))
    _remove(_admin(), stays)


def test_each_plan_is_read_once_while_the_trash_is_emptied(libs, monkeypatch):  # noqa: F811
    """One comic at a time, each its own commit: the plans are read for the first one, and a plan again only after
    somebody wrote it. What a plan holds at the end is the same as with a look at every plan for every comic."""
    with session_scope() as db:
        trash.empty(db)  # what other tests left there
    library = _library(libs, "Ztest Plans read once")
    ids = _read(library, *(f"Lantern {n}" for n in "ABCDEF"))
    a, b, c, d, e, stays = ids.values()

    def steps(*comics):
        return json.dumps({"theme": "Ztest once", "nodes": [{"key": str(i), "label": "L", "comic_ids": [i, stays]} for i in comics]})

    with session_scope() as db:
        plans = [ReadingPlan(universe="Ztest", title=f"Ztest once {i}", source="ai:x", plan_json=steps(*comics))
                 for i, comics in enumerate(((), (), (b,), ()))]
        db.add_all(plans)
        db.flush()
        plan_ids = [p.id for p in plans]
        for comic_id in (a, b, c, d, e):
            trash.move_to_trash(db, db.get(Comic, comic_id), commit=True)
    reads = []
    real = json.loads
    monkeypatch.setattr(left_behind.json, "loads", lambda text, **kw: ("Ztest once" in str(text) and reads.append(text))
                        or real(text, **kw))
    deleted = trash.delete_item

    def delete(db, item, *args):
        if item.comic_id == d:  # meanwhile somebody puts the next ones into a plan
            with session_scope() as other:
                other.get(ReadingPlan, plan_ids[3]).plan_json = steps(d, e)
        return deleted(db, item, *args)

    monkeypatch.setattr(trash, "delete_item", delete)
    with session_scope() as db:
        assert trash.empty(db)[0] == 5
    monkeypatch.setattr(left_behind.json, "loads", real)
    with session_scope() as db:
        left = [[n["comic_ids"] for n in json.loads(db.get(ReadingPlan, i).plan_json)["nodes"]] for i in plan_ids]
        assert left == [[], [], [[stays]], [[stays], [stays]]]
        # the 4 plans once (not for each of the 5 comics); again only one that a comic leaves (b) and after that was
        # written, and the one written meanwhile, before and after d left it
        assert len(reads) == 4 + 2 + 2
        for plan_id in plan_ids:
            db.delete(db.get(ReadingPlan, plan_id))
    _remove(_admin(), library)


# --- folders of the data folder ---------------------------------------------------------------------------------------

def _units(library_id, path) -> dict:
    rows = {"audiobook": Audiobook(library_id=library_id, path=f"{path}/a", title="A"),
            "video": VideoCourse(library_id=library_id, path=f"{path}/v", title="V"),
            "podcast": Podcast(library_id=library_id, path=f"{path}/p", title="P")}
    with session_scope() as db:
        db.add_all(rows.values())
        db.flush()
        return {kind: row.id for kind, row in rows.items()}


def _kept(kind, item_id, text="x"):
    folder = get_config().data_dir / "extras" / f"{kind}-{item_id}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "file.txt").write_text(text)
    return folder


def test_the_folders_kept_for_a_removed_librarys_items_are_put_away(libs):  # noqa: F811
    lib, other = _library(libs, "Ztest Units", "in_place"), _library(libs, "Ztest Units Kept", "in_place")
    stay = {kind: _kept(kind, i) for kind, i in _units(other, "/zz/kept").items()}
    going = {kind: _kept(kind, i, kind) for kind, i in _units(lib, "/zz/gone").items()}
    removed = get_config().data_dir / "extras" / "removed"
    shutil.rmtree(removed, ignore_errors=True)
    with session_scope() as db:
        db.delete(db.get(Library, lib))
        db.flush()
        db.rollback()  # it was not deleted: nothing moves, not with the next commit either
        db.commit()
    assert all(f.is_dir() for f in going.values())
    _remove(_admin(), lib)
    assert all(f.is_dir() for f in stay.values()) and not any(f.exists() for f in going.values())
    assert {f.name: (removed / f.name / "file.txt").read_text() for f in going.values()} \
        == {f.name: kind for kind, f in going.items()}
    # one item deleted, its folder's name taken by an earlier one
    kind, folder = "audiobook", stay["audiobook"]
    (removed / folder.name).mkdir()
    with session_scope() as db:
        db.delete(db.get(Audiobook, int(folder.name.partition("-")[2])))
        db.commit()
    assert not folder.exists() and (removed / f"{folder.name} (2)" / "file.txt").is_file(), kind
    _remove(_admin(), other)
    shutil.rmtree(removed)


# --- what an older version left -----------------------------------------------------------------------------------------

def test_what_is_kept_for_items_that_are_gone_already_is_let_go_at_the_start(libs):  # noqa: F811
    lib = _library(libs, "Ztest Strays", "in_place")
    cid = _read(lib, "Willow")["Willow"]
    sid = _series_of(cid)
    own = get_config().data_dir / "own"
    with session_scope() as db:
        far = (db.scalar(select(func.max(Comic.id))) or 0) + 1000
        db.add_all([OwnPlace(kind="comic", entity_id=far, path="/zz/a"), OwnPlace(kind="comic", entity_id=cid, path="/zz/b"),
                    VariantCover(series_id=far, path="/zz/c.png", file_name="c.png"),
                    VariantCover(series_id=sid, comic_id=far, path="/zz/d.png", file_name="d.png"),
                    ReadingPlan(universe="Zstray", title="Z", source="ai:x",
                                plan_json=json.dumps({"nodes": [{"key": "1", "comic_ids": [cid, far]}]}))])
    unknown, empty = own / f"comic-{far + 1}", own / f"comic-{far + 2}"  # written after the backup that was restored
    unknown.mkdir(parents=True)
    (unknown / "Note.md").write_text("later words")
    empty.mkdir()
    gone, here = _kept("video", far), _kept("series", sid)
    for _ in range(2):  # again: nothing changes
        with session_scope() as db:
            left_behind.settle_up(db)
        with session_scope() as db:
            places = {r.path: r.kind for r in db.scalars(select(OwnPlace).where(
                OwnPlace.path.in_(["/zz/a", "/zz/b", str(unknown), str(empty)])))}
            assert places == {"/zz/a": "orphan-comic", "/zz/b": "comic", str(unknown): "orphan-comic"}
            covers = {v.path: (v.series_id, v.comic_id) for v in db.scalars(select(VariantCover).where(
                VariantCover.path.startswith("/zz/")))}
            assert covers == {"/zz/d.png": (sid, None)}
            plan = db.scalar(select(ReadingPlan).where(ReadingPlan.universe == "Zstray"))
            assert json.loads(plan.plan_json)["nodes"][0]["comic_ids"] == [cid]
            assert not gone.exists() and here.is_dir()
    with session_scope() as db:
        db.execute(update(VariantCover).where(VariantCover.path == "/zz/d.png").values(series_id=sid))
        for row in [*db.scalars(select(OwnPlace).where(OwnPlace.path.in_(["/zz/a", str(unknown)]))),
                    db.scalar(select(ReadingPlan).where(ReadingPlan.universe == "Zstray"))]:
            db.delete(row)
    shutil.rmtree(unknown)
    empty.rmdir()
    _remove(_admin(), lib)
    with session_scope() as db:
        assert db.scalar(select(Series.id).where(Series.id == sid)) is None
