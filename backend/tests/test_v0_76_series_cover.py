"""0.76: a series cover chosen by hand (``Series.cover_comic_id``,
``PUT /api/series/{id}/cover``, services/series_cover.py). The series cards, the series page, OPDS and Home show the
chosen item's current cover; a chosen comic that left the series falls back to the automatic cover."""

import re

from sqlalchemy import create_engine, text

from app.db import session_scope
from app.migrations import ADD_COLUMNS
from app.models import Comic, Series
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_29 import _admin, _epub_pdf_book, _reader


def _series(libs, name: str, n: int = 3) -> tuple[int, list[int]]:  # noqa: F811
    folder = libs / "Comics" / "Marvel" / name
    with session_scope() as db:
        comics = [import_file(db, make_cbz(folder / f"{name} {i:03d} (2020).cbz")) for i in range(1, n + 1)]
        db.commit()
        assert len({c.series_id for c in comics}) == 1
        return comics[0].series_id, [c.id for c in comics]


def _card(client, series_id: int) -> dict:
    with session_scope() as db:
        library_id = db.get(Series, series_id).library_id
    cards = client.get(f"/api/series?library_id={library_id}&limit=500").json()
    cards = cards["items"] if isinstance(cards, dict) else cards
    return next(c for c in cards if c["id"] == series_id)


def _comic_cover(client, comic_id: int) -> str:
    return client.get(f"/api/comics/{comic_id}").json()["cover_url"]


def test_set_shows_the_chosen_cover_everywhere_then_reset(libs):  # noqa: F811
    series_id, ids = _series(libs, "Zcover Saga")
    admin = _admin()
    automatic = _card(admin, series_id)["cover_url"]
    assert automatic == _comic_cover(admin, ids[0])
    page = admin.get(f"/api/series/{series_id}").json()
    assert page["cover_url"] == automatic and page["cover_comic_id"] is None
    # the comic page offers the action for every item but the chosen one
    assert admin.get(f"/api/comics/{ids[1]}").json()["series_cover"] == {"series_id": series_id, "chosen": False, "items": 3}  # 0.77: items

    res = admin.put(f"/api/series/{series_id}/cover", json={"comic_id": ids[1]}, headers=H)
    assert res.status_code == 200, res.text
    chosen = _comic_cover(admin, ids[1])
    assert res.json()["cover_url"] == chosen and res.json()["cover_comic_id"] == ids[1]
    # the address changes (another comic's id and its own ?v=): browsers and caches load the new picture
    assert _card(admin, series_id)["cover_url"] == chosen != automatic
    assert _card(_reader(), series_id)["cover_url"] == chosen  # every user sees the series cover
    assert admin.get(f"/api/comics/{ids[1]}").json()["series_cover"]["chosen"] is True
    assert admin.get(f"/api/comics/{ids[0]}").json()["series_cover"]["chosen"] is False
    with session_scope() as db:
        assert db.get(Series, series_id).cover_comic_id == ids[1]

    res = admin.put(f"/api/series/{series_id}/cover", json={"comic_id": None}, headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["cover_comic_id"] is None and res.json()["cover_url"] == automatic
    assert _card(admin, series_id)["cover_url"] == automatic


def test_the_chosen_comic_own_cover_page_is_used(libs):  # noqa: F811
    series_id, ids = _series(libs, "Zcover Pagechoice")
    admin = _admin()
    admin.put(f"/api/series/{series_id}/cover", json={"comic_id": ids[2]}, headers=H)
    before = _card(admin, series_id)["cover_url"]
    res = admin.put(f"/api/comics/{ids[2]}/cover", json={"page": 1}, headers=H)  # that comic's cover: page 2
    assert res.status_code == 200, res.text
    after = _card(admin, series_id)["cover_url"]
    assert after == res.json()["cover_url"] != before  # its current cover, under a new address


def test_home_cache_drops_its_pages(libs):  # noqa: F811
    from app.services import home_cache

    series_id, ids = _series(libs, "Zcover Homeshelf")
    admin = _admin()
    assert admin.get("/api/home").status_code == 200  # a page kept by the Home cache from here
    before = home_cache.version()
    assert admin.put(f"/api/series/{series_id}/cover", json={"comic_id": ids[2]}, headers=H).status_code == 200
    assert home_cache.version() > before  # the next Home page is built again: its series cards show the new cover
    chosen = _comic_cover(admin, ids[2])
    cards = [s for shelf in admin.get("/api/home").json().values() if isinstance(shelf, list)
             for s in shelf if isinstance(s, dict) and s.get("id") == series_id and "next_comic_id" in s]
    assert all(c["cover_url"] == chosen for c in cards)


def test_trashed_or_moved_cover_falls_back_without_error(libs):  # noqa: F811
    series_id, ids = _series(libs, "Zcover Fallback")
    other_id, other_ids = _series(libs, "Zcover Elsewhere", n=1)
    admin = _admin()
    automatic = _card(admin, series_id)["cover_url"]

    assert admin.put(f"/api/series/{series_id}/cover", json={"comic_id": ids[1]}, headers=H).status_code == 200
    with session_scope() as db:  # moved to another series (an edit, a merge, a Dump re-sort)
        db.get(Comic, ids[1]).series_id = other_id
        db.commit()
    assert _card(admin, series_id)["cover_url"] == automatic
    page = admin.get(f"/api/series/{series_id}")
    assert page.status_code == 200 and page.json()["cover_comic_id"] is None
    assert page.json()["cover_url"] == automatic
    assert admin.get(f"/opds/series/{series_id}").status_code == 200
    # the other series keeps its own automatic cover (the pointer belongs to the first series)
    assert _card(admin, other_id)["cover_url"] == _comic_cover(admin, other_ids[0])

    assert admin.put(f"/api/series/{series_id}/cover", json={"comic_id": ids[2]}, headers=H).status_code == 200
    res = admin.post(f"/api/comics/{ids[2]}/trash", headers=H)
    assert res.status_code == 200, res.text
    assert _card(admin, series_id)["cover_url"] == automatic
    page = admin.get(f"/api/series/{series_id}")
    assert page.status_code == 200 and page.json()["cover_comic_id"] is None


def test_a_deleted_comic_clears_the_choice(libs):  # noqa: F811
    series_id, ids = _series(libs, "Zcover Deleted")
    admin = _admin()
    admin.put(f"/api/series/{series_id}/cover", json={"comic_id": ids[1]}, headers=H)
    with session_scope() as db:
        db.delete(db.get(Comic, ids[1]))
        db.commit()
    with session_scope() as db:  # ids come back: the pointer must not outlive its comic
        assert db.get(Series, series_id).cover_comic_id is None


def test_a_comic_of_another_series_or_a_book_format_is_refused(libs):  # noqa: F811
    series_id, ids = _series(libs, "Zcover Mine")
    other_id, other_ids = _series(libs, "Zcover Theirs", n=1)
    admin = _admin()
    res = admin.put(f"/api/series/{series_id}/cover", json={"comic_id": other_ids[0]}, headers=H)
    assert res.status_code == 400
    assert admin.put(f"/api/series/{series_id}/cover", json={"comic_id": 999999}, headers=H).status_code == 404
    assert admin.put("/api/series/999999/cover", json={"comic_id": ids[0]}, headers=H).status_code == 404
    with session_scope() as db:
        assert db.get(Series, series_id).cover_comic_id is None

    epub_id, pdf_id, book_series = _epub_pdf_book(libs, "Zcover Bookformats")
    # a multi-format book is one item: its own row, never its other format
    assert admin.put(f"/api/series/{book_series}/cover", json={"comic_id": pdf_id}, headers=H).status_code == 400
    assert admin.get(f"/api/comics/{pdf_id}").json()["series_cover"] is None
    assert admin.get(f"/api/comics/{epub_id}").json()["series_cover"] == {"series_id": book_series, "chosen": False, "items": 1}  # 0.77: items
    res = admin.put(f"/api/series/{book_series}/cover", json={"comic_id": epub_id}, headers=H)
    assert res.status_code == 200 and res.json()["cover_comic_id"] == epub_id


def test_only_an_admin_may_choose(libs):  # noqa: F811
    series_id, ids = _series(libs, "Zcover Readeronly")
    reader = _reader()
    assert reader.put(f"/api/series/{series_id}/cover", json={"comic_id": ids[1]}, headers=H).status_code == 403
    assert reader.get(f"/api/comics/{ids[1]}").json()["series_cover"] is None  # no action offered
    with session_scope() as db:
        assert db.get(Series, series_id).cover_comic_id is None


def test_opds_library_feed_uses_the_chosen_cover(libs):  # noqa: F811
    series_id, ids = _series(libs, "Zcover Opdsfeed")
    admin = _admin()
    with session_scope() as db:
        library_id = db.get(Series, series_id).library_id

    def thumb() -> str:
        feed = admin.get(f"/opds/libraries/{library_id}?page=0")
        pages = [feed.text]
        page = 1
        while 'rel="next"' in pages[-1] and page < 50:
            pages.append(admin.get(f"/opds/libraries/{library_id}?page={page}").text)
            page += 1
        whole = "".join(pages)
        entry = whole[whole.index(f"urn:reallibrary:series:{series_id}<"):]
        return re.search(r'opds-spec.org/image/thumbnail" href="([^"]+)"', entry[:entry.index("</entry>")]).group(1)

    assert f"/comics/{ids[0]}/thumb.jpg" in thumb()
    admin.put(f"/api/series/{series_id}/cover", json={"comic_id": ids[2]}, headers=H)
    assert f"/comics/{ids[2]}/thumb.jpg" in thumb()


def test_migration_adds_the_column_and_a_delete_clears_it(tmp_path):
    ddl = next(d for t, c, d in ADD_COLUMNS if (t, c) == ("series", "cover_comic_id"))
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("CREATE TABLE comics (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT)"))
        conn.execute(text("INSERT INTO comics (id) VALUES (7)"))
        conn.execute(text("INSERT INTO series (id, name) VALUES (1, 'x')"))
        conn.execute(text(f"ALTER TABLE series ADD COLUMN cover_comic_id {ddl}"))
        conn.execute(text("UPDATE series SET cover_comic_id = 7"))
        conn.execute(text("DELETE FROM comics WHERE id = 7"))
        assert conn.execute(text("SELECT cover_comic_id FROM series")).scalar() is None
    engine.dispose()
