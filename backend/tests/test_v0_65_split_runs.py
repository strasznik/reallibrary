"""0.65 (a frame AI "Split into 2 series" of three TPBs of one name): when the AI puts "v01" (a later edition's year)
and "v02" in one run (a numbered TPB set) and an unnumbered book in another, the split must keep each run's files
together under the run's start year (one frame per run, one series per run on accept, the file years never splitting
a run), and "Undo split" must put the frame back as it was."""

import json

from sqlalchemy import select

from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, Comic, OrganizeItem, Series
from app.services import organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_ai_runs import OWNER, _accept_all, _ask, answer  # noqa: F401 (fixture)


def _frame(db, libs, name):  # noqa: F811
    """v02 dated 2007, v01 dated 2017 (one numbered TPB set) and one unnumbered 2022 TPB, one Dump frame."""
    files = {}
    for label, number, year in (("v02", "2", 2007), ("v01", "1", 2017), ("one", None, 2022)):
        stem = f"{name} {label} ({year}) (Digital)" if number else f"{name} ({year}) (Digital)"
        comic = import_file(db, make_cbz(libs / "Dump" / f"{stem}.cbz"))
        comic.series_name, comic.format, comic.year, comic.language = name, "tpb", year, "en"
        comic.number, comic.number_value = number, float(number) if number else None
        files[label] = comic
    items = {k: organizer.propose(db, c) for k, c in files.items()}
    db.flush()
    groups = organizer.dump_group_keys(db, [(items[k], c) for k, c in files.items()])
    assert len(set(groups.values())) == 1  # one frame before the split
    return {k: c.id for k, c in files.items()}, {k: it.id for k, it in items.items()}


def _answer(ids, name):
    """A typical answer's shape: run 1 = [v02, v01] from 2006, run 2 = [the 2022 book]; no join."""
    by = {("v01" if " v01 " in f else "v02" if " v02 " in f else "one"): i for f, i in ids.items()}
    return {"series": None, "publisher": None, "library_series_id": None, "files": [],
            "notes": "v02 and v01 are the 2006-2007 numbered TPB set, the 2022 book is another collection",
            "runs": [{"name": name, "start_year": 2006, "file_ids": [by["v02"], by["v01"]],
                      "collects": "Vol. 1 ..., Vol. 2 ...", "evidence_url": None},
                     {"name": name, "start_year": 2022, "file_ids": [by["one"]], "collects": "x",
                      "evidence_url": None}]}


def _rows(db, item_ids):
    return [(db.get(OrganizeItem, i), db.get(OrganizeItem, i).comic) for i in item_ids.values()]


def test_split_keeps_a_run_together_under_its_start_year(libs, answer):  # noqa: F811
    with session_scope() as db:
        comic_ids, item_ids = _frame(db, libs, "Wom Marva")
    answer["make"] = lambda fids, frame: _answer(fids, "Wom Marva")
    rid = _ask(list(item_ids.values()))
    with session_scope() as db:
        out = manage.frame_ai_split(rid, db=db, user=OWNER)
        assert out["applied"] and not out["errors"] and out["edited"] == 3
    with session_scope() as db:
        rows = _rows(db, item_ids)
        # 0.66: the run of v02 (2007) and v01 (2017) starts with its first edition
        assert {c.id: it.run_year for it, c in rows} == {comic_ids["v02"]: 2007, comic_ids["v01"]: 2007,
                                                        comic_ids["one"]: 2022}
        groups = organizer.dump_group_keys(db, rows)
        assert groups[comic_ids["v01"]] == groups[comic_ids["v02"]] != groups[comic_ids["one"]]
        assert organizer.run_label(groups[comic_ids["v01"]]) == "o2007"
        # what the Dump page lists: v01 and v02 in one frame "New series: ... (2007)", issues from 2006
        listed = manage.get_dump(page=1, frames=20, per_page=100, q=None, no_publisher=False, no_proposal=False,
                                 in_library=None, lang=None, db=db, user=OWNER)["items"]
        by_comic = {e["comic"]["id"]: e for e in listed}
        assert by_comic[comic_ids["v01"]]["group"] == by_comic[comic_ids["v02"]]["group"]
        assert by_comic[comic_ids["v01"]]["new_run_year"] == by_comic[comic_ids["v02"]]["new_run_year"] == 2007
        assert by_comic[comic_ids["v01"]]["run_info"]["issues_from"] == 2006
    _accept_all([item_ids["v01"], item_ids["v02"], item_ids["one"]])  # v01 first, as accepted
    with session_scope() as db:
        series = {k: db.get(Comic, cid).series_id for k, cid in comic_ids.items()}
        assert series["v01"] == series["v02"] != series["one"]
        run = db.get(Series, series["v01"])
        assert run.year == 2007 and run.year_locked
        assert db.get(Series, series["one"]).year == 2022


def test_undo_split_of_the_same_shape(libs, answer):  # noqa: F811
    with session_scope() as db:
        _comic_ids, item_ids = _frame(db, libs, "Wom Marvb")
        before = {i: (db.get(OrganizeItem, i).series, db.get(OrganizeItem, i).run_year,
                      db.get(OrganizeItem, i).edited_json) for i in item_ids.values()}
    answer["make"] = lambda fids, frame: _answer(fids, "Wom Marvb")
    rid = _ask(list(item_ids.values()))
    with session_scope() as db:
        manage.frame_ai_split(rid, db=db, user=OWNER)
        assert json.loads(db.get(AiFrameSuggestion, rid).payload_json)["_split"]["before"]
        assert manage.frame_ai_undo_split(rid, db=db, user=OWNER)["applied"]
    with session_scope() as db:
        for item_id, values in before.items():
            it = db.get(OrganizeItem, item_id)
            assert (it.series, it.run_year, it.edited_json) == values
        groups = organizer.dump_group_keys(db, _rows(db, item_ids))
        assert len(set(groups.values())) == 1
        assert db.scalar(select(Series.id).where(Series.key.like("wommarvb%"))) is None


def test_the_owners_start_years_after_a_split_win(libs, answer):  # noqa: F811
    """What a user sees: after the split the owner typed the start year 2017 for v01 and 2007 for
    v02 alone and accepted each; his years decide (``run_own`` dropped), so the two land in two series."""
    with session_scope() as db:
        comic_ids, item_ids = _frame(db, libs, "Wom Marvc")
    answer["make"] = lambda fids, frame: _answer(fids, "Wom Marvc")
    rid = _ask(list(item_ids.values()))
    with session_scope() as db:
        manage.frame_ai_split(rid, db=db, user=OWNER)
        manage.edit_frame(manage.FrameEdit(item_ids=[item_ids["v01"]], changes=manage.ItemEdit(run_year=2017)),
                          db=db, user=OWNER)
        manage.edit_item(item_ids["v02"], manage.ItemEdit(run_year=2007), alone=True, db=db, user=OWNER)
    with session_scope() as db:
        for key, year in (("v01", 2017), ("v02", 2007)):
            it = db.get(OrganizeItem, item_ids[key])
            assert it.run_year == year and json.loads(it.edited_json) == ["run_year"]
    _accept_all([item_ids["v01"], item_ids["v02"]])
    with session_scope() as db:
        a, b = (db.get(Series, db.get(Comic, comic_ids[k]).series_id) for k in ("v01", "v02"))
        assert (a.key, a.year, b.key, b.year) == ("wommarvc", 2017, "wommarvc@2007", 2007)
