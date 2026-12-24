"""One genre under two names (services/genre_names.py): the shipped table, the library's own spelling for automatic
sources, the waiting merges of English and Polish names, the case doubles "Tidy tags" joins. Made-up genres ("Qx ...")
next to common ones."""

import json

import pytest
from sqlalchemy import select

from app import install_language
from app.models import Library, Tag, TagCleanupRun, TagMerge, TagMergeProposal
from app.services import data_lists, genre_names, tag_links, tag_merge, universe_cleanup
from app.services.library import set_tags
from app.services.tag_filter import fold
from tests.test_universe_cleanup import Ctx, _comic, _state, db  # noqa: F401 (the in-memory database of its own)


@pytest.fixture
def polish():
    before = install_language.current()
    install_language.set_current("pl")
    yield
    install_language.set_current(before)


@pytest.fixture
def books(db):  # noqa: F811
    lib = Library(name="Books", path="/nowhere/Books", kind="book")
    db.add(lib)
    db.flush()
    return lib


def _genres(db, comic) -> set[str]:  # noqa: F811
    return {name for kind, name in _state(db).get(comic.id, set()) if kind == "genre"}


# --- the table -------------------------------------------------------------------------------------------------------

def test_the_table_knows_the_starter_genres():
    table = data_lists.shipped("genre_names")
    english, polish = (json.loads((data_lists.DATA_DIR / f"book_tags_{lang}.json").read_text())["items"]
                       for lang in ("en", "pl"))
    assert len(english) == len(polish)
    for en, pl in zip(english, polish):
        if fold(en) != fold(pl):  # "Fantasy" is one word in both
            assert table.index[fold(en)] == table.index[fold(pl)], (en, pl)
    assert genre_names.known("Self-Help") and genre_names.known("self help") and not genre_names.known("Qx Genre")


@pytest.mark.parametrize("genres,message", [
    ([], "must be a list of genres"),
    ([{"en": ["History"]}], "genre 1 needs its names in each language"),
    ([{"en": ["History"], "pl": []}], "genre 1 needs its names"),
    ([{"en": ["History"], "pl": ["Historia"]}, {"en": ["Past"], "pl": ["historia"]}], "a name of two genres"),
])
def test_a_broken_table_is_refused(genres, message):
    with pytest.raises(genre_names.TableError, match=message):
        genre_names.parse(genres)


# --- names that differ only in case ----------------------------------------------------------------------------------

@pytest.mark.parametrize("rows,best", [
    ([("travel", 9), ("Travel", 1)], "Travel"),  # written like a name before the slug
    ([("TRAVEL", 9), ("Travel", 1)], "Travel"),
    ([("Media Tie-in", 3), ("Media Tie-In", 11)], "Media Tie-In"),  # else the most used
    ([("travel", 2)], "travel"),
])
def test_best_spelling(rows, best):
    assert genre_names.best_spelling(rows) == best


def test_automatic_genres_take_the_spelling_of_the_library(db, books):  # noqa: F811
    _comic(db, books, "Qx One", [("genre", "Qx Sailing"), ("genre", "XML")])
    book = _comic(db, books, "Qx Two")
    set_tags(db, book, {"genre": ["qx sailing", "QX SAILING", "qx new genre", "xml"]}, replace=False)
    db.flush()
    assert _genres(db, book) == {"Qx Sailing", "XML", "qx new genre"}
    other = _comic(db, books, "Qx Three")
    set_tags(db, other, {"genre": ["qx sailing"]}, replace=False, manual=True)  # the user's edit: as typed
    db.flush()
    assert _genres(db, other) == {"qx sailing"}


# --- one genre in two languages --------------------------------------------------------------------------------------

def test_pairs_keep_the_name_of_the_install_language(db, books, polish):  # noqa: F811
    for tags in (["History"], ["History"], ["Historia"], ["Fantasy"], ["Qx Genre"], ["Sci-Fi"], ["Science fiction"]):
        _comic(db, books, "Qx Books", [("genre", t) for t in tags])
    _comic(db, books, "Qx Books", [("tag", "Biography"), ("genre", "Biografia")])  # a tag is no genre
    found = dict(genre_names.pairs(db))
    assert found["Historia"] == ["History"]
    assert not {"Biografia", "Biography", "Fantasy", "Qx Genre"} & (set(found) | {n for m in found.values() for n in m})
    install_language.set_current("en")
    assert dict(genre_names.pairs(db))["History"] == ["Historia"]


def test_the_user_decides_a_pair_once(db, books, polish):  # noqa: F811
    first = _comic(db, books, "Qx Books", [("genre", "History")])
    _comic(db, books, "Qx Books", [("genre", "Historia")])
    before = _state(db)
    assert genre_names.propose(db) == 1 and genre_names.propose(db) == 0  # waiting: not made twice
    assert _state(db) == before  # nothing merged
    row = db.scalar(select(TagMergeProposal))
    assert (row.kind, row.target, json.loads(row.members_json), row.source) == (
        "genre", "Historia", ["History"], genre_names.SOURCE)
    row.status = "rejected"
    assert genre_names.propose(db) == 0
    # a third name of the genre is new: the rejected one is not offered with it
    _comic(db, books, "Qx Books", [("genre", "Historical")])
    assert genre_names.known("Historical") is False or genre_names.propose(db) == 1

    db.delete(row)
    db.flush()
    genre_names.propose(db)
    row = db.scalar(select(TagMergeProposal))
    tag_merge.merge(db, row.target, json.loads(row.members_json), proposal_id=row.id, of_kind=row.kind)
    db.flush()
    assert _genres(db, first) == {"Historia"}


# --- "Tidy tags" -----------------------------------------------------------------------------------------------------

def test_tidy_joins_case_doubles_and_undo_brings_them_back(db, books, polish):  # noqa: F811
    named = _comic(db, books, "Qx Books", [("genre", "Qx Sailing")])
    lower = _comic(db, books, "Qx Books", [("genre", "qx sailing")])
    both = _comic(db, books, "Qx Books", [("genre", "qx sailing"), ("genre", "Qx Sailing")])
    moved = _comic(db, books, "Qx Books", [("tag", "qx sailing")])  # a subject that becomes a genre
    mine = _comic(db, books, "Qx Books", [("genre", "Qx cooking")], locked=["genres"])
    cooks = [_comic(db, books, "Qx Books", [("genre", "Qx Cooking")]) for _ in range(2)]
    _comic(db, books, "Qx Books", [("genre", "History")])
    _comic(db, books, "Qx Books", [("genre", "Historia")])
    db.commit()
    before = _state(db)

    plan = universe_cleanup.make_plan(db)
    assert [(d.name, d.targets, d.comics) for d in plan.genres] == [("qx sailing", ["Qx Sailing"], 2)]
    preview = universe_cleanup.preview(db)["genres"]
    assert (preview["tags"], preview["comics"]) == (1, 2)
    assert _state(db) == before

    ctx = Ctx()
    out = universe_cleanup.run(db, ctx, {"by": "admin"})
    assert not ctx.failed, ctx.failed
    assert "1 genres joined that differed only in case" in out and "1 genres under several names wait" in out
    assert all(_genres(db, c) == {"Qx Sailing"} for c in (named, lower, both, moved))
    assert _genres(db, mine) == {"Qx cooking"}  # the genres the user edited stay as written
    assert all(_genres(db, c) == {"Qx Cooking"} for c in cooks)
    assert db.scalar(select(Tag).where(Tag.name == "qx sailing")) is None
    assert not universe_cleanup.make_plan(db).genres  # a second run finds nothing
    assert db.scalar(select(TagMerge)).target_kind == "genre"
    # a merge of genres says nothing about a tag of that name: it is not taken for the user's own tag
    tag = _comic(db, books, "Qx Books", [("tag", "Qx Sailing")])
    db.commit()
    decision = next(d for d in universe_cleanup.make_plan(db).decisions if d.tag_id == tag.tags[0].id)
    assert (decision.action, decision.reason) == ("genre", "book_subject")
    db.delete(tag)
    db.commit()

    ctx = Ctx()
    universe_cleanup.undo(db, ctx, {"run_id": db.scalar(select(TagCleanupRun)).id})
    assert not ctx.failed, ctx.failed
    assert _state(db) == before


@pytest.mark.parametrize("tag,title,creators,reason", [
    ("the-qx-garden", "The Qx Garden: A Guide", {}, "junk"),  # the book's own title
    ("example-anna", "Qx Garden", {"writer": ["Anna Example"]}, "junk"),  # its author
    ("self-help", "Self-Help for Qx", {}, "book_subject"),  # a genre, also when a book is called so
    ("qx-gardening", "Qx Garden", {}, "book_subject"),
    ("garden", "Qx Garden", {}, "book_subject"),  # one word may be the subject
    ("Qx Garden", "Qx Garden", {}, "book_subject"),  # no slug
])
def test_slugs_of_the_books_own_title_are_no_subjects(db, books, tag, title, creators, reason):  # noqa: F811
    book = _comic(db, books, "Qx Books", [("tag", tag)])
    book.title, book.creators_json = title, json.dumps(creators)
    tag_links.mark(db, book, book.tags, tag_links.AUTO)
    db.commit()
    decision = next(d for d in universe_cleanup.make_plan(db).decisions if d.name == tag)
    assert decision.reason == reason
    if reason == "junk":  # one the user gave the book stays
        tag_links.mark(db, book, book.tags, tag_links.MANUAL)
        db.commit()
        decision = next(d for d in universe_cleanup.make_plan(db).decisions if d.name == tag)
        assert (decision.action, decision.reason) == ("keep", "user")


def test_a_title_slug_shared_with_another_book_is_a_subject(db, books):  # noqa: F811
    one, other = (_comic(db, books, "Qx Books", [("tag", "qx-garden")]) for _ in range(2))
    one.title, other.title = "The Qx Garden", "Something Else"
    db.commit()
    decision = next(d for d in universe_cleanup.make_plan(db).decisions if d.name == "qx-garden")
    assert decision.reason == "book_subject"
