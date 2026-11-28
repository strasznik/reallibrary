"""0.66 (after a frame split): a run made only of collected editions starts in the year of its first edition (the
earliest of its files' own years), not in the year the AI gives for the original issue series; that year, the AI's
run name and what the run collects stay as information (``run_info``). A run that holds single issues keeps the issue
run's start. The owner's own start year still wins. The AI is mocked; made-up names only."""

import json
from pathlib import Path

from sqlalchemy import select

from app.api import manage
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import organizer, run_info, run_split, series_rules
from app.services.library import assign_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_ai_runs import OWNER, _accept_all, _ask, answer  # noqa: F401 (fixture)


def test_start_and_info():
    tpb = ["tpb"] * 3
    assert run_info.start_and_info(1995, tpb, [2009, 2008, 2010], name="W (1995)", collects="W #80-") == \
        (2008, {"issues_from": 1995, "name": "W (1995)", "collects": "W #80-", "source": "ai_split"})
    assert run_info.start_and_info(2008, tpb, [2009, 2008]) == (2008, None)  # the AI agrees: nothing to tell
    assert run_info.start_and_info(2010, tpb, [2009, 2008]) == (2008, None)  # the first edition, always
    assert run_info.start_and_info(1995, ["omnibus", "tpb"], [None, None]) == (1995, None)  # no year known
    assert run_info.start_and_info(1995, ["issue", "tpb"], [1995, 2008]) == (1995, None)  # holds issues
    assert run_info.start_and_info(1995, tpb, [2008], joined=True) == (1995, None)  # a verified library run
    assert run_info.loads(None) is None and run_info.loads("nonsense") is None
    assert run_info.loads(run_info.dumps({"issues_from": 1995})) == {"issues_from": 1995}


def _frame(db, libs, name, spec):  # noqa: F811
    files = {}
    for stem, fmt, number, year in spec:
        comic = import_file(db, make_cbz(libs / "Dump" / f"{stem}.cbz"))
        comic.series_name, comic.format, comic.year, comic.language = name, fmt, year, "en"
        comic.number, comic.number_value = number, float(number)
        files[stem] = comic
    items = {k: organizer.propose(db, c) for k, c in files.items()}
    db.flush()
    return {k: it.id for k, it in items.items()}


def _two_runs(first, second, start1=1995, start2=2017):
    def make(ids, frame):
        return {"series": None, "publisher": None, "library_series_id": None, "files": [], "notes": "two runs",
                "runs": [{"name": f"Run A ({start1})", "start_year": start1, "collects": "#1-50", "evidence_url": None,
                          "file_ids": [i for f, i in ids.items() if first(f)]},
                         {"name": f"Run B ({start2})", "start_year": start2, "collects": None, "evidence_url": None,
                          "file_ids": [i for f, i in ids.items() if second(f)]}]}
    return make


def test_a_run_with_issues_keeps_the_issue_start(libs):  # noqa: F811
    """Issues and a TPB in one AI run keep the AI's (the issues') start; a run of TPBs only: its first edition."""
    with session_scope() as db:
        ids = _frame(db, libs, "Mixa", [("Mixa 001 (1995)", "issue", "1", 1995), ("Mixa 002 (1995)", "issue", "2", 1995),
                                        ("Mixa Vol 1 TPB (2008)", "tpb", "1", 2008),
                                        ("Mixa v01 (2018)", "tpb", "1", 2018)])
        members = [(db.get(OrganizeItem, i), db.get(OrganizeItem, i).comic) for i in ids.values()]
        answer_ = _two_runs(lambda f: "2018" not in f, lambda f: "2018" in f)(
            {k + ".cbz": i for k, i in ids.items()}, None)
        from app.models import AiFrameSuggestion
        from app.services import ai_frames

        row = AiFrameSuggestion(payload_json=json.dumps({"runs": [r | {"join": None} for r in answer_["runs"]]}))
        planned = ai_frames.split_changes(row, members)
        got = {k: (planned[i].get("run_year"), planned[i].get("run_info")) for k, i in ids.items()}
        assert got["Mixa 001 (1995)"] == got["Mixa Vol 1 TPB (2008)"] == (1995, None)
        assert got["Mixa v01 (2018)"] == (2018, {"issues_from": 2017, "name": "Run B (2017)", "source": "ai_split"})


def test_the_owners_start_year_wins_and_undo_takes_the_information_back(libs, answer):  # noqa: F811
    with session_scope() as db:
        ids = _frame(db, libs, "Owna", [("Owna Vol 1 TPB (2008)", "tpb", "1", 2008),
                                        ("Owna Vol 2 TPB (2009)", "tpb", "2", 2009),
                                        ("Owna v01 (2018)", "tpb", "1", 2018)])
    answer["make"] = _two_runs(lambda f: "TPB" in f, lambda f: "2018" in f)
    rid = _ask(list(ids.values()))
    with session_scope() as db:
        manage.frame_ai_split(rid, db=db, user=OWNER)
        tpbs = [ids["Owna Vol 1 TPB (2008)"], ids["Owna Vol 2 TPB (2009)"]]
        assert {db.get(OrganizeItem, i).run_year for i in tpbs} == {2008}
        assert manage.frame_ai_undo_split(rid, db=db, user=OWNER)["applied"]
    with session_scope() as db:  # undo: start year and information gone
        assert all(db.get(OrganizeItem, i).run_year is None and db.get(OrganizeItem, i).run_info_json is None
                   for i in ids.values())
    rid = _ask(list(ids.values()))
    with session_scope() as db:
        manage.frame_ai_split(rid, db=db, user=OWNER)
        # the owner types 1995 himself: his year decides, the information stays
        manage.edit_frame(manage.FrameEdit(item_ids=tpbs, changes=manage.ItemEdit(run_year=1995)), db=db, user=OWNER)
        assert {db.get(OrganizeItem, i).run_year for i in tpbs} == {1995}
        assert all(run_info.loads(db.get(OrganizeItem, i).run_info_json) for i in tpbs)
    _accept_all(tpbs)
    with session_scope() as db:
        series = db.get(Series, db.get(Comic, db.get(OrganizeItem, tpbs[0]).comic_id).series_id)
        assert (series.year, series_rules.year_by(series)) == (1995, series_rules.OWNER)


def test_the_run_rule_and_the_year_hint_agree(libs):  # noqa: F811
    """Without the AI: the run rule's own run of collected editions is labelled by its first edition's year, and the
    series page's year hint proposes that year for a TPB series dated by its issues' year."""
    with session_scope() as db:
        ids = _frame(db, libs, "Rula", [("Rula Vol 1 TPB (2008)", "tpb", "1", 2008),
                                        ("Rula Vol 2 TPB (2009)", "tpb", "2", 2009),
                                        ("Rula v01 (2018)", "tpb", "1", 2018), ("Rula v02 (2019)", "tpb", "2", 2019)])
        rows = [(db.get(OrganizeItem, i), db.get(OrganizeItem, i).comic) for i in ids.values()]
        for (it, c), title in zip(rows, ("Spell Hunt", "Lost Lanterns", "Rekindled", "Again"), strict=True):
            c.title = it.title = title  # another title: another book of the same number
        db.flush()
        labels = {organizer.run_label(g) for g in organizer.dump_group_keys(db, rows).values()}
        assert labels == {"y2008", "y2018"} or labels == {"o2008", "o2018"}
        hint = series_rules.year_hint(1995, [(1.0, 2008), (2.0, 2009), (3.0, 2010)])
        assert hint and hint["year"] == 2008
        assert not series_rules.year_hint(2008, [(1.0, 2008), (2.0, 2009), (3.0, 2010)])


def test_the_series_page_split_keeps_issue_runs_and_dates_tpb_runs(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        made = {}
        for stem, fmt, number, year in (("Pagea 001 (1995)", "issue", "1", 1995), ("Pagea 002 (1995)", "issue", "2", 1995),
                                        ("Pagea Vol 1 TPB (2008)", "tpb", "1", 2008),
                                        ("Pagea 001 (2017)", "issue", "1", 2017), ("Pagea v01 (2025)", "tpb", "1", 2025)):
            comic = import_file(db, make_cbz(Path(lib.path) / "Pagea" / f"{stem}.cbz"))
            comic.series_name, comic.format, comic.number, comic.number_value = "Pagea", fmt, number, float(number)
            comic.year, comic.language = year, "en"
            assign_series(db, comic, lib)
            db.flush()
            made[stem] = comic
        series = db.get(Series, made["Pagea 001 (1995)"].series_id)
        for c in made.values():
            c.series_id = series.id
        series.year = 1995
        db.flush()
        out = run_split.apply_groups(db, series, [
            {"name": "Pagea (1995)", "year": 1995, "comic_ids": [made[k].id for k in made if "1995" in k or "TPB" in k]},
            {"name": "Pagea (2016)", "year": 2016, "comic_ids": [made["Pagea 001 (2017)"].id]},
            {"name": "Pagea (2024)", "year": 2024, "comic_ids": [made["Pagea v01 (2025)"].id], "collects": "#1-6"}])
        years = sorted((m["year"], db.get(Series, m["id"]).run_info_json is not None) for m in out["series"])
        assert years == [(2016, False), (2025, True)]  # issues keep the AI's start, TPBs only: the first edition
        assert series.year == 1995 and series.run_info_json is None
