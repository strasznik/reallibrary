"""A series is a run (services/run_match.py): the Dump proposal carries the matcher's answer, the accept files an
edition into the run it reprints under the run's name and keeps its line name, an uncertain answer waits for the
user's pick, a run the file cannot belong to needs "accept anyway", and a rescan never takes the file out again."""

import json

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, CvCache, OrganizeItem, Series
from app.services import organizer, run_match
from app.services.library import assign_series
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib, _dump_tpbs, _library_issues


def _run(db, name: str, start: int, numbers=(1, 2, 3), writer: str = "Ann Writer") -> Series:
    """A library run of single issues, known by its ComicVine-less start year and its writer."""
    issues = _library_issues(db, name, [(str(n), start + (n - 1) // 12, "issue") for n in numbers])
    for c in issues:
        c.creators_json = json.dumps({"writer": [writer]})
    homes = {c.series_id for c in issues}
    if len(homes) > 1:  # (the old rules may split a new name's first issues: one run here)
        keep = db.get(Series, issues[0].series_id)
        for c in issues:
            c.series_id = keep.id
    series = db.get(Series, issues[0].series_id)
    series.run_start, series.run_source, series.year = start, "list", start
    db.flush()
    return series


def _edition(db, libs, name: str, title: str, number: str, year: int, *, first=None, last=None, run_year=None,  # noqa: F811
             writer: str = "Ann Writer", head: str | None = None) -> OrganizeItem:
    comic = _dump_tpbs(db, libs, name, [(title, number, year)])[0]
    comic.creators_json = json.dumps({"writer": [writer]})
    if first is not None:
        comic.collected_json = json.dumps([{"title": head or name.split(" by ")[0], "start": str(first),
                                            "end": str(last), "year": run_year}])
        comic.collected_status = "found"
    organizer.propose(db, comic)
    db.flush()
    return db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))


def test_a_decided_edition_joins_its_run_and_keeps_its_line(libs):  # noqa: F811
    with session_scope() as db:
        old = _run(db, "Rmhero", 1998, writer="Old Writer")
        new = _run(db, "Rmhero", 2011)
        assert old.id != new.id
        item = _edition(db, libs, "Rmhero by Ann Writer", "v01 - First Light", "1", 2012, first=1, last=6,
                        run_year=2011)
        card = run_match.card(db, item)
        assert card["action"] == "join" and not card["uncertain"]
        assert card["target"] == {"series_id": new.id, "name": "Rmhero", "year": 2011, "count": 3, "new": False}
        assert card["line"] == "Rmhero by Ann Writer" and any("2011" in r for r in card["reasons"])
        assert organizer.accept_target(db, item, item.comic) == ("series", new.id)
        assert "/Rmhero/" in item.dest_path  # the run's folder, not a folder of the line
        organizer.apply_item(db, item, allow_duplicate=True)
        comic = db.get(Comic, item.comic_id)
        assert comic.series_id == new.id and comic.series_name == "Rmhero"
        assert comic.edition_line == "Rmhero by Ann Writer"
        new_id, comic_id = new.id, comic.id
    with session_scope() as db:  # a rescan reads the file's own series name again: it stays in its run
        comic = db.get(Comic, comic_id)
        comic.series_name = "Rmhero by Ann Writer"
        assign_series(db, comic, _comics_lib(db))
        assert comic.series_id == new_id and comic.series_name == "Rmhero"
        assert db.scalar(select(Series.id).where(Series.key.like("rmherobyannwriter%"))) is None


def test_a_run_the_library_has_no_series_of_is_started(libs):  # noqa: F811
    with session_scope() as db:
        modern = _run(db, "Rmnewrun", 2019)
        item = _edition(db, libs, "Rmnewrun", "Omnibus v01", "1", 2023, first=1, last=41, run_year=1964,
                        writer="Old Writer")
        card = run_match.card(db, item)
        assert card["target"] == {"series_id": None, "name": "Rmnewrun", "year": 1964, "count": 0, "new": True}
        organizer.apply_item(db, item, allow_duplicate=True)
        series = db.get(Series, db.get(Comic, item.comic_id).series_id)
        assert series.id != modern.id and (series.year, series.run_start, series.run_source) == (1964, 1964, "list")
        assert modern.year == 2019  # nobody's start year moved


def test_an_uncertain_answer_waits_for_the_pick(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        a = _run(db, "Rmask", 2011, numbers=(1, 2), writer="First Writer")
        b = _run(db, "Rmask", 2014, numbers=(1, 2), writer="Second Writer")
        a_id, b_id = a.id, b.id
        item = _edition(db, libs, "Rmask", "v02 - Middle", "2", 2016, first=7, last=12, writer="Third Writer")
        item_id = item.id
        card = run_match.card(db, item)
        assert card["action"] == "abstain" and card["uncertain"] and card["target"] is None
        assert {c["choice"] for c in card["candidates"]} == {f"s:{a_id}", f"s:{b_id}"}
        with pytest.raises(ValueError, match="choose the series"):
            organizer.apply_item(db, item, allow_duplicate=True)
    client = _admin_client(app)
    row = next(i for i in client.get("/api/dump").json()["items"] if i["id"] == item_id)
    assert row["match"]["uncertain"] and len(row["match"]["candidates"]) == 2
    # an accept never files it blind: it is left out and counted
    assert client.post("/api/dump/apply", json={"item_ids": [item_id]}, headers=H).json() == {"queued": 0, "uncertain": 1}
    assert client.patch(f"/api/dump/items/{item_id}", json={"run_choice": "x"}, headers=H).status_code in (400, 422)
    assert client.patch(f"/api/dump/items/{item_id}", json={"run_choice": f"s:{b_id}"}, headers=H).status_code == 200
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        card = run_match.card(db, item)
        assert not card["uncertain"] and card["choice"] == f"s:{b_id}" and card["target"]["series_id"] == b_id
        organizer.apply_item(db, item, allow_duplicate=True)
        assert db.get(Comic, item.comic_id).series_id == b_id


def test_a_pending_collected_list_with_several_runs_asks(libs):  # noqa: F811
    with session_scope() as db:
        _run(db, "Rmpend", 2011)
        _run(db, "Rmpend", 2014)
        comic = _dump_tpbs(db, libs, "Rmpend", [("v01 - Start", "1", 2015)])[0]
        comic.collected_status = "pending"
        organizer.propose(db, comic)
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
        card = run_match.card(db, item)
        assert card["uncertain"] and card["reasons"][-1] == "its collected list has not been read yet"


def test_one_known_run_files_as_before_and_other_kinds_have_no_runs(libs):  # noqa: F811
    with session_scope() as db:
        home = _run(db, "Rmsingle", 2015)
        item = _edition(db, libs, "Rmsingle", "v01 - Start", "1", 2016)
        card = run_match.card(db, item)
        assert card["action"] == "join" and card["target"] is None and not card["uncertain"]  # the old rules file it
        assert run_match.stored_target(item) is None
        organizer.apply_item(db, item, allow_duplicate=True)
        assert db.get(Comic, item.comic_id).series_id == home.id
        annual = _dump_tpbs(db, libs, "Rmsingle Annual", [("001", "1", 2016)])[0]
        annual.format = "issue"
        organizer.propose(db, annual)
        assert run_match.card(db, db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == annual.id))) is None


def test_the_accept_check_stops_a_run_the_file_cannot_belong_to(libs):  # noqa: F811
    with session_scope() as db:
        later = _run(db, "Rmcheck", 2019)
        item = _edition(db, libs, "Rmcheck", "v01 - Before", "1", 2016, first=1, last=6)
        # the user picks the 2019 run for a book printed in 2016
        run_match.set_choice(db, item, f"s:{later.id}")
        run_match.refresh(db, item, item.comic)
        card = run_match.card(db, item)
        assert card["check"]["level"] == "impossible" and "2019" in card["check"]["reasons"][0]
        with pytest.raises(run_match.RunMismatch):
            organizer.apply_item(db, item, allow_duplicate=True)
        organizer.apply_item(db, item, allow_duplicate=True, allow_mismatch=True)  # "accept anyway"
        assert db.get(Comic, item.comic_id).series_id == later.id


def test_a_warning_when_the_same_issues_are_by_other_writers(libs):  # noqa: F811
    with session_scope() as db:
        home = _run(db, "Rmwarn", 2019, numbers=range(1, 13), writer="New Writer")
        item = _edition(db, libs, "Rmwarn", "Omnibus v01", "1", 2022, first=1, last=12, writer="Old Writer")
        run_match.set_choice(db, item, f"s:{home.id}")
        run_match.refresh(db, item, item.comic)
        check = run_match.card(db, item)["check"]
        assert check["level"] == "warning" and "other writers" in " ".join(check["reasons"])
        organizer.apply_item(db, item, allow_duplicate=True)  # a warning never blocks


def test_the_catalogue_reads_cached_volumes_only(libs):  # noqa: F811
    with session_scope() as db:
        db.add(CvCache(key="search?query=Rmcat&resources=volume", payload=json.dumps([
            {"id": 990001, "name": "Rmcat", "start_year": "1964", "count_of_issues": 380, "publisher": {"name": "Example"}},
            {"id": 990002, "name": "Rmcat", "start_year": "2012", "count_of_issues": 1, "publisher": {"name": "Example"}}])))
        db.flush()
        run_match.forget_catalogue()
        cat = run_match.catalogue(db)
        assert cat[990001] == {"name": "Rmcat", "start_year": 1964, "count_of_issues": 380, "publisher": "Example"}
        modern = _run(db, "Rmcat", 2019)
        item = _edition(db, libs, "Rmcat", "Omnibus v05", "5", 2024, first=150, last=180, writer="Old Writer")
        card = run_match.card(db, item)  # #180 is beyond a 2019 run printed by 2024: only the listed 1964 run fits
        assert card["target"] is None or card["target"]["series_id"] != modern.id
        assert 1964 in {c["run"] for c in card["candidates"]}
    run_match.forget_catalogue()


def test_masterworks_follow_the_run_and_epic_lines_stay_series():
    from app.services import series_match as M

    assert M.line_of("Marvel Masterworks: Example Hero").head == M.line_of("Example Hero").head
    assert M.head_title("Example Hero Masterworks") == "Example Hero"
    assert M.line_of("Example Hero Epic Collection").head != M.line_of("Example Hero").head


def test_volumes_named_like_the_file_pick_the_run_and_the_candidate_files_open(libs):  # noqa: F811
    """An omnibus whose earlier volumes of the same name sit in one run joins that run; a candidate series lists its
    files for the card (GET /dump/run-files/{id})."""
    from pathlib import Path

    from app.main import app
    from tests.test_trash_and_dump import import_file, make_cbz

    with session_scope() as db:
        a = _run(db, "Rmomni", 2011, numbers=(1, 2), writer="First Writer")
        b = _run(db, "Rmomni", 2014, numbers=(1, 2), writer="Second Writer")
        a_id, b_id = a.id, b.id
        lib = _comics_lib(db)
        for n in (1, 2):
            c = import_file(db, make_cbz(Path(lib.path) / "Rmomni" / f"Rmomni Omnibus v0{n} (2020).cbz"))
            c.series_name, c.format, c.year, c.language = "Rmomni", "omnibus", 2020, "en"
            c.number, c.number_value, c.series_id = str(n), float(n), a_id
        db.flush()
        comic = import_file(db, make_cbz(libs / "Dump" / "Rmomni Omnibus v03 (2022).cbz"))
        comic.series_name, comic.format, comic.year, comic.language = "Rmomni", "omnibus", 2022, "en"
        comic.number, comic.number_value = "3", 3.0
        comic.creators_json = json.dumps({"writer": ["Third Writer"]})
        organizer.propose(db, comic)
        db.flush()
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
        # an answer stored before the rule ("several runs fit"): asked again once at start
        run_match._store(item, {"decision": {"action": "abstain", "series_id": None, "run": None, "strength": "none",
                                             "reasons": ["several runs fit about as well"], "candidates": [
                                                 {"run": 2011, "series_id": a_id, "score": 0},
                                                 {"run": 2014, "series_id": b_id, "score": -1}]}})
        assert run_match.uncertain(item)
        assert run_match.refresh_uncertain(db) >= 1
        card = run_match.card(db, item)
        assert not card["uncertain"] and card["target"]["series_id"] == a_id
        assert card["reasons"] == ["it already holds Omnibus v01, v02 of the same name"]
    client = _admin_client(app)
    files = client.get(f"/api/dump/run-files/{a_id}", headers=H).json()
    assert files["series_id"] == a_id and files["total"] == 4
    assert [f["format"] for f in files["files"]] == ["issue", "issue", "omnibus", "omnibus"]
    assert files["files"][-1]["file_name"] == "Rmomni Omnibus v02 (2020).cbz"
    assert client.get("/api/dump/run-files/999999", headers=H).status_code == 404
    assert b_id != a_id
