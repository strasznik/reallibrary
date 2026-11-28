"""0.55: the book type is picked in the Dump (OrganizeItem.book_type, a Dump edit), kept through
proposal passes, set as the owner's (locked) type on accept into Books, also on the existing book a file joins as
another format; the frame AI may propose one from the list, never over the owner's pick. Made-up titles."""

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import AiFrameSuggestion, Comic, OrganizeItem
from app.services import ai_frames, book_files, book_types, organizer
from app.services.library import lock, locked_fields
from tests.test_file_safety_0_26 import H, _admin, _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

TYPES = ["Tech", "Mind", "Stories"]


@pytest.fixture(autouse=True)
def _types(libs):  # noqa: F811
    with session_scope() as db:
        settings_store.set_setting(db, "book_types", list(TYPES))
        settings_store.set_setting(db, "write_sidecars", True)
    yield
    with session_scope() as db:
        settings_store.set_setting(db, "book_types", list(TYPES))
        for comic in db.scalars(select(Comic).where(Comic.file_name.like("Zz055%"))):
            lock(comic, "creators")  # authors read from the files: not counted as unedited by other modules
            # the books stay in the shared Books library: their types would show in other modules' type lists and
            # filters (test_v0_53_book_types counted an "Tech" book of this module)
            comic.book_type = None


def _epub(path: Path, title: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return bookfiles.make_epub(path, title, ["A. Zz055"])


def _dump_book(db, libs, name: str, *, pdf: bool = False):  # noqa: F811
    books = _books_lib(db, libs)
    path = libs / "Dump" / f"{name}.{'pdf' if pdf else 'epub'}"
    comic = import_file(db, _pdf(path) if pdf else _epub(path, name))
    item = organizer.propose(db, comic)
    organizer.update_item(db, item, {"format": "book", "series": name, "library_id": books.id})
    db.flush()
    return books, comic, item


def test_dump_edit_stores_the_type_in_the_lists_spelling(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _books, _comic, item = _dump_book(db, libs, "Zz055 Edit Kernel")
        db.commit()
        item_id = item.id
    r = client.patch(f"/api/dump/items/{item_id}", json={"book_type": "tech"}, headers=H)
    assert r.status_code in (200, 202), r.text
    assert r.json()["book_type"] == "Tech" and "book_type" in r.json()["edited"]
    r = client.patch(f"/api/dump/items/{item_id}", json={"book_type": "Fantasy"}, headers=H)
    assert r.status_code == 400 and "Book types" in r.json()["detail"]  # only a name of the owner's list
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert item.book_type == "Tech"
        organizer.propose(db, item.comic)  # a proposal pass (the follow-up after an accept, the daily pass)
        organizer.propose(db, item.comic)
        assert item.book_type == "Tech" and "book_type" in organizer.edited_now(item)
        db.commit()
    r = client.patch(f"/api/dump/items/{item_id}", json={"book_type": ""}, headers=H)
    assert r.json()["book_type"] is None and "book_type" not in r.json()["edited"]  # no pick: as before 0.55


def test_frame_edit_sets_the_type_of_every_file(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _b, _c, one = _dump_book(db, libs, "Zz055 Frame One")
        _b, _c, two = _dump_book(db, libs, "Zz055 Frame Two")
        db.commit()
        ids = [one.id, two.id]
    r = client.patch("/api/dump/frame", json={"item_ids": ids, "changes": {"book_type": "stories"}}, headers=H)
    assert r.status_code == 200 and r.json()["edited"] == 2, r.text
    with session_scope() as db:
        assert [db.get(OrganizeItem, i).book_type for i in ids] == ["Stories", "Stories"]


def test_accept_sets_the_owners_type_locked(libs):  # noqa: F811
    with session_scope() as db:
        books, comic, item = _dump_book(db, libs, "Zz055 Accept Mind")
        organizer.update_item(db, item, {"book_type": "Mind"})
        organizer.apply_item(db, item)
        db.commit()
        assert comic.library_id == books.id and comic.book_type == "Mind"
        assert book_types.LOCK in locked_fields(comic)
        assert book_types.wants(comic, TYPES)[0] is False  # book_classify never asks the AI for its type
        side = json.loads(Path(comic.path + ".comicvine.json").read_text())
        assert side.get("book_type") == "Mind"


def test_accept_without_a_pick_is_as_before(libs):  # noqa: F811
    with session_scope() as db:
        _books, comic, item = _dump_book(db, libs, "Zz055 No Pick")
        organizer.apply_item(db, item)
        db.commit()
        assert comic.book_type is None and book_types.LOCK not in locked_fields(comic)
        assert book_types.wants(comic, TYPES)[0] is True  # the AI may classify it later


def test_a_format_joining_a_book_sets_the_type_on_the_book(libs):  # noqa: F811
    """Decision: the owner's pick goes to the book the file joins, also over the book's own type (he chose it
    explicitly for this book); a file without a pick leaves the book's type alone."""
    with session_scope() as db:
        books, epub, e_item = _dump_book(db, libs, "Zz055 Join")
        organizer.apply_item(db, e_item)
        db.commit()
        epub.book_type = "Tech"  # the book's own type (e.g. the AI's)
        db.flush()
        _b, pdf, p_item = _dump_book(db, libs, "Zz055 Join", pdf=True)
        organizer.update_item(db, p_item, {"book_type": "Mind"})
        organizer.apply_item(db, p_item)
        db.commit()
        assert Path(pdf.path).parent == Path(epub.path).parent and pdf.book_id == epub.id  # one book
        assert epub.book_type == "Mind" and book_types.LOCK in locked_fields(epub)
        assert pdf.book_type is None
        side = json.loads(Path(epub.path + ".comicvine.json").read_text())
        assert side.get("book_type") == "Mind"


def test_a_better_format_taking_the_books_place_keeps_its_type(libs):  # noqa: F811
    """A book that becomes another format of a book (here: an EPUB arrives next to a PDF book) gives the new main
    file its type and lock; before 0.55 the type stayed on the row that became a format."""
    with session_scope() as db:
        books, pdf, p_item = _dump_book(db, libs, "Zz055 Swap", pdf=True)
        organizer.apply_item(db, p_item)
        db.commit()
        book_types.set_by_owner(db, pdf, "Stories")
        db.flush()
        _b, epub, e_item = _dump_book(db, libs, "Zz055 Swap")
        organizer.apply_item(db, e_item)
        db.commit()
        book_files.regroup(db, books, Path(epub.path).parent)  # what the scan after the accept does
        db.commit()
        assert pdf.book_id == epub.id and epub.book_id is None
        assert epub.book_type == "Stories" and book_types.LOCK in locked_fields(epub)


def test_a_type_taken_off_the_list_meanwhile_is_dropped(libs):  # noqa: F811
    with session_scope() as db:
        _books, comic, item = _dump_book(db, libs, "Zz055 Gone Type")
        organizer.update_item(db, item, {"book_type": "Mind"})
        settings_store.set_setting(db, "book_types", ["Tech"])
        organizer.apply_item(db, item)
        db.commit()
        assert comic.book_type is None and book_types.LOCK not in locked_fields(comic)


# --- the frame AI ---------------------------------------------------------------------------------------------

def test_frame_ai_asks_for_a_type_only_for_books(libs):  # noqa: F811
    plain = ai_frames.schema(["tpb"])
    assert "book_type" not in plain["properties"]["files"]["items"]["properties"]
    with_types = ai_frames.schema(["book"], TYPES)["properties"]["files"]["items"]
    assert "book_type" in with_types["required"]
    assert with_types["properties"]["book_type"]["anyOf"][0]["enum"] == TYPES
    with session_scope() as db:
        _books, _comic, item = _dump_book(db, libs, "Zz055 Ctx")
        ctx = ai_frames.context(db, [(item, item.comic)])
        assert ctx["book_types"] == TYPES
        cleaned = ai_frames.clean(db, {"files": [{"id": item.id, "book_type": "mind"}]}, [(item, item.comic)],
                                  [], ["book"])
        assert cleaned["files"][str(item.id)]["book_type"] == "Mind"
        cleaned = ai_frames.clean(db, {"files": [{"id": item.id, "book_type": "Fantasy"}]}, [(item, item.comic)],
                                  [], ["book"])
        assert "book_type" not in cleaned["files"][str(item.id)]  # never a name off the list
        db.rollback()


def test_frame_ai_type_never_over_the_owners_pick(libs):  # noqa: F811
    with session_scope() as db:
        _b, _c, mine = _dump_book(db, libs, "Zz055 Ai Mine")
        _b, _c, free = _dump_book(db, libs, "Zz055 Ai Free")
        organizer.update_item(db, mine, {"book_type": "Tech"})
        row = AiFrameSuggestion(frame_key="zz055", item_ids_json=json.dumps([mine.id, free.id]), fingerprint="x",
                                status="ready", payload_json=json.dumps({"files": {
                                    str(mine.id): {"book_type": "Mind"}, str(free.id): {"book_type": "Mind"}}}))
        members = [(mine, mine.comic), (free, free.comic)]
        planned = ai_frames.changes_for(row, members, frame=True, file_ids={mine.id, free.id})
        assert mine.id not in planned and planned[free.id] == {organizer.BOOK_TYPE_AI: "Mind"}
        # applied as an edit (the auto-apply after the owner's click goes this way)
        organizer.update_item(db, free, planned[free.id], propagate=False)
        assert free.book_type == "Mind" and organizer.BOOK_TYPE_AI in organizer.edited_now(free)
        assert "book_type" not in organizer.edited_now(free)
        # an AI value arriving after the owner's pick (a stored edit applied late) changes nothing
        organizer.update_item(db, mine, {organizer.BOOK_TYPE_AI: "Mind"}, propagate=False)
        assert mine.book_type == "Tech" and organizer.BOOK_TYPE_AI not in organizer.edited_now(mine)
        # the owner's pick replaces the AI's and its marker
        organizer.update_item(db, free, {"book_type": "Stories"}, propagate=False)
        assert free.book_type == "Stories" and organizer.BOOK_TYPE_AI not in organizer.edited_now(free)
        # a proposal pass keeps both
        organizer.propose(db, free.comic)
        assert free.book_type == "Stories"
        db.rollback()


def test_frame_ai_type_on_accept_fills_only_an_empty_unlocked_type(libs):  # noqa: F811
    with session_scope() as db:
        _books, comic, item = _dump_book(db, libs, "Zz055 Ai Accept")
        organizer.update_item(db, item, {organizer.BOOK_TYPE_AI: "Tech"}, propagate=False)
        organizer.apply_item(db, item)
        db.commit()
        assert comic.book_type == "Tech" and book_types.LOCK not in locked_fields(comic)  # the AI's, not locked


def test_frame_ai_undo_puts_the_type_back(libs):  # noqa: F811
    with session_scope() as db:
        _b, _c, item = _dump_book(db, libs, "Zz055 Ai Undo")
        before_edited = sorted(organizer.edited_now(item))
        planned = {item.id: {organizer.BOOK_TYPE_AI: "Mind"}}
        auto = ai_frames.auto_record([(item, item.comic)], planned, [], "u")
        assert auto["before"][str(item.id)]["book_type"] is None
        organizer.update_item(db, item, planned[item.id], propagate=False)
        row = AiFrameSuggestion(frame_key="zz055u", item_ids_json=json.dumps([item.id]), fingerprint="x",
                                status="ready", payload_json=json.dumps({"files": {}, "_auto": auto}))
        db.add(row)
        db.flush()
        back, before = ai_frames.undo_auto_changes(db, row)
        assert back == {item.id: {organizer.BOOK_TYPE_AI: None}}
        organizer.update_item(db, item, back[item.id], propagate=False)
        assert item.book_type is None and sorted(organizer.edited_now(item)) == before_edited
        db.rollback()
