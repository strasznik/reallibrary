"""0.27: a file moving from a Books library to Comics, Manga or Artbooks is no "book" any more:
its format becomes the one detection gives (issue / TPB by the page-count rule, artbook in Artbooks), unless
the user chose a comic format. The complement of 0.26's "a file going to Books is a book at once"."""

import pytest
from sqlalchemy import select

from app.api import comics as comics_api
from app.db import session_scope
from app.models import Comic, Library
from app.services import organizer
from app.services.library import lock, locked_fields
from tests.test_file_safety_0_26 import H, _admin, _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True, scope="module")
def _leave_no_former_books():
    """The moved books keep their real authors from the file; other modules' one-time passes count every comic
    with an author outside manga in the shared database, so these are marked as edited by hand afterwards."""
    yield
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.file_name.like("%back%"))):
            lock(comic, "creators")


SHORT = ("issue", "one_shot")  # a one-page PDF: detection's page-count rule (one-shot when Books kept no number)


def _comics(db) -> Library:
    return db.scalar(select(Library).where(Library.name == "Comics"))


def _artbooks(db, libs) -> Library:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == "artbook"))
    if lib is None:
        lib = Library(name="Artbooks", path=str(libs / "Artbooks"), kind="artbook", sort_order=4)
        db.add(lib)
        db.flush()
    return lib


def _library_book(db, libs, name):  # noqa: F811
    books = _books_lib(db, libs)
    comic = import_file(db, _pdf(libs / "Books" / name / f"{name}.pdf"))
    assert comic.library_id == books.id and comic.format == "book"
    return comic


def test_choosing_comics_in_the_dump_drops_the_book_format(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        item = organizer.propose(db, import_file(db, _pdf(libs / "Dump" / "Backfit Saga 001.pdf")))
        organizer.update_item(db, item, {"library_id": books.id}, propagate=False)
        assert item.format == "book"
        organizer.update_item(db, item, {"library_id": _comics(db).id}, propagate=False)
        assert item.format == "issue"  # one page, numbered: what detection says
        organizer.update_item(db, item, {"format": "tpb"}, propagate=False)  # a manually chosen comic format stays
        organizer.update_item(db, item, {"library_id": _comics(db).id}, propagate=False)
        assert item.format == "tpb"
        db.rollback()


def test_move_to_library_gives_a_book_a_comic_format(libs):  # noqa: F811
    with session_scope() as db:
        comic = _library_book(db, libs, "Moveback 001")
        lock(comic, "format")  # the user once chose "book" in Books: no comic format
        organizer.move_to_library(db, comic, _comics(db))
        assert comic.format in SHORT and "format" not in locked_fields(comic)
        db.commit()


def test_an_artbook_library_keeps_the_book_format(libs):  # noqa: F811
    """0.28: Artbooks hold the format "book" only, like Books."""
    with session_scope() as db:
        comic = _library_book(db, libs, "Artback Sketches")
        organizer.move_to_library(db, comic, _artbooks(db, libs))
        assert comic.format == "book"
        db.commit()


def test_the_editor_moves_a_book_into_comics_as_a_comic(libs):  # noqa: F811
    with session_scope() as db:
        comic_id = _library_book(db, libs, "Editback 002").id
        comics_id = _comics(db).id
        db.commit()
    client = _admin()
    try:
        res = client.patch(f"/api/comics/{comic_id}", json={"library_id": comics_id}, headers=H)
        assert res.status_code == 428, res.text  # 0.28: a book leaves Books only when the user confirms it
        res = client.patch(f"/api/comics/{comic_id}", json={"library_id": comics_id, "confirm_not_book": True},
                           headers=H)
        assert res.status_code == 200, res.text
        assert res.json()["format"] in SHORT
    finally:
        client.__exit__(None, None, None)


def test_bulk_edit_never_leaves_a_book_in_comics(libs):  # noqa: F811
    """0.28: "book" set in bulk on a comic in Comics files it in the Books library (never a book in Comics); a
    comic format is refused there afterwards (Books hold only books)."""
    from fastapi import HTTPException

    with session_scope() as db:
        _books_lib(db, libs)
        comic = import_file(db, _pdf(libs / "Comics" / "Bulkback" / "Bulkback 003.pdf"))
        db.commit()
        comic_id = comic.id
    with session_scope() as db:
        comics_api.bulk_edit(comics_api.BulkEdit(comic_ids=[comic_id], format="book"), db=db, user=None)
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert comic.format == "book" and comic.library.kind == "book"
        assert (libs / "Books" / "Bulkback" / "Bulkback 003.pdf").is_file()
    with session_scope() as db, pytest.raises(HTTPException) as err:
        comics_api.bulk_edit(comics_api.BulkEdit(comic_ids=[comic_id], format="tpb"), db=db, user=None)
    assert err.value.status_code == 400
    with session_scope() as db:
        assert db.get(Comic, comic_id).format == "book"
