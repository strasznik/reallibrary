"""ComicVine cache rows older than 30 days were dropped only by the manual "Clean up database" job (the
cache grew to a large share of the database). The scheduler's daily pass drops them now, in short writes.
``ai_usage`` is never pruned (the cost report)."""

from datetime import timedelta

from sqlalchemy import delete, func, select

from app import jobs
from app.db import session_scope
from app.models import AiUsage, CvCache, utcnow
from app.services import maintenance


def _rows(prefix: str) -> set[str]:
    with session_scope() as db:
        return set(db.scalars(select(CvCache.key).where(CvCache.key.like(f"{prefix}%"))))


def _seed(prefix: str) -> None:
    with session_scope() as db:
        db.execute(delete(CvCache).where(CvCache.key.like(f"{prefix}%")))
        for i in range(7):
            db.add(CvCache(key=f"{prefix}old{i}", payload="{}", fetched_at=utcnow() - timedelta(days=31 + i)))
        db.add(CvCache(key=f"{prefix}new", payload="{}", fetched_at=utcnow() - timedelta(days=29)))


def test_old_answers_go_in_short_writes(monkeypatch):
    _seed("rel11a:")
    monkeypatch.setattr(maintenance, "CV_CACHE_BATCH", 3)
    commits = []
    with session_scope() as db:
        real = db.commit
        monkeypatch.setattr(db, "commit", lambda: commits.append(1) or real())
        assert maintenance.prune_cv_cache(db) >= 7
    assert _rows("rel11a:") == {"rel11a:new"}
    assert len(commits) >= 3  # 7 rows, 3 per write


def test_the_daily_scheduler_pass_prunes_and_keeps_ai_usage(monkeypatch):
    _seed("rel11b:")
    with session_scope() as db:
        usage = db.scalar(select(func.count()).select_from(AiUsage))

    class OneTick:
        calls = 0

        def wait(self, _timeout):
            OneTick.calls += 1
            return OneTick.calls > 1

    monkeypatch.setattr(jobs, "_stop", OneTick())
    for name in ("resume_deferred", "_read_finished_copies", "release_items", "_queue_dump_actions", "_queue_unzip",
                 "link_book_authors", "_background_tick", "chatgpt_keep_alive", "_schedule"):
        monkeypatch.setattr(jobs, name, lambda *a, **kw: None)
    from app.services import pages

    monkeypatch.setattr(pages, "expire_unused", lambda days: 0)
    jobs._scheduler()
    assert _rows("rel11b:") == {"rel11b:new"}
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(AiUsage)) == usage
