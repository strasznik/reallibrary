"""0.62: on the Tags page a tag can be renamed (a typo fixed, through the logged merge with Undo) and several
ticked tags deleted at once (one cleanup job, each like the single delete). Made-up names only."""

from sqlalchemy import select

from app.db import session_scope
from app.jobs import JobContext
from app.models import Comic, IgnoredTag, Tag
from app.services import tag_cleanup, tag_merge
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


def test_delete_many_deletes_owner_picked_tags_and_ignores_them(libs):  # noqa: F811
    folder = libs / "Comics" / "Zq Bulk"
    with session_scope() as db:
        c = import_file(db, make_cbz(folder / "Zq Bulk 001.cbz"))
        c.tags += [_tag(db, "tag", "Zqnoise"), _tag(db, "character", "Zqhero", 9123), _tag(db, "tag", "Zqkeep")]
        db.commit()
        cid = c.id
        items = [tag_cleanup.check_item({"name": n, "action": "delete", "owner_pick": True})
                 for n in ("Zqnoise", "Zqhero")]
        ctx = _Ctx()
        tag_cleanup.run_apply(db, ctx, {"items": items, "by": "tester"})
        db.commit()
        assert not ctx.failed
        assert {t.name for t in db.get(Comic, cid).tags if t.name.startswith("Zq")} == {"Zqkeep"}
        ignored = {r.name for r in db.scalars(select(IgnoredTag).where(IgnoredTag.name.in_(["Zqnoise", "Zqhero"])))}
        assert ignored == {"Zqnoise", "Zqhero"}


def test_proposals_still_never_touch_comicvine_tags(libs):  # noqa: F811
    folder = libs / "Comics" / "Zq Guard"
    with session_scope() as db:
        c = import_file(db, make_cbz(folder / "Zq Guard 001.cbz"))
        c.tags.append(_tag(db, "character", "Zqguarded", 9124))
        db.commit()
        ctx = _Ctx()
        tag_cleanup.run_apply(db, ctx, {"items": [tag_cleanup.check_item({"name": "Zqguarded", "action": "delete"})],
                                        "by": "tester"})
        db.commit()
        assert ctx.failed and "never changed" in ctx.failed[0][1]
