import io

import pytest
from sqlalchemy import select

from app import manage
from app.db import session_scope
from app.models import AuthSession, User, utcnow
from app.security import hash_password, verify_password


def test_set_password_from_stdin_signs_out(monkeypatch, capsys):
    from datetime import timedelta

    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == "cli-user"))
        if user is None:
            user = User(username="cli-user", password_hash=hash_password("oldpassword"))
            db.add(user)
            db.flush()
        db.add(AuthSession(token_hash="cli-token", user_id=user.id, expires_at=utcnow() + timedelta(days=1)))
    monkeypatch.setattr("sys.stdin", io.StringIO("brand-new-pass\n"))
    manage.main(["set-password", "cli-user", "--stdin"])
    assert "Password changed" in capsys.readouterr().out
    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == "cli-user"))
        assert verify_password(user.password_hash, "brand-new-pass")
        assert db.get(AuthSession, "cli-token") is None
    manage.main(["make-admin", "cli-user"])
    with session_scope() as db:
        assert db.scalar(select(User).where(User.username == "cli-user")).is_admin


def test_short_password_and_unknown_user_change_nothing(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    with pytest.raises(SystemExit):
        manage.main(["set-password", "cli-user", "--stdin"])
    monkeypatch.setattr("sys.stdin", io.StringIO("long-enough-pass\n"))
    with pytest.raises(SystemExit, match="No user"):
        manage.main(["set-password", "nobody-here", "--stdin"])


def test_a_password_the_sign_in_form_would_not_take_is_refused(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("x" * 257 + "\n"))
    with pytest.raises(SystemExit, match="at most 256"):
        manage.main(["set-password", "cli-user", "--stdin"])
