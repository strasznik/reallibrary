"""Who put a tag on an item (``comic_tags.source``, services/tag_links.py): the user's own tags never count towards
``universe_tags.MAX_AUTO_TAGS`` and are never trimmed; automatic ones are counted and trimmed. The manual paths, the
automatic paths, merges and their undo, the sidecar, the one-time guess of the migration and "Tidy tags". Made-up names
("Qx8 ...") next to public universes of the shared list."""

import json

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app import migrations
from app.db import session_scope
from app.models import (
    Base,
    Comic,
    Library,
    Tag,
    TagCleanupRun,
    TagMerge,
    TagMergeEntry,
    TagSuggestion,
    comic_tags,
)
from app.services import sidecar, tag_links, tag_merge, universe_cleanup
from app.services.filename_parser import ascii_key, series_key
from app.services.library import assign_series, save_sidecar, set_tags
from app.services.tag_links import AUTO, MANUAL
from app.services.tags import add_to
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_universe_cleanup import Ctx


def _sources(db, comic) -> dict[str, str]:
    """{tag name: source} of the comic's tags (kind "tag")."""
    db.flush()
    return dict(db.execute(select(Tag.name, comic_tags.c.source).join(comic_tags, comic_tags.c.tag_id == Tag.id)
                           .where(comic_tags.c.comic_id == comic.id, Tag.kind == "tag")).all())


# --- the paths ---------------------------------------------------------------------------------------------------------

def test_the_limit_counts_only_automatic_tags(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        c = Comic(path=str(libs / "Comics" / "x" / "qx8-limit.cbz"), library_id=lib.id, file_name="qx8-limit.cbz",
                  file_ext="cbz", series_name="Daredevil", title="Thor and Venom")
        db.add(c)
        db.flush()
        # three tags of the user's own first (the item editor): they do not take the automatic places
        set_tags(db, c, {"tag": ["Qx8 One", "Qx8 Two", "qx8-three"]}, manual=True)
        set_tags(db, c, {"tag": ["Hulk", "Batman", "Venom", "Thor", "Superman"]})  # ComicInfo.xml <Tags>
        assign_series(db, c, lib)  # the series' universe, when the item is filed
        assert _sources(db, c) == {"Qx8 One": MANUAL, "Qx8 Two": MANUAL, "qx8-three": MANUAL,
                                   "Daredevil": AUTO, "Thor": AUTO, "Venom": AUTO}
        assert tag_links.auto_count(db, c) == 3
        set_tags(db, c, {"tag": ["Hulk"]})  # full: nothing more from an automatic source
        assert "Hulk" not in _sources(db, c)
        db.rollback()


def test_the_users_paths_make_a_tag_theirs_and_automatic_paths_never_take_it_back(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, make_cbz(libs / "Comics" / "Hellboy" / "Hellboy 801.cbz"))
        b = import_file(db, make_cbz(libs / "Comics" / "Hellboy" / "Hellboy 802.cbz"))
        assert _sources(db, a) == {"Hellboy": AUTO}  # the series name's universe
        # the item editor: every tag of the saved list is the user's, also the one the app added
        set_tags(db, a, {"tag": ["Hellboy", "Qx8 Pick"]}, manual=True)
        assert _sources(db, a) == {"Hellboy": MANUAL, "Qx8 Pick": MANUAL}
        tag_merge.add_tag(db, a, "tag", "Hellboy", same_kind=True, source=AUTO)  # an automatic source: no downgrade
        set_tags(db, a, {"tag": ["Hellboy"]})
        assert _sources(db, a)["Hellboy"] == MANUAL
        # a tag page's "add to": the comic carries it already (automatic): it becomes the user's
        add_to(db, "Hellboy", [b.id])
        assert _sources(db, b) == {"Hellboy": MANUAL}
        db.rollback()


def test_a_merge_keeps_each_links_source_and_its_undo_puts_them_back(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        made = []
        for n in range(3):
            c = Comic(path=str(libs / "Comics" / "x" / f"qx8-merge-{n}.cbz"), library_id=lib.id,
                      file_name=f"qx8-merge-{n}.cbz", file_ext="cbz", series_name="Qx8 Merge", tags_defaulted=True)
            db.add(c)
            made.append(c)
        db.flush()
        auto, mine, both = made
        tag_merge.add_tag(db, auto, "tag", "qx8-hero", source=AUTO)
        tag_merge.add_tag(db, mine, "tag", "qx8-hero")
        tag_merge.add_tag(db, both, "tag", "qx8-hero", source=AUTO)
        tag_merge.add_tag(db, both, "tag", "qx8 heroes")  # the user's spelling on the same comic
        out = tag_merge.merge(db, "Qx8 Hero", ["qx8-hero", "qx8 heroes"], by="admin", kind="tag")
        assert _sources(db, auto) == {"Qx8 Hero": AUTO}
        assert _sources(db, mine) == {"Qx8 Hero": MANUAL}
        assert _sources(db, both) == {"Qx8 Hero": MANUAL}  # the user's when any merged link was
        tag_merge.undo(db, out["merge_id"])
        db.expire_all()
        assert _sources(db, auto) == {"qx8-hero": AUTO} and _sources(db, mine) == {"qx8-hero": MANUAL}
        assert _sources(db, both) == {"qx8-hero": AUTO, "qx8 heroes": MANUAL}
        db.rollback()


# --- the sidecar ---------------------------------------------------------------------------------------------------

def _side(path, tags, **extra):
    data = {"schema": sidecar.SCHEMA, "file": path.name, "tags": {"tag": tags}, **extra}
    sidecar.sidecar_path(path).write_text(json.dumps(data), encoding="utf-8")


def test_the_sidecar_records_the_automatic_tags(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Hellboy" / "Hellboy 803.cbz")
    with session_scope() as db:
        c = import_file(db, path)
        tag_merge.add_tag(db, c, "tag", "Qx8 Side Pick")
        save_sidecar(db, c)
        written = sidecar.read(path)
        assert written["tags"]["tag"] == ["Hellboy", "Qx8 Side Pick"] and written["auto_tags"] == ["Hellboy"]
        # only the user's tags: the key is there, empty (a sidecar without it is one of an older version)
        set_tags(db, c, {"tag": ["Hellboy", "Qx8 Side Pick"]}, manual=True)
        save_sidecar(db, c)
        assert sidecar.read(path)["auto_tags"] == []
        db.rollback()


def test_a_new_file_takes_the_sources_from_its_sidecar(libs):  # noqa: F811
    folder = libs / "Comics" / "Qx8 Side"
    recorded = make_cbz(folder / "Qx8 Side 001.cbz")
    _side(recorded, ["Hellboy", "Qx8 Pick", "qx8-slug"], auto_tags=["Hellboy"])
    legacy = make_cbz(folder / "Qx8 Side 002.cbz")
    _side(legacy, ["Hellboy", "Qx8 Pick", "qx8-slug"])  # an older version: no record of who added them
    locked = make_cbz(folder / "Qx8 Side 003.cbz")
    _side(locked, ["Hellboy", "qx8-slug"], locked_fields=["default_tags"])
    with session_scope() as db:
        assert _sources(db, import_file(db, recorded)) == {"Hellboy": AUTO, "Qx8 Pick": MANUAL, "qx8-slug": MANUAL}
        # the guess of the migration: the user's own spelling is theirs, a universe and a slug are automatic
        assert _sources(db, import_file(db, legacy)) == {"Hellboy": AUTO, "Qx8 Pick": MANUAL, "qx8-slug": AUTO}
        # the user had edited this item's tags: all theirs
        assert _sources(db, import_file(db, locked)) == {"Hellboy": MANUAL, "qx8-slug": MANUAL}
        db.rollback()


def test_the_sidecar_record_wins_over_comicinfo_read_first(libs):  # noqa: F811
    """ComicInfo.xml is read before the sidecar: a universe both name comes in as automatic first, and the sidecar's
    record of the user's tag makes it theirs again (a rebuilt database keeps the user's tags as theirs)."""
    import zipfile

    path = make_cbz(libs / "Comics" / "Qx8 Info" / "Qx8 Info 001.cbz")
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("ComicInfo.xml", "<?xml version='1.0'?><ComicInfo><Series>Qx8 Info</Series><Number>1</Number>"
                                     "<Tags>Hellboy, Batman</Tags></ComicInfo>")
    _side(path, ["Batman", "Hellboy"], auto_tags=["Batman"])
    legacy = make_cbz(libs / "Comics" / "Qx8 Info" / "Qx8 Info 002.cbz")
    with zipfile.ZipFile(legacy, "a") as zf:
        zf.writestr("ComicInfo.xml", "<?xml version='1.0'?><ComicInfo><Series>Qx8 Info</Series><Number>2</Number>"
                                     "<Tags>Hellboy</Tags></ComicInfo>")
    _side(legacy, ["Hellboy"], locked_fields=["default_tags"])
    with session_scope() as db:
        assert _sources(db, import_file(db, path)) == {"Hellboy": MANUAL, "Batman": AUTO}
        # an older sidecar is no record: what an automatic source brought first stays automatic
        assert _sources(db, import_file(db, legacy)) == {"Hellboy": AUTO}
        db.rollback()


# --- the migration of a database of an older version ------------------------------------------------------------

def test_the_migration_guesses_who_added_each_tag(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        comics, books = Library(name="C", path="/c", kind="comic"), Library(name="B", path="/b", kind="book")
        db.add_all([comics, books])
        db.flush()

        def item(n, lib=comics, locks=()):
            c = Comic(id=n, path=f"/x/{n}.cbz", library_id=lib.id, file_name=f"{n}.cbz", file_ext="cbz",
                      locked_fields_json=json.dumps(list(locks)))
            db.add(c)
            return c

        def tag(name):
            t = db.scalar(select(Tag).where(Tag.kind == "tag", Tag.name == name))
            if t is None:
                t = Tag(kind="tag", name=name)
                db.add(t)
                db.flush()
            return t

        item(1, locks=["default_tags"]).tags = [tag("qx-slug"), tag("Spider-Man")]  # the user edited its tags
        item(2).tags = [tag("qx-accepted"), tag("qx-other")]
        db.add(TagSuggestion(tag_name="qx-accepted", tag_key=series_key("qx-accepted"), comic_id=2, status="accepted"))
        item(8, lib=books).tags = [tag("qx półka"), tag("qx łódka")]  # accepted under the key older versions made
        db.add(TagSuggestion(tag_name="qx półka", tag_key=ascii_key("qx półka"), comic_id=8, status="accepted"))
        db.add(TagSuggestion(tag_name="qx łódka", tag_key=ascii_key("qx łódka"), comic_id=8, status="rejected"))
        item(3).tags = [tag("qx merged")]  # put there by the user's merge
        item(4).tags = [tag("qx merged"), tag("qx tidied"), tag("qx kept")]  # the merge did not touch it
        item(5).tags = [tag("qx tidied"), tag("qx kept"), tag("qx arc")]  # "Tidy tags" merges, the app's own
        item(6).tags = [tag("Qx Own Pick"), tag("Spider-Man"), tag("HYBRID"), tag("peter Parker")]
        item(7, lib=books).tags = [tag("Qx Own Pick"), tag("Fantasy")]  # a book's subjects come from the book AI
        db.flush()

        def merge(target, members, by, comics_in):
            m = TagMerge(target=target, target_kind="tag", members_json=json.dumps(members), by=by)
            db.add(m)
            db.flush()
            for n in comics_in:
                db.add(TagMergeEntry(merge_id=m.id, comic_id=n, kind="tag", name=members[0]))
            return m.id

        merge("qx merged", ["qx-merged"], "admin", [3])
        tidied = merge("qx tidied", ["qx-tidied"], "admin", [5])
        kept = merge("qx kept", ["qx-kept"], "admin", [5])
        merge("qx arc", ["qx-arc"], "RealLibrary: story arc names", [5])
        db.add(TagCleanupRun(by="admin", options_json=json.dumps({"keep": ["qx-kept"]}),
                             merge_ids_json=json.dumps([tidied, kept])))
        db.commit()
    with engine.begin() as conn:  # the schema of the older version
        conn.execute(text("ALTER TABLE comic_tags DROP COLUMN source"))
        conn.execute(text("ALTER TABLE tag_merge_entries DROP COLUMN source"))
        conn.execute(text("ALTER TABLE tag_cleanup_changes DROP COLUMN source"))
    migrations.run(engine)
    with engine.begin() as conn:
        found = {(c, n): s for c, n, s in conn.execute(text(
            "SELECT ct.comic_id, t.name, ct.source FROM comic_tags ct JOIN tags t ON t.id = ct.tag_id")).all()}
    assert found == {
        (1, "qx-slug"): MANUAL, (1, "Spider-Man"): MANUAL,
        (2, "qx-accepted"): MANUAL, (2, "qx-other"): AUTO,
        (3, "qx merged"): MANUAL,
        (4, "qx merged"): AUTO, (4, "qx tidied"): AUTO, (4, "qx kept"): AUTO,
        (5, "qx tidied"): AUTO, (5, "qx kept"): MANUAL, (5, "qx arc"): AUTO,
        (6, "Qx Own Pick"): MANUAL, (6, "Spider-Man"): AUTO, (6, "HYBRID"): AUTO, (6, "peter Parker"): MANUAL,
        (7, "Qx Own Pick"): AUTO, (7, "Fantasy"): AUTO,
        (8, "qx półka"): MANUAL, (8, "qx łódka"): AUTO,
    }
    with engine.begin() as conn:
        assert tag_links.guess(conn, write=False) == {MANUAL: 8, AUTO: 11}
        conn.execute(text("UPDATE comic_tags SET source = 'auto' WHERE comic_id = 1"))
    migrations.run(engine)  # once only: a later start changes nothing
    with engine.begin() as conn:
        assert {s for (s,) in conn.execute(text("SELECT source FROM comic_tags WHERE comic_id = 1"))} == {AUTO}
    engine.dispose()


# --- "Tidy tags" ---------------------------------------------------------------------------------------------------

def test_tidy_tags_trims_only_automatic_tags(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'tidy.db'}")
    Base.metadata.create_all(engine)
    from app import settings_store

    with Session(engine) as db:
        settings_store.set_setting(db, "write_sidecars", False)
        lib = Library(name="Comics", path="/nowhere/Comics", kind="comic")
        db.add(lib)
        db.flush()
        tags = {}
        for name in ("batman", "superman", "wonder-woman", "flash", "aquaman", "qx-noir", "qx-mood", "qx-keep"):
            tags[name] = Tag(kind="tag", name=name)
        db.add_all(tags.values())
        db.flush()
        c = Comic(path="/nowhere/Comics/1.cbz", library_id=lib.id, file_name="1.cbz", file_ext="cbz",
                  series_name="Qx8 Crowd", tags_defaulted=True)
        c.tags = list(tags.values())
        db.add(c)
        db.flush()
        # five automatic universes (slugs), two lower-case names the user typed, one automatic name to keep
        tag_links.mark(db, c, [tags[n] for n in ("batman", "superman", "wonder-woman", "flash", "aquaman", "qx-keep")],
                       AUTO)
        db.commit()
        before = _sources(db, c)
        plan = universe_cleanup.make_plan(db, universe_cleanup.Options(keep=["qx-keep"]))
        assert sorted(n for _, n in plan.trims) == ["Superman", "Wonder Woman"]  # 3 automatic left: by name
        assert plan.after_names[c.id] == {"Aquaman", "Batman", "Flash", "qx-noir", "qx-mood", "Qx Keep"}
        ctx = Ctx()
        universe_cleanup.run(db, ctx, {"by": "admin", "keep": ["qx-keep"]})
        assert not ctx.failed, ctx.failed
        db.expire_all()
        # the user's own never count and stay; the name they ticked to keep is theirs from now on
        assert _sources(db, c) == {"Aquaman": AUTO, "Batman": AUTO, "Flash": AUTO, "qx-noir": MANUAL,
                                   "qx-mood": MANUAL, "Qx Keep": MANUAL}
        assert not universe_cleanup.make_plan(db).trims
        universe_cleanup.undo(db, Ctx(), {"run_id": db.scalar(select(TagCleanupRun.id))})
        db.expire_all()
        assert _sources(db, c) == before
    engine.dispose()
