"""0.70: an omnibus is often suggested as a better version of the TPB, but it is another format.
An "Omnibus" in the file name is the file's format: a series of TPBs (or a sibling's edit) never makes it a TPB, an
omnibus and a TPB are never versions of each other (Dump frame marks, series page, Replace), "X Omnibus Part 01" is
volume 1 of X, and comics filed as TPBs before 0.70 are fixed at start with an Undo."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, OrganizeItem, Series
from app.services import ai_frames, omnibus_formats, omnibus_names, organizer, quality, replace, series_names
from app.services.filename_parser import parse_filename, series_key, split_omnibus
from app.services.formats import name_format, own_format
from app.services.library import assign_series, cleanup_empty_series, lock, locked_fields
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib


@pytest.mark.parametrize("name, series, number, kind, fmt", [
    ("Ultimate Q-Squad Omnibus Part 01.Cbr", "Ultimate Q-Squad", "1", "vol", "omnibus"),
    ("Ultimate Q-Squad Omnibus Part 02.Cbr", "Ultimate Q-Squad", "2", "vol", "omnibus"),
    ("Ultimate Q-Squad Omnibus v01 (2022) (Zqscan-Empire).cbz", "Ultimate Q-Squad", "1", "vol", "omnibus"),
    ("Saga TPB Part 3 - Some Title (2001).cbz", "Saga", "3", "vol", "tpb"),
    # no format word: "Part" may be a story's part, the name stays as before
    ("Batman Part 2.cbz", "Batman Part", "2", "issue", None),
])
def test_part_numbers_of_collected_editions(name, series, number, kind, fmt):
    p = parse_filename(name)
    assert (p.series, p.number, p.number_kind, p.format_hint) == (series, number, kind, fmt)


def test_split_omnibus_reads_a_part_number():
    assert split_omnibus("Ultimate Q-Squad Omnibus Part 01") == ("Ultimate Q-Squad", "1", True)


def test_own_format_follows_the_name():
    assert name_format("Ultimate Q-Squad Omnibus v01 (2022).cbz") == "omnibus"
    assert own_format("tpb", "Ultimate Q-Squad Omnibus v01 (2022).cbz") == "omnibus"
    assert own_format(None, "X Omnibus 2.cbz") == "omnibus"
    assert own_format("tpb", "Ultimate Q-Squad v01 (2002).cbr") == "tpb"
    assert own_format("issue", "Venomnibus 001.cbz") == "issue"  # a word of the title


def _library_tpb(db, lib, folder, name, number, year):
    comic = import_file(db, make_cbz(Path(lib.path) / folder / name))
    comic.format, comic.number, comic.number_value, comic.year = "tpb", number, float(number), year
    comic.number_kind = "vol"
    assign_series(db, comic, lib)
    db.flush()
    return comic


def test_the_dump_keeps_omnibus_beside_a_library_series_of_tpbs(libs):  # noqa: F811
    """"X Omnibus v01 (2022)" must not be proposed (and accepted) as a TPB because the library
    series holds TPBs."""
    with session_scope() as db:
        lib = _comics_lib(db)
        tpb = _library_tpb(db, lib, "Ultfmt Men", "Ultfmt Men v01 (2002).cbr", "1", 2002)
        _library_tpb(db, lib, "Ultfmt Men", "Ultfmt Men v02 (2003).cbr", "2", 2003)
        omni = import_file(db, make_cbz(libs / "Dump" / "Ultfmt Men Omnibus v01 (2022) (Zqscan-Empire).cbz"))
        omni.format = "tpb"  # a sidecar or a page count said TPB; the name says omnibus
        item = organizer.propose(db, omni)
        db.flush()
        assert (item.series, item.number, item.format) == ("Ultfmt Men", "1", "omnibus")
        # never a replacement of (or a better version of) the TPB v01
        assert replace.replacement_check(db, omni, item=item)[0] is None
        key_omni = quality.version_key(omni, number_value=1.0, title=None, fmt=item.format, use_own=False)
        assert key_omni != quality.version_key(tpb)
        # even a proposal still saying TPB (stored before 0.70) is no version of the TPB
        assert quality.version_key(omni, number_value=1.0, title=None, fmt="tpb", use_own=False) \
            != quality.version_key(tpb)
        db.rollback()


def test_a_sibling_edit_does_not_turn_an_omnibus_into_a_tpb(libs):  # noqa: F811
    with session_scope() as db:
        tpb = import_file(db, make_cbz(libs / "Dump" / "Sibfmt Saga v01 (2002).cbr"))
        omni = import_file(db, make_cbz(libs / "Dump" / "Sibfmt Saga Omnibus Part 02.cbr"))
        it_tpb = organizer.propose(db, tpb)
        db.flush()
        organizer.update_item(db, it_tpb, {"series": "Sibfmt Saga", "format": "tpb"})
        db.flush()
        it_omni = organizer.propose(db, omni)
        db.flush()
        assert (it_omni.series, it_omni.number, it_omni.format) == ("Sibfmt Saga", "2", "omnibus")
        db.rollback()


def test_the_series_page_marks_no_omnibus_as_a_better_tpb(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        tpb = _library_tpb(db, lib, "Pagefmt Men", "Pagefmt Men v01 (2002).cbr", "1", 2002)
        omni = _library_tpb(db, lib, "Pagefmt Men", "Pagefmt Men Omnibus v01 (2022).cbz", "1", 2022)
        omni.format = "omnibus"
        omni.page_count = 900
        marks = quality.mark_versions([tpb, omni])
        assert not marks  # two books, not two versions of one
        db.rollback()


def test_frame_ai_never_sets_tpb_on_a_file_named_omnibus(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, make_cbz(libs / "Dump" / "Aifmt Saga Omnibus v01 (2015).cbz"))
        b = import_file(db, make_cbz(libs / "Dump" / "Aifmt Saga v02 (2016).cbz"))
        ia, ib = organizer.propose(db, a), organizer.propose(db, b)
        db.flush()
        members = ai_frames.members_of(db, [ia.id, ib.id])
        formats = ai_frames.allowed_formats(db.get(organizer.Library, ia.library_id))
        answer = {"series": "Aifmt Saga", "publisher": None, "library_series_id": None, "notes": None,
                  "files": [{"id": ia.id, "number": "1", "year": 2015, "format": "tpb", "run": None,
                             "other_series": None},
                            {"id": ib.id, "number": "2", "year": 2016, "format": "tpb", "run": None,
                             "other_series": None}],
                  "runs": None}
        out = ai_frames.clean(db, answer, members, [], formats)
        assert "format" not in out["files"][str(ia.id)]
        assert out["files"][str(ib.id)]["format"] == "tpb"
        db.rollback()


def test_tidy_series_names_offers_the_part_series_merge(libs):  # noqa: F811
    """"X Omnibus Part 01" must not stay in a series "X Part": Tidy series names offers the merge."""
    with session_scope() as db:
        lib = _comics_lib(db)
        _library_tpb(db, lib, "Partfmt Men", "Partfmt Men v01 (2002).cbr", "1", 2002)
        stray = Series(library_id=lib.id, key=series_key("Partfmt Men Part"), name="Partfmt Men Part")
        db.add(stray)
        db.flush()
        comic = import_file(db, make_cbz(Path(lib.path) / "Partfmt Men Part" / "Partfmt Men Omnibus Part 01.cbr"))
        comic.series_id, comic.series_name, comic.format, comic.number = stray.id, "Partfmt Men Part", "omnibus", "1"
        db.flush()
        cleanup_empty_series(db)
        assert omnibus_names.part_name(db, stray) == "Partfmt Men"
        plan = series_names.library_plan(db)
        merges = [m for m in plan["merges"] if m["why"] == "omnibus" and m["sources"][0]["id"] == stray.id]
        assert len(merges) == 1 and merges[0]["name"] == "Partfmt Men"
        # a "Part" series whose files say otherwise is left alone
        other = Series(library_id=lib.id, key=series_key("Otherfmt Part"), name="Otherfmt Part")
        db.add(other)
        db.flush()
        c2 = import_file(db, make_cbz(Path(lib.path) / "Otherfmt Part" / "Otherfmt Part 3.cbz"))
        c2.series_id, c2.series_name = other.id, "Otherfmt Part"
        db.flush()
        assert omnibus_names.part_name(db, other) is None
        db.rollback()


def test_the_start_fix_makes_named_omnibuses_omnibus_with_undo(libs):  # noqa: F811
    from app.main import _omnibus_formats, app

    with session_scope() as db:
        lib = _comics_lib(db)
        wrong = _library_tpb(db, lib, "Fixfmt Men", "Fixfmt Men Omnibus v01 (2022).cbz", "1", 2022)
        owner = _library_tpb(db, lib, "Fixfmt Men", "Fixfmt Men Omnibus v02 (2024).cbz", "2", 2024)
        lock(owner, "format")  # the owner said TPB: never changed
        plain = _library_tpb(db, lib, "Fixfmt Men", "Fixfmt Men v01 (2002).cbr", "1", 2002)
        dump = import_file(db, make_cbz(libs / "Dump" / "Fixfmt Men Omnibus v03 (2026).cbz"))
        item = organizer.propose(db, dump)
        item.format = "tpb"  # a proposal stored before 0.70
        edited = import_file(db, make_cbz(libs / "Dump" / "Fixfmt Men Omnibus v04 (2026).cbz"))
        item_edited = organizer.propose(db, edited)
        db.flush()
        organizer.update_item(db, item_edited, {"format": "tpb"})
        db.flush()
        ids = {"wrong": wrong.id, "owner": owner.id, "plain": plain.id, "item": item.id, "edited": item_edited.id}
        planned = omnibus_formats.plan(db)
        assert [r["id"] for r in planned["comics"]] == [wrong.id]
        assert [r["item_id"] for r in planned["dump"]] == [item.id]
    _omnibus_formats()
    with session_scope() as db:
        assert db.get(Comic, ids["wrong"]).format == "omnibus"
        assert db.get(Comic, ids["owner"]).format == "tpb"
        assert db.get(Comic, ids["plain"]).format == "tpb"
        assert db.get(OrganizeItem, ids["item"]).format == "omnibus"
        assert db.get(OrganizeItem, ids["edited"]).format == "tpb"
        assert omnibus_formats.plan(db) == {"comics": [], "dump": []}  # nothing left for the next start
    client = _admin_client(app)
    rows = client.get("/api/admin/omnibus-formats", headers=H).json()["items"]
    row = next(r for r in rows if r["id"] == ids["wrong"])
    assert row["from"] == "tpb" and row["format"] == "omnibus" and not row["undone"]
    res = client.post(f"/api/admin/omnibus-formats/{ids['wrong']}/undo", headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        comic = db.get(Comic, ids["wrong"])
        assert comic.format == "tpb" and "format" in locked_fields(comic)
    _omnibus_formats()  # the next start leaves the owner's Undo alone
    with session_scope() as db:
        assert db.get(Comic, ids["wrong"]).format == "tpb"
    again = client.post(f"/api/admin/omnibus-formats/{ids['wrong']}/undo", headers=H)
    assert again.status_code == 404
    rows = client.get("/api/admin/omnibus-formats", headers=H).json()["items"]
    assert next(r for r in rows if r["id"] == ids["wrong"])["undone"] is True
