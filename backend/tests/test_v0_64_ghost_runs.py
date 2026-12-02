"""0.64 (a Dump frame of many issues "X 01.cbz" .. "X 72.cbz" without any year, next to several
library runs of that name holding #1-#12: they are different runs):

1. "The same issue is already in the library" + Replace only for the same run (``replace.run_verdict``): a file
   without a year is no specific dated run's issue unless the name has one run; otherwise a note without an action.
2. Years only the frame AI gave (``organizer.YEAR_AI``) to part of a frame, or far apart, neither split the frame nor
   give it a start year (``organizer.ai_years_unsure``); the frame asks the owner (run check reason "ai_years").
   The owner's own years and start year win.
3. Accepting such a file is not blocked by the duplicate gate (bytes/pages only).
Made-up names only."""

import json
from pathlib import Path

from sqlalchemy import select, text

from app import migrations
from app.api import manage
from app.db import session_scope
from app.models import AiFrameSuggestion, Comic, Library, OrganizeItem, Series
from app.services import ai_frames, organizer, run_check
from app.services.library import assign_series
from app.services.replace import (
    replacement_candidate,
    replacement_check,
    replacement_index,
)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

MISSING = {5, 18, 27, 34, 39}  # 67 of #1-#72
AI_YEARS = {**{n: 1994 for n in range(43, 53)}, **{n: 1995 for n in range(53, 61)},
            **{n: 1996 for n in range(61, 69)}, **{n: 1997 for n in range(69, 73)}}


def _lib(db) -> Library:
    return db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))


def _run(db, lib, name, year, numbers):
    for n in numbers:
        comic = import_file(db, make_cbz(Path(lib.path) / name / f"{name} {n:03d} ({year}).cbz"))
        comic.series_name, comic.format, comic.number, comic.number_value = name, "issue", str(n), float(n)
        comic.year, comic.volume, comic.language, comic.series_id = year, None, "en", None
        assign_series(db, comic, lib)
        db.flush()
    return db.scalar(select(Series).where(Series.library_id == lib.id, Series.year == year,
                                          Series.key.like(name.lower() + "%")))


def _setup(db, libs, name, runs=((2022, range(1, 13)), (2019, range(1, 8)), (2007, range(1, 4)))):  # noqa: F811
    lib = _lib(db)
    made = {year: _run(db, lib, name, year, numbers) for year, numbers in runs}
    dump = []
    for n in range(1, 73):
        if n in MISSING:
            continue
        comic = import_file(db, make_cbz(libs / "Dump" / name / f"{name} {n:02d}.cbz"))
        assert comic.year is None and comic.number_value == n
        comic.format, comic.language = "issue", "en"
        dump.append(comic)
    items = [organizer.propose(db, c) for c in dump]
    db.flush()
    return lib, made, dump, items


def _groups(db, comics):
    rows = [(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)), c) for c in comics]
    return organizer.dump_group_keys(db, rows)


def _ai_years(db, items):
    for it in items:
        n = int(float(it.number))
        if n in AI_YEARS:
            organizer.update_item(db, it, {"year": AI_YEARS[n]}, propagate=False, ai={"year"})
    db.flush()


def test_a_yearless_issue_is_no_replacement_of_one_of_several_runs(libs):  # noqa: F811
    with session_scope() as db:
        _, made, dump, items = _setup(db, libs, "Ghrda")
        assert len(made) == 3 and len({s.id for s in made.values()}) == 3
        g = _groups(db, dump)
        index = replacement_index(db)
        by_n = {int(c.number_value): (it, c) for it, c in zip(items, dump)}
        it1, c1 = by_n[1]
        assert replacement_candidate(db, c1, index, item=it1, group=g[c1.id]) is None
        twin, others = replacement_check(db, c1, index, item=it1, group=g[c1.id])
        assert twin is None and {o.series_id for o in others} == {s.id for s in made.values()}
        entry = manage._item_dict(it1, c1, db, g[c1.id], index)
        assert entry["replace_candidate"] is None
        assert sorted(o["run_year"] for o in entry["other_run_issues"]) == [2007, 2019, 2022]
        it10, c10 = by_n[10]  # only the 2022 run holds #10: still another run maybe, no Replace
        entry = manage._item_dict(it10, c10, db, g[c10.id], index)
        assert entry["replace_candidate"] is None and [o["run_year"] for o in entry["other_run_issues"]] == [2022]
        it50, c50 = by_n[50]
        entry = manage._item_dict(it50, c50, db, g[c50.id], index)
        assert entry["replace_candidate"] is None and entry["other_run_issues"] == []
        # the same without the index (one file)
        assert replacement_check(db, c1, item=it1, group=g[c1.id])[0] is None


def test_the_same_run_still_offers_replace(libs):  # noqa: F811
    with session_scope() as db:
        lib = _lib(db)
        r2019 = _run(db, lib, "Ghrdb", 2019, range(1, 4))
        _run(db, lib, "Ghrdb", 2007, range(1, 4))
        dated = import_file(db, make_cbz(libs / "Dump" / "Ghrdb 003 (2019) (scan).cbz"))  # its own year: that run
        dated.format, dated.language = "issue", "en"
        item = organizer.propose(db, dated)
        db.flush()
        g = _groups(db, [dated])
        twin = replacement_candidate(db, dated, replacement_index(db), item=item, group=g[dated.id])
        assert twin is not None and twin.series_id == r2019.id
        # the owner typed the year of another run: no Replace, no note (another issue)
        plain = import_file(db, make_cbz(libs / "Dump" / "Ghrdb 03.cbz"))
        plain.format, plain.language = "issue", "en"
        pitem = organizer.propose(db, plain)
        organizer.update_item(db, pitem, {"year": 2007}, propagate=False)
        assert organizer.own_year(pitem, plain) == 2007
        twin, others = replacement_check(db, plain, replacement_index(db), item=pitem)
        assert twin is not None and twin.year == 2007  # the owner's year names the 2007 run's #3
        # the owner's start year names the run
        organizer.update_item(db, pitem, {"year": None, "run_year": 2019}, propagate=False)
        twin, _ = replacement_check(db, plain, replacement_index(db), item=pitem)
        assert twin is not None and twin.series_id == r2019.id
        # one run of the name: a yearless file is its issue (as before)
        solo = _run(db, lib, "Ghrdsolo", 2020, [1])
        alone = import_file(db, make_cbz(libs / "Dump" / "Ghrdsolo 01.cbz"))
        alone.format, alone.language = "issue", "en"
        db.flush()
        assert replacement_candidate(db, alone, replacement_index(db)).series_id == solo.id


def test_ai_only_years_do_not_make_a_new_run_and_ask_the_owner(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _, made, dump, items = _setup(db, libs, "Ghrdc")
        before = _groups(db, dump)
        assert len(set(before.values())) == 1
        _ai_years(db, items)
        it43 = next(it for it in items if it.number == "43")
        assert organizer.YEAR_AI in it43.edited_json and "year" in it43.edited_json
        assert organizer.ai_only_year(it43, it43.comic) and organizer.own_year(it43, it43.comic) is None
        members = [(it, c) for it, c in zip(items, dump)]
        assert organizer.ai_years_unsure(members)
        g = _groups(db, dump)
        assert len(set(g.values())) == 1  # one frame, not split by the AI's years
        label = organizer.run_label(next(iter(g.values())))
        assert label == "" and not label.startswith("y")  # no "New series: X (1994)"
        entry = manage._item_dict(it43, it43.comic, db, g[it43.comic_id], replacement_index(db))
        assert entry["new_run_year"] is None and entry["replace_candidate"] is None
        kinds = run_check._kinds(db)
        info = run_check.frame_info(members, kinds)
        assert "ai_years" in info["reasons"] and run_check.owner_only(info["reasons"])
        # the accept asks the owner first, even with the background check switched off
        monkeypatch.setattr(run_check, "available", lambda db: False)
        db.commit()
        assert run_check.unchecked_frames(db, [it.id for it in items]) == [next(iter(g.values()))]
        # the owner's start year settles it: one run of 1973, nothing to ask
        for it in items:
            organizer.update_item(db, it, {"run_year": 1973}, propagate=False)
        db.flush()
        assert run_check.frame_info(members, kinds)["reasons"] == []
        g = _groups(db, dump)
        assert {organizer.run_label(k) for k in g.values()} == {"y1973"}
        db.commit()
        assert run_check.unchecked_frames(db, [it.id for it in items]) == []


def test_owner_years_and_consistent_ai_years_keep_todays_runs(libs):  # noqa: F811
    with session_scope() as db:
        _, _, dump, items = _setup(db, libs, "Ghrdd", runs=((2022, range(1, 3)),))
        for it in items:  # the owner typed the years himself: they decide, as before
            n = int(float(it.number))
            if n in AI_YEARS:
                organizer.update_item(db, it, {"year": AI_YEARS[n]}, propagate=False)
        members = list(zip(items, dump))
        assert not organizer.ai_years_unsure(members)
        assert "y1994" in {organizer.run_label(k) for k in _groups(db, dump).values()}
        # the owner's hand edit of an AI year drops the AI mark
        organizer.update_item(db, items[0], {"year": 1990}, propagate=False, ai={"year"})
        assert organizer.YEAR_AI in items[0].edited_json
        organizer.update_item(db, items[0], {"year": 1973}, propagate=False)
        assert organizer.YEAR_AI not in items[0].edited_json
    with session_scope() as db:  # every file got a year from the AI, close together: they place the run as before
        lib = _lib(db)
        dump = []
        for n in range(1, 6):
            comic = import_file(db, make_cbz(libs / "Dump" / "Ghrde" / f"Ghrde {n:02d}.cbz"))
            comic.format, comic.language = "issue", "en"
            dump.append(comic)
        items = [organizer.propose(db, c) for c in dump]
        for it, year in zip(items, (2012, 2012, 2013, 2013, 2014)):
            organizer.update_item(db, it, {"year": year}, propagate=False, ai={"year"})
        db.flush()
        assert lib is not None and not organizer.ai_years_unsure(list(zip(items, dump)))
        assert {organizer.run_label(k) for k in _groups(db, dump).values()} == {"y2012"}


def test_accepting_another_run_is_not_blocked_by_the_duplicate_gate(libs):  # noqa: F811
    with session_scope() as db:
        _, made, dump, items = _setup(db, libs, "Ghrdf", runs=((2019, range(1, 3)), (2007, range(1, 3))))
        item_id = next(it.id for it in items if it.number == "1")
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert organizer.library_match(db, item.comic, full=True) is None  # other bytes and pages
        from app.services import run_match

        run_match.refresh(db, item, item.comic)  # no year and two runs: the matcher asks, the user picks one
        run_match.set_choice(db, item, run_match.card(db, item)["candidates"][0]["choice"])
        organizer.apply_item(db, item)  # no DuplicateFileError
        assert item.status == "applied" and not db.get(Comic, item.comic_id).library.is_dump


def test_an_applied_ai_answer_marks_its_years_and_the_migration_marks_old_ones(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_frames, "is_fresh", lambda db, row: True)
    with session_scope() as db:
        _, _, dump, items = _setup(db, libs, "Ghrdg", runs=((2019, range(1, 3)),))
        chosen = [it for it in items if it.number in ("43", "44", "45")]
        files = {str(it.id): {"number": it.number, "year": 1994} for it in chosen}
        row = AiFrameSuggestion(frame_key="x", item_ids_json=json.dumps([it.id for it in chosen]), fingerprint="x",
                                status="ready", payload_json=json.dumps({"series": "Ghrdg", "files": files}))
        db.add(row)
        db.commit()
        rid, ids = row.id, [it.id for it in chosen]
        typed = {"files": {str(ids[2]): {"year": 1995}}}  # the owner typed one year over the AI's
        manage.apply_frame_answer(db, db.get(AiFrameSuggestion, rid), frame=False, item_ids=ids, edits=typed,
                                  by="owner")
    with session_scope() as db:
        marks = [organizer.YEAR_AI in db.get(OrganizeItem, i).edited_json for i in ids]
        assert marks == [True, True, False] and db.get(OrganizeItem, ids[2]).year == 1995
        # a proposal of an earlier version: the AI's year without the mark gets it once, an owner's typed one not
        for i in ids:
            item = db.get(OrganizeItem, i)
            item.edited_json = json.dumps(sorted(set(json.loads(item.edited_json)) - {organizer.YEAR_AI}))
        payload = json.loads(db.get(AiFrameSuggestion, rid).payload_json)
        assert payload["_accepted"]["owner_edited"] == [f"{ids[2]}.year"]
        db.commit()
        migrations._ai_years(db.connection())
        db.commit()
        rows = dict(db.execute(text("SELECT id, edited_json FROM organize_items WHERE id IN (:a, :b, :c)"),
                               {"a": ids[0], "b": ids[1], "c": ids[2]}).all())
        assert [organizer.YEAR_AI in rows[i] for i in ids] == [True, True, False]
        migrations._ai_years(db.connection())  # a no-op the second time


def test_cover_comparison_and_a_far_cover_downgrades_replace(libs):  # noqa: F811
    from app.services import replace

    with session_scope() as db:
        lib = _lib(db)
        solo = _run(db, lib, "Ghrdh", 2020, [1])
        twin = db.scalar(select(Comic).where(Comic.series_id == solo.id))
        dump = import_file(db, make_cbz(libs / "Dump" / "Ghrdh 01.cbz"))
        dump.format, dump.language = "issue", "en"
        item = organizer.propose(db, dump)
        db.flush()
        twin.cover_hash, dump.cover_hash = "0" * 16, "0" * 15 + "7"  # 3 bits apart: a rescan of one cover
        assert replace.cover_compare(dump, twin) == {"verdict": "similar", "distance": 3}
        entry = manage._item_dict(item, dump, db, None, replacement_index(db))
        rc = entry["replace_candidate"]
        assert rc["id"] == twin.id and rc["covers"] == {"verdict": "similar", "distance": 3}
        assert rc["cover_url"].startswith(f"/api/comics/{twin.id}/cover") and rc["page_count"] == twin.page_count
        dump.cover_hash = "00000000000fffff"  # 20 bits: different, still the only run's issue (a variant maybe)
        assert replace.cover_compare(dump, twin)["verdict"] == "different"
        assert replacement_candidate(db, dump, replacement_index(db)).id == twin.id
        dump.cover_hash = "000000ffffffffff"  # 40 bits: other artwork altogether: a note, no Replace
        twin_found, others = replacement_check(db, dump, replacement_index(db))
        assert twin_found is None and [o.id for o in others] == [twin.id]
        entry = manage._item_dict(item, dump, db, None, replacement_index(db))
        assert entry["replace_candidate"] is None and entry["other_run_issues"][0]["covers"]["verdict"] == "different"
        dump.cover_hash = None  # no hash: no guess
        assert replace.cover_compare(dump, twin) == {"verdict": "unknown", "distance": None}
        dump.content_hash, twin.content_hash = "c" * 64, "c" * 64
        assert replace.cover_compare(dump, twin)["verdict"] == "identical"


def test_ai_only_year_reads_the_as_library_stand_in():
    """0.64.1 (a "No Dump proposal" error): the proposal "as if it went to another
    library" (``organizer._as_library``) carries ``edited_json`` and ``ai_only_year`` never needs it to exist."""
    from types import SimpleNamespace

    from app.services import organizer

    item = SimpleNamespace(series="X", number="1", year=1995, format="issue", title=None, run_year=None,
                           edited_json='["year_ai"]')
    stand_in = organizer._as_library(item, 1)
    assert stand_in.edited_json == item.edited_json
    comic = SimpleNamespace(year=None)
    organizer.ai_only_year(stand_in, comic)  # no AttributeError
    bare = SimpleNamespace(year=1995)
    assert organizer.ai_only_year(bare, comic) is False
