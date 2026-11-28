"""0.66: a split must not change the start date of a new run. A frame AI "Split into N series" must not write the AI's
run NAME as the series name of each file ("Spellblade (1995)", "Spellblade (2017)", "Thud (Tales Into Mystery #41
onward; Thud #102 onward)"): each would make another series key ("spellblade1995"), the frame would read "New
series: Spellblade (1995) (1995)" and the accept would make a series "Spellblade (1995)" next to "Spellblade". The
split now keeps the frame's own series name (a joined library series' name only for a verified join) and tells the
runs apart by their start year (``run_year``, ``run_own``); the AI panel shows the series name the split writes and,
beside it, the AI's description of the run. The AI is mocked."""

import json
from pathlib import Path

from sqlalchemy import select

from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, Comic, Library, OrganizeItem, Series, User
from app.api import library as library_api
from app.services import ai_frames, organizer, run_info
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_ai_runs import OWNER, _accept_all, _ask, answer  # noqa: F401 (fixture)


def test_clean_run_name_and_note():
    assert ai_frames.clean_run_name("Spellblade (1995)") == "Spellblade"
    assert ai_frames.clean_run_name("Thud (Tales Into Mystery #41 onward; Thud #102 onward)") == "Thud"
    assert ai_frames.clean_run_name("Spider-Man - (2008-2010) [Digital]") == "Spider-Man"
    assert ai_frames.clean_run_name("X (A (1990) B)") == "X"
    assert ai_frames.clean_run_name("(1995)") is None
    # the AI's name says nothing more than the series and a year: no note
    assert ai_frames.run_note({"name": "Spellblade (1995)"}, "Spellblade") is None
    assert ai_frames.run_note({"name": "Spellblade (2008-2010)"}, "Spellblade") is None
    assert ai_frames.run_note({"name": "Mightier Thud (2015)"}, "The Mightier Thud") is None
    # it describes the run, or names another series: shown beside the run
    note = "Thud (Tales Into Mystery #41 onward; Thud #102 onward)"
    assert ai_frames.run_note({"name": note}, "The Mightier Thud") == note
    # the series a split writes: the frame's own; a verified join: the library series' own name
    assert ai_frames.run_series({"name": "Spellblade (1995)", "join": None}, "Spellblade") == "Spellblade"
    assert ai_frames.run_series({"name": note, "join": None}, "The Mightier Thud") == "The Mightier Thud"
    assert ai_frames.run_series({"name": note, "join": {"id": 3, "name": "Thud", "year": 1966}},
                                "The Mightier Thud") == "Thud"


def _library_series(db, name, year):
    """A library series of the frame's name holding one single issue ("Spellblade", 2026)."""
    lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
    comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} 001 ({year}).cbz"))
    comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", "1", 1.0
    comic.year, comic.language = year, "en"
    assign_series(db, comic, lib)
    db.flush()
    return comic.series_id


def _dump(db, libs, name, spec):  # noqa: F811
    """One Dump frame of collected editions: [(file stem, format, number, year)]."""
    files = {}
    for stem, fmt, number, year in spec:
        comic = import_file(db, make_cbz(libs / "Dump" / f"{stem}.cbz"))
        comic.series_name, comic.format, comic.year, comic.language = name, fmt, year, "en"
        comic.number, comic.number_value = number, float(number)
        files[stem] = comic
    items = {k: organizer.propose(db, c) for k, c in files.items()}
    db.flush()
    groups = organizer.dump_group_keys(db, [(items[k], c) for k, c in files.items()])
    assert len(set(groups.values())) == 1  # one frame before the split
    return {k: (it.id, files[k].id) for k, it in items.items()}


def _listed(db):
    return {e["id"]: e for e in manage.get_dump(page=1, frames=50, per_page=100, q=None, no_publisher=False,
                                                no_proposal=False, in_library=None, lang=None, db=db,
                                                user=OWNER)["items"]}


SPELL = [(f"Spel Vol {n} TPB ({y}) (Digital)", "tpb", str(n), y) for n, y in ((1, 2008), (2, 2008), (6, 2009), (8, 2010))]
SPELL += [("Spel v01 (2018) (Digital)", "tpb", "1", 2018), ("Spel v02 (2019) (Digital)", "tpb", "2", 2019),
          ("Spel v01 (2025) (digital)", "tpb", "1", 2025), ("Spel v03 (2026) (digital)", "tpb", "3", 2026)]


def _spell_answer(ids, name):
    """A typical answer: three runs named "<name> (<start year>)", no join."""
    def run(year, pick):
        return {"name": f"{name} ({year})", "start_year": year, "file_ids": [i for f, i in ids.items() if pick(f)],
                "collects": "x", "evidence_url": None}
    return {"series": None, "publisher": None, "library_series_id": None, "files": [], "notes": "three runs",
            "runs": [run(1995, lambda f: "TPB" in f), run(2017, lambda f: "(2018)" in f or "(2019)" in f),
                     run(2024, lambda f: "(2025)" in f or "(2026)" in f)]}


def test_split_keeps_the_frame_name_and_gives_each_run_its_start_year(libs, answer):  # noqa: F811
    with session_scope() as db:
        old = _library_series(db, "Spel", 2026)
        files = _dump(db, libs, "Spel", SPELL)
    item_ids = [i for i, _ in files.values()]
    answer["make"] = lambda ids, frame: _spell_answer(ids, "Spel")
    rid = _ask(item_ids)
    with session_scope() as db:
        # the AI panel: the series name the split writes, no note for "Spel (1995)"
        runs = next(a for a in ai_frames.listing(db) if a["id"] == rid)["payload"]["runs"]
        # 0.66: runs of collected editions start with their first edition; the AI's
        # year is when the issues came out (information)
        assert [(r["series"], r["start"], r["issues_from"], r["note"]) for r in runs] == \
            [("Spel", 2008, 1995, None), ("Spel", 2018, 2017, None), ("Spel", 2025, 2024, None)]
        out = manage.frame_ai_split(rid, db=db, user=OWNER)
        assert out["applied"] and not out["errors"] and out["edited"] == 8
    years = {"TPB": 2008, "(2018)": 2018, "(2019)": 2018, "(2025)": 2025, "(2026)": 2025}
    issues = {2008: 1995, 2018: 2017, 2025: 2024}
    with session_scope() as db:
        listed = _listed(db)
        for stem, (item_id, _cid) in files.items():
            it = db.get(OrganizeItem, item_id)
            want = next(y for k, y in years.items() if k in stem)
            assert it.series == "Spel" and it.run_year == want  # never "Spel (1995)"
            assert set(json.loads(it.edited_json)) == {"run_year", "run_own"}  # the series was not touched
            assert json.loads(it.run_info_json) == {"issues_from": issues[want], "name": f"Spel ({issues[want]})",
                                                    "collects": "x", "source": "ai_split"}
            entry = listed[item_id]
            # what the frame shows: Start year filled, "New series: Spel (1995)", no library series offered
            assert (entry["run_year"], entry["run_year_hint"], entry["new_run_year"]) == (want, want, want)
            assert entry["run_info"]["issues_from"] == issues[want]
            assert entry["existing_series"] is None
            assert organizer.run_label(entry["group"]) == f"o{want}"
            assert entry["group"].split("|")[2] == "spel"  # the frame's own series key
        assert len({e["group"] for e in listed.values() if e["id"] in item_ids}) == 3
    _accept_all(item_ids)
    with session_scope() as db:
        made = {s.key: (s.name, s.year, s.year_locked_by, (run_info.loads(s.run_info_json) or {}).get("issues_from"))
                for s in db.scalars(select(Series).where(Series.key.like("spel%")))}
        assert made == {"spel": ("Spel", 2026, None, None), "spel@2008": ("Spel", 2008, "owner", 1995),
                        "spel@2018": ("Spel", 2018, "owner", 2017), "spel@2025": ("Spel", 2025, "owner", 2024)}
        # the series page sends it; the start year looks right to the year hint (its first edition)
        wid = db.scalar(select(Series.id).where(Series.key == "spel@2008"))
        page = library_api.get_series(wid, db=db, user=db.scalar(select(User)))
        assert page["run_info"]["issues_from"] == 1995 and page["year"] == 2008
        assert not (page["year_hint"] or {}).get("year")
        assert db.scalar(select(Comic.id).where(Comic.series_id == old)) is not None  # the issue stays


THUD = [("The Mightier Thud Omnibus Vol. 1 (2011)", "omnibus", "1", 2011),
        ("The Mightier Thud Omnibus Vol. 2 (2013)", "omnibus", "2", 2013),
        ("The Mightier Thud v01 (2016)", "tpb", "1", 2016), ("The Mightier Thud v02 (2017)", "tpb", "2", 2017)]
THUD_NOTE = "Thud (Tales Into Mystery #41 onward; Thud #102 onward)"


def _thud_answer(ids):
    """Another typical answer: run 1 named with a description of what it collects, run 2 "Mightier Thud
    (2015)" (the frame's key without "The"), no join."""
    omni = [i for f, i in ids.items() if "Omnibus" in f]
    rest = [i for f, i in ids.items() if "Omnibus" not in f]
    return {"series": None, "publisher": None, "library_series_id": None, "files": [], "notes": "two runs",
            "runs": [{"name": THUD_NOTE, "start_year": 1962, "file_ids": omni, "collects": "x", "evidence_url": None},
                     {"name": "Mightier Thud (2015)", "start_year": 2015, "file_ids": rest, "collects": "x",
                      "evidence_url": None}]}


def test_a_described_run_never_becomes_a_series_name(libs, answer):  # noqa: F811
    with session_scope() as db:
        _library_series(db, "Thud", 2025)  # a library series of the name the AI's description starts with
        files = _dump(db, libs, "The Mightier Thud", THUD)
    item_ids = [i for i, _ in files.values()]
    answer["make"] = lambda ids, frame: _thud_answer(ids)
    rid = _ask(item_ids)
    with session_scope() as db:
        runs = next(a for a in ai_frames.listing(db) if a["id"] == rid)["payload"]["runs"]
        assert [(r["series"], r["note"], r["start"], r["issues_from"]) for r in runs] == [
            ("The Mightier Thud", THUD_NOTE, 2011, 1962), ("The Mightier Thud", None, 2016, 2015)]
        assert not manage.frame_ai_split(rid, db=db, user=OWNER)["errors"]
    with session_scope() as db:
        assert {db.get(OrganizeItem, i).series for i in item_ids} == {"The Mightier Thud"}
        assert {db.get(OrganizeItem, i).run_year for i in item_ids} == {2011, 2016}
    _accept_all(item_ids)
    with session_scope() as db:
        made = {s.key: (s.name, s.year, s.year_locked_by, len(s.comics))
                for s in db.scalars(select(Series).where(Series.key.like("%thud%")))}
        assert made["mightierthud@2011"] == ("The Mightier Thud", 2011, "owner", 2)
        assert made["mightierthud@2016"] == ("The Mightier Thud", 2016, "owner", 2)
        assert made["thud"][3] == 1  # nothing went into "Thud"
        assert not any("tales" in k for k in made)


def test_undo_of_such_a_split(libs, answer):  # noqa: F811
    with session_scope() as db:
        files = _dump(db, libs, "Spelb", [(s.replace("Spel", "Spelb"), f, n, y) for s, f, n, y in SPELL])
        item_ids = [i for i, _ in files.values()]
        before = {i: (db.get(OrganizeItem, i).series, db.get(OrganizeItem, i).run_year,
                      db.get(OrganizeItem, i).edited_json) for i in item_ids}
    answer["make"] = lambda ids, frame: _spell_answer(ids, "Spelb")
    rid = _ask(item_ids)
    with session_scope() as db:
        manage.frame_ai_split(rid, db=db, user=OWNER)
        assert db.get(AiFrameSuggestion, rid).status == "split"
        assert manage.frame_ai_undo_split(rid, db=db, user=OWNER)["applied"]
    with session_scope() as db:
        assert {i: (db.get(OrganizeItem, i).series, db.get(OrganizeItem, i).run_year,
                    db.get(OrganizeItem, i).edited_json) for i in item_ids} == before
        rows = [(db.get(OrganizeItem, i), db.get(OrganizeItem, i).comic) for i in item_ids]
        assert len(set(organizer.dump_group_keys(db, rows).values())) == 1


def test_the_series_page_split_names_runs_after_the_series(libs):  # noqa: F811
    """The 0.63 series-page path (``run_split.apply_groups``, the run check's "Split" / one click) already keeps the
    series' own name for every run it moves and locks the AI's start year as the owner's; checked with the same
    AI run names."""
    from app.services import run_split

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        ids = {}
        for stem, number, year in (("Speld Vol 1 TPB (2008)", "1", 2008), ("Speld Vol 2 TPB (2008)", "2", 2008),
                                   ("Speld v01 (2018)", "1", 2018)):
            comic = import_file(db, make_cbz(Path(lib.path) / "Speld" / f"{stem}.cbz"))
            comic.series_name, comic.format, comic.number, comic.number_value = "Speld", "tpb", number, float(number)
            comic.year, comic.language = year, "en"
            assign_series(db, comic, lib)
            db.flush()
            ids[stem] = comic.id
        series = db.get(Series, db.get(Comic, ids["Speld Vol 1 TPB (2008)"]).series_id)
        for cid in ids.values():  # one series holding both runs (the run rule kept v01 (2018) apart on its own)
            db.get(Comic, cid).series_id = series.id
        db.flush()
        out = run_split.apply_groups(db, series, [
            {"name": "Speld (1995)", "year": 1995, "comic_ids": [ids["Speld Vol 1 TPB (2008)"], ids["Speld Vol 2 TPB (2008)"]]},
            {"name": "Thud (Tales Into Mystery #41 onward)", "year": 2017, "comic_ids": [ids["Speld v01 (2018)"]]}])
        # 0.66: a run of collected editions starts with its first edition (2018), the AI's 2017 is information
        assert [(m["name"], m["year"]) for m in out["series"]] == [("Speld", 2018)]
        moved = db.get(Series, out["series"][0]["id"])
        assert moved.key == "speld@2018" and moved.year_locked_by == "owner"
        assert run_info.loads(moved.run_info_json)["issues_from"] == 2017
        assert run_info.loads(series.run_info_json)["issues_from"] == 1995  # the run that stays: its information
        assert series.year == 2008  # its start year is not changed
