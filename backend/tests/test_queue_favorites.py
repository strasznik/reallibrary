"""Favourites and the ordered read-later queue (services/queue.py, api/lists.py), per user.

The queue takes series, comic issues/volumes, books, audiobooks and video courses; for a book it is the same thing as
the 0.56 "Want to read" status; finished items leave it by themselves."""

import sys
from datetime import timedelta

import pytest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import get_engine, session_scope
from app.models import (Audiobook, AudioTrack, Comic, Favorite, Library, QueueItem, ReadingStatus, ReadProgress,
                        VideoCourse, VideoLesson, utcnow)
from app.services import queue, shelves
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _app():
    from app.main import app

    return app


_MADE: dict[str, list] = {"audiobook": [], "video": [], "library": [], "comic": [], "series": [], "file": []}
USER_PREFIXES = ("queue-", "fav-")


@pytest.fixture(scope="module", autouse=True)
def _leave_nothing_behind():
    """The test database is shared by the whole run: the audiobooks, courses and libraries made here go at the end
    (other files count the courses of the video library)."""
    yield
    from app.models import Series, SeriesMerge, User

    with session_scope() as db:
        # comics and books imported here, their series (also a merge's target), the merge rows and the users
        series_ids = set(_MADE["series"])
        for cid in _MADE["comic"]:
            if (c := db.get(Comic, cid)) is not None:
                series_ids.add(c.series_id)
                db.delete(c)
        db.flush()
        series_ids.discard(None)
        if series_ids:
            for m in db.scalars(select(SeriesMerge).where(SeriesMerge.source_id.in_(series_ids)
                                                          | SeriesMerge.target_id.in_(series_ids))):
                db.delete(m)
            for sid in series_ids:
                if (ser := db.get(Series, sid)) is not None and not db.scalar(
                        select(Comic.id).where(Comic.series_id == sid).limit(1)):
                    db.delete(ser)
        for u in db.scalars(select(User)):
            if u.username.startswith(USER_PREFIXES):
                db.delete(u)
        db.flush()
        for aid in _MADE["audiobook"]:
            if (a := db.get(Audiobook, aid)) is not None:
                db.delete(a)
        for cid in _MADE["video"]:
            if (c := db.get(VideoCourse, cid)) is not None:
                db.delete(c)
        db.flush()
        for lid in _MADE["library"]:
            if (lib := db.get(Library, lid)) is not None:
                db.delete(lib)
    for path in _MADE["file"]:
        path.unlink(missing_ok=True)
        for parent in path.parents:  # the folders the files were made in, while empty
            if parent == libs_root():
                break
            try:
                parent.rmdir()
            except OSError:
                break


def libs_root() -> Path:
    from app.config import get_config

    return get_config().library_dir


def _lib(db, libs, kind: str, name: str) -> Library:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == kind, Library.is_dump.is_(False)))
    if lib is None:
        lib = Library(name=name, path=str(libs / name), kind=kind, sort_order=5)
        db.add(lib)
        db.flush()
        if kind != "book":  # the Books library holds real imported files: other files expect it to stay
            _MADE["library"].append(lib.id)
    return lib


def _book(db, libs, name: str) -> Comic:  # noqa: F811
    lib = _lib(db, libs, "book", "Books")
    path = Path(lib.path) / "Queue Author" / name / f"{name}.epub"
    bookfiles.make_epub(path, name, ["Queue Author"], chapters=3)
    _MADE["file"].append(path)
    c = import_file(db, path)
    _MADE["comic"].append(c.id)
    _MADE["series"].append(c.series_id)
    return c


def _issues(db, libs, series: str, n: int) -> list[Comic]:  # noqa: F811
    out = []
    for i in range(1, n + 1):
        path = make_cbz(libs / "Comics" / "Queue Pub" / series / f"{series} {i:03d} (2021).cbz")
        _MADE["file"].append(path)
        out.append(import_file(db, path))
    db.flush()
    _MADE["comic"] += [c.id for c in out]
    _MADE["series"] += [c.series_id for c in out]
    assert len({c.series_id for c in out}) == 1
    return out


def _audiobook(db, libs, title: str, seconds: float = 600.0) -> Audiobook:  # noqa: F811
    lib = _lib(db, libs, "audiobook", "Audiobooks")
    a = Audiobook(library_id=lib.id, path=str(Path(lib.path) / title), title=title, duration_s=seconds, track_count=1)
    a.tracks.append(AudioTrack(idx=0, rel_path="01.mp3", title="One", duration_s=seconds))
    db.add(a)
    db.flush()
    _MADE["audiobook"].append(a.id)
    return a


def _course(db, libs, title: str, lessons: int = 2) -> VideoCourse:  # noqa: F811
    lib = _lib(db, libs, "video", "Videos")
    c = VideoCourse(library_id=lib.id, path=str(Path(lib.path) / title), title=title, lesson_count=lessons)
    for i in range(lessons):
        c.lessons.append(VideoLesson(idx=i, rel_path=f"{i:02d}.mp4", title=f"Lesson {i}", duration_s=60.0))
    db.add(c)
    db.flush()
    _MADE["video"].append(c.id)
    return c


def _queue(client) -> list[tuple[str, int]]:
    r = client.get("/api/queue")
    assert r.status_code == 200
    return [(i["kind"], i["id"]) for i in r.json()["items"]]


# --- add, remove, reorder, per user ----------------------------------------------------------------------------------

def test_queue_add_remove_reorder_and_per_user(libs):  # noqa: F811
    _user("queue-a", "queue-pass-1")
    _user("queue-b", "queue-pass-2")
    with session_scope() as db:
        issues = _issues(db, libs, "Queue Order Saga", 2)
        book = _book(db, libs, "Queue Order Book")
        audio = _audiobook(db, libs, "Queue Order Audio")
        course = _course(db, libs, "Queue Order Course")
        db.commit()
        series_id, issue_id, book_id, audio_id, course_id = (issues[0].series_id, issues[1].id, book.id, audio.id,
                                                             course.id)
    with TestClient(_app()) as client:
        _signed_in(client, "queue-a", "queue-pass-1")
        for kind, tid in (("series", series_id), ("comic", issue_id), ("comic", book_id), ("audiobook", audio_id),
                          ("video", course_id)):
            r = client.post("/api/queue", json={"kind": kind, "id": tid}, headers=H)
            assert r.status_code == 200 and r.json()["queued"] is True
        order = [("series", series_id), ("comic", issue_id), ("comic", book_id), ("audiobook", audio_id),
                 ("video", course_id)]
        assert _queue(client) == order
        # adding again keeps the place
        client.post("/api/queue", json={"kind": "series", "id": series_id}, headers=H)
        assert _queue(client) == order
        assert client.get(f"/api/lists/marks/audiobook/{audio_id}").json()["position"] == 4

        def move(kind, tid, to):
            r = client.post(f"/api/queue/{kind}/{tid}/move", json={"to": to}, headers=H)
            assert r.status_code == 200, r.text

        move("video", course_id, "top")
        assert _queue(client)[0] == ("video", course_id)
        move("video", course_id, "down")
        assert _queue(client)[:2] == [("series", series_id), ("video", course_id)]
        move("series", series_id, "up")  # already first: stays
        assert _queue(client)[0] == ("series", series_id)
        move("comic", book_id, "bottom")
        assert _queue(client)[-1] == ("comic", book_id)
        assert client.post(f"/api/queue/comic/{book_id}/move", json={"to": "sideways"}, headers=H).status_code == 400
        assert client.post("/api/queue", json={"kind": "planet", "id": 1}, headers=H).status_code == 400

        assert client.delete(f"/api/queue/audiobook/{audio_id}", headers=H).json()["queued"] is False
        assert ("audiobook", audio_id) not in _queue(client)
        mine = _queue(client)

        # another user: an empty queue, cannot move mine, own queue apart
        _signed_in(client, "queue-b", "queue-pass-2")
        assert _queue(client) == []
        assert client.post(f"/api/queue/series/{series_id}/move", json={"to": "top"}, headers=H).status_code == 404
        client.post("/api/queue", json={"kind": "comic", "id": issue_id}, headers=H)
        assert _queue(client) == [("comic", issue_id)]
        client.delete(f"/api/queue/comic/{issue_id}", headers=H)
        _signed_in(client, "queue-a", "queue-pass-1")
        assert _queue(client) == mine


def test_hidden_targets_stay_but_are_not_shown(libs):  # noqa: F811
    _user("queue-hide", "queue-pass-3")
    with session_scope() as db:
        (issue,) = _issues(db, libs, "Queue Hidden Run", 1)
        db.commit()
        issue_id = issue.id
    with TestClient(_app()) as client:
        _signed_in(client, "queue-hide", "queue-pass-3")
        client.post("/api/queue", json={"kind": "comic", "id": issue_id}, headers=H)
        client.put(f"/api/favorites/comic/{issue_id}", json={"on": True}, headers=H)
        with session_scope() as db:
            db.get(Comic, issue_id).trashed = True
        assert _queue(client) == []
        assert client.get("/api/favorites").json()["items"] == []
        # a trashed thing cannot be added (its page shows no buttons)
        assert client.get(f"/api/lists/marks/comic/{issue_id}").json()["allowed"] is False
        assert client.post("/api/queue", json={"kind": "comic", "id": issue_id}, headers=H).status_code == 404
        with session_scope() as db:
            db.get(Comic, issue_id).trashed = False
        assert _queue(client) == [("comic", issue_id)]
        assert [i["id"] for i in client.get("/api/favorites").json()["items"]] == [issue_id]


# --- books: the queue IS "Want to read" ------------------------------------------------------------------------------

def test_book_queue_and_want_status_are_one_thing(libs):  # noqa: F811
    uid = _user("queue-books", "queue-pass-4")
    with session_scope() as db:
        a, b, c, d = (_book(db, libs, f"Queue Want {n}") for n in ("Alpha", "Beta", "Gamma", "Delta"))
        db.commit()
        a_id, b_id, c_id, d_id, lib_id = a.id, b.id, c.id, d.id, a.library_id
    with TestClient(_app()) as client:
        _signed_in(client, "queue-books", "queue-pass-4")

        def status(cid):
            return client.get(f"/api/comics/{cid}/shelves").json()["status"]

        def listed(shelf):
            items = client.get(f"/api/comics?library_id={lib_id}&shelf={shelf}&limit=500").json()["items"]
            return {i["id"] for i in items} & {a_id, b_id, c_id, d_id}

        # into the queue -> "want"
        client.post("/api/queue", json={"kind": "comic", "id": a_id}, headers=H)
        assert status(a_id) == "want"
        # "want" picked -> at the end of the queue (also in bulk)
        client.put(f"/api/comics/{b_id}/shelves", json={"status": "want"}, headers=H)
        client.post("/api/shelves/apply", json={"comic_ids": [c_id, d_id], "status": "want"}, headers=H)
        assert _queue(client) == [("comic", a_id), ("comic", b_id), ("comic", c_id), ("comic", d_id)]
        assert listed("want") == {a_id, b_id, c_id, d_id}  # the shelf filter keeps working
        # out of the queue -> "want" taken away
        client.delete(f"/api/queue/comic/{a_id}", headers=H)
        assert status(a_id) is None and listed("want") == {b_id, c_id, d_id}
        # "dropped" and "read" leave the queue; "reading" picked by hand stays; "" clears a picked "want"
        client.put(f"/api/comics/{b_id}/shelves", json={"status": "dropped"}, headers=H)
        client.put(f"/api/comics/{c_id}/shelves", json={"status": "reading"}, headers=H)
        assert _queue(client) == [("comic", c_id), ("comic", d_id)]
        client.put(f"/api/comics/{c_id}/shelves", json={"status": "read"}, headers=H)
        assert _queue(client) == [("comic", d_id)]
        client.put(f"/api/comics/{d_id}/shelves", json={"status": ""}, headers=H)
        assert _queue(client) == [] and listed("want") == set()
        # a book being read stays in the queue; read to the end, it leaves (and its "want" with it)
        client.post("/api/queue", json={"kind": "comic", "id": a_id}, headers=H)
        assert client.post(f"/api/comics/{a_id}/progress", json={"page": 1, "percentage": 0.5},
                           headers=H).status_code == 200
        assert _queue(client) == [("comic", a_id)] and status(a_id) == "reading"
        client.post(f"/api/comics/{a_id}/progress", json={"page": 2, "percentage": 1.0, "completed": True}, headers=H)
        assert _queue(client) == [] and status(a_id) == "read"
        with session_scope() as db:
            assert db.get(ReadingStatus, (uid, a_id)) is None
        # a read book queued again (to read it again) stays until it is read again
        client.post("/api/queue", json={"kind": "comic", "id": a_id}, headers=H)
        assert _queue(client) == [("comic", a_id)] and status(a_id) == "want"


def test_existing_want_rows_join_the_queue_in_the_order_they_were_picked(libs):  # noqa: F811
    from app import migrations

    u1 = _user("queue-mig-1", "queue-pass-5")
    u2 = _user("queue-mig-2", "queue-pass-6")
    with session_scope() as db:
        books = [_book(db, libs, f"Queue Old Want {n}") for n in range(3)]
        db.flush()
        t0 = utcnow() - timedelta(days=30)
        ids = [b.id for b in books]
        # u1 picked them 2, 0, 1 (oldest first); u2 only book 1; one "reading" row is no "want"
        for cid, days in ((ids[2], 0), (ids[0], 1), (ids[1], 2)):
            db.add(ReadingStatus(user_id=u1, comic_id=cid, status="want", set_at=t0 + timedelta(days=days)))
        db.add(ReadingStatus(user_id=u2, comic_id=ids[1], status="want", set_at=t0))
        db.add(ReadingStatus(user_id=u2, comic_id=ids[2], status="reading", set_at=t0))
    with get_engine().begin() as conn:
        migrations._want_to_queue(conn)
        migrations._want_to_queue(conn)  # every start: a no-op once done
    with session_scope() as db:
        assert [(r.kind, r.comic_id) for r in queue.items(db, u1)] == [("comic", ids[2]), ("comic", ids[0]),
                                                                       ("comic", ids[1])]
        assert [r.comic_id for r in queue.items(db, u2)] == [ids[1]]
        assert queue.items(db, u1)[0].added_at == t0
    with TestClient(_app()) as client:
        _signed_in(client, "queue-mig-1", "queue-pass-5")
        assert _queue(client) == [("comic", ids[2]), ("comic", ids[0]), ("comic", ids[1])]


# --- finished items leave by themselves ------------------------------------------------------------------------------

def test_finished_items_leave_the_queue_for_every_kind(libs):  # noqa: F811
    uid = _user("queue-done", "queue-pass-7")
    with session_scope() as db:
        issues = _issues(db, libs, "Queue Done Saga", 3)
        (single,) = _issues(db, libs, "Queue Done One Shot Run", 1)
        audio = _audiobook(db, libs, "Queue Done Audio", 600.0)
        course = _course(db, libs, "Queue Done Course", 2)
        course2 = _course(db, libs, "Queue Done Course Two", 1)
        db.commit()
        series_id, issue_ids, single_id = issues[0].series_id, [c.id for c in issues], single.id
        audio_id, course_id, course2_id = audio.id, course.id, course2.id
    with TestClient(_app()) as client:
        _signed_in(client, "queue-done", "queue-pass-7")
        for kind, tid in (("series", series_id), ("comic", single_id), ("audiobook", audio_id), ("video", course_id),
                          ("video", course2_id)):
            client.post("/api/queue", json={"kind": kind, "id": tid}, headers=H)

        # a series: shows the next issue; reading on moves it; read through, it leaves
        item = client.get("/api/queue").json()["items"][0]
        assert item["kind"] == "series" and item["next"]["id"] == issue_ids[0] and item["again"] is False
        client.post(f"/api/comics/{issue_ids[0]}/read", json={"completed": True}, headers=H)
        assert client.get("/api/queue").json()["items"][0]["next"]["id"] == issue_ids[1]
        client.post("/api/comics/read", json={"completed": True, "comic_ids": issue_ids[1:]}, headers=H)
        assert ("series", series_id) not in _queue(client)
        with session_scope() as db:
            assert db.scalar(select(QueueItem).where(QueueItem.user_id == uid,
                                                     QueueItem.series_id == series_id)) is None

        # an issue read to its last page in the reader
        client.post(f"/api/comics/{single_id}/progress", json={"page": 2}, headers=H)
        assert ("comic", single_id) not in _queue(client)

        # an audiobook played to its end
        client.post(f"/api/audiobooks/{audio_id}/progress", json={"track": 0, "position": 300}, headers=H)
        assert ("audiobook", audio_id) in _queue(client)
        client.post(f"/api/audiobooks/{audio_id}/progress", json={"track": 0, "position": 599}, headers=H)
        assert ("audiobook", audio_id) not in _queue(client)

        # a course: one lesson of two is not enough; the second finishes it
        client.post(f"/api/videos/{course_id}/progress", json={"lesson": 0, "position": 60, "completed": True},
                    headers=H)
        assert ("video", course_id) in _queue(client)
        client.post(f"/api/videos/{course_id}/progress", json={"lesson": 1, "position": 60, "completed": True},
                    headers=H)
        assert ("video", course_id) not in _queue(client)
        # "Mark the course as watched"
        client.post(f"/api/videos/{course2_id}/watched", json={"watched": True}, headers=H)
        assert _queue(client) == []

        # a series read before it was queued stays (to read again), starting from its first issue
        client.post("/api/queue", json={"kind": "series", "id": series_id}, headers=H)
        item = client.get("/api/queue").json()["items"][0]
        assert item["again"] is True and item["next"]["id"] == issue_ids[0]


def test_a_finish_from_a_device_hides_the_item_until_the_next_settle(libs):  # noqa: F811
    uid = _user("queue-sync", "queue-pass-8")
    with session_scope() as db:
        (issue,) = _issues(db, libs, "Queue Sync Run", 1)
        db.commit()
        issue_id = issue.id
    with TestClient(_app()) as client:
        _signed_in(client, "queue-sync", "queue-pass-8")
        client.post("/api/queue", json={"kind": "comic", "id": issue_id}, headers=H)
        with session_scope() as db:  # a KOReader / OPDS write: no queue code runs
            db.add(ReadProgress(user_id=uid, comic_id=issue_id, page=2, completed=True,
                                updated_at=utcnow() + timedelta(seconds=1), completed_at=utcnow()))
        assert _queue(client) == []
        with session_scope() as db:
            assert len(queue.items(db, uid)) == 1
            assert queue.settle(db, uid) == 1
            assert queue.items(db, uid) == []


# --- favourites ------------------------------------------------------------------------------------------------------

def test_favourites_toggle_list_filter_and_per_user(libs):  # noqa: F811
    fav_a = _user("fav-a", "fav-pass-1")
    _user("fav-b", "fav-pass-2")
    with session_scope() as db:
        issues = _issues(db, libs, "Fav Saga", 2)
        audio = _audiobook(db, libs, "Fav Audio")
        course = _course(db, libs, "Fav Course")
        db.commit()
        series_id, issue_id, audio_id, course_id = issues[0].series_id, issues[0].id, audio.id, course.id
    with TestClient(_app()) as client:
        _signed_in(client, "fav-a", "fav-pass-1")
        for kind, tid in (("series", series_id), ("comic", issue_id), ("audiobook", audio_id), ("video", course_id)):
            r = client.put(f"/api/favorites/{kind}/{tid}", json={"on": True}, headers=H)
            assert r.status_code == 200 and r.json()["favorite"] is True
        with session_scope() as db:  # newest first: make the order certain
            rows = list(db.scalars(select(Favorite).where(Favorite.user_id == fav_a)))
            base = utcnow()
            for n, (kind, tid) in enumerate((("series", series_id), ("comic", issue_id), ("audiobook", audio_id),
                                            ("video", course_id))):
                for r in rows:
                    if r.kind == kind and r.target_id == tid:
                        r.added_at = base + timedelta(minutes=n)
        data = client.get("/api/favorites").json()
        assert [(i["kind"], i["id"]) for i in data["items"]] == [("video", course_id), ("audiobook", audio_id),
                                                                 ("comic", issue_id), ("series", series_id)]
        assert data["counts"] == {"series": 1, "comic": 1, "audiobook": 1, "video": 1}
        assert [i["id"] for i in client.get("/api/favorites?kind=audiobook").json()["items"]] == [audio_id]
        assert data["items"][3]["series"]["id"] == series_id and data["items"][2]["comic"]["id"] == issue_id
        assert client.get(f"/api/lists/marks/series/{series_id}").json()["favorite"] is True
        assert client.put(f"/api/favorites/series/{series_id}", json={"on": False}, headers=H).json()["favorite"] is False
        assert len(client.get("/api/favorites").json()["items"]) == 3
        # bulk (the selection bar)
        r = client.post("/api/favorites/apply", json={"kind": "comic", "ids": [c.id for c in issues]}, headers=H)
        assert r.json()["count"] == 2
        r = client.post("/api/queue/apply", json={"kind": "comic", "ids": [c.id for c in issues]}, headers=H)
        assert r.json()["count"] == 2 and len(_queue(client)) == 2
        # Home: both rows
        home = client.get("/api/lists/home").json()
        assert [i["id"] for i in home["queue"]] == [c.id for c in issues] and home["queue"][0]["position"] == 1
        assert home["favorites_total"] == 4 and home["favorites"][0]["kind"] == "video"

        _signed_in(client, "fav-b", "fav-pass-2")
        assert client.get("/api/favorites").json()["items"] == []
        assert client.get(f"/api/lists/marks/video/{course_id}").json()["favorite"] is False
        home = client.get("/api/lists/home").json()
        assert home["queue"] == [] and home["favorites"] == []


def test_deleted_targets_take_their_list_rows_with_them(libs):  # noqa: F811
    uid = _user("queue-cascade", "queue-pass-9")
    with session_scope() as db:
        a = _audiobook(db, libs, "Queue Cascade Audio")
        db.flush()
        queue.add(db, uid, "audiobook", a.id)
        queue.set_favorite(db, uid, "audiobook", a.id, True)
        aid = a.id
    with session_scope() as db:
        db.delete(db.get(Audiobook, aid))
    with session_scope() as db:
        assert db.scalar(select(QueueItem).where(QueueItem.audiobook_id == aid)) is None
        assert db.scalar(select(Favorite).where(Favorite.audiobook_id == aid)) is None


def test_book_formats_resolve_to_the_book_and_status_helper_agrees(libs):  # noqa: F811
    uid = _user("queue-formats", "queue-pass-10")
    with session_scope() as db:
        book = _book(db, libs, "Queue Formats Book")
        other = _book(db, libs, "Queue Formats Other")
        other.book_id = book.id  # pretend: another format of the same book
        db.flush()
        row = queue.add(db, uid, "comic", other.id)
        assert row.comic_id == book.id
        assert shelves.of_book(db, uid, book)["status"] == "want"
        assert queue.marks(db, uid, "comic", other.id)["queued"] is True
        other.book_id = None


# --- a merged series takes its queue places and favourites along ----------------------------------

def test_series_merge_moves_queue_places_and_favourites_to_the_target(libs):  # noqa: F811
    from app.models import Series
    from app.services import series_merge

    ua = _user("queue-merge-a", "queue-pass-11")
    ub = _user("queue-merge-b", "queue-pass-12")
    with session_scope() as db:
        src = _issues(db, libs, "Queue Merge Source", 2)
        dst = _issues(db, libs, "Queue Merge Target", 2)
        (other,) = _issues(db, libs, "Queue Merge Other", 1)
        s_id, t_id, o_id = src[0].series_id, dst[0].series_id, other.id
        assert s_id != t_id
        # A: source first, an issue, then the target; both hearted. B: only the source, queued and hearted.
        queue.add(db, ua, "series", s_id)
        queue.add(db, ua, "comic", o_id)
        queue.add(db, ua, "series", t_id)
        queue.set_favorite(db, ua, "series", s_id, True)
        queue.set_favorite(db, ua, "series", t_id, True)
        queue.add(db, ub, "comic", o_id)
        queue.add(db, ub, "series", s_id)
        queue.set_favorite(db, ub, "series", s_id, True)
        db.flush()
        series_merge.merge(db, db.get(Series, s_id), db.get(Series, t_id), by="test")
        db.flush()
        assert db.get(Series, s_id) is None
        # A: one row for the target, at the source's better place; the queue numbered again
        assert [(r.kind, r.target_id, r.position) for r in queue.items(db, ua)] == [
            ("series", t_id, 0), ("comic", o_id, 1)]
        assert [(f.kind, f.target_id) for f in queue.favorites(db, ua)] == [("series", t_id)]
        # B: the source's rows now name the target, in place
        assert [(r.kind, r.target_id) for r in queue.items(db, ub)] == [("comic", o_id), ("series", t_id)]
        assert [(f.kind, f.target_id) for f in queue.favorites(db, ub)] == [("series", t_id)]
