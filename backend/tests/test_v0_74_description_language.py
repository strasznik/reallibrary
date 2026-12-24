"""0.74: descriptions in the app's language (default, as before) or in each publication's language
(setting ``description_language_mode``, services/description_language.py). No AI is called: the prompts are caught."""

import pytest
from sqlalchemy import delete, select

from app import settings_store
from app.api import admin
from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import ai, description_language as dl
from app.services import series_describe as sd
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

APP = {"_provider_id": "p1", "ai_provider": "local", "ai_model": "m", "_language": "English", "ai_send_cover": False}


@pytest.fixture
def mode():
    def set_mode(value):
        with session_scope() as db:
            settings_store.set_setting(db, dl.MODE, value)
    yield set_mode
    with session_scope() as db:
        db.query(__import__("app.models", fromlist=["Setting"]).Setting).filter_by(key=dl.MODE).delete()


@pytest.fixture
def items(libs, tmp_path):  # noqa: F811
    """A series of three Polish items and one English one, plus a Japanese manga volume and an item of unknown language."""
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        s = Series(library_id=lib.id, key="zz074lang", name="Zz074 Lang")
        db.add(s)
        db.flush()
        langs = ["pl", "pl", "pl-PL", "en", "ja", None, "xx"]
        ids = []
        for i, code in enumerate(langs):
            c = Comic(path=str(tmp_path / f"zz074-{i}.cbz"), library_id=lib.id, file_name=f"zz074-{i}.cbz",
                      file_ext=".cbz", series_id=s.id if i < 4 else None, series_name="Zz074 Lang", language=code)
            db.add(c)
            db.flush()
            ids.append(c.id)
        sid = s.id
    yield {"series": sid, "comics": ids}
    with session_scope() as db:
        db.execute(delete(Comic).where(Comic.id.in_(ids)))
        db.execute(delete(Series).where(Series.id == sid))


def _system_of(monkeypatch, run) -> str:
    """The system prompt ai.suggest sends to a local provider (caught before it leaves)."""
    seen = []

    def local(settings, prompt, cover, local=True, system=None, schema=None):  # the real _send built the prompt
        seen.append(system)
        return {"summary": "x", "confidence": 0.9}

    monkeypatch.setattr(ai, "_openai_compatible", local)
    run()
    return seen[-1] or ""


def test_the_default_is_the_app_language():
    with session_scope() as db:
        assert settings_store.get_setting(db, dl.MODE) == "app"
        assert dl.publication_mode(db) is False
        out = admin.get_settings(db, None)
        assert out["description_language_mode"] == "app" and out["defaults"]["description_language_mode"] == "app"


def test_the_mode_is_validated(mode):
    from fastapi import HTTPException

    with session_scope() as db:
        with pytest.raises(HTTPException):
            admin.put_settings({"description_language_mode": "japanese"}, db, None)
        assert admin.put_settings({"description_language_mode": "publication"}, db, None)["description_language_mode"] == "publication"
        admin.put_settings({"description_language_mode": "app"}, db, None)


def test_codes_are_normalized():
    assert [dl.normalize(c) for c in ("pl", "PL", "pl-PL", "pol", "jpn", "en_GB", "xx", "", None)] == \
        ["pl", "pl", "pl", "pl", "ja", "en", None, None, None]


def test_app_mode_keeps_todays_prompts(items, mode, monkeypatch):
    mode("app")
    with session_scope() as db:
        for cid in items["comics"]:
            assert dl.for_comic(db, APP, db.get(Comic, cid)) is APP  # unchanged: the app's language
        assert dl.for_series(db, APP, items["series"]) is APP
        ja = db.get(Comic, items["comics"][4])
        system = _system_of(monkeypatch, lambda: ai.suggest(dl.for_comic(db, APP, ja), ja))
        assert "Write the summary in English." in system


@pytest.mark.parametrize("index, name", [(3, "English"), (0, "Polish"), (2, "Polish"), (4, "Japanese")])
def test_publication_mode_asks_in_the_items_language(items, mode, monkeypatch, index, name):
    mode("publication")
    with session_scope() as db:
        comic = db.get(Comic, items["comics"][index])
        settings = dl.for_comic(db, APP, comic)
        assert settings["_language"] == name and APP["_language"] == "English"  # a copy, the chain is untouched
        system = _system_of(monkeypatch, lambda: ai.suggest(settings, comic))
        assert f"Write the summary in {name}." in system


def test_a_language_the_app_does_not_know_falls_back_to_the_app_language(items, mode):
    mode("publication")
    with session_scope() as db:
        assert dl.for_comic(db, APP | {"_language": "Polish"}, db.get(Comic, items["comics"][6]))["_language"] == "Polish"


def test_a_language_not_known_yet_is_left_to_the_model(items, mode, monkeypatch):
    """The same answer names the language: the text must not come in the app's while the book is in another."""
    mode("publication")
    with session_scope() as db:
        comic = db.get(Comic, items["comics"][5])
        own = "the language the publication itself is written in (English when you cannot tell)"
        for language, source in ((None, None), ("en", "default")):  # an assumed language is not known either
            comic.language, comic.language_source = language, source
            settings = dl.for_comic(db, APP, comic)
            assert settings["_language"] == own
            assert f"Write the summary in {own}." in _system_of(monkeypatch, lambda: ai.suggest(settings, comic))
            assert "language" not in ai.comic_describe_context(comic)["known_metadata"]
        comic.language, comic.language_source = "pl", "ocr"
        assert dl.for_comic(db, APP, comic)["_language"] == "Polish"
        assert ai.comic_describe_context(comic)["known_metadata"]["language"] == "pl"


def test_a_series_uses_the_language_of_most_of_its_items(items, mode):
    mode("publication")
    with session_scope() as db:
        assert dl.series_language(db, items["series"]) == "pl"  # pl, pl, pl-PL against one en
        assert dl.for_series(db, APP, items["series"])["_language"] == "Polish"
        # a tie: the app's language
        extra = db.get(Comic, items["comics"][5])
        extra.series_id, extra.language = items["series"], "en"
        other = db.get(Comic, items["comics"][6])
        other.series_id, other.language = items["series"], "en"
        db.flush()
        assert dl.series_language(db, items["series"]) is None
        assert dl.for_series(db, APP, items["series"]) is APP


def test_the_series_job_writes_in_the_series_language(items, mode, monkeypatch):
    monkeypatch.setattr(settings_store, "enabled_ai_providers", lambda db: [{"id": "p1"}])
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, p, lang=None: [dict(APP)])
    monkeypatch.setattr("app.services.comicvine.cached_series_summary", lambda db, vol: None)
    asked = []

    def describe(settings, context, what):
        asked.append((context["series"], settings["_language"]))
        return "Opis."

    monkeypatch.setattr("app.services.ai.describe", describe)
    mode("publication")

    class Ctx:
        def update(self, **kw): ...

        def fail_item(self, *a): ...

    with session_scope() as db:
        for s in db.scalars(sd.candidates_query()):  # earlier tests' series are not this test's business
            if s.id != items["series"]:
                s.description_source = "zz-074-skip"
        settings_store.set_setting(db, sd.ON, True)
        settings_store.set_setting(db, sd.USED, None)
        settings_store.set_setting(db, sd.DUE, None)
        db.commit()
        sd.run(db, Ctx())
    with session_scope() as db:
        for s in db.scalars(select(Series).where(Series.description_source == "zz-074-skip")):
            s.description_source = None
        settings_store.set_setting(db, sd.ON, False)
    assert ("Zz074 Lang", "Polish") in asked


def test_author_notes_stay_in_the_app_language():
    import inspect

    from app.services import author_bio

    assert "description_language" not in inspect.getsource(author_bio)


def test_the_ai_fill_job_asks_each_comic_in_its_language(libs, mode, monkeypatch):  # noqa: F811
    """The real ai_fill job in "publication" mode: a Polish and a Japanese comic, one without a language."""
    from app import jobs
    from app.services import ai_fill
    from tests.test_ai_priority import _answer, _pending

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [dict(APP)])
    monkeypatch.setattr(ai_fill, "_unavailable_until", 0.0)
    asked = {}
    monkeypatch.setattr(ai, "suggest", lambda settings, comic: asked.__setitem__(comic.id, settings["_language"]) or _answer())
    mode("publication")
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_auto", False)  # the AI alone, nothing asks ComicVine
        ids = _pending(db, libs, "Zz074 Fill", 3)
        for cid, code in zip(ids, ("pl", "ja", None)):
            db.get(Comic, cid).language = code
        db.commit()

    class Ctx:
        job_id = 0

        def update(self, **kw): ...

        def fail_item(self, *a): ...

    try:
        jobs.HANDLERS["ai_fill"](Ctx(), {})
        assert [asked.get(cid) for cid in ids] == ["Polish", "Japanese", dl.OWN_LANGUAGE.format("English")]
    finally:
        with session_scope() as db:
            for cid in ids:
                db.get(Comic, cid).meta_status = "skipped"
            settings_store.set_setting(db, "comicvine_auto", True)
