"""0.46 (h, lane B): input validation of the API. Ids out of SQLite's range, id lists too long, negative
limits, wrong ids on frame edits and trash selections answer 4xx, never 500; LIKE wildcards are plain characters."""

from contextlib import contextmanager

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app import jobs
from app.api.common import MAX_ID, MAX_IDS
from app.db import session_scope
from app.models import Comic, Series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}
HUGE = 2**63  # one more than SQLite's INTEGER holds


@contextmanager
def _client(username: str, *, admin: bool):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models import User
    from app.security import hash_password

    password = f"{username}-pass-1"
    with session_scope() as db:
        if db.scalar(select(User).where(User.username == username)) is None:
            db.add(User(username=username, password_hash=hash_password(password), is_admin=admin))
    with TestClient(app, raise_server_exceptions=False) as client:
        client.headers.update(H)
        assert client.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200
        yield client


def test_every_id_in_a_path_is_bounded():
    from app.main import app

    schema = app.openapi()
    loose = [(path, p["name"]) for path, ops in schema["paths"].items() for op in ops.values()
             for p in op.get("parameters", []) if p["in"] == "path" and p["name"].endswith("_id")
             and p["schema"].get("type") == "integer"
             and not (p["schema"].get("minimum") == 1 and p["schema"].get("maximum") == MAX_ID)]
    assert loose == []


def test_big_and_negative_ids_answer_400(libs):  # noqa: F811
    with _client("valid46-admin", admin=True) as c:
        for bad in (HUGE, 0, -1):
            assert c.get(f"/api/comics/{bad}").status_code == 400
            assert c.get(f"/api/series/{bad}").status_code == 400
        assert c.post("/api/comics/read", json={"completed": True, "comic_ids": [HUGE]}).status_code == 400
        assert c.post("/api/comics/trash", json={"comic_ids": [HUGE]}).status_code == 400
        assert c.post(f"/api/series/1/merge", json={"target_id": HUGE}).status_code == 400
        # a query parameter without bounds of its own: the overflow is the caller's mistake too
        assert c.get(f"/api/comics?library_id={2**70}").status_code == 400
        assert c.get(f"/api/comics/{MAX_ID}").status_code == 404  # in range: simply not there


def test_id_lists_are_capped(libs):  # noqa: F811
    ids = list(range(1, 300_001))
    with _client("valid46-reader", admin=False) as c:
        res = c.post("/api/comics/read", json={"completed": True, "comic_ids": ids})
        # 0.74: a list this long (2.3 MB) is refused before it is parsed (1 MB body limit)
        assert res.status_code in (400, 413) and "detail" in res.json()
        res = c.post("/api/comics/read", json={"completed": True, "comic_ids": list(range(1, MAX_IDS + 2))})
        assert res.status_code == 400 and "detail" in res.json()  # one over the cap, under the body limit
        # the biggest list allowed, even with the largest ids, stays under the body limit
        assert len(str(list(range(MAX_ID - MAX_IDS, MAX_ID)))) < 1024 * 1024
        ok = c.post("/api/comics/read", json={"completed": False, "comic_ids": ids[:MAX_IDS]})
        assert ok.status_code == 200  # the biggest list allowed still works (no "too many SQL variables")


def test_limit_and_offset_need_sensible_values(libs):  # noqa: F811
    with _client("valid46-reader", admin=False) as c:
        assert c.get("/api/comics?limit=-1").status_code == 400  # used to bypass le=500 (SQLite: no limit)
        assert c.get("/api/comics?limit=0").status_code == 400
        assert c.get("/api/comics?limit=501").status_code == 400
        assert c.get("/api/comics?offset=-5").status_code == 400
        assert c.get("/api/comics?limit=1").status_code == 200
    with _client("valid46-admin", admin=True) as c:
        assert c.get("/api/jobs?limit=-1").status_code == 400


def test_frame_edit_of_unknown_items_is_404(libs):  # noqa: F811
    with _client("valid46-admin", admin=True) as c:
        res = c.patch("/api/dump/frame", json={"item_ids": [MAX_ID - 1], "changes": {"publisher": "X"}})
        assert res.status_code == 404


def test_trash_selection_drops_unknown_ids_before_a_job(libs, monkeypatch):  # noqa: F811
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or 4601)
    with session_scope() as db:
        real = [import_file(db, make_cbz(libs / "Comics" / "Validtrash" / f"Validtrash {i:03d}.cbz")).id
                for i in range(25)]
    with _client("valid46-admin", admin=True) as c:
        assert c.post("/api/comics/trash", json={"comic_ids": list(range(MAX_ID - 30, MAX_ID))}).status_code == 404
        assert queued == []
        res = c.post("/api/comics/trash", json={"comic_ids": real + [MAX_ID - 5]})
        assert res.status_code == 200 and res.json()["queued_files"] == 25
        assert queued[0][0] == "trash_comics" and queued[0][1]["comic_ids"] == real


def test_dump_and_comic_years_are_bounded():
    from app.api.comics import BulkEdit, ComicEdit
    from app.api.manage import ItemEdit

    for model in (ItemEdit, ComicEdit):
        assert model(year=1987).year == 1987
        with pytest.raises(ValidationError):
            model(year=10**12)
    with pytest.raises(ValidationError):
        ItemEdit(run_year=-1)
    with pytest.raises(ValidationError):
        BulkEdit(comic_ids=[1], year=HUGE)


def test_merge_targets_search_treats_wildcards_as_text(libs):  # noqa: F811
    from app.services import series_merge
    from app.services.library import assign_series

    with session_scope() as db:
        made = []
        for name in ("Wildcard Alpha", "Wildcard Beta", "Hundred 100% Gamma"):
            c = import_file(db, make_cbz(libs / "Comics" / name / f"{name} 001.cbz"))
            assign_series(db, c, c.library)
            db.flush()
            made.append(db.get(Series, c.series_id))
        db.commit()
        alpha = made[0]
        names = lambda q: [s["name"] for s in series_merge.candidates(db, alpha, q)]  # noqa: E731
        assert names("%") == ["Hundred 100% Gamma"]  # was: every series of the library
        assert names("_") == []
        assert names("100%") == ["Hundred 100% Gamma"]
        assert "Wildcard Beta" in names("Wildcard")
