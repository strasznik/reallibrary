"""The Home page of a user limited to some libraries is kept between visits like everybody's (``services/home_cache``),
and whatever closes a library or an item closes it there too, with the next request. The shelf "Series to finish" is
made from plain rows, some series at a time."""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app import library_access
from app.api import library as api
from app.db import get_engine, session_scope
from app.main import app
from app.models import Comic, Library, LibraryGrant, OwnPlace, Series, User
from app.services import home_cache
from tests.test_fast_accept import H
from tests.test_library_operations import accounts  # noqa: F401 (fixture)


@pytest.fixture
def reader(accounts):  # noqa: F811
    """(administrator, the limited user's id, their two libraries, one item of each, the reader's Home as text)."""
    admin, uid, a, b, first, second, _extra = accounts
    client = TestClient(app)

    def login():
        assert client.post("/api/auth/login", headers=H, json={
            "username": "sample_reader", "password": "reader-pass-test"}).status_code == 200

    def home() -> str:
        response = client.get("/api/home")
        if response.status_code == 401:  # a change of the rights signs the user out
            login()
            response = client.get("/api/home")
        assert response.status_code == 200
        return response.text

    allow = admin.patch(f"/api/admin/users/{uid}", json={"library_ids": [a, b]}, headers=H)
    assert allow.status_code == 200, allow.text
    return admin, uid, (a, b), (first, second), home


def _outside(sql: str, *args) -> None:
    """Written by another program: no event tells the app."""
    raw = sqlite3.connect(get_engine().url.database, timeout=30)
    raw.execute(sql, args)
    raw.commit()
    raw.close()


def test_the_page_is_kept_and_is_the_page_a_fresh_build_gives(reader):
    _admin, uid, _libraries, _items, home = reader
    page = home()
    assert "AllowedTitle" in page and "OtherTitle" in page
    hits = home_cache.stats["hits"]
    assert home() == page
    assert home_cache.stats["hits"] == hits + 1
    with session_scope() as db:
        user = library_access.bind_user(db, db.get(User, uid))
        assert json.loads(json.dumps(api.build_home(db, user))) == json.loads(page)


def test_a_library_taken_from_the_user_is_gone_at_the_next_visit(reader):
    admin, uid, (a, b), _items, home = reader
    assert "OtherTitle" in home()
    assert admin.patch(f"/api/admin/users/{uid}", json={"library_ids": [a]}, headers=H).status_code == 200
    page = home()
    assert "AllowedTitle" in page and "OtherTitle" not in page
    _outside("DELETE FROM library_grants WHERE user_id = ?", uid)
    assert "Title" not in home()
    with session_scope() as db:
        db.add(LibraryGrant(user_id=uid, library_id=b))
    page = home()
    assert "OtherTitle" in page and "AllowedTitle" not in page


def test_a_library_switched_off_is_gone_at_the_next_visit(reader):
    admin, _uid, (_a, b), _items, home = reader
    assert "OtherTitle" in home()
    assert admin.patch(f"/api/admin/libraries/{b}", json={"enabled": False}, headers=H).status_code == 200
    page = home()
    assert "AllowedTitle" in page and "OtherTitle" not in page
    _outside("UPDATE libraries SET enabled = 1 WHERE id = ?", b)
    assert "OtherTitle" in home()
    _outside("UPDATE libraries SET enabled = 0 WHERE id = ?", b)
    assert "OtherTitle" not in home()


@pytest.mark.parametrize("change", [{"missing": True}, {"trashed": True, "missing": True}, {"library_id": None}],
                         ids=["missing", "trashed or hidden", "moved to a closed library"])
def test_an_item_out_of_reach_is_gone_at_the_next_visit(reader, change, tmp_path):
    _admin, _uid, _libraries, (first, _second), home = reader
    with session_scope() as db:
        closed = Library(name="ClosedShelf", path=str(tmp_path / "Closed"), kind="book")
        db.add(closed)
        db.flush()
        closed_id = closed.id
    try:
        assert "AllowedTitle" in home()
        with session_scope() as db:
            item = db.get(Comic, first)
            for name, value in change.items():
                setattr(item, name, closed_id if value is None else value)
        page = home()
        assert "AllowedTitle" not in page and "OtherTitle" in page
    finally:
        with session_scope() as db:
            db.delete(db.get(Library, closed_id))


def test_one_users_page_is_never_anothers(reader):
    admin, uid, (a, _b), _items, home = reader
    assert admin.patch(f"/api/admin/users/{uid}", json={"library_ids": [a]}, headers=H).status_code == 200
    everything = admin.get("/api/home").text
    assert "OtherTitle" in everything
    assert "OtherTitle" not in home()
    assert admin.get("/api/home").text == everything


def test_what_only_an_administrator_sees_goes_with_the_right(accounts):  # noqa: F811
    """Their cards tell of notes, the first one at once. The right itself is no row that Home reads: it belongs to the kept
    page."""
    _admin, uid, _a, b, *_items = accounts
    with session_scope() as db:
        series = Series(library_id=b, name="Notable Run", key="notable run", cv_issue_count=5)
        db.add(series)
        db.flush()
        for n in (1, 2, 4):
            db.add(Comic(path=f"/none/notable {n}.cbz", library_id=b, series_id=series.id, file_name=f"n{n}.cbz",
                         file_ext=".cbz", number=str(n), number_value=n, format="issue", series_name="Notable Run"))
        series_id = series.id
        db.get(User, uid).is_admin = True

    def told() -> bool:
        with session_scope() as db:
            shelf = api.home(db=db, user=db.get(User, uid))["finish"]
            return next(card["has_notes"] for card in shelf if card["name"] == "Notable Run")

    try:
        assert told() is False
        with session_scope() as db:
            db.add(OwnPlace(kind="series", entity_id=series_id, path="/none/notes/Notable Run"))
        assert told() is True
        with session_scope() as db:
            db.get(User, uid).is_admin = False
        assert told() is False
    finally:
        with session_scope() as db:
            db.query(OwnPlace).filter_by(path="/none/notes/Notable Run").delete()


def test_the_shelf_reads_plain_rows_and_only_the_shown_series_whole(accounts):  # noqa: F811
    """Every item of the library as an object at once took hundreds of MB in a large one."""
    _admin, uid, _a, b, *_items = accounts

    def add(first: int, last: int) -> None:
        with session_scope() as db:
            for s in range(first, last):
                series = Series(library_id=b, name=f"Gapped {s:03}", key=f"gapped {s:03}")
                db.add(series)
                db.flush()
                db.add_all(Comic(path=f"/none/gapped {s} {n}.cbz", library_id=b, series_id=series.id, file_ext=".cbz",
                                 file_name=f"g{s} {n}.cbz", number=str(n), number_value=n, format="issue",
                                 series_name=series.name) for n in (1, 2, 4))

    def objects() -> tuple[int, int, list[str]]:
        made, sent = [], []
        event.listen(Comic, "load", loaded := lambda target, _context: made.append(target.id))
        event.listen(get_engine(), "before_cursor_execute", asked := lambda _c, _cur, sql, *_a: sent.append(sql))
        try:
            with session_scope() as db:
                shelf = api.finish_shelf(db, db.get(User, uid), limit=5)
        finally:
            event.remove(Comic, "load", loaded)
            event.remove(get_engine(), "before_cursor_execute", asked)
        return len(made), len(sent), [card["name"] for card in shelf if card["name"].startswith("Gapped")]

    add(1, 20)
    few, sent, names = objects()
    add(20, 60)
    many, sent_many, names_many = objects()
    assert many == few and sent_many == sent
    assert names_many == names


def test_the_shelf_is_the_same_whatever_the_size_of_a_part(accounts):  # noqa: F811
    """More series than are read at a time: complete ones (not all read), one gap, an ended run with gaps; read, short,
    unnumbered and creative runs stay out."""
    _admin, uid, a, b, *_items = accounts
    kinds = {"Whole": ((1, 2, 3), 3), "Gap": ((1, 2, 4), None), "Ended": ((1, 4, 8), 8), "Open": ((1, 2, 3), 9),
             "Single": ((1,), 1), "Two gaps": ((1, 3, 5), None)}
    with session_scope() as db:
        for i in range(330):
            title, (numbers, total) = list(kinds.items())[i % len(kinds)]
            series = Series(library_id=b, name=f"{title} {i:03}", key=f"{title.lower()} {i:03}", cv_issue_count=total)
            db.add(series)
            db.flush()
            db.add_all(Comic(path=f"/none/shelf {i} {n}.cbz", library_id=b, series_id=series.id, file_ext=".cbz",
                             file_name=f"s{i} {n}.cbz", number=str(n), number_value=n, format="issue",
                             series_name=series.name) for n in numbers)
    with session_scope() as db:
        mine = {s.id: s.name for s in db.scalars(select(Series).where(Series.library_id == b))}
        shelf = [card for card in api.finish_shelf(db, db.get(User, uid), limit=100000) if card["id"] in mine]
        assert [card["name"] for card in shelf] == [
            f"{title} {i:03}" for title in ("Whole", "Gap", "Ended") for i in range(330) if list(kinds)[i % 6] == title]
        assert {card["name"].rsplit(" ", 1)[0]: (card["status"], card["missing"]) for card in shelf} == {
            "Whole": ("complete", []), "Gap": ("one_gap", ["3"]), "Ended": ("ended", ["2", "3", "5", "6", "7"])}
        library_access.bind_user(db, db.get(User, uid))
        user = db.get(User, uid)
        user.limited_libraries = True
        db.add(LibraryGrant(user_id=uid, library_id=a))
        db.flush()
        library_access.bind_user(db, user)
        assert not [card for card in api.finish_shelf(db, user, limit=100000) if card["id"] in mine]
        db.rollback()
