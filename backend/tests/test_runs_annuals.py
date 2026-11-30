"""1.3: one number in years far apart is two books (annuals, reprint runs): never quality versions of one another
(services/quality.by_years), in the library and in the Dump (the proposal's year). Made-up names only."""

from app.models import Comic
from app.services import quality


def _c(cid: int, year: int | None, *, pages: int = 30, size: int = 10, fmt: str = "issue") -> Comic:
    return Comic(id=cid, file_name=f"Qx Annual {cid}.cbz", page_count=pages, file_size=size, language="en",
                 format=fmt, number_value=1.0, title=None, year=year, special=False, page_width=0, page_height=0,
                 cover_width=0, cover_height=0, book_id=None, file_role="")


def test_one_number_years_apart_is_no_version():
    a, b, c = _c(1, 1995), _c(2, 1996, pages=60), _c(3, 1998, pages=90)
    # 1995 and 1996 are one book (a cover date may run a year ahead); 1998 is another annual
    marks = quality.mark_versions([a, b, c])
    assert set(marks) == {1, 2} and marks[2]["best"] and marks[1]["lower_quality"]
    assert quality.by_years([a, c]) == [[a], [c]]
    # an undated copy joins the only group; beside two groups it is a version of none
    d = _c(4, None)
    assert quality.by_years([a, d]) == [[a, d]]
    assert quality.by_years([a, c, d]) == [[a], [c]]


def test_the_dump_compares_the_proposals_years():
    a, b = _c(1, None), _c(2, None, pages=60)
    years = {1: 1995, 2: 2001}
    assert quality.mark_versions([a, b], year=lambda m: years[m.id]) == {}
    assert quality.mark_versions([a, b])  # without years: one book


# --- annuals: every year is a series of its own -----------------------------------------------------------------------

from sqlalchemy import select  # noqa: E402

from app.db import session_scope  # noqa: E402
from app.models import Library, Series  # noqa: E402
from app.services.library import annual_year, is_annual  # noqa: E402
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: E402,F401 (fixture)


def test_is_annual_is_a_whole_word():
    assert is_annual("Qx Hero Annual") and is_annual("Qx Hero Annuals") and is_annual("Annual of Qx")
    assert not is_annual("Qx Annualized") and not is_annual(None)


def test_each_year_of_annuals_is_its_own_series(libs):  # noqa: F811
    folder = libs / "Comics" / "Qx3 Hero Annual"
    with session_scope() as db:
        a95 = import_file(db, make_cbz(folder / "Qx3 Hero Annual 001 (1995).cbz"))
        a96 = import_file(db, make_cbz(folder / "Qx3 Hero Annual 001 (1996).cbz"))
        a97 = import_file(db, make_cbz(folder / "Qx3 Hero Annual 1997.cbz"))  # numbered by its year
        again = import_file(db, make_cbz(folder / "Qx3 Hero Annual 001 (1995) (c2c).cbz"))
        assert (a95.series_name, a95.number_value, a95.year) == ("Qx3 Hero Annual", 1.0, 1995)
        assert annual_year(a97, a97.library) == 1997
        assert len({a95.series_id, a96.series_id, a97.series_id}) == 3
        assert again.series_id == a95.series_id  # the same year: the same annual (a copy)
        years = {db.get(Series, c.series_id).year for c in (a95, a96, a97)}
        assert years == {1995, 1996, 1997}
        db.rollback()


def test_a_dump_frame_of_annuals_splits_by_year(libs):  # noqa: F811
    from app.services import organizer

    with session_scope() as db:
        files = [import_file(db, make_cbz(libs / "Dump" / "Qx4" / f"Qx4 Hero Annual 001 ({y}).cbz"))
                 for y in (1995, 1996)]
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        members = []
        for c in files:
            item = organizer.propose(db, c)
            item.library_id = lib.id
            members.append((item, c))
        runs = organizer._dump_runs(db, members)
        assert runs[files[0].id] != runs[files[1].id]
        db.rollback()


# --- collected editions: the card's reprint range, issues they hold are not missing ---------------------------------

def test_issues_an_owned_omnibus_reprints_are_not_missing():
    import json as _json

    from app.models import Series as S
    from app.services.coverage import reprints
    from app.services.missing import missing_numbers

    series = S(id=1, name="Qx5 Hero", key="qx5hero")
    issues = [Comic(id=10 + n, format="issue", number=str(n), number_value=float(n), language="en", series_id=1,
                    missing=False, cv_volume_id=None) for n in (1, 2, 9)]
    omnibus = Comic(id=50, format="omnibus", number="7", number_value=7.0, language="en", series_id=1, missing=False,
                    collected_json=_json.dumps([{"title": "Qx5 Hero", "start": "3", "end": "6", "label": "x"}]),
                    cv_volume_id=None)
    out = missing_numbers(series, issues + [omnibus])
    covered = [m for m in out if m["source"] == "collected"]
    assert covered == [{**covered[0], "first": 3, "last": 6, "label": "#3–6", "in_format": "omnibus", "in_number": "7"}]
    gaps = sorted(m["number_value"] for m in out if m["format"] == "issue" and m["source"] == "gap")
    assert gaps == [7.0, 8.0]  # 3-6 are in the omnibus
    assert reprints(omnibus, "Qx5 Hero") == "#3–6"
    assert reprints(issues[0], "Qx5 Hero") is None
    # an omnibus in another language holds none of this run's issues
    omnibus.language = "pl"
    assert not [m for m in missing_numbers(series, issues + [omnibus]) if m["source"] == "collected"]


# --- collected editions join the run they reprint ---------------------------------------------------------------------

def _series(db, lib, name, key, year):
    s = Series(library_id=lib.id, name=name, key=key, year=year)
    db.add(s)
    db.flush()
    return s


def _issue(db, lib, s, n, year):
    c = Comic(path=f"/nowhere/qx6/{s.key}-{n}-{year}.cbz", library_id=lib.id, file_name=f"{s.key}-{n}.cbz", file_ext="cbz",
              series_id=s.id, series_name=s.name, format="issue", number=str(n), number_value=float(n), year=year)
    db.add(c)
    db.flush()
    return c


def test_a_collected_edition_joins_the_run_it_reprints(libs):  # noqa: F811
    import json as _json

    from app.services.library import _pick_run, _reprinted_run

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        old = _series(db, lib, "Qx6 Hero", "qx6hero", 1988)
        new = _series(db, lib, "Qx6 Hero", "qx6hero@2016", 2016)
        for n in (1, 2, 3):
            _issue(db, lib, old, n, 1988)
        for n in (20, 21):
            _issue(db, lib, new, n, 2017)
        omni = Comic(path="/nowhere/qx6/omni.cbz", library_id=lib.id, file_name="omni.cbz", file_ext="cbz",
                     series_name="Qx6 Hero", format="omnibus", number="7", number_value=7.0, year=2024,
                     collected_json=_json.dumps([{"title": "Qx6 Hero", "start": "18", "end": "23"}]))
        db.add(omni)
        db.flush()
        # by the issue numbers it collects: the 2016 run (never simply the run that started first)
        assert _pick_run(db, omni, lib, "qx6hero") == new
        # by the year its list names
        omni.collected_json = _json.dumps([{"title": "Qx6 Hero", "start": "1", "end": "6", "year": 1988}])
        assert _reprinted_run(db, omni, [old, new]) == old
        # a year no run of the library has: no guess by numbers
        omni.collected_json = _json.dumps([{"title": "Qx6 Hero", "start": "1", "end": "3", "year": 2030}])
        assert _reprinted_run(db, omni, [old, new]) is None
        # numbers of issues decades older than the edition, or of a run begun after it, are no evidence
        omni.collected_json = _json.dumps([{"title": "Qx6 Hero", "start": "1", "end": "3"}])
        assert _reprinted_run(db, omni, [old, new]) is None  # the 1988 issues, for an edition of 2024
        omni.year = 1989
        assert _reprinted_run(db, omni, [old, new]) == old
        omni.collected_json = _json.dumps([{"title": "Qx6 Hero", "start": "20", "end": "21"}])
        assert _reprinted_run(db, omni, [old, new]) is None  # the 2016 run began after a 1989 edition
        omni.year = 2024
        # no evidence: the latest run begun by the edition's year
        omni.collected_json = "[]"
        assert _pick_run(db, omni, lib, "qx6hero") == new
        omni.year = 1990
        assert _pick_run(db, omni, lib, "qx6hero") == old
        db.rollback()


def test_an_ai_run_of_collected_editions_joins_its_issues():
    from app.services.run_info import start_and_info

    # the AI says the run started 1995; its TPBs came out 2008-2010: the run keeps 1995 (the issues' series)
    assert start_and_info(1995, ["tpb", "tpb"], [2008, 2010]) == (1995, None)
    assert start_and_info(None, ["tpb"], [2008]) == (2008, None)


def test_own_series_is_the_issues_run_of_that_year(libs):  # noqa: F811
    from app.services.organizer import own_series

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        run = _series(db, lib, "Qx7 Hero", "qx7hero@1995", 1995)
        _issue(db, lib, run, 1, 1995)
        tpb = Comic(path="/nowhere/qx7/tpb.cbz", library_id=lib.id, file_name="tpb.cbz", file_ext="cbz",
                    series_name="Qx7 Hero", format="tpb", year=2004,
                    collected_json='[{"title": "Qx7 Hero", "start": "1", "end": "6", "year": 1995}]')
        assert own_series(db, lib.id, "qx7hero", 1995, comic=tpb) == (run, run.key)  # its list names the run
        assert own_series(db, lib.id, "qx7hero", 1995, exclude=frozenset({run.id}), comic=tpb)[0] is None
        # the AI's start year alone is no evidence: a series of its own (never the issues of that year)
        tpb.collected_json = "[]"
        assert own_series(db, lib.id, "qx7hero", 1995, comic=tpb) == (None, "qx7hero@1995-2")
        db.rollback()


def test_the_series_span():
    from app.services.series_years import span

    assert span(1995, [1995, 1996, 2001], "comic", 2026) == {"end_year": 2001, "ongoing": False}
    assert span(2019, [2019, 2025], "comic", 2026) == {"end_year": None, "ongoing": True}
    assert span(1995, [1995], "comic", 2026) == {"end_year": None, "ongoing": False}
    assert span(1995, [2001], "book", 2026) == {"end_year": None, "ongoing": False}
    assert span(None, [], "manga", 2026) == {"end_year": None, "ongoing": False}


def test_a_dump_file_goes_to_the_folder_of_the_series_it_joins(libs):  # noqa: F811
    from pathlib import Path

    from app.services import organizer

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        first = import_file(db, make_cbz(libs / "Comics" / "The Qx8 Hero" / "The Qx8 Hero 001 (2001).cbz"))
        assert first.series_id
        dump = import_file(db, make_cbz(libs / "Dump" / "Qx8 Hero 002 (2001).cbz"))
        item = organizer.propose(db, dump)
        item.library_id, item.series, item.number, item.format = lib.id, "Qx8 Hero", "2", "issue"
        db.flush()
        assert organizer.existing_series(db, item, dump)["id"] == first.series_id
        dest = organizer.build_destination(db, item, dump)
        assert "The Qx8 Hero" in Path(dest).parts
        db.rollback()


# --- "Series to put right" ---------------------------------------------------------------------------------------------

def test_series_fix_proposals_and_their_clicks(libs):  # noqa: F811
    import json as _json

    from app.main import app
    from app.services import series_fixes, series_rules
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        mixed = _series(db, lib, "Qx9 Hero Annual", "qx9heroannual", 1994)
        for y in (1994, 1995):
            c = _issue(db, lib, mixed, 1, y)
            c.series_name = mixed.name
        year = _series(db, lib, "Qx10 Hero Annual", "qx10heroannual", 1990)  # the volume's start, not the annual's
        _issue(db, lib, year, 1997, None).series_name = year.name  # numbered by its year
        run = _series(db, lib, "Qx11 Hero", "qx11hero", 2010)
        for n in (1, 2):
            _issue(db, lib, run, n, 2010)
        tpbs = _series(db, lib, "Qx11 Hero", "qx11hero@2014", 2014)
        series_rules.lock_year(tpbs, 2014, series_rules.RULE)
        db.add(Comic(path="/nowhere/qx11/tpb1.cbz", library_id=lib.id, file_name="tpb1.cbz", file_ext="cbz",
                     series_id=tpbs.id, series_name="Qx11 Hero", format="tpb", number="1", number_value=1.0,
                     year=2014, collected_json=_json.dumps([{"title": "Qx11 Hero", "start": "1", "end": "6"}])))
        mine = _series(db, lib, "Qx12 Hero Annual", "qx12heroannual", 1990)
        for y in (1990, 1991, 1999):
            _issue(db, lib, mine, 1, y).series_name = mine.name
        series_rules.lock_name(mine, series_rules.OWNER)  # the user's: never proposed
        db.commit()
        ids = {"mixed": mixed.id, "year": year.id, "tpbs": tpbs.id, "run": run.id, "mine": mine.id}
        out = series_fixes.proposals(db)
        mine_items = {it["id"]: it for it in out["items"] if it["series"]["id"] in ids.values()}
        assert set(mine_items) == {f"annual_split:{mixed.id}", f"annual_year:{year.id}", f"collected_join:{tpbs.id}"}
        assert mine_items[f"collected_join:{tpbs.id}"]["target"]["id"] == run.id
        assert out["skipped_decided"] >= 1
    admin = _client(app, "fix-admin", admin=True)
    try:
        listed = admin.get("/api/series-fixes").json()
        assert f"annual_split:{ids['mixed']}" in {it["id"] for it in listed["items"]}
        res = admin.post("/api/series-fixes/apply", json={"id": f"collected_join:{ids['tpbs']}"}, headers=H)
        assert res.status_code == 200, res.text
        res = admin.post("/api/series-fixes/apply", json={"id": f"annual_year:{ids['year']}"}, headers=H)
        assert res.status_code == 200, res.text
        res = admin.post("/api/series-fixes/apply", json={"id": f"annual_split:{ids['mixed']}"}, headers=H)
        assert res.status_code == 200, res.text
        again = admin.post("/api/series-fixes/apply", json={"id": f"annual_split:{ids['mixed']}"}, headers=H)
        assert again.status_code == 409  # done: gone from the list
        undo = admin.get("/api/series-fixes").json()["undo"]
        assert [u["series_id"] for u in undo if u["id"] == f"annual_split:{ids['mixed']}"] == [ids["mixed"]]
        res = admin.post(f"/api/series-fixes/undo/annual_split:{ids['mixed']}", headers=H)
        assert res.status_code == 200, res.text
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        assert db.get(Series, ids["tpbs"]) is None  # joined into the run of issues
        assert db.scalar(select(Comic).where(Comic.file_name == "tpb1.cbz")).series_id == ids["run"]
        assert db.get(Series, ids["year"]).year == 1997
        assert {c.year for c in db.scalars(select(Comic).where(Comic.series_id == ids["mixed"]))} == {1994, 1995}


def test_the_reprinted_run_wins_over_the_volume_order(libs):  # noqa: F811
    """Two runs of a name, each with its own omnibus v01: a new omnibus v02 whose list names the older run joins
    the older run (the volume order alone would put it after the newer run's v01); an unnumbered TPB whose list
    names issues of a run of single issues joins that run."""
    import json as _json

    from app.services.library import _pick_run

    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        old = _series(db, lib, "Qx13 Hero", "qx13hero", 1998)
        new = _series(db, lib, "Qx13 Hero", "qx13hero@2014", 2014)
        for s, year, first in ((old, 1999, "1"), (new, 2016, "1")):
            _issue(db, lib, s, 1, year)
            db.add(Comic(path=f"/nowhere/qx13/{s.key}-omni.cbz", library_id=lib.id, file_name="o.cbz",
                         file_ext="cbz", series_id=s.id, series_name=s.name, format="omnibus", number=first,
                         number_value=1.0, year=year, language="en"))
        db.flush()
        omni = Comic(path="/nowhere/qx13/v02.cbz", library_id=lib.id, file_name="v02.cbz", file_ext="cbz",
                     series_name="Qx13 Hero", format="omnibus", number="2", number_value=2.0, year=2024,
                     language="en",
                     collected_json=_json.dumps([{"title": "Qx13 Hero", "start": "13", "end": "24", "year": 1998}]))
        db.add(omni)
        db.flush()
        assert _pick_run(db, omni, lib, "qx13hero") == old
        tpb = Comic(path="/nowhere/qx13/tpb.cbz", library_id=lib.id, file_name="tpb.cbz", file_ext="cbz",
                    series_name="Qx13 Hero", format="tpb", year=2017, language="en",
                    collected_json=_json.dumps([{"title": "Qx13 Hero", "start": "1", "end": "6", "year": 2014}]))
        db.add(tpb)
        db.flush()
        assert _pick_run(db, tpb, lib, "qx13hero") == new
        db.rollback()


# --- a ComicVine match never moves an annual out of its year series --------------------------------------------------

import pytest  # noqa: E402

from app.services.comicvine import CvMetadata  # noqa: E402
from app.services.library import apply_cv  # noqa: E402


def _annual_meta(issue_id: int, year: int, *, series: str) -> CvMetadata:
    # one ComicVine volume lists every year's annual: number "1" each, the volume started with the first one
    return CvMetadata(cv_issue_id=issue_id, cv_volume_id=88001, series=series, number="1", year=year,
                      volume_start_year=1995, volume_issue_count=6, status="matched")


@pytest.mark.parametrize("first", ["1995", "1996"])
def test_a_comicvine_match_keeps_each_annual_in_its_year_series(libs, first):  # noqa: F811
    name = f"Qx6{first} Hero Annual"
    folder = libs / "Comics" / name
    with session_scope() as db:
        a95 = import_file(db, make_cbz(folder / f"{name} 001 (1995).cbz"))
        a96 = import_file(db, make_cbz(folder / f"{name} 001 (1996).cbz"))
        home = {a95.id: a95.series_id, a96.id: a96.series_id}
        assert len(set(home.values())) == 2
        # the 1996 annual's cover date is a year ahead of its file name (1997): no reason to leave its year
        metas = {a95.id: _annual_meta(7001, 1995, series=name), a96.id: _annual_meta(7002, 1997, series=name)}
        order = [a95, a96] if first == "1995" else [a96, a95]
        for _ in range(2):  # a second match (a re-match, a rescan) changes nothing either
            for comic in order:
                apply_cv(db, comic, metas[comic.id], comic.library)
                db.flush()
            assert {c.id: c.series_id for c in (a95, a96)} == home
            assert db.get(Series, home[a95.id]).year == 1995 and db.get(Series, home[a96.id]).year == 1996
        db.rollback()


def test_a_match_that_names_another_series_still_moves_an_annual(libs):  # noqa: F811
    """The rule keeps an annual in its year series of the same name; a match that names another series (the
    ComicVine volume's own name) files it under that name, by its year."""
    folder = libs / "Comics" / "Qx7 Hero Annual"
    with session_scope() as db:
        a95 = import_file(db, make_cbz(folder / "Qx7 Hero Annual 001 (1995).cbz"))
        old = a95.series_id
        apply_cv(db, a95, _annual_meta(7101, 1995, series="Qx7 Heroes Annual"), a95.library)
        db.flush()
        moved = db.get(Series, a95.series_id)
        assert a95.series_id != old and moved.name == "Qx7 Heroes Annual" and moved.year == 1995
        db.rollback()
