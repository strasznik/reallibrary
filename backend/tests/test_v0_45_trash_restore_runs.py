"""0.45: a trash restore brings a comic back into the series (run) it left. Typical shapes (made-up names)."""

import json

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Series, TrashItem
from app.services import trash
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_45_runs_audit import _put, _series


def _round_trip(comic_id: int, *, legacy: bool = False) -> int | None:
    """Trash and restore one comic; ``legacy``: the item has no stored series id (trashed before this fix)."""
    with session_scope() as db:
        item_id = trash.move_to_trash(db, db.get(Comic, comic_id), commit=True).id
    with session_scope() as db:
        item = db.get(TrashItem, item_id)
        snap = json.loads(item.snapshot_json)
        assert db.get(Comic, comic_id).series_id is None
        if legacy:
            snap.pop("series_id")
            item.snapshot_json = json.dumps(snap)
        else:
            assert "series_id" in snap
    with session_scope() as db:
        trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert not comic.trashed
        return comic.series_id


def test_a_restore_keeps_each_of_two_tpb_runs_of_one_name(libs):  # noqa: F811
    with session_scope() as db:
        a = _series(db, "witrest", "Witrest", 2014)
        b = _series(db, "witrest@2017", "Witrest", 2017)
        in_a = [_put(db, a, "tpb", n, y, title=t) for n, y, t in (
            (None, 2019, "Omnibus"), ("1", 2014, "The Glass Harbour"), ("2", 2015, "Lantern Children"),
            ("3", 2026, "Omnibus Volume 3"), ("5", 2022, "Salt Memories"), ("7", 2023, "Three Hares"),
            ("8", 2024, "Quiet Animals"))]
        in_b = [_put(db, b, "tpb", n, y, title=t) for n, y, t in (
            ("3", 2017, "Choir of Crows"), ("4", 2019, "Of Salt and Flame"), ("6", 2021, "Weaver's Lament"))]
        before = {**{c.id: a.id for c in in_a}, **{c.id: b.id for c in in_b}}
    after = {cid: _round_trip(cid) for cid in before}
    assert after == before
    with session_scope() as db:
        assert set(db.scalars(select(Series.key).where(Series.key.like("witrest%")))) == {"witrest", "witrest@2017"}


def test_a_restore_keeps_a_1991_issue_next_to_the_2019_run(libs):  # noqa: F811
    with session_scope() as db:
        old = _series(db, "xfrest", "Xfrest", 1991)
        new = _series(db, "xfrest@2019", "Xfrest", 2019)
        olds = [_put(db, old, "issue", str(n), 1991 + n // 12) for n in (1, 2, 3, 12)]
        news = [_put(db, new, "issue", str(n), 2019 + n // 12, volume=2019) for n in (1, 2, 3)]
        before = {**{c.id: old.id for c in olds}, **{c.id: new.id for c in news}}
    after = {cid: _round_trip(cid) for cid in before}
    assert after == before
    with session_scope() as db:
        assert set(db.scalars(select(Series.key).where(Series.key.like("xfrest%")))) == {"xfrest", "xfrest@2019"}


def test_a_restore_keeps_a_comic_in_a_series_the_run_rule_locked(libs):  # noqa: F811
    with session_scope() as db:
        locked = _series(db, "vnrest@2012", "Vnrest", 2012, year_locked=True, year_locked_by="rule")
        held = [_put(db, locked, "tpb", n, 2018, title=t) for n, t in (("3", "Embers"), ("4", "Lullaby"))]
        other = _series(db, "vnrest@2017", "Vnrest", 2017, year_locked=True, year_locked_by="rule")
        _put(db, other, "tpb", "1", 2017, title="Return Trip")
        _put(db, other, "tpb", "2", 2017, title="Land After Rain")
        held_ids, locked_id = [c.id for c in held], locked.id
    assert [_round_trip(cid) for cid in held_ids] == [locked_id, locked_id]


def test_a_restore_keeps_a_comic_in_a_pinned_series_of_another_name(libs):  # noqa: F811
    with session_scope() as db:
        pinned = _series(db, "pinrestold", "Pinrest Renamed", 2001, name_locked=True)
        comics = [_put(db, pinned, "issue", str(n), 2001) for n in (1, 2)]
        for c in comics:
            c.series_name = "Pinrest Original"  # the files keep their own series name
        pinned_id, ids = pinned.id, [c.id for c in comics]
    assert [_round_trip(cid) for cid in ids] == [pinned_id, pinned_id]


def test_a_restore_whose_series_is_gone_falls_back_to_the_run_rule(libs):  # noqa: F811
    with session_scope() as db:
        alone = _series(db, "gonerest", "Gonerest", 2005)
        comic = _put(db, alone, "issue", "1", 2005)
        comic_id = comic.id
    landed = _round_trip(comic_id)  # its series was emptied and removed by the trash: a new one of its name
    with session_scope() as db:
        assert db.get(Series, landed).key == "gonerest"


def test_a_restore_into_a_series_of_another_name_falls_back(libs):  # noqa: F811
    with session_scope() as db:
        first = _series(db, "renrest", "Renrest", 2010)
        _put(db, first, "issue", "1", 2010)
        moved = _put(db, first, "issue", "2", 2010)
        moved_id = moved.id
        theirs = _series(db, "elsewhererest", "Elsewhererest", 2010)
        _put(db, theirs, "issue", "1", 2010)
        moved.series_id = theirs.id  # an older state: filed under another, unpinned name
        first_id = first.id
    assert _round_trip(moved_id) == first_id  # the run of its own name, as for a new file


def test_a_restore_of_an_item_trashed_before_the_fix_finds_its_run(libs):  # noqa: F811
    with session_scope() as db:
        old = _series(db, "lgrest", "Lgrest", 1991)
        new = _series(db, "lgrest@2019", "Lgrest Two", 2019)  # its own folder
        olds = [_put(db, old, "issue", str(n), 1991) for n in (1, 2, 3)]
        news = [_put(db, new, "issue", str(n), 2019) for n in (1, 2, 3)]
        for c in news:
            c.series_name = "Lgrest"
        before = {**{c.id: old.id for c in olds}, **{c.id: new.id for c in news}}
    after = {cid: _round_trip(cid, legacy=True) for cid in before}
    assert after == before


def test_a_legacy_restore_with_a_shared_folder_uses_the_one_run_of_its_year(libs):  # noqa: F811
    with session_scope() as db:
        a = _series(db, "lyrest", "Lyrest", 2001)
        b = _series(db, "lyrest@2015", "Lyrest", 2015)  # same folder as a
        in_a = [_put(db, a, "tpb", n, y) for n, y in (("1", 2001), ("2", 2003), ("3", 2004))]
        in_b = [_put(db, b, "tpb", n, y) for n, y in (("1", 2015), ("2", 2016), ("3", 2017))]
        before = {**{c.id: a.id for c in in_a[1:]}, **{c.id: b.id for c in in_b[1:]}}
    after = {cid: _round_trip(cid, legacy=True) for cid in before}
    assert after == before


def test_a_restore_keeps_the_run_even_when_its_comicvine_volume_is_another_runs(libs):  # noqa: F811
    """Shape: TPBs matched to the volume a second run of the name is linked to. A restore undoes the
    trash; it does not re-file the comic (a ComicVine match would)."""
    with session_scope() as db:
        a = _series(db, "avrest", "Avrest", 2018, cv_volume_id=7001)
        b = _series(db, "avrest@2024", "Avrest", 2021, cv_volume_id=7002)
        _put(db, b, "tpb", "1", 2024, cv=7002)
        held = [_put(db, a, "tpb", str(n), 2020 + n, cv=7002) for n in (1, 2, 3)]
        ids, a_id = [c.id for c in held], a.id
    assert [_round_trip(cid) for cid in ids] == [a_id] * 3


def test_a_restored_special_still_goes_back_to_the_owners_series(libs):  # noqa: F811
    with session_scope() as db:
        home = _series(db, "sprest", "Sprest", 2003)
        _put(db, home, "issue", "1", 2003)
        special = _put(db, home, "issue", None, 2004, title="Holiday Special")
        special.series_name, special.special = "Other Holiday", True
        sid, home_id = special.id, home.id
    assert _round_trip(sid) == home_id
