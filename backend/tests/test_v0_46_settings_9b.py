"""0.46: settings changes. Renamed settings kept the old key until
0.73; 0.74 reads only the new key (``migrations._retire_renamed_settings`` carries a stored old value over and deletes
the old row, more in test_v0_74_settings.py). Nothing talks to ComicVine or an AI."""

import json

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text

from app import migrations, settings_store
from app.api import admin
from app.db import get_engine, session_scope
from app.models import User
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _rows(db, *keys) -> dict:
    found = dict(db.execute(text("SELECT key, value FROM settings WHERE key IN (%s)" % ",".join(f"'{k}'" for k in keys))).all())
    return {k: json.loads(v) for k, v in found.items()}


@pytest.fixture
def clean_keys():
    """Removes the given keys (old and new) before and after the test."""
    used: list[str] = []

    def clean(*keys):
        used.extend(keys)
        with session_scope() as db:
            db.execute(text("DELETE FROM settings WHERE key IN (%s)" % ",".join(f"'{k}'" for k in keys)))
    yield clean
    if used:
        clean(*used)


def _admin(db):
    return db.scalar(select(User))


# --- auto_ai_comicvine -> comicvine_auto ---------------------------------------------------------------------

def test_the_old_comicvine_key_is_carried_over_and_gone(clean_keys):
    from app.services import comicvine

    clean_keys("comicvine_auto", "auto_ai_comicvine")
    with session_scope() as db:
        assert settings_store.get_setting(db, "comicvine_auto") is True  # the default
        db.execute(text("INSERT INTO settings (key, value) VALUES ('auto_ai_comicvine', 'false')"))
    migrations.run(get_engine())
    with session_scope() as db:
        assert _rows(db, "comicvine_auto", "auto_ai_comicvine") == {"comicvine_auto": False}
        assert settings_store.all_settings(db)["comicvine_auto"] is False
        assert comicvine.automatic_allowed(db) is False
        assert comicvine.automatic(settings_store.all_settings(db)) is False


def test_saving_comicvine_auto_writes_only_the_new_key(clean_keys):
    clean_keys("comicvine_auto", "auto_ai_comicvine")
    with session_scope() as db:
        out = admin.put_settings({"comicvine_auto": False}, db, _admin(db))
        assert out["comicvine_auto"] is False and "auto_ai_comicvine" not in out
        assert _rows(db, "comicvine_auto", "auto_ai_comicvine") == {"comicvine_auto": False}
        admin.put_settings({"comicvine_auto": True}, db, _admin(db))
        assert _rows(db, "comicvine_auto", "auto_ai_comicvine") == {"comicvine_auto": True}
        # the old key is no setting of the API: a stale browser's PUT changes nothing
        admin.put_settings({"auto_ai_comicvine": False}, db, _admin(db))
        assert _rows(db, "comicvine_auto", "auto_ai_comicvine") == {"comicvine_auto": True}


def test_the_migration_keeps_stored_values(clean_keys):
    """auto_ai_comicvine and comicvine_auto both stored true. The new key stays, the old row
    goes; an old value never overrides a stored new one."""
    clean_keys("comicvine_auto", "auto_ai_comicvine")
    with session_scope() as db:
        db.execute(text("INSERT INTO settings (key, value) VALUES ('auto_ai_comicvine', 'true')"))
        db.execute(text("INSERT INTO settings (key, value) VALUES ('comicvine_auto', 'true')"))
    migrations.run(get_engine())
    migrations.run(get_engine())  # idempotent
    with session_scope() as db:
        assert _rows(db, "comicvine_auto", "auto_ai_comicvine") == {"comicvine_auto": True}
        db.execute(text("INSERT INTO settings (key, value) VALUES ('auto_ai_comicvine', 'false')"))
    migrations.run(get_engine())
    with session_scope() as db:
        assert _rows(db, "comicvine_auto", "auto_ai_comicvine") == {"comicvine_auto": True}


def test_nothing_stored_stays_nothing_stored(clean_keys):
    clean_keys("comicvine_auto", "auto_ai_comicvine")
    migrations.run(get_engine())
    with session_scope() as db:
        assert _rows(db, "comicvine_auto", "auto_ai_comicvine") == {}
        assert settings_store.get_setting(db, "comicvine_auto") is True


# --- metadata_source {"book": ...} -> book_source -----------------------------------------------------------

def test_book_source_comes_from_the_old_map_and_saving_writes_only_it(clean_keys, libs):  # noqa: F811
    from app.services.library import book_source

    clean_keys("book_source", "metadata_source")
    with session_scope() as db:
        assert book_source(db) == "filename_ai"  # the default
        db.execute(text("""INSERT INTO settings (key, value) VALUES ('metadata_source', '{"book": "filename"}')"""))
    migrations.run(get_engine())
    with session_scope() as db:
        assert settings_store.get_setting(db, "book_source") == "filename" and book_source(db) == "filename"
        assert _rows(db, "book_source", "metadata_source") == {"book_source": "filename"}
        out = admin.put_settings({"book_source": "filename_ai"}, db, _admin(db))
        assert out["book_source"] == "filename_ai" and "metadata_source" not in out
        assert _rows(db, "book_source", "metadata_source") == {"book_source": "filename_ai"}
        with pytest.raises(HTTPException):
            admin.put_settings({"book_source": "ai"}, db, _admin(db))


def test_book_source_ignores_a_broken_old_value(clean_keys):
    clean_keys("book_source", "metadata_source")
    with session_scope() as db:
        db.execute(text("""INSERT INTO settings (key, value) VALUES ('metadata_source', '{"book": "magic"}')"""))
        assert settings_store.get_setting(db, "book_source") == "filename_ai"
    migrations.run(get_engine())
    with session_scope() as db:
        assert _rows(db, "book_source", "metadata_source") == {}


def test_the_migration_copies_the_books_choice_after_the_0_29_map_is_trimmed(clean_keys):
    clean_keys("book_source", "metadata_source", "metadata_order")
    with session_scope() as db:
        db.execute(text("INSERT INTO settings (key, value) VALUES ('metadata_source', :v)"),
                   {"v": json.dumps(dict(migrations.OLD_METADATA_SOURCE) | {"book": "filename"})})
    migrations.run(get_engine())
    with session_scope() as db:
        assert _rows(db, "book_source", "metadata_source") == {"book_source": "filename"}


# --- auto_metadata -> cv_series_descriptions; "ComicVine first" matches new comics ---------------------------

@pytest.fixture
def cv_state(clean_keys, monkeypatch):
    """A ComicVine key, ComicVine on automatically; restores the touched settings afterwards."""
    from app import jobs

    keys = ("comicvine_api_key", "comicvine_auto", "auto_ai_comicvine", "metadata_order", "cv_series_descriptions",
            "auto_metadata", "cv_overwrite", "auto_ai_fill", "auto_ai", "auto_ai_publishers")
    clean_keys(*keys)
    queued: list = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append((job_type, params)) or 1)
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "settings-9b-key-0001")
    return queued


def _pending_comic(libs, name: str) -> int:  # noqa: F811
    from tests.test_trash_and_dump import import_file, make_cbz

    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Nine B" / name))
        c.series_name, c.number, c.format, c.meta_status = "Nine B", "1", "issue", "pending"
        db.commit()
        return c.id


def _settle(cid: int) -> None:
    from app.models import Comic

    with session_scope() as db:
        db.get(Comic, cid).meta_status = "skipped"  # out of the other tests' way


def test_cv_series_descriptions_comes_from_auto_metadata_and_saving_writes_only_it(cv_state):
    from app.services import comicvine

    with session_scope() as db:
        assert settings_store.get_setting(db, "cv_series_descriptions") is False  # the default
        db.execute(text("INSERT INTO settings (key, value) VALUES ('auto_metadata', 'true')"))
    migrations.run(get_engine())
    with session_scope() as db:
        values = settings_store.all_settings(db)
        assert values["cv_series_descriptions"] is True and comicvine.series_descriptions_on(values)
        assert _rows(db, "cv_series_descriptions", "auto_metadata") == {"cv_series_descriptions": True}
        admin.put_settings({"cv_series_descriptions": False}, db, _admin(db))
        assert _rows(db, "cv_series_descriptions", "auto_metadata") == {"cv_series_descriptions": False}
        # the global switch or the key off: no series texts either
        admin.put_settings({"cv_series_descriptions": True, "comicvine_auto": False}, db, _admin(db))
        assert not comicvine.series_descriptions_on(settings_store.all_settings(db))


def test_the_series_switch_queues_only_the_series_texts(cv_state, libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services import ai_fill

    monkeypatch.setattr(jobs, "_series_missing_text", lambda db: True)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [])
    cid = _pending_comic(libs, "Nine B 001 series.cbz")
    try:
        with session_scope() as db:  # AI first (the default), no AI: ComicVine does not match new comics
            jobs._follow_up(db, changed=False)
        assert ("metadata", None) not in cv_state and ("metadata", {"series_only": True}) not in cv_state
        with session_scope() as db:
            settings_store.set_setting(db, "cv_series_descriptions", True)
            db.commit()
            jobs._follow_up(db, changed=False)
        assert ("metadata", {"series_only": True}) in cv_state and ("metadata", None) not in cv_state
    finally:
        _settle(cid)


@pytest.mark.parametrize("ai_on", [False, True])
def test_comicvine_first_matches_new_comics(cv_state, libs, monkeypatch, ai_on):  # noqa: F811
    """"ComicVine first" with ComicVine on: without an AI the metadata job matches them; with an AI the AI fill asks
    ComicVine first itself (its candidates, the AI picking). "AI first": neither matches on ComicVine first."""
    from app import jobs
    from app.services import ai_fill, comicvine

    monkeypatch.setattr(jobs, "_series_missing_text", lambda db: False)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local"}] if ai_on else [])
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    cid = _pending_comic(libs, f"Nine B 001 first {ai_on}.cbz")
    try:
        with session_scope() as db:
            settings_store.set_setting(db, "metadata_order", "comicvine_first")
            db.commit()
            values = settings_store.all_settings(db)
            assert comicvine.cv_first_on(values) and comicvine.cv_match_on(values, ai_on) is (not ai_on)
            jobs._follow_up(db, changed=False)
        assert (("metadata", None) in cv_state) is (not ai_on)
        assert (("ai_fill", None) in cv_state) is ai_on
        with session_scope() as db:  # the AI fill leaves "pending" to the metadata job only without an AI
            first = ai_fill.ai_first_formats(db)
            ids = set(db.scalars(ai_fill.candidates_query(comicvine.cv_match_on(settings_store.all_settings(db), ai_on),
                                                          first).with_only_columns(ai_fill.Comic.id)))
            assert (cid in ids) is ai_on
        cv_state.clear()
        with session_scope() as db:  # ComicVine not used automatically: nothing asks it, the AI fills alone
            settings_store.set_setting(db, "comicvine_auto", False)
            db.commit()
            assert not comicvine.cv_first_on(settings_store.all_settings(db))
            jobs._follow_up(db, changed=False)
        assert ("metadata", None) not in cv_state
    finally:
        _settle(cid)


def test_the_metadata_job_matches_only_with_comicvine_first_or_the_owners_run(cv_state, libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services import ai_fill, comicvine

    asked: list = []
    monkeypatch.setattr(comicvine, "auto_match", lambda cv, **kw: asked.append(kw["series"]))
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [])
    filled: list = []
    monkeypatch.setattr(jobs, "_fill_series_descriptions", lambda db, cv: filled.append(1) or 0)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *a): raise AssertionError(a)

    cid = _pending_comic(libs, "Nine B 001 job.cbz")
    try:
        assert jobs.HANDLERS["metadata"](Ctx(), {}).startswith("Nothing to do") and asked == [] and filled == []
        assert jobs.HANDLERS["metadata"](Ctx(), {"series_only": True}).startswith("Nothing to do")
        with session_scope() as db:
            settings_store.set_setting(db, "metadata_order", "comicvine_first")
        jobs.HANDLERS["metadata"](Ctx(), {})
        assert "Nine B" in asked and filled == []  # series texts: their own switch
        asked.clear()
        _pending_again(cid)
        jobs.HANDLERS["metadata"](Ctx(), {"series_only": True})
        assert asked == []
        with session_scope() as db:
            settings_store.set_setting(db, "metadata_order", "ai_first")
        _pending_again(cid)
        jobs.HANDLERS["metadata"](Ctx(), {"include_errors": True})  # the admin's "Fetch metadata"
        assert "Nine B" in asked and filled == [1]
    finally:
        _settle(cid)


def _pending_again(cid: int) -> None:
    from app.models import Comic

    with session_scope() as db:
        db.get(Comic, cid).meta_status = "pending"


@pytest.mark.parametrize("overwrite", [False, True])
def test_comicvine_first_in_the_ai_fill_applies_cv_overwrite(cv_state, libs, monkeypatch, overwrite):  # noqa: F811
    from app import jobs
    from app.services import ai_comicvine, ai_fill, comicvine
    from tests.test_ai_comicvine import FakeCv

    seen: list = []
    monkeypatch.setattr(comicvine, "ComicVine", FakeCv)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr(ai_comicvine, "match", lambda *a, **kw: seen.append(kw.get("overwrite")) or False)
    monkeypatch.setattr("app.services.ai.suggest", lambda s, c, plan=None: {
        "title": None, "year": None, "month": None, "publisher": None, "summary": "AI.", "writer": [], "artist": [],
        "confidence": 0.8})
    real_query = ai_fill.candidates_query
    cid = _pending_comic(libs, f"Nine B 001 overwrite {overwrite}.cbz")
    monkeypatch.setattr(ai_fill, "candidates_query",
                        lambda auto, first=(): real_query(auto, first).where(ai_fill.Comic.id == cid))
    try:
        with session_scope() as db:
            settings_store.set_setting(db, "metadata_order", "comicvine_first")
            settings_store.set_setting(db, "cv_overwrite", overwrite)

        class Ctx:
            def update(self, **_kw): ...
            def fail_item(self, *a): raise AssertionError(a)

        jobs.HANDLERS["ai_fill"](Ctx(), {})
        assert seen == [overwrite]
    finally:
        _settle(cid)


def test_a_typical_install_changes_nothing(clean_keys):
    """A typical install: auto_ai_comicvine stored false, auto_metadata / metadata_order / cv_overwrite unset. After the
    migration ComicVine still matches nothing and fetches no series texts."""
    from app.services import ai_fill, comicvine

    clean_keys("comicvine_auto", "auto_ai_comicvine", "cv_series_descriptions", "auto_metadata", "metadata_order",
               "cv_overwrite", "comicvine_api_key")
    with session_scope() as db:
        db.execute(text("INSERT INTO settings (key, value) VALUES ('auto_ai_comicvine', 'false')"))
        settings_store.set_setting(db, "comicvine_api_key", "settings-9b-key-0002")
    migrations.run(get_engine())
    with session_scope() as db:
        values = settings_store.all_settings(db)
        assert values["metadata_order"] == "ai_first" and values["cv_series_descriptions"] is False
        assert not comicvine.cv_first_on(values) and not comicvine.series_descriptions_on(values)
        assert not comicvine.cv_match_on(values, ai_fill.ai_available(db))
        assert "cv_series_descriptions" not in _rows(db, "cv_series_descriptions")  # nothing stored, nothing copied


# --- a 10-minute ComicVine budget above the hourly one is refused ---------------------------------------------

def test_a_window_above_the_hourly_budget_is_refused(clean_keys):
    from app.services.comicvine import window_total

    clean_keys("comicvine_hourly_total", "comicvine_window_total")
    with session_scope() as db:
        admin.put_settings({"comicvine_hourly_total": 40}, db, _admin(db))
        with pytest.raises(HTTPException) as err:
            admin.put_settings({"comicvine_window_total": 45}, db, _admin(db))
        assert err.value.status_code == 400 and err.value.detail == admin.WINDOW_ABOVE_HOURLY
        assert settings_store.get_setting(db, "comicvine_window_total") == 25  # nothing saved
        admin.put_settings({"comicvine_window_total": 40}, db, _admin(db))  # equal is fine
        assert window_total() == 40
        # lowering the hourly budget below the stored 10-minute one is refused too
        with pytest.raises(HTTPException):
            admin.put_settings({"comicvine_hourly_total": 30}, db, _admin(db))
        assert settings_store.get_setting(db, "comicvine_hourly_total") == 40
        # both in one request: judged together, as they would be stored (clamped)
        admin.put_settings({"comicvine_hourly_total": 20, "comicvine_window_total": 10}, db, _admin(db))
        assert _rows(db, "comicvine_hourly_total", "comicvine_window_total") == {
            "comicvine_hourly_total": 20, "comicvine_window_total": 10}
        with pytest.raises(HTTPException):
            admin.put_settings({"comicvine_hourly_total": 5, "comicvine_window_total": 12}, db, _admin(db))  # 5 -> 10


def test_the_refusal_has_a_polish_text():
    from pathlib import Path

    pl = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "locales" / "pl.ts").read_text()
    assert f'"{admin.WINDOW_ABOVE_HOURLY}":' in pl


# --- "Allow new accounts" says when RC_ALLOW_REGISTRATION still decides ---------------------------------------

def test_registration_shows_when_the_environment_decides(clean_keys, monkeypatch):
    """allow_registration never saved, RC_ALLOW_REGISTRATION=false: the panel shows off,
    from the environment; once saved in the panel the environment no longer counts."""
    from app.api import auth
    from app.config import get_config

    clean_keys("allow_registration")
    monkeypatch.setattr(get_config(), "allow_registration", False)
    with session_scope() as db:
        out = admin.get_settings(db, None)
        assert out["allow_registration"] is False and out["allow_registration_from_env"] is True
        if db.scalar(select(User)) is not None:  # the first account is always allowed
            assert auth.auth_status(db, None)["registration_open"] is False
        out = admin.put_settings({"allow_registration": True}, db, _admin(db))
        assert out["allow_registration"] is True and out["allow_registration_from_env"] is False
        monkeypatch.setattr(get_config(), "allow_registration", False)
        assert admin.get_settings(db, None)["allow_registration"] is True  # saved: the environment is ignored


# --- auto_ai -> auto_ai_fill + auto_ai_publishers --------------------------------------------------------------

def test_both_ai_switches_come_from_auto_ai(clean_keys, monkeypatch):
    from app.services import ai_fill, dump_publishers

    clean_keys("auto_ai", "auto_ai_fill", "auto_ai_publishers")
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local"}])
    with session_scope() as db:
        assert ai_fill.ai_available(db) and dump_publishers.available(db)  # the defaults: both on
        db.execute(text("INSERT INTO settings (key, value) VALUES ('auto_ai', 'false')"))  # 0.45 stored it off
    migrations.run(get_engine())
    with session_scope() as db:
        values = settings_store.all_settings(db)
        assert values["auto_ai_fill"] is False and values["auto_ai_publishers"] is False
        assert not ai_fill.ai_available(db) and not dump_publishers.available(db)
        assert _rows(db, "auto_ai", "auto_ai_fill", "auto_ai_publishers") == {
            "auto_ai_fill": False, "auto_ai_publishers": False}


def test_the_two_ai_switches_are_independent(clean_keys, monkeypatch):
    from app.services import ai_fill, dump_publishers

    clean_keys("auto_ai", "auto_ai_fill", "auto_ai_publishers")
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local"}])
    with session_scope() as db:
        admin.put_settings({"auto_ai_publishers": False}, db, _admin(db))
        assert ai_fill.ai_available(db) and not dump_publishers.available(db)
        assert _rows(db, "auto_ai", "auto_ai_publishers") == {"auto_ai_publishers": False}
        admin.put_settings({"auto_ai_publishers": True, "auto_ai_fill": False}, db, _admin(db))
        assert not ai_fill.ai_available(db) and dump_publishers.available(db)
        assert _rows(db, "auto_ai", "auto_ai_fill") == {"auto_ai_fill": False}


def test_the_follow_up_and_the_dump_queue_read_their_own_switch(clean_keys, monkeypatch, libs):  # noqa: F811
    from app import jobs
    from app.services import ai_fill, dump_publishers

    clean_keys("auto_ai", "auto_ai_fill", "auto_ai_publishers")
    queued: list = []
    monkeypatch.setattr(jobs, "enqueue", lambda job_type, params=None, **kw: queued.append(job_type) or 1)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local"}])
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    monkeypatch.setattr(dump_publishers, "needs_work", lambda db: True)
    cid = _pending_comic(libs, "Nine B 001 ai split.cbz")
    try:
        with session_scope() as db:
            settings_store.set_setting(db, "auto_ai_fill", False)
            db.commit()
            jobs._follow_up(db, changed=False)
            assert jobs.queue_dump_publishers(db) == 1
        assert "ai_fill" not in queued and "dump_publishers" in queued
        queued.clear()
        with session_scope() as db:
            settings_store.set_setting(db, "auto_ai_fill", True)
            settings_store.set_setting(db, "auto_ai_publishers", False)
            db.commit()
            jobs._follow_up(db, changed=False)
            assert jobs.queue_dump_publishers(db) is None
        assert "ai_fill" in queued and "dump_publishers" not in queued
    finally:
        _settle(cid)


def test_saving_the_fill_keeps_the_publishers_switch(clean_keys):
    clean_keys("auto_ai", "auto_ai_fill", "auto_ai_publishers")
    with session_scope() as db:
        admin.put_settings({"auto_ai_fill": False}, db, _admin(db))
        assert settings_store.get_setting(db, "auto_ai_publishers") is True
        assert _rows(db, "auto_ai", "auto_ai_fill", "auto_ai_publishers") == {"auto_ai_fill": False}


# --- the jobs' shares of the daily web searches are a setting ------------------------------------------------

def test_the_shares_default_to_todays_and_are_validated(clean_keys):
    from app.services import web_search

    clean_keys("web_search_job_shares")
    with session_scope() as db:
        # 0.50: + the AI run checks (5% each, from ai_fill)
        assert web_search.job_shares(db) == web_search.JOB_SHARES == {
            "ai_fill": 0.55, "fill_after_ban": 0.1, "dump_publishers": 0.05, "coverage_recalc_ai": 0.05,
            "dump_run_check": 0.05, "series_run_check": 0.05, "series_describe": 0.05}  # 0.53: + series texts
        assert admin.get_settings(db, None)["web_search_job_shares"] == {
            "ai_fill": 55, "fill_after_ban": 10, "dump_publishers": 5, "coverage_recalc_ai": 5,
            "dump_run_check": 5, "series_run_check": 5, "series_describe": 5}
        for bad in ({"ai_fill": 80, "fill_after_ban": 20},  # 110%: nothing left for the rest
                    {"ai_fill": 56},  # 56 + the defaults 35 = 91 > 90
                    {"dump_publishers": 6},  # 91
                    {"ai_fill": -1}, {"ai_fill": 101}, {"ai_fill": 50.5}, {"ai_fill": "50"}, {"ai_fill": True},
                    {"dump_frame_ai": 10}, [70, 20], None):
            with pytest.raises(HTTPException) as err:
                admin.put_settings({"web_search_job_shares": bad}, db, _admin(db))
            assert err.value.detail == web_search.SHARES_MESSAGE, bad
        assert not _rows(db, "web_search_job_shares")  # nothing saved
        out = admin.put_settings({"web_search_job_shares": {"ai_fill": 50}}, db, _admin(db))  # 50 + 35: fine
        assert out["web_search_job_shares"] == {"ai_fill": 50, "fill_after_ban": 10, "dump_publishers": 5,
                                                "coverage_recalc_ai": 5, "dump_run_check": 5, "series_run_check": 5,
                                                "series_describe": 5}
        assert out["web_search_shares"] == {"ai_fill": 0.5, "fill_after_ban": 0.1, "dump_publishers": 0.05,
                                            "coverage_recalc_ai": 0.05, "dump_run_check": 0.05,
                                            "series_run_check": 0.05, "series_describe": 0.05}  # the summary follows
        admin.put_settings({"web_search_job_shares": {"ai_fill": 65, "fill_after_ban": 0}}, db, _admin(db))  # exactly 10%
        assert web_search.job_shares(db) == {"ai_fill": 0.65, "fill_after_ban": 0.0, "dump_publishers": 0.05,
                                             "coverage_recalc_ai": 0.05, "dump_run_check": 0.05,
                                             "series_run_check": 0.05, "series_describe": 0.05}
        db.execute(text("""UPDATE settings SET value = '{"ai_fill": 300}' WHERE key = 'web_search_job_shares'"""))
        assert web_search.job_shares(db) == web_search.JOB_SHARES  # a broken stored value: the defaults


def test_the_shares_polish_message():
    from pathlib import Path

    from app.services import web_search

    pl = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "locales" / "pl.ts").read_text()
    assert f'"{web_search.SHARES_MESSAGE}":' in pl


# --- "Send the cover image" per AI provider ------------------------------------------------------------------

@pytest.fixture
def two_providers(clean_keys):
    """A cloud provider with the cover off first, a local one with it on second (the priority order)."""
    clean_keys("ai_providers", "ai_send_cover")
    with session_scope() as db:
        settings_store.save_ai_providers(db, [
            {"id": "cloud-9b", "kind": "openai", "label": "Cloud", "api_key": "cloud-9b-key", "model": "m",
             "send_cover": False},
            {"id": "local-9b", "kind": "local", "label": "Local", "base_url": "http://local.invalid:1", "model": "m"}])
    yield


def _comic_for_ai(libs) -> int:  # noqa: F811
    from tests.test_trash_and_dump import import_file, make_cbz

    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Nine B Covers" / "Nine B Covers 001.cbz"))
        db.commit()
        return c.id


def _capture(monkeypatch, unavailable: set[str] = frozenset()) -> list:
    """Every AI request that would leave: (provider id, cover sent?). ``unavailable``: providers that do not answer."""
    from app.services import ai

    sent: list = []
    monkeypatch.setattr(ai, "_cover_jpeg", lambda comic: b"jpeg-bytes")

    def send(settings, prompt, cover, system=None, schema=None):
        sent.append((settings["_provider_id"], cover is not None))
        if settings["_provider_id"] in unavailable:
            raise ai.ProviderUnavailable("connection refused")
        return {"description": "D.", "notes": None, "confidence": 0.9}

    monkeypatch.setattr(ai, "_send", send)
    return sent


def test_each_provider_gets_the_cover_by_its_own_switch(two_providers, libs, monkeypatch):  # noqa: F811
    from app.models import Comic
    from app.services import ai

    sent = _capture(monkeypatch)
    cid = _comic_for_ai(libs)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        cloud = settings_store.provider_settings(db, "cloud-9b")
        local = settings_store.provider_settings(db, "local-9b")
        assert (cloud["ai_send_cover"], local["ai_send_cover"]) == (False, True)
        ai.suggest(cloud, comic)
        ai.suggest(local, comic)
        assert ai.comic_cover(cloud, comic) is None and ai.comic_cover(local, comic) == b"jpeg-bytes"
        # a cover the caller prepared anyway never reaches a provider that does not want it
        ai.describe(cloud, {}, "this comic", b"jpeg-bytes")
    assert sent == [("cloud-9b", False), ("local-9b", True), ("cloud-9b", False)]


def test_the_fallback_chain_respects_each_providers_switch(two_providers, libs, monkeypatch):  # noqa: F811
    from app.models import Comic
    from app.services import ai

    cid = _comic_for_ai(libs)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        chain = settings_store.provider_chain(db, None)
        assert [s["_provider_id"] for s in chain] == ["cloud-9b", "local-9b"]
        # the cloud (no cover) does not answer: the local one gets the cover
        sent = _capture(monkeypatch, unavailable={"cloud-9b"})
        ai.with_fallback(chain, lambda s: ai.suggest(s, comic))
        assert sent == [("cloud-9b", False), ("local-9b", True)]
        # the other way round, with a cover made for the first provider: the fallback without the cover gets none
        ai._down.clear()  # 0.90: the cloud's failure above is old news (a fallback that failed a moment ago is skipped)
        reverse = list(reversed(chain))
        sent = _capture(monkeypatch, unavailable={"local-9b"})
        cover = ai.comic_cover(reverse[0], comic)
        ai.with_fallback(reverse, lambda s: ai.describe(s, {}, "this comic", cover))
        assert sent == [("local-9b", True), ("cloud-9b", False)]
        # a background job's chain (ProviderChain: retry on the next provider)
        ai._down.clear()
        sent = _capture(monkeypatch, unavailable={"cloud-9b"})
        jobchain = ai.ProviderChain(chain)
        while True:
            try:
                ai.suggest(jobchain.settings, comic)
                break
            except ai.AIError as exc:
                assert jobchain.failed(exc) == "retry"
        assert sent == [("cloud-9b", False), ("local-9b", True)]


def test_the_cover_switch_is_kept_and_shown_per_provider(two_providers):
    with session_scope() as db:
        shown = {p["id"]: p["send_cover"] for p in settings_store.public_ai_providers(db)}
        assert shown == {"cloud-9b": False, "local-9b": True}  # a new provider: on
        # the panel saves a card without the field (an older page): the stored value stays
        settings_store.save_ai_providers(db, [{"id": "cloud-9b", "kind": "openai"}, {"id": "local-9b", "kind": "local",
                                                                                      "send_cover": False}])
        shown = {p["id"]: p["send_cover"] for p in settings_store.public_ai_providers(db)}
        assert shown == {"cloud-9b": False, "local-9b": False}
        with pytest.raises(ValueError):
            settings_store.save_ai_providers(db, [{"id": "x-9b", "kind": "local", "send_cover": "yes"}])
        out = admin.get_settings(db, None)
        assert "ai_send_cover" not in out  # the global switch is gone from the panel


def test_the_migration_gives_each_provider_the_global_value(clean_keys):
    clean_keys("ai_providers", "ai_send_cover")
    old = [{"id": "local-old", "kind": "local", "label": "L", "api_key": "", "model": "m", "base_url": "u",
            "enabled": True},
           {"id": "openai-old", "kind": "openai", "label": "O", "api_key": "secret-9b", "model": "m", "base_url": "",
            "enabled": True, "web_search": True}]
    with session_scope() as db:
        db.execute(text("INSERT INTO settings (key, value) VALUES ('ai_providers', :v)"), {"v": json.dumps(old)})
    migrations.run(get_engine())
    with session_scope() as db:  # nothing stored globally: on for each, everything else unchanged
        assert _rows(db, "ai_providers")["ai_providers"] == [p | {"send_cover": True} for p in old]
        db.execute(text("DELETE FROM settings WHERE key = 'ai_providers'"))
        db.execute(text("INSERT INTO settings (key, value) VALUES ('ai_providers', :v)"), {"v": json.dumps(old)})
        db.execute(text("INSERT INTO settings (key, value) VALUES ('ai_send_cover', 'false')"))
    migrations.run(get_engine())
    migrations.run(get_engine())  # idempotent
    with session_scope() as db:
        assert [p["send_cover"] for p in _rows(db, "ai_providers")["ai_providers"]] == [False, False]
        settings_store.set_setting(db, "_ai_providers_migrated", True)
        settings_store.set_setting(db, "_ai_priority_migrated", True)
        assert settings_store.drop_dead_settings(db) == ["ai_send_cover"]  # 0.74: the global row goes at start
        db.commit()
        assert _rows(db, "ai_send_cover") == {}
        assert [p["send_cover"] for p in _rows(db, "ai_providers")["ai_providers"]] == [False, False]
