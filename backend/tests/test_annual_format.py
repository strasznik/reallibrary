"""1.7: the annual format. An annual is a format of its own (not a special, not a regular issue): read from the file
name ("Annual", not the plural "Annuals" of a collection, not a word in brackets, not a numbered volume), ComicInfo
<Format> and a ComicVine volume name; its own numbering (no gap of the regular issues), counted only in a series of
annuals; the comics stored before get it at start, with an Undo."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api.common import series_order
from app.db import session_scope
from app.models import FMT_ANNUAL, KIND_FORMATS, Comic, OrganizeItem
from app.services import annual_formats, organizer
from app.services.coverage import series_coverage
from app.services.filename_parser import parse_filename, special_hint
from app.services.formats import detect_format, format_class
from app.services.library import assign_series, lock, locked_fields
from app.services.missing import missing_numbers
from app.services.sidecar import sidecar_path
from app.services.variants import drop_guess
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


@pytest.mark.parametrize("name, series, number, hint", [
    ("Night Owl Annual 001 (1976) (Digital) (Group-Empire).cbz", "Night Owl Annual", "1", "annual"),
    ("Night Owl Annual 1978 (c2c).cbz", "Night Owl Annual", None, "annual"),
    ("Night Owl Annual [2026] 001 (2026) (digital).cbr", "Night Owl Annual", "1", "annual"),
    ("Night Owl Annuals v01.cbz", "Night Owl Annuals", "1", None),  # a collection of annuals: a volume
    ("Moon Rabbit #04a (Small Press Annual #01).cbr", "Moon Rabbit", "4a", None),  # a note in brackets
    ("Night Owl Annual TPB (2010).cbz", "Night Owl Annual", None, "tpb"),  # the other word says more
    ("Night Owl 001 (2001).cbz", "Night Owl", "1", None),
])
def test_the_file_name_says_annual_and_keeps_it_in_the_series_name(name, series, number, hint):
    parsed = parse_filename(name)
    assert (parsed.series, parsed.number, parsed.format_hint) == (series, number, hint)


def test_detection_comicinfo_and_comicvine():
    assert format_class(FMT_ANNUAL) == "single"
    assert detect_format(page_count=48, filename_hint="annual", comicinfo_format=None, number="1",
                         number_kind="issue") == FMT_ANNUAL
    assert detect_format(page_count=48, filename_hint=None, comicinfo_format="Annual", number="1",
                         number_kind="issue") == FMT_ANNUAL
    assert detect_format(page_count=48, filename_hint=None, comicinfo_format=None, number="2", number_kind="issue",
                         cv_volume_name="Night Owl Annual") == FMT_ANNUAL
    assert detect_format(page_count=300, filename_hint=None, comicinfo_format=None, number="1", number_kind="vol",
                         cv_volume_name="Night Owl Annuals") == "tpb"  # the collection
    # no number: still an annual, never a one-shot
    assert detect_format(page_count=48, filename_hint="annual", comicinfo_format=None, number=None,
                         number_kind="none", cv_volume_issue_count=1) == FMT_ANNUAL
    assert FMT_ANNUAL in KIND_FORMATS["comic"] and FMT_ANNUAL not in KIND_FORMATS["manga"]


def test_an_annual_is_no_special_when_dropped_onto_a_series():
    assert not special_hint("Night Owl Annual 002 (1999).cbz")
    lib = SimpleNamespace(kind="comic")
    guess = drop_guess("Night Owl Annual 002 (1999).cbz", lib, "Night Owl")
    assert guess["format"] == FMT_ANNUAL and guess["special"] is False and guess["number"] == "2"


def _c(id, fmt, number, year=2000, cv=None):
    return SimpleNamespace(id=id, format=fmt, number=str(number), number_value=float(number), number_last=None,
                           year=year, title=None, collected_json="[]", collected_status="na", language=None,
                           file_name=f"f{id}.cbz", cv_volume_id=cv, volume=None, locked_fields_json="[]",
                           library=None, missing=False, special=False)


def _series(name):
    return SimpleNamespace(name=name, library=SimpleNamespace(kind="comic"), cv_volume_id=None, cv_issue_count=None)


def test_annuals_fill_no_gap_of_the_regular_issues():
    comics = [_c(1, "issue", 1), _c(2, "issue", 3), _c(3, "annual", 2), _c(4, "annual", 5)]
    out = missing_numbers(_series("Night Owl"), comics)
    assert [(m["format"], m["number"]) for m in out] == [("issue", "2")]  # the annuals count nothing here
    numbers = {n["n"]: n["status"] for n in series_coverage("Night Owl", comics)["numbers"]}
    assert numbers.get("2") == "missing"


def test_a_series_of_annuals_counts_its_own_gaps_but_not_by_years():
    comics = [_c(1, "annual", 1), _c(2, "annual", 4)]
    out = missing_numbers(_series("Night Owl Annual"), comics)
    assert [(m["format"], m["number"], m["label"]) for m in out] == [("annual", "2", "#2"), ("annual", "3", "#3")]
    numbers = {n["n"]: n["status"] for n in series_coverage("Night Owl Annual", comics)["numbers"]}
    assert numbers.get("2") == "missing" and numbers.get("1") != "missing"
    by_year = [_c(1, "annual", 1995, 1995), _c(2, "annual", 1998, 1998)]
    assert missing_numbers(_series("Night Owl Annual"), by_year) == []


def test_annuals_come_after_the_regular_issues():
    comics = [_c(1, "annual", 1), _c(2, "issue", 2), _c(3, "issue", 1), _c(4, "tpb", 1)]
    assert [c.id for c in series_order(comics)] == [3, 2, 1, 4]


def _library_issue(db, lib, folder, name, number, year, fmt="issue"):
    comic = import_file(db, make_cbz(Path(lib.path) / folder / name))
    comic.format, comic.number, comic.number_value, comic.year = fmt, number, float(number), year
    comic.number_kind = "issue"
    assign_series(db, comic, lib)
    db.flush()
    return comic


def test_the_start_fix_makes_named_annuals_annual_with_undo(libs):  # noqa: F811
    from app.main import _annual_formats, app

    with session_scope() as db:
        lib = _comics_lib(db)
        wrong = _library_issue(db, lib, "Fixann Owl Annual", "Fixann Owl Annual 001 (1990).cbz", "1", 1990)
        shot = _library_issue(db, lib, "Fixann Owl Annual", "Fixann Owl Annual 1991.cbz", "1991", 1991, "one_shot")
        owner = _library_issue(db, lib, "Fixann Owl Annual", "Fixann Owl Annual 002 (1992).cbz", "2", 1992)
        lock(owner, "format")  # the user said issue: never changed
        plain = _library_issue(db, lib, "Fixann Owl", "Fixann Owl 001 (1990).cbz", "1", 1990)
        note = _library_issue(db, lib, "Fixann Owl", "Fixann Owl #04a (Other Annual #01).cbz", "4", 1990)
        collection = _library_issue(db, lib, "Fixann Owl", "Fixann Owl Annuals 003 (1993).cbz", "3", 1993, "tpb")
        dump = import_file(db, make_cbz(libs / "Dump" / "Fixann Owl Annual 005 (2005).cbz"))
        item = organizer.propose(db, dump)
        item.format = "issue"  # a proposal stored before 1.7
        db.flush()
        ids = {"wrong": wrong.id, "shot": shot.id, "owner": owner.id, "plain": plain.id, "note": note.id,
               "collection": collection.id, "item": item.id, "series": wrong.series_id}
        planned = annual_formats.plan(db)
        assert sorted(r["id"] for r in planned["comics"]) == sorted([wrong.id, shot.id])
        assert [r["item_id"] for r in planned["dump"]] == [item.id]
    _annual_formats()
    with session_scope() as db:
        assert db.get(Comic, ids["wrong"]).format == FMT_ANNUAL
        assert db.get(Comic, ids["wrong"]).series_id == ids["series"]  # no series change, no file move
        assert db.get(Comic, ids["shot"]).format == FMT_ANNUAL
        assert db.get(Comic, ids["owner"]).format == "issue"
        assert db.get(Comic, ids["plain"]).format == "issue"
        assert db.get(Comic, ids["note"]).format == "issue"
        assert db.get(Comic, ids["collection"]).format == "tpb"
        assert db.get(OrganizeItem, ids["item"]).format == FMT_ANNUAL
        assert annual_formats.plan(db) == {"comics": [], "dump": []}  # nothing left for the next start
        side = sidecar_path(db.get(Comic, ids["wrong"]).path)
    assert json.loads(side.read_text())["format"] == FMT_ANNUAL  # the sidecar says annual: a rescan keeps it
    client = _admin_client(app)
    rows = client.get("/api/admin/annual-formats", headers=H).json()["items"]
    row = next(r for r in rows if r["id"] == ids["shot"])
    assert row["from"] == "one_shot" and row["format"] == FMT_ANNUAL and not row["undone"]
    res = client.post(f"/api/admin/annual-formats/{ids['shot']}/undo", headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        comic = db.get(Comic, ids["shot"])
        assert comic.format == "one_shot" and "format" in locked_fields(comic)
    _annual_formats()  # the next start leaves the user's Undo alone
    with session_scope() as db:
        assert db.get(Comic, ids["shot"]).format == "one_shot"
    again = client.post(f"/api/admin/annual-formats/{ids['shot']}/undo", headers=H)
    assert again.status_code == 404


def test_a_new_file_named_annual_is_read_as_an_annual(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Dump" / "Newann Owl Annual 003 (2003).cbz"))
        assert comic.format == FMT_ANNUAL
        assert db.scalar(select(Comic.format).where(Comic.id == comic.id)) == FMT_ANNUAL


def test_the_dump_keeps_an_annual_beside_a_series_led_by_issues_and_files_it(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        # an annual series stored as issues (the user locked one: the series lead says "issue")
        old = _library_issue(db, lib, "Dzlead Annual", "Dzlead Annual 001 (2019).cbz", "1", 2019)
        lock(old, "format")
        comic = import_file(db, make_cbz(libs / "Dump" / "Dzlead Annual 002 (2019).cbz"))
        assert comic.format == FMT_ANNUAL
        item = organizer.propose(db, comic)
        db.flush()
        assert item.format == FMT_ANNUAL and item.series == "Dzlead Annual"
        organizer.apply_item(db, item, allow_duplicate=True)
        db.flush()
        filed = db.get(Comic, comic.id)
        assert filed.format == FMT_ANNUAL and filed.series_id == old.series_id
        assert Path(filed.path).name.count("Annual") == 1


def test_new_issues_count_no_annual_as_an_owned_issue():
    from app.services.releases import owned_numbers

    mixed = [_c(1, "issue", 1), _c(2, "annual", 2)]
    assert owned_numbers(mixed, manga=False) == {1.0}
    assert owned_numbers([_c(1, "annual", 1), _c(2, "annual", 3)], manga=False) == {1.0, 3.0}
