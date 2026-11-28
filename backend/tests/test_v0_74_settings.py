"""0.74: the simpler Admin settings. ``GET /admin/settings`` sends every setting's default (the
"changed: n" badges of Advanced), and the settings nobody reads any more are deleted at start after their values were
carried over: the old halves of the 0.46 renames (``migrations._retire_renamed_settings``) and the legacy AI keys
(``settings_store.drop_dead_settings``). Nothing talks to ComicVine or an AI."""

import json
import re
from pathlib import Path

import pytest
from sqlalchemy import text

from app import migrations, settings_store
from app.api import admin
from app.db import get_engine, session_scope

APP = Path(__file__).resolve().parents[1] / "app"
RETIRED_OLD = ("auto_ai_comicvine", "metadata_source", "auto_metadata", "auto_ai")
LEGACY = ("ai_provider", "ai_api_key", "ai_model", "ai_base_url", "auto_ai_provider", "ai_send_cover")


def _rows(db, *keys) -> dict:
    found = dict(db.execute(text("SELECT key, value FROM settings WHERE key IN (%s)" % ",".join(f"'{k}'" for k in keys))).all())
    return {k: json.loads(v) for k, v in found.items()}


@pytest.fixture
def clean():
    used: list[str] = []

    def wipe(*keys):
        used.extend(keys)
        with session_scope() as db:
            db.execute(text("DELETE FROM settings WHERE key IN (%s)" % ",".join(f"'{k}'" for k in keys)))
    yield wipe
    if used:
        wipe(*used)


def _store(**values):
    with session_scope() as db:
        for key, value in values.items():
            db.execute(text("INSERT OR REPLACE INTO settings (key, value) VALUES (:k, :v)"), {"k": key, "v": json.dumps(value)})


# --- defaults in GET /admin/settings ---------------------------------------------------------------------------------

def test_the_settings_carry_every_default_but_secrets(monkeypatch):
    monkeypatch.setattr(settings_store, "_defaults", lambda real=settings_store._defaults: real() | {"comicvine_api_key": "env-secret-key-0074"})
    with session_scope() as db:
        out = admin.get_settings(db, None)
    defaults = out["defaults"]
    assert "comicvine_api_key" not in defaults and "env-secret-key-0074" not in repr(out)
    # the Google Books key is a secret too
    assert set(defaults) == set(settings_store.PUBLIC_KEYS) - set(settings_store.SECRET_DEFAULTS)
    assert "google_books_api_key" not in defaults
    assert defaults["cover_scale"] == 125 and defaults["trash_retention_days"] == 0 and defaults["metadata_order"] == "ai_first"
    # the same form as the value the page compares it with (whole percent of every job)
    assert defaults["web_search_job_shares"].keys() == out["web_search_job_shares"].keys()
    assert not any(k.startswith(("_", "last_")) for k in defaults)
    assert not set(LEGACY) & set(defaults)


def test_a_setting_left_alone_equals_its_default(clean):
    clean("cover_scale", "allow_spoilers", "web_search_job_shares")
    with session_scope() as db:
        out = admin.get_settings(db, None)
        assert out["cover_scale"] == out["defaults"]["cover_scale"]
        assert out["web_search_job_shares"] == out["defaults"]["web_search_job_shares"]
        out = admin.put_settings({"cover_scale": 150, "allow_spoilers": True}, db, None)
    changed = {k for k, v in out["defaults"].items() if out.get(k) != v}
    assert {"cover_scale", "allow_spoilers"} <= changed
    assert "trash_retention_days" not in changed or out["trash_retention_days"] != 0


def test_defaults_are_not_settable(clean):
    clean("defaults")
    with session_scope() as db:
        admin.put_settings({"defaults": {"cover_scale": 1}}, db, None)
        assert _rows(db, "defaults") == {}


# --- the old keys of the 0.46 renames ---------------------------------------------------------------------------------

@pytest.mark.parametrize("old, value, new, expected", [
    ("auto_ai_comicvine", False, "comicvine_auto", False),
    ("auto_ai_comicvine", True, "comicvine_auto", True),
    ("metadata_source", {"book": "filename"}, "book_source", "filename"),
    ("auto_metadata", True, "cv_series_descriptions", True),
])
def test_an_old_key_alone_is_carried_over_then_deleted(clean, old, value, new, expected):
    clean(old, new, "_renamed_seen")
    _store(**{old: value})
    migrations.run(get_engine())
    with session_scope() as db:
        assert _rows(db, old, new) == {new: expected}
        assert settings_store.get_setting(db, new) == expected


def test_the_old_ai_switch_feeds_both_new_ones(clean):
    clean("auto_ai", "auto_ai_fill", "auto_ai_publishers")
    _store(auto_ai=False)
    migrations.run(get_engine())
    with session_scope() as db:
        assert _rows(db, "auto_ai", "auto_ai_fill", "auto_ai_publishers") == {"auto_ai_fill": False, "auto_ai_publishers": False}


@pytest.mark.parametrize("old, old_value, new, new_value", [
    ("auto_ai_comicvine", True, "comicvine_auto", True),
    ("auto_ai_comicvine", True, "comicvine_auto", False),
    ("auto_ai_comicvine", False, "comicvine_auto", True),
    ("metadata_source", {"book": "filename"}, "book_source", "filename_ai"),
    ("auto_metadata", True, "cv_series_descriptions", False),
    ("auto_ai", False, "auto_ai_fill", True),
])
def test_with_both_keys_the_new_one_stays(clean, old, old_value, new, new_value):
    """The new key is what 0.46-0.73 read: it keeps its value, whatever the old row said."""
    clean(old, new, "auto_ai_publishers", "_renamed_seen")
    _store(**{old: old_value, new: new_value, "_renamed_seen": {old: json.dumps(old_value)}})
    migrations.run(get_engine())
    migrations.run(get_engine())  # idempotent
    with session_scope() as db:
        assert _rows(db, old, new, "_renamed_seen") == {new: new_value}


def test_current_settings_keep_their_meaning(clean):
    """Both ComicVine keys true, the AI providers set up, nothing else of the renames."""
    clean("auto_ai_comicvine", "comicvine_auto", "auto_ai", "auto_ai_fill", "auto_ai_publishers", "metadata_source",
          "book_source", "auto_metadata", "cv_series_descriptions", "_renamed_seen")
    _store(auto_ai_comicvine=True, comicvine_auto=True, _renamed_seen={"auto_ai_comicvine": "true"})
    with session_scope() as db:
        before = {k: settings_store.get_setting(db, k) for k in ("comicvine_auto", "auto_ai_fill", "auto_ai_publishers",
                                                                 "book_source", "cv_series_descriptions")}
    migrations.run(get_engine())
    with session_scope() as db:
        after = {k: settings_store.get_setting(db, k) for k in before}
        assert after == before == {"comicvine_auto": True, "auto_ai_fill": True, "auto_ai_publishers": True,
                                   "book_source": "filename_ai", "cv_series_descriptions": False}
        assert _rows(db, *RETIRED_OLD, "_renamed_seen") == {}


# --- the legacy AI keys ------------------------------------------------------------------------------------------------

@pytest.fixture
def legacy(clean):
    clean("ai_providers", "_ai_providers_migrated", "_ai_priority_migrated", *LEGACY)
    yield
    with session_scope() as db:  # what the other tests expect: migrated, no provider
        settings_store.set_setting(db, "ai_providers", [])
        settings_store.set_setting(db, "_ai_providers_migrated", True)
        settings_store.set_setting(db, "_ai_priority_migrated", True)


def _start(db):
    """What main.bootstrap does with the settings at every start."""
    settings_store.migrate_ai_providers(db)
    settings_store.migrate_ai_priority(db)
    return settings_store.drop_dead_settings(db)


def test_a_legacy_provider_not_migrated_yet_is_carried_over_first(legacy):
    _store(ai_provider="local", ai_api_key="", ai_model="llava", ai_base_url="http://pc:1234/v1", ai_send_cover=False,
           auto_ai_provider="")
    with session_scope() as db:
        assert set(_start(db)) == set(LEGACY)
        db.commit()
        (entry,) = settings_store.ai_providers(db)
        assert (entry["kind"], entry["model"], entry["base_url"], entry["send_cover"]) == ("local", "llava", "http://pc:1234/v1", False)
        assert _rows(db, *LEGACY) == {}
        assert settings_store.provider_settings(db, None)["ai_send_cover"] is False
        assert _start(db) == []  # a no-op afterwards


def test_the_old_priority_is_applied_before_its_key_goes(legacy):
    two = [{"id": "a", "kind": "local", "label": "A", "send_cover": True}, {"id": "b", "kind": "local", "label": "B", "send_cover": True}]
    _store(ai_providers=two, _ai_providers_migrated=True, auto_ai_provider="b")
    with session_scope() as db:
        assert _start(db) == ["auto_ai_provider"]
        db.commit()
        assert [p["id"] for p in settings_store.ai_providers(db)] == ["b", "a"]


def test_providers_without_their_cover_switch_get_the_old_global_one(legacy):
    stored = [{"id": "o", "kind": "openai", "label": "O", "api_key": "k-0074", "model": "m"},
              {"id": "l", "kind": "local", "label": "L", "send_cover": True}]
    _store(ai_providers=stored, ai_send_cover=False, _ai_providers_migrated=True, _ai_priority_migrated=True)
    with session_scope() as db:
        assert _start(db) == ["ai_send_cover"]
        db.commit()
        assert [p.get("send_cover") for p in _rows(db, "ai_providers")["ai_providers"]] == [False, True]
        assert _rows(db, "ai_providers")["ai_providers"][0]["api_key"] == "k-0074"  # nothing else changes


def test_providers_are_left_as_they_are(legacy):
    """ai_providers populated (each with send_cover since 0.46), the legacy rows from old versions."""
    stored = [{"id": "studio", "kind": "local", "label": "LM Studio", "base_url": "http://x:1234/v1", "model": "m",
               "enabled": True, "send_cover": True}]
    _store(ai_providers=stored, ai_provider="off", ai_api_key="", ai_model="", ai_base_url="", auto_ai_provider="",
           ai_send_cover=True, _ai_providers_migrated=True, _ai_priority_migrated=True)
    with session_scope() as db:
        assert set(_start(db)) == set(LEGACY)
        db.commit()
        assert _rows(db, "ai_providers")["ai_providers"] == stored
        assert _rows(db, *LEGACY) == {}


def test_nothing_is_deleted_before_the_migrations_ran(legacy):
    _store(ai_provider="anthropic", ai_api_key="sk-0074-legacy")
    with session_scope() as db:
        assert settings_store.drop_dead_settings(db) == []
        assert _rows(db, "ai_provider")["ai_provider"] == "anthropic"


# --- proof that nothing reads the deleted keys any more ----------------------------------------------------------------

def test_no_code_reads_the_deleted_keys():
    """Only the steps that carry them over may name them: migrations.py (the renames, the cover per provider) and
    settings_store.py (the legacy migrations and drop_dead_settings). Everything else that says ``ai_provider`` &c.
    reads the per-provider dict ``settings_store._settings_of`` builds, never a stored setting (checked here: no
    ``get_setting``/``read``/``all_settings()[...]`` of them)."""
    allowed = {APP / "migrations.py", APP / "settings_store.py"}
    for path in APP.rglob("*.py"):
        src = path.read_text()
        for key in RETIRED_OLD + LEGACY:
            for m in re.finditer(rf"(get_setting|is_stored|settings_store\.read|set_setting)\([^)]*[\"']{key}[\"']", src):
                assert path in allowed, (path, m.group(0))
            if path not in allowed:
                assert not re.search(rf"[\"']{key}[\"']\s*:\s*\(", src), (path, key)  # no rename table left
    assert not hasattr(settings_store, "RENAMED")
    assert "ai_send_cover" not in settings_store._defaults() and "ai_provider" not in settings_store._defaults()
