"""0.56: shelves and reading statuses, the reading log, the yearly goal and the stats (per user)."""

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, ReadingDay, ReadingStatus, ReadProgress, utcnow
from app.services import reading_stats, shelves
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _books_lib(db, libs):  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
    if lib is None:
        lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        db.add(lib)
        db.flush()
    return lib


def _epub(db, libs, name, **kw):  # noqa: F811
    lib = _books_lib(db, libs)
    path = Path(lib.path) / "Shelf Author" / name / f"{name}.epub"
    bookfiles.make_epub(path, name, ["Shelf Author"], chapters=kw.pop("chapters", 4), **kw)
    return import_file(db, path)


def _pdf(db, libs, name, pages):  # noqa: F811
    lib = _books_lib(db, libs)
    path = Path(lib.path) / "Shelf Author" / name / f"{name}.pdf"
    bookfiles.make_text_pdf(path, pages, title=name)
    return import_file(db, path)


# --- the status rule -------------------------------------------------------------------------------------------------

def test_the_newer_of_a_picked_status_and_progress_decides():
    t0 = datetime(2026, 11, 1, 10)
    want = ReadingStatus(status="want", set_at=t0)
    assert shelves.effective(want, None) == "want"
    assert shelves.effective(None, shelves.Progress(started=True, updated_at=t0)) == "reading"
    assert shelves.effective(None, shelves.Progress(completed=True, started=True, updated_at=t0)) == "read"
    # opened and read after "want": reading by itself
    assert shelves.effective(want, shelves.Progress(started=True, updated_at=t0 + timedelta(hours=1))) == "reading"
    # dropped after reading half of it: dropped; read again later: reading
    dropped = ReadingStatus(status="dropped", set_at=t0 + timedelta(hours=2))
    assert shelves.effective(dropped, shelves.Progress(started=True, updated_at=t0 + timedelta(hours=1))) == "dropped"
    assert shelves.effective(dropped, shelves.Progress(started=True, updated_at=t0 + timedelta(hours=3))) == "reading"
    # "want" for a finished book (to read it again) holds until it is read again
    again = ReadingStatus(status="want", set_at=t0 + timedelta(days=1))
    assert shelves.effective(again, shelves.Progress(completed=True, started=True, updated_at=t0)) == "want"
    # progress that says nothing (opened at the first page) never hides a picked status
    assert shelves.effective(want, shelves.Progress(updated_at=t0 + timedelta(days=2))) == "want"


# --- the API ---------------------------------------------------------------------------------------------------------

def test_statuses_shelves_and_filters_per_user(libs):  # noqa: F811
    from app.main import app

    uid = _user("shelf-reader", "shelf-pass-1")
    other = _user("shelf-other", "shelf-pass-2")
    with session_scope() as db:
        a = _epub(db, libs, "Shelf Book Alpha")
        b = _epub(db, libs, "Shelf Book Beta")
        c = _epub(db, libs, "Shelf Book Gamma")
        db.commit()
        a_id, b_id, c_id = a.id, b.id, c.id
        lib_id = a.library_id
    with TestClient(app) as client:
        _signed_in(client, "shelf-reader", "shelf-pass-1")
        r = client.put(f"/api/comics/{a_id}/shelves", json={"status": "want"}, headers=H)
        assert r.status_code == 200 and r.json()["status"] == "want" and r.json()["picked"] is True
        # B: progress alone -> reading
        assert client.post(f"/api/comics/{b_id}/progress", json={"page": 2, "percentage": 0.4}, headers=H).status_code == 200
        assert client.get(f"/api/comics/{b_id}/shelves").json() == {"comic_id": b_id, "status": "reading",
                                                                   "picked": False, "shelf_ids": []}
        # C: "read" from the picker = marked read (progress completed), nothing stored twice
        assert client.put(f"/api/comics/{c_id}/shelves", json={"status": "read"}, headers=H).json()["status"] == "read"
        with session_scope() as db:
            assert db.get(ReadProgress, (uid, c_id)).completed
            assert db.get(ReadingStatus, (uid, c_id)) is None

        # the list filter (All files and Series) of the Books library
        def listed(shelf):
            r = client.get(f"/api/comics?library_id={lib_id}&shelf={shelf}&limit=500")
            assert r.status_code == 200
            return {i["id"] for i in r.json()["items"]} & {a_id, b_id, c_id}

        assert listed("want") == {a_id} and listed("reading") == {b_id} and listed("read") == {c_id}
        assert listed("dropped") == set()
        series = client.get(f"/api/series?library_id={lib_id}&shelf=want").json()
        with session_scope() as db:
            assert {s["id"] for s in series} == {db.get(Comic, a_id).series_id}

        # an own shelf: made, books put on it in bulk, renamed, filtered, emptied, deleted
        r = client.post("/api/shelves", json={"name": "  Na   wakacje "}, headers=H)
        assert r.status_code == 200 and r.json()["name"] == "Na wakacje"
        sid = r.json()["id"]
        assert client.post("/api/shelves", json={"name": "na wakacje"}, headers=H).status_code == 400  # taken
        assert client.post("/api/shelves", json={"name": "   "}, headers=H).status_code == 400
        r = client.post("/api/shelves/apply", json={"comic_ids": [a_id, b_id], "add": [sid], "status": "dropped"},
                        headers=H)
        assert r.status_code == 200 and r.json()["count"] == 2
        assert listed(str(sid)) == {a_id, b_id} and listed("dropped") == {a_id, b_id}
        counts = client.get("/api/shelves").json()
        assert {s["key"]: s["count"] for s in counts["statuses"]}["dropped"] >= 2
        assert [s for s in counts["shelves"] if s["id"] == sid][0]["count"] == 2
        assert [s for s in counts["shelves"] if s["id"] == sid][0]["libraries"] == {str(lib_id): 2}
        assert client.patch(f"/api/shelves/{sid}", json={"name": "Lato"}, headers=H).json()["name"] == "Lato"
        r = client.put(f"/api/comics/{a_id}/shelves", json={"remove": [sid], "status": ""}, headers=H).json()
        assert r["shelf_ids"] == [] and r["status"] is None  # "" takes the picked status away
        assert client.get(f"/api/comics/{b_id}/shelves").json()["shelf_ids"] == [sid]

        # another user sees none of it and cannot touch the shelf
        _signed_in(client, "shelf-other", "shelf-pass-2")
        assert client.get(f"/api/comics/{b_id}/shelves").json()["status"] is None
        assert client.get(f"/api/comics?library_id={lib_id}&shelf={sid}").status_code == 404
        assert client.patch(f"/api/shelves/{sid}", json={"name": "Mine"}, headers=H).status_code == 404
        assert client.delete(f"/api/shelves/{sid}", headers=H).status_code == 404
        assert client.post("/api/shelves/apply", json={"comic_ids": [a_id], "add": [sid]}, headers=H).status_code == 404
        assert client.get("/api/shelves").json()["shelves"] == []

        _signed_in(client, "shelf-reader", "shelf-pass-1")
        assert client.delete(f"/api/shelves/{sid}", headers=H).status_code == 200
        assert client.get(f"/api/comics/{b_id}/shelves").json()["shelf_ids"] == []
    with session_scope() as db:
        assert db.scalar(select(ReadingStatus).where(ReadingStatus.user_id == other)) is None


def test_another_format_of_a_book_counts_for_the_book(libs):  # noqa: F811
    uid = _user("shelf-formats", "shelf-pass-3")
    with session_scope() as db:
        book = _epub(db, libs, "Shelf Book Formats")
        lib = book.library
        pdf_path = Path(book.path).with_suffix(".pdf")
        bookfiles.make_text_pdf(pdf_path, ["Formats page one", "Formats page two"])
        from app.services.book_files import regroup

        fmt = import_file(db, pdf_path)
        regroup(db, lib, pdf_path.parent)
        db.flush()
        assert fmt.book_id == book.id
        db.add(ReadProgress(user_id=uid, comic_id=fmt.id, page=1, updated_at=utcnow()))
        db.flush()
        assert shelves.status_map(db, uid, [book.id]) == {book.id: "reading"}
        # a status picked on the format is the book's
        shelves.set_status(db, uid, [fmt], "dropped")
        db.flush()
        assert db.get(ReadingStatus, (uid, book.id)).status == "dropped"
        assert shelves.ids_on(db, uid, "dropped") == {book.id}
        db.rollback()


# --- the reading log and the stats -----------------------------------------------------------------------------------

def test_progress_fills_the_reading_log(libs):  # noqa: F811
    from app.main import app

    uid = _user("log-reader", "log-pass-1")
    with session_scope() as db:
        epub = _epub(db, libs, "Log Book Epub", chapters=6)
        pdf = _pdf(db, libs, "Log Book Pdf", [f"Page {n} text of the log book" for n in range(1, 21)])
        later = _pdf(db, libs, "Log Book Offline", [f"Page {n} read offline" for n in range(1, 21)])
        db.commit()
        epub_id, pdf_id, later_id = epub.id, pdf.id, later.id
    with TestClient(app) as client:
        _signed_in(client, "log-reader", "log-pass-1")
        for page in (0, 4, 9, 6):  # opened, read to 5, to 10, went back
            client.post(f"/api/comics/{pdf_id}/progress", json={"page": page}, headers=H)
        for pct in (0.1, 0.35, 0.3):
            client.post(f"/api/comics/{epub_id}/progress", json={"page": 2, "percentage": pct,
                                                                 "location": f"epubcfi(/6/{int(pct * 100)}!)"}, headers=H)
        # offline reading sent later goes to its own day (older than the server's progress: dropped, as before)
        at = (datetime.now() - timedelta(days=3)).astimezone().replace(hour=21, minute=5)
        client.post(f"/api/comics/{later_id}/progress", json={"page": 6, "at": at.isoformat()}, headers=H)
        client.post(f"/api/comics/{pdf_id}/progress", json={"page": 12, "at": at.isoformat()}, headers=H)
        # "Mark as read" is not reading: no pages
        client.post(f"/api/comics/{epub_id}/read", json={"completed": True}, headers=H)
    today = date.today().isoformat()
    with session_scope() as db:
        rows = {(r.day, r.comic_id): r for r in db.scalars(select(ReadingDay).where(ReadingDay.user_id == uid))}
        assert rows[(today, pdf_id)].pages == 9  # 0 -> 4 -> 9, going back counts nothing
        assert abs(rows[(today, epub_id)].share - 0.35) < 1e-9 and rows[(today, epub_id)].pages == 0
        old = rows[(at.date().isoformat(), later_id)]
        assert old.pages == 6 and old.hours == 1 << 21  # 0 -> 6, at 21:xx local time
        assert (at.date().isoformat(), pdf_id) not in rows
        stats = reading_stats.summary(db, uid, date.today().year)
        assert stats["pages"] >= 9 and stats["days_read"] >= 1 and stats["log_since"] <= today
        assert stats["finished"] >= 1  # the EPUB marked read today
        assert any(stats["hours"])


def test_kosync_progress_is_logged_as_a_share(libs):  # noqa: F811
    import hashlib

    from app.main import app
    from app.services.kosync import partial_md5

    uid = _user("log-device", "log-pass-2")
    with session_scope() as db:
        book = _epub(db, libs, "Log Book Device")
        db.commit()
        book_id, doc = book.id, partial_md5(book.path)
    with TestClient(app) as client:
        _signed_in(client, "log-device", "log-pass-2")
        key = client.post("/api/keys", json={"name": "X4"}, headers=H).json()["key"]
        dev = {"x-auth-user": "log-device", "x-auth-key": hashlib.md5(key.encode()).hexdigest()}
        for pct in (0.2, 0.5):
            assert client.put("/kosync/syncs/progress", headers=dev,
                              json={"document": doc, "progress": "/body/p[1]", "percentage": pct}).status_code == 200
    with session_scope() as db:
        row = db.get(ReadingDay, (uid, date.today().isoformat(), book_id))
        assert abs(row.share - 0.5) < 1e-9


def test_streaks():
    today = date(2027, 3, 10)
    days = ["2027-03-01", "2027-03-02", "2027-03-03", "2027-03-07", "2027-03-08", "2027-03-09"]
    assert reading_stats.streaks(days, today) == (3, 3)  # nothing yet today: yesterday's run still counts
    assert reading_stats.streaks(days + ["2027-03-10"], today) == (4, 4)
    assert reading_stats.streaks(["2027-03-01"], today) == (0, 1)
    assert reading_stats.streaks([], today) == (0, 0)


def test_goal_and_finished_per_month(libs):  # noqa: F811
    from app.main import app

    uid = _user("goal-reader", "goal-pass-1")
    with session_scope() as db:
        ids = [_epub(db, libs, f"Goal Book {n}").id for n in range(3)]
        for n, cid in enumerate(ids):
            db.add(ReadProgress(user_id=uid, comic_id=cid, page=0, completed=True,
                                completed_at=datetime(2027, 1 + n * 2, 15, 12), updated_at=datetime(2027, 6, 1)))
        db.commit()
    with TestClient(app) as client:
        _signed_in(client, "goal-reader", "goal-pass-1")
        assert client.put("/api/reading/goal", json={"year": 2027, "books": 24}, headers=H).status_code == 200
        s = client.get("/api/reading/stats?year=2027").json()
        assert s["goal"] == 24 and s["finished"] == 3
        assert s["per_month"][0] == 1 and s["per_month"][2] == 1 and s["per_month"][4] == 1
        assert [b["id"] for b in s["finished_books"]] == ids[::-1]  # newest first
        assert client.get("/api/reading/stats?year=2027&kind=comic").json()["finished"] == 0
        assert client.get("/api/reading/stats?kind=nonsense").status_code == 400
        assert client.put("/api/reading/goal", json={"year": 2027, "books": 0}, headers=H).status_code == 200
        assert client.get("/api/reading/stats?year=2027").json()["goal"] is None


def test_unread_takes_back_the_reading_of_every_file(libs):  # noqa: F811
    from app.main import app

    uid = _user("shelf-unread", "shelf-pass-7")
    other = _user("shelf-unread-2", "shelf-pass-8")
    with session_scope() as db:
        book = _epub(db, libs, "Unread Book")
        pdf = _pdf(db, libs, "Unread Book", ["one", "two", "three"])
        alone = _epub(db, libs, "Unread Alone")
        assert pdf.book_id == book.id
        ids = book.id, pdf.id, alone.id
        for cid in ids:
            db.add(ReadProgress(user_id=other, comic_id=cid, page=1))
    book_id, pdf_id, alone_id = ids

    def status():
        with session_scope() as db:
            return shelves.status_map(db, uid).get(book_id)

    def rows():
        with session_scope() as db:
            return set(db.scalars(select(ReadProgress.comic_id).where(ReadProgress.user_id == uid)))

    with TestClient(app) as client:
        _signed_in(client, "shelf-unread", "shelf-pass-7")
        done = {"page": 2, "completed": True}
        for path, body in ((f"/api/comics/{book_id}/read", {}), (f"/api/comics/{pdf_id}/read", {}),
                           ("/api/comics/read", {"comic_ids": [book_id, alone_id]})):
            assert client.post(f"/api/comics/{pdf_id}/progress", headers=H, json=done).status_code == 200
            assert client.post(f"/api/comics/{alone_id}/progress", headers=H, json=done).status_code == 200
            assert status() == "read" and rows() == {book_id, pdf_id, alone_id}
            assert client.post(path, headers=H, json=body | {"completed": False}).status_code == 200
            assert status() is None and rows() == (set() if "comic_ids" in body else {alone_id})
    with session_scope() as db:  # nobody else's
        assert len(db.scalars(select(ReadProgress).where(ReadProgress.user_id == other)).all()) == 3


def test_the_counts_say_in_which_library_the_books_are(libs):  # noqa: F811
    from app.api.reading import _visible_ids

    uid = _user("shelf-two-libraries", "shelf-pass-3")
    with session_scope() as db:
        near, far, also = (_epub(db, libs, f"Shelf Of Two {n}") for n in ("One", "Two", "Three"))
        other = Library(name="Shelf Children", path=str(libs / "Shelf Children"), kind="book")
        db.add(other)
        db.flush()
        far.library_id = also.library_id = other.id
        shelf = shelves.create(db, uid, "Of two libraries")
        shelves.put_on(db, uid, [near, far, also], [shelf.id], [])
        shelves.set_status(db, uid, [far], "want")
        also.trashed = True
        db.flush()
        counts = shelves.counts(db, uid, _visible_ids(db))
        assert counts["shelves"] == [{"id": shelf.id, "name": "Of two libraries", "count": 2,
                                      "libraries": {str(near.library_id): 1, str(other.id): 1}}]
        assert {s["key"]: s["libraries"] for s in counts["statuses"]} == {
            "want": {str(other.id): 1}, "reading": {}, "read": {}, "dropped": {}}
        db.rollback()
