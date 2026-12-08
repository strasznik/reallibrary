"""0.48: a comic dropped onto a series is added as the owner chooses (Issue / TPB / Omnibus /
Special, a manga volume in Manga) with its number and year, all locked; a special turned back into a regular
comic says what it becomes and may take a format at once; a TPB v01 un-specialled stays in its series (a
TPB marked special in a series of TPBs)."""

import json
import os
from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series, User
from app.services import variants
from app.services.filename_parser import special_hint
from app.services.library import locked_fields
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_29 import _admin, _cbz_bytes, _series_with

HUNTER = "Ztest Hunter by Ada Ewart & Ray Q"


def _drop(admin, series_id, name, tag=None, **params):
    res = admin.put(f"/api/series/{series_id}/upload", params={"name": name, "kind": "comic", **params},
                    content=_cbz_bytes(tag or name), headers=H)
    return res


def _manga_series(libs, name: str) -> int:  # noqa: F811
    with session_scope() as db:
        if db.scalar(select(Library).where(Library.name == "Manga")) is None:
            db.add(Library(name="Manga", path=str(libs / "Manga"), kind="manga"))
            db.commit()
        comic = import_file(db, make_cbz(libs / "Manga" / name / f"{name} v01 (2020).cbz"))
        db.commit()
        return comic.series_id


# --- the dialog's defaults -----------------------------------------------------------------------------------------

def test_special_hint_reads_one_shot_and_number_zero_but_not_the_series_own_name():
    assert not special_hint("X-Force Annual 001 (1992).cbz")  # 1.7: an annual is a format, no special
    assert special_hint("Batman #0 (2012).cbz") and special_hint("Spawn #1/2.cbz") and special_hint("X #-1.cbz")
    assert special_hint("Hulk One-Shot (2020).cbz") and special_hint("Avengers Holiday Special (2021).cbz")
    assert not special_hint("Saga 012 (2014).cbz")
    assert not special_hint(f"{HUNTER} v01 - Iteration (2022) (Digital).cbz")
    assert not special_hint("X Annual 003 (2021).cbz", "X Annual")  # the series' own word


def test_upload_guess_proposes_format_number_year_and_special_from_the_name(libs):  # noqa: F811
    series_id, _ids, _ = _series_with(libs, "Ztest Guess", numbers=(1,))
    res = _admin().post(f"/api/series/{series_id}/upload-guess", json={"names": [
        "Ztest Guess 004 (2021).cbz", f"{HUNTER} v01 - Iteration (2022) (Digital).cbz",
        "Ztest Guess Vol. 2 (2019).cbz", "Ztest Guess Omnibus Vol. 1 (2018).cbz", "Ztest Guess Annual 001 (2020).cbz",
        "Ztest Guess #0.cbz"]}, headers=H)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["choices"] == ["issue", "annual", "tpb", "omnibus"]
    got = [(g["format"], g["special"], g["number"], g["year"]) for g in body["guesses"]]
    assert got == [("issue", False, "4", 2021), ("tpb", False, "1", 2022), ("tpb", False, "2", 2019),
                   ("omnibus", False, "1", 2018), ("annual", False, "1", 2020), ("issue", True, "0", None)]


def test_upload_guess_in_a_manga_library_offers_and_picks_a_manga_volume(libs):  # noqa: F811
    series_id = _manga_series(libs, "Ztest Manga Guess")
    body = _admin().post(f"/api/series/{series_id}/upload-guess", json={"names": ["Ztest Manga Guess v03.cbz"]},
                         headers=H).json()
    assert body["choices"] == ["manga", "issue", "tpb", "omnibus"]
    assert body["guesses"][0]["format"] == "manga" and body["guesses"][0]["number"] == "3"


# --- the upload with the chosen format ----------------------------------------------------------------------------

def test_dropped_as_an_issue_joins_the_numbering_with_its_number_and_year_locked(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Issue Drop", numbers=(1, 2, 4))
    admin = _admin()
    res = _drop(admin, series_id, "Some Other Name 3.cbz", format="issue", special="false", number="3", year=2020)
    assert res.status_code == 200, res.text
    assert res.json()["special"] is False and res.json()["format"] == "issue" and res.json()["number"] == "3"
    cid = res.json()["comic_id"]
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.series_id == series_id and not c.special and Path(c.path).parent == folder
        assert c.number_value == 3.0 and c.number_kind == "issue" and c.year == 2020
        assert {"format", "number", "year", "series_name"} <= locked_fields(c)
        side = json.loads(Path(c.path + ".comicvine.json").read_text())
        assert "special" not in side and {"format", "number", "year"} <= set(side["locked_fields"])
    detail = admin.get(f"/api/series/{series_id}").json()
    assert cid in [c["id"] for c in detail["comics"]] and detail["specials"] == []
    assert detail["missing"] == []  # #3 fills the gap


def test_dropped_as_a_tpb_is_a_regular_volume_of_the_series(libs):  # noqa: F811
    folder = libs / "Comics" / "Ztest Pub" / HUNTER
    with session_scope() as db:
        for n, year in ((2, 2023), (3, 2023)):
            row = import_file(db, make_cbz(folder / f"{HUNTER} v{n:02d} - Part {n} ({year}) (Digital).cbz", pages=4))
            row.format = "tpb"  # TPBs (the tiny test files read as issues)
        db.commit()
        series_id = db.scalar(select(Comic.series_id).where(Comic.file_name.like(f"{HUNTER} v02%")))
    res = _drop(_admin(), series_id, f"{HUNTER} v01 - Iteration (2022) (Digital).cbz", format="tpb", special="false",
                number="1", year=2022)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        c = db.get(Comic, res.json()["comic_id"])
        assert (c.format, c.number, c.number_kind, c.special, c.series_id) == ("tpb", "1", "vol", False, series_id)
        assert c.collected_status == "pending"  # a collected edition: its issue list is looked for
    detail = _admin().get(f"/api/series/{series_id}").json()
    assert [c["number"] for c in detail["comics"]] == ["1", "2", "3"]


def test_dropped_as_an_omnibus(libs):  # noqa: F811
    series_id, _ids, _ = _series_with(libs, "Ztest Omni Drop", numbers=(1, 2))
    res = _drop(_admin(), series_id, "Ztest Omni Drop Omnibus Vol. 1 (2019).cbz", format="omnibus", special="false",
                number="1", year=2019)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        c = db.get(Comic, res.json()["comic_id"])
        assert (c.format, c.number_kind, c.special, c.series_id) == ("omnibus", "vol", False, series_id)
        assert "format" in locked_fields(c)


def test_dropped_as_a_special_is_a_special_with_its_number(libs):  # noqa: F811
    series_id, _ids, _ = _series_with(libs, "Ztest Special Drop", numbers=(1, 2, 4))
    admin = _admin()
    res = _drop(admin, series_id, "Ztest Special Drop Annual 001 (2021).cbz", special="true", number="1", year=2021)
    assert res.status_code == 200, res.text
    cid = res.json()["comic_id"]
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.special and c.series_id == series_id and c.number == "1" and c.year == 2021
        assert "series_name" not in locked_fields(c)  # held by its flag, as before 0.48
    detail = admin.get(f"/api/series/{series_id}").json()
    assert [c["id"] for c in detail["specials"]] == [cid]
    assert [m["number"] for m in detail["missing"]] == ["3"]


def test_without_the_new_fields_a_drop_is_a_special_as_before(libs):  # noqa: F811
    series_id, _ids, _ = _series_with(libs, "Ztest Legacy Drop", numbers=(1,))
    res = _admin().put(f"/api/series/{series_id}/upload", params={"name": "Ztest Legacy Drop 007.cbz",
                                                                   "kind": "special"},
                       content=_cbz_bytes("legacy"), headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        c = db.get(Comic, res.json()["comic_id"])
        assert c.special and c.series_id == series_id and locked_fields(c) == set()


def test_the_owners_choice_survives_a_rescan_and_a_lost_database_row(libs):  # noqa: F811
    series_id, _ids, folder = _series_with(libs, "Ztest Locked Drop", numbers=(1, 2))
    res = _drop(_admin(), series_id, "Quite Different Name 007 (2015).cbz", format="tpb", special="false",
                number="3", year=2019)
    assert res.status_code == 200, res.text
    cid = res.json()["comic_id"]
    with session_scope() as db:
        path = Path(db.get(Comic, cid).path)
    os.utime(path, (1, 1))  # the file changed: the scanner reads it again
    with session_scope() as db:
        again = import_file(db, path)
        db.commit()
        assert again.id == cid
        assert (again.format, again.number, again.year, again.series_id, again.special) == \
               ("tpb", "3", 2019, series_id, False)
    # the database row is gone (a restore of an old backup): the sidecar brings the choice back
    with session_scope() as db:
        db.delete(db.get(Comic, cid))
        db.commit()
    with session_scope() as db:
        fresh = import_file(db, path)
        db.commit()
        assert (fresh.format, fresh.number, fresh.year) == ("tpb", "3", 2019)
        assert {"format", "number", "year"} <= locked_fields(fresh)


def test_several_files_dropped_at_once_each_keep_their_own_number(libs):  # noqa: F811
    series_id, _ids, _ = _series_with(libs, "Ztest Many Drop", numbers=(1,))
    admin = _admin()
    got = []
    for n in (2, 3, 4):
        res = _drop(admin, series_id, f"Ztest Many Drop {n:03d} (2021).cbz", format="issue", special="false",
                    number=str(n), year=2021)
        assert res.status_code == 200, res.text
        got.append(res.json()["comic_id"])
    detail = admin.get(f"/api/series/{series_id}").json()
    assert [c["number"] for c in detail["comics"]] == ["1", "2", "3", "4"]
    assert {c["id"] for c in detail["comics"]} >= set(got) and detail["specials"] == []


def test_a_format_the_library_does_not_offer_is_refused_before_anything_is_written(libs):  # noqa: F811
    series_id, _ids, folder = _series_with(libs, "Ztest Bad Drop", numbers=(1,))
    admin = _admin()
    before = sorted(p.name for p in folder.iterdir())
    for fmt in ("book", "story_arc", "manga", "artbook", "nonsense"):
        res = _drop(admin, series_id, "Ztest Bad Drop 002.cbz", format=fmt, special="false")
        assert res.status_code == 400, (fmt, res.text)
    assert _drop(admin, series_id, "Ztest Bad Drop 002.cbz", format="issue", number="1" * 21).status_code == 400
    assert _drop(admin, series_id, "Ztest Bad Drop 002.cbz", format="issue", year=0).status_code == 400
    res = admin.put(f"/api/series/{series_id}/upload", params={"name": "x.jpg", "kind": "variant", "format": "tpb"},
                    content=b"x", headers=H)
    assert res.status_code == 400
    assert sorted(p.name for p in folder.iterdir()) == before  # no file, no working file


def test_a_manga_volume_in_manga_but_not_in_comics(libs):  # noqa: F811
    manga_id = _manga_series(libs, "Ztest Manga Drop")
    res = _drop(_admin(), manga_id, "Ztest Manga Drop v02.cbz", format="manga", special="false", number="2")
    assert res.status_code == 200, res.text
    with session_scope() as db:
        c = db.get(Comic, res.json()["comic_id"])
        assert (c.format, c.number_kind, c.series_id) == ("manga", "vol", manga_id)
    comics_id, _ids, _ = _series_with(libs, "Ztest No Manga", numbers=(1,))
    assert _drop(_admin(), comics_id, "Ztest No Manga v02.cbz", format="manga").status_code == 400


# --- un-specialling (items 2 and 3) ------------------------------------------------------------------------------

def test_unspecial_takes_the_chosen_format_and_says_it(libs):  # noqa: F811
    series_id, ids, _ = _series_with(libs, "Ztest Unspecial Fmt", numbers=(1, 2))
    admin = _admin()
    assert admin.post(f"/api/comics/{ids[1]}/special", json={"special": True}, headers=H).status_code == 200
    res = admin.post(f"/api/comics/{ids[1]}/special", json={"special": False, "format": "tpb"}, headers=H)
    assert res.status_code == 200, res.text
    assert res.json() == {"ok": True, "special": False, "format": "tpb", "number": "2"}
    with session_scope() as db:
        c = db.get(Comic, ids[1])
        assert c.number_kind == "vol" and {"format", "series_name"} <= locked_fields(c) and c.series_id == series_id
    # refused: a format for a special, a format the library does not offer
    assert admin.post(f"/api/comics/{ids[0]}/special", json={"special": True, "format": "tpb"},
                      headers=H).status_code == 400
    assert admin.post(f"/api/comics/{ids[1]}/special", json={"special": False, "format": "book"},
                      headers=H).status_code == 400
    # without a format the current one stays (and nothing new is locked)
    admin.post(f"/api/comics/{ids[0]}/special", json={"special": True}, headers=H)
    res = admin.post(f"/api/comics/{ids[0]}/special", json={"special": False}, headers=H)
    assert res.json()["format"] == "issue"
    with session_scope() as db:
        assert "format" not in locked_fields(db.get(Comic, ids[0]))


def test_unspecialled_tpb_v01_joins_the_series_numbering_and_stays_there(libs):  # noqa: F811
    """The shape: a TPB v01 marked special in a series of TPBs v02.. of its name, the series
    pinned by a merge. Un-specialled it is "Vol. 1" of THAT series: listed, no gap, in the coverage editions and
    the best-version marks, and a rescan does not move it."""
    name = "Ztest Hunter Shape"
    folder = libs / "Comics" / "Ztest Pub" / name
    with session_scope() as db:
        rows = [import_file(db, make_cbz(folder / f"{name} v{n:02d} - Part {n} ({y}) (Digital).cbz", pages=4))
                for n, y in ((2, 2023), (3, 2023), (4, 2023))]
        for row in rows:
            row.format = "tpb"  # TPBs (the tiny test files read as issues)
        db.commit()
        series_id = rows[0].series_id
        series = db.get(Series, series_id)
        series.name_locked, series.name_locked_by = True, "merge"  # pinned by a merge
        db.commit()
    res = _drop(_admin(), series_id, f"{name} v01 - Iteration (2022) (Digital).cbz", special="true")
    assert res.status_code == 200, res.text
    v01 = res.json()["comic_id"]
    with session_scope() as db:
        c = db.get(Comic, v01)
        c.format, c.number, c.number_value, c.number_kind = "tpb", "1", 1.0, "vol"  # what the scan reads
        db.commit()
    admin = _admin()
    before = admin.get(f"/api/series/{series_id}").json()
    assert [c["id"] for c in before["specials"]] == [v01]
    assert v01 not in [e["comic_id"] for e in before["coverage"]["editions"]]

    res = admin.post(f"/api/comics/{v01}/special", json={"special": False}, headers=H)
    assert res.status_code == 200 and res.json()["format"] == "tpb"
    after = admin.get(f"/api/series/{series_id}").json()
    assert after["specials"] == []
    assert [(c["id"], c["number"]) for c in after["comics"]][0] == (v01, "1")
    assert after["missing"] == []
    assert v01 in [e["comic_id"] for e in after["coverage"]["editions"]]
    # a rescan keeps it there (also without the merge pin: the owner placed it)
    with session_scope() as db:
        db.get(Series, series_id).name_locked = False
        db.get(Series, series_id).name_locked_by = None
        db.commit()
        path = Path(db.get(Comic, v01).path)
    os.utime(path, (1, 1))
    with session_scope() as db:
        again = import_file(db, path)
        db.commit()
        assert (again.series_id, again.special, again.format, again.number) == (series_id, False, "tpb", "1")


def test_unspecialled_comic_of_another_name_stays_in_the_series_it_was_dropped_on(libs):  # noqa: F811
    series_id, _ids, _ = _series_with(libs, "Ztest Home Series", numbers=(1, 2))
    admin = _admin()
    res = admin.put(f"/api/series/{series_id}/upload", params={"name": "Completely Other Thing 003.cbz",
                                                                "kind": "special"},
                    content=_cbz_bytes("other-home"), headers=H)
    cid = res.json()["comic_id"]
    assert admin.post(f"/api/comics/{cid}/special", json={"special": False}, headers=H).status_code == 200
    with session_scope() as db:
        path = Path(db.get(Comic, cid).path)
    os.utime(path, (1, 1))
    with session_scope() as db:
        again = import_file(db, path)
        db.commit()
        assert again.series_id == series_id and not again.special


def test_best_version_compares_an_unspecialled_volume_with_its_regular_copy(libs):  # noqa: F811
    from app.services import quality

    series_id, ids, folder = _series_with(libs, "Ztest Best Unspecial", numbers=(1, 2))
    with session_scope() as db:
        copy = import_file(db, make_cbz(folder / "Ztest Best Unspecial 002 (2020) (HD).cbz", pages=3))
        copy.series_id = series_id
        db.get(Comic, ids[1]).special = True
        db.commit()
        a, b = db.get(Comic, ids[1]), db.get(Comic, copy.id)
        assert quality.version_key(a) != quality.version_key(b)  # a special is no version of #2
    _admin().post(f"/api/comics/{ids[1]}/special", json={"special": False}, headers=H)
    with session_scope() as db:
        a, b = db.get(Comic, ids[1]), db.get(Comic, copy.id)
        assert quality.version_key(a) == quality.version_key(b)
    marked = [c for c in _admin().get(f"/api/series/{series_id}").json()["comics"] if c["number"] == "2"]
    assert len(marked) == 2 and sum(1 for c in marked if c.get("best")) == 1


def test_home_finish_shelf_leaves_specials_out_of_the_numbering(libs):  # noqa: F811
    from app.api.library import finish_shelf

    series_id, _ids, folder = _series_with(libs, "Ztest Finish Special", numbers=(1, 3, 4))
    admin = _admin()
    res = admin.put(f"/api/series/{series_id}/upload", params={"name": "Ztest Finish Special Annual 002.cbz",
                                                                "kind": "comic", "special": "true", "number": "2"},
                    content=_cbz_bytes("finish-annual"), headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == "u"))
        item = next((i for i in finish_shelf(db, user, limit=1000) if i["id"] == series_id), None)
    assert item is not None and item["status"] == "one_gap" and item["missing"] == ["2"]


def test_drop_guess_is_used_for_the_library_kind():
    lib = Library(name="x", path="/x", kind="comic")
    assert variants.drop_guess("A 5.cbz", lib)["format"] == "issue"
    assert variants.drop_guess("A TPB (2019).cbz", lib)["format"] == "tpb"
