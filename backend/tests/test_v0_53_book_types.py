"""0.53: book types from the configured list (services/book_types.py), the AI's Polish tags for books
and the ``book_classify`` pass (services/book_classify.py). No AI is called: the questions are faked. Made-up titles."""

import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, IgnoredTag, Library, Tag, User
from app.services import ai, ai_fill, book_classify, book_types, data_lists, sidecar
from app.services.library import lock, locked_fields

TYPES = ["Tech", "Mind", "Stories"]
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture: the shared libraries exist first)


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item, error):
        self.failed.append((item, error))


@pytest.fixture
def books(libs, tmp_path):  # noqa: F811
    """A Books library with three made-up books (files exist so sidecars can be written); cleaned up after."""
    ids = []
    with session_scope() as db:
        settings_store.set_setting(db, "book_types", list(TYPES))
        settings_store.set_setting(db, "write_sidecars", True)
        if db.scalar(select(User).limit(1)) is None:
            db.add(User(username="u", password_hash="x", is_admin=True))
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books", path=str(tmp_path / "Books"), kind="book", sort_order=3)
            db.add(lib)
            db.flush()
        for i, title in enumerate(("Zorvex Kernel Hacking", "Glimmer Mind", "Pell of Ashvale")):
            path = tmp_path / f"zz053 {title}.epub"
            path.write_bytes(b"x")
            c = Comic(path=str(path), library_id=lib.id, file_name=path.name, file_ext=".epub", format="book",
                      series_name=title, title=title, meta_status="ai")
            db.add(c)
            db.flush()
            ids.append(c.id)
    yield ids
    with session_scope() as db:
        for cid in ids:
            c = db.get(Comic, cid)
            if c is not None:
                c.tags = []
                db.delete(c)
        db.execute(delete(Tag).where(Tag.name.like("Zz053%")))
        db.execute(delete(IgnoredTag).where(IgnoredTag.name.like("Zz053%")))
        settings_store.set_setting(db, "book_types", list(TYPES))


def test_pick_ignores_case_and_diacritics():
    assert book_types.pick(["Powieść", "Poradnik"], "powieść") == "Powieść"
    assert book_types.pick(["Książka kucharska"], "KSIAZKA  kucharska") == "Książka kucharska"
    assert book_types.pick(TYPES, "Inne") is None and book_types.pick(TYPES, None) is None


def test_default_list_is_the_shipped_one_of_the_install_language():
    # the test install is English (an install's stored list is never replaced); TYPES is set by these tests
    assert settings_store._defaults()["book_types"] == list(data_lists.shipped("book_types_en"))
    assert "book_types" not in settings_store.OLD_DEFAULTS  # no install-specific list in the code
    assert "book_types" not in settings_store.PUBLIC_KEYS  # own endpoints: a rename changes books


def test_list_add_rename_delete_order(books):
    with session_scope() as db:
        with pytest.raises(ValueError):
            book_types.add_type(db, "tech")  # on the list already
        book_types.add_type(db, "Poradnik")
        b0, b1 = db.get(Comic, books[0]), db.get(Comic, books[1])
        b0.book_type, b1.book_type = "Tech", "Mind"
        db.flush()
        changed = book_types.rename_type(db, "Tech", "Technology")
        assert [c.id for c in changed] == [b0.id] and b0.book_type == "Technology"
        assert book_types.type_list(db) == ["Technology", "Mind", "Stories", "Poradnik"]
        with pytest.raises(book_types.TypeInUse) as err:
            book_types.delete_type(db, "Mind")
        assert err.value.books == 1
        book_types.delete_type(db, "Mind", move_to="Poradnik")
        assert b1.book_type == "Poradnik" and "Mind" not in book_types.type_list(db)
        book_types.delete_type(db, "Poradnik", clear=True)
        assert b1.book_type is None
        assert book_types.reorder(db, ["Stories", "Technology"]) == ["Stories", "Technology"]
        with pytest.raises(ValueError):
            book_types.reorder(db, ["Stories"])
        listing = book_types.listing(db)
        assert [t["name"] for t in listing["types"]] == ["Stories", "Technology"]
        assert next(t for t in listing["types"] if t["name"] == "Technology")["books"] == 1


def test_owner_type_locks_and_the_ai_never_overwrites(books):
    with session_scope() as db:
        book = db.get(Comic, books[0])
        book_types.set_by_owner(db, book, "mind")
        assert book.book_type == "Mind" and "book_type" in locked_fields(book)
        with pytest.raises(ValueError):
            book_types.set_by_owner(db, book, "Inne")  # never a name off the list
        assert book_types.apply_ai_type(book, "Tech", TYPES) is None and book.book_type == "Mind"
        other = db.get(Comic, books[1])
        assert book_types.apply_ai_type(other, "Inne", TYPES) is None and other.book_type is None  # nothing fits
        assert book_types.apply_ai_type(other, "tech", TYPES) == "Tech"


def test_ai_fill_answer_sets_type_and_marks_tags(books):
    with session_scope() as db:
        book = db.get(Comic, books[0])
        filled = ai_fill.apply_book(book, {"confidence": 0.9, "book_type": "Tech", "tags": ["Linux"]}, "p1")
        assert "book_type" in filled and "tags" in filled and book.book_type == "Tech"
        locked = db.get(Comic, books[1])
        lock(locked, "book_type", "genres")  # 1.3: the AI's themes are genres: the user's genres keep it out
        filled = ai_fill.apply_book(locked, {"confidence": 0.9, "book_type": "Tech", "tags": ["Linux"]}, "p1")
        assert "book_type" not in filled and "tags" not in filled and locked.book_type is None


def test_ai_tags_polish_existing_spelling_ignored_and_at_most_five(books):
    with session_scope() as db:
        db.add(Tag(kind="tag", name="Zz053 Literatura faktu"))
        db.add(IgnoredTag(key="zz053 kryminał", name="Zz053 Kryminał"))
        db.flush()
        book = db.get(Comic, books[0])
        owner = Tag(kind="genre", name="Zz053 Moje")
        book.tags.append(owner)
        db.flush()
        added = book_types.add_ai_tags(db, book, ["zz053 literatura-FAKTU", "Zz053 Kryminal", "zz053 linux",
                                                 "zz053 a", "zz053 b", "zz053 c", "zz053 d", "zz053 e",
                                                 "HYBRID", 7])
        # the existing spelling, the deleted one skipped (diacritics too), the first letter upper case, 4 + the
        # owner's own = 5 genres (1.3: the AI's themes are genres); the owner's genre stays
        assert added == ["Zz053 Literatura faktu", "Zz053 linux", "Zz053 a", "Zz053 b"]
        assert owner in book.tags and len([t for t in book.tags if t.kind == "genre"]) == 5
        assert not any(t.kind == "tag" and t.name.startswith("Zz053 l") for t in book.tags)
        lock(db.get(Comic, books[1]), "genres")
        assert book_types.add_ai_tags(db, db.get(Comic, books[1]), ["Zz053 X"]) == []


def test_book_prompt_offers_only_the_owners_types(books, monkeypatch):
    seen = {}

    def fake(settings, prompt, cover, system, schema, plan):
        seen.update(prompt=prompt, schema=schema)
        return {"title": "Zorvex Kernel Hacking", "book_type": "Tech", "tags": ["Linux"], "confidence": 0.8}

    monkeypatch.setattr(ai, "_ask_web", fake)
    monkeypatch.setattr(ai, "_cover_jpeg", lambda comic: None)
    with session_scope() as db:
        out = ai.suggest({"ai_provider": "local"}, db.get(Comic, books[0]))
    assert out["book_type"] == "Tech"
    assert '"book_types": [' in seen["prompt"] and "Stories" in seen["prompt"]
    assert seen["schema"]["properties"]["book_type"]["anyOf"][0]["enum"] == TYPES
    assert "book_type" in seen["schema"]["required"]
    assert "in English" in ai.book_prompt()  # the shared test database is an English install (book_tags.py)
    assert book_types.ORDER_RULE in seen["prompt"]  # the list's order is the owner's preference


def test_sidecar_keeps_the_type(books):
    with session_scope() as db:
        book = db.get(Comic, books[2])
        book.book_type = "Stories"
        data = sidecar.build(book, "book")
        assert data["book_type"] == "Stories"
        assert book_types.sidecar_value(data, TYPES) == "Stories"
        assert book_types.sidecar_value({"book_type": "Gone"}, TYPES) is None
        book.book_type = None
        assert "book_type" not in sidecar.build(book, "book")


def test_editor_bulk_and_filters(books, monkeypatch):
    from app.api.comics import BulkEdit, ComicEdit, _bulk_edit, _edit_comic
    from app.api.library import list_comics, list_series

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    with session_scope() as db:
        user = db.scalar(select(User))
        out = _edit_comic(books[0], ComicEdit(book_type="tech"), db, user, [])
        assert out["book_type"] == "Tech" and "book_type" in out["locked_fields"]
        with pytest.raises(HTTPException) as err:
            _edit_comic(books[1], ComicEdit(book_type="Inne"), db, user, [])
        assert err.value.status_code == 400
        db.rollback()
        _bulk_edit(BulkEdit(comic_ids=books[1:], book_type="Mind"), db, user, [])
        assert {db.get(Comic, i).book_type for i in books[1:]} == {"Mind"}
        lib_id = db.get(Comic, books[0]).library_id
        got = list_comics(library_id=lib_id, book_type="Mind", limit=500, db=db, user=user)
        assert {c["id"] for c in got["items"]} >= set(books[1:]) and books[0] not in {c["id"] for c in got["items"]}
        series = list_series(library_id=lib_id, book_type="Tech", db=db, user=user)
        assert [s["name"] for s in series] == ["Zorvex Kernel Hacking"]
        _bulk_edit(BulkEdit(comic_ids=books[1:2], book_type=""), db, user, [])
        assert db.get(Comic, books[1]).book_type is None


def test_classify_pass_types_and_tags_each_book_once(books, monkeypatch):
    asked = []

    def fake_ask(settings, comic, types, in_use):
        asked.append(comic.id)
        if comic.id == books[0]:
            return {"book_type": "tech", "tags": ["Zz053 Programowanie"], "confidence": 0.9}
        if comic.id == books[1]:
            return {"book_type": "Inne", "tags": [], "confidence": 0.9}  # nothing on the list fits
        return {"book_type": "Tech", "tags": ["Zz053 Nope"], "confidence": 0.1}  # unsure: nothing written

    monkeypatch.setattr(book_classify, "ask", fake_ask)
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    with session_scope() as db:
        others = list(db.scalars(book_classify.candidates_query().where(Comic.id.not_in(books))))
        for c in others:
            c.book_classified = True  # other tests' books are not this test's business
        db.flush()
        out = book_classify.run(db, Ctx())
    with session_scope() as db:
        rows = [db.get(Comic, i) for i in books]
        assert rows[0].book_type == "Tech" and "Zz053 Programowanie" in {t.name for t in rows[0].tags}
        assert rows[1].book_type is None and rows[2].book_type is None and not rows[2].tags
        assert all(r.book_classified for r in rows)
        assert "1 got a type" in out
        for c in others:
            db.get(Comic, c.id).book_classified = False
    asked.clear()
    with session_scope() as db:
        book_classify.run(db, Ctx())
    assert not set(asked) & set(books)  # asked once


def test_classify_steps_aside_when_paused(books, monkeypatch):
    monkeypatch.setattr(book_classify, "ask", lambda *a: pytest.fail("asked while paused"))
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    monkeypatch.setattr(jobs, "held_by_pause", lambda ctx: True)
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **k: queued.append(t))
    with session_scope() as db:
        out = book_classify.run(db, Ctx())
    assert out.startswith(jobs.PAUSED_BACKGROUND) and queued == ["book_classify"]
    assert "book_classify" in jobs.BACKGROUND_AI_JOBS and "book_classify" in jobs.AI_LANE
    assert "book_classify" in jobs.AUTO_RESUME and "book_classify" not in jobs.FILE_CHANGING


def test_scheduler_queues_only_when_due(books, monkeypatch):
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **k: queued.append(t) or 1)
    monkeypatch.setattr(ai_fill, "ai_available", lambda db: True)
    with session_scope() as db:
        settings_store.set_setting(db, book_classify.AT, 0)
    assert book_classify.queue_if_due(now=10_000) == 1 and queued == ["book_classify"]
    assert book_classify.queue_if_due(now=10_001) is None  # not again within EVERY
    monkeypatch.setattr(ai_fill, "ai_available", lambda db: False)
    with session_scope() as db:
        settings_store.set_setting(db, book_classify.AT, 0)
    assert book_classify.queue_if_due(now=20_000) is None  # the automatic AI fill is off


def test_api_type_list_endpoints(books, monkeypatch):
    from app.api import library as api

    with session_scope() as db:
        user = db.scalar(select(User))
        out = api.add_book_type(api.BookTypeIn(name="Poradnik"), db, user)
        assert [t["name"] for t in out["types"]][-1] == "Poradnik"
        db.get(Comic, books[0]).book_type = "Poradnik"
        db.commit()
        with pytest.raises(HTTPException) as err:
            api.delete_book_type(api.BookTypeDelete(name="Poradnik"), db, user)
        assert err.value.status_code == 409 and "1 books" in err.value.detail
        out = api.rename_book_type(api.BookTypeRename(old="Poradnik", new="Poradniki"), db, user)
        assert out["books_changed"] == 1
        assert json.loads(Path(db.get(Comic, books[0]).path + ".comicvine.json").read_text())["book_type"] == "Poradniki"
        api.delete_book_type(api.BookTypeDelete(name="Poradniki", clear=True), db, user)
        assert db.get(Comic, books[0]).book_type is None
