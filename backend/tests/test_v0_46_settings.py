"""0.46: the Admin settings. ``GET /admin/settings`` sends the read-only facts the live summary needs (the
jobs' shares of the daily web searches, a ComicVine pause or a rejected key: memory only, never a key), every job
type has a short name in Diagnostics -> Disk access (with a Polish entry), and ``docs/settings.md`` lists every
setting the app has (``settings_store._defaults()`` and the ``RC_*`` config). Nothing talks to ComicVine or an AI."""

import re
from pathlib import Path

from app import jobs, settings_store
from app.api import admin
from app.config import Config
from app.db import session_scope
from app.services import comicvine
from app.services.web_search import JOB_SHARES

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend" / "src"
KEY = "settings-audit-key-00042"


def _pl_keys() -> set[str]:
    src = (FRONTEND / "locales" / "pl.ts").read_text()
    return {a or b for a, b in re.findall(r'^\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z_]\w*))\s*:', src, re.M)}


def _ts_map(path: Path, name: str) -> dict[str, str]:
    src = path.read_text()
    body = src[src.index(f"const {name}"):]
    body = body[:body.index("\n};")]
    return dict(re.findall(r'^\s+([a-z_]+): "((?:[^"\\]|\\.)*)",$', body, re.M))


def test_settings_carry_the_summary_facts(monkeypatch):
    with session_scope() as db:
        old = settings_store.get_setting(db, "comicvine_api_key")
        settings_store.set_setting(db, "comicvine_api_key", KEY)
        db.commit()
        try:
            monkeypatch.setattr(comicvine, "paused_until", lambda: None)
            monkeypatch.setattr(comicvine, "key_rejected", lambda key: False)
            out = admin.get_settings(db, None)
            assert out["web_search_shares"] == JOB_SHARES
            assert out["comicvine_state"] == {"paused_until": None, "reason": "", "key_rejected": False}
            assert KEY not in repr(out)  # the key itself never leaves the server (only its last characters)

            monkeypatch.setattr(comicvine, "paused_until", lambda: 1_900_000_000.0)
            monkeypatch.setattr(comicvine, "pause_reason", lambda: "blocked")
            assert admin.get_settings(db, None)["comicvine_state"]["paused_until"] == 1_900_000_000.0
            assert admin.get_settings(db, None)["comicvine_state"]["reason"] == "blocked"

            monkeypatch.setattr(comicvine, "key_rejected", lambda key: key == KEY)
            assert admin.get_settings(db, None)["comicvine_state"]["key_rejected"] is True
        finally:
            settings_store.set_setting(db, "comicvine_api_key", old)
            db.commit()


def test_summary_facts_are_not_settable():
    """They are computed, not stored: a PUT carrying them changes nothing."""
    with session_scope() as db:
        admin.put_settings({"web_search_shares": {"ai_fill": 1.0}, "comicvine_state": {"key_rejected": True}}, db, None)
        assert settings_store.get_setting(db, "web_search_shares") is None
        assert settings_store.get_setting(db, "comicvine_state") is None


def test_no_comicvine_key_is_never_rejected(monkeypatch):
    monkeypatch.setattr(comicvine, "key_rejected", lambda key: True)
    with session_scope() as db:
        old = settings_store.get_setting(db, "comicvine_api_key")
        settings_store.set_setting(db, "comicvine_api_key", "")
        try:
            assert admin.get_settings(db, None)["comicvine_state"]["key_rejected"] is False
        finally:
            settings_store.set_setting(db, "comicvine_api_key", old)
            db.commit()


def test_every_job_type_has_a_disk_access_name_with_polish():
    labels = _ts_map(FRONTEND / "pages" / "admin" / "Diagnostics.tsx", "IO_SOURCE_LABELS")  # 0.90: moved out of AdminPage
    assert set(jobs.JOB_LABELS) <= set(labels), set(jobs.JOB_LABELS) - set(labels)
    assert {"web", "opds"} <= set(labels)
    assert set(labels) <= set(jobs.JOB_LABELS) | {"web", "opds"}, set(labels) - set(jobs.JOB_LABELS)
    pl = _pl_keys()
    # OPDS is the same word in Polish; every other name needs an entry (the table calls t() on it)
    missing = {v for k, v in labels.items() if k != "opds" and v not in pl}
    assert not missing, missing


def test_every_web_search_share_has_a_name_with_polish():
    pl = _pl_keys()
    for path, name in ((FRONTEND / "settingsSummary.ts", "SHARE_LABELS"), (FRONTEND / "pages" / "admin" / "AiProviders.tsx", "SHARE_NAMES")):
        names = _ts_map(path, name)
        assert set(JOB_SHARES) <= set(names), (name, set(JOB_SHARES) - set(names))
        assert all(v in pl for v in names.values()), name


def test_the_settings_reference_lists_every_setting():
    doc = (ROOT / "docs" / "settings.md").read_text()
    listed = set(re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", doc))
    stored = set(settings_store._defaults())
    assert stored <= listed, sorted(stored - listed)
    env = {f"RC_{name.upper()}" for name in Config.model_fields}
    assert env <= listed, sorted(env - listed)
    for internal in ("_cv_pause", "_cv_requests", "_tag_aliases", "_fill_after_ban_due", "_https_enabled"):
        assert internal in listed, internal
