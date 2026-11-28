"""0.46 (lane B), series and runs: (j) Split by runs applies the plan the owner saw, (l) one "collected only"
helper, (m) no automatic run split beside Split by runs, (p) no sidecar for a comic trashed meanwhile, (r) frame
labels and stale AI frame answers, (t) story arc lists naming another series."""

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api import library as library_api
from app.db import session_scope
from app.models import Comic, Series
from app.services import run_split
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_44_series_split import ADMIN, _series_with


# --- j) Split by runs: the POST carries the previewed groups ----------------------------------------------------------

def test_run_split_applies_only_the_plan_that_was_shown(libs):  # noqa: F811
    with session_scope() as db:
        s = _series_with(db, "Planshown", [(1, 1991)],
                         [(1, 2002, "First Light"), (2, 2003, "Last Light"), (1, 2009, "Dawn"), (2, 2009, "Dusk")])
        sid = s.id
        shown = [g["comic_ids"] for g in run_split.plan(db, s)["groups"] if not g["stays"]]
        assert len(shown) == 2
        db.commit()
    stale = [shown[0]]  # a preview from before the 2009 run arrived
    with session_scope() as db:
        with pytest.raises(HTTPException) as refused:
            library_api.series_run_split(sid, library_api.RunSplitIn(groups=stale), db=db, user=ADMIN)
        assert refused.value.status_code == 409 and refused.value.detail == run_split.CHANGED
    with session_scope() as db:  # nothing moved
        assert len(list(db.scalars(select(Comic).where(Comic.series_id == sid)))) == 5
    with session_scope() as db:
        out = library_api.series_run_split(sid, library_api.RunSplitIn(groups=[list(reversed(g)) for g in shown[::-1]]),
                                           db=db, user=ADMIN)  # order-free
        assert sorted(x["year"] for x in out["series"]) == [2002, 2009]


# --- l) one "holds single issues" test ---------------------------------------------------------------------------------

def test_every_collected_only_check_uses_one_filter(libs):  # noqa: F811
    """A trashed (or missing) single issue no longer makes a series "hold issues" for one check and not another:
    `_collected_only`, `_own_volume_run`, `own_series`, run_join and run_split agree."""
    from app.services import library, organizer, run_join
    from app.services.trash import move_to_trash
    from tests.test_v0_44_series_split import _issues

    with session_scope() as db:
        s = _series_with(db, "Onefilter", [], [(1, 2002, "Alpha"), (2, 2003, "Beta")])
        s.key, s.year, s.year_locked = "onefilter@2002", 2002, True
        _, (issue,) = _issues(db, "Onefilter", [(1, 2002, None)], into=s)
        db.flush()
        assert library.holds_issues(db, s) and library.series_with_issues(db, [s.id]) == {s.id}
        assert not library._collected_only(db, s) and not library._own_volume_run(db, s)
        assert organizer.own_series(db, s.library_id, "onefilter", 2002)[0] is None  # holds an issue: never joined
        move_to_trash(db, issue)
        db.flush()
        assert not library.holds_issues(db, s) and library.series_with_issues(db, [s.id]) == set()
        assert library._collected_only(db, s) and library._own_volume_run(db, s)
        assert organizer.own_series(db, s.library_id, "onefilter", 2002)[0].id == s.id
        s.year_locked = False
        assert run_join.plan(db, s) is None  # one run of its name only
        db.rollback()


# --- m) no automatic run split after a scan ---------------------------------------------------------------------------

def test_a_scan_leaves_an_issue_of_another_volume_to_split_by_runs(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services import comicvine
    from tests.test_v0_44_series_split import _issues, _lib

    monkeypatch.setattr(comicvine, "cached_volume_start_year", lambda db, vid: 2018 if vid == 9602 else 1991)
    with session_scope() as db:
        s, _ = _issues(db, "Noautosplit", [(n, 1991, 9601) for n in range(1, 4)])
        s.cv_volume_id = 9601
        _, (other,) = _issues(db, "Noautosplit", [(4, 1991, 9602)], into=s)
        db.commit()
        sid, oid, lib_id = s.id, other.id, _lib(db).id

    class Ctx:
        def update(self, **kw):
            pass

    jobs.HANDLERS["scan"](Ctx(), {"library_id": lib_id})
    with session_scope() as db:
        assert db.get(Comic, oid).series_id == sid  # the scan moved nothing
        moving = [g for g in run_split.plan(db, db.get(Series, sid))["groups"] if not g["stays"]]
        assert [g["comic_ids"] for g in moving] == [[oid]]  # "Split by runs" offers it to the owner


# --- p) no stray sidecar for a comic trashed while a series write ran -----------------------------------------------

def test_series_write_skips_sidecars_of_comics_trashed_meanwhile(libs):  # noqa: F811
    from pathlib import Path

    from app.services import sidecar
    from app.services.trash import move_to_trash
    from tests.test_trash_and_dump import import_file, make_cbz

    with session_scope() as db:
        kept = import_file(db, make_cbz(libs / "Comics" / "Straycar" / "Straycar 001.cbz"))
        gone = import_file(db, make_cbz(libs / "Comics" / "Straycar" / "Straycar 002.cbz"))
        db.commit()
        ids, kept_path, old = [kept.id, gone.id], Path(kept.path), Path(gone.path)
    for p in (kept_path, old):
        sidecar.sidecar_path(p).unlink(missing_ok=True)

    def work(session):
        for cid in ids:
            session.get(Comic, cid)  # loaded here (a merge's rows): stale once the trash below moves the file
        with session_scope() as other:  # a fast-lane trash job, meanwhile
            move_to_trash(other, other.get(Comic, ids[1]), commit=True)
        return {"comic_ids": list(ids)}

    with session_scope() as db:
        library_api._series_write(db, work)
    assert not old.exists() and not sidecar.sidecar_path(old).exists()  # no stray next to nothing
    assert sidecar.sidecar_path(kept_path).exists()  # the kept one got its sidecar


# --- r) one frame per new run, whatever the class; answers stored under an older label still show -------------------

def test_same_year_own_run_labels_of_two_classes_are_one_frame():
    from app.services.organizer import _one_label_per_year

    labels = {1: "o2012~5", 2: "o2012", 3: "run7", 4: "o2014", 5: "o2012-2~3", 6: "o2012~8", 7: "", 8: "y2001"}
    assert _one_label_per_year(labels) == {1: "o2012~5.8", 2: "o2012~5.8", 3: "run7", 4: "o2014", 5: "o2012-2~3",
                                           6: "o2012~5.8", 7: "", 8: "y2001"}


def test_an_answer_stored_under_an_older_run_label_still_shows(libs):  # noqa: F811
    import json

    from app.models import AiFrameSuggestion
    from app.services import ai_frames, organizer
    from tests.test_trash_and_dump import import_file, make_cbz

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / "Oldlabel Saga v01 (2012).cbz"))
        item = organizer.propose(db, comic)
        db.commit()
        members = ai_frames.members_of(db, [item.id])
        key = ai_frames.frame_key(db, members)
        parts = key.split("|")
        parts[4] = parts[4] + "~99"  # as if the library's runs were different when the AI answered
        old = "|".join(parts)
        row = AiFrameSuggestion(frame_key=old, item_ids_json=json.dumps([item.id]),
                                fingerprint=ai_frames.fingerprint(old, members), status="ready",
                                payload_json=json.dumps({"series": "Oldlabel Saga"}))
        db.add(row)
        db.commit()
        assert ai_frames.same_frame(key, old) and not ai_frames.same_frame(key, old.replace("oldlabelsaga", "x"))
        listed = [a for a in ai_frames.listing(db) if a["id"] == row.id]
        assert listed and listed[0]["frame_key"] == key  # the Dump page matches its frame by the key it has now
        item.series = "Something Else"  # the proposals changed: stale, as before
        db.commit()
        assert not ai_frames.is_fresh(db, db.get(AiFrameSuggestion, row.id))


# --- t) a story arc's list naming another series is not this series' coverage ---------------------------------------

def test_a_story_arc_series_does_not_count_the_comic_series_it_lists():
    import json

    from app.services.coverage import series_coverage
    from app.services.story_arc import parse_list

    ranges = parse_list("Saga (2012) #19-24\nSaga (2012) #25-30\nAfterword by the authors\n")

    def arc(series_name: str) -> Comic:
        return Comic(id=4601, file_name="Saga - The War Story Arc (2014).cbz", format="story_arc", number=None,
                     number_value=None, language="en", collected_json=json.dumps(ranges), collected_status="manual",
                     series_name=series_name)

    own = series_coverage("Saga - The War Story Arc", [arc("Saga - The War Story Arc")])
    assert own["editions"][0]["ranges"] == [] and own["editions"][0]["covers"] == []
    assert not [n for n in own["numbers"] if n["status"] == "missing"]  # was: #1-18 (and 19-30) "missing"
    issue = Comic(id=4602, file_name="Saga 001 (2012).cbz", format="issue", number="1", number_value=1.0,
                  language="en", series_name="Saga")
    inside = series_coverage("Saga", [issue, arc("Saga")])  # filed in the comic series itself: it counts
    assert inside["editions"][0]["covers"][:2] == ["19", "20"]
