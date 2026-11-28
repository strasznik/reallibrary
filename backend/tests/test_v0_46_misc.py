"""0.46 (lane B), smaller items: (o) internal settings and the Home cache, (s) the Dump search's compact
match."""

from app import settings_store
from app.db import session_scope
from app.services import home_cache


# --- o) "_"-prefixed settings never drop the Home page ----------------------------------------------------------------

def test_internal_settings_do_not_invalidate_home():
    before = home_cache._version
    with session_scope() as db:
        settings_store.set_setting(db, "_cv_requests", [[1.0, "issue"]])  # written on every ComicVine request
    with session_scope() as db:
        settings_store.set_setting(db, "_cv_requests", [[1.0, "issue"], [2.0, "volume"]])
    assert home_cache._version == before
    with session_scope() as db:
        settings_store.set_setting(db, "o46_visible", 1)  # any other setting still counts (Home reads some)
    assert home_cache._version > before
    with session_scope() as db:
        db.delete(db.get(settings_store.Setting, "o46_visible"))


def test_comicvine_request_log_leaves_the_home_page_cached(monkeypatch):
    from app.services import comicvine

    before = home_cache._version
    comicvine._by_resource.setdefault("issue", []).append(__import__("time").time())
    try:
        comicvine._save_requests()
        with session_scope() as db:
            assert settings_store.get_setting(db, comicvine.REQUESTS_SETTING)
    finally:
        comicvine._by_resource.get("issue", []).clear()
    assert home_cache._version == before
