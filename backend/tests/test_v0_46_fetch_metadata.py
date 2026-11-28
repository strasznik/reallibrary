"""0.46: the admin's "Fetch metadata" (Admin -> Jobs, ``include_errors``) matched 0 comics under "AI first": its query
left out every format the AI fills first, which with "AI first" and an AI switched on is every format. It is the
admin's manual ComicVine match of the comics it lists now, whatever ``metadata_order`` says; still refused while
"Use ComicVine automatically" is off (bulk ComicVine jobs count as automatic). The automatic run
(no ``include_errors``) keeps leaving the AI's comics to the AI. No real ComicVine call: ``auto_match`` is replaced."""

from app import settings_store
from app.db import session_scope
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_46_settings_9b import _pending_comic, _settle, clean_keys, cv_state  # noqa: F401 (fixtures)


def test_fetch_metadata_matches_under_ai_first(cv_state, libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services import ai_fill, comicvine

    asked: list = []
    monkeypatch.setattr(comicvine, "auto_match", lambda cv, **kw: asked.append(kw["series"]))
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr(jobs, "_fill_series_descriptions", lambda db, cv: 0)
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda *a, **kw: None)

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *a): raise AssertionError(a)

    cid = _pending_comic(libs, "Nine B 001 fetch.cbz")
    try:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_auto", True)
            settings_store.set_setting(db, "auto_ai_fill", True)
            settings_store.set_setting(db, "metadata_order", "ai_first")
            assert ai_fill.ai_first_formats(db)  # every format: the AI fills new comics first
        jobs.HANDLERS["metadata"](Ctx(), {})  # automatic: the AI's comics stay the AI's
        assert asked == []
        out = jobs.HANDLERS["metadata"](Ctx(), {"include_errors": True})  # the admin's "Fetch metadata"
        assert "Nine B" in asked and not out.startswith("Nothing to do")
        asked.clear()
        with session_scope() as db:
            from app.models import Comic

            db.get(Comic, cid).meta_status = "pending"
            settings_store.set_setting(db, "comicvine_auto", False)
        out = jobs.HANDLERS["metadata"](Ctx(), {"include_errors": True})
        assert out.startswith("Not run:") and asked == []  # switched off: nothing asked
    finally:
        _settle(cid)


def test_fetch_metadata_is_refused_while_comicvine_is_not_automatic(cv_state):  # noqa: F811
    from fastapi import HTTPException

    from app.api.manage import JobIn, start_job
    from app.models import User

    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_auto", False)
        user = db.query(User).first()
    try:
        start_job(JobIn(type="metadata"), user)
    except HTTPException as exc:
        assert exc.status_code == 400 and "not used automatically" in exc.detail
    else:
        raise AssertionError("queued")
    assert cv_state == []
