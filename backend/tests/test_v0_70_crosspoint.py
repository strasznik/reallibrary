"""0.70: CrossPoint Sync (crosspoint-sync docs/API.md) under /kosync: healthz, per-device progress with
CrossPoint's position, batch, list, per-document devices, the change feed, bookmarks and clippings (delta sync with
tombstones; clippings mirrored into highlights), reading stats (snapshots per device, summed), document metadata,
kosync-shaped errors and limits. Payloads are the spec's examples."""

import base64
import hashlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select

from app.db import get_engine, session_scope
from app.models import Comic, Highlight, Library, ReadProgress, User
from app.services import client_ip
from app.services.kosync import partial_md5
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

DOC2 = "fedcba9876543210fedcba9876543210"


@pytest.fixture(autouse=True)
def _fresh_throttle():
    client_ip.throttle.clear()
    yield
    client_ip.throttle.clear()


@pytest.fixture(scope="module")
def reader(libs):  # noqa: F811
    from app.main import app

    _user("cp-reader", "cp-reader-pass")
    with session_scope() as db:
        books = db.scalar(select(Library).where(Library.kind == "book"))
        if books is None:
            books = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
            db.add(books)
            db.flush()
        path = Path(books.path) / "Crosspoint Author" / "Crosspoint Novel.epub"
        path.parent.mkdir(parents=True, exist_ok=True)
        bookfiles.make_epub(path, "Crosspoint Novel", ["Crosspoint Author"], chapters=6)
        book = import_file(db, path)
        db.commit()
        book_id, doc = book.id, partial_md5(book.path)
    with TestClient(app) as client:
        _signed_in(client, "cp-reader", "cp-reader-pass")
        key = client.post("/api/keys", json={"name": "e-reader", "formats": "epub"}, headers=H).json()["key"]
    return {"headers": {"x-auth-user": "cp-reader", "x-auth-key": hashlib.md5(key.encode()).hexdigest()},
            "doc": doc, "book_id": book_id}


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c


def test_healthz_and_auth(client, reader):
    res = client.get("/kosync/healthz")
    assert res.status_code == 200 and res.json()["status"] == "ok" and res.json()["version"]
    res = client.get("/kosync/api/v1/progress")
    assert res.status_code == 401 and res.json() == {"code": 2001, "message": "Unauthorized"}
    assert client.get("/kosync/api/v1/progress", headers=reader["headers"]).status_code == 200


def test_rich_progress_per_device(client, reader):
    h, doc = reader["headers"], reader["doc"]
    body = {"document": doc, "progress": "/body/DocFragment[8]/body/div[2]/p[4]/text()[1].96", "percentage": 0.4867,
            "device": "CrossPoint", "device_id": "A1B2C3D4",
            "position": {"pctQ": 486700, "spine": 7, "page": 143, "pages": 412, "para": 96, "li": 0,
                         "anchor": "ch08-sec2", "xpath": "/body/DocFragment[8]/body/div[2]/p[4]/text()[1].96"}}
    res = client.put("/kosync/api/v1/progress", json=body, headers=h)
    assert res.status_code == 200 and res.json()["document"] == doc and isinstance(res.json()["timestamp"], int)
    first = res.json()["timestamp"]
    # a plain kosync client on another device: its own row, no position; it is newer, so it wins the kosync GET
    other = {"document": doc, "progress": "/body/DocFragment[9]", "percentage": 0.5, "device": "boox",
             "device_id": "koreader-boox"}
    assert client.put("/kosync/syncs/progress", json=other, headers=h).status_code == 200
    devices = client.get(f"/kosync/api/v1/progress/{doc}", headers=h).json()["devices"]
    assert {d["device_id"] for d in devices} == {"A1B2C3D4", "koreader-boox"}
    rich = next(d for d in devices if d["device_id"] == "A1B2C3D4")
    assert rich["position"]["pctQ"] == 486700 and rich["position"]["anchor"] == "ch08-sec2"
    assert next(d for d in devices if d["device_id"] == "koreader-boox")["position"] is None
    newest = client.get(f"/kosync/syncs/progress/{doc}", headers=h).json()
    assert newest["device_id"] == "koreader-boox" and newest["percentage"] == 0.5
    # a later PUT without a position keeps the stored one; an invalid position is ignored, the sync still counts
    client.put("/kosync/api/v1/progress", json={**body, "position": None, "percentage": 0.49}, headers=h)
    client.put("/kosync/api/v1/progress", json={**body, "position": {"pctQ": -1}, "percentage": 0.5}, headers=h)
    rich = next(d for d in client.get(f"/kosync/api/v1/progress/{doc}", headers=h).json()["devices"]
                if d["device_id"] == "A1B2C3D4")
    assert rich["position"]["pctQ"] == 486700 and rich["percentage"] == 0.5
    # an old timestamp (read offline, synced later) does not beat a newer row
    old = client.put("/kosync/api/v1/progress", json={**body, "percentage": 0.1, "timestamp": first - 3600}, headers=h)
    assert old.json()["timestamp"] == first - 3600
    assert client.get(f"/kosync/syncs/progress/{doc}", headers=h).json()["percentage"] != 0.1
    # RealLibrary's own progress follows the newest
    with session_scope() as db:
        uid = db.scalar(select(User.id).where(User.username == "cp-reader"))
        assert db.get(ReadProgress, (uid, reader["book_id"])).percentage == 0.5


def test_validation_and_errors(client, reader):
    h = reader["headers"]
    res = client.put("/kosync/api/v1/progress", json={"document": "bad doc!", "percentage": 0.1}, headers=h)
    assert res.status_code == 403 and res.json()["code"] == 2004
    res = client.put("/kosync/api/v1/progress", json={"document": DOC2, "percentage": "x"}, headers=h)
    assert res.status_code == 403 and res.json()["code"] == 2003
    res = client.put("/kosync/api/v1/progress", json={"document": DOC2, "progress": "x" * 4097}, headers=h)
    assert res.status_code == 403
    res = client.put("/kosync/api/v1/progress", content=b"not json", headers=h | {"content-type": "application/json"})
    assert res.status_code == 403 and res.json() == {"code": 2003, "message": "Invalid request body"}
    # the batch is all or nothing
    bad = {"items": [{"document": "aaaaaaaabbbbbbbbccccccccdddddddd", "percentage": 0.2}, {"document": "no good"}]}
    assert client.put("/kosync/api/v1/progress/batch", json=bad, headers=h).status_code == 403
    assert client.get("/kosync/api/v1/progress/aaaaaaaabbbbbbbbccccccccdddddddd", headers=h).json()["devices"] == []
    assert client.put("/kosync/api/v1/progress/batch", json={"items": []}, headers=h).status_code == 403
    assert client.put("/kosync/api/v1/progress/batch", json={"items": [{"document": DOC2}] * 21},
                      headers=h).status_code == 403
    assert client.get("/kosync/api/v1/progress?cursor=garbage", headers=h).status_code == 403


def test_batch_list_and_changes(client, reader):
    h = reader["headers"]
    cursor = client.get("/kosync/api/v1/progress/changes?limit=0", headers=h).json()["cursor"]
    items = [{"document": DOC2, "progress": "/body/DocFragment[16]/body/div[1]/p[143]", "percentage": 0.2853,
              "device": "CrossPoint", "device_id": "crosspoint-reader",
              "metadata": {"filename": "The Glass Harbour - Zzyx Zorn.epub", "title": "The Glass Harbour",
                           "authors": "Zzyx Zorn", "language": "en", "bookfusion_id": "36835"}},
             {"document": "c" * 32, "percentage": 0.7, "device": "Phone", "device_id": "phone"}]
    res = client.put("/kosync/api/v1/progress/batch", json={"items": items}, headers=h)
    assert res.status_code == 200 and res.json()["accepted"] == 2
    assert [i["document"] for i in res.json()["items"]] == [DOC2, "c" * 32]
    listed = client.get("/kosync/api/v1/progress?limit=1", headers=h).json()
    assert len(listed["items"]) == 1 and listed["next"]
    rest = client.get(f"/kosync/api/v1/progress?cursor={listed['next']}", headers=h).json()
    every = listed["items"] + rest["items"]
    found = next(i for i in every if i["document"] == DOC2)
    assert found["title"] == "The Glass Harbour" and found["author"] == "Zzyx Zorn"
    assert found["filename"].startswith("The Glass Harbour") and found["status"] == "reading"
    feed = client.get(f"/kosync/api/v1/progress/changes?since={cursor}&device=phone", headers=h).json()
    docs = [c["document"] for c in feed["changes"]]
    assert DOC2 in docs and "c" * 32 not in docs  # its newest row came from the asking device
    assert feed["cursor"] > cursor and feed["more"] is False
    again = client.get(f"/kosync/api/v1/progress/changes?since={feed['cursor']}", headers=h).json()
    assert again["changes"] == []
    docs_list = client.get("/kosync/api/v1/documents", headers=h).json()["items"]
    assert next(d for d in docs_list if d["document"] == DOC2)["language"] == "en"


def test_bookmarks_delta_sync(client, reader):
    h, doc = reader["headers"], reader["doc"]
    put = client.put(f"/kosync/api/v1/bookmarks/{doc}", headers=h, json={"items": [
        {"id": "9f86d081884c7d65", "xpath": "/body/DocFragment[3]/body/p[12]/text().0", "percentage": 0.35,
         "summary": "It was the best of times, it was the worst of", "si": 3, "pc": 120, "pp": 42}]})
    assert put.status_code == 200 and put.json()["accepted"] == 1
    got = client.get(f"/kosync/api/v1/bookmarks/{doc}?since=0", headers=h).json()
    assert got["document"] == doc and got["more"] is False and got["items"][0]["deleted"] == 0
    assert got["items"][0]["summary"].startswith("It was the best")
    since = got["until"] - 1
    client.put(f"/kosync/api/v1/bookmarks/{doc}", headers=h, json={"items": [{"id": "9f86d081884c7d65", "deleted": 1}]})
    tomb = client.get(f"/kosync/api/v1/bookmarks/{doc}?since={since}", headers=h).json()["items"]
    assert tomb[0]["id"] == "9f86d081884c7d65" and tomb[0]["deleted"] == 1
    assert client.put(f"/kosync/api/v1/bookmarks/{doc}", headers=h,
                      json={"items": [{"id": f"{i:016x}"} for i in range(51)]}).status_code == 403
    assert client.put(f"/kosync/api/v1/bookmarks/{doc}", headers=h,
                      json={"items": [{"id": "abc", "summary": "x" * 257}]}).status_code == 403


def test_clippings_sync_and_highlights(client, reader):
    h, doc = reader["headers"], reader["doc"]
    clip = {"id": "c0ffee0011223344", "spine": 7, "start_page": 12, "end_page": 13, "pages": 40, "start_word": 5,
            "end_word": 22, "words": 30, "para": 96, "chapter": "Chapter 8",
            "text": "So we walked on, lanterns against the rain...", "note": "lovely", "color": "yellow",
            "created_at": 1752300000}
    res = client.put(f"/kosync/api/v1/clippings/{doc}", headers=h, json={"items": [clip]})
    assert res.status_code == 200 and res.json()["accepted"] == 1
    with session_scope() as db:
        hl = db.scalar(select(Highlight).where(Highlight.source == "crosspoint"))
        assert hl is not None and hl.comic_id == reader["book_id"] and hl.text.startswith("So we walked on")
        assert hl.note == "lovely" and hl.chapter == "Chapter 8"
    # an update without note / color keeps them
    client.put(f"/kosync/api/v1/clippings/{doc}", headers=h, json={"items": [{"id": clip["id"], "text": clip["text"],
                                                                            "created_at": clip["created_at"]}]})
    reader_page = client.get(f"/kosync/api/v1/clippings/{doc}?cursor=0&limit=1&format=reader", headers=h).json()
    assert reader_page["sync_version"] == 2 and reader_page["cursor"] > 0
    assert "note" not in reader_page["items"][0] and reader_page["items"][0]["revision"] == reader_page["cursor"]
    full = client.get(f"/kosync/api/v1/clippings/{doc}?since=0", headers=h).json()["items"][0]
    assert full["note"] == "lovely" and full["color"] == "yellow"
    assert client.get("/kosync/api/v1/clippings", headers=h).json()["items"][0]["text"].startswith("So we walked on")
    # deleted: a tombstone, the highlight goes, a delayed upload never brings it back
    client.put(f"/kosync/api/v1/clippings/{doc}", headers=h, json={"items": [{"id": clip["id"], "deleted": 1}]})
    client.put(f"/kosync/api/v1/clippings/{doc}", headers=h, json={"items": [clip]})
    assert client.get(f"/kosync/api/v1/clippings/{doc}?since=0", headers=h).json()["items"][0]["deleted"] == 1
    with session_scope() as db:
        assert db.scalar(select(Highlight).where(Highlight.source == "crosspoint")) is None
    too_long = {**clip, "id": "abcdef0011223344", "text": "x" * 4097}
    assert client.put(f"/kosync/api/v1/clippings/{doc}", headers=h, json={"items": [too_long]}).status_code == 403


def _bitmap(days: list[int]) -> str:
    raw = bytearray(92)
    for n in days:
        raw[n // 8] |= 1 << (n % 8)
    return base64.b64encode(bytes(raw)).decode()


def test_a_document_the_library_does_not_have_is_looked_for_before_anything_is_written(client, reader, monkeypatch):
    """The search goes over the names of all e-books: it reads no whole rows, and others can save meanwhile."""
    from app.services import kosync

    loaded, asked = [], []

    def name_md5(name):
        asked.append(name)
        with get_engine().connect() as other:  # raises "database is locked" when the request holds the write lock
            other.exec_driver_sql("PRAGMA busy_timeout = 0")
            other.exec_driver_sql("BEGIN IMMEDIATE")
            other.rollback()
            other.exec_driver_sql("PRAGMA busy_timeout = 30000")
        return hashlib.md5(name.encode()).hexdigest()

    monkeypatch.setattr(kosync, "name_md5", name_md5)

    def on_load(comic, _):
        loaded.append(comic)

    event.listen(Comic, "load", on_load)
    h = reader["headers"]
    docs = [f"{n:032x}" for n in (0xabc1, 0xabc2)]
    progress = {"document": docs[0], "percentage": 0.2, "progress": "", "device": "e", "device_id": "e",
                "metadata": {"title": "Side-loaded"}}
    clip = {"id": "clip-nowhere", "text": "A line", "start_offset": 1, "end_offset": 2}
    for path, body in (("progress", progress), ("progress/batch", {"items": [progress | {"document": d} for d in docs]}),
                       ("documents", {"items": [{"document": d, "title": "Side-loaded"} for d in docs]}),
                       (f"clippings/{docs[1]}", {"items": [clip, clip | {"id": "clip-nowhere-2"}]})):
        asked.clear()
        res = client.put(f"/kosync/api/v1/{path}", json=body, headers=h)
        assert res.status_code == 200, (path, res.text)
        with session_scope() as db:
            names = db.scalar(select(func.count(Comic.id)))
        assert asked and len(asked) <= 2 * names + 2, path  # once for all documents of the request
    assert client.get(f"/kosync/syncs/progress/{docs[0]}", headers=h).json()["percentage"] == 0.2
    event.remove(Comic, "load", on_load)
    assert not loaded
    with session_scope() as db:
        assert db.scalar(select(func.count(Highlight.id)).where(Highlight.book_title == "Side-loaded")) == 2


def test_stats_snapshots_and_summary(client, reader):
    h, doc = reader["headers"], reader["doc"]
    a = {"device_id": "A1B2C3D4", "device": "CrossInk", "v": 5, "sessions": 312, "seconds": 184300, "pages": 9120,
         "completed": 14, "tod": [1200, 84000, 60100, 39000], "dow": [8000, 9000, 7000, 11000, 12000, 60000, 77300],
         "anchor_day": 9650, "history_b64": _bitmap([1, 2, 3]), "streak": 21}
    assert client.put("/kosync/api/v1/stats/global", json=a, headers=h).json()["until"] > 0
    b = {**a, "device_id": "B2", "sessions": 90, "seconds": 6000, "pages": 380, "completed": 1, "anchor_day": 9648,
         "history_b64": _bitmap([0]), "streak": 2}
    client.put("/kosync/api/v1/stats/global", json=b, headers=h)
    client.put("/kosync/api/v1/stats/global", json=b, headers=h)  # a snapshot replaces, never adds
    s = client.get("/kosync/api/v1/stats/summary", headers=h).json()
    assert s["sessions"] == 402 and s["seconds"] == 190300 and s["completed"] == 15
    assert s["tod"][1] == 168000 and s["anchor_day"] == 9650 and s["streak"] == 21
    # bits 1,2,3 of A and bit 0 of B shifted by 2 -> 1,2,3: a run of three ending one day before the anchor day
    assert s["current_streak"] == 3 and len(s["devices"]) == 2
    books = {"device_id": "A1B2C3D4", "items": [{"document": doc, "v": 5, "sessions": 9, "seconds": 8400,
                                                 "pages": 310, "completed": False, "avg_fwd": 12, "pace_n": 250,
                                                 "eta": 5400, "start_manual": False, "finish_manual": False,
                                                 "start_date": 1751000000, "finished_date": 0,
                                                 "tod": [0, 3000, 4000, 1400], "dow": [0, 0, 1200, 0, 2000, 3000, 2200],
                                                 "daily": [{"date": "2026-10-23", "seconds": 900}]}]}
    res = client.put("/kosync/api/v1/stats/books", json=books, headers=h)
    assert res.json()["accepted"] == 1 and res.json()["accepted_daily"] == 1
    from app.services import crosspoint

    with session_scope() as db:
        uid = db.scalar(select(User.id).where(User.username == "cp-reader"))
        assert crosspoint.book_stats(db, uid, [reader["book_id"]])["seconds"] == 8400
    assert client.put("/kosync/api/v1/stats/books", json={"device_id": "x", "items": []}, headers=h).status_code == 403


def test_stats_sessions_checkpoints(client, reader):
    h = reader["headers"]
    s = {"session_id": "stable-session-id", "document": "0123456789abcdef0123456789abcdef", "started_at": 1609502400,
         "ended_at": 1609503000, "seconds": 600, "utc_offset_minutes": 0}
    res = client.put("/kosync/api/v1/stats/sessions", json={"device_id": "reader-id", "items": [s]}, headers=h)
    assert res.status_code == 200 and res.json()["accepted_session_ids"] == ["stable-session-id"]
    grown = {**s, "ended_at": 1609503600, "seconds": 1100}
    assert client.put("/kosync/api/v1/stats/sessions", json={"device_id": "reader-id", "items": [grown]},
                      headers=h).json()["accepted_session_ids"] == ["stable-session-id"]
    older = client.put("/kosync/api/v1/stats/sessions", json={"device_id": "reader-id", "items": [s]}, headers=h)
    assert older.json()["accepted_session_ids"] == ["stable-session-id"]  # acknowledged, nothing lowered
    mixed = {**s, "ended_at": 1609503700, "seconds": 700}
    assert client.put("/kosync/api/v1/stats/sessions", json={"device_id": "reader-id", "items": [mixed]},
                      headers=h).status_code == 403
    for bad in ({**s, "seconds": 5}, {**s, "seconds": 9999}, {**s, "document": "short"}, {**s, "session_id": "a b"}):
        assert client.put("/kosync/api/v1/stats/sessions", json={"device_id": "reader-id", "items": [bad]},
                          headers=h).status_code == 403
