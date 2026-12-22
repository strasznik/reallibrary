"""Reading progress sent later (the browser's offline queue) against progress made on other devices: the stored time is
when it was read, wrong device clocks, and what e-readers (KOSync, CrossPoint) and the reading log get from it."""

import hashlib
import shutil
import sys
import time
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import session_scope
from app.models import Comic, Library, ReadingDay, ReadProgress, utcnow
from app.services import client_ip
from app.services.kosync import partial_md5
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

HOUR = 3600


@pytest.fixture
def reader(libs):  # noqa: F811
    """A signed-in reader with an e-reader key, a 100-page comic, a 10-page PDF book and an EPUB."""
    from app.main import app

    client_ip.throttle.clear()
    stamp = str(time.time_ns())
    name = "sync-" + stamp
    uid = _user(name, "sync-pass-1")
    with session_scope() as db:
        books = db.scalar(select(Library).where(Library.kind == "book"))
        if books is None:
            books = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
            db.add(books)
            db.flush()
        folder = Path(books.path) / stamp
        folder.mkdir(parents=True)
        epub = import_file(db, bookfiles.make_epub(folder / f"Novel {stamp}.epub", f"Novel {stamp}", ["Ann Author"],
                                                   chapters=8))
        pdf = import_file(db, bookfiles.make_text_pdf(folder / f"Manual {stamp}.pdf",
                                                      [f"Page {n} of the manual {stamp}" for n in range(1, 11)]))
        comic = Comic(file_name=f"{stamp}.cbz", file_ext=".cbz", series_name=stamp, page_count=100,
                      library_id=db.scalar(select(Library.id).where(Library.kind == "comic", Library.is_dump.is_(False))),
                      path=str(libs / "Comics" / f"{stamp}.cbz"))
        db.add(comic)
        db.commit()
        ids = {"comic": comic.id, "epub": epub.id, "pdf": pdf.id}
        docs = {"epub": partial_md5(epub.path), "pdf": partial_md5(pdf.path)}
    with TestClient(app) as client:
        _signed_in(client, name, "sync-pass-1")
        key = client.post("/api/keys", json={"name": "e-reader"}, headers=H).json()["key"]
        yield Reader(client, uid, ids, docs, {"x-auth-user": name, "x-auth-key": hashlib.md5(key.encode()).hexdigest()})
    with session_scope() as db:  # the test database is shared: nothing of this stays in it
        for cid in ids.values():
            db.delete(db.get(Comic, cid))
        db.commit()
    shutil.rmtree(folder)


class Reader:
    def __init__(self, client, uid, ids, docs, device):
        self.client, self.uid, self.ids, self.docs, self.device = client, uid, ids, docs, device

    def save(self, what, page, **extra):
        r = self.client.post(f"/api/comics/{self.ids[what]}/progress", headers=H, json={"page": page, **extra})
        assert r.status_code == 200, r.text
        return r.json()

    def stored(self, what):
        with session_scope() as db:
            p = db.get(ReadProgress, (self.uid, self.ids[what]))
            return p.page, p.percentage, p.updated_at, p.completed

    def set(self, what, **values):
        with session_scope() as db:
            p = db.get(ReadProgress, (self.uid, self.ids[what])) or ReadProgress(user_id=self.uid, comic_id=self.ids[what])
            for k, v in values.items():
                setattr(p, k, v)
            db.add(p)
            db.commit()

    def device_put(self, what, pct, **extra):
        path = "/kosync/api/v1/progress" if "timestamp" in extra else "/kosync/syncs/progress"
        r = self.client.put(path, headers=self.device, json={"document": self.docs[what], "progress": "/body/p[1]",
                                                             "percentage": pct, "device": "Reader", "device_id": "r1", **extra})
        assert r.status_code == 200, r.text

    def device_get(self, what):
        return self.client.get(f"/kosync/syncs/progress/{self.docs[what]}", headers=self.device).json()

    def share(self, what):
        with session_scope() as db:
            return db.scalar(select(func.sum(ReadingDay.share)).where(ReadingDay.user_id == self.uid,
                                                                      ReadingDay.comic_id == self.ids[what])) or 0


# --- which save is newer ----------------------------------------------------------------------------------------------

def test_two_offline_devices_the_later_reading_wins_in_either_order(reader):
    # read on a tablet two hours ago, on a phone one hour ago; the tablet is back online first
    reader.save("comic", 10, age=2 * HOUR)
    page, _pct, at, _done = reader.stored("comic")
    assert page == 10 and abs((utcnow() - at).total_seconds() - 2 * HOUR) < 60
    assert reader.save("comic", 50, age=HOUR)["page"] == 50
    # and the other way round: the older save arrives last and changes nothing
    assert reader.save("comic", 10, age=2 * HOUR)["page"] == 50
    assert reader.stored("comic")[0] == 50


def test_an_offline_save_never_replaces_newer_live_reading(reader):
    reader.save("comic", 50)
    assert reader.save("comic", 70, age=HOUR)["page"] == 50
    # a live save has no time and always counts, also going back
    assert reader.save("comic", 5)["page"] == 5
    assert (utcnow() - reader.stored("comic")[2]).total_seconds() < 60


def test_a_clock_time_is_read_in_its_own_time_zone(reader):
    """Queued by a page loaded before the update: the device's clock time, here with an offset of +5 h."""
    reader.save("comic", 20, at=(datetime.now(UTC) - timedelta(hours=2)).astimezone(timezone(timedelta(hours=5))).isoformat())
    assert abs((utcnow() - reader.stored("comic")[2]).total_seconds() - 2 * HOUR) < 60
    assert reader.save("comic", 30, at=(datetime.now(UTC) - timedelta(hours=1)).isoformat())["page"] == 30


@pytest.mark.parametrize("late", [{"age": -HOUR}, {"at": (datetime.now(UTC) + timedelta(days=1)).isoformat()}])
def test_a_time_in_the_future_never_takes_the_reader_back(reader, late):
    """A device clock ahead (or set back between reading and sending) does not say when the page was read."""
    reader.save("comic", 50)
    assert reader.save("comic", 10, **late)["page"] == 50
    assert reader.save("comic", 60, **late)["page"] == 60  # further on: kept, but never stamped in the future
    assert reader.stored("comic")[2] <= utcnow()
    assert reader.save("comic", 61)["page"] == 61


def test_finished_offline_counts_when_it_was_read(reader):
    reader.save("comic", 99, age=3 * 24 * HOUR)
    with session_scope() as db:
        p = db.get(ReadProgress, (reader.uid, reader.ids["comic"]))
        assert p.completed and abs((utcnow() - p.completed_at).total_seconds() - 3 * 24 * HOUR) < 60


def test_reading_now_is_ordered_by_reading_time(reader):
    reader.save("comic", 10)
    reader.save("pdf", 3, age=HOUR)
    shown = [c["id"] for c in reader.client.get("/api/home").json()["continue"]]
    assert shown.index(reader.ids["comic"]) < shown.index(reader.ids["pdf"])


# --- the percentage e-readers get -------------------------------------------------------------------------------------

def test_a_position_without_a_percentage_drops_the_old_one(reader):
    reader.save("epub", 2, location="epubcfi(/6/6!/4/2)", percentage=0.25)
    reader.set("epub", updated_at=utcnow() - timedelta(hours=3))
    reader.device_put("epub", 0.5, timestamp=int(time.time()) - 2 * HOUR)
    assert reader.device_get("epub")["percentage"] == 0.5
    # read on in the browser, the percentage not known: the device keeps its own place, not 0.5 as the browser's
    reader.save("epub", 7, location="epubcfi(/6/16!/4/2)", age=HOUR)
    assert reader.stored("epub")[1] is None
    got = reader.device_get("epub")
    assert got["device"] == "Reader" and got["percentage"] == 0.5
    # known again: the browser's place is the newest
    reader.save("epub", 7, location="epubcfi(/6/16!/4/4)", percentage=0.9)
    assert reader.device_get("epub")["percentage"] == 0.9 and reader.device_get("epub")["device"] == "RealLibrary"


def test_a_percentage_sent_from_the_queue_reaches_the_device(reader):
    reader.device_put("epub", 0.3, timestamp=int(time.time()) - 5 * HOUR)
    reader.save("epub", 6, location="epubcfi(/6/14!/4/2)", percentage=0.8, age=HOUR)
    got = reader.device_get("epub")
    assert got["percentage"] == 0.8 and abs(got["timestamp"] - (time.time() - HOUR)) < 60


def test_the_same_position_keeps_its_percentage(reader):
    reader.save("epub", 2, location="epubcfi(/6/6!/4/2)", percentage=0.25)
    reader.save("epub", 2, location="epubcfi(/6/6!/4/2)")
    assert reader.stored("epub")[1] == 0.25


def test_a_page_based_file_takes_the_percentage_from_its_page(reader):
    reader.save("pdf", 1)
    assert reader.stored("pdf")[1] is None  # never synced: none
    reader.device_put("pdf", 0.3)
    reader.save("pdf", 7)
    assert reader.stored("pdf")[1] == pytest.approx(0.8)
    reader.save("pdf", 9)
    assert reader.stored("pdf")[1] == 1.0


def test_the_opds_page_stream_moves_the_percentage_too(reader):
    key = reader.client.post("/api/keys", json={"name": "stream"}, headers=H).json()["key"]
    with session_scope() as db:  # page streams are offered for files outside Books
        db.get(Comic, reader.ids["pdf"]).library_id = db.scalar(
            select(Library.id).where(Library.kind == "comic", Library.is_dump.is_(False)))
        db.commit()
    reader.set("pdf", page=1, percentage=0.2)
    assert reader.client.get(f"/opds/comics/{reader.ids['pdf']}/page/5?key={key}").status_code == 200
    assert reader.stored("pdf")[:2] == (5, pytest.approx(0.6))


def test_an_unknown_percentage_is_not_logged_as_read_again(reader):
    reader.save("epub", 4, location="epubcfi(/6/10!/4/2)", percentage=0.6)
    reader.save("epub", 5, location="epubcfi(/6/12!/4/2)")  # opened again: the percentage is not worked out yet
    reader.save("epub", 5, location="epubcfi(/6/12!/4/4)", percentage=0.65)
    assert reader.share("epub") == pytest.approx(0.65)


def test_an_offline_save_is_logged_on_its_own_day(reader):
    reader.save("comic", 30, age=3 * 24 * HOUR)
    with session_scope() as db:
        rows = list(db.scalars(select(ReadingDay).where(ReadingDay.user_id == reader.uid)))
        assert [(r.day, r.pages) for r in rows] == [((date.today() - timedelta(days=3)).isoformat(), 30)]


# --- a device that syncs later ----------------------------------------------------------------------------------------

def test_an_older_device_place_does_not_replace_newer_reading_in_the_app(reader):
    reader.save("epub", 6, location="epubcfi(/6/14!/4/2)", percentage=0.8)
    reader.device_put("epub", 0.2, timestamp=int(time.time()) - HOUR)
    assert reader.stored("epub")[:2] == (6, 0.8)
    assert reader.device_get("epub")["percentage"] == 0.8
    # without a time of its own a device's save is a live one, as before
    reader.device_put("epub", 0.3)
    assert reader.stored("epub")[1] == 0.3


# --- a file that is gone ----------------------------------------------------------------------------------------------

def test_opds_download_of_a_file_missing_from_disk_is_not_found(reader):
    key = reader.client.post("/api/keys", json={"name": "files"}, headers=H).json()["key"]
    assert reader.client.get(f"/opds/comics/{reader.ids['comic']}/file?key={key}").status_code == 404
    assert reader.client.get(f"/opds/comics/{reader.ids['epub']}/file?key={key}").status_code == 200
