"""The scheduler's minute tick: a step that fails is logged and the others run. One bad value ended every tick at the
same place, so the steps after it never ran again until someone looked into the log."""

from datetime import timedelta

import pytest

from app import jobs, settings_store
from app.db import session_scope
from app.models import Job, utcnow

STEPS = ("_scan_tonight", "_prune_cv_cache", "resume_deferred", "_read_finished_copies", "release_items",
         "_queue_dump_actions", "_queue_unzip", "link_book_authors", "_background_tick", "chatgpt_keep_alive", "_schedule")
PASSES = ("queue_dump_analysis", "queue_cover_sizes", "_queue_fill_after_ban", "_queue_run_checks", "_queue_cv_pending",
          "_queue_book_classify", "_queue_isbn_lookup", "_queue_dump_kind_check", "_queue_audiobook_covers",
          "_queue_series_describe", "_queue_author_bio", "_held_follow_up_at_night", "_queue_fulltext",
          "_queue_book_quality", "_queue_in_place_checks", "_auto_disk_cleanup")


class OneTick:
    calls = 0

    def wait(self, _timeout):
        self.calls += 1
        return self.calls > 1

    def is_set(self):
        return False


@pytest.fixture
def ran(monkeypatch):
    done: list[str] = []
    for name in (*STEPS, *PASSES):
        monkeypatch.setattr(jobs, name, lambda *_a, _name=name, **_kw: done.append(_name))
    from app.services import pages, update_check

    monkeypatch.setattr(pages, "expire_unused", lambda _days: 0)
    monkeypatch.setattr(update_check, "run_if_due", lambda: done.append("update_check"))
    monkeypatch.setattr(jobs, "_stop", OneTick())
    return done


def test_a_setting_that_cannot_be_read_stops_only_its_own_step(ran):
    keys = ("auto_backup_days", "last_backup_at")
    with session_scope() as db:
        kept = {k: settings_store.get_setting(db, k) for k in keys}
        settings_store.set_setting(db, "auto_backup_days", 7)
        settings_store.set_setting(db, "last_backup_at", "yesterday evening")
        old = Job(type="scan", status="done", params_json="{}", finished_at=utcnow() - timedelta(days=30))
        db.add(old)
        db.flush()
        old_id = old.id
    try:
        jobs._scheduler()
    finally:
        with session_scope() as db:
            for k, v in kept.items():
                settings_store.set_setting(db, k, v)
    assert {"_scan_tonight", "resume_deferred", "_queue_unzip", "_background_tick", "chatgpt_keep_alive",
            "update_check"} <= set(ran)
    with session_scope() as db:
        assert db.get(Job, old_id) is None


def test_a_background_pass_that_fails_stops_only_itself(ran, monkeypatch):
    def broken():
        ran.append("broken")
        raise ValueError("a row that cannot be read")

    monkeypatch.setattr(jobs, "_queue_run_checks", broken)
    monkeypatch.setattr(jobs, "_last_daily", {})
    monkeypatch.setattr(jobs, "new_volumes_due", lambda: False)
    monkeypatch.setattr(jobs, "_full_analysis_due", lambda _db: False)
    jobs._queue_background_passes()
    assert ran[ran.index("broken") + 1:] == list(PASSES[4:])
