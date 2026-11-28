"""0.45: comics the AI filled alone while ComicVine could not be asked are marked (cv_pending). 0.46: the 0.45
ComicVine pass of those comics (setting cv_pending_pass) is gone, the job fill_after_ban replaced it; the marks
stay."""

from sqlalchemy import select, text

from app import jobs, migrations, settings_store
from app.api.admin import put_settings
from app.db import get_engine, session_scope
from app.models import Comic, User
from tests.test_comicvine_ban import Ctx, _ai_setup, _pending, http  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_a_ban_only_marks(libs, http, monkeypatch):  # noqa: F811
    """The comics stay marked, nothing comes back for a ComicVine pass (no deferred entry)."""
    sent, _ = http
    _ai_setup(monkeypatch, key="pending-test-key-05")
    ids = _pending(libs, "Off Saga", "Off Saga Vol. 01 (2010).cbz", "Off Saga Vol. 02 (2011).cbz")
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    try:
        assert len(sent) == 1  # the ban page, once
        with session_scope() as db:
            assert all(db.get(Comic, cid).cv_pending for cid in ids)
            assert settings_store.get_setting(db, "_cv_deferred") == []
        assert "wait for ComicVine" not in msg and "ComicVine pass" not in msg
    finally:
        with session_scope() as db:
            for c in db.scalars(select(Comic).where(Comic.cv_pending.is_(True))):
                c.cv_pending = False


def test_marked_comics_cause_no_comicvine_request(libs, http, monkeypatch):  # noqa: F811
    """The ai_fill run, the follow-ups and saving the key leave comics marked cv_pending alone: no request."""
    sent, state = http
    state["answer"] = lambda: (_ for _ in ()).throw(AssertionError("no ComicVine request"))
    queued = []
    _ai_setup(monkeypatch, key="pending-test-key-06")
    cid = _filled_by_ai(libs, "Spirit Rider Vol. 02 (2012).cbz", summary="AI.", title="AI")
    with session_scope() as db:
        auto_ai = settings_store.get_setting(db, "auto_ai_fill")
    try:
        msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
        monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **kw: queued.append(t) or 1)
        with session_scope() as db:
            settings_store.set_setting(db, "auto_ai_fill", True)
            db.commit()
            jobs._follow_up(db, changed=False)
            put_settings({"comicvine_api_key": "pending-test-key-07"}, db, db.scalar(select(User)))
        assert sent == [] and "ai_fill" not in queued and "ComicVine pass" not in msg
        with session_scope() as db:
            assert db.get(Comic, cid).cv_pending is True  # still marked, for 0.46
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "auto_ai_fill", auto_ai)
            settings_store.set_setting(db, "comicvine_api_key", "")
            db.get(Comic, cid).cv_pending = False


def test_an_unrelated_comicvine_error_is_no_pending_pass(libs, http, monkeypatch):  # noqa: F811
    """ComicVine answered (an error about this book): the AI fills it, nothing waits for a later pass."""
    sent, state = http
    state["answer"] = lambda: comicvine_error()
    _ai_setup(monkeypatch, key="pending-test-key-02")
    ids = _pending(libs, "Unrelated Saga", "Unrelated Saga Vol. 01 (2010).cbz")
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    with session_scope() as db:
        c = db.get(Comic, ids[0])
        assert c.meta_status == "ai" and not c.cv_pending


def comicvine_error():
    from tests.test_comicvine_ban import FakeResponse

    return FakeResponse(200, {"status_code": 101, "error": "Object Not Found", "results": []})


def _filled_by_ai(libs, name: str, **fields) -> int:  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "SpiritRider" / name))
        c.series_name, c.number, c.number_value, c.format = "Spirit Rider", "2", 2.0, "tpb"
        c.meta_status, c.meta_source, c.cv_pending = "ai", "ai:local", True
        for k, v in fields.items():
            setattr(c, k, v)
        db.commit()
        return c.id


def test_the_comicvine_pass_setting_is_gone(libs):  # noqa: F811
    """0.46: no default, not settable, and the migration drops a stored row (idempotent)."""
    assert "cv_pending_pass" not in settings_store._defaults()
    assert "cv_pending_pass" not in settings_store.PUBLIC_KEYS
    assert not hasattr(jobs, "cv_pass_due") and not hasattr(jobs, "_cv_pending_pass")
    with session_scope() as db:
        put_settings({"cv_pending_pass": True}, db, db.scalar(select(User)))
        assert db.execute(text("SELECT 1 FROM settings WHERE key = 'cv_pending_pass'")).first() is None
        db.execute(text("INSERT INTO settings (key, value) VALUES ('cv_pending_pass', 'false')"))
    migrations.run(get_engine())
    migrations.run(get_engine())
    with session_scope() as db:
        assert db.execute(text("SELECT 1 FROM settings WHERE key = 'cv_pending_pass'")).first() is None
