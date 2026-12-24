"""Changing a password, one's own and another user's (administrators)."""

import pytest
from fastapi.testclient import TestClient

from app.db import session_scope
from app.models import User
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
