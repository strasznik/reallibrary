"""Saved views of a library page (services/saved_views.py, api/saved_views.py): per user, checked parameters, only
libraries the user may open, rename / update / reorder / delete, gone with their library."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.db import session_scope
from app.models import Library, SavedView, User
from app.services import saved_views
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True, scope="module")
def _own_libraries():
    """The libraries made here (fake paths) go again: later tests pick a comic library of the shared database."""
    yield
    with session_scope() as db:
        db.execute(delete(Library).where(Library.path.like("/nonexistent/views/%")))


def _client(name: str, admin: bool = False) -> TestClient:
    from app.main import app
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == name)) is None:
            db.add(User(username=name, password_hash=hash_password(f"{name}-pass-1"), is_admin=admin))
    client = TestClient(app)
    client.__enter__()
    assert client.post("/api/auth/login", json={"username": name, "password": f"{name}-pass-1"}, headers=H).status_code == 200
    return client


def _lib(name: str, kind: str = "comic", **kw) -> int:
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == name))
        if lib is None:
            lib = Library(name=name, path=f"/nonexistent/views/{name}", kind=kind, **kw)
            db.add(lib)
            db.flush()
        return lib.id


def _save(client, library_id, name, **params):
    return client.post("/api/saved-views", json={"library_id": library_id, "name": name, "params": params}, headers=H)


def test_a_view_keeps_the_layout_and_the_checked_filters(libs):  # noqa: F811
    client = _client("views-reader")
    lib = _lib("Views Comics")
    res = _save(client, lib, "  Night   Owl · TPB ", view="comics", format=["tpb", "omnibus", "tpb"], q=" night  owl ",
                sort="release_asc", status="unread", language="en", junk="x")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["name"] == "Night Owl · TPB" and body["library_name"] == "Views Comics"
    assert body["params"] == {"view": "comics", "format": "tpb,omnibus", "q": "night owl", "sort": "release_asc",
                              "status": "unread", "language": "en"}
    listed = client.get("/api/saved-views", params={"library_id": lib}, headers=H).json()
    assert [v["name"] for v in listed] == ["Night Owl · TPB"]
    # the series layout keeps no language (the Series layout has no such filter) and takes its own sorts
    res = _save(client, lib, "Series", view="series", sort="year_asc", language="en", format="omnibus")
    assert res.json()["params"] == {"view": "series", "sort": "year_asc", "format": "omnibus"}


def test_wrong_values_are_refused(libs):  # noqa: F811
    client = _client("views-reader")
    lib = _lib("Views Comics")
    for params, msg in (({"view": "table"}, "Unknown layout"), ({"format": "artbook"}, "Unknown format"),
                        ({"sort": "pages_desc"}, "Unknown sort"),  # a Covers sort in the Series layout
                        ({"view": "comics", "language": "english!"}, "Unknown language"),
                        ({"status": "maybe"}, "Unknown reading status"), ({"q": "x" * 201}, "too long")):
        res = _save(client, lib, "Bad", **params)
        assert res.status_code == 400 and msg in res.json()["detail"], (params, res.text)
    assert _save(client, lib, "   ").status_code == 400
    assert _save(client, lib, "x" * 101).status_code == 400
    manga = _lib("Views Manga", "manga")
    assert _save(client, manga, "Story arcs", format="story_arc").status_code == 400  # no story arcs in manga
    assert _save(client, manga, "Volumes", format="manga").status_code == 200


def test_names_are_unique_per_library_whatever_the_case(libs):  # noqa: F811
    client = _client("views-names")
    lib, other = _lib("Views Comics"), _lib("Views Manga", "manga")
    assert _save(client, lib, "Space Opera").status_code == 200
    res = _save(client, lib, "space opera")
    assert res.status_code == 400 and "already have a view" in res.json()["detail"]
    assert _save(client, other, "Space Opera").status_code == 200  # another library: fine


def test_only_libraries_the_user_may_open(libs):  # noqa: F811
    client = _client("views-reader")
    with session_scope() as db:
        dump = db.scalar(select(Library.id).where(Library.is_dump.is_(True)))
    off = _lib("Views Off", enabled=False)
    audio = _lib("Views Audio", "audiobook")
    for lib in (dump, off, audio, 987654):
        assert _save(client, lib, "Nope").status_code == 404, lib
    # a library switched off later: its views stay stored but are not listed
    on = _lib("Views Later Off")
    assert _save(client, on, "Kept").status_code == 200
    with session_scope() as db:
        db.get(Library, on).enabled = False
    assert all(v["library_id"] != on for v in client.get("/api/saved-views", headers=H).json())
    with session_scope() as db:
        db.get(Library, on).enabled = True
    assert any(v["library_id"] == on for v in client.get("/api/saved-views", headers=H).json())


def test_users_see_and_change_only_their_own_views(libs):  # noqa: F811
    mine, theirs = _client("views-owner"), _client("views-other")
    lib = _lib("Views Comics")
    vid = _save(mine, lib, "Private").json()["id"]
    assert all(v["id"] != vid for v in theirs.get("/api/saved-views", headers=H).json())
    assert theirs.patch(f"/api/saved-views/{vid}", json={"name": "Taken"}, headers=H).status_code == 404
    assert theirs.delete(f"/api/saved-views/{vid}", headers=H).status_code == 404
    assert theirs.put("/api/saved-views/order", json={"ids": [vid]}, headers=H).status_code == 404
    admin = _admin_client(__import__("app.main", fromlist=["app"]).app)
    assert all(v["id"] != vid for v in admin.get("/api/saved-views", headers=H).json())  # not even an admin
    assert mine.get("/api/saved-views", headers=H).json()[-1]["name"] == "Private"


def test_rename_update_reorder_and_delete(libs):  # noqa: F811
    client = _client("views-editor")
    lib = _lib("Views Comics")
    a, b, c = (_save(client, lib, n, view="comics").json()["id"] for n in ("Alpha", "Beta", "Gamma"))
    res = client.patch(f"/api/saved-views/{b}", json={"name": "Beta two", "params": {"view": "comics", "format": "tpb"}},
                       headers=H)
    assert res.status_code == 200 and res.json()["params"] == {"view": "comics", "format": "tpb"}
    assert client.patch(f"/api/saved-views/{b}", json={"name": "alpha"}, headers=H).status_code == 400
    assert client.put("/api/saved-views/order", json={"ids": [c, a]}, headers=H).status_code == 200
    names = [v["name"] for v in client.get("/api/saved-views", params={"library_id": lib}, headers=H).json()]
    assert names == ["Gamma", "Alpha", "Beta two"]
    assert client.delete(f"/api/saved-views/{a}", headers=H).status_code == 200
    names = [v["name"] for v in client.get("/api/saved-views", params={"library_id": lib}, headers=H).json()]
    assert names == ["Gamma", "Beta two"]


def test_views_go_with_their_library_and_their_user(libs):  # noqa: F811
    client = _client("views-gone")
    lib = _lib("Views Removed")
    vid = _save(client, lib, "Short lived").json()["id"]
    with session_scope() as db:
        db.delete(db.get(Library, lib))
    with session_scope() as db:
        assert db.get(SavedView, vid) is None  # a new library that gets the old id never inherits it
        uid = db.scalar(select(User.id).where(User.username == "views-gone"))
        other = _lib("Views Comics")
        db.add(SavedView(user_id=uid, library_id=other, name="Orphan", params_json="{}"))
    with session_scope() as db:
        db.delete(db.get(User, uid))
    with session_scope() as db:
        assert db.scalar(select(SavedView).where(SavedView.name == "Orphan")) is None


def test_clean_params_keeps_only_known_keys():
    assert saved_views.clean_params({"view": "comics", "tag": "x", "shelf": "1"}, "comic") == {"view": "comics"}
    assert saved_views.clean_params({}, "magazine") == {"view": "series"}
