"""A group of duplicate tags the user rejected, or merged and undid, is not offered again by the next search while it
is the same group of tags of the same kind; another group is a new question."""

import json

import pytest
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import TagMerge, TagMergeProposal
from app.services import tag_merge
from tests.test_delete_tag import H, _client
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_37_tag_merge import MOCK, _setup

TARGET, MEMBER, THIRD = "Rejslinger", "Rej-Slinger", "Peter Plank (Rejslinger)"


class Ctx:
    job_id = 7

    def update(self, **_kw):
        pass

    def fail_item(self, item_id, error):
        raise AssertionError(error)


@pytest.fixture
def search(libs, monkeypatch):  # noqa: F811
    """``search(kind, target, members)``: one run in which the AI finds that group; the waiting groups after it as
    (id, target, members)."""
    _setup(libs, "Rej")
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    monkeypatch.setattr("app.services.genre_names.propose", lambda db: 0)
    with session_scope() as db:
        db.execute(delete(TagMergeProposal))
        settings_store.set_setting(db, "ai_providers", MOCK)

    def run(kind: str, target: str, *members: str) -> list[tuple]:
        monkeypatch.setattr(tag_merge, "batches", lambda db: [(kind, [(n, 1) for n in (TARGET, MEMBER, THIRD)])])
        monkeypatch.setattr(tag_merge, "ask", lambda settings, batch: {
            "groups": [{"target": target, "members": list(members), "reason": "one hero"}]})
        with session_scope() as db:
            tag_merge.run_cleanup(db, Ctx(), None, "en")
        with session_scope() as db:
            return [(p.id, p.target, json.loads(p.members_json)) for p in db.scalars(
                select(TagMergeProposal).where(TagMergeProposal.status == "pending"))]

    yield run
    with session_scope() as db:
        db.execute(delete(TagMergeProposal))
        settings_store.set_setting(db, "ai_providers", [])


@pytest.fixture
def admin(libs):  # noqa: F811
    from app.main import app

    client = _client(app, "merge-admin-decided", admin=True)
    yield client
    client.__exit__(None, None, None)


def test_a_rejected_group_is_not_offered_again(search, admin):
    [(pid, *_)] = search("character", TARGET, MEMBER)
    assert admin.post("/api/tags/merge-proposals/reject", json={"ids": [pid]}, headers=H).json() == {"rejected": 1}
    assert search("character", TARGET, MEMBER) == []
    assert search("character", MEMBER, TARGET) == []  # the same tags the other way round
    assert search("character", "Rej Slinger the Hero", MEMBER, TARGET) == []  # ... or under a new name
    # the same names as another kind of tags, and a group with one tag more: new questions
    [(other, *_)] = search("team", TARGET, MEMBER)
    admin.post("/api/tags/merge-proposals/reject", json={"ids": [other]}, headers=H)
    assert [row[1:] for row in search("character", TARGET, MEMBER, THIRD)] == [(TARGET, [MEMBER, THIRD])]


def test_a_group_of_a_rejected_one_is_a_new_question(search, admin):
    [(pid, *_)] = search("character", "Rej Slinger the Hero", TARGET, MEMBER, THIRD)
    admin.post("/api/tags/merge-proposals/reject", json={"ids": [pid]}, headers=H)
    assert search("character", "Another New Name", THIRD, MEMBER, TARGET) == []
    assert [row[1:] for row in search("character", TARGET, MEMBER)] == [(TARGET, [MEMBER])]


def test_a_merge_the_user_undid_is_not_offered_again(search, admin):
    [(pid, *_)] = search("character", TARGET, MEMBER)
    res = admin.post("/api/tags/merge", json={"target": TARGET, "members": [MEMBER], "proposal_id": pid}, headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        merge_id = db.scalar(select(TagMerge.id).order_by(TagMerge.id.desc()).limit(1))
    assert admin.post(f"/api/tags/merges/{merge_id}/undo", headers=H).status_code == 200
    assert search("character", TARGET, MEMBER) == []
