"""A magazine on its series page (services/magazines.py ``parent_magazine``, ``reread``; api/library.py): the count
of its specials, a special filed as a magazine of its own, issue numbers written "01" and "1". Invented files."""

from pathlib import Path

import pytest

from app import settings_store
from app.db import session_scope
from app.models import Comic, OrganizeItem, Series, SeriesMerge
from app.services import magazines, series_merge
from app.services.filename_parser import series_key
from app.services.library import locked_fields
from tests.test_file_safety_0_26 import H
from tests.test_magazine_specials_volumes import _admin
from tests.test_magazines import _dump, _mag_lib, _pdf
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _empty_magazines(libs):  # noqa: F811
    """One database for the whole run: each test starts with no invented magazine in it."""
    def clear():
        with session_scope() as db:
            for s in db.query(Series).filter(Series.name.like("Zz%"), Series.library_id == _mag_lib(db, libs).id):
                db.query(Comic).filter_by(series_id=s.id).delete()
                db.query(SeriesMerge).filter_by(target_id=s.id).delete()
                db.delete(s)
    clear()
    yield
    clear()


def _series(db, lib, name) -> Series:
    s = Series(library_id=lib.id, name=name, key=series_key(name))
    db.add(s)
    db.flush()
    return s


def _issue(db, lib, series, number, year=None, ext=".pdf", **kw) -> Comic:
    name = kw.pop("file", None) or " ".join(str(x) for x in (series.name, number or kw.get("title"), year) if x) + ext
    c = Comic(library_id=lib.id, series_id=series.id, series_name=series.name, number=number,
              number_value=float(number) if number else None, year=year, path=str(Path(lib.path) / name), file_name=name,
              file_ext=ext, file_size=1, file_mtime=0.0, format="issue", collected_status="na", **kw)
    db.add(c)
    db.flush()
    return c


def test_the_card_and_the_page_count_the_specials(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        s = _series(db, mags, "Zz Moto Weekly")
        _issue(db, mags, s, "01", 2021)
        _issue(db, mags, s, "4", 2021)
        _issue(db, mags, s, None, 2022, title="Touring Guide", special=True)
        sid, lid = s.id, mags.id
        db.commit()
    admin = _admin()
    page = admin.get(f"/api/series/{sid}").json()
    assert (len(page["specials"]), len(page["comics"]), page["parent_magazine"]) == (1, 2, None)
    cards = admin.get("/api/series", params={"library_id": lid}).json()
    card = next(x for x in (cards["items"] if isinstance(cards, dict) else cards) if x["id"] == sid)
    assert (card["count"], card["special_count"]) == (3, 1)


@pytest.mark.parametrize("name, number, title, becomes", [
    ("Zz Moto Weekly Extra", "06", None, "Extra 6"),
    ("Zz Moto Weekly - How to Buy a Scooter", None, None, "How to Buy a Scooter"),
    ("Zz Moto Weekly Bonus", None, "Bonus with a Map", "Bonus with a Map"),
])
def test_a_special_filed_as_a_magazine_goes_into_its_magazine_and_back(libs, name, number, title, becomes):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        main = _series(db, mags, "Zz Moto Weekly")
        _issue(db, mags, main, "1", 2021)
        extra = _series(db, mags, name)
        c = _issue(db, mags, extra, number, 2010, title=title)
        main_id, extra_id, cid, locks = main.id, extra.id, c.id, c.locked_fields_json
        db.commit()
    admin = _admin()
    parent = admin.get(f"/api/series/{extra_id}").json()["parent_magazine"]
    assert (parent["id"], parent["name"]) == (main_id, "Zz Moto Weekly")
    assert [(i["special"], i["number"], i["title"]) for i in parent["items"]] == [(True, None, becomes)]
    res = admin.post(f"/api/series/{extra_id}/into-magazine", headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert (c.series_id, c.special, c.number, c.title) == (main_id, True, None, becomes)
        assert {"special", "title", "number"} <= set(locked_fields(c))
        assert db.get(Series, extra_id) is None
    res = admin.post(f"/api/series-merges/{res.json()['merge_id']}/undo", headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert (c.series_name, c.special, c.number, c.title) == (name, False, number, title)
        assert c.locked_fields_json == locks


def test_files_filed_beside_their_magazine_are_listed_joined_and_given_back(libs):  # noqa: F811
    """What an older version filed under the whole file name: a title of the shipped list marked "specials"."""
    names = {
        "Retro Gamer UK 2018": dict(number="187", year=2018, title="Retro Gamer UK 187 2018",
                                    file="Retro Gamer UK 2018 187 (2018).pdf", original_name="Retro_Gamer_UK_187_2018.pdf"),
        "Retro Gamer The Book of Hedgehogs - 7th Edition": dict(
            number=None, year=2019, title="example.net", file="Retro Gamer The Book of Hedgehogs - 7th Edition (2019).pdf",
            original_name="Retro Gamer The Book of Hedgehogs - 7th Edition, 2019.pdf"),
        "Retro Gamer The 16-Bit Book": dict(number=None, year=2017, file="Retro Gamer The 16-Bit Book (2017).pdf",
                                            original_name="Retro Gamer The 16-Bit Book [2016].pdf"),
        "Retro Gamer All You Want To Know About - Pocket Beasts 3rd Edition 2019": dict(
            number=None, year=2019, title="Retro Gamer All You Want To Know About - Pocket Beasts 3rd Edition 2019",
            file="Retro Gamer All You Want To Know About - Pocket Beasts 3rd Edition 2019 (2019).pdf"),
        "Retro Gamer 40 Pixel Heroes": dict(number=None, year=2019, title="40 Pixel Heroes", special=True,
                                            file="Retro Gamer 40 Pixel Heroes - 40 Pixel Heroes (2019).pdf"),
    }
    expected = {
        "Retro Gamer UK 2018": (False, "187", None, 2018),
        "Retro Gamer The Book of Hedgehogs - 7th Edition": (True, None, "The Book of Hedgehogs", 2019),
        "Retro Gamer The 16-Bit Book": (True, None, "The 16-Bit Book", 2016),
        "Retro Gamer All You Want To Know About - Pocket Beasts 3rd Edition 2019":
            (True, None, "All You Want To Know About Pocket Beasts", 2019),
        "Retro Gamer 40 Pixel Heroes": (True, None, "40 Pixel Heroes", 2019),
    }
    fields = ("series_name", "special", "number", "title", "year", "month", "edition", "locked_fields_json")

    def state(db):
        return {c.id: tuple(getattr(c, f) for f in fields) for c in db.query(Comic).filter(Comic.id.in_(ids))}

    with session_scope() as db:
        mags = _mag_lib(db, libs)
        for s in db.query(Series).filter_by(library_id=mags.id).filter(Series.name.like("Retro%")):
            s.name = s.name.replace("Retro", "Zz Old", 1)  # left by other tests
            s.key = series_key(s.name)
        main = _series(db, mags, "Retro Gamer")
        _issue(db, mags, main, "1", 2004)
        _issue(db, mags, _series(db, mags, "Retro Gamer Deutschland"), "1", 2012)  # a country's edition: its own
        ids = [_issue(db, mags, _series(db, mags, name), **kw).id for name, kw in names.items()]
        before, main_id, lib_id = state(db), main.id, mags.id
        db.commit()
    admin = _admin()
    url = f"/api/libraries/{lib_id}/magazines-to-join"
    listed = [x for x in admin.get(url).json()["items"] if x["name"].startswith("Retro")]
    assert {x["name"]: [tuple(i[f] for f in ("special", "number", "title", "year")) for i in x["items"]] for x in listed} \
        == {k: [v] for k, v in expected.items()}
    assert {x["target"]["id"] for x in listed} == {main_id}
    with session_scope() as db:
        assert state(db) == before  # a proposal writes nothing
    merges = [admin.post(f"/api/series/{x['id']}/into-magazine", headers=H).json()["merge_id"] for x in listed]
    with session_scope() as db:
        got = {names_: (c.special, c.number, c.title, c.year) for names_, c in
               zip(names, (db.get(Comic, i) for i in ids))}
        assert got == expected and {db.get(Comic, i).series_id for i in ids} == {main_id}
        assert db.get(Comic, ids[1]).edition == "7th Edition"
    after = admin.get(url).json()
    assert not [x for x in after["items"] if x["name"].startswith("Retro")]
    assert {x["merge_id"] for x in after["joined"]} >= set(merges)
    for m in reversed(merges):
        assert admin.post(f"/api/series-merges/{m}/undo", headers=H).status_code == 200
    with session_scope() as db:
        assert state(db) == before
        assert not {x["merge_id"] for x in series_merge.reread_merges(db, lib_id)} & set(merges)
        series = {s.name: s.id for s in db.query(Series).filter_by(library_id=lib_id)}
    # "a magazine of its own": not offered again
    kept = series["Retro Gamer The 16-Bit Book"]
    assert admin.post(f"/api/series/{kept}/own-magazine", headers=H).status_code == 200
    assert kept not in [x["id"] for x in admin.get(url).json()["items"]]
    assert admin.get(f"/api/series/{kept}").json()["parent_magazine"] is None
    with session_scope() as db:
        settings_store.set_setting(db, magazines.APART, [])
        s = db.get(Series, series["Retro Gamer 40 Pixel Heroes"])
        s.name_locked, s.name_locked_by = True, "owner"  # a name the user set stays
        db.flush()
        assert s.id not in [x["id"] for x in magazines.misfiled(db, lib_id)]
        for s in db.query(Series).filter(Series.library_id == lib_id, Series.name.like("Retro Gamer%")):
            db.query(Comic).filter_by(series_id=s.id).delete()
            db.query(SeriesMerge).filter_by(target_id=s.id).delete()
            db.delete(s)
        db.commit()


def test_locked_values_of_a_file_stay_when_it_joins():
    c = Comic(file_name="Zz Moto Weekly - Bikes (2019).pdf", number=None, year=2018, title="My name", special=False,
              locked_fields_json='["title", "year", "special"]')
    new = magazines.reread(c, "Zz Moto Weekly", "Bikes")
    assert (new["special"], new["title"], new.get("year")) == (False, "My name", None)


def test_a_magazine_of_its_own_is_not_offered(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        main = _series(db, mags, "Zz Moto Weekly")
        extra = _series(db, mags, "Zz Moto Weekly Extra")  # numbered over several years
        _issue(db, mags, extra, "1", 2010)
        _issue(db, mags, extra, "2", 2011)
        lone = _series(db, mags, "Zzcycle Extra")  # no Zzcycle in the library
        assert [magazines.parent_magazine(db, s) for s in (main, extra, lone)] == [None, None, None]
        main_id = main.id
        db.commit()
    assert _admin().post(f"/api/series/{main_id}/into-magazine", headers=H).status_code in (400, 409)


def test_the_special_route_works_on_a_dump_card(libs):  # noqa: F811
    with session_scope() as db:
        _mag_lib(db, libs)
        comic, _ = _dump(db, _pdf(libs / "Dump" / "Retro Gamer 253 Pixel Years (2023).pdf"))
        cid = comic.id
        db.commit()
    res = _admin().post(f"/api/comics/{cid}/special", json={"special": False}, headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        item = db.query(OrganizeItem).filter_by(comic_id=cid).one()
        assert not db.get(Comic, cid).special and (item.number, item.title) == ("253", "Pixel Years")


def test_a_padded_number_is_the_same_issue(libs):  # noqa: F811
    assert [magazines.plain_number(x) for x in ("01", "007-008", "2024-11-16", "12A", None)] \
        == ["1", "7-8", "2024-11-16", "12A", ""]
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        s = _series(db, mags, "Zz Moto Weekly")
        old = _issue(db, mags, s, "01", 2021, ext=".epub")
        comic, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / "Zz Moto Weekly 1 2021.pdf"))
        assert item.number == "1" and magazines._same_issue(db, mags, item, comic).id == old.id


def test_the_list_of_specials_filed_apart_reads_the_titles_once(libs, monkeypatch):  # noqa: F811
    from app.services import data_lists

    made, merge = [], magazines._merge_known
    monkeypatch.setattr(magazines, "_merge_known", lambda titles: made.append(1) or merge(titles))
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        names = ["Zz Moto Weekly", "Zz Moto Weekly Extra", "Zz Moto Weekly - Tyres", "ZzMotoWeekly - Brakes", "Zz Harbour News",
                 *(f"Zz Paper {chr(97 + i)}{chr(97 + i)}" for i in range(26))]
        ids = {name: _series(db, mags, name).id for name in names}

        def apart():
            made.clear()
            return {x["name"]: x["target"]["name"] for x in magazines.misfiled(db, mags.id) if x["id"] in ids.values()}

        weekly = "Zz Moto Weekly"
        assert apart() == dict.fromkeys(["Zz Moto Weekly Extra", "Zz Moto Weekly - Tyres", "ZzMotoWeekly - Brakes"], weekly)
        assert len(made) <= 2  # not one table for each series
        monkeypatch.setitem(data_lists._overlays, "extra_magazine_titles", ("Zz Moto Weekly - Tyres",))
        assert set(apart()) == {"Zz Moto Weekly Extra", "ZzMotoWeekly - Brakes"}  # the user says it is a title


def test_a_number_alone_names_no_issue_of_a_magazine_that_starts_again_every_year(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        again, on = _series(db, mags, "Zz Moto Weekly"), _series(db, mags, "Zz Harbour News")
        issues = {(y, n): _issue(db, mags, again, str(n), y) for y in (2021, 2022, 2023) for n in range(1, 13)}
        running = {n: _issue(db, mags, on, str(n), 2014 + n // 12) for n in range(90, 126)}

        def same(name: str):
            comic, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / f"{name}.pdf"))
            comic.file_ext = ".epub"  # another type than the library's
            found = magazines._same_issue(db, mags, item, comic)
            return item, comic, found and found.id

        item, comic, found = same("Zz Moto Weekly 3")
        assert (item.number, item.year, found) == ("3", None, None)
        assert magazines.destination(mags, item, comic, db).name == "Zz Moto Weekly 003.epub"  # not the name of 2021
        assert same("Zz Moto Weekly 3 2022")[2] == issues[2022, 3].id
        assert same("Zz Harbour News 101")[2] == running[101].id  # one numbering: the number is enough


def test_the_old_ocr_status_is_cleared_at_one_start_only(libs):  # noqa: F811
    from app import main

    with session_scope() as db:
        passes = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [p for p in passes if p != "magazine_collected_status"])
        mags = _mag_lib(db, libs)
        c = _issue(db, mags, _series(db, mags, "Zz Moto Weekly"), "1")
        c.collected_status, cid = "failed", c.id
        db.commit()
    main._magazine_ocr_once()
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert c.collected_status == "na"
        c.collected_status = "failed"
        db.commit()
    main._magazine_ocr_once()
    with session_scope() as db:
        assert db.get(Comic, cid).collected_status == "failed"
        settings_store.set_setting(db, "_startup_passes_done", passes)
