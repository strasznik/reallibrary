"""While the local AI wrote a description (a minute or more), ai_fill held SQLite's write lock, and a
Dump accept, the watcher and the Dump proposals failed with "database is locked" (HTTP 500)."""

import sqlite3

import pytest

from app import jobs
from app.db import get_engine, session_scope
from app.services import ai_comicvine
from app.services.ai import AIError
from tests.test_ai_comicvine import Ctx, _comic, _setup, comicvine_first  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _can_write_now() -> bool:
    """Whether another connection gets the write lock at once (what an accept needs while the AI writes)."""
    con = sqlite3.connect(get_engine().url.database, timeout=0.1)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.rollback()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        con.close()


@pytest.mark.usefixtures("comicvine_first")  # 0.46: ComicVine's facts before the AI
def test_the_ai_writes_its_description_without_holding_the_write_lock(libs, monkeypatch):  # noqa: F811
    _setup(monkeypatch, {"choice": "c1", "use_issue": True, "confidence": 0.9, "reason": "trade 2007"})
    seen = []

    def slow_describe(settings, context, what, cover=None):
        seen.append(_can_write_now())
        return "An AI text from the facts."

    monkeypatch.setattr(ai_comicvine, "describe", slow_describe)
    cid = _comic(libs, "Spirit Rider Vol. 02 (2007) lock.cbz", 2007)
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert seen == [True]
    with session_scope() as db:
        from app.models import Comic

        c = db.get(Comic, cid)
        assert c.summary == "An AI text from the facts." and c.cv_volume_id is not None


@pytest.mark.usefixtures("comicvine_first")  # 0.46: ComicVine's facts before the AI
def test_a_failed_description_keeps_the_comicvine_match_and_its_text(libs, monkeypatch):  # noqa: F811
    _setup(monkeypatch, {"choice": "c1", "use_issue": True, "confidence": 0.9, "reason": "trade 2007"})

    def broken(*a, **kw):
        raise AIError("model unloaded")

    monkeypatch.setattr(ai_comicvine, "describe", broken)
    cid = _comic(libs, "Spirit Rider Vol. 02 (2007) noai.cbz", 2007)
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    with session_scope() as db:
        from app.models import Comic

        c = db.get(Comic, cid)
        assert c.cv_volume_id is not None and c.meta_source.startswith("comicvine+ai")
        assert c.summary == "ComicVine text about the book."  # the facts stay when the AI cannot rewrite them


def test_a_failed_follow_up_is_tried_again(monkeypatch):
    calls = []

    def flaky(db, accepted=None):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(jobs, "_follow_up", flaky)
    monkeypatch.setattr(jobs, "_follow_up_due", 0.0)
    with pytest.raises(sqlite3.OperationalError):
        jobs.run_pending_follow_up()
    assert jobs._follow_up_due is not None  # re-armed, not lost until the next start
    assert jobs.run_pending_follow_up(force=True) and len(calls) == 2
    assert jobs._follow_up_due is None
