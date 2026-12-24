"""The corrections kind "lost_universes" (services/tag_corrections.py): a universe tag an older merge turned into a
character comes back, the merge and its Undo keep working. Famous public names and invented ones only."""

import json
from dataclasses import replace

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, IgnoredTag, Tag, TagMerge, TagMergeEntry, TagSuggestion, comic_tags
from app.services import corrections, tag_corrections, tag_merge
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def no_comicinfo(monkeypatch):
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)


KIND = corrections.KINDS["lost_universes"]


def _tag(db, kind, name) -> Tag:
    tag = db.scalar(select(Tag).where(Tag.kind == kind, Tag.name == name))
    if tag is None:
        tag = Tag(kind=kind, name=name)
        db.add(tag)
        db.flush()
    return tag


def _old_merge(db, comic: Comic, member: str, target: str, kind="character", source=None, undone=None) -> TagMerge:
    """A merge as an older version did it: the tag ``member`` of the comic became ``target`` of another kind."""
    row = TagMerge(target=target, target_kind=kind, target_created=False, members_json=json.dumps([member]), comics=1,
                   by="owner", aliases_json="{}", undone_at=undone)
    db.add(row)
    db.flush()
    db.add(TagMergeEntry(merge_id=row.id, comic_id=comic.id, kind="tag", name=member, had_target=False, source=source))
    comic.tags = [t for t in comic.tags if t.kind != "tag" or t.name != member] + [_tag(db, kind, target)]
    db.flush()
    return row


def _comics(db, folder, n):
    return [import_file(db, make_cbz(folder / f"{folder.name} {i:03d}.cbz")) for i in range(1, n + 1)]


def _mine(db, comic) -> list[corrections.Fix]:
    return [f for f in KIND.propose(db) if f.entity_id == comic.id]


def _tags(comic, kind="tag"):
    return sorted(t.name for t in comic.tags if t.kind == kind)


def _bare(db, folder, n=1):
    """Comics of a series without automatic tags."""
    comics = _comics(db, folder, n)
    for c in comics:
        c.tags = []
    db.flush()
    return comics


def test_a_lost_universe_comes_back(libs):  # noqa: F811
    with session_scope() as db:
        named, other = (_bare(db, libs / "Comics" / name)[0] for name in ("Doctor Strange", "Qorvax Nights"))
        for c in (named, other):
            _old_merge(db, c, "doctor-strange", "Doctor Strange")
        for c, sure, reason in ((named, True, tag_corrections.BY_SERIES), (other, False, tag_corrections.BY_LOG)):
            [fix] = _mine(db, c)
            assert (fix.entity, fix.old, fix.new) == ("comic", {"tags": []}, {"tags": ["doctor-strange"]})
            assert (fix.sure, fix.reason) == (sure, reason)
            assert KIND.current(db, fix) == fix.old
            kept = KIND.apply(db, fix)
            json.dumps(kept)
            assert KIND.current(db, fix) == fix.new
            assert _tags(c, "character") == ["Doctor Strange"]  # the character stays
            assert not _mine(db, c)  # done: not proposed again
            KIND.undo(db, replace(fix, kept=kept))
            db.expire_all()
            assert KIND.current(db, fix) == fix.old and _tags(c, "character") == ["Doctor Strange"]
        assert db.scalar(select(Tag).where(Tag.kind == "tag", Tag.name == "doctor-strange")) is None  # made for it
        db.rollback()


def test_who_added_the_tag(libs):  # noqa: F811
    """The link keeps the source of the merge log; an old log without one: a slug was the app's."""
    with session_scope() as db:
        for i, (member, source, expected) in enumerate((("moon-knight", None, "auto"), ("moon-knight", "manual", "manual"),
                                                        ("moon-knight", "auto", "auto"))):
            c = _bare(db, libs / "Comics" / f"Sourceful {i}")[0]
            _old_merge(db, c, member, "Moon Knight", source=source)
            [fix] = _mine(db, c)
            KIND.apply(db, fix)
            assert db.scalar(select(comic_tags.c.source).join(Tag, Tag.id == comic_tags.c.tag_id).where(
                comic_tags.c.comic_id == c.id, Tag.kind == "tag")) == expected
        db.rollback()


def test_what_is_left_alone(libs):  # noqa: F811
    from app.models import utcnow

    with session_scope() as db:
        comics = _bare(db, libs / "Comics" / "Velmora Watch", 8)
        locked, again, plain, dismissed, undone, missing, two, arc = comics
        for c in (locked, again, dismissed, missing):
            _old_merge(db, c, "doctor-strange", "Doctor Strange")
        locked.locked_fields_json = json.dumps(["default_tags"])
        again.tags.append(_tag(db, "tag", "Doctor Strange"))
        _old_merge(db, plain, "velmora-lantern", "Velmora Lantern")  # a slug of no universe: a detail
        db.add(TagSuggestion(tag_name="Doctor Strange", tag_key="doctorstrange", comic_id=dismissed.id,
                             status="dismissed"))
        _old_merge(db, undone, "doctor-strange", "Doctor Strange", undone=utcnow())
        missing.missing = True
        _old_merge(db, two, "gunslinger-spawn", "Gunslinger Spawn")
        _old_merge(db, two, "spawn", "Spawn")
        tag_merge_same = _old_merge(db, arc, "doctor-strange", "Doctor Strange", kind="tag")
        assert tag_merge_same.target_kind == "tag"  # a universe re-spelled: nothing is lost
        db.flush()
        for c in (locked, again, plain, dismissed, undone, missing, arc):
            assert not _mine(db, c)
        [fix] = _mine(db, two)
        assert fix.new == {"tags": ["spawn"]}  # one universe, one tag
        db.add(IgnoredTag(key="spawn", name="Spawn"))  # deleted on the Tags page
        db.flush()
        assert not _mine(db, two)
        db.rollback()


def test_the_merge_can_still_be_undone(libs):  # noqa: F811
    with session_scope() as db:
        first, second = _bare(db, libs / "Comics" / "Undoing Tales", 2)
        merges = [_old_merge(db, c, "moon-knight", "Moon Knight") for c in (first, second)]
        [fix] = _mine(db, first)
        kept = KIND.apply(db, fix)
        tag_merge.undo(db, merges[0].id, sidecars_now=False)  # after the correction: the tag once, no character
        db.expire_all()
        assert (_tags(first), _tags(first, "character")) == (["moon-knight"], [])
        with pytest.raises(ValueError, match="undone since"):  # the tag is the merge's undo now
            KIND.undo(db, replace(fix, kept=kept))
        [fix] = _mine(db, second)
        tag_merge.undo(db, merges[1].id, sidecars_now=False)  # before it: nothing left to give back
        assert not _mine(db, second)
        with pytest.raises(ValueError, match="undone since"):
            KIND.apply(db, fix)
        db.rollback()
