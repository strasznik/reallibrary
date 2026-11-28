""""X Masterworks" is Marvel's "Marvel Masterworks: X" (``series_dictionary.MASTERWORKS``).

Both spellings share one series key (like "Dr." and "Doctor"), "The" after the line does not count in the key, a
line's own name ("Marvel Masterworks") is never a series, the Dump and the frame AI show the dictionary's name, the
stored keys are migrated, and Admin -> Libraries -> Tidy series names proposes the merges and the split of a lumped
series. The file names below have the shapes digital-shop and scanner files have."""

import io
import itertools
import zipfile
from collections import Counter
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select, text

from app import migrations
from app.db import get_engine, session_scope
from app.models import LOCK_OWNER, Comic, OrganizeItem, Series
from app.services import ai_frames, organizer, series_names
from app.services.filename_parser import (bare_line, key_052, parse_filename, series_key,
                                          split_collection_line)
from app.services.library import assign_series, cleanup_empty_series
from app.services.series_names import normalize, resolve
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib

DUSKWATCH = [f"Duskwatch Masterworks v{n:02d} (2004) (Digital) (Zqscan-Empire).cbr" for n in range(1, 13)] \
    + ["Duskwatch Masterworks v16 (2024) (Digital-Empire).cbz"]
MM_DUSKWATCH = [f"Marvel Masterworks - Duskwatch v{n:02d} (2008) (Digital) (Zqscan-Empire).cbr" for n in (3, 8, 11, 14)]


def _volume(file_name: str) -> str:
    return parse_filename(file_name).number


# --- names and keys --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("file_name", DUSKWATCH + MM_DUSKWATCH)
def test_both_duskwatch_spellings_are_one_series_with_the_volume_numbers(file_name):
    parsed = parse_filename(file_name)
    assert series_key(parsed.series) == series_key("Marvel Masterworks: Duskwatch")
    assert normalize(parsed.series) == "Marvel Masterworks: Duskwatch"
    assert split_collection_line(parsed.series)[0] == "Marvel Masterworks: Duskwatch"
    assert parsed.number == str(int(file_name.split(" v")[1][:2]))


def test_the_plain_shape_with_number_and_subtitle():
    assert split_collection_line("Amazing Spider-Man Masterworks 05 - The Final Chapter") == (
        "Marvel Masterworks: Amazing Spider-Man", "5", "The Final Chapter")
    assert split_collection_line("Duskwatch Masterworks v01") == ("Marvel Masterworks: Duskwatch", "1", None)
    assert split_collection_line("Night Rider Masterworks") == ("Marvel Masterworks: Night Rider", None, None)
    assert split_collection_line("The Brave Tinsmith Masterworks") == (
        "Marvel Masterworks: The Brave Tinsmith", None, None)
    # the file-name parser itself keeps the file's spelling (it knows no publisher); its callers rename
    assert parse_filename("Tinsmith Masterworks Vol 1 (2010) GetComics.INFO.cbr").series == "Tinsmith Masterworks"


def test_exclusions():
    # names already in the line's shape, and the other line
    assert split_collection_line("Marvel Masterworks: Duskwatch") == ("Marvel Masterworks: Duskwatch", None, None)
    assert split_collection_line("Mighty Marvel Masterworks: The Mighty Thor")[0] == \
        "Mighty Marvel Masterworks: The Mighty Thor"
    assert normalize("Mighty Marvel Masterworks - Doctor Strange") == "Mighty Marvel Masterworks: Doctor Strange"
    assert series_key("Mighty Marvel Masterworks: Doctor Strange") != series_key("Marvel Masterworks: Doctor Strange")
    assert series_key("Doctor Strange Masterworks") == series_key("Marvel Masterworks: Doctor Strange")
    # a line's own name stays itself (it is no series: see the split below)
    for bare in ("Marvel Masterworks", "Mighty Marvel Masterworks", "DC Finest", "Marvel Masterworks:"):
        assert bare_line(bare) and normalize(bare).rstrip(":") == bare.rstrip(":")
    assert not bare_line("Marvel Masterworks: Tinsmith") and not bare_line("Tinsmith Masterworks")
    # a known publisher other than Marvel keeps its name; Marvel or unknown: the line's name
    assert split_collection_line("Corben Masterworks", "Dark Horse Comics")[0] == "Corben Masterworks"
    assert normalize("Corben Masterworks", "Dark Horse Comics") == "Corben Masterworks"
    assert resolve(Counter({"Corben Masterworks": 3}), publisher="Dark Horse Comics").name == "Corben Masterworks"
    assert normalize("Duskwatch Masterworks", "Marvel Comics") == "Marvel Masterworks: Duskwatch"
    # no word "Masterworks" in the series' place: nothing to do
    assert split_collection_line("Masterworks of Horror")[0] == "Masterworks of Horror"
    assert series_key("Masterworks") == "masterworks"


def test_no_invented_title_equivalence():
    """"Tinsmith Masterworks" and "Marvel Masterworks - The Brave Tinsmith" are not one key."""
    assert series_key("Tinsmith Masterworks") == series_key("Marvel Masterworks: Tinsmith")
    assert series_key("Tinsmith Masterworks") != series_key("Marvel Masterworks - The Brave Tinsmith")
    assert series_key("The Brave Tinsmith Masterworks") == series_key("Marvel Masterworks - The Brave Tinsmith")


def test_the_after_the_line_does_not_count_and_the_name_keeps_it():
    assert series_key("Amazing Spider-Man Masterworks") == series_key("Marvel Masterworks: The Amazing Spider-Man")
    assert series_key("Incredible Hulk Masterworks") == series_key("Marvel Masterworks - The Incredible Hulk")
    assert resolve(Counter({"Amazing Spider-Man Masterworks": 22, "Marvel Masterworks: The Amazing Spider-Man": 1})
                   ).name == "Marvel Masterworks: The Amazing Spider-Man"
    assert resolve(Counter({"Incredible Hulk Masterworks": 7, "Marvel Masterworks - The Incredible Hulk": 11})
                   ).name == "Marvel Masterworks: The Incredible Hulk"
    assert resolve(Counter({"Duskwatch Masterworks": 11, "Marvel Masterworks - Duskwatch": 4})).name \
        == "Marvel Masterworks: Duskwatch"
    assert resolve(Counter({"Night Rider Masterworks": 3}), library=["Night Rider Masterworks"]).name \
        == "Marvel Masterworks: Night Rider"
    # the owner's own name still wins
    assert resolve(Counter({"Duskwatch Masterworks": 3}), owner=["Duskwatch Masterworks"]).name == "Duskwatch Masterworks"


def test_normalize_never_changes_the_key():
    for name in ["Duskwatch Masterworks", "Marvel Masterworks - Duskwatch", "Amazing Spider-Man Masterworks",
                 "The Brave Tinsmith Masterworks", "Dr. Strange Masterworks", "Mighty Marvel Masterworks",
                 "Marvel Masterworks", "Night Rider Masterworks", "Dazzler Masterworks"]:
        assert series_key(normalize(name)) == series_key(name), name


# --- the Dump --------------------------------------------------------------------------------------------------

def _dump(libs, name: str):  # noqa: F811
    return make_cbz(libs / "Dump" / name)


def test_the_dump_frame_is_one_series_marvel_masterworks_duskwatch(libs):  # noqa: F811
    with session_scope() as db:
        comics = [import_file(db, _dump(libs, f)) for f in DUSKWATCH + MM_DUSKWATCH]
        items = [organizer.propose(db, c) for c in comics]
        db.flush()
        items = [organizer.propose(db, c) for c in comics]  # every file sees the others now
        db.flush()
        assert {i.series_key for i in items} == {series_key("Marvel Masterworks: Duskwatch")}
        assert {i.series for i in items} == {"Marvel Masterworks: Duskwatch"}
        assert sorted(int(i.number) for i in items) == sorted([*range(1, 13), 3, 8, 11, 14, 16])


def test_a_bare_line_comicinfo_takes_the_character_from_the_file_name(libs):  # noqa: F811
    """ComicInfo/edits "Marvel Masterworks" lumped Tinsmith and Spider-Man in one series."""
    with session_scope() as db:
        comic = import_file(db, _dump(libs, "Marvel Masterworks - The Amazing Spider-Man v20 (2018) (Digital) "
                                            "(Zqscan-Empire).cbr"))
        comic.series_name = "Marvel Masterworks"
        item = organizer.propose(db, comic)
        db.flush()
        assert item.series == "Marvel Masterworks: The Amazing Spider-Man" and item.number == "20"


def _with_comicinfo(path: Path, series: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(3):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (i * 40, 30, 20)).save(buf, "JPEG", comment=str(path).encode())
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        zf.writestr("ComicInfo.xml", f'<?xml version="1.0"?><ComicInfo><Series>{series}</Series>'
                                     "<Title>v20</Title><Publisher>Marvel</Publisher></ComicInfo>")
    return path


def test_the_scanner_reads_comicinfo_lines(libs):  # noqa: F811
    with session_scope() as db:
        bare = import_file(db, _with_comicinfo(libs / "Dump" / "Marvel Masterworks - Tinsmith v1 (Digital) "
                                                               "(Zqscan-Empire).cbz", "Marvel Masterworks"))
        assert bare.series_name == "Marvel Masterworks: Tinsmith"
        shop = import_file(db, _with_comicinfo(libs / "Dump" / "Marvel Masterworks - Night Rider v02 (2020) "
                                                               "(Digital) (Zqscan-Empire).cbz", "Night Rider Masterworks"))
        assert shop.series_name == "Marvel Masterworks: Night Rider"


def test_frame_ai_answers_take_the_dictionary_name(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, _dump(libs, "Dazzler Masterworks v01 (2021) (Digital).cbz"))
        item = organizer.propose(db, comic)
        db.flush()
        members = ai_frames.members_of(db, [item.id])
        formats = ai_frames.allowed_formats(db.get(organizer.Library, item.library_id))

        def answer(series, picked=None):
            return ai_frames.clean(db, {"series": series, "publisher": "Marvel", "library_series_id": picked,
                                        "files": [], "notes": None}, members, cands, formats)

        cands = []
        assert answer("Dazzler Masterworks")["series"] == "Marvel Masterworks: Dazzler"
        assert answer("Marvel Masterworks")["series"] is None  # a line alone is no series
        cands = [{"id": 999001, "name": "Marvel Masterworks"}]
        out = answer("Marvel Masterworks", 999001)
        assert out["series"] is None and out["library_series"] is None


# --- the migration ---------------------------------------------------------------------------------------------

def test_the_masterworks_key_migration(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        rows = {
            "dd": Series(library_id=lib.id, key="mwmigduskwatchmasterworks@2003", name="Mwmigduskwatch Masterworks"),
            "hulk": Series(library_id=lib.id, key="marvelmasterworkstheincrediblemwmighulk",
                           name="Marvel Masterworks - The Incredible Mwmighulk"),
            "gr_old": Series(library_id=lib.id, key="mwmigriderdmasterworks", name="Mwmigriderd Masterworks"),
            "gr_new": Series(library_id=lib.id, key="marvelmasterworksmwmigriderd", name="Marvel Masterworks: Mwmigriderd"),
            "renamed": Series(library_id=lib.id, key="mwmigoldname", name="Mwmigrenamed Masterworks"),
            "mighty": Series(library_id=lib.id, key="mightymarvelmasterworksthemightymwmigthor",
                             name="Mighty Marvel Masterworks - The Mighty Mwmigthor"),
        }
        db.add_all(rows.values())
        db.flush()
        for s in rows.values():
            assert key_052(s.name) == s.key.split("@")[0] or s is rows["renamed"]
        comic = import_file(db, _dump(libs, "Mwmigduskwatch Masterworks v02 (2004).cbz"))
        item = organizer.propose(db, comic)
        db.flush()
        ids = {k: s.id for k, s in rows.items()} | {"item": item.id}
    with get_engine().begin() as conn:  # as 0.55 stored it
        conn.execute(text("UPDATE organize_items SET series = 'Mwmigduskwatch Masterworks', "
                          "series_key = 'mwmigduskwatchmasterworks' WHERE id = :id"), {"id": ids["item"]})
    migrations.run(get_engine())
    migrations.run(get_engine())  # idempotent
    with session_scope() as db:
        key = {k: db.get(Series, ids[k]).key for k in rows}
        assert key["dd"] == "marvelmasterworksmwmigduskwatch@2003"
        assert key["hulk"] == "marvelmasterworksincrediblemwmighulk"
        assert key["gr_old"] == "mwmigriderdmasterworks"  # the new key is taken: Tidy proposes the merge
        assert key["gr_new"] == "marvelmasterworksmwmigriderd"
        assert key["renamed"] == "mwmigoldname"  # a renamed series keeps its key
        assert key["mighty"] == "mightymarvelmasterworksmightymwmigthor"
        assert db.get(OrganizeItem, ids["item"]).series_key == "marvelmasterworksmwmigduskwatch"
        # a new file of either spelling finds the migrated series
        lib = _comics_lib(db)
        new = import_file(db, make_cbz(Path(lib.path) / "Mwmig" / "Marvel Masterworks - Mwmigduskwatch v03 (2003).cbz"))
        new.series_id = None
        assign_series(db, new, lib)
        assert new.series_id == ids["dd"]


# --- Tidy series names -----------------------------------------------------------------------------------------

_N = itertools.count(1)


def _shelf(db, lib, name, files, *, key=None, year=None):
    """A library series holding ``files`` (scanner-style file names), numbered as their names say."""
    comics = [import_file(db, make_cbz(Path(lib.path) / f"tidy{next(_N)}" / f)) for f in files]
    for comic in comics:
        comic.series_id = None
    db.flush()
    cleanup_empty_series(db)  # the series the scan made: only the ones of the test
    series = Series(library_id=lib.id, key=key or series_key(name), name=name, year=year)
    db.add(series)
    db.flush()
    for comic, file_name in zip(comics, files):
        comic.series_id = series.id
        comic.number = _volume(file_name)
        comic.number_value = float(comic.number)
    db.flush()
    return series


def test_tidy_proposes_masterworks_merges(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        lib = _comics_lib(db)
        gr_shop = _shelf(db, lib, "Night Rider Masterworks", [
            "Marvel Masterworks - Night Rider v02 (2020) (Digital) (Zqscan-Empire).cbr",
            "Marvel Masterworks - Night Rider v04 (2022) (Digital-Empire).cbr",
            "Marvel Masterworks - Night Rider v05 (2023) (Digital-Empire).cbr"], key="nightridermasterworks", year=2020)
        gr = _shelf(db, lib, "Marvel Masterworks: Night Rider", [
            "Marvel Masterworks - Night Rider v01 (2019) (Digital) (Zqscan-Empire).cbr",
            "Marvel Masterworks - Night Rider v06 (2025) (digital) (Zqscan-Empire).cbz"], year=2019)
        im = _shelf(db, lib, "Tinsmith Masterworks", [
            "Tinsmith Masterworks Vol 1 (2010) GetComics.INFO.cbr", "Tinsmith Masterworks v2 (2012) GetComics.INFO.cbz",
            "Tinsmith Masterworks v3 (2014) GetComics.INFO.cbr"], year=2010)
        iim = _shelf(db, lib, "The Brave Tinsmith Masterworks", [
            "The Brave Tinsmith Masterworks v15 (2022) (hd-webrip) (Zq-GetComics).cbz"], year=2022)
        # a clash of volume numbers: no proposal
        hulk = _shelf(db, lib, "Incredible Hulk Masterworks", ["Incredible Hulk Masterworks v01 (2009).cbz"], year=2009)
        hulk2 = _shelf(db, lib, "Marvel Masterworks - The Incredible Hulk", [
            "Marvel Masterworks - The Incredible Hulk v01 (2003).cbz"], key="marvelmasterworksincrediblehulk@2003",
            year=2003)
        ids = {k: v.id for k, v in {"gr_shop": gr_shop, "gr": gr, "im": im, "iim": iim, "hulk": hulk,
                                    "hulk2": hulk2}.items()}
    plan = _admin_client(app).get("/api/admin/series-names", headers=H).json()
    mw = {(m["target"]["id"], tuple(sorted(s["id"] for s in m["sources"]))): m for m in plan["merges"]
          if m["why"] == "masterworks"}
    ghost = mw[(ids["gr"], (ids["gr_shop"],))]
    assert ghost["name"] == "Marvel Masterworks: Night Rider"
    iron = mw[(ids["iim"], (ids["im"],))]  # into the longer, official name; numbers 1-3 and 15 do not clash
    assert iron["target"]["name"] == "The Brave Tinsmith Masterworks"
    assert not [m for m in plan["merges"] if {ids["hulk"], ids["hulk2"]} & (
        {m["target"]["id"]} | {s["id"] for s in m["sources"]})]
    # the shop spelling is proposed as the dictionary's name too
    renames = {r["id"]: r["to"] for r in plan["renames"]}
    assert renames[ids["gr_shop"]] == "Marvel Masterworks: Night Rider"
    assert renames[ids["iim"]] == "Marvel Masterworks: The Brave Tinsmith"
    with session_scope() as db:  # nothing merged
        assert all(db.get(Series, i) is not None for i in ids.values())


def test_tidy_proposes_the_split_of_a_lumped_line_and_applies_it(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        lib = _comics_lib(db)
        lump = _shelf(db, lib, "Marvel Masterworks", [
            "Marvel Masterworks - Tinsmith v1 (Digital) (Zqscan-Empire).cbr",
            "Marvel Masterworks - The Amazing Spider-Man v20 (2018) (Digital) (Zqscan-Empire).cbr",
            "Marvel Masterworks - The Amazing Spider-Man v21 (2019) (Digital) (Zqscan-Empire).cbr"], year=2018)
        for c in db.scalars(select(Comic).where(Comic.series_id == lump.id)):
            c.series_name = "Marvel Masterworks"
        iron = db.scalar(select(Series).where(Series.library_id == lib.id,
                                              Series.key == series_key("Marvel Masterworks: Tinsmith")))
        lump_id, iron_id = lump.id, iron.id if iron else None
    client = _admin_client(app)
    plan = client.get("/api/admin/series-names", headers=H).json()
    split = next(s for s in plan["splits"] if s["id"] == lump_id)
    by_name = {g["name"]: g for g in split["groups"]}
    assert set(by_name) == {"Marvel Masterworks: The Amazing Spider-Man",
                            "Tinsmith Masterworks" if iron_id else "Marvel Masterworks: Tinsmith"}
    spidey = by_name["Marvel Masterworks: The Amazing Spider-Man"]
    assert len(spidey["comic_ids"]) == 2
    # a stale list moves nothing
    assert client.post("/api/admin/series-names/split", headers=H,
                       json={"series_id": lump_id, "groups": [spidey["comic_ids"]]}).status_code == 409
    res = client.post("/api/admin/series-names/split", headers=H, json={
        "series_id": lump_id, "groups": [g["comic_ids"] for g in split["groups"]]})
    assert res.status_code == 200, res.text
    with session_scope() as db:
        assert db.get(Series, lump_id) is None  # emptied and removed
        moved = list(db.scalars(select(Comic).where(Comic.id.in_(spidey["comic_ids"]))))
        assert {c.series.name for c in moved} == {"Marvel Masterworks: The Amazing Spider-Man"}
        assert {c.series_name for c in moved} == {"Marvel Masterworks: The Amazing Spider-Man"}


def test_a_pinned_lump_is_only_reported(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        lump = _shelf(db, lib, "Mighty Marvel Masterworks", [
            "Mighty Marvel Masterworks - The Pinlump Thor v01 (2021).cbz",
            "Mighty Marvel Masterworks - Pinlump Strange v01 (2021).cbz"], year=2021)
        lump.name_locked, lump.name_locked_by = True, LOCK_OWNER
        db.flush()
        plan = series_names.library_plan(db)
        assert not [s for s in plan["splits"] if s["id"] == lump.id]
        assert [k for k in plan["kept"] if k["reason"] == "line_pinned" and k["names"] == ["Mighty Marvel Masterworks"]]
        with pytest.raises(ValueError):
            series_names.apply_split(db, lump.id, [])


def test_a_rescan_leaves_a_lumped_library_comic_where_it_is(libs):  # noqa: F811
    """No automatic move between series: the Tidy list proposes the split."""
    from app.services import scanner

    with session_scope() as db:
        lib = _comics_lib(db)
        lump = _shelf(db, lib, "Marvel Masterworks", ["Marvel Masterworks - Rescanlump Man v1 (2001).cbz"], year=2001,
                      key="marvelmasterworks@rescan")
        comic = db.scalar(select(Comic).where(Comic.series_id == lump.id))
        comic.series_name = "Marvel Masterworks"
        db.flush()
        scanner.process_file(db, lib, Path(comic.path), Path(comic.path).stat(), force=True)
        assign_series(db, comic, lib)
        db.flush()
        assert comic.series_name == "Marvel Masterworks" and comic.series_id == lump.id
