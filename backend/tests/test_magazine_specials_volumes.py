"""Magazines: the special flag follows the current name unless the user set it by hand, the user can switch it on
and off, and "<Title>Volume01Number01" / "<Title> Vol. 1 No. 1" / "v01n01" names are volume + issue (no special)."""

import json
import os
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import Comic
from app.services import magazines, organizer, scanner
from app.services.library import locked_fields
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H
from tests.test_magazines import _dump, _edited, _mag_lib, _pdf
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _admin():
    from app.main import app

    return _client(app, "magazine-special-admin", admin=True)


# --- the name pattern --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, title, volume, number, year, month", [
    ("AmazingStoriesVolume01Number01", "Amazing Stories", 1, "1", None, None),
    ("AmazingStoriesVolume02Number11", "Amazing Stories", 2, "11", None, None),
    ("Amazing Stories Volume 01 Number 01", "Amazing Stories", 1, "1", None, None),
    ("Amazing Stories Vol. 1 No. 1", "Amazing Stories", 1, "1", None, None),
    ("Amazing Stories Vol 3 No 12 (1928-03)", "Amazing Stories", 3, "12", 1928, 3),
    ("Weird Tales v01n03 (1923-05)", "Weird Tales", 1, "3", 1923, 5),
    ("Weird_Tales_v02n01", "Weird Tales", 2, "1", None, None),
    ("ZzMonthlyGazetteVol.4No.2", "Zz Monthly Gazette", 4, "2", None, None),
])
def test_volume_and_number_names(text, title, volume, number, year, month):
    for kw in ({"generic": True, "bare": True}, {"generic": True}):
        g = magazines.parse(text, **kw)
        assert g is not None, (text, kw)
        assert (g.title, g.volume, g.number, g.year, g.month, g.special) == (title, volume, number, year, month, False)


def test_camel_case_is_split_only_in_that_pattern():
    # elsewhere a one-word title stays as written
    assert magazines.parse("ZappOn 2025.12", generic=True, bare=True).title == "ZappOn"
    g = magazines.parse("ZzGazette 12", generic=True, bare=True)
    assert g is not None and g.title == "ZzGazette" and g.volume is None
    # a single letter v / n needs digits on both sides and a separator before it
    assert magazines.parse("Revn01", generic=True) is None


def test_comic_archives_outside_the_intake_keep_their_reading():
    # comic archives in the Dump root use neither the generic nor the bare patterns
    assert magazines.parse("Zz Hero Vol. 2 No. 3", generic=False) is None


# --- the Dump ------------------------------------------------------------------------------------------------------

def test_volume_number_file_in_the_dump_is_an_issue_not_a_special(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / "AmazingStoriesVolume01Number01.pdf",
                                     title="Amazing Stories Volume 01 Number 01"))
        assert item.library_id == mags.id
        assert (item.series, item.number, comic.volume, comic.special) == ("Amazing Stories", "1", 1, False)
        assert "Specials" not in Path(item.dest_path).parts
        assert magazines.SPECIAL_MARK not in _edited(item)


def _rename(db, comic: Comic, new: Path) -> Comic:
    """The file renamed on disk; the next scan finds the row again by its quick hash and reads the new name."""
    old = Path(comic.path)
    os.rename(old, new)
    comic.missing = True
    db.flush()
    again = scanner.process_file(db, comic.library, new, new.stat())
    assert again.id == comic.id
    return again


def test_renaming_a_special_to_an_issue_name_clears_the_flag(libs):  # noqa: F811
    with session_scope() as db:
        _mag_lib(db, libs)
        folder = libs / "Dump" / "Magazines"
        comic, item = _dump(db, _pdf(folder / "Zz Gazette 50 Best Recipes.pdf", shade=120))
        assert comic.special and item.number is None
        comic = _rename(db, comic, folder / "Zz Gazette 001 (1926-04).pdf")
        assert not comic.special  # the scan reads the new name
        item = organizer.propose(db, comic)
        db.flush()
        assert (item.series, item.number, item.year, comic.month, comic.special) == ("Zz Gazette", "1", 1926, 4, False)
        assert Path(item.dest_path).parts[-2:] == ("1926", "Zz Gazette 001 (1926-04).pdf")
        # and back: a special name makes it a special again
        comic = _rename(db, comic, folder / "Zz Gazette 50 Best Recipes.pdf")
        item = organizer.propose(db, comic)
        assert comic.special and "Specials" in Path(item.dest_path).parts


def test_refreshing_the_proposal_clears_a_flag_the_scan_had_set(libs):  # noqa: F811
    with session_scope() as db:
        _mag_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / "Zz Courier 7 Garden Plans.pdf", shade=110))
        assert comic.special
        # the stored name fixed by an older proposal; a re-proposal (Refresh Dump proposals) from the current name
        os.rename(comic.path, Path(comic.path).with_name("Zz Courier 007 (1931-02).pdf"))
        comic.path = str(Path(comic.path).with_name("Zz Courier 007 (1931-02).pdf"))
        comic.file_name = Path(comic.path).name
        item = organizer.propose(db, comic)
        assert not comic.special and item.number == "7"


def test_a_special_set_by_hand_survives_rescans_and_reproposals(libs):  # noqa: F811
    with session_scope() as db:
        _mag_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / "Zz Herald 012 (1950-01).pdf", shade=100))
        assert not comic.special
        magazines.set_special(db, comic, True)
        assert comic.special and "special" in locked_fields(comic)
        db.flush()
        again = scanner.process_file(db, comic.library, Path(comic.path), Path(comic.path).stat(), force=True)
        item = organizer.propose(db, again)
        assert again.special and "Specials" in Path(item.dest_path).parts
        magazines.set_special(db, again, False)
        again = scanner.process_file(db, again.library, Path(again.path), Path(again.path).stat(), force=True)
        assert not again.special


# --- the library -------------------------------------------------------------------------------------------------

def test_a_library_issue_with_a_stale_special_sidecar_is_read_from_its_name(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        path = _pdf(Path(mags.path) / "Zz Bulletin" / "1926" / "Zz Bulletin 001 (1926-04).pdf", shade=90)
        side = {"schema": 1, "kind": "magazine", "series": "Zz Bulletin", "number": "1", "year": 1926, "month": 4,
                "special": True, "locked_fields": []}
        Path(str(path) + ".comicvine.json").write_text(json.dumps(side))
        comic = scanner.process_file(db, mags, path, path.stat())
        assert not comic.special and comic.number == "1"


def test_a_library_issue_marked_special_by_hand_keeps_it_from_the_sidecar(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        path = _pdf(Path(mags.path) / "Zz Ledger" / "1926" / "Zz Ledger 002 (1926-05).pdf", shade=80)
        side = {"schema": 1, "kind": "magazine", "series": "Zz Ledger", "special": True,
                "locked_fields": ["special"]}
        Path(str(path) + ".comicvine.json").write_text(json.dumps(side))
        comic = scanner.process_file(db, mags, path, path.stat())
        assert comic.special and "special" in locked_fields(comic)


def test_the_special_route_switches_a_magazine_issue_on_and_off(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        path = _pdf(Path(mags.path) / "Zz Review" / "1927" / "Zz Review 003 (1927-06).pdf", shade=70)
        comic = scanner.process_file(db, mags, path, path.stat())
        db.commit()
        cid = comic.id
    admin = _admin()
    detail = admin.get(f"/api/comics/{cid}").json()
    assert detail["special_switch"] is True and detail["extras"] is False
    res = admin.post(f"/api/comics/{cid}/special", json={"special": True}, headers=H)
    assert res.status_code == 200 and res.json()["special"] is True
    res = admin.post(f"/api/comics/{cid}/special", json={"special": True, "format": "tpb"}, headers=H)
    assert res.status_code == 400  # no formats for a magazine
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.special and "special" in locked_fields(comic)
        side = json.loads(Path(str(path) + ".comicvine.json").read_text())
        assert side.get("special") is True and "special" in side.get("locked_fields", [])
    res = admin.post(f"/api/comics/{cid}/special", json={"special": False}, headers=H)
    assert res.status_code == 200 and res.json()["special"] is False
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert not comic.special and "special" in locked_fields(comic)
        # a rescan keeps the user's choice
        again = scanner.process_file(db, comic.library, path, path.stat(), force=True)
        assert not again.special


def test_a_library_file_already_read_keeps_its_old_reading_of_a_volume_name(libs):  # noqa: F811
    # a row made before the "Vol. N No. N" form existed is not re-parsed by a rescan; a new file uses the form
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        path = _pdf(Path(mags.path) / "Zz Digest Vol. 2 No. 3.pdf", shade=60)
        old = Comic(library_id=mags.id, path=str(path), file_name=path.name, file_ext=".pdf", file_size=1,
                    file_mtime=0.0, series_name="Zz Digest Vol. 2", number="3")
        db.add(old)
        db.flush()
        again = scanner.process_file(db, mags, path, path.stat())
        assert (again.id, again.series_name, again.number, again.volume) == (old.id, "Zz Digest Vol. 2", "3", None)
        new = _pdf(Path(mags.path) / "Zz Digest Vol. 2 No. 4.pdf", shade=50)
        fresh = scanner.process_file(db, mags, new, new.stat())
        assert (fresh.series_name, fresh.number, fresh.volume) == ("Zz Digest", "4", 2)
        db.rollback()
