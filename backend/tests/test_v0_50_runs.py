"""0.50: a Dump frame of one name holding "v01 - The Lord of Lanterns Book One (2023)" and
"v02 - Bridge Crossing (2015)" is two runs the 0.44/0.45 rule joined. The rule only flags, the AI decides: a lower volume dated more than ``ORDER_SLACK`` years after a higher one (``out_of_order``) and
editions without a writer in common only FLAG the frame or series for the AI run check (reasons "order", "writers");
they never split by themselves. a Classic line (v01 2012, v02 2015) is not flagged; the reprint lines published
out of order are flagged at most and never split."""

import json
from pathlib import Path

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import AiFrameSuggestion, RunCheck
from app.services import organizer, run_check
from app.services.library import ORDER_SLACK, assign_series, out_of_order, volume_runs
from tests.test_ai_comicvine import Ctx
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib, _dump_tpbs, _groups
from tests.test_v0_50_run_check import SOURCE, ai  # noqa: F401 (fixture)

PAIR = [("v01 - The Lord of Lanterns Book One", "1", 2023), ("v02 - Bridge Crossing", "2", 2015)]
TPB = {"format": "tpb"}


def _tpbs(*specs, writers=None):
    return [TPB | {"number": n, "year": y} | ({"writers": {w.lower(): w for w in writers[i]}} if writers else {})
            for i, (n, y) in enumerate(specs)]


def test_out_of_order_only_flags():
    assert out_of_order((1, 2023), [(2, 2015)]) and out_of_order((2, 2015), [(1, 2023)])
    assert not out_of_order((1, 2015 + ORDER_SLACK), [(2, 2015)])
    # nothing splits: the out-of-order pair is one group for the rule; the run check is told why
    assert volume_runs([], [(1, 1.0, 2023, PAIR[0][0]), (2, 2.0, 2015, PAIR[1][0])]) == {}
    assert run_check.need_info(_tpbs((1, 2023), (2, 2015)))["reasons"][0] == "order"


def test_a_classic_line_is_not_flagged():
    assert volume_runs([], [(1, 1.0, 2012, "A"), (2, 2.0, 2015, "B")]) == {}
    assert run_check.need_info(_tpbs((1, 2012), (2, 2015)))["reasons"] == []


def test_reprint_lines_are_flagged_at_most_and_never_split():
    shapes = {
        "epic": [(1, 8.0, 2025, "First Step"), (2, 1.0, 2016, "No Retreat"), (3, 2.0, 2018, "Old Friend"),
                 (4, 21.0, 2015, "Spider's Thread"), (5, 12.0, 2022, "Talons")],
        "masterworks": [(1, 1.0, 2009, None), (2, 2.0, 2012, None), (3, 4.0, 2007, None), (4, 18.0, 2024, None)],
        "line c": [(1, 1.0, 2022, "Night Hunter"), (2, 2.0, 2022, "The Heirs"), (3, 4.0, 2013, "Zenith")],
        "line d": [(1, 1.0, 2021, None), (2, 2.0, 2021, None), (3, 3.0, 2002, None), (4, 4.0, 2003, None)],
    }
    for name, shape in shapes.items():
        assert volume_runs([], shape) == {}, name
        assert "order" in run_check.need_info(_tpbs(*[(n, y) for _, n, y, _ in shape]))["reasons"], name


def test_the_out_of_order_frame_stays_one_flagged_and_the_ai_proposes_the_split(libs, ai):  # noqa: F811
    with session_scope() as db:
        tpbs = _dump_tpbs(db, libs, "Pairz", PAIR)
        g = _groups(db, tpbs)
        assert g[tpbs[0].id] == g[tpbs[1].id] and organizer.run_label(g[tpbs[0].id]) == ""  # one frame, as in 0.49
        key = g[tpbs[0].id]
    ai["split_by"]["Pairz"] = 2020  # the faked AI: two runs, up to 2020 / later
    jobs.HANDLERS[run_check.JOB_FRAMES](Ctx(), {})
    with session_scope() as db:
        row = db.scalar(select(RunCheck).where(RunCheck.kind == "frame", RunCheck.frame_key == key))
        assert row.verdict == "several" and json.loads(row.payload_json)["reason"] == "order"
        suggestion = db.get(AiFrameSuggestion, row.suggestion_id)
        assert len(json.loads(suggestion.payload_json)["runs"]) == 2
        g = _groups(db, tpbs)
        assert g[tpbs[0].id] == g[tpbs[1].id]  # still one frame: only the owner's click splits


def test_the_classic_shape_dump_frame_stays_one(libs):  # noqa: F811
    with session_scope() as db:
        tpbs = _dump_tpbs(db, libs, "Clsz", [("v01 - One", "1", 2012), ("v02 - Two", "2", 2015)])
        g = _groups(db, tpbs)
        assert len({g[c.id] for c in tpbs}) == 1 and organizer.run_label(g[tpbs[0].id]) == ""


def _place(db, lib, name: str, number: int, year: int, title: str):
    comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} v0{number} ({year}).cbz"))
    comic.series_name, comic.format, comic.year, comic.number, comic.number_value = name, "tpb", year, str(number), \
        float(number)
    comic.language, comic.title, comic.volume, comic.series_id = "en", title, None, None
    assign_series(db, comic, lib)
    db.flush()
    return comic


def test_pick_run_keeps_the_0_49_grouping(libs):  # noqa: F811
    """The rule no longer drops a library run by itself: the out-of-order pair is one series until the owner splits."""
    with session_scope() as db:
        lib = _comics_lib(db)
        v02 = _place(db, lib, "Pairl", 2, 2015, "v02 - Bridge Crossing")
        v01 = _place(db, lib, "Pairl", 1, 2023, "v01 - The Lord of Lanterns Book One")
        assert v01.series_id == v02.series_id


# --- the writers signal ---------------------------------------------------------------------------------------

def test_different_writers_flag():
    info = run_check.need_info(_tpbs((1, 2023), (2, 2024), writers=[["Jay Arden"], ["Nat Edwards"]]))
    assert info["reasons"] == ["writers"] and info["writers"] == ["Jay Arden", "Nat Edwards"]


def test_overlapping_writers_do_not_flag():
    info = run_check.need_info(_tpbs((1, 2010), (2, 2011), (3, 2012),
                                     writers=[["Ann Writer"], ["Ann Writer", "Bob Cowriter"], ["Bob Cowriter"]]))
    assert info["reasons"] == []


def test_missing_writers_are_ignored():
    entries = _tpbs((1, 2010), (2, 2011), (3, 2012), writers=[["Ann Writer"], [], ["Ann Writer"]])
    assert run_check.need_info(entries)["reasons"] == []
    entries = _tpbs((1, 2010), (2, 2011), writers=[["Ann Writer"], []])
    assert run_check.need_info(entries)["reasons"] == []  # one file without writers: no second group


def test_the_classic_writers_shape_is_flagged_but_one_run_splits_nothing(libs, ai):  # noqa: F811
    """A Classic line, v02 by one writer, v03 by three others: flagged "writers"; the faked AI says one run."""
    with session_scope() as db:
        tpbs = _dump_tpbs(db, libs, "Clsw", [("v02 - Two", "2", 2012), ("v03 - Three", "3", 2013)])
        for comic, names in zip(tpbs, (["Rob Harlow"], ["Chet Chesterly", "Gus Murrow", "Seth Lowden"])):
            comic.creators_json = json.dumps({"writer": names})
        db.flush()
        g = _groups(db, tpbs)
        key = g[tpbs[0].id]
        assert g[tpbs[1].id] == key
    jobs.HANDLERS[run_check.JOB_FRAMES](Ctx(), {})
    with session_scope() as db:
        row = db.scalar(select(RunCheck).where(RunCheck.kind == "frame", RunCheck.frame_key == key))
        assert json.loads(row.payload_json)["reason"] == "writers" and row.verdict == "one" and not row.suggestion_id
        g = _groups(db, tpbs)
        assert g[tpbs[0].id] == g[tpbs[1].id]


def test_the_writers_go_to_the_ai_and_show_next_to_each_run(libs, ai):  # noqa: F811
    with session_scope() as db:
        tpbs = _dump_tpbs(db, libs, "Pairw", [("v01 - Lord", "1", 2023), ("v02 - Bridge", "2", 2015)])
        for comic, name in zip(tpbs, ("Jay Arden", "Nat Edwards")):
            comic.creators_json = json.dumps({"writer": [name]})
        db.flush()
        key = _groups(db, tpbs)[tpbs[0].id]
    ai["split_by"]["Pairw"] = 2020
    jobs.HANDLERS[run_check.JOB_FRAMES](Ctx(), {})
    sent = [c for c in ai["contexts"] if (c.get("frame") or {}).get("series") == "Pairw"][0]
    assert sorted(w for f in sent["files"] for w in f["file_metadata"]["writers"]) == ["Jay Arden", "Nat Edwards"]
    assert "different writers often mean different runs" in run_check.SYSTEM
    with session_scope() as db:
        row = db.scalar(select(RunCheck).where(RunCheck.kind == "frame", RunCheck.frame_key == key))
        runs = json.loads(row.payload_json)["runs"]
        assert sorted(tuple(r["writers"]) for r in runs) == [("Jay Arden",), ("Nat Edwards",)]
        assert SOURCE["url"] in row.payload_json
