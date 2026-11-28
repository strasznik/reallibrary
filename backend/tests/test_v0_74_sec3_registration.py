"""0.74, security hardening: with RC_ALLOW_REGISTRATION unset (the default), registration is closed once an account exists, unless the environment says true or the
admin saved "Allow new accounts" on; the first account (the admin) can always be made."""

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import settings_store
from app.config import Config, get_config
from app.db import session_scope
from app.models import Setting, User
from tests.test_regressions_0_04 import H, _user


def _register(name):
    from app.main import app

    with TestClient(app) as client:
        return client.post("/api/auth/register", json={"username": name, "password": "sec3-pass-123"}, headers=H)


def _forget_switch():
    with session_scope() as db:
        db.execute(delete(Setting).where(Setting.key == "allow_registration"))


def test_registration_is_off_by_default(monkeypatch):
    monkeypatch.delenv("RC_ALLOW_REGISTRATION", raising=False)
    assert Config().allow_registration is False
    monkeypatch.setenv("RC_ALLOW_REGISTRATION", "true")
    assert Config().allow_registration is True


def test_a_second_anonymous_account_is_refused_on_a_default_instance(monkeypatch):
    _forget_switch()
    monkeypatch.setattr(get_config(), "allow_registration", Config.model_fields["allow_registration"].default)
    _user("sec3-admin", "sec3-admin-pass-1", admin=True)
    res = _register("sec3-intruder")
    assert res.status_code == 403
    with session_scope() as db:
        assert db.scalar(select(User).where(User.username == "sec3-intruder")) is None
    from app.main import app

    with TestClient(app) as client:
        assert client.get("/api/auth/status").json()["registration_open"] is False


def test_registration_stays_open_where_it_was_chosen(monkeypatch):
    _user("sec3-admin", "sec3-admin-pass-1", admin=True)
    _forget_switch()
    monkeypatch.setattr(get_config(), "allow_registration", True)  # RC_ALLOW_REGISTRATION=true
    assert _register("sec3-by-env").status_code == 200
    monkeypatch.setattr(get_config(), "allow_registration", False)
    with session_scope() as db:
        settings_store.set_setting(db, "allow_registration", True)  # Admin -> Users -> "Allow new accounts"
    try:
        assert _register("sec3-by-switch").status_code == 200
    finally:
        _forget_switch()


def test_the_first_account_can_always_be_made(tmp_path):
    """A brand-new instance with the default setting: the first registration makes the admin, the second is refused."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    script = """
from fastapi.testclient import TestClient
from app.main import app
H = {"X-Requested-With": "RealLibrary"}
with TestClient(app) as c:
    assert c.get("/api/auth/status").json()["registration_open"] is True
    first = c.post("/api/auth/register", json={"username": "owner", "password": "owner-pass-1"}, headers=H)
    assert first.status_code == 200 and first.json()["is_admin"] is True, first.text
    c.cookies.clear()
    second = c.post("/api/auth/register", json={"username": "guest", "password": "guest-pass-1"}, headers=H)
    assert second.status_code == 403, second.text
print("OK")
"""
    env = {k: v for k, v in os.environ.items() if k != "RC_ALLOW_REGISTRATION"}
    env.update(RC_DATA_DIR=str(tmp_path / "data"), RC_LIBRARY_DIR=str(tmp_path / "library"), RC_WATCH_ENABLED="false")
    done = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and done.stdout.strip().endswith("OK"), done.stderr[-2000:]
