"""User names with letters outside a-z: a capital counts like a small one everywhere a name is compared (registering,
signing in, reading apps), and so does an accented letter typed as a letter and its mark."""

import hashlib
import unicodedata

import pytest
from fastapi.testclient import TestClient

from app import security, settings_store
from app.db import session_scope
from app.models import User
from app.services import client_ip
from tests.test_regressions_0_04 import H

LAN = ("192.168.1.61", 5000)
PASSWORD = "names-pass-123"


@pytest.fixture(autouse=True)
def _open():
    client_ip.throttle.clear()
    client_ip.login_throttle.clear()
    with session_scope() as db:
        settings_store.set_setting(db, "allow_registration", True)
        if not db.query(User).count():  # the first account would be the administrator
            db.add(User(username="names-first", password_hash=security.hash_password(PASSWORD), is_admin=True))
    yield
    client_ip.throttle.clear()
    client_ip.login_throttle.clear()
    with session_scope() as db:
        settings_store.set_setting(db, "allow_registration", False)
        # "names-first" too: other tests make their own first user when there is none
        db.query(User).filter(User.username.in_(SPELLINGS + ("łucja-names", "Łucja-names", "names-first"))).delete()


SPELLINGS = ("Żółw-names", "żółw-names", "ŻÓŁW-NAMES", unicodedata.normalize("NFD", "Żółw-names"))


def _post(client, path, username, password=PASSWORD):
    return client.post(path, json={"username": username, "password": password}, headers=H)


def test_one_account_whatever_the_case_of_its_letters():
    from app.main import app

    with TestClient(app, client=LAN) as client:
        made = _post(client, "/api/auth/register", "Żółw-names")
        assert made.status_code == 200 and made.json()["username"] == "Żółw-names"
        for name in SPELLINGS:
            assert _post(client, "/api/auth/register", name).status_code == 409, ascii(name)
            res = _post(client, "/api/auth/login", f" {name} ")
            assert res.status_code == 200 and res.json()["id"] == made.json()["id"], ascii(name)


def test_a_name_of_spaces_is_no_name():
    from app.main import app

    with TestClient(app, client=LAN) as client:
        for name in ("   ", " a "):
            res = _post(client, "/api/auth/register", name)
            assert res.status_code == 400 and res.json()["detail"] == "The user name must be at least 2 characters long."
    with session_scope() as db:
        assert db.query(User).filter(User.username.in_(("", "a"))).count() == 0


def test_reading_apps_take_the_name_in_any_case():
    from app.main import app

    with TestClient(app, client=LAN) as client:
        assert _post(client, "/api/auth/register", "Żółw-names").status_code == 200
        key = client.post("/api/keys", json={"name": "tablet"}, headers=H).json()["key"]
        client.post("/api/keys", json={"name": "reader", "lan_only": True, "password": "4711"}, headers=H)
    with TestClient(app, client=LAN) as client:
        for name in SPELLINGS:
            for password in (key, "4711"):
                assert client.get("/opds/", auth=(name.encode(), password.encode())).status_code == 200, ascii(name)
                md5 = hashlib.md5(password.encode()).hexdigest()
                assert client.get("/kosync/users/auth", headers=[(b"x-auth-user", name.encode()),
                                                                 (b"x-auth-key", md5.encode())]
                                  ).status_code == 200, ascii(name)


def test_two_older_accounts_that_differ_in_such_a_letter_keep_working():
    from app.main import app

    with session_scope() as db:
        for name in ("łucja-names", "Łucja-names"):
            db.add(User(username=name, password_hash=security.hash_password(name + "-pass")))
    with session_scope() as db:
        assert [u.username for u in security.accounts(db, "Łucja-names")] == ["Łucja-names", "łucja-names"]
        assert security.accounts(db, "names-of-nobody") == security.accounts(db, "") == []
    with TestClient(app, client=LAN) as client:
        for name in ("łucja-names", "Łucja-names"):
            assert _post(client, "/api/auth/login", name, name + "-pass").json()["username"] == name
    assert security.name_key(" Łucja ") == "łucja"


def test_open_registration_is_no_place_for_a_script(monkeypatch):
    """One address makes a few accounts, then waits longer and longer; a try that finds a name taken counts too. Nobody
    waits at the sign-in because of it, and another address registers."""
    from app.main import app

    clock = [1000.0]
    monkeypatch.setattr(client_ip.time, "monotonic", lambda: clock[0])
    free = client_ip.LoginThrottle.FREE
    made = [f"names-many-{i}" for i in range(free + 2)]
    try:
        with TestClient(app, client=LAN) as client:
            codes = [_post(client, "/api/auth/register", name).status_code for name in (made[0], *made[:free + 1])]
            assert codes == [200, 409] + [200] * (free - 2) + [429] * 2
            assert _post(client, "/api/auth/login", made[0]).status_code == 200
            clock[0] += client_ip.LoginThrottle.BASE + 1
            assert _post(client, "/api/auth/register", made[free]).status_code == 200  # the next try, then a longer wait
            res = _post(client, "/api/auth/register", made[free + 1])
            assert res.status_code == 429 and int(res.headers["retry-after"]) > client_ip.LoginThrottle.BASE
        with TestClient(app, client=("192.168.1.62", 5000)) as other:
            assert _post(other, "/api/auth/register", made[free + 1]).status_code == 200
    finally:
        with session_scope() as db:
            db.query(User).filter(User.username.in_(made)).delete()
