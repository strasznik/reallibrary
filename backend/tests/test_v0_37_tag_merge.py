"""0.37 (B4): merging near-duplicate tags. The AI only proposes groups (mocked here); the merge moves the
comics to one tag, rewrites sidecars, queues ComicInfo.xml like a tag delete, keeps a log, and the undo puts the
member tags back on exactly the comics that had them. Ignored (deleted) tags are never merged into or proposed;
merged names come back from automatic sources as the target. Made-up names only."""

import json

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, IgnoredTag, Tag, TagMerge, TagMergeProposal
from app.services import ai, sidecar, tag_merge
from app.services.library import save_sidecar, set_tags
from tests.test_delete_tag import H, _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

MOCK = [{"id": "mock", "kind": "local", "label": "Mock AI", "api_key": "", "model": "m-mock",
         "base_url": "http://127.0.0.1:9/v1"}]


def _names(comic: Comic) -> set[str]:
    return {t.name for t in comic.tags}


def _tag(db, kind, name, cv_id=None) -> Tag:
    tag = db.scalar(select(Tag).where(Tag.kind == kind, Tag.name == name))
    if tag is None:
        tag = Tag(kind=kind, name=name, cv_id=cv_id)
        db.add(tag)
        db.flush()
    return tag


def _setup(libs, prefix):  # noqa: F811
    """Comic 0: "Webslinger" (character, cv id); comic 1: "Webslinger" + "Web-Slinger"; comic 2: "web slinger"
    (user tag) + "Glowbug"; comic 3: "Peter Plank (Webslinger)" only."""
    folder = libs / "Comics" / f"{prefix} Tales"
    with session_scope() as db:
        comics = [import_file(db, make_cbz(folder / f"{prefix} Tales {n:03d}.cbz")) for n in range(4)]
        comics[0].tags.append(_tag(db, "character", f"{prefix}slinger", 777))
        comics[1].tags += [_tag(db, "character", f"{prefix}slinger"), _tag(db, "character", f"{prefix}-Slinger")]
        comics[2].tags += [_tag(db, "tag", f"{prefix.lower()} slinger"), _tag(db, "tag", f"{prefix}glowbug")]
        comics[3].tags.append(_tag(db, "character", f"Peter Plank ({prefix}slinger)"))
        db.flush()
        for c in comics:
            save_sidecar(db, c)
        return [c.id for c in comics], [c.path for c in comics]


def _snapshot(ids):
    with session_scope() as db:
        return {cid: sorted((t.kind, t.name, t.cv_id) for t in db.get(Comic, cid).tags) for cid in ids}


def test_merge_then_undo_restores_exactly(libs, monkeypatch):  # noqa: F811
    from app.main import app

    queued: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: queued.append(sorted(ids)))
    ids, paths = _setup(libs, "Web")
    before = _snapshot(ids)
    admin = _client(app, "merge-admin", admin=True)
    guest = _client(app, "merge-guest", admin=False)
    try:
        assert guest.post("/api/tags/merge", json={"target": "x", "members": ["y"]}, headers=H).status_code == 403
        res = admin.post("/api/tags/merge", json={
            "target": "Webslinger", "members": ["Web-Slinger", "web slinger", "Peter Plank (Webslinger)"]},
            headers=H)
        assert res.status_code == 200, res.text
        out = res.json()
        assert out["target"] == "Webslinger" and out["comics"] == 3  # comic 0 had only the target
        assert queued[-1] == sorted(ids[1:])
        with session_scope() as db:
            for cid in ids:
                names = _names(db.get(Comic, cid))
                assert "Webslinger" in names
                assert not names & {"Web-Slinger", "web slinger", "Peter Plank (Webslinger)"}
            assert "Webglowbug" in _names(db.get(Comic, ids[2]))  # other tags stay
            assert db.scalar(select(Tag).where(Tag.name == "Web-Slinger")) is None
            target = db.scalar(select(Tag).where(Tag.name == "Webslinger"))
            assert target.kind == "character" and target.cv_id == 777  # the existing row, its ComicVine id kept
        side = json.loads(sidecar.sidecar_path(paths[3]).read_text())["tags"]
        assert "Webslinger" in side["character"] and "Peter Plank (Webslinger)" not in side["character"]
        # a merged name comes back from ComicInfo.xml / ComicVine as the target, not as itself
        with session_scope() as db:
            c = db.get(Comic, ids[3])
            set_tags(db, c, {"character": ["Web-Slinger", "Someone New"]})
            assert "Web-Slinger" not in _names(c) and "Someone New" in _names(c)
            assert sum(1 for t in c.tags if t.name == "Webslinger") == 1
            applied = []
            set_tags(db, c, {"tag": ["Web-Slinger"]}, manual=True, applied=applied)  # 0.38: by hand too
            assert "Web-Slinger" not in _names(c)
            assert applied == [{"from": "Web-Slinger", "to": "Webslinger"}]  # the UI says so
            db.rollback()
        log = admin.get("/api/tags/merges").json()
        assert log[0]["id"] == out["merge_id"] and log[0]["undone_at"] is None
        res = admin.post(f"/api/tags/merges/{out['merge_id']}/undo", headers=H)
        assert res.status_code == 200, res.text
        assert sorted(queued[-1]) == sorted(ids[1:])
        assert admin.post(f"/api/tags/merges/{out['merge_id']}/undo", headers=H).status_code == 400  # once only
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
    assert _snapshot(ids) == before  # exactly the tags each comic had, the target only where it was before
    side = json.loads(sidecar.sidecar_path(paths[3]).read_text())["tags"]
    assert "Peter Plank (Webslinger)" in side["character"] and "Webslinger" not in side["character"]
    with session_scope() as db:
        assert "web-slinger" not in tag_merge.aliases(db)  # the alias went with the undo


def test_new_target_and_undo_removes_it(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids, _ = _setup(libs, "Fresh")
    before = _snapshot(ids)
    with session_scope() as db:
        out = tag_merge.merge(db, "Fresh Slinger Hero", ["Freshslinger", "Fresh-Slinger"], by="owner")
        assert out["comics"] == 2
        assert {t.name for t in db.get(Comic, ids[1]).tags} >= {"Fresh Slinger Hero"}
        merge_id = out["merge_id"]
    with session_scope() as db:
        tag_merge.undo(db, merge_id)
    assert _snapshot(ids) == before
    with session_scope() as db:
        assert db.scalar(select(Tag).where(Tag.name == "Fresh Slinger Hero")) is None  # created by the merge, unused
        assert db.get(TagMerge, merge_id).undone_at is not None


def test_ignored_names_are_respected(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids, _ = _setup(libs, "Ign")
    with session_scope() as db:
        db.add(IgnoredTag(key="ign gone", name="Ign Gone"))
        db.flush()
        with pytest.raises(ValueError, match="deleted tags"):
            tag_merge.merge(db, "ign GONE", ["Ignslinger"])
        with pytest.raises(ValueError, match="Nothing to merge"):
            tag_merge.merge(db, "Ign Nobody", ["Ign Nobody Either"])
        # the AI's groups: an ignored name, a name not in the batch and a name in two groups are dropped
        batch = [("Ignslinger", 2), ("Ign-Slinger", 1), ("Ign Gone", 1), ("Ignglowbug", 1)]
        groups = tag_merge.clean_groups(db, {"groups": [
            {"target": "Ignslinger", "members": ["Ign-Slinger", "Ign Gone", "Invented Name"], "reason": "spelling"},
            {"target": "Ign Gone", "members": ["Ignglowbug"], "reason": None},
            {"target": "Ignglowbug", "members": ["Ign-Slinger"], "reason": None},
            {"target": "Brand New Name", "members": ["Ignglowbug"], "reason": "a rename only"},
        ]}, batch, set())
        assert groups == [{"target": "Ignslinger", "members": ["Ign-Slinger"], "notes": "spelling"}]
        db.rollback()


def test_cleanup_job_stores_proposals_only(libs, monkeypatch):  # noqa: F811
    ids, _ = _setup(libs, "Job")
    before = _snapshot(ids)
    seen = []

    def send(settings, prompt, cover, system=None, schema=None):
        names = json.loads(prompt.split("\n\n", 1)[1])
        seen.append(names)
        ai._got_usage("openai", {"prompt_tokens": 3000, "completion_tokens": 200})
        listed = {n for n, _ in names}
        if "Jobslinger" not in listed:
            return {"groups": []}
        return {"groups": [{"target": "Jobslinger", "members": ["Job-Slinger", "job slinger",
                                                                "Peter Plank (Jobslinger)"], "reason": "one hero"}]}

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
        names = [n for n, _ in tag_merge.inventory(db)]
        pos = [names.index(n) for n in ("Job-Slinger", "Jobslinger", "job slinger")]
        assert max(pos) - min(pos) <= 2  # folded order keeps them together
    # several calls, with the three look-alikes in ONE of them: where a batch of 3 is cut depends on how many tags
    # other tests left before them (the test failed alone and passed inside its file), so the size is
    # picked for the tags that are there
    size = next((b for b in range(3, max(len(names), 4)) if min(pos) // b == max(pos) // b), len(names))
    monkeypatch.setattr(tag_merge, "batch_size", lambda db: size)
    try:
        job_id = jobs.enqueue("tag_cleanup", {"provider": None, "lang": "en"}, dedupe=False)
        jobs._run(job_id)
        with session_scope() as db:
            from app.models import Job

            job = db.get(Job, job_id)
            assert job.status == "done", job.message
            assert all(len(b) <= size for b in seen) and (len(seen) >= 2 or len(names) <= size)
            rows = db.scalars(select(TagMergeProposal).where(TagMergeProposal.batch == f"job-{job_id}")).all()
            assert len(rows) == 1
            members = set(json.loads(rows[0].members_json))
            # members only from the same batch; the bracketed name sorts elsewhere ("peter plank ...") and is
            # proposed only when the AI saw it next to the others
            assert members >= {"Job-Slinger"} and rows[0].status == "pending"
        assert _snapshot(ids) == before  # the job changed no comic
        with session_scope() as db:
            listing = tag_merge.proposal_listing(db)
            mine = [p for p in listing if p["id"] == rows[0].id][0]
            assert mine["target"] == "Jobslinger" and all(m["comics"] >= 1 for m in mine["members"])
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "ai_providers", [])


def test_accepting_a_proposal_marks_it(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids, _ = _setup(libs, "Prop")
    with session_scope() as db:
        p = TagMergeProposal(target="Propslinger", members_json=json.dumps(["Prop-Slinger"]), source="ai:mock")
        q = TagMergeProposal(target="Propglowbug", members_json=json.dumps(["prop slinger"]), source="ai:mock")
        db.add_all([p, q])
        db.flush()
        pid, qid = p.id, q.id
    admin = _client(app, "merge-admin2", admin=True)
    try:
        # the user edited the target name before merging
        res = admin.post("/api/tags/merge", json={"target": "Prop Slinger", "members": ["Prop-Slinger", "Propslinger"],
                                                  "proposal_id": pid}, headers=H)
        assert res.status_code == 200, res.text
        assert admin.post("/api/tags/merge", json={"target": "x", "members": ["Propglowbug"], "proposal_id": pid},
                          headers=H).status_code == 404  # decided already
        assert admin.post("/api/tags/merge-proposals/reject", json={"ids": [qid]}, headers=H).json() == {"rejected": 1}
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        assert db.get(TagMergeProposal, pid).status == "applied"
        assert db.get(TagMergeProposal, qid).status == "rejected"
        assert "Prop Slinger" in _names(db.get(Comic, ids[1]))
