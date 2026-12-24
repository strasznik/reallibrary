"""0.37 (B4): merging near-duplicate tags. The AI only proposes groups (mocked here); the merge moves the
comics to one tag, rewrites sidecars, queues ComicInfo.xml like a tag delete, keeps a log, and the undo puts the
member tags back on exactly the comics that had them. Ignored (deleted) tags are never merged into or proposed;
merged names come back from automatic sources as the target. A merge stays inside one kind of tags: a universe tag
never becomes a character. Made-up names only."""

import json

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app import jobs, migrations, settings_store
from app.db import session_scope
from app.models import Base, Comic, IgnoredTag, Tag, TagMerge, TagMergeProposal, utcnow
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
    (a universe tag) + "Glowbug"; comic 3: "Peter Plank (Webslinger)" (character) only."""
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


def test_the_kind_a_merge_is_about(libs, monkeypatch):  # noqa: F811
    """One name in use as a universe tag AND a character: the kind has to be said, the other one stays."""
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids, _ = _setup(libs, "Two")
    with session_scope() as db:
        c = db.get(Comic, ids[2])
        c.tags.append(_tag(db, "character", "two slinger"))
    before = _snapshot(ids)
    with session_scope() as db:
        with pytest.raises(ValueError, match="different kinds"):
            tag_merge.merge(db, "Twoslinger", ["two slinger"])
        db.rollback()
    for kind, left in (("character", "tag"), ("tag", "character")):
        with session_scope() as db:
            out = tag_merge.merge(db, "Twoslinger", ["two slinger"], of_kind=kind)
            c = db.get(Comic, ids[2])
            assert {t.kind for t in c.tags if t.name == "Twoslinger"} == {kind}
            assert {t.kind for t in c.tags if t.name == "two slinger"} == {left}
        with session_scope() as db:
            tag_merge.undo(db, out["merge_id"])
        assert _snapshot(ids) == before


def test_merged_names_belong_to_one_kind(libs):  # noqa: F811
    """The list of merged names: per kind; an entry of an older version (no kind) counts for every kind until a merge
    of the kind says otherwise; a merge the other way round ends the first one's entry."""
    ids, _ = _setup(libs, "Kin")
    with session_scope() as db:
        settings_store.set_setting(db, tag_merge.ALIASES, {"kin old": "Kinslinger"})
        assert tag_merge.aliases(db) == tag_merge.aliases(db, "character") == {"kin old": "Kinslinger"}
        first = tag_merge.merge(db, "Kinslinger", ["Kin-Slinger"], sidecars_now=False)
        assert tag_merge.aliases(db, "character") == {"kin old": "Kinslinger", "kin-slinger": "Kinslinger"}
        assert tag_merge.aliases(db) == {"kin old": "Kinslinger"}
        second = tag_merge.merge(db, "Kin-Slinger", ["Kinslinger"], sidecars_now=False)
        assert tag_merge.aliases(db, "character") == {"kin old": "Kin-Slinger", "kinslinger": "Kin-Slinger"}
        assert tag_merge.aliases(db) == {"kin old": "Kinslinger"}  # a universe of that name was not merged
        c = db.get(Comic, ids[3])
        set_tags(db, c, {"character": ["Kin-Slinger"], "team": ["Kin Old"]})
        assert {(t.kind, t.name) for t in c.tags} >= {("character", "Kin-Slinger"), ("team", "Kinslinger")}
        for merge in (second, first):
            tag_merge.undo(db, merge["merge_id"], sidecars_now=False)
        assert tag_merge.aliases(db, "character") == {"kin old": "Kinslinger"}
        db.rollback()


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
        # a universe tag among characters: refused, nothing changes
        res = admin.post("/api/tags/merge", json={
            "target": "Webslinger", "members": ["Web-Slinger", "web slinger", "Peter Plank (Webslinger)"]},
            headers=H)
        assert res.status_code == 400 and res.json()["detail"] == tag_merge.MIXED
        assert _snapshot(ids) == before
        res = admin.post("/api/tags/merge", json={
            "target": "Webslinger", "members": ["Web-Slinger", "Peter Plank (Webslinger)"]}, headers=H)
        assert res.status_code == 200, res.text
        out = res.json()
        assert out["target"] == "Webslinger" and out["comics"] == 2  # comic 0 had only the target
        assert queued[-1] == [ids[1], ids[3]]
        with session_scope() as db:
            for cid in (ids[0], ids[1], ids[3]):
                names = _names(db.get(Comic, cid))
                assert "Webslinger" in names
                assert not names & {"Web-Slinger", "Peter Plank (Webslinger)"}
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
            assert [t.kind for t in c.tags if t.name == "Webslinger"] == ["character"]
            applied = []
            set_tags(db, c, {"character": ["Web-Slinger"]}, manual=True, applied=applied)  # 0.38: by hand too
            assert "Web-Slinger" not in _names(c)
            assert applied == [{"from": "Web-Slinger", "to": "Webslinger"}]  # the UI says so
            set_tags(db, c, {"tag": ["Web-Slinger"]}, manual=True)  # the merge was about characters
            assert [t.kind for t in c.tags if t.name == "Web-Slinger"] == ["tag"]
            db.rollback()
        log = admin.get("/api/tags/merges").json()
        assert log["items"][0]["id"] == out["merge_id"] and log["items"][0]["undone_at"] is None
        older = admin.get("/api/tags/merges", params={"before": out["merge_id"]}).json()  # "Show older"
        assert older["total"] == log["total"] and older["items"] == log["items"][1:]
        res = admin.post(f"/api/tags/merges/{out['merge_id']}/undo", headers=H)
        assert res.status_code == 200, res.text
        assert sorted(queued[-1]) == [ids[1], ids[3]]
        assert admin.post(f"/api/tags/merges/{out['merge_id']}/undo", headers=H).status_code == 400  # once only
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
    assert _snapshot(ids) == before  # exactly the tags each comic had, the target only where it was before
    side = json.loads(sidecar.sidecar_path(paths[3]).read_text())["tags"]
    assert "Peter Plank (Webslinger)" in side["character"] and "Webslinger" not in side["character"]
    with session_scope() as db:
        assert "web-slinger" not in tag_merge.aliases(db, "character")  # the alias went with the undo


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


def test_undo_leaves_a_new_comic_under_an_old_id_alone(libs, monkeypatch):  # noqa: F811
    """A comic deleted since the merge: the next file may have its id, and never had the member tags."""
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids, _ = _setup(libs, "Reuse")
    before = _snapshot(ids)
    with session_scope() as db:
        out = tag_merge.merge(db, "Reuse Hero", ["Reuseslinger", "Reuse-Slinger"], by="owner")
        merge_id, (gone, stays) = out["merge_id"], out["comic_ids"]
        old = db.get(Comic, gone)
        path, library_id = old.path, old.library_id
        db.delete(old)
    with session_scope() as db:
        db.add(Comic(id=gone, path=path + ".new", library_id=library_id, file_name="Quiet Harbour 001.cbz",
                     file_ext=".cbz", added_at=utcnow()))
    with session_scope() as db:
        assert tag_merge.undo(db, merge_id)["comic_ids"] == [stays]
    after = _snapshot([gone, stays])
    assert after[gone] == [] and after[stays] == before[stays]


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
        with pytest.raises(ValueError, match="Nothing to merge"):  # that name is a universe tag, no character
            tag_merge.merge(db, "Ignslinger", ["ign slinger"], of_kind="character")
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

    def of_kind(kind):
        with session_scope() as db:
            return [n for n, _ in tag_merge.inventory(db, kind)]

    monkeypatch.setattr(ai, "_send", send)
    with session_scope() as db:
        settings_store.set_setting(db, "ai_providers", MOCK)
    names = of_kind("character")
    pos = [names.index(n) for n in ("Job-Slinger", "Jobslinger")]
    assert max(pos) - min(pos) == 1  # folded order keeps them together
    assert "job slinger" not in names and "job slinger" in of_kind("tag")  # each kind on its own
    # several calls, with the look-alikes in ONE of them: where a batch of 3 is cut depends on how many tags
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
            assert members >= {"Job-Slinger"} and "job slinger" not in members
            assert rows[0].status == "pending" and rows[0].kind == "character"
        assert _snapshot(ids) == before  # the job changed no comic
        with session_scope() as db:
            listing = tag_merge.proposal_listing(db)
            mine = [p for p in listing if p["id"] == rows[0].id][0]
            assert mine["target"] == "Jobslinger" and all(m["comics"] >= 1 for m in mine["members"])
            assert mine["kind"] == "character"
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "ai_providers", [])


def test_accepting_a_proposal_marks_it(libs, monkeypatch):  # noqa: F811
    from app.main import app

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    ids, _ = _setup(libs, "Prop")
    with session_scope() as db:
        p = TagMergeProposal(kind="character", target="Propslinger", members_json=json.dumps(["Prop-Slinger"]), source="ai:mock")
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


def test_proposals_of_older_versions_get_their_kind(tmp_path):
    """The migration: a waiting proposal inside one kind stays with that kind, one that mixes kinds is withdrawn."""
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        comic = Comic(path="/nowhere/1.cbz", library_id=1, file_name="1.cbz", file_ext="cbz")
        comic.tags = [Tag(kind="character", name="Oldslinger"), Tag(kind="character", name="Old-Slinger"),
                      Tag(kind="tag", name="old slinger"), Tag(kind="character", name="Peter Plank (Oldslinger)")]
        db.add(comic)
        for notes, target, members, status in (
                ("one", "Oldslinger", ["Old-Slinger"], "pending"),
                ("new name", "Peter Plank", ["Old-Slinger", "Peter Plank (Oldslinger)"], "pending"),
                ("mixed", "Oldslinger", ["Old-Slinger", "old slinger"], "pending"),
                ("other kind", "Oldslinger", ["old slinger"], "pending"),
                ("gone", "Oldslinger", ["Old Nobody"], "pending"),
                ("decided", "Oldslinger", ["old slinger"], "applied")):
            db.add(TagMergeProposal(target=target, members_json=json.dumps(members), notes=notes, status=status))
        db.commit()
    with engine.begin() as conn:  # the schema of the older version
        conn.execute(text("ALTER TABLE tag_merge_proposals DROP COLUMN kind"))
        conn.execute(text("DROP INDEX ix_comic_tags_tag_id"))
    for _ in range(2):  # a later start changes nothing
        migrations.run(engine)
        with Session(engine) as db:
            assert {p.notes: (p.status, p.kind) for p in db.scalars(select(TagMergeProposal))} == {
                "one": ("pending", "character"), "new name": ("pending", "character"), "mixed": ("withdrawn", "tag"),
                "other kind": ("withdrawn", "tag"), "gone": ("withdrawn", "tag"), "decided": ("applied", "tag")}
        with engine.begin() as conn:  # the items of a tag: found by an index
            plan = conn.execute(text("EXPLAIN QUERY PLAN SELECT comic_id FROM comic_tags WHERE tag_id = 1")).all()
            assert "ix_comic_tags_tag_id" in str(plan)
    engine.dispose()
