"""``/auth/status`` says which optional services are set up (``features``: ai, comicvine, subtitles), for every
signed-in user: the frontend hides the actions that need a missing one for users and shows them switched off to
admins (``frontend/src/capabilities.ts``). An install with the services set up loses nothing."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.main import app
from app.models import User
from app.security import hash_password
from app.services import video_subtitles

H = {"X-Requested-With": "RealLibrary"}
PASSWORD = "features-pass-1"


def _user(username: str, admin: bool) -> None:
    with session_scope() as db:
        if db.scalar(select(User).where(User.username == username)) is None:
            db.add(User(username=username, password_hash=hash_password(PASSWORD), is_admin=admin))


@pytest.fixture
def services():
    """The AI providers, the ComicVine key and the Whisper settings as they were, restored afterwards."""
    keys = ("ai_providers", "comicvine_api_key", video_subtitles.SETTING)
    with session_scope() as db:
        before = {k: settings_store.get_setting(db, k) for k in keys}
    yield
    with session_scope() as db:
        for k, v in before.items():
            settings_store.set_setting(db, k, v)


def _set(ai: bool, comicvine: bool, whisper: bool) -> None:
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", [{"id": "p1", "kind": "openai", "label": "Zz", "api_key": "k" * 20,
                                                        "model": "m", "enabled": True}] if ai else [])
        settings_store.set_setting(db, "comicvine_api_key", "c" * 40 if comicvine else "")
        settings_store.set_setting(db, video_subtitles.SETTING, {"url": "http://127.0.0.1:9"} if whisper else {})


def _features(username: str) -> dict:
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": username, "password": PASSWORD}, headers=H).status_code == 200
        return client.get("/api/auth/status").json()["features"]


def test_nothing_set_up(services, monkeypatch):
    monkeypatch.setattr(video_subtitles, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    _user("zz-feat-admin", True)
    _user("zz-feat-reader", False)
    _set(False, False, False)
    assert _features("zz-feat-admin") == {"ai": False, "comicvine": False, "subtitles": False}
    assert _features("zz-feat-reader") == {"ai": False, "comicvine": False, "subtitles": False}


def test_everything_set_up_shows_everything(services, monkeypatch):
    monkeypatch.setattr(video_subtitles, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    _user("zz-feat-admin", True)
    _user("zz-feat-reader", False)
    _set(True, True, True)
    assert _features("zz-feat-admin") == {"ai": True, "comicvine": True, "subtitles": True}
    assert _features("zz-feat-reader") == {"ai": True, "comicvine": True, "subtitles": True}


def test_a_switched_off_provider_and_a_missing_ffmpeg_count_as_not_set_up(services, monkeypatch):
    _user("zz-feat-admin", True)
    _set(True, True, True)
    with session_scope() as db:
        providers = settings_store.get_setting(db, "ai_providers")
        settings_store.set_setting(db, "ai_providers", [{**p, "enabled": False} for p in providers])
    monkeypatch.setattr(video_subtitles, "ffmpeg_path", lambda: None)
    assert _features("zz-feat-admin") == {"ai": False, "comicvine": True, "subtitles": False}


def test_signed_out_status_says_nothing():
    with TestClient(app) as client:
        assert client.get("/api/auth/status").json()["features"] == {}
