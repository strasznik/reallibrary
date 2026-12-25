"""Merging publishers: names, series, files into the kept publisher's folder, Dump proposals, later names."""

from pathlib import Path

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Publisher, Series
from app.services.library import assign_series, lock, save_sidecar
from app.services.organizer import propose
from app.services.publishers import canonical, merge
from app.services.sidecar import sidecar_path
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


class Ctx:
    def update(self, **kw):
        pass


def _comic(db, path, publisher):
    c = import_file(db, make_cbz(path))
    c.publisher_name = publisher
    assign_series(db, c, c.library)
    db.flush()
    save_sidecar(db, c)
    return c


def test_merge_moves_files_renames_and_remembers(libs):  # noqa: F811
    comics_root = libs / "Comics"
    with session_scope() as db:
        kept = _comic(db, comics_root / "Mergevel" / "Merge Saga" / "Merge Saga 001.cbz", "Mergevel")
        other = _comic(db, comics_root / "Mergevel Comics" / "Other Saga" / "Other Saga 001.cbz", "Mergevel Comics")
        uk = _comic(db, comics_root / "Mergevel UK-Panini UK" / "UK Saga" / "UK Saga 001.cbz", "Mergevel UK/Panini UK")
        waiting = import_file(db, make_cbz(libs / "Dump" / "Waiting Saga 001.cbz"))
        waiting.publisher_name = "Mergevel Comics"
        item = propose(db, waiting)
        db.commit()
        ids = (kept.id, other.id, uk.id)
        item_id = item.id
        old_other = Path(other.path)
    msg = jobs.HANDLERS["merge_publishers"](Ctx(), {"target": "Mergevel", "sources": ["Mergevel Comics",
                                                                                     "Mergevel UK/Panini UK"]})
    assert "3 comics" in msg and "2 files moved" in msg  # the Dump comic is renamed too, not moved
    with session_scope() as db:
        other, uk = db.get(Comic, ids[1]), db.get(Comic, ids[2])
        assert other.publisher_name == uk.publisher_name == "Mergevel"
        assert Path(other.path) == comics_root / "Mergevel" / "Other Saga" / "Other Saga 001.cbz"
        assert Path(other.path).exists() and not old_other.exists()
        assert sidecar_path(Path(other.path)).exists()  # the sidecar went with the file
        assert not (comics_root / "Mergevel Comics").exists()  # the empty folder went
        pubs = {p.name for p in db.scalars(select(Publisher)) if "mergevel" in p.name.lower()}
        assert pubs == {"Mergevel"}
        assert db.get(Series, other.series_id).publisher.name == "Mergevel"
        from app.models import OrganizeItem

        assert db.get(OrganizeItem, item_id).publisher == "Mergevel"  # the Dump proposal follows
        assert canonical(db, "MERGEVEL comics") == "Mergevel"
        later = _comic(db, comics_root / "Mergevel" / "Later Saga" / "Later Saga 001.cbz", "Mergevel Comics")
        assert later.publisher_name == "Mergevel"  # a name ComicVine or ComicInfo gives later is merged too


def test_an_edit_made_while_the_merge_runs_stays(libs):  # noqa: F811
    root = libs / "Comics" / "Midwayer"
    with session_scope() as db:
        comics = [_comic(db, root / "Mid Saga" / f"Mid Saga 00{n}.cbz", "Midwayer") for n in range(1, 7)]
        lock(comics[5], "publisher_name")  # the user's own word from before is what the merge is for
        ids = [c.id for c in comics]

    def meanwhile(i, total, name):
        assert total == 6
        if i == 1:
            with session_scope() as other:
                edited, kept, gone = (other.get(Comic, x) for x in ids[2:5])
                edited.publisher_name = "Example Own Press"
                lock(edited, "publisher_name")
                lock(kept, "publisher_name")  # "Midwayer" it is, says the user now
                other.delete(gone)

    with session_scope() as db:
        assert merge(db, "Endwayer", ["Midwayer"], progress=meanwhile)["comics"] == 3
    with session_scope() as db:
        rows = [db.get(Comic, x) for x in ids]
        assert [c and (c.publisher_name, Path(c.path).parent.parent.name) for c in rows] == [
            ("Endwayer", "Endwayer"), ("Endwayer", "Endwayer"), ("Example Own Press", "Midwayer"),
            ("Midwayer", "Midwayer"), None, ("Endwayer", "Endwayer")]


def test_a_comic_that_is_away_gets_the_name_only(libs):  # noqa: F811
    with session_scope() as db:
        c = _comic(db, libs / "Comics" / "Awaying" / "Away Saga" / "Away Saga 001.cbz", "Awaying")
        c.missing = True
        cid, path = c.id, Path(c.path)
        side = sidecar_path(path).read_bytes()
    with session_scope() as db:
        assert merge(db, "Homing", ["Awaying"]) == {"comics": 1, "moved": 0, "failed": 0, "publishers_removed": 1}
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert (c.publisher_name, Path(c.path)) == ("Homing", path) and path.exists()
        assert sidecar_path(path).read_bytes() == side


def test_a_second_merge_carries_older_aliases(libs):  # noqa: F811
    with session_scope() as db:
        _comic(db, libs / "Comics" / "Horsey" / "Horse Saga" / "Horse Saga 001.cbz", "Horsey")
        db.commit()
        merge(db, "Horsey Comics", ["Horsey"])
        merge(db, "Dark Horsey", ["Horsey Comics"])
        assert canonical(db, "Horsey") == "Dark Horsey"
        assert canonical(db, "Horsey Comics") == "Dark Horsey"


def test_suggestions_list_existing_values_most_used_first(libs):  # noqa: F811
    from app.api.library import suggest_values
    from app.models import User

    with session_scope() as db:
        for n in (1, 2):
            _comic(db, libs / "Comics" / "Suggesty" / "Busy Saga" / f"Busy Saga 00{n}.cbz", "Suggesty Big")
        _comic(db, libs / "Comics" / "Suggesty Small" / "Quiet Saga" / "Quiet Saga 001.cbz", "Suggesty Small")
        db.commit()
        user = db.scalar(select(User))
        pubs = suggest_values("publisher", None, db, user)
        assert pubs.index("Suggesty Big") < pubs.index("Suggesty Small")
        lib = db.scalar(select(Comic.library_id).where(Comic.file_name == "Busy Saga 001.cbz"))
        runs = suggest_values("series", lib, db, user)  # one row per series (the run picker)
        busy = next(r for r in runs if r["name"] == "Busy Saga")
        assert busy["count"] == busy["issues"] == 2 and busy["editions"] == 0 and busy["id"]
        assert "Marvel Universe" in suggest_values("universe", None, db, user)


# --- another spelling of the same name ("MARVEL" into "Marvel") --------------------------------------

def test_spelling_merge_moves_files_and_keeps_a_third_spelling(libs):  # noqa: F811
    from app.models import OrganizeItem
    from app.services.publishers import ALIASES, SPELLINGS
    from app.settings_store import get_setting

    root = libs / "Comics"
    with session_scope() as db:
        kept = _comic(db, root / "Spellvel" / "Kept Saga" / "Kept Saga 001.cbz", "Spellvel")
        loud = _comic(db, root / "SPELLVEL" / "Loud Saga" / "Loud Saga 001.cbz", "SPELLVEL")
        quiet = _comic(db, root / "spellvel" / "Quiet Saga" / "Quiet Saga 001.cbz", "spellvel")
        waiting = import_file(db, make_cbz(libs / "Dump" / "Spell Wait 001.cbz"))
        waiting.publisher_name = "SPELLVEL"
        item_id = propose(db, waiting).id
        db.commit()
        ids, old_loud = (kept.id, loud.id, quiet.id), Path(loud.path)
        pub_rows = {p.name for p in db.scalars(select(Publisher)) if p.name.lower() == "spellvel"}
    assert pub_rows == {"Spellvel"}  # one Publisher row per key (get_or_create_publisher folds the spelling)
    msg = jobs.HANDLERS["merge_publishers"](Ctx(), {"target": "Spellvel", "sources": ["SPELLVEL"]})
    assert "2 comics" in msg and "1 files moved" in msg  # the library comic moves, the Dump one is renamed
    with session_scope() as db:
        kept, loud, quiet = (db.get(Comic, i) for i in ids)
        assert loud.publisher_name == "Spellvel"
        assert Path(loud.path) == root / "Spellvel" / "Loud Saga" / "Loud Saga 001.cbz" and Path(loud.path).exists()
        assert not old_loud.exists() and not (root / "SPELLVEL").exists()
        assert sidecar_path(Path(loud.path)).exists()
        assert db.get(Series, loud.series_id).publisher.name == "Spellvel"
        assert quiet.publisher_name == "spellvel" and Path(quiet.path).parent.parent.name == "spellvel"  # not ticked
        assert db.get(OrganizeItem, item_id).publisher == "Spellvel"
        assert {p.name for p in db.scalars(select(Publisher)) if p.name.lower() == "spellvel"} == {"Spellvel"}
        assert "spellvel" not in (get_setting(db, ALIASES) or {})  # never the key to itself
        assert get_setting(db, SPELLINGS) == {"SPELLVEL": "Spellvel"}
        assert canonical(db, "SPELLVEL") == "Spellvel"
        assert canonical(db, "spellvel") == "spellvel"  # the third spelling was not merged
        # a later scan or ComicVine answer "SPELLVEL" (assign_series runs canonical) keeps the kept spelling
        later = _comic(db, root / "Spellvel" / "Later Saga" / "Later Saga 001.cbz", "SPELLVEL")
        assert later.publisher_name == "Spellvel"


def test_mixed_merge_of_a_spelling_and_another_name(libs):  # noqa: F811
    root = libs / "Comics"
    with session_scope() as db:
        _comic(db, root / "BOOMY! Studios" / "Big Saga" / "Big Saga 001.cbz", "BOOMY! Studios")
        moving = _comic(db, root / "Boomy! Studios" / "Small Saga" / "Small Saga 001.cbz", "Boomy! Studios")
        already = _comic(db, root / "BOOMY! Studios" / "There Saga" / "There Saga 001.cbz", "Boomy! Studios")
        ent = _comic(db, root / "Boomy Entertainment" / "Ent Saga" / "Ent Saga 001.cbz", "Boomy Entertainment")
        db.commit()
        ids, already_path = (moving.id, already.id, ent.id), Path(already.path)
    msg = jobs.HANDLERS["merge_publishers"](Ctx(), {"target": "BOOMY! Studios",
                                                    "sources": ["Boomy! Studios", "Boomy Entertainment"]})
    assert "3 comics" in msg and "2 files moved" in msg
    with session_scope() as db:
        moving, already, ent = (db.get(Comic, i) for i in ids)
        assert moving.publisher_name == already.publisher_name == ent.publisher_name == "BOOMY! Studios"
        assert Path(moving.path) == root / "BOOMY! Studios" / "Small Saga" / "Small Saga 001.cbz"
        assert Path(ent.path) == root / "BOOMY! Studios" / "Ent Saga" / "Ent Saga 001.cbz"
        assert Path(already.path) == already_path and already_path.exists()  # was in the kept folder already
        assert not (root / "Boomy! Studios").exists() and not (root / "Boomy Entertainment").exists()
        assert canonical(db, "Boomy! Studios") == canonical(db, "Boomy Entertainment") == "BOOMY! Studios"
        assert {p.name for p in db.scalars(select(Publisher)) if "boomy" in p.name.lower()} == {"BOOMY! Studios"}


def test_spelling_merge_on_a_case_insensitive_disk_leaves_the_file(libs):  # noqa: F811
    """"CASEVEL" and "Casevel" are one folder (a symlink stands in for a case-insensitive disk on Linux): no move,
    no " (1)" copy, the file stays where it is and the publisher is renamed."""
    root = libs / "Comics"
    with session_scope() as db:
        loud = _comic(db, root / "CASEVEL" / "Case Saga" / "Case Saga 001.cbz", "CASEVEL")
        db.commit()
        cid, path = loud.id, Path(loud.path)
    (root / "Casevel").symlink_to(root / "CASEVEL", target_is_directory=True)
    try:
        msg = jobs.HANDLERS["merge_publishers"](Ctx(), {"target": "Casevel", "sources": ["CASEVEL"]})
        assert "1 comics" in msg and "0 files moved" in msg
        with session_scope() as db:
            loud = db.get(Comic, cid)
            assert loud.publisher_name == "Casevel" and Path(loud.path) == path and path.exists()
            assert sorted(p.name for p in path.parent.iterdir() if p.suffix == ".cbz") == ["Case Saga 001.cbz"]
    finally:
        (root / "Casevel").unlink()


def test_spelling_merge_renames_the_only_row_and_can_be_turned_around(libs):  # noqa: F811
    from app.services.publishers import SPELLINGS
    from app.settings_store import get_setting

    with session_scope() as db:
        _comic(db, libs / "Comics" / "TURNVEL" / "Turn Saga" / "Turn Saga 001.cbz", "TURNVEL")
        db.commit()
        merge(db, "Turnvel", ["TURNVEL", "Turnvel"])  # the target ticked as a source too is no source
        assert {p.name for p in db.scalars(select(Publisher)) if p.name.lower() == "turnvel"} == {"Turnvel"}
        assert canonical(db, "TURNVEL") == "Turnvel"
        merge(db, "TURNVEL", ["Turnvel"])  # a change of mind: the old target is now the spelling
        spellings = get_setting(db, SPELLINGS)
        assert spellings.get("Turnvel") == "TURNVEL" and "TURNVEL" not in spellings
        assert canonical(db, "Turnvel") == canonical(db, "TURNVEL") == "TURNVEL"
        merge(db, "Turnvel Comics", ["TURNVEL"])  # another key later: the spellings follow it
        assert canonical(db, "Turnvel") == canonical(db, "TURNVEL") == "Turnvel Comics"


def test_merge_endpoint_accepts_another_spelling(libs, monkeypatch):  # noqa: F811
    import pytest
    from fastapi import HTTPException

    from app.api.admin import PublisherMergeIn, merge_publishers

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda job, params, **kw: queued.append((job, params)) or 1)
    with session_scope() as db:
        merge_publishers(PublisherMergeIn(target="Marvelish", sources=["MARVELISH", "Marvelish"]), db, None)
        assert queued == [("merge_publishers", {"target": "Marvelish", "sources": ["MARVELISH"]})]
        with pytest.raises(HTTPException):
            merge_publishers(PublisherMergeIn(target="Marvelish", sources=["Marvelish "]), db, None)
        with pytest.raises(ValueError):
            merge(db, "Marvelish", ["Marvelish"])
