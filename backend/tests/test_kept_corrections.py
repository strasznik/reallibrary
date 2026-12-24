"""Notes and variant covers an older version left on the next item of an id (services/kept_corrections.py): proposed,
never ticked, taken back by the undo; what is where it belongs is not proposed."""

import shutil
from datetime import timedelta

import pytest
from sqlalchemy import delete, update

from app.config import get_config
from app.db import session_scope
from app.models import Comic, OwnPlace, VariantCover, utcnow
from app.services import kept_corrections as kept
from app.services import own_files, variants
from app.services.corrections import KINDS
from tests.test_left_behind import _cover, _library, _read, _remove, _series_of, _text, _write
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin

LONG_AGO = utcnow() - timedelta(days=400)


@pytest.fixture(autouse=True)
def _nothing_kept_yet():
    with session_scope() as db:
        db.execute(delete(OwnPlace))
        db.execute(delete(VariantCover))
    shutil.rmtree(get_config().data_dir / "own", ignore_errors=True)


def _proposed(key):
    with session_scope() as db:
        found = list(KINDS[key].propose(db))
        assert not any(f.sure for f in found)
        assert all(KINDS[key].current(db, f) == f.old for f in found)
        return found


def _apply(key, fix):
    with session_scope() as db:
        fix_kept = KINDS[key].apply(db, fix)
        db.flush()
        assert KINDS[key].current(db, fix) == fix.new
    return type(fix)(**{**fix.__dict__, "kept": fix_kept})


def _undo(key, fix):
    with session_scope() as db:
        KINDS[key].undo(db, fix)
        db.flush()
        assert KINDS[key].current(db, fix) == fix.old


@pytest.mark.parametrize("mode", ["managed", "in_place"])
def test_notes_on_the_wrong_item_become_notes_without_an_entry(libs, mode):  # noqa: F811
    admin, name = _admin(), f"Ztest Wrong Notes {mode}"
    lib = _library(libs, name, mode)
    ids = _read(lib, "Anchor", "Beacon", "Cinder", "Dune")
    for title in ("Anchor", "Beacon", "Cinder", "Dune"):
        _write(admin, "comic", ids[title], f"about {title}")
    with session_scope() as db:  # as an older version left it: Anchor's row names Beacon and the other way round
        rows = {t: own_files._place(db, "comic", ids[t]) for t in ("Anchor", "Beacon", "Cinder")}
        rows["Anchor"].entity_id, rows["Beacon"].entity_id = -1, -2
        db.flush()
        rows["Anchor"].entity_id, rows["Beacon"].entity_id = ids["Beacon"], ids["Anchor"]
        for row in rows.values():  # Cinder's: old, and beside its own file
            row.updated_at = LONG_AGO
    assert _text(admin, "comic", ids["Beacon"]) == "about Anchor"
    fixes = {f.entity_id: f for f in _proposed("kept_notes")}
    assert set(fixes) == {ids["Anchor"], ids["Beacon"]} | ({ids["Cinder"]} if mode == "in_place" else set())
    done = [_apply("kept_notes", fixes[ids[t]]) for t in ("Anchor", "Beacon")]
    texts = {t: _text(admin, "comic", ids[t]) for t in ("Anchor", "Beacon", "Dune")}
    if mode == "managed":  # beside the file is the right one; the scan remembers it again
        assert texts == {t: f"about {t}" for t in texts}
        for fix in reversed(done):
            _undo("kept_notes", fix)
        assert _text(admin, "comic", ids["Beacon"]) == "about Anchor"
        for f in _proposed("kept_notes"):
            done.append(_apply("kept_notes", f))
        with session_scope() as db:
            assert own_files.take_back(db) == 2
        assert _proposed("kept_notes") == []
        with pytest.raises(ValueError, match="another entry"):
            _undo("kept_notes", done[0])
    else:  # the folder does not say whose it was
        assert texts == {"Anchor": "", "Beacon": "", "Dune": "about Dune"}
    _remove(admin, lib)


def test_covers_in_the_folder_of_another_series_go_to_it(libs):  # noqa: F811
    lib = _library(libs, "Ztest Wrong Covers")
    ids = _read(lib, "Anchor", "Beacon")
    anchor, beacon = _series_of(ids["Anchor"]), _series_of(ids["Beacon"])
    root = libs / "Ztest Wrong Covers"
    wrong = _cover(anchor, root / "Beacon" / "Variant covers", "b.png", ids["Anchor"])
    young = _cover(anchor, root / "Beacon" / "Variant covers", "young.png")
    right = _cover(anchor, root / "Anchor" / "Variant covers", "a.png")
    nowhere = _cover(anchor, root / "Else" / "Variant covers", "e.png")
    with session_scope() as db:
        db.execute(update(VariantCover).where(VariantCover.id.in_([wrong, right, nowhere])).values(added_at=LONG_AGO))
    [fix] = _proposed("kept_covers")
    assert (fix.entity_id, fix.reason.endswith("one: Beacon")) == (anchor, True)
    assert [p.rpartition("/")[2] for p in fix.old["variant_covers"]] == ["b.png"]
    done = _apply("kept_covers", fix)
    with session_scope() as db:
        assert [v.id for v in variants.of_series(db, beacon)] == [wrong]
        assert db.get(VariantCover, wrong).comic_id is None
        assert {v.id for v in variants.of_series(db, anchor)} == {young, right, nowhere}
    assert _proposed("kept_covers") == []
    _undo("kept_covers", done)
    with session_scope() as db:
        assert (db.get(VariantCover, wrong).series_id, db.get(VariantCover, wrong).comic_id) == (anchor, ids["Anchor"])
        db.get(VariantCover, wrong).path += ".moved"
        db.flush()
        with pytest.raises(ValueError, match="moved or deleted"):
            KINDS["kept_covers"].undo(db, done)
        db.rollback()
        db.execute(update(Comic).where(Comic.id == ids["Beacon"]).values(path="/zz/away/1.cbz"))
        with pytest.raises(ValueError, match="exactly one other"):
            KINDS["kept_covers"].apply(db, fix)
        db.rollback()
    assert kept.OLDER_COVERS.endswith(": ")
    _remove(_admin(), lib)
