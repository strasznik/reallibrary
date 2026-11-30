"""1.3 follow-ups of "tags are universes": automatic tags only for new items, at most ``MAX_AUTO_TAGS`` of them (the
most relevant first), the Tags page acting on tags only, genres the user edits and the AI's book themes as genres.
Made-up names ("Qx2 ...") next to public universes of the shared list."""

import json

from sqlalchemy import create_engine, select, text

from app.db import session_scope
from app.models import Base, Comic, Library, Series, Tag, TagSuggestion
from app.services import book_types, scanner, tag_links, universe_tags
from app.services.library import assign_series, save_sidecar, set_tags, tag_series_universe
from app.services.universe_tags import MAX_AUTO_TAGS, rank
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _tags(comic, kind="tag"):
    return {t.name for t in comic.tags if t.kind == kind}


def _row(db, kind, name):
    tag = db.scalar(select(Tag).where(Tag.kind == kind, Tag.name == name))
    if tag is None:
        tag = Tag(kind=kind, name=name)
        db.add(tag)
        db.flush()
    return tag


# --- the ranking and the limit ---------------------------------------------------------------------------------------

def test_rank_puts_the_series_first_then_the_title_then_agreement():
    assert MAX_AUTO_TAGS == 3
    sources = [["Venom", "Hulk", "Thor"], ["Thor", "Batman"]]
    # no hint: two sources agree on Thor, then the order of the sources
    assert rank(sources) == ["Thor", "Venom", "Hulk", "Batman"]
    # the series' own universe first, then a universe named in the title
    assert rank(sources, series=["Batman"], title="Hulk smash") == ["Batman", "Hulk", "Thor", "Venom"]
    # one spelling per universe (compared as the list compares names), the first one seen kept
    assert rank([["The Flash", "flash"], ["Flash"]]) == ["The Flash"]
    assert rank([]) == [] and rank([[]], series=["Hulk"]) == []


def test_automatic_sources_stop_at_the_limit_and_keep_room_for_the_series(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        c = Comic(path=str(libs / "Comics" / "x" / "qx2.cbz"), library_id=lib.id, file_name="qx2.cbz",
                  file_ext="cbz", series_name="Daredevil", title="Thor and Venom")
        db.add(c)
        db.flush()
        assert not c.tags_defaulted  # a new item
        # ComicInfo.xml names five universes: the series' own (Daredevil) keeps its place for the default tags,
        # the title's ones come next; the others are left out
        set_tags(db, c, {"tag": ["Hulk", "Batman", "Venom", "Thor", "Superman"]})
        assert _tags(c) == {"Thor", "Venom"}
        assign_series(db, c, lib)
        assert _tags(c) == {"Daredevil", "Thor", "Venom"} and c.tags_defaulted
        # full: nothing more from an automatic source, the user's own edit adds any number
        set_tags(db, c, {"tag": ["Hulk"]})
        assert "Hulk" not in _tags(c)
        set_tags(db, c, {"tag": ["Hulk", "Qx2 Mine"]}, manual=True)
        assert len(_tags(c)) == 5
        db.rollback()


def test_an_existing_item_gets_no_default_tags_from_a_scan(libs):  # noqa: F811
    path = make_cbz(libs / "Comics" / "Hellboy" / "Hellboy 001.cbz")
    with session_scope() as db:
        c = import_file(db, path)
        assert _tags(c) == {"Hellboy"} and c.tags_defaulted
        c.tags = []  # e.g. an Undo of "Tidy tags" took it away (and rewrote the sidecar)
        db.flush()
        save_sidecar(db, c)
        db.commit()
        cid = c.id
    with session_scope() as db:
        c = db.get(Comic, cid)
        lib = c.library
        scanner.process_file(db, lib, path, path.stat(), force=True)  # a forced rescan
        assign_series(db, c, lib)  # an edit, a restore, a ComicVine match
        db.commit()
        assert _tags(db.get(Comic, cid)) == set()


def test_a_dump_item_gets_its_default_tags_when_it_is_filed(libs):  # noqa: F811
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
        c = Comic(path=str(libs / "Dump" / "qx2-dump.cbz"), library_id=dump.id, file_name="qx2-dump.cbz",
                  file_ext="cbz", series_name="Qx2 Unknown")
        db.add(c)
        db.flush()
        assign_series(db, c, dump)
        assert not c.tags_defaulted and _tags(c) == set()
        c.series_name = "Daredevil"  # the user named the series in the Dump
        c.library_id, c.library = comics_lib.id, comics_lib
        assign_series(db, c, comics_lib)
        assert c.tags_defaulted and _tags(c) == {"Daredevil"}
        db.rollback()


def test_the_migration_marks_old_items_except_the_dump(tmp_path):
    from app import migrations

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    from sqlalchemy.orm import Session

    with Session(engine) as session:
        managed, dump = Library(name="C", path="/c", kind="comic"), Library(name="D", path="/d", kind="comic",
                                                                             is_dump=True)
        session.add_all([managed, dump])
        session.flush()
        session.add_all([Comic(id=1, path="/c/1.cbz", library_id=managed.id, file_name="1.cbz", file_ext="cbz"),
                         Comic(id=2, path="/d/2.cbz", library_id=dump.id, file_name="2.cbz", file_ext="cbz")])
        session.commit()
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE comics DROP COLUMN tags_defaulted"))
    migrations.run(engine)
    with engine.begin() as conn:
        rows = dict(conn.execute(text("SELECT id, tags_defaulted FROM comics")).all())
    assert rows == {1: 1, 2: 0}
    migrations.run(engine)  # idempotent
    engine.dispose()


def test_a_book_gets_its_universe_tag_when_the_universe_is_set(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books F", path=str(libs / "Books F"), kind="book")
            db.add(lib)
            db.flush()
        s = Series(library_id=lib.id, name="Qx2 Cycle", key="qx2cycle")
        db.add(s)
        db.flush()
        books = [Comic(path=str(libs / "Books F" / f"qx2-{n}.epub"), library_id=lib.id, file_name=f"qx2-{n}.epub",
                       file_ext="epub", format="book", series_id=s.id, series_name="Qx2 Cycle", tags_defaulted=True)
                 for n in range(4)]
        db.add_all(books)
        db.flush()
        books[1].locked_fields_json = json.dumps(["tags"])  # the user's own tags: never touched
        books[2].tags = [_row(db, "tag", f"Qx2 Auto {n}") for n in range(3)]  # three automatic tags: no room
        tag_links.mark(db, books[2], books[2].tags, tag_links.AUTO)
        books[3].tags = [_row(db, "tag", f"Qx2 Own {n}") for n in range(3)]  # the user's own tags do not count
        s.universe = "Dune"
        db.flush()
        assert tag_series_universe(db, s) == [books[0], books[3]]
        assert _tags(books[0]) == {"Dune"} and _tags(books[1]) == set() and "Dune" not in _tags(books[2])
        assert "Dune" in _tags(books[3]) and tag_links.auto_names(db, books[3]) == ["Dune"]
        # a new book of that series gets it when it is filed
        new = Comic(path=str(libs / "Books F" / "qx2-new.epub"), library_id=lib.id, file_name="qx2-new.epub",
                    file_ext="epub", format="book", series_name="Qx2 Cycle")
        db.add(new)
        db.flush()
        assign_series(db, new, lib)
        assert new.series_id == s.id and _tags(new) == {"Dune"}
        db.rollback()


# --- the Tags page acts on tags only -------------------------------------------------------------------------------

def test_rename_and_remove_on_the_tags_page_leave_the_character(libs):  # noqa: F811
    from app.services import tag_merge
    from app.services.tags import remove_from

    with session_scope() as db:
        a = import_file(db, make_cbz(libs / "Comics" / "Qx2 Ren" / "Qx2 Ren 001.cbz"))
        b = import_file(db, make_cbz(libs / "Comics" / "Qx2 Ren" / "Qx2 Ren 002.cbz"))
        a.tags = [_row(db, "tag", "qx2hero"), _row(db, "character", "Qx2hero")]
        b.tags = [_row(db, "tag", "QX2HERO"), _row(db, "character", "Qx2hero")]
        db.flush()
        tag_merge.merge(db, "Qx2 Hero", ["qx2hero"], by="tester", of_kind="tag", new_aliases=False)  # the Tags page
        db.flush()
        for c in (a, b):  # every spelling of the tag renamed, the character as it was
            assert _tags(c) == {"Qx2 Hero"} and _tags(c, "character") == {"Qx2hero"}
        # a ComicVine match after the rename brings the character as it is (the rename made no alias for every kind)
        from app.services.tag_merge import aliases

        assert "qx2hero" not in aliases(db)
        b.tags = [t for t in b.tags if t.kind != "character"]
        set_tags(db, b, {"character": ["Qx2hero"]})
        assert _tags(b, "character") == {"Qx2hero"} and _tags(b) == {"Qx2 Hero"}
        out = remove_from(db, "Qx2hero", [a.id], kind="tag")
        assert out["removed"] == 0  # the page of tags lists no tag of that name any more
        remove_from(db, "Qx2 Hero", [a.id], kind="tag")
        assert _tags(a) == set() and _tags(a, "character") == {"Qx2hero"}
        db.rollback()


def test_the_tag_page_lists_tags_unless_details_are_asked_for(libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client  # noqa: F401

    with session_scope() as db:
        a = import_file(db, make_cbz(libs / "Comics" / "Qx2 List" / "Qx2 List 001.cbz"))
        b = import_file(db, make_cbz(libs / "Comics" / "Qx2 List" / "Qx2 List 002.cbz"))
        a.tags = [_row(db, "tag", "Qx2zap")]
        b.tags = [_row(db, "character", "Qx2zap")]
        db.commit()
        ids = {a.id, b.id}
    admin = _client(app, "qx2-admin", admin=True)
    try:
        only = admin.get("/api/comics?tag=Qx2zap&tag_kind=tag").json()
        every = admin.get("/api/comics?tag=Qx2zap").json()
        assert {c["id"] for c in only["items"]} == {a.id}
        assert {c["id"] for c in every["items"]} == ids
    finally:
        admin.__exit__(None, None, None)


def test_a_tag_added_on_the_tag_page_counts_as_the_users(libs):  # noqa: F811
    from app.services.filename_parser import series_key
    from app.services.tags import add_to

    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Qx2 Add" / "Qx2 Add 001.cbz"))
        add_to(db, "Batman", [c.id])
        sug = db.scalar(select(TagSuggestion).where(TagSuggestion.comic_id == c.id,
                                                    TagSuggestion.tag_key == series_key("Batman")))
        assert sug is not None and sug.status == "accepted" and sug.source == "owner"
        db.rollback()


# --- genres -----------------------------------------------------------------------------------------------------------

def test_genres_are_edited_in_the_item_editor_and_kept(libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Qx2 Genre" / "Qx2 Genre 001.cbz"))
        c.tags = [_row(db, "genre", "Horror"), _row(db, "tag", "Hellboy")]
        db.commit()
        cid = c.id
    admin = _client(app, "qx2-genre", admin=True)
    try:
        res = admin.patch(f"/api/comics/{cid}", json={"genres": ["Noir", " ", "Crime"]}, headers=H)
        assert res.status_code == 200, res.text
        assert sorted(res.json()["tags"]["genre"]) == ["Crime", "Noir"]
    finally:
        admin.__exit__(None, None, None)
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert _tags(c, "genre") == {"Crime", "Noir"} and _tags(c) == {"Hellboy"}  # the tags stay
        assert "genres" in json.loads(c.locked_fields_json)
        set_tags(db, c, {"genre": ["Horror"]})  # ComicInfo.xml / ComicVine: the user's genres stay as they are
        assert _tags(c, "genre") == {"Crime", "Noir"}
        db.rollback()


def test_book_themes_from_the_ai_are_genres(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books G", path=str(libs / "Books G"), kind="book")
            db.add(lib)
            db.flush()
        book = Comic(path=str(libs / "Books G" / "qx2.epub"), library_id=lib.id, file_name="qx2.epub",
                     file_ext="epub", format="book", series_name="Qx2 Book")
        db.add(book)
        db.flush()
        assert book_types.wants(book, [])[1]
        added = book_types.add_ai_tags(db, book, ["fantasy", "Qx2 Theme"], vocab={}, ignored=set(), table={})
        assert added == ["Fantasy", "Qx2 Theme"]
        assert _tags(book, "genre") == {"Fantasy", "Qx2 Theme"} and _tags(book) == set()
        assert not book_types.wants(book, [])[1]  # has its themes: not asked again
        # a book of an older version with its themes as tags is not asked again either; a universe tag is no theme
        old = Comic(path=str(libs / "Books G" / "qx2-old.epub"), library_id=lib.id, file_name="qx2-old.epub",
                    file_ext="epub", format="book", series_name="Qx2 Old")
        old.tags = [_row(db, "tag", "Dune")]
        db.add(old)
        db.flush()
        assert book_types.wants(old, [])[1]
        old.tags.append(_row(db, "tag", "Qx2 Old Theme"))
        assert not book_types.wants(old, [])[1]
        # the user's own genres: the AI adds none
        book.locked_fields_json = json.dumps(["genres"])
        assert book_types.add_ai_tags(db, book, ["Horror"], vocab={}, ignored=set(), table={}) == []
        db.rollback()


def test_the_universe_list_has_no_name_a_universe_shares():
    # general franchises named by a plain word count only as a whole name ("The Crow" is no crow)
    assert universe_tags.find("The Crow") == ["The Crow"] and universe_tags.find("A crow at night") == []
    assert universe_tags.find("The Mask (1991)") == ["The Mask"] and universe_tags.find("Mask of Zorro") == ["Zorro"]
    assert universe_tags.find("The Boys: Example Story") == ["The Boys"]
    assert universe_tags.canonical("peter Parker") == "Spider-Man"
