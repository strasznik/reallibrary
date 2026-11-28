"""0.35: "Ask before deleting a tag" is an admin setting stored on the server (every device), off by default; the
status sends it to admins only, and only true/false is accepted."""

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.admin import get_settings, put_settings
from app.api.auth import auth_status
from app.db import session_scope
from app.models import Setting, User
from app.settings_store import get_setting
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def test_off_by_default_and_admin_only(libs):  # noqa: F811
    with session_scope() as db:
        row = db.get(Setting, "confirm_tag_delete")
        if row is not None:
            db.delete(row)
            db.flush()
        admin = User(username="tagconfirm-admin", password_hash="x", is_admin=True)
        reader = User(username="tagconfirm-reader", password_hash="x", is_admin=False)
        db.add_all([admin, reader])
        db.commit()
        assert get_setting(db, "confirm_tag_delete") is False
        assert get_settings(db=db, user=admin)["confirm_tag_delete"] is False
        assert auth_status(db=db, user=admin)["confirm_tag_delete"] is False

        put_settings({"confirm_tag_delete": True}, db, admin)
        assert get_setting(db, "confirm_tag_delete") is True
        assert auth_status(db=db, user=admin)["confirm_tag_delete"] is True
        assert auth_status(db=db, user=reader)["confirm_tag_delete"] is False  # only admins delete tags
        assert auth_status(db=db, user=None)["confirm_tag_delete"] is False

        with pytest.raises(HTTPException):
            put_settings({"confirm_tag_delete": "yes"}, db, admin)
        put_settings({"confirm_tag_delete": False}, db, admin)
        assert get_setting(db, "confirm_tag_delete") is False
        for u in (admin, reader):
            db.delete(u)
        db.commit()
