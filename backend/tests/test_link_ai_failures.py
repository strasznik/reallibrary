"""The task "Find with AI" of an audiobook or a video course fails when the AI could not be asked: it ended as done
with "Failed: ..." as its result."""

import json

import pytest

from app import jobs, settings_store
from app.db import session_scope
from app.models import Job
from app.services import ai, audiobook_links, video_links


@pytest.mark.parametrize("service,job_type,params", [
    (audiobook_links, "audiobook_link_ai", {"audiobook_id": 1}),
    (video_links, "video_link_ai", {"course_id": 1})])
def test_a_link_job_without_an_answer_is_a_failed_task(monkeypatch, service, job_type, params):
    class Item:
        id, trashed = 1, False

    def down(settings, prompt, *a, **kw):
        raise ai.ProviderUnavailable("Cannot reach the AI: refused")

    monkeypatch.setattr(settings_store, "provider_chain", lambda db, *a: [
        {"_provider_id": "p1", "_provider_label": "Home AI", "ai_provider": "local"}])
    monkeypatch.setattr(ai, "_ask", down)
    monkeypatch.setattr(service, "book_candidates", lambda db, item, limit=25: [Item()])
    monkeypatch.setattr(audiobook_links, "_book_facts", lambda db, b: {"title": "Copper Bay"})
    monkeypatch.setattr(audiobook_links, "_audiobook_facts", lambda a: {"title": "Copper Bay"})
    monkeypatch.setattr(video_links, "_course_facts", lambda c: {"title": "Copper Bay"})
    with session_scope() as db:
        job = Job(type=job_type, params_json=json.dumps(params), status="queued", priority=2)
        db.add(job)
        db.flush()
        job_id, real_get = job.id, type(db).get
    models = ("Audiobook", "VideoCourse")
    monkeypatch.setattr("sqlalchemy.orm.Session.get", lambda self, model, *a, **kw: Item() if model.__name__ in models
                        else real_get(self, model, *a, **kw))
    jobs._run(job_id)
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert (job.status, job.message) == ("failed", "Cannot reach the AI: refused")
        db.delete(job)
