"""A series keeps one volume in several languages, the Dump names the library
series a file joins, an omnibus joins the series of its TPBs, the series page lists the author per item, version
history."""

from sqlalchemy import select

from app.api.common import next_to_read
from app.api.library import get_series
from app.api.manage import _item_dict
from app.db import session_scope
from app.models import Comic, DuplicateGroup, ReadProgress, Series, User
from app.services.filename_parser import parse_filename, series_key, strip_omnibus
from app.services.history import parse_history, version_history
from app.services.duplicates import detect
from app.services.replace import replacement_candidate
from app.services.library import assign_series
from app.services.organizer import propose
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _user(db) -> User:
    return db.scalar(select(User))


def _volume(db, path, number, language, year=2012):
    comic = import_file(db, make_cbz(path))
    comic.format, comic.number, comic.number_value, comic.year, comic.language = "tpb", str(number), float(number), year, language
    comic.series_id = None  # placed as a new file with these values (0.45: a rescan keeps a comic in its run)
    assign_series(db, comic, comic.library)
    db.flush()
    return comic


def test_one_volume_in_two_languages_stays_in_one_series(libs):  # noqa: F811
    folder = libs / "Comics" / "Lang"
    with session_scope() as db:
        en1 = _volume(db, folder / "Polyglot Saga v01 (2012).cbz", 1, "en")
        en2 = _volume(db, folder / "Polyglot Saga v02 (2013).cbz", 2, "en", 2013)
        pl1 = _volume(db, folder / "Polyglot Saga v01 (2015) (PL).cbz", 1, "pl", 2015)  # Polish edition, later year
        assert en1.series_id == en2.series_id == pl1.series_id
        again = _volume(db, folder / "Polyglot Saga v01 (2020).cbz", 1, "en", 2020)  # another English v01: own run
        assert again.series_id != en1.series_id


def test_another_language_is_not_a_duplicate_or_a_replacement(libs):  # noqa: F811
    with session_scope() as db:
        en = _volume(db, libs / "Comics" / "Lang2" / "Twin Tongue v01 (2012).cbz", 1, "en")
        dump_pl = import_file(db, make_cbz(libs / "Dump" / "Twin Tongue v01 (2012) (PL).cbz"))
        dump_pl.format, dump_pl.number_value, dump_pl.language = "tpb", 1.0, "pl"
        dump_en = import_file(db, make_cbz(libs / "Dump" / "Twin Tongue v01 (2012) (scan).cbz"))
        dump_en.format, dump_en.number_value, dump_en.language = "tpb", 1.0, "en"
        db.flush()
        assert replacement_candidate(db, dump_pl) is None
        assert replacement_candidate(db, dump_en).id == en.id
        pl = _volume(db, libs / "Comics" / "Lang2" / "Twin Tongue v01 (2012) (PL).cbz", 1, "pl")
        pl.cover_hash, en.cover_hash = en.cover_hash or "0" * 16, en.cover_hash or "0" * 16  # the same cover art
        db.commit()
        detect(db)
        pair = {en.id, pl.id}
        for group in db.scalars(select(DuplicateGroup)):
            assert not pair <= {m.comic_id for m in group.members}, group.reason


def test_next_skips_a_volume_read_in_another_language(libs):  # noqa: F811
    folder = libs / "Comics" / "Lang3"
    with session_scope() as db:
        en1 = _volume(db, folder / "Next Tongue v01 (2012).cbz", 1, "en")
        pl1 = _volume(db, folder / "Next Tongue v01 (2012) (PL).cbz", 1, "pl")
        en2 = _volume(db, folder / "Next Tongue v02 (2013).cbz", 2, "en", 2013)
        ordered = [en1, pl1, en2]
        progress = {en1.id: ReadProgress(comic_id=en1.id, page=3, completed=True)}
        assert next_to_read(ordered, progress) == en2
        progress[en2.id] = ReadProgress(comic_id=en2.id, page=3, completed=True)
        assert next_to_read(ordered, progress) is None  # the Polish v01 is not "next" after reading the English


def test_strip_omnibus_and_the_parser_agree():
    name = "All-New Night Couriers By Jonathan Mark Example"
    assert strip_omnibus(f"{name} Omnibus") == name
    assert strip_omnibus(f"{name}: Omnibus Edition") == name
    assert strip_omnibus("Omnibus") == "Omnibus"  # nothing left: keep the name
    omnibus = parse_filename(f"{name} Omnibus (2025) (Digital) (Group).cbz")
    tpb = parse_filename(f"{name} vol 1. (2025) (Digital) (Group).cbz")
    assert series_key(omnibus.series) == series_key(tpb.series) == series_key(strip_omnibus(f"{name} Omnibus"))
    assert omnibus.format_hint == "omnibus"


def test_an_omnibus_joins_the_series_of_its_tpbs(libs):  # noqa: F811
    folder = libs / "Comics" / "Example"
    with session_scope() as db:
        tpbs = []
        for n in (1, 2, 3):
            c = import_file(db, make_cbz(folder / f"All-New Night Couriers By Jonathan Mark Example v0{n} (2025).cbz"))
            c.format, c.number, c.number_value = "tpb", str(n), float(n)
            assign_series(db, c, c.library)
            tpbs.append(c)
        omni = import_file(db, make_cbz(folder / "All-New Night Couriers By Jonathan Mark Example Omnibus (2025).cbz"))
        omni.format = "omnibus"
        # what a ComicVine match writes now: the volume "... Omnibus" without the word
        omni.series_name = strip_omnibus("All-New Night Couriers by Jonathan Mark Example Omnibus")
        assign_series(db, omni, omni.library)
        db.flush()
        assert {c.series_id for c in tpbs} == {omni.series_id}


def test_dump_item_names_the_series_it_joins(libs):  # noqa: F811
    with session_scope() as db:
        for n in (12, 13):
            c = import_file(db, make_cbz(libs / "Comics" / "Marvel" / "Epic" / f"Webhead Epic Collection v{n} (2026).cbz"))
            c.format = "tpb"
            assign_series(db, c, c.library)
        lone = import_file(db, make_cbz(libs / "Dump" / "Webhead Epic Collection v11 (2025).cbz"))
        fresh = import_file(db, make_cbz(libs / "Dump" / "Nobody Has This Series v01 (2025).cbz"))
        db.flush()
        hint = _item_dict(propose(db, lone), lone, db)["existing_series"]
        assert hint and hint["joins"] and hint["count"] == 2 and hint["name"] == "Webhead Epic Collection"
        assert _item_dict(propose(db, fresh), fresh, db)["existing_series"] is None


def test_dump_item_points_at_a_series_with_the_same_comicvine_volume(libs):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Marvel" / "Cv" / "Cv Linked Saga v01 (2020).cbz"))
        c.format = "tpb"
        assign_series(db, c, c.library)
        db.flush()
        c.series.cv_volume_id = 991234
        other = import_file(db, make_cbz(libs / "Dump" / "Cv Linked Saga - Subtitle v02 (2021).cbz"))
        other.cv_volume_id = 991234
        db.flush()
        hint = _item_dict(propose(db, other), other, db)["existing_series"]
        assert hint and not hint["joins"] and hint["id"] == c.series_id


def test_series_detail_lists_the_author_per_item(libs):  # noqa: F811
    import json

    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Authors" / "Authored Saga v01 (2020).cbz"))
        c.creators_json = json.dumps({"writer": ["Jane Doe"], "artist": ["Someone Else"]})
        db.flush()
        out = get_series(c.series_id, db, _user(db))
        assert out["comics"][0]["authors"] == ["Jane Doe"]


def test_history_splits_features_and_fixes():
    text = """# History

intro

## Unreleased

## 0.07 — 2026-10-30

### Features

- A new thing
  that wraps.
  - a point
    that wraps too

### Fixes

- A broken thing works.

## 0.01 — 2026-10-26

### Reading

- Old entry without the split.
"""
    versions = parse_history(text)
    assert [v["version"] for v in versions] == ["0.07", "0.01"]  # the empty Unreleased is left out
    v = versions[0]
    assert v["date"] == "2026-10-30"
    assert v["features"] == [{"text": "A new thing that wraps.", "points": ["a point that wraps too"]}]
    assert v["fixes"] == [{"text": "A broken thing works.", "points": []}]
    assert versions[1]["features"][0]["text"] == "Old entry without the split." and versions[1]["fixes"] == []


def test_the_real_history_file_parses():
    versions = version_history()
    assert any(v["version"] == "0.06" for v in versions)
    assert all(v["features"] or v["fixes"] for v in versions)


def test_next_skips_another_language_only_within_one_run(libs):  # noqa: F811
    """Any number, not only #1; issues of two runs with one number are different books."""
    folder = libs / "Comics" / "Lang4"
    with session_scope() as db:
        def issue(name, number, language, cv_volume):
            c = import_file(db, make_cbz(folder / name))
            c.format, c.number, c.number_value, c.language, c.cv_volume_id = "issue", str(number), float(number), language, cv_volume
            return c

        old5_en = issue("Run Tongue 005 (1963).cbz", 5, "en", 101)
        old5_pl = issue("Run Tongue 005 (1963) (PL).cbz", 5, "pl", 101)
        new5_pl = issue("Run Tongue 005 (2018) (PL).cbz", 5, "pl", 202)
        old6_en = issue("Run Tongue 006 (1963).cbz", 6, "en", 101)
        db.flush()
        progress = {old5_en.id: ReadProgress(comic_id=old5_en.id, page=3, completed=True)}
        ordered = [old5_en, old5_pl, old6_en, new5_pl]
        assert next_to_read(ordered, progress) == old6_en  # the Polish #5 of the same run is skipped
        progress[old6_en.id] = ReadProgress(comic_id=old6_en.id, page=3, completed=True)
        assert next_to_read(ordered, progress) == new5_pl  # #5 of another run is another book


def test_an_unnumbered_edition_of_another_year_is_its_own_series(libs):  # noqa: F811
    """'Hollow Lantern' (1991) and its 2017 edition: same name, no number, other year -> two series. Other
    unnumbered books of one series (other titles, an omnibus next to TPBs) stay together."""
    folder = libs / "Comics" / "Lanterns"
    with session_scope() as db:
        def tpb(name, year, title=None, fmt="tpb", cv=None):
            c = import_file(db, make_cbz(folder / name))
            c.format, c.number, c.number_value, c.year, c.title, c.cv_volume_id = fmt, None, None, year, title, cv
            c.series_name, c.series_id = "Hollow Lantern", None  # placed as a new file with these values
            assign_series(db, c, c.library)
            db.flush()
            return c

        old = tpb("Hollow Lantern (1991).cbz", 1991, cv=900101)
        again = tpb("Hollow Lantern (1991) (scan2).cbz", 1991)  # the same year: stays, a duplicate to review
        new = tpb("Hollow Lantern (2017).cbz", 2017, cv=900102)
        other = tpb("Hollow Lantern - Side Story (1995).cbz", 1995, title="Side Story")
        omni = tpb("Hollow Lantern Omnibus (2020).cbz", 2020, fmt="omnibus")
        assert again.series_id == old.series_id
        from app.models import Series
        assert new.series_id != old.series_id and db.get(Series, new.series_id).year == 2017
        assert other.series_id == old.series_id
        # 1.3: an omnibus without evidence of the run it reprints joins the latest run begun by its year
        assert omni.series_id == new.series_id
        # the Dump says the same before the accept
        dump = import_file(db, make_cbz(libs / "Dump" / "Hollow Lantern (2003) GetComics.INFO.cbz"))
        dump.format, dump.number_value, dump.year = "tpb", None, 2003
        db.flush()
        assert dump.series_name == "Hollow Lantern"  # the site tag is not part of the name
        item = propose(db, dump)
        item.format, item.year, item.number = "tpb", 2003, None
        assert _item_dict(item, dump, db)["existing_series"] is None  # a new series, not "joins"


def test_a_tpb_never_becomes_an_issue_of_a_monthly_from_another_decade():
    """A "Night Rider Vol. 02 (2007)" TPB must not match issue #2 of Night Rider (1990): a monthly's deck saying
    "second volume" does not make it a collected-edition run."""
    from app.services import comicvine

    class FakeCv:
        vol = {"id": 900201, "name": "Night Rider", "start_year": "1990", "count_of_issues": 80,
               "deck": "The second volume of Night Rider, starring Dan Example.", "publisher": {"name": "Marvel"}}
        trades = {"id": 77, "name": "Night Rider", "start_year": "2007", "count_of_issues": 6,
                  "deck": "Trade paperback collections.", "publisher": {"name": "Marvel"}}

        def __init__(self, volumes):
            self.volumes = {v["id"]: v for v in volumes}

        def volume(self, vid):
            return self.volumes[vid]

        def search_volumes(self, _name):
            return list(self.volumes.values())

        def find_issue(self, vid, number):
            return {"id": vid * 1000 + int(number)}

        def issue(self, iid):
            vid = iid // 1000
            year = self.volumes[vid]["start_year"]
            return {"id": iid, "issue_number": str(iid % 1000), "volume": {"id": vid, "name": "Night Rider"},
                    "cover_date": f"{year}-03-01"}

    monthly_only = FakeCv([FakeCv.vol])
    meta = comicvine.auto_match(monthly_only, series="Night Rider", number="2", year=2007, publisher="Marvel", fmt="tpb")
    assert meta is None or not meta.cv_issue_id  # never "issue #2 of 1990"
    pinned = comicvine.auto_match(monthly_only, series="Night Rider", number="2", year=2007, publisher="Marvel",
                                  fmt="tpb", pin_volume=900201)
    assert pinned is None or not pinned.cv_issue_id
    with_trades = FakeCv([FakeCv.trades])
    ok = comicvine.auto_match(with_trades, series="Night Rider", number="2", year=2007, publisher="Marvel", fmt="tpb")
    assert ok.cv_issue_id == 77002  # a real collected-edition run still gives the book its issue


def test_one_comicvine_series_does_not_merge_two_tpb_lines(libs):  # noqa: F811
    folder = libs / "Comics" / "Riders"
    with session_scope() as db:
        def tpb(name, number, year):
            c = import_file(db, make_cbz(folder / name))
            c.format, c.number, c.number_value, c.year, c.cv_volume_id = "tpb", str(number), float(number), year, 900201
            c.series_name, c.series_id = "Night Rider", None  # placed as a new file with these values
            assign_series(db, c, c.library)
            db.flush()
            return c

        a2 = tpb("Night Rider Vol. 02 (2007).cbz", 2, 2007)
        a2.series.cv_volume_id = 900201
        a3 = tpb("Night Rider Vol. 03 (2008).cbz", 3, 2008)
        b2 = tpb("Night Rider Vol. 2 (2014).cbz", 2, 2014)
        assert a3.series_id == a2.series_id
        assert b2.series_id != a2.series_id  # Vol. 2 is already there from 2007: another line


def test_newest_oldest_by_series_start(libs):  # noqa: F811
    """Series: the one with the newest book first (not the year its run began); comics: year, then month."""
    from app.api.library import list_comics, list_series

    folder = libs / "Comics" / "Sorting"
    with session_scope() as db:
        def add(name, series, year, month=None):
            c = import_file(db, make_cbz(folder / name))
            c.series_name, c.year, c.month = series, year, month
            assign_series(db, c, c.library)
            db.flush()
            return c

        add("Old Run Sorter 001 (1963).cbz", "Old Run Sorter", 1963)
        newest = add("Old Run Sorter 700 (2026).cbz", "Old Run Sorter", 2026, 3)
        add("Mid Sorter 001 (2015).cbz", "Mid Sorter", 2015)
        early = add("Mid Sorter 002 (2026).cbz", "Mid Sorter", 2026, 1)
        db.commit()
        user = _user(db)
        lib = newest.library_id
        # 0.54: newest / oldest go by the year the series began only, never by its latest book
        for sort, rev in (("year_desc", True), ("year_asc", False)):
            rows = list_series(library_id=lib, q="Sorter", sort=sort, status=None, publisher_id=None, db=db,
                               user=user)
            years = [s["year"] for s in rows]
            assert years == sorted(years, reverse=rev), (sort, [(s["name"], s["year"]) for s in rows])
            items = list_comics(library_id=lib, q="Sorter", sort=sort, status=None, tag=None, format=None,
                                series_id=None, publisher_id=None, language=None, offset=0, limit=60, db=db,
                                user=user)["items"]
            starts = [db.get(Series, db.get(Comic, c["id"]).series_id).year for c in items]
            assert starts == sorted(starts, reverse=rev), sort
        mid = db.get(Series, early.series_id)
        assert mid.year == 2015
        ids = [c["id"] for c in list_comics(library_id=lib, q="Mid Sorter", sort="year_desc", status=None, tag=None,
                                            format=None, series_id=None, publisher_id=None, language=None,
                                            offset=0, limit=60, db=db, user=user)["items"]]
        assert len(ids) == 2  # one series, one start year: by number, not by each book's own year


def test_history_heading_with_the_date_in_brackets():
    """`## 1.0 (2026-01-02)` is the format HISTORY.md uses: the version and the date are told apart."""
    text = "## Unreleased\n\n## 1.0 (2026-01-02)\n### Features\n- One.\n\n## 0.9 — 2025-12-01\n- Two.\n"
    versions = parse_history(text)
    assert [(v["version"], v["date"]) for v in versions] == [("1.0", "2026-01-02"), ("0.9", "2025-12-01")]
