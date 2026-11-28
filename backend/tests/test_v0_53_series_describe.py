"""0.53: series descriptions in bulk (services/series_describe.py). ComicVine's cached text first, the AI
otherwise, never over a text, a daily cap, the owner's pause and Stop. No AI or ComicVine is called. Made-up names."""

from datetime import date

import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Library, Series, User
from app.services import series_describe as sd
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture: the shared libraries exist first)


class Ctx:
    def update(self, **kw):
        pass

    def fail_item(self, *a):
        pass


@pytest.fixture
def series(libs, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings_store, "enabled_ai_providers", lambda db: [{"id": "p1"}])
    monkeypatch.setattr(settings_store, "provider_chain",
                        lambda db, p, lang=None: [{"_provider_id": "p1", "ai_provider": "local", "_language": lang}])
    ids = []
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Comics", path=str(tmp_path), kind="comic")
            db.add(lib)
            db.flush()
        if db.scalar(select(User).limit(1)) is None:
            db.add(User(username="u", password_hash="x", is_admin=True))
        # earlier tests' series are not this test's business
        for s in db.scalars(sd.candidates_query()):
            s.description_source = "zz-test-skip"
        for i, (name, vol, text) in enumerate((("Zz053 Linked", 990001, None), ("Zz053 Plain", None, None),
                                               ("Zz053 Owned", None, "The owner's own words."))):
            s = Series(library_id=lib.id, key=f"zz053{i}", name=name, cv_volume_id=vol, description=text)
            db.add(s)
            db.flush()
            db.add(Comic(path=str(tmp_path / f"zz053-{i}.cbz"), library_id=lib.id, file_name=f"zz053-{i}.cbz",
                         file_ext=".cbz", series_id=s.id, series_name=name, year=2001 + i))
            ids.append(s.id)
        settings_store.set_setting(db, sd.ON, True)
        settings_store.set_setting(db, sd.USED, None)
        settings_store.set_setting(db, sd.DUE, None)
    yield ids
    with session_scope() as db:
        db.execute(delete(Comic).where(Comic.series_id.in_(ids)))
        db.execute(delete(Series).where(Series.id.in_(ids)))
        for s in db.scalars(select(Series).where(Series.description_source == "zz-test-skip")):
            s.description_source = None
        settings_store.set_setting(db, sd.ON, False)


def test_comicvine_first_ai_otherwise_never_over_a_text(series, monkeypatch):
    asked = []
    monkeypatch.setattr("app.services.comicvine.cached_series_summary",
                        lambda db, vol: "ComicVine's volume text." if vol == 990001 else None)

    def describe(settings, context, what):
        asked.append((context["series"], settings["_language"]))
        return "Opis serii od AI."

    monkeypatch.setattr("app.services.ai.describe", describe)
    with session_scope() as db:
        settings_store.set_setting(db, "auto_ai_language", "pl")
        out = sd.run(db, Ctx())
    with session_scope() as db:
        linked, plain, owned = (db.get(Series, i) for i in series)
        assert (linked.description, linked.description_source) == ("ComicVine's volume text.", "comicvine")
        assert (plain.description, plain.description_source) == ("Opis serii od AI.", "ai:p1")
        assert owned.description == "The owner's own words." and owned.description_source is None
        assert asked == [("Zz053 Plain", "pl")]  # one AI question, in the AI descriptions' language
        assert "1 from ComicVine, 1 by the AI" in out
        assert sd.used_today(db) == 1  # ComicVine texts do not count
        settings_store.set_setting(db, "auto_ai_language", "en")


def test_unknown_is_not_asked_again_and_the_cap_waits(series, monkeypatch):
    monkeypatch.setattr("app.services.comicvine.cached_series_summary", lambda db, vol: None)
    monkeypatch.setattr("app.services.ai.describe", lambda s, c, w: None)  # the AI does not know them
    with session_scope() as db:
        settings_store.set_setting(db, sd.USED, {"day": date.today().isoformat(), "n": 0})
        settings_store.set_setting(db, sd.DAILY, 1)
        out = sd.run(db, Ctx())
        assert out.startswith("Waiting: today's 1 AI descriptions")
        assert settings_store.get_setting(db, sd.DUE) is not None
        first = [db.get(Series, i) for i in series[:2]]
        assert [s.description_source for s in first].count("none") == 1  # one asked: marked, never asked again
        settings_store.set_setting(db, sd.DAILY, 100)


def test_pause_stop_and_scheduler(series, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **k: queued.append(t) or 7)
    monkeypatch.setattr(jobs, "held_by_pause", lambda ctx: True)
    monkeypatch.setattr("app.services.comicvine.cached_series_summary", lambda db, vol: None)
    monkeypatch.setattr("app.services.ai.describe", lambda *a: pytest.fail("asked while paused"))
    with session_scope() as db:
        assert sd.run(db, Ctx()).startswith(jobs.PAUSED_BACKGROUND) and queued == ["series_describe"]
        sd.stop(db)
        assert sd.run(db, Ctx()).startswith("Not run")
    queued.clear()
    assert sd.queue_if_due() is None  # off
    with session_scope() as db:
        assert sd.start(db) == 7
    assert queued == ["series_describe"]
    assert "series_describe" in jobs.BACKGROUND_AI_JOBS and "series_describe" in jobs.AI_LANE
    assert "series_describe" in jobs.AUTO_RESUME


def test_the_owners_edit_marks_the_text_as_theirs(series):
    from app.api.library import SeriesEdit, edit_series

    with session_scope() as db:
        edit_series(series[1], SeriesEdit(description=""), db, db.scalar(select(User)))
        assert db.get(Series, series[1]).description_source == "owner"
        assert series[1] not in {s.id for s in db.scalars(sd.candidates_query())}


def test_status_for_the_admin_panel(series):
    with session_scope() as db:
        st = sd.status(db)
    assert st["waiting"] >= 2 and st["on"] is True and st["daily"] == 100 and "written" in st


def test_web_share():
    from app.services import web_search

    assert web_search.JOB_SHARES["series_describe"] == 0.05
    assert sum(web_search.JOB_SHARES.values()) <= 0.9 + 1e-9
