"""Whose place counts when an item is open on two devices (services/reading_places.py): a save that says which place it
started from is not taken over a newer place of another device, for every kind of item; without that field (older
clients, e-readers, the offline queue) a live save wins as before."""

import os
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import KIND_WATCH, Comic, Library, ReadProgress, User, WatchVideo
from app.services import replace
from app.services.reading_places import moved_elsewhere, read_again, stamp
from tests.test_articles import _one_article, article_library
from tests.test_file_safety_0_26 import H
from tests.test_progress_sync import reader  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

NOON = datetime(2030, 5, 1, 12, 0, 0, 250_000)


@pytest.mark.parametrize(("stored", "based_on", "moved"), [
    (NOON, None, False),                                   # an older client says nothing: as before
    (None, NOON, False),                                   # the place is gone (marked as not read): nothing to protect
    (None, "", False),
    (NOON, "", True),                                      # opened before anything was read, read elsewhere since
    (NOON, NOON.replace(tzinfo=UTC), False),               # its own last save, or the place it opened with
    (NOON, NOON.replace(tzinfo=UTC) - timedelta(milliseconds=1), True),
    (NOON, NOON.replace(tzinfo=UTC) + timedelta(hours=1), False),
    (NOON, (NOON + timedelta(hours=2)).replace(tzinfo=timezone(timedelta(hours=2))), False),  # the same moment
])
def test_a_place_moved_elsewhere(stored, based_on, moved):
    assert moved_elsewhere(stored, based_on) is moved


def test_the_time_the_app_sends_comes_back_exactly():
    assert stamp(NOON) == "2030-05-01T12:00:00.250000Z" and stamp(None) is None
    assert not moved_elsewhere(NOON, datetime.fromisoformat(stamp(NOON)))


@pytest.mark.parametrize(("completed", "finished", "saved", "again"), [
    (False, None, NOON, False),
    (True, NOON, NOON + timedelta(milliseconds=5), False),  # finished, or marked as read: both times set together
    (True, NOON, NOON + timedelta(minutes=5), True),
    (True, None, NOON, False),                              # finished before the app kept that time
    (False, NOON, NOON + timedelta(days=1), False),         # marked as not read since
])
def test_a_finished_item_read_on_is_read_again(completed, finished, saved, again):
    assert read_again(completed, finished, saved) is again


# --- comics and books -------------------------------------------------------------------------------------------------

def test_a_comic_left_open_does_not_take_back_what_was_read_on_another_device(reader):  # noqa: F811
    opened = reader.save("comic", 11)["updated_at"]         # the tablet stays open at page 12
    assert reader.save("comic", 60, based_on=opened)["page"] == 60  # the phone reads on
    late = reader.save("comic", 12, based_on=opened)        # one page turned on the tablet
    assert late["elsewhere"] and late["kept"] and late["page"] == 60 and not late["completed"]
    assert reader.stored("comic")[0] == 60
    # "Stay here": the next save starts from the newer place and is taken
    assert reader.save("comic", 12, based_on=late["updated_at"]).get("elsewhere") is None
    assert reader.stored("comic")[0] == 12


def test_a_reader_follows_its_own_saves(reader):  # noqa: F811
    at = ""  # nothing read yet
    for page in (1, 2, 3, 2):
        got = reader.save("comic", page, based_on=at)
        assert got["page"] == page and "elsewhere" not in got
        at = got["updated_at"]
    # the same place once more writes nothing and still names its time
    assert reader.save("comic", 2, based_on=at)["updated_at"] == at


def test_opened_before_the_first_page_was_read_elsewhere(reader):  # noqa: F811
    reader.save("comic", 40)
    assert reader.save("comic", 1, based_on="")["elsewhere"]
    assert reader.stored("comic")[0] == 40


def test_clients_that_do_not_say_where_they_started_save_as_before(reader):  # noqa: F811
    reader.save("comic", 60)
    assert reader.save("comic", 12)["page"] == 12
    # a save sent late goes by its age, whatever else it says
    opened = reader.save("comic", 13)["updated_at"]
    reader.set("comic", updated_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2))
    assert reader.save("comic", 14, based_on=opened, age=3600)["page"] == 14


def test_a_place_from_an_e_reader_is_another_device_too(reader):  # noqa: F811
    reader.save("epub", 1, location="epubcfi(/6/4!/4/2)", percentage=0.1)
    minute_ago = datetime.now(UTC) - timedelta(minutes=1)
    reader.set("epub", updated_at=minute_ago.replace(tzinfo=None))
    opened = minute_ago.isoformat()
    reader.device_put("epub", 0.6)
    got = reader.save("epub", 1, location="epubcfi(/6/4!/4/4)", percentage=0.11, based_on=opened)
    assert got["elsewhere"] and got["percentage"] == 0.6 and got["location"] is None
    assert reader.stored("epub")[1] == 0.6


def test_a_finished_comic_read_on_stays_finished(reader):  # noqa: F811
    def detail():
        return reader.client.get(f"/api/comics/{reader.ids['comic']}").json()["progress"]

    done = reader.save("comic", 99)
    assert done["completed"] and not done["again"] and not detail()["again"]
    reader.set("comic", completed_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1))
    on = reader.save("comic", 40, based_on=done["updated_at"])
    assert on["completed"] and on["again"] and on["page"] == 40 and detail()["again"]


def test_a_finished_audiobook_listened_to_again_stays_finished(libs):  # noqa: F811
    with _audiobook(libs) as (client, address, _body, _place):
        def save(**body):
            return client.post(f"{address}/progress", json=body, headers=H).json()

        assert save(track=0, position=0.5)["completed"] is False
        assert save(track=1, position=0.5, completed=True)["completed"] is True
        assert save(track=0, position=0.2)["completed"] is True


# --- audiobooks, videos, podcasts, Watch later, articles ----------------------------------------------------------------

@contextmanager
def _audiobook(libs):  # noqa: F811
    from tests.test_audiobooks import _library_book, _reader

    aid = _library_book(libs, "Zplaces Book")
    yield _reader(), f"/api/audiobooks/{aid}", lambda s: {"track": 1, "position": s}, \
        lambda d: (d["progress"]["position"], d["progress"]["updated_at"])


@contextmanager
def _video(libs):  # noqa: F811
    from tests.test_videos import _library_course, _reader

    cid = _library_course(libs, "Zplaces Course")
    yield _reader(), f"/api/videos/{cid}", lambda s: {"lesson": 1, "position": s}, \
        lambda d: (d["lessons"][1]["progress"]["position"], d["lessons"][1]["progress"]["updated_at"])


@contextmanager
def _podcast(libs):  # noqa: F811
    from tests.test_podcasts import _library_show, _reader

    pid = _library_show(libs, "Zplaces Show")
    yield _reader(), f"/api/podcasts/{pid}", lambda s: {"lesson": 0, "position": s}, \
        lambda d: (d["episodes"][0]["progress"]["position"], d["episodes"][0]["progress"]["updated_at"])


@contextmanager
def _saved_video(libs):  # noqa: F811
    from tests.test_videos import _reader

    with session_scope() as db:
        library = Library(name="Places", path=str(libs / "Places"), kind=KIND_WATCH, sort_order=90)
        db.add(library)
        db.flush()
        row = WatchVideo(library_id=library.id, path=str(libs / "Places" / "one"), video_id="Pp1Ll2Aa3Cc", title="Tides",
                         status="ready", duration_s=900.0)
        db.add(row)
        db.commit()
        wid, lib_id = row.id, library.id
    try:
        yield _reader(), f"/api/watch-later/{wid}", lambda s: {"position": s}, lambda d: (d["position"], d["updated_at"])
    finally:
        with session_scope() as db:
            db.delete(db.get(WatchVideo, wid))
            db.flush()
            db.delete(db.get(Library, lib_id))
            db.commit()


@contextmanager
def _article(libs):  # noqa: F811
    from tests.test_videos import _reader

    with article_library(libs) as root:
        aid = _one_article(root)
        yield _reader(), f"/api/articles/{aid}", lambda s: {"percentage": s / 1000}, \
            lambda d: (d["percentage"] * 1000, d["place_at"])


@pytest.mark.parametrize("item", [_audiobook, _video, _podcast, _saved_video, _article])
def test_every_player_keeps_a_newer_place_of_another_device(libs, item):  # noqa: F811
    with item(libs) as (client, address, body, place):
        def save(seconds, **extra):
            method, path = ("PUT", f"{address}/state") if "/articles/" in address else ("POST", f"{address}/progress")
            r = client.request(method, path, json=body(seconds) | extra, headers=H)
            assert r.status_code == 200, r.text
            return r.json()

        def stored():
            return place(client.get(address).json())

        save(300)
        assert stored()[0] == pytest.approx(300)
        opened = stored()[1]
        save(600, based_on=opened)                      # listened on elsewhere
        late = save(301, based_on=opened)               # the page left open
        assert late["elsewhere"] and late["kept"] and stored()[0] == pytest.approx(600)
        newest = stored()[1]
        assert newest in (late.get("updated_at"), late.get("place_at"))  # what "Stay here" starts from
        assert "elsewhere" not in save(301, based_on=newest) and stored()[0] == pytest.approx(301)
        save(20)                                        # a client that says nothing
        assert stored()[0] == pytest.approx(20)


# --- another file with fewer pages -------------------------------------------------------------------------------

PLACES = [  # page (from 0) of 30, finished -> page of 24
    (3, False, 3), (22, False, 22),  # inside the new file: stays
    (23, False, 18),                 # would be its last page, which counts as read
    (24, False, 19), (29, False, 22),  # past its end: the same share of it, never the last page
    (29, True, 23), (12, True, 12),  # finished stays finished
]


def _places(comic_id, places):
    """A reader per place."""
    with session_scope() as db:
        for n, (page, completed, _after) in enumerate(places):
            user = User(username=f"places-{comic_id}-{n}", password_hash="x")
            db.add(user)
            db.flush()
            db.add(ReadProgress(user_id=user.id, comic_id=comic_id, page=page, completed=completed, updated_at=NOON))


def _stored(comic_id):
    with session_scope() as db:
        rows = db.query(ReadProgress).filter_by(comic_id=comic_id).order_by(ReadProgress.user_id).all()
        assert all(p.updated_at == NOON for p in rows)  # nobody read on
        return [(p.page, p.completed) for p in rows]


@pytest.mark.parametrize("how", ["replaced in the app", "changed on disk"])
def test_a_file_with_fewer_pages_never_finishes_an_unfinished_comic(libs, how):  # noqa: F811
    name = "Shorter " + how.split()[0]
    path = make_cbz(libs / "Comics" / name / f"{name} 001.cbz", pages=30)
    with session_scope() as db:
        comic_id = import_file(db, path).id
    _places(comic_id, PLACES)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        if how == "changed on disk":
            make_cbz(path, pages=24)
            os.utime(path, (time.time() + 5, time.time() + 5))
            assert import_file(db, path).id == comic_id
        else:
            replace.replace_file(db, comic, make_cbz(libs / "upload" / f"{name}.cbz", pages=24))
        assert comic.page_count == 24
    assert _stored(comic_id) == [(after, completed) for _page, completed, after in PLACES]


def test_an_e_book_with_fewer_chapters_opens_at_the_same_share(libs):  # noqa: F811
    path = libs / "Books" / "Fewer Chapters" / "Fewer Chapters.epub"
    path.parent.mkdir(parents=True, exist_ok=True)
    bookfiles.make_epub(path, "Fewer Chapters", ["Ann Author"], chapters=10)
    with session_scope() as db:
        if not db.query(Library).filter_by(kind="book").count():
            db.add(Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3))
            db.flush()
        comic = import_file(db, path)
        comic_id, before = comic.id, comic.page_count
    _places(comic_id, [(before - 1, False, 0), (3, False, 0)])
    with session_scope() as db:
        for p in db.query(ReadProgress).filter_by(comic_id=comic_id):
            p.location, p.percentage = "epubcfi(/6/8!/4/2)", 0.5
    with session_scope() as db:
        new = libs / "upload" / "Fewer Chapters.epub"
        new.parent.mkdir(parents=True, exist_ok=True)
        bookfiles.make_epub(new, "Fewer Chapters", ["Ann Author"], chapters=5)
        comic = db.get(Comic, comic_id)
        replace.replace_file(db, comic, new)
        now = comic.page_count
        assert 3 < now < before
    last, inside = _stored(comic_id)
    assert last == (round((before - 1) * now / before), False) and inside == (3, False)
    with session_scope() as db:
        rows = db.query(ReadProgress).filter_by(comic_id=comic_id).order_by(ReadProgress.user_id).all()
        assert [(p.location, p.percentage) for p in rows] == [(None, 0.5), ("epubcfi(/6/8!/4/2)", 0.5)]
