"""0.62: on the Tags page a tag can be renamed (a typo fixed, through the logged merge with Undo) and several
ticked tags deleted at once (one cleanup job, each like the single delete). Made-up names only."""

import json
from contextlib import contextmanager

from sqlalchemy import select

from app import jobs, locks
from app.db import session_scope
from app.jobs import JobContext
from app.models import Comic, IgnoredTag, Job, Tag
from app.services import tag_merge, tags
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _tag(db, kind, name, cv_id=None) -> Tag:
    tag = db.scalar(select(Tag).where(Tag.kind == kind, Tag.name == name))
    if tag is None:
        tag = Tag(kind=kind, name=name, cv_id=cv_id)
        db.add(tag)
        db.flush()
    return tag


class _Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **_):
        pass

    def fail_item(self, item_id, error):
        self.failed.append((item_id, error))

    def yield_point(self, *_, **__):
        pass


def test_rename_fixes_a_typo_and_a_case(libs):  # noqa: F811
    folder = libs / "Comics" / "Zq Typo"
    with session_scope() as db:
        a = import_file(db, make_cbz(folder / "Zq Typo 001.cbz"))
        b = import_file(db, make_cbz(folder / "Zq Typo 002.cbz"))
        a.tags.append(_tag(db, "tag", "Zqspidr-Man"))
        b.tags.append(_tag(db, "tag", "zqspider-man"))
        db.flush()
        tag_merge.merge(db, "Zqspider-Man", ["Zqspidr-Man"], by="tester")  # the typo into a new spelling
        db.commit()
        names = {t.name for t in db.get(Comic, a.id).tags if t.name.lower().startswith("zqsp")}
        assert names == {"Zqspider-Man"}
        # the other spelling of the same name (case only) came along: one tag, one spelling
        assert {t.name for t in db.get(Comic, b.id).tags if t.name.lower().startswith("zqsp")} == {"Zqspider-Man"}
        c = import_file(db, make_cbz(folder / "Zq Typo 003.cbz"))
        c.tags.append(_tag(db, "tag", "zqcase only"))
        db.commit()
        tag_merge.merge(db, "Zqcase Only", ["zqcase only"], by="tester")  # a case-only rename of a lone tag
        db.commit()
        assert {t.name for t in db.get(Comic, c.id).tags if t.name.lower().startswith("zqcase")} == {"Zqcase Only"}


def test_delete_many_deletes_tags_and_ignores_them(libs):  # noqa: F811
    folder = libs / "Comics" / "Zq Bulk"
    with session_scope() as db:
        c = import_file(db, make_cbz(folder / "Zq Bulk 001.cbz"))
        c.tags += [_tag(db, "tag", "Zqnoise"), _tag(db, "character", "Zqhero", 9123), _tag(db, "tag", "Zqkeep")]
        db.commit()
        cid = c.id
        ctx = _Ctx()
        tags.run_delete_many(db, ctx, {"names": ["Zqnoise", "Zqnoise ", "Zqhero"], "by": "tester"})
        db.commit()
        # 1.3: a tag is deleted, a ComicVine character of a name is never (it is no tag: "gone" for the delete)
        assert [name for name, _ in ctx.failed] == ["Zqhero"]
        assert {t.name for t in db.get(Comic, cid).tags if t.name.startswith("Zq")} == {"Zqkeep", "Zqhero"}
        ignored = {r.name for r in db.scalars(select(IgnoredTag).where(IgnoredTag.name.in_(["Zqnoise", "Zqhero"])))}
        assert ignored == {"Zqnoise"}


def test_delete_many_takes_an_older_queued_job(libs):  # noqa: F811
    folder = libs / "Comics" / "Zq Older"
    with session_scope() as db:
        c = import_file(db, make_cbz(folder / "Zq Older 001.cbz"))
        c.tags += [_tag(db, "tag", "Zqolder"), _tag(db, "tag", "Zqmerge")]
        db.commit()
        cid = c.id
        ctx = _Ctx()
        tags.run_delete_many(db, ctx, {"items": [{"name": "Zqolder", "action": "delete"},
                                                 {"name": "Zqmerge", "action": "merge", "target": "X"}]})
        db.commit()
        assert {t.name for t in db.get(Comic, cid).tags if t.name.startswith("Zq")} == {"Zqmerge"}


def test_delete_many_goes_on_after_a_stop_and_lets_an_accept_in_between(libs, monkeypatch):  # noqa: F811
    """A stop of the app ended it as "interrupted" (a retry then said "This tag is gone" for each name it had deleted),
    and the sidecars of all comics of a tag were written in one hold of the Dump lock."""
    folder = libs / "Comics" / "Zq Portions"
    with session_scope() as db:
        rows = [import_file(db, make_cbz(folder / f"Zq Portions 00{n}.cbz")) for n in (1, 2, 3)]
        for c in rows:
            c.tags += [_tag(db, "tag", "Zqwide"), _tag(db, "tag", "Zqnext")]
        db.commit()
        ids = {c.id for c in rows}
    holds: list[int] = []
    hold, write = locks.background_hold, tags.write_sidecars

    @contextmanager
    def counted():
        with hold():
            holds.append(0)
            yield

    def written(db, comics):
        holds[-1] += len(comics)
        write(db, comics)

    monkeypatch.setattr(locks, "background_hold", counted)
    monkeypatch.setattr(tags, "write_sidecars", written)
    monkeypatch.setattr(tags, "PORTION", 2, raising=False)
    monkeypatch.setattr(JobContext, "should_yield", lambda _ctx: bool(holds) and not again)
    again = False
    job_id = jobs.enqueue("tag_cleanup_apply", {"names": ["Zqwide", "Zqnext"]}, dedupe=False, by_owner=True)
    jobs._run(job_id)
    with session_scope() as db:
        assert db.get(Job, job_id).status == "queued"
        assert json.loads(db.get(Job, job_id).params_json)[jobs.REST_IDS] == ["Zqnext"]
    assert max(holds) == 2 and sum(holds) == 3
    again = True
    jobs._run(job_id)
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == "done" and job.message == "Tags deleted: 2 (6 comics changed)"
        assert not {t.name for i in ids for t in db.get(Comic, i).tags} & {"Zqwide", "Zqnext"}
