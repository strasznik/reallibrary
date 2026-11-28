"""0.67: a series name is never suggested with "Omnibus" in it. The format says omnibus; a
comic's or manga's series name never carries it: the file name, ComicInfo, sidecars, the Dump's proposals and the AI
answers lose it, the prompts say so, and Tidy series names proposes "X Omnibus" -> "X" (one click each, Undo).
Words that only contain the letters ("Venomnibus", "Marvel Zomnibus") are titles and stay."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import LOCK_OWNER, AiFrameSuggestion, Comic, Job, OrganizeItem, Series, SeriesRename
from app.services import ai, ai_frames, organizer, run_check, scanner, series_names
from app.services.filename_parser import clean_cv_series, series_key, split_omnibus, strip_omnibus
from app.services.library import assign_series, cleanup_empty_series, lock
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


def _cbz(path: Path, series: str | None = None, fmt: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(3):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (i * 40, 20, 20)).save(buf, "JPEG", comment=str(path).encode())
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        if series:
            extra = f"<Format>{fmt}</Format>" if fmt else ""
            zf.writestr("ComicInfo.xml", f"<ComicInfo><Series>{series}</Series>{extra}</ComicInfo>")
    return path


# --- the name ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, expected", [
    ("S.T.O.R.M. By Hartley & Weller Omnibus", ("S.T.O.R.M. By Hartley & Weller", None, True)),
    ("New Wardens - Comet & Night Rider Omnibus", ("New Wardens - Comet & Night Rider", None, True)),
    ("Obliteration - Conquest Omnibus", ("Obliteration - Conquest", None, True)),
    ("Wardens: No Retreat/No Way Back Omnibus", ("Wardens: No Retreat/No Way Back", None, True)),
    ("X-Men Omnibus Vol. 2", ("X-Men", "2", True)),
    ("ZOR: The Original Zq Years Omnibus 003", ("ZOR: The Original Zq Years", "3", True)),
    ("Saga Omnibus v02", ("Saga", "2", True)),
    ("Saga: Omnibus Edition", ("Saga", None, True)),
    ("Saga - Omnibus", ("Saga", None, True)),
    ("Saga (Omnibus)", ("Saga", None, True)),
    ("The Witcher Omnibus", ("The Witcher", None, True)),
    # official titles: the word inside a title, or "Omnibus" not at the end
    ("Venomnibus", ("Venomnibus", None, False)),
    ("Marvel Zomnibus", ("Marvel Zomnibus", None, False)),
    ("Marvel Zomnibus Returns", ("Marvel Zomnibus Returns", None, False)),
    ("House Of Q Omnibus Companion", ("House Of Q Omnibus Companion", None, False)),
    ("Marvel: Zq Anniversary Omnibus", ("Marvel: Zq Anniversary", None, True)),
    ("Omnibus", ("Omnibus", None, False)),
    (None, (None, None, False)),
])
def test_split_omnibus(name, expected):
    assert split_omnibus(name) == expected


def test_comicvine_names_lose_omnibus_also_before_a_year():
    assert clean_cv_series("Duskwatch by Chip Zorn Omnibus (2024)") == "Duskwatch by Chip Zorn"
    assert clean_cv_series("Venomnibus (2022)") == "Venomnibus"


# --- ComicInfo and the scanner -----------------------------------------------------------------------------------

def test_comicinfo_omnibus_is_the_format_not_the_series(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, _cbz(libs / "Dump" / "Hulkomni Cotes 01.cbz", "Hulkomni By Cotes &amp; Orrley Omnibus"))
        assert comic.series_name == "Hulkomni By Cotes & Orrley"
        assert comic.format == "omnibus"  # 3 pages and no word in the file name: the ComicInfo name said it
        vol = import_file(db, _cbz(libs / "Dump" / "Volomni 2.cbz", "Volomni Saga Omnibus Vol. 2", "Hardcover"))
        assert (vol.series_name, vol.number, vol.format) == ("Volomni Saga", "2", "omnibus")
        venom = import_file(db, _cbz(libs / "Dump" / "Testnomnibus 001.cbz", "Testnomnibus"))
        assert venom.series_name == "Testnomnibus" and venom.format != "omnibus"


def test_a_library_comic_keeps_its_omnibus_series_on_a_rescan(libs):  # noqa: F811
    """No automatic renames in the library: Tidy series names proposes it."""
    with session_scope() as db:
        lib = _comics_lib(db)
        path = _cbz(Path(lib.path) / "Keepomni" / "Keepomni Saga 01.cbz", "Keepomni Saga Omnibus")
        comic = import_file(db, path)
        comic.series_name = "Keepomni Saga Omnibus"  # as a version before 0.67 stored it
        comic.series_id = None
        assign_series(db, comic, lib)
        db.flush()
        series_id = comic.series_id
        scanner.process_file(db, lib, path, path.stat(), force=True)
        assign_series(db, comic, lib)
        db.flush()
        assert comic.series_name == "Keepomni Saga Omnibus" and comic.series_id == series_id


# --- the Dump ----------------------------------------------------------------------------------------------------

def _proposed(db, comic) -> OrganizeItem:
    item = organizer.propose(db, comic)
    db.flush()
    return item


def test_the_dump_proposes_the_series_without_omnibus(libs):  # noqa: F811
    with session_scope() as db:
        old = import_file(db, make_cbz(libs / "Dump" / "Propomni Saga 2 (2020).cbz"))
        # a file scanned before 0.67: its ComicInfo name kept "Omnibus", the page count said TPB
        old.series_name, old.number, old.format = "Propomni Saga Omnibus Vol. 2", None, "tpb"
        item = _proposed(db, old)
        assert (item.series, item.number, item.format) == ("Propomni Saga", "2", "omnibus")
        assert item.series_key == series_key("Propomni Saga")
        venom = import_file(db, make_cbz(libs / "Dump" / "Testzomnibus 001 (2020).cbz"))
        venom.series_name = "Marvel Testzomnibus"
        assert _proposed(db, venom).series == "Marvel Testzomnibus"


def test_the_owners_names_win(libs):  # noqa: F811
    with session_scope() as db:
        edited = import_file(db, make_cbz(libs / "Dump" / "Ownomni Saga (2021).cbz"))
        item = _proposed(db, edited)
        organizer.update_item(db, item, {"series": "Ownomni Saga Omnibus"})
        db.flush()
        assert _proposed(db, edited).series == "Ownomni Saga Omnibus"
        typed = import_file(db, make_cbz(libs / "Dump" / "Typomni Saga (2021).cbz"))
        typed.series_name = "Typomni Saga Omnibus"
        lock(typed, "series_name")
        assert _proposed(db, typed).series == "Typomni Saga Omnibus"


def test_the_dump_joins_the_library_series_of_the_tpbs(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        tpb = import_file(db, make_cbz(Path(lib.path) / "Joinomni" / "Joinomni Saga v01 (2019).cbz"))
        tpb.format = "tpb"
        assign_series(db, tpb, lib)
        omni = import_file(db, make_cbz(libs / "Dump" / "Joinomni Saga 7 (2024).cbz"))
        omni.series_name, omni.format = "Joinomni Saga Omnibus", "omnibus"
        item = _proposed(db, omni)
        assert item.series == "Joinomni Saga"
        hint = organizer.existing_series(db, item, omni)
        assert hint and hint["joins"] and hint["id"] == tpb.series_id


# --- the AI ------------------------------------------------------------------------------------------------------

def test_the_prompts_say_it():
    for system in (ai_frames.SYSTEM, ai.SYSTEM, run_check.SYSTEM):
        assert "never put 'omnibus'" in system.lower() and "Venomnibus" in system


def test_ai_fill_answers_are_cleaned():
    out = ai.without_omnibus({"series": "Fillomni Saga Omnibus Vol. 2", "number": None, "format": None})
    assert out == {"series": "Fillomni Saga", "number": "2", "format": "omnibus"}
    kept = ai.without_omnibus({"series": "Fillomni Saga Omnibus", "number": "3", "format": "tpb"})
    assert (kept["series"], kept["number"], kept["format"]) == ("Fillomni Saga", "3", "omnibus")
    assert ai.without_omnibus({"series": "Venomnibus", "format": "omnibus"})["series"] == "Venomnibus"
    art = {"series": "Artomni Omnibus", "format": "book", "kind": "artbook"}
    assert ai.without_omnibus(dict(art)) == art  # artbooks and books keep their titles


def test_frame_ai_answers_and_splits_are_cleaned(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, make_cbz(libs / "Dump" / "Frameomni Saga v01 (2015).cbz"))
        b = import_file(db, make_cbz(libs / "Dump" / "Frameomni Saga v02 (2016).cbz"))
        ia, ib = _proposed(db, a), _proposed(db, b)
        members = ai_frames.members_of(db, [ia.id, ib.id])
        formats = ai_frames.allowed_formats(db.get(organizer.Library, ia.library_id))
        answer = {"series": "Frameomni Saga Omnibus", "publisher": None, "library_series_id": None, "notes": None,
                  "files": [{"id": ia.id, "number": "1", "year": 2015, "format": "omnibus", "run": None,
                             "other_series": "Frameomni Saga Omnibus"}],
                  "runs": [{"name": "Frameomni Saga Omnibus (2015)", "start_year": 2015, "file_ids": [ia.id]},
                           {"name": "Frameomni Saga Omnibus", "start_year": 2016, "file_ids": [ib.id]}]}
        out = ai_frames.clean(db, answer, members, [], formats)
        assert out["series"] == "Frameomni Saga"
        assert "other_series" not in out["files"][str(ia.id)]  # the frame's own series: no hint
        assert [r["name"] for r in out["runs"]] == ["Frameomni Saga (2015)", "Frameomni Saga"]
        assert ai_frames.clean_run_name("Frameomni Saga Omnibus (2015)") == "Frameomni Saga"
        # a library "X Omnibus" the AI picked (before 0.67) is not joined under another key
        cands = [{"id": 990067, "name": "Frameomni Saga Omnibus"}]
        picked = ai_frames.clean(db, {**answer, "library_series_id": 990067, "runs": None}, members, cands, formats)
        assert picked["series"] == "Frameomni Saga" and picked["library_series"] is None
        # an answer stored before 0.67 is cleaned when applied; the owner's typed name stays his
        row = AiFrameSuggestion(frame_key="frameomni", item_ids_json=json.dumps([ia.id, ib.id]), fingerprint="x",
                                status="ready", payload_json=json.dumps({"series": "Frameomni Saga Omnibus"}))
        ia.series = ib.series = "Frameomni Old"
        planned = ai_frames.changes_for(row, members, frame=True, file_ids=set())
        assert planned[ia.id] == {"series": "Frameomni Saga"}
        own = ai_frames.changes_for(row, members, frame=True, file_ids=set(),
                                    overrides={"series": "Frameomni Saga Omnibus", "files": {}})
        assert own[ia.id] == {"series": "Frameomni Saga Omnibus"}
        books = ai_frames.changes_for(row, members, frame=True, file_ids=set(), named=False)
        assert books[ia.id] == {"series": "Frameomni Saga Omnibus"}


# --- the library: Tidy series names ------------------------------------------------------------------------------

def _series(db, lib, name, year, fmt="omnibus", files=1, key=None):
    folder = name.replace(":", "").replace("/", "-")
    series = Series(library_id=lib.id, key=key or series_key(name), name=name, year=year)
    db.add(series)
    db.flush()
    for i in range(files):
        comic = import_file(db, make_cbz(Path(lib.path) / folder / f"{folder} {i + 1:03d} ({year}).cbz"))
        comic.series_id, comic.series_name, comic.format = series.id, name, fmt
        comic.number, comic.number_value = str(i + 1), float(i + 1)
    db.flush()
    cleanup_empty_series(db)  # the series the scan made from the file name
    return series


def test_tidy_series_names_offers_omnibus_renames_and_merges(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        alone = _series(db, lib, "Tidyomni Saga Omnibus", 2024, files=2)
        tpbs = _series(db, lib, "Mergeomni Saga", 2019, fmt="tpb", files=2)
        omni = _series(db, lib, "Mergeomni Saga Omnibus", 2024)
        pinned = _series(db, lib, "Pinomni Saga Omnibus", 2020)
        pinned.name_locked, pinned.name_locked_by = True, LOCK_OWNER
        title = _series(db, lib, "Testvenomnibus", 2022)
        db.flush()
        plan = series_names.library_plan(db)
        renames = {r["id"]: r for r in plan["omnibus"]}
        assert renames[alone.id]["to"] == "Tidyomni Saga" and renames[alone.id]["comics"] == 2
        merges = [m for m in plan["merges"] if m["why"] == "omnibus" and m["sources"][0]["id"] == omni.id]
        assert len(merges) == 1 and merges[0]["target"]["id"] == tpbs.id and merges[0]["name"] == "Mergeomni Saga"
        assert omni.id not in renames and pinned.id not in renames and title.id not in renames
        assert not [m for m in plan["merges"] if pinned.id in [s["id"] for s in m["sources"]]]
        assert not [r for r in plan["renames"] if r["id"] in (alone.id, omni.id)]  # one row per series
        db.rollback()


def test_an_omnibus_rename_is_one_click_and_undone(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        dump = import_file(db, make_cbz(libs / "Dump" / "Clickomni Saga 3 (2025).cbz"))
        dump.series_name, dump.format = "Clickomni Saga Omnibus", "omnibus"
        item = organizer.propose(db, dump)
        db.flush()
        lib = db.get(organizer.Library, item.library_id)  # the library the Dump files it into
        series = _series(db, lib, "Clickomni Saga Omnibus", 2023, files=2, key="clickomnisagaomnibus@2023")
        ids = {"series": series.id, "dump": dump.id}
    client = _admin_client(app)
    stale = client.post("/api/admin/series-names/omnibus", headers=H,
                        json={"series_id": ids["series"], "name": "Something else"})
    assert stale.status_code == 409
    res = client.post("/api/admin/series-names/omnibus", headers=H,
                      json={"series_id": ids["series"], "name": "Clickomni Saga"})
    assert res.status_code == 200, res.text
    rename_id = res.json()["rename_id"]
    with session_scope() as db:
        series = db.get(Series, ids["series"])
        assert (series.name, series.key, series.name_locked) == ("Clickomni Saga", "clickomnisaga@2023", False)
        names = {c.series_name for c in db.scalars(select(Comic).where(Comic.series_id == series.id))}
        assert names == {"Clickomni Saga"}
        # the Dump's omnibus of that name joins it now, and its proposal is refreshed at once
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == ids["dump"]))
        hint = organizer.existing_series(db, item, item.comic)
        assert item.series == "Clickomni Saga" and hint and hint["joins"] and hint["id"] == series.id
        job = db.scalar(select(Job).where(Job.type == "dump_analyze").order_by(Job.id.desc()))
        assert job is not None and ids["dump"] in json.loads(job.params_json)["comic_ids"]
        assert ids["series"] not in [r["id"] for r in series_names.library_plan(db)["omnibus"]]
    undone = client.post(f"/api/admin/series-names/omnibus/{rename_id}/undo", headers=H)
    assert undone.status_code == 200, undone.text
    with session_scope() as db:
        series = db.get(Series, ids["series"])
        assert (series.name, series.key) == ("Clickomni Saga Omnibus", "clickomnisagaomnibus@2023")
        assert {c.series_name for c in db.scalars(select(Comic).where(Comic.series_id == series.id))} \
            == {"Clickomni Saga Omnibus"}
        assert db.get(SeriesRename, rename_id).undone_at is not None
    again = client.post(f"/api/admin/series-names/omnibus/{rename_id}/undo", headers=H)
    assert again.status_code == 400


def test_an_owner_named_series_is_never_renamed(libs):  # noqa: F811
    from app.services import omnibus_names

    with session_scope() as db:
        lib = _comics_lib(db)
        pinned = _series(db, lib, "Lockomni Saga Omnibus", 2020)
        pinned.name_locked, pinned.name_locked_by = True, LOCK_OWNER
        db.flush()
        with pytest.raises(ValueError):
            omnibus_names.rename(db, pinned.id, "Lockomni Saga")
        assert omnibus_names.proposal(db, pinned) is None
        assert strip_omnibus(pinned.name) == "Lockomni Saga"  # the name would lose it; the owner's pin wins
        db.rollback()
