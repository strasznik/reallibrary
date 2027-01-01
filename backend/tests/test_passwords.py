"""Changing a password, one's own and another user's (administrators)."""

import pytest
from fastapi.testclient import TestClient

from app import settings_store
from app.db import session_scope
from app.models import ApiKey, User
from app.security import hash_password
from app.services import client_ip
from tests.test_regressions_0_04 import H, _signed_in, _user

FIRST = "first-password-1"


@pytest.fixture(autouse=True)
def person():
    client_ip.login_throttle.clear()
    uid = _user("pw-person", FIRST)
    _user("pw-boss", "boss-password-1", admin=True)
    with session_scope() as db:
        db.get(User, uid).password_hash = hash_password(FIRST)
    yield uid
    client_ip.login_throttle.clear()
    with session_scope() as db:
        settings_store.set_setting(db, "mcp_enabled", False)


def test_a_password_is_at_most_as_long_as_the_sign_in_form_takes(person):
    from app.main import app

    longest = "w" * 256
    with TestClient(app) as client, TestClient(app) as boss:
        _signed_in(client, "pw-person", FIRST)
        _signed_in(boss, "pw-boss", "boss-password-1")

        def change(new, old):
            return client.post("/api/auth/password", json={"current_password": old, "new_password": new}, headers=H)

        def reset(new):
            return boss.patch(f"/api/admin/users/{person}", json={"password": new}, headers=H)

        for res in (change(longest + "w", FIRST), reset(longest + "w")):
            assert res.status_code == 400 and res.json()["detail"] == "Password must be at most 256 characters long."
        assert change(longest, FIRST).status_code == 200
        _signed_in(client, "pw-person", longest)
        assert reset(FIRST).status_code == 200
        _signed_in(client, "pw-person", FIRST)


def test_the_current_password_cannot_be_guessed_from_an_open_session(person, monkeypatch):
    """A browser left signed in is no place to try passwords; the user's own devices and the sign-in do not wait."""
    from app.main import app

    clock = [1000.0]
    monkeypatch.setattr(client_ip.time, "monotonic", lambda: clock[0])
    free = client_ip.LoginThrottle.FREE

    def change(client, old, new=FIRST):
        return client.post("/api/auth/password", json={"current_password": old, "new_password": new}, headers=H)

    with TestClient(app) as left_open, TestClient(app) as own:  # the same address, as at home behind one router
        _signed_in(left_open, "pw-person", FIRST)
        _signed_in(own, "pw-person", FIRST)
        codes = [change(left_open, f"guess-{i}-word").status_code for i in range(free + 15)]
        assert codes == [400] * free + [429] * 15
        res = change(left_open, FIRST)
        assert res.status_code == 429 and "too many times" in res.json()["detail"] and int(res.headers["retry-after"]) > 0
        assert change(own, FIRST).status_code == 200  # which also ends the other session
        _signed_in(left_open, "pw-person", FIRST)
        # one's own mistakes: after the wait the right one is taken, and the count starts anew
        assert [change(own, "mistyped-word").status_code for _ in range(free + 1)] == [400] * free + [429]
        clock[0] += client_ip.LoginThrottle.BASE + 1
        assert change(own, FIRST).status_code == 200
        assert change(own, "mistyped-word").status_code == 400


def _keys(client) -> tuple[int, int]:
    return len(client.get("/api/keys").json()), len(client.get("/api/mcp-keys").json()["keys"])


@pytest.mark.parametrize("reset", [True, False], ids=["administrator", "own"])
def test_a_new_password_removes_the_keys_only_when_asked(person, reset):
    from app.main import app

    with TestClient(app) as client, TestClient(app) as boss:
        _signed_in(boss, "pw-boss", "boss-password-1")

        def sign_in(password):
            _signed_in(client, "pw-person", password)

        def new_password(old, new, **more):
            if reset:
                res = boss.patch(f"/api/admin/users/{person}", json={"password": new} | more, headers=H)
            else:
                res = client.post("/api/auth/password", json={"current_password": old, "new_password": new} | more,
                                  headers=H)
            assert res.status_code == 200, res.text
            sign_in(new)

        def counted():
            row = next(u for u in boss.get("/api/admin/users").json() if u["id"] == person)
            return row["device_keys"], row["ai_keys"]

        sign_in(FIRST)
        with session_scope() as db:
            db.query(ApiKey).filter(ApiKey.user_id == person).delete()
            settings_store.set_setting(db, "mcp_enabled", True)
        key = client.post("/api/keys", json={"name": "tablet"}, headers=H).json()["key"]
        assert client.post("/api/keys", json={"name": "reader", "lan_only": True, "password": "4711"}, headers=H
                           ).status_code == 200
        assert client.post("/api/mcp-keys", json={"name": "assistant"}, headers=H).status_code == 200
        boss.post("/api/keys", json={"name": "of the boss"}, headers=H)
        bosses = _keys(boss)
        assert _keys(client) == counted() == (2, 1)

        def catalog():
            with TestClient(app) as tablet:
                return tablet.get("/opds/", auth=("pw-person", key)).status_code

        new_password(FIRST, "second-password-1")
        assert counted() == (2, 1) and catalog() == 200
        new_password("second-password-1", "third-password-1", remove_keys=True)
        assert _keys(client) == counted() == (0, 0) and catalog() == 401
        assert _keys(boss) == bosses  # nobody else's
        # without a new password nothing is removed
        client.post("/api/keys", json={"name": "tablet"}, headers=H)
        assert boss.patch(f"/api/admin/users/{person}", json={"remove_keys": True}, headers=H).status_code == 200
        assert counted() == (1, 0)
