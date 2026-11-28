"""0.70: "After a Dump accept: run follow-up jobs" (setting ``dump_accept_follow_up``, default on = as before).
Off: an accept only files the comic; the follow-up chain (proposals of the other Dump files, duplicates, tag
suggestions, AI fill, previews, ...) and the watcher's scan of the moved files are not queued per accept; the
follow-up waits for the night (HELD_FOLLOW_UP_HOUR) or the owner's "Run them now"."""

from datetime import datetime as real_datetime

from app import jobs, settings_store, watcher
from app.db import session_scope
from app.models import Comic
from tests.test_fast_accept import H, _admin_client, _Ctx, _dump_item, _status  # noqa: F401
from tests.test_fast_accept import _clean_queues  # noqa: F401 (autouse fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _set(value) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, "dump_accept_follow_up", value)
        settings_store.set_setting(db, jobs.HELD_FOLLOW_UP, False)


def _accept(item_id: int) -> None:
    with session_scope() as db:
        jobs._mark_queued(db, [item_id])
    jobs.HANDLERS["dump_apply"](_Ctx(), {"item_ids": [item_id]})
    assert _status(item_id) == "applied"


def test_on_is_the_default_and_requests_the_follow_up(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        assert settings_store._defaults()["dump_accept_follow_up"] is True
        assert jobs.follow_up_on(db) or settings_store.get_setting(db, "dump_accept_follow_up") is False
    _set(True)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    item_id, comic_id, _ = _dump_item(libs, "Followon 001")
    _accept(item_id)
    assert jobs._follow_up_due is not None  # the quiet period runs: the chain comes 15 s after the last accept
    with session_scope() as db:
        assert not settings_store.get_setting(db, jobs.HELD_FOLLOW_UP)


def test_off_holds_the_follow_up_until_night_or_by_hand(libs, monkeypatch):  # noqa: F811
    followed = []
    monkeypatch.setattr(jobs, "_follow_up", lambda db, changed=True, accepted=None: followed.append(accepted))
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)
    expected = []
    monkeypatch.setattr(watcher, "expect", lambda paths, ttl=watcher.EXPECT_TTL: expected.extend(paths))
    _set(False)
    try:
        ids = []
        for n in (1, 2):
            item_id, comic_id, path = _dump_item(libs, f"Followoff 00{n}")
            _accept(item_id)
            ids.append(comic_id)
            with session_scope() as db:
                moved_to = db.get(Comic, comic_id).path
            assert str(path) in expected and moved_to in expected  # the watcher leaves both places alone
        assert jobs._follow_up_due is None and followed == []  # nothing queued per accept
        with session_scope() as db:
            assert settings_store.get_setting(db, jobs.HELD_FOLLOW_UP) == sorted(ids)
            assert jobs.held_follow_up_info(db) == {"comics": 2, "hour": jobs.HELD_FOLLOW_UP_HOUR}

        class Day(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 8, 14, 0)

        class Night(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(2026, 11, 9, jobs.HELD_FOLLOW_UP_HOUR, 5)

        monkeypatch.setattr(jobs, "datetime", Day)
        jobs._held_follow_up_at_night()
        assert followed == []
        monkeypatch.setattr(jobs, "datetime", Night)
        jobs._held_follow_up_at_night()
        assert followed == [sorted(ids)]
        with session_scope() as db:
            assert not settings_store.get_setting(db, jobs.HELD_FOLLOW_UP)
            assert jobs.held_follow_up_info(db) is None
        jobs._held_follow_up_at_night()
        assert followed == [sorted(ids)]  # once

        # by hand: POST /admin/follow-up/run; the settings answer tells what waits
        from app.main import app

        item_id, comic_id, _ = _dump_item(libs, "Followoff 003")
        _accept(item_id)
        client = _admin_client(app)
        assert client.get("/api/admin/settings", headers=H).json()["held_follow_up"]["comics"] == 1
        assert client.post("/api/admin/follow-up/run", headers=H).json() == {"queued": True}
        assert followed[-1] == [comic_id]
        assert client.post("/api/admin/follow-up/run", headers=H).json() == {"queued": False}
        assert client.get("/api/admin/settings", headers=H).json()["held_follow_up"] is None

        # switching it back on queues what waited
        item_id, comic_id, _ = _dump_item(libs, "Followoff 004")
        _accept(item_id)
        res = client.put("/api/admin/settings", headers=H, json={"dump_accept_follow_up": True})
        assert res.status_code == 200 and res.json()["dump_accept_follow_up"] is True
        assert followed[-1] == [comic_id]
        bad = client.put("/api/admin/settings", headers=H, json={"dump_accept_follow_up": "no"})
        assert bad.status_code == 400
    finally:
        _set(True)


def test_the_watcher_drops_the_changes_an_accept_made():
    watcher.expect(["/lib/Comics/Pub/Series/X 001.cbz", "/lib/Dump/in/X 001.cbz"], ttl=60)
    batch = ["/lib/Comics/Pub/Series/X 001.cbz", "/lib/Comics/Pub/Series", "/lib/Comics/Pub",
             "/lib/Dump/in", "/lib/Comics/Pub/Series/Other 002.cbz", "/lib/Comics/Elsewhere"]
    assert watcher.drop_expected(batch) == ["/lib/Comics/Pub/Series/Other 002.cbz", "/lib/Comics/Elsewhere"]
    import time

    assert watcher.drop_expected(batch, now=time.monotonic() + 120) == batch  # expired


def test_a_held_follow_up_write_never_blocks_the_lanes_held_jobs(monkeypatch):
    """The held follow-up keeps its lock across settings reads, writes and a commit; the held jobs of a pause
    (``is_held`` / ``release_held``, asked by every lane each second, and ``stop_job`` inside an open write) use
    another lock, so a slow follow-up write never stalls a lane (two module-level locks of one name made them
    one)."""
    import threading
    from types import SimpleNamespace

    inside, done = threading.Event(), threading.Event()

    def slow_get(db, key):
        if key == jobs.HELD_FOLLOW_UP:
            inside.set()
            done.wait(5)  # a busy database: the follow-up lock stays taken meanwhile
            return False
        return "2000-01-01T00:00:00"  # HELD_FOLLOW_UP_SINCE: already set, nothing more is read

    monkeypatch.setattr(settings_store, "get_setting", slow_get)
    monkeypatch.setattr(settings_store, "set_setting", lambda db, key, value: None)
    writer = threading.Thread(target=jobs.hold_follow_up, args=(SimpleNamespace(commit=lambda: None), [1]))
    writer.start()
    try:
        assert inside.wait(5)
        answered = []
        reader = threading.Thread(target=lambda: answered.append(jobs.is_held(-1)))
        reader.start()
        reader.join(1)
        assert answered == [False], "is_held waited for the held follow-up's write"
    finally:
        done.set()
        writer.join(5)
    assert jobs._held_lock is not jobs._held_follow_up_lock
