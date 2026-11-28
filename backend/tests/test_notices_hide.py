"""Admins can hide the notices above every page (reader cache disk, thumbnails disk, updates, AI sign-in), per
account, until the notice says something new (services/notices.py)."""

import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import config, settings_store
from app.db import session_scope
from app.models import NoticeDismissal, User
from app.security import hash_password
from app.services import chatgpt, notices, proposals, upgrades

H = {"X-Requested-With": "RealLibrary"}


def _user(username: str, password: str = "notice-pass-1", admin: bool = True) -> int:
    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username, password_hash=hash_password(password), is_admin=admin)
            db.add(user)
            db.flush()
        return user.id


def _task(key: str, count: int, newest: int = 0, dismissed: bool = False) -> dict:
    return {"key": key, "count": count, "newest": newest, "dismissed": dismissed, "proposals": 0}


@pytest.fixture
def world(monkeypatch):
    """What the notices say, set by the test: proposals waiting (and the newest id), update tasks, the AI state."""
    state = {"proposals": {}, "newest": 0, "tasks": [], "ai": None}
    monkeypatch.setattr(proposals, "counts", lambda db: dict(state["proposals"]))
    monkeypatch.setattr(upgrades, "report", lambda db, counts=None, **kw: [dict(t) for t in state["tasks"]])
    monkeypatch.setattr(notices, "_newest_proposal", lambda db: state["newest"])
    from app.api import auth

    monkeypatch.setattr(auth, "_ai_state", lambda db: state["ai"])
    with session_scope() as db:
        db.execute(delete(NoticeDismissal))
    yield state
    with session_scope() as db:
        db.execute(delete(NoticeDismissal))


def _state(world) -> dict:
    return {"proposals_n": sum(world["proposals"].values()), "tasks": world["tasks"], "ai_problem": world["ai"]}


def _hidden(uid: int, world) -> list[str]:
    with session_scope() as db:
        return notices.hidden(db, uid, **_state(world))


def _hide(uid: int, notice: str, world) -> bool:
    with session_scope() as db:
        return notices.hide(db, uid, notice, **_state(world))


# --- the signature rules ---------------------------------------------------------------------------------------------

def test_updates_signature_counts_what_the_notice_counts():
    tasks = [_task("creators", 4, 90), _task("isbn", 7, 50, dismissed=True), _task("books_ai", 0)]
    assert notices.updates_signature(3, 12, tasks) == {"proposals": 3, "newest": 12, "tasks": {"creators": [4, 90]}}
    assert notices.updates_signature(0, 12, tasks)["newest"] == 0  # nothing waits: no proposal id to remember
    assert notices.updates_signature(0, 0, [_task("isbn", 7, 50, dismissed=True)]) is None  # the notice is not shown


def test_something_new_for_the_updates_notice():
    hid = {"proposals": 5, "newest": 40, "tasks": {"creators": [4, 90]}}
    new = notices.something_new
    assert not new(notices.UPDATES, hid, dict(hid))
    assert not new(notices.UPDATES, hid, {"proposals": 2, "newest": 40, "tasks": {"creators": [1, 90]}})  # less
    assert not new(notices.UPDATES, hid, {"proposals": 0, "newest": 0, "tasks": {}})
    assert new(notices.UPDATES, hid, {"proposals": 6, "newest": 40, "tasks": {"creators": [4, 90]}})  # more values
    assert new(notices.UPDATES, hid, {"proposals": 5, "newest": 41, "tasks": {"creators": [4, 90]}})  # a newer one
    assert new(notices.UPDATES, hid, {"proposals": 5, "newest": 40, "tasks": {"creators": [5, 90]}})  # more comics
    assert new(notices.UPDATES, hid, {"proposals": 5, "newest": 40, "tasks": {"creators": [4, 91]}})  # a newer comic
    assert new(notices.UPDATES, hid, {"proposals": 0, "newest": 0, "tasks": {"isbn": [1, 3]}})  # another task


def test_something_new_for_the_ai_and_disk_notices():
    new = notices.something_new
    error = notices.ai_signature({"message": "expired", "at": 200.0, "since": 100.0})
    assert error == {"kind": "error", "since": 100.0}
    assert not new(notices.AI_PROBLEM, error, notices.ai_signature({"message": "again", "at": 900.0, "since": 100.0}))
    assert new(notices.AI_PROBLEM, error, notices.ai_signature({"message": "expired", "at": 950.0, "since": 950.0}))
    assert new(notices.AI_PROBLEM, error, notices.ai_signature({}))  # now simply not signed in: another notice text
    assert notices.ai_signature({"message": "old install", "at": 7.0}) == {"kind": "error", "since": 7.0}
    assert notices.ai_signature(None) is None
    disk = notices.disk_signature("/mnt/fast/cache", 100.0)
    assert not new(notices.THUMBS, disk, notices.disk_signature("/mnt/fast/cache", 100.0))
    assert new(notices.THUMBS, disk, notices.disk_signature("/mnt/fast/cache", 500.0))  # went away again
    assert new(notices.THUMBS, disk, notices.disk_signature("/mnt/other", 100.0))


# --- hidden per account, until something new -------------------------------------------------------------------------

def test_review_count_same_hidden_grows_shown_shrinks_hidden_cleared_and_back_shown(world):
    uid = _user("notice-admin-a")
    world["proposals"], world["newest"] = {"creators": 5}, 40
    assert _hidden(uid, world) == []
    assert _hide(uid, notices.UPDATES, world) is True
    assert _hidden(uid, world) == [notices.UPDATES]  # the same thing: hidden

    world["proposals"] = {"creators": 4, "description": 2}  # 6 > 5, though no id is newer
    assert _hidden(uid, world) == []
    assert _hide(uid, notices.UPDATES, world)
    world["proposals"] = {"creators": 2}  # reviewed some: stays hidden, and the smaller number is remembered
    assert _hidden(uid, world) == [notices.UPDATES]
    world["proposals"] = {"creators": 3}  # 3 <= 6, but more than the 2 it had shrunk to
    assert _hidden(uid, world) == []

    assert _hide(uid, notices.UPDATES, world)
    world["proposals"], world["newest"] = {"creators": 3}, 41  # one reviewed, a new one found: the same count
    assert _hidden(uid, world) == []

    assert _hide(uid, notices.UPDATES, world)
    world["proposals"], world["newest"] = {}, 0  # all reviewed: the dismissal is forgotten
    assert _hidden(uid, world) == []
    with session_scope() as db:
        assert db.get(NoticeDismissal, (uid, notices.UPDATES)) is None
    world["proposals"], world["newest"] = {"creators": 1}, 41  # fewer than ever hidden, yet it is back: shown
    assert _hidden(uid, world) == []


def test_missing_data_notice_returns_with_new_work_only(world):
    uid = _user("notice-admin-a")
    world["tasks"] = [_task("creators", 10, 300), _task("isbn", 4, 200, dismissed=True)]
    assert _hide(uid, notices.UPDATES, world)
    world["tasks"] = [_task("creators", 6, 300), _task("isbn", 9, 400, dismissed=True)]  # a dismissed task is no news
    assert _hidden(uid, world) == [notices.UPDATES]
    world["tasks"] = [_task("creators", 7, 300)]  # grew after it shrank
    assert _hidden(uid, world) == []
    assert _hide(uid, notices.UPDATES, world)
    world["tasks"] = [_task("creators", 7, 300), _task("books_ai", 2, 20)]  # another task has work
    assert _hidden(uid, world) == []
    assert _hide(uid, notices.UPDATES, world)
    world["tasks"] = [_task("creators", 0), _task("books_ai", 0)]  # filled in: forgotten
    assert _hidden(uid, world) == []
    world["tasks"] = [_task("creators", 1, 300)]
    assert _hidden(uid, world) == []


def test_hiding_is_per_account_and_a_cleared_notice_is_forgotten_for_everyone(world):
    a, b = _user("notice-admin-a"), _user("notice-admin-b")
    world["proposals"], world["newest"] = {"creators": 5}, 40
    assert _hide(a, notices.UPDATES, world)
    assert _hidden(a, world) == [notices.UPDATES] and _hidden(b, world) == []
    assert _hide(b, notices.UPDATES, world)
    world["proposals"], world["newest"] = {}, 0
    assert _hidden(a, world) == []  # a's page saw the notice gone: b's dismissal goes too
    with session_scope() as db:
        assert list(db.scalars(select(NoticeDismissal))) == []


def test_a_notice_that_is_not_shown_cannot_be_hidden(world):
    uid = _user("notice-admin-a")
    assert _hide(uid, notices.UPDATES, world) is False and _hide(uid, notices.AI_PROBLEM, world) is False
    with session_scope() as db:
        assert list(db.scalars(select(NoticeDismissal))) == []


def test_ai_notice_stays_hidden_through_repeated_failures_and_returns_after_it_worked(world):
    uid = _user("notice-admin-a")
    world["ai"] = {"message": "The session expired", "at": 1000.0, "since": 1000.0}
    assert _hide(uid, notices.AI_PROBLEM, world)
    world["ai"] = {"message": "ChatGPT rejected the session", "at": 5000.0, "since": 1000.0}  # the same outage
    assert _hidden(uid, world) == [notices.AI_PROBLEM]
    world["ai"] = None  # signed in again
    assert _hidden(uid, world) == []
    world["ai"] = {"message": "The session expired", "at": 9000.0, "since": 9000.0}
    assert _hidden(uid, world) == []


def test_ai_notice_returns_also_when_nobody_looked_while_it_worked(world):
    uid = _user("notice-admin-a")
    world["ai"] = {"message": "The session expired", "at": 1000.0, "since": 1000.0}
    assert _hide(uid, notices.AI_PROBLEM, world)
    world["ai"] = {"message": "The session expired", "at": 9000.0, "since": 9000.0}  # worked and failed in between
    assert _hidden(uid, world) == []


def test_the_chatgpt_error_keeps_when_the_problem_began(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(chatgpt.time, "time", lambda: now[0])
    try:
        with session_scope() as db:
            settings_store.set_setting(db, "_chatgpt_error", None)
            chatgpt._record_error(db, "ChatGPT rejected the session — sign in again")
            now[0] = 2000.0
            chatgpt._record_error(db, "ChatGPT rejected the session — sign in again")
            error = settings_store.get_setting(db, "_chatgpt_error")
            assert error["at"] == 2000.0 and error["since"] == 1000.0
            settings_store.set_setting(db, "_chatgpt_error", None)  # a refresh worked
            now[0] = 3000.0
            chatgpt._record_error(db, "ChatGPT rejected the session — sign in again")
            assert settings_store.get_setting(db, "_chatgpt_error")["since"] == 3000.0
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "_chatgpt_error", None)


def test_disk_notices_know_the_outage_they_were_hidden_in(world, tmp_path, monkeypatch):
    uid = _user("notice-admin-a")
    cfg = config.get_config()
    disk = tmp_path / "fast"
    clock = [50_000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])

    def recheck():
        config._reader_check.update(at=0.0)  # the 30 s memo of the disk check
        config._thumbs_check.update(at=0.0)

    config.set_reader_override(disk)
    config.set_thumbs_override(disk)
    try:
        assert cfg.reader_fallback and cfg.thumbs_fallback  # the folder is not there
        assert cfg.reader_fallback_since == 50_000.0 and cfg.thumbs_fallback_since == 50_000.0
        assert _hide(uid, notices.READER_CACHE, world) and _hide(uid, notices.THUMBS, world)
        clock[0] += 600
        recheck()
        assert cfg.reader_fallback_since == 50_000.0  # still the same outage
        assert _hidden(uid, world) == [notices.READER_CACHE, notices.THUMBS]

        disk.mkdir()  # the reader cache disk is back (its marker too), the thumbnails folder still lacks its marker
        (disk / config.READER_MARKER).write_text("")
        recheck()
        assert not cfg.reader_fallback and cfg.reader_fallback_since is None
        assert _hidden(uid, world) == [notices.THUMBS]
        (disk / config.READER_MARKER).unlink()  # ... and gone again
        clock[0] += 600
        recheck()
        assert cfg.reader_fallback_since == 51_200.0
        assert _hidden(uid, world) == [notices.THUMBS]  # the reader cache notice shows again

        # a second outage nobody looked between: the thumbnails disk returned and left while no page was open
        (disk / config.THUMBS_MARKER).write_text("")
        recheck()
        assert cfg.thumbs_root == disk
        (disk / config.THUMBS_MARKER).unlink()
        recheck()
        assert cfg.thumbs_fallback_since == 51_200.0
        assert _hidden(uid, world) == []
    finally:
        config.set_reader_override(None)
        config.set_thumbs_override(None)


# --- the route -------------------------------------------------------------------------------------------------------

def _signed_in(client: TestClient, username: str) -> None:
    res = client.post("/api/auth/login", json={"username": username, "password": "notice-pass-1"}, headers=H)
    assert res.status_code == 200, res.text


def test_hide_route_needs_the_app_header_an_admin_and_a_known_notice(world):
    from app.main import app

    _user("notice-admin-a")
    _user("notice-reader", admin=False)
    world["proposals"], world["newest"] = {"creators": 5}, 40
    with TestClient(app) as client:
        assert client.post("/api/admin/notices/hide", json={"id": "updates"}, headers=H).status_code == 401
        _signed_in(client, "notice-reader")
        assert client.post("/api/admin/notices/hide", json={"id": "updates"}, headers=H).status_code == 403
        assert client.get("/api/auth/status").json()["notices_hidden"] == []
        client.cookies.clear()
        _signed_in(client, "notice-admin-a")
        assert client.post("/api/admin/notices/hide", json={"id": "updates"}).status_code == 403  # no CSRF header
        assert client.get("/api/auth/status").json()["notices_hidden"] == []
        assert client.post("/api/admin/notices/hide", json={"id": "nothing"}, headers=H).status_code == 404
        assert client.post("/api/admin/notices/hide", json={}, headers=H).status_code == 400  # the id is required
        res = client.post("/api/admin/notices/hide", json={"id": "ai_problem"}, headers=H)  # not shown: nothing kept
        assert res.status_code == 200 and res.json() == {"hidden": []}


def test_hide_route_hides_for_this_account_on_every_device_and_not_for_another_admin(world):
    from app.main import app

    _user("notice-admin-a")
    _user("notice-admin-b")
    world["proposals"], world["newest"] = {"creators": 5}, 40
    with TestClient(app) as phone, TestClient(app) as computer, TestClient(app) as other:
        _signed_in(phone, "notice-admin-a")
        _signed_in(computer, "notice-admin-a")
        _signed_in(other, "notice-admin-b")
        res = phone.post("/api/admin/notices/hide", json={"id": "updates"}, headers=H)
        assert res.status_code == 200 and res.json() == {"hidden": ["updates"]}
        status = computer.get("/api/auth/status").json()
        assert status["notices_hidden"] == ["updates"]
        assert status["proposals_pending"] == 5 and status["upgrades_pending"] == 1  # the badge keeps counting
        assert other.get("/api/auth/status").json()["notices_hidden"] == []

        world["proposals"] = {"creators": 3}
        assert computer.get("/api/auth/status").json()["notices_hidden"] == ["updates"]
        world["proposals"], world["newest"] = {"creators": 4}, 44
        assert phone.get("/api/auth/status").json()["notices_hidden"] == []


def test_status_tells_nobody_else_about_hidden_notices(world):
    from types import SimpleNamespace

    from app.api.auth import auth_status

    uid = _user("notice-admin-a")
    world["proposals"], world["newest"] = {"creators": 5}, 40
    assert _hide(uid, notices.UPDATES, world)
    with session_scope() as db:
        assert auth_status(db, None)["notices_hidden"] == []
        assert auth_status(db, SimpleNamespace(id=uid, username="x", is_admin=False))["notices_hidden"] == []
        assert auth_status(db, SimpleNamespace(id=uid, username="x", is_admin=True))["notices_hidden"] == ["updates"]
