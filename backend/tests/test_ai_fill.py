"""New comics: file name first, then the AI, ComicVine only on request."""

import json

from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, User
from app.services import ai_fill
from app.services.library import lock
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


class Ctx:
    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        pass


def _answer(**kw):
    base = {"series": "WRONG SERIES", "number": "99", "title": "From AI", "year": 2011, "month": 4,
            "publisher": "AI Comics", "summary": "An AI description. " * 3, "writer": ["Ann Writer"],
            "artist": ["Art Ist"], "confidence": 0.8, "notes": None}
    return base | kw


def test_comicvine_waits_for_a_request_by_default():
    with session_scope() as db:
        assert settings_store.get_setting(db, "cv_series_descriptions") is False
        assert settings_store.get_setting(db, "auto_ai_fill") is True
        assert settings_store.get_setting(db, "auto_ai_publishers") is True


def test_apply_fills_only_empty_unlocked_fields(libs):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "AiFill" / "Filled Saga 001 (2010).cbz"))
        c.title, c.meta_status = None, "pending"
        c.creators_json = json.dumps({"artist": ["Kept Artist"]})
        lock(c, "publisher_name")
        filled = ai_fill.apply(c, _answer(), "local")
        assert c.title == "From AI" and c.summary.startswith("An AI description")
        assert c.year == 2010  # the file name said 2010: kept
        assert c.series_name != "WRONG SERIES" and c.number == "1"  # series and number never come from the AI
        assert "publisher_name" not in filled  # edited by hand (locked)
        creators = json.loads(c.creators_json)
        assert creators == {"artist": ["Kept Artist"], "writer": ["Ann Writer"]}
        assert c.meta_status == "ai" and c.meta_source == "ai:local"


def test_an_unsure_answer_changes_nothing(libs):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "AiFill" / "Unsure Saga 001.cbz"))
        c.meta_status, c.summary = "pending", None
        assert ai_fill.apply(c, _answer(confidence=0.2), "local") == []
        assert c.summary is None and c.meta_status == "ai_unsure"


def test_the_job_takes_library_comics_once_and_never_the_dump(libs, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    monkeypatch.setattr("app.services.ai.suggest", lambda settings, comic: calls.append(comic.id) or _answer())
    with session_scope() as db:
        lib = import_file(db, make_cbz(libs / "Comics" / "AiFill" / "Job Saga 001.cbz"))
        dump = import_file(db, make_cbz(libs / "Dump" / "Job Saga 002.cbz"))
        lib.meta_status, dump.meta_status, lib.summary = "pending", "pending", None
        db.commit()
        ids = (lib.id, dump.id)
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert ids[0] in calls and ids[1] not in calls and msg.startswith("Filled")
    calls.clear()
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert ids[0] not in calls  # tried once
    with session_scope() as db:
        assert db.get(Comic, ids[0]).meta_status == "ai"


def test_the_job_stops_after_three_ai_errors(libs, monkeypatch):  # noqa: F811
    from app.services.ai import AIError

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])

    def broken(settings, comic):
        raise AIError("model not running")

    monkeypatch.setattr("app.services.ai.suggest", broken)
    with session_scope() as db:
        for n in range(4):
            c = import_file(db, make_cbz(libs / "Comics" / "AiFill" / f"Broken Saga 00{n}.cbz"))
            c.meta_status = "pending"
        db.commit()
    msg = jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert msg.startswith("Stopped after 3 AI errors")
    with session_scope() as db:
        assert db.scalar(select(Comic.id).where(Comic.file_name == "Broken Saga 003.cbz", Comic.meta_status == "pending"))


def test_ai_jobs_have_a_lane_of_their_own():
    assert jobs._lane_queue("ai_fill") is jobs._ai_queue and jobs._lane_queue("reading_plan") is jobs._ai_queue
    assert jobs._lane_queue("write_comicinfo") is jobs._queue and jobs._lane_queue("dump_apply") is jobs._fast_queue
