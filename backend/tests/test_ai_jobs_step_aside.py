"""AI jobs that stepped aside (a more urgent job, a stop of the app): the result counts all their runs. No AI is
called."""

import pytest

from app import jobs, settings_store
from app.db import session_scope
from app.services import ai_fill, author_bio, book_classify, dump_kind_check, series_describe

NOBODY = 987654321  # an id nothing has


@pytest.fixture
def one_item(monkeypatch):
    """The job finds one item left, which is gone; the counts it hands on when it steps aside there."""
    handed: list[dict] = []
    provider = {"_provider_id": "p1", "_provider_label": "Test AI", "ai_provider": "local"}
    monkeypatch.setattr(ai_fill, "providers_for", lambda _db: [dict(provider)])
    monkeypatch.setattr(jobs, "rest_only", lambda _params, _ids, *_a: [NOBODY])
    monkeypatch.setattr(jobs, "yield_point", lambda _ctx, _rest, _db=None, before=None, done=None: handed.append(done))
    return handed


@pytest.mark.parametrize("service, message", [
    (author_bio, "Author notes: 3 written, 3 the AI did not know, 3 failed (of 4)"),
    (book_classify, "Book types and tags: 3 books asked, 3 got a type, 3 got tags, 3 needed nothing, 3 failed (of 4)"),
    (series_describe, "Series descriptions: 3 from ComicVine, 3 by the AI, 3 the AI did not know, 3 failed (of 4)"),
    (dump_kind_check, "Dump kinds: 4 files looked at, 3 decided already, 3 searched on ComicVine, 3 asked the AI, "
                      "3 proposed again, 3 failed"),
])
def test_the_result_counts_the_runs_before(one_item, service, message):
    """It counted only the last part of a long run: "2 written (of 5)" of a run that had written forty."""
    def run(before: dict) -> str:
        ctx = jobs.JobContext(0, service.JOB)
        ctx.done_before = before
        with session_scope() as db:
            settings_store.set_setting(db, series_describe.ON, True)  # it switches itself off when nothing waits
            return service.run(db, ctx, {})

    with session_scope() as db:
        kept = settings_store.get_setting(db, series_describe.ON)
    try:
        run({})
        assert set(one_item[0].values()) == {0}
        assert run(dict.fromkeys(one_item[0], 3)).startswith(message)
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, series_describe.ON, kept)
