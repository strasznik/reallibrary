"""What the user and the lookups gave a book stays the book's, whichever of its files is the main one
(services/book_marks.py, book_files._succeed). Made-up names only."""

import json
import sys
from datetime import datetime, timedelta
from itertools import permutations
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.db import Base, session_scope
from app.models import (
    AudioLink,
    Audiobook,
    BookVersionChoice,
    Comic,
    Correction,
    DuplicateGroup,
    DuplicateMember,
    Favorite,
    Highlight,
    Library,
    QueueItem,
    ReadingStatus,
    ReadProgress,
    Series,
    Shelf,
    ShelfItem,
    SyncDocument,
    Tag,
    TagSuggestion,
    TrashItem,
    User,
    VideoCourse,
    VideoLink,
    comic_tags,
)
from app.services import book_files, book_marks, bulk_trash, crosspoint, duplicates, highlights, library, scanner, trash
from app.services.highlight_parsers import Entry
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

DAY = datetime(2024, 5, 1, 12)
MARKS = (ReadingStatus, ShelfItem, QueueItem, Favorite, Highlight, TagSuggestion)


@pytest.fixture(autouse=True)
def _clean(libs):  # noqa: F811
    """The books of this file leave the shared library's lists; their marks go."""
    yield
    with session_scope() as db:
        ids = select(Comic.id).where(Comic.file_name.like("Zm%"))
        for model in (*MARKS, ReadProgress):
            db.execute(delete(model).where(model.comic_id.in_(ids)))
        for model in (AudioLink, VideoLink):
            db.execute(delete(model).where(model.book_id.in_(ids)))
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Zm%"))):
            c.missing = True


def _user(db) -> User:
    return db.scalar(select(User).order_by(User.id))


def _scan(db, lib: Library, *names: str, title: str | None = None, folder: str = "Zm Writer",
          authors=("Zm Writer",)) -> list[Comic]:
    """Files of a book, read in this order."""
    rows = []
    for name in names:
        path = Path(lib.path) / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith((".epub", ".kepub")):
            bookfiles.make_epub(path, title or Path(name).stem, list(authors))
        elif name.endswith(".pdf"):
            bookfiles.make_text_pdf(path, [f"{name} " + bookfiles.LOREM] * 3, title=title or Path(name).stem)
        elif name.endswith(".fb2"):
            bookfiles.make_fb2(path, title or Path(name).stem, [("Zm", "Writer")])
        else:
            path.write_bytes(name.encode() * 20)
        rows.append(scanner.process_file(db, lib, path, path.stat()))
        db.flush()
    return rows


def _mark(db, comic: Comic, *, note: str = "a sentence to keep") -> None:
    """Everything a reader can say about a book."""
    user = _user(db)
    shelf = db.scalar(select(Shelf).where(Shelf.user_id == user.id, Shelf.name == "Zm shelf"))
    if shelf is None:
        shelf = Shelf(user_id=user.id, name="Zm shelf")
        db.add(shelf)
        db.flush()
    said = Entry(text=note, chapter="One")
    db.add_all([
        ReadingStatus(user_id=user.id, comic_id=comic.id, status="paused"),
        ShelfItem(shelf_id=shelf.id, comic_id=comic.id, added_at=DAY),
        QueueItem(user_id=user.id, kind="comic", comic_id=comic.id, position=3, added_at=DAY),
        Favorite(user_id=user.id, kind="comic", comic_id=comic.id, added_at=DAY),
        Highlight(user_id=user.id, comic_id=comic.id, book_title="Zm", text=note, source="koreader",
                  fingerprint=highlights.fingerprint(comic.id, "Zm", said)),
        TagSuggestion(tag_key="zm tag", tag_name="Zm Tag", comic_id=comic.id),
    ])
    db.flush()


def _marks(db, comic: Comic) -> set[str]:
    db.flush()
    return {m.__name__ for m in MARKS if db.scalar(select(m).where(m.comic_id == comic.id)) is not None}


ALL = {m.__name__ for m in MARKS}


def _edit(comic: Comic, **values) -> None:
    for name, value in values.items():
        setattr(comic, name, value)
    library.lock(comic, *values)


def _trash(db, comic: Comic) -> None:
    trash.move_to_trash(db, comic)
    db.flush()


def _restore(db, comic: Comic) -> None:
    trash.restore_item(db, db.scalar(select(TrashItem).where(TrashItem.comic_id == comic.id)))
    db.flush()


# --- whose is it ------------------------------------------------------------------------------------------------------

BOOKS = {
    # marks and links that say something about the book
    "reading_statuses.comic_id", "shelf_items.comic_id", "queue_items.comic_id", "favorites.comic_id",
    "highlights.comic_id", "audio_links.book_id", "video_links.book_id", "book_version_choices.book_id",
    "tag_suggestions.comic_id", "proposals.comic_id", "series.cover_comic_id", "duplicate_members.comic_id",
    "comic_tags.comic_id", "read_progress.comic_id", "book_authors.comic_id",
}
FILES = {
    # one file's own, or of comics only
    "book_version_choices.comic_id", "organize_items.comic_id", "trash_items.comic_id", "reading_days.comic_id",
    "comic_hashes.comic_id", "contents_texts.comic_id", "sync_documents.comic_id", "kosync_progress.comic_id",
    "story_dates.comic_id",
}


def test_every_table_that_names_an_item_has_been_decided():
    named = {f"{t.name}.{c.name}" for t in Base.metadata.sorted_tables for c in t.columns
             if any(fk.target_fullname == "comics.id" for fk in c.foreign_keys)}
    assert named - BOOKS - FILES == set(), "say in services/book_marks.py whose it is, then here"
    assert (BOOKS | FILES) - named == set()


# --- another main file ------------------------------------------------------------------------------------------------

def test_a_better_format_arrives(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (pdf,) = _scan(db, lib, "Zm Harbour.pdf")
        _mark(db, pdf)
        _edit(pdf, title="The Harbour Lights", series_name="Harbour", number="2")
        pdf.number_value = 2
        library.assign_series(db, pdf, lib, manual=True)
        pdf.summary = "Found in a catalogue"
        db.add(ReadProgress(user_id=_user(db).id, comic_id=pdf.id, page=2, completed=True, completed_at=DAY))
        db.flush()
        home = pdf.series_id

        (epub,) = _scan(db, lib, "Zm Harbour.epub", title="harbour.indd")
        assert (epub.book_id, pdf.book_id, pdf.file_role) == (None, epub.id, "format")
        assert _marks(db, epub) == ALL and _marks(db, pdf) == set()
        assert (epub.title, epub.series_name, epub.number, epub.number_value) == ("The Harbour Lights", "Harbour", "2", 2)
        assert epub.series_id == home and epub.summary == "Found in a catalogue"
        assert {"title", "series_name", "number"} <= library.locked_fields(epub)
        assert not {"title", "series_name", "number"} & library.locked_fields(pdf)
        done = db.get(ReadProgress, (_user(db).id, epub.id))
        assert done.completed and done.completed_at == DAY and done.page == 0
        assert db.get(ReadProgress, (_user(db).id, pdf.id)).page == 2  # the place in the PDF is the PDF's


def test_a_better_file_speaks_for_itself_where_the_user_said_nothing(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (pdf,) = _scan(db, lib, "Zm Orchard.pdf", title="Zm Orchard draft 7")
        pdf.isbn, pdf.year = "9788300000018", 1999
        (epub,) = _scan(db, lib, "Zm Orchard.epub", title="The Orchard")
        assert pdf.book_id == epub.id and epub.title == "The Orchard"
        assert (epub.isbn, epub.year) == ("9788300000018", 1999)  # the EPUB says nothing about them


def test_two_new_files_of_one_name_are_one_book_without_a_word_lost(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf, extras = _scan(db, lib, "Zm Twin.epub", "Zm Twin.pdf", "Zm Twin.zip")
        assert epub.book_id is None and pdf.book_id == extras.book_id == epub.id
        assert epub.book_undo_json is None and pdf.book_undo_json is None


def test_make_main_keeps_what_the_user_said_and_takes_the_rest_from_the_new_file(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf = _scan(db, lib, "Zm Mill.epub", "Zm Mill.pdf", title="Zm Mill")
        _mark(db, epub)
        _edit(epub, title="The Mill")
        epub.summary, pdf.summary = "of the EPUB", "of the PDF"
        epub.publisher_name = "Zm House"
        assert book_files.make_main(db, pdf) is epub
        assert _marks(db, pdf) == ALL and epub.book_id == pdf.id
        assert (pdf.title, pdf.summary, pdf.publisher_name) == ("The Mill", "of the PDF", "Zm House")
        assert library.locked_fields(pdf) == {"title", "book"} and library.locked_fields(epub) == {"book"}
        assert pdf.series_id is not None and epub.series_id is None
        book_files.make_main(db, epub)
        assert _marks(db, epub) == ALL and epub.title == "The Mill" and library.locked_fields(epub) == {"title", "book"}


def test_the_series_of_the_book_goes_along_with_its_place_in_the_lists(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf = _scan(db, lib, "Zm Ferry.epub", "Zm Ferry.pdf", title="Zm Ferry")
        pdf.series_name, pdf.number = "Zm Crossings", "4"  # what the PDF says of itself; the EPUB has no cycle
        db.add(Favorite(user_id=_user(db).id, kind="series", series_id=epub.series_id, added_at=DAY))
        db.flush()
        old = epub.series_id
        book_files.make_main(db, pdf)
        assert db.get(Series, pdf.series_id).name == "Zm Crossings" and db.get(Series, old, populate_existing=True) is None
        assert db.scalar(select(Favorite.series_id).where(Favorite.added_at == DAY, Favorite.kind == "series")) \
            == pdf.series_id


def test_the_ai_is_asked_about_the_new_main_file(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf = _scan(db, lib, "Zm Asked.epub", "Zm Asked.pdf")
        assert (epub.meta_status, pdf.meta_status) == ("ai_wait", "skipped")
        book_files.make_main(db, pdf)
        assert (epub.meta_status, pdf.meta_status) == ("skipped", "ai_wait")
        pdf.meta_status, pdf.meta_source = "ai", "ai"
        book_files.make_main(db, epub)
        assert (epub.meta_status, epub.meta_source) == ("ai", "ai")  # asked once per book


def test_tags_and_their_lock_go_along(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf = _scan(db, lib, "Zm Tagged.epub", "Zm Tagged.pdf")
        mine, found, other = (Tag(name=f"Zm {n}", kind="tag") for n in ("mine", "found", "other"))
        db.add_all([mine, found, other])
        db.flush()
        epub.tags, pdf.tags = [], [other]
        db.flush()
        db.execute(comic_tags.insert(), [{"comic_id": epub.id, "tag_id": mine.id, "source": "manual"},
                                         {"comic_id": epub.id, "tag_id": found.id, "source": "auto"}])
        db.expire_all()
        book_files.make_main(db, pdf)
        assert {t.name for t in pdf.tags} == {"Zm mine", "Zm other"}  # the user's own comes along
        library.lock(pdf, "tags")
        book_files.make_main(db, epub)
        assert {t.name for t in epub.tags} == {"Zm mine", "Zm other"} and "tags" in library.locked_fields(epub)
        assert dict(db.execute(select(comic_tags.c.tag_id, comic_tags.c.source).where(
            comic_tags.c.comic_id == epub.id)).all())[mine.id] == "manual"


# --- marks on both files ----------------------------------------------------------------------------------------------

def test_the_books_own_marks_win_with_the_earlier_date(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (book,), (other,) = _scan(db, lib, "Zm Both.epub"), _scan(db, lib, "Zm Both second.pdf")
        user = _user(db)
        _mark(db, other)
        _mark(db, book)
        db.get(ReadingStatus, (user.id, book.id)).status = "abandoned"
        shelved = db.scalar(select(ShelfItem).where(ShelfItem.comic_id == book.id))
        queued = db.scalar(select(QueueItem).where(QueueItem.comic_id == book.id))
        shelved.added_at, queued.position = DAY + timedelta(days=9), 7
        db.scalar(select(Highlight).where(Highlight.comic_id == other.id)).note = "mine"
        book_files.link(db, other, book, "format")
        assert _marks(db, book) == ALL and _marks(db, other) == set()
        assert db.get(ReadingStatus, (user.id, book.id)).status == "abandoned"
        assert (shelved.added_at, queued.position) == (DAY, 3)
        assert [n.note for n in db.scalars(select(Highlight).where(Highlight.comic_id == book.id))] == ["mine"]


def test_a_decided_link_wins_over_a_suggested_one(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (book,), (other,) = _scan(db, lib, "Zm Heard.epub"), _scan(db, lib, "Zm Heard again.pdf")
        audio = Audiobook(library_id=lib.id, path="/zm/heard", title="Heard")
        course = VideoCourse(library_id=lib.id, path="/zm/seen", title="Seen")
        db.add_all([audio, course])
        db.flush()
        db.add_all([AudioLink(book_id=book.id, audiobook_id=audio.id, status="suggested"),
                    AudioLink(book_id=other.id, audiobook_id=audio.id, status="rejected", source="user"),
                    VideoLink(book_id=other.id, course_id=course.id, status="linked", source="user")])
        book_files.link(db, other, book, "format")
        db.flush()
        assert db.scalar(select(AudioLink).where(AudioLink.book_id == book.id)).status == "rejected"
        assert db.scalar(select(VideoLink).where(VideoLink.book_id == book.id)).status == "linked"
        assert db.scalar(select(AudioLink).where(AudioLink.book_id == other.id)) is None
        db.delete(audio)
        db.delete(course)


def test_not_duplicates_stays_said(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf = _scan(db, lib, "Zm Alone.epub", "Zm Alone.pdf")
        (other,) = _scan(db, lib, "Zm Alone too.epub")
        group = DuplicateGroup(reason="book_title", signature=duplicates._signature("book_title", [epub.id, other.id]),
                               status="ignored", members=[DuplicateMember(comic_id=epub.id),
                                                          DuplicateMember(comic_id=other.id)])
        refused = Correction(kind="names", entity="comic", entity_id=epub.id, old_json="{}", new_json="{}", status="left",
                             refused=True)
        db.add_all([group, refused])
        db.flush()
        book_files.make_main(db, pdf)
        assert group.signature == duplicates._signature("book_title", [pdf.id, other.id])
        assert {m.comic_id for m in group.members} == {pdf.id, other.id}
        db.refresh(refused)
        assert refused.entity_id == pdf.id
        db.delete(group)
        db.delete(refused)


def test_the_further_place_is_the_books(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf = _scan(db, lib, "Zm Far.epub", "Zm Far.pdf")
        user = _user(db)
        epub.page_count = 10
        db.add_all([ReadProgress(user_id=user.id, comic_id=epub.id, page=6, percentage=0.62, location="epubcfi(/6/2)"),
                    ReadProgress(user_id=user.id, comic_id=pdf.id, page=0)])
        db.flush()
        book_files.make_main(db, pdf)
        place = db.get(ReadProgress, (user.id, pdf.id))
        assert (place.percentage, place.page, place.completed) == (0.62, 1, False)
        assert db.get(ReadProgress, (user.id, epub.id)).location == "epubcfi(/6/2)"


# --- linked by hand, and taken apart ----------------------------------------------------------------------------------

def test_a_clipping_of_an_e_reader_is_found_again_by_the_reader(libs):  # noqa: F811
    with session_scope() as db:
        user = _user(db)
        epub, pdf = _book(db, libs, "Zm Clipped")
        db.add(SyncDocument(user_id=user.id, document="zmclipped", comic_id=epub.id, updated_at=1))
        clipping = {"items": [{"id": "one", "text": "a clipped sentence"}]}
        crosspoint.items_put(db, user, "clipping", "zmclipped", clipping)
        book_files.make_main(db, pdf)
        export = {"title": pdf.title, "author": "Zm Writer", "entries": [{"text": "a clipped sentence", "chapter": "Two"}]}
        assert highlights.import_text(db, user.id, "Zm Clipped.json", json.dumps(export)).updated == 1
        crosspoint.items_put(db, user, "clipping", "zmclipped", clipping)  # the reader names the file it has
        (note,) = db.scalars(select(Highlight).where(Highlight.user_id == user.id, Highlight.text == "a clipped sentence"))
        assert note.comic_id == pdf.id


def test_unlinking_gives_back_what_the_file_brought(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (book,), (wrong,) = _scan(db, lib, "Zm Right.epub"), _scan(db, lib, "Zm Wrong.pdf")
        user = _user(db)
        _mark(db, wrong)
        db.add(ReadProgress(user_id=user.id, comic_id=wrong.id, page=1, completed=True, completed_at=DAY))
        db.flush()
        book_files.link(db, wrong, book, "format")
        assert _marks(db, book) == ALL and db.get(ReadProgress, (user.id, book.id)).completed
        db.execute(delete(Favorite).where(Favorite.comic_id == book.id))  # taken off the list since
        db.get(ReadingStatus, (user.id, book.id)).status = "to_read"  # said of the book since
        book_files.unlink(db, wrong)
        assert _marks(db, wrong) == ALL - {"Favorite", "ReadingStatus"}
        assert _marks(db, book) == {"ReadingStatus"} and db.get(ReadProgress, (user.id, book.id)) is None
        assert wrong.book_undo_json is None


def test_linked_to_another_book_instead(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (one,), (two,), (file,) = (_scan(db, lib, f"Zm {n}") for n in ("One.epub", "Two.epub", "Loose sheet.pdf"))
        _mark(db, file)
        book_files.link(db, file, one, "format")
        book_files.link(db, file, two, "format")
        assert _marks(db, one) == set() and _marks(db, two) == ALL and file.book_id == two.id


def test_an_attachment_keeps_its_marks_to_itself(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (book,), (maps,) = _scan(db, lib, "Zm Journey.epub"), _scan(db, lib, "Zm Atlas.pdf")
        _mark(db, maps)
        book_files.link(db, maps, book, "attachment", "Maps")
        assert _marks(db, book) == set() and _marks(db, maps) == ALL


# --- in the trash and back --------------------------------------------------------------------------------------------

def _book(db, libs, name: str) -> tuple[Comic, Comic]:  # noqa: F811
    epub, pdf = _scan(db, _books_lib(db, libs), f"{name}.epub", f"{name}.pdf")
    _mark(db, epub)
    _edit(epub, title=f"{name}, corrected", series_name=f"{name} Cycle", number="1")
    library.assign_series(db, epub, epub.library, manual=True)
    epub.version_default = False
    db.flush()
    return epub, pdf


def test_the_other_format_stands_in_and_steps_back(libs):  # noqa: F811
    with session_scope() as db:
        epub, pdf = _book(db, libs, "Zm Stand")
        user, home, own_title = _user(db), epub.series_id, pdf.title
        db.add(ReadProgress(user_id=user.id, comic_id=epub.id, page=0, completed=True, completed_at=DAY))
        _trash(db, epub)
        assert pdf.book_id is None and pdf.series_id == home and pdf.title == "Zm Stand, corrected" and pdf.number == "1"
        assert _marks(db, pdf) == ALL and db.get(ReadProgress, (user.id, pdf.id)).completed
        _restore(db, epub)
        assert (epub.book_id, epub.series_id, epub.title) == (None, home, "Zm Stand, corrected")
        assert (pdf.book_id, pdf.file_role, pdf.series_id) == (epub.id, "format", None)
        assert _marks(db, epub) == ALL and _marks(db, pdf) == set()
        assert pdf.title == own_title and not library.locked_fields(pdf)  # its own words again
        assert db.get(ReadProgress, (user.id, pdf.id)) is None and epub.book_undo_json is None


def test_what_changed_meanwhile_is_the_books_too(libs):  # noqa: F811
    with session_scope() as db:
        epub, pdf = _book(db, libs, "Zm Meanwhile")
        user = _user(db)
        _trash(db, epub)
        _edit(pdf, title="Zm Renamed since", summary="Typed since")
        pdf.isbn = "9788300000025"  # found since; the EPUB has none
        db.execute(delete(QueueItem).where(QueueItem.comic_id == pdf.id))
        db.get(ReadingStatus, (user.id, pdf.id)).status = "abandoned"
        db.add(ReadProgress(user_id=user.id, comic_id=pdf.id, page=2, completed=True, completed_at=DAY))
        db.flush()
        _restore(db, epub)
        assert (epub.title, epub.summary, epub.isbn) == ("Zm Renamed since", "Typed since", "9788300000025")
        assert "summary" in library.locked_fields(epub) and pdf.title != "Zm Renamed since"
        assert _marks(db, epub) == ALL - {"QueueItem"}
        assert db.get(ReadingStatus, (user.id, epub.id)).status == "abandoned"
        assert db.get(ReadProgress, (user.id, epub.id)).completed  # read to the end in the other format
        assert db.get(ReadProgress, (user.id, pdf.id)).page == 2


def test_a_field_unlocked_meanwhile_is_unlocked(libs):  # noqa: F811
    with session_scope() as db:
        epub, pdf = _book(db, libs, "Zm Unlocked")
        assert "title" in library.locked_fields(epub)
        _trash(db, epub)
        pdf.locked_fields_json = json.dumps(sorted(library.locked_fields(pdf) - {"title"}))
        pdf.title = "Zm Unlocked, read again"
        _restore(db, epub)
        assert epub.title == "Zm Unlocked, read again" and "title" not in library.locked_fields(epub)
        assert "number" in library.locked_fields(epub)


def test_another_main_file_picked_meanwhile_stays_it(libs):  # noqa: F811
    with session_scope() as db:
        epub, pdf = _book(db, libs, "Zm Picked")
        (fb2,) = _scan(db, epub.library, "Zm Picked.fb2")
        assert fb2.book_id == epub.id
        _trash(db, epub)
        stood = next(c for c in (pdf, fb2) if c.book_id is None)
        other = pdf if stood is fb2 else fb2
        book_files.make_main(db, other)
        _restore(db, epub)
        assert epub.book_id == stood.book_id == other.id and other.book_id is None
        assert _marks(db, other) == ALL and other.title == "Zm Picked, corrected" and epub.series_id is None


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_all_files_one_after_the_other_and_back_in_any_order(libs, order):  # noqa: F811
    with session_scope() as db:
        name = "Zm Chain " + "".join("abc"[i] for i in order)
        epub, pdf = _book(db, libs, name)
        (fb2,) = _scan(db, epub.library, f"{name}.fb2")
        files = [epub, pdf, fb2]
        for file in files:
            _trash(db, file)
        for i in order:
            _restore(db, files[i])
            alive = [c for c in files if not c.trashed]
            (main,) = [c for c in alive if c.book_id is None]
            assert _marks(db, main) == ALL and main.title == f"{name}, corrected" and main.series_id
            assert all(c.book_id == main.id and c.series_id is None for c in alive if c is not main)
        assert epub.book_id is None and {"title", "number"} <= library.locked_fields(epub)
        assert not {"title", "number"} & (library.locked_fields(pdf) | library.locked_fields(fb2))
        assert all(c.book_undo_json is None for c in files)


@pytest.mark.parametrize("order", list(permutations(("book", "version", "listings"))), ids="-".join)
def test_a_book_trashed_with_its_files_comes_back_in_any_order(libs, order):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        name = "Zm Whole " + "".join(k[0] for k in order)
        (book,), (version,), (listings,) = (_scan(db, lib, n) for n in (
            f"{name}.epub", f"{name} scanned.pdf", f"Zm {order[0]} {order[1]} listings.zip"))
        book_files.link(db, version, book, "format")
        book_files.link(db, listings, book, "attachment", "Listings")
        _mark(db, book)
        files = {"book": book, "version": version, "listings": listings}
        bulk_trash.trash_comic(db, book, with_files=True, by="u")
        assert all(c.trashed for c in files.values())
        for key in order:
            _restore(db, files[key])
            db.expire_all()
            if not version.trashed and book.trashed:  # it stands in for the book
                assert version.book_id is None and version.series_id and _marks(db, version) == ALL
        assert book.book_id is None and book.series_id and _marks(db, book) == ALL
        assert (version.book_id, version.file_role, version.series_id) == (book.id, "format", None)
        assert (listings.book_id, listings.file_role, listings.attachment_label) == (book.id, "attachment", "Listings")


def test_deleted_for_good_the_book_lives_on_in_its_other_file(libs):  # noqa: F811
    with session_scope() as db:
        epub, pdf = _book(db, libs, "Zm Purged")
        bulk_trash.trash_comic(db, epub, with_files=True, by="u")
        item = db.scalar(select(TrashItem).where(TrashItem.comic_id == epub.id))
        trash._delete_item(db, item, "delete forever")
        assert _marks(db, pdf) == ALL and pdf.book_id is None and pdf.series_id is None
        _restore(db, pdf)
        assert pdf.title == "Zm Purged, corrected" and pdf.series_id


def test_deleted_for_good_the_stand_in_leaves_the_book_whole(libs):  # noqa: F811
    with session_scope() as db:
        epub, pdf = _book(db, libs, "Zm Order")
        _trash(db, epub)
        _trash(db, pdf)
        trash._delete_item(db, db.scalar(select(TrashItem).where(TrashItem.comic_id == pdf.id)), "delete forever")
        assert _marks(db, epub) == ALL and epub.trashed
        _restore(db, epub)
        assert epub.book_id is None and epub.series_id and _marks(db, epub) == ALL


def test_a_stand_in_linked_elsewhere_is_not_taken_back(libs):  # noqa: F811
    with session_scope() as db:
        epub, pdf = _book(db, libs, "Zm Taken")
        (other,) = _scan(db, epub.library, "Zm Other home.epub")
        _trash(db, epub)
        book_files.link(db, pdf, other, "format")
        _restore(db, epub)
        assert epub.book_id is None and epub.series_id and other.book_id is None and pdf.book_id == other.id


def test_a_file_that_is_missing_for_a_while(libs):  # noqa: F811
    with session_scope() as db:
        epub, pdf = _book(db, libs, "Zm Absent")
        (maps,) = _scan(db, epub.library, "Zm Maps of it.zip")
        book_files.link(db, maps, epub, "attachment", "Maps")
        path = Path(epub.path)
        aside = path.with_name("aside.tmp")
        path.rename(aside)
        epub.missing = True
        db.flush()
        assert book_files.repair(db, epub.library) == 1
        assert _marks(db, pdf) == ALL and maps.book_id == pdf.id
        aside.rename(path)
        scanner.process_file(db, epub.library, path, path.stat())
        assert not epub.missing and epub.book_id is None and epub.series_id
        assert _marks(db, epub) == ALL and pdf.book_id == maps.book_id == epub.id


def test_only_attachments_left_and_the_book_returns(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (book,), (extra,) = _scan(db, lib, "Zm Notes.epub"), _scan(db, lib, "Zm Unlike name.zip")
        book_files.link(db, extra, book, "attachment", "Sheets")
        _trash(db, book)
        assert extra.book_id is None
        _restore(db, book)
        assert (extra.book_id, extra.attachment_label) == (book.id, "Sheets")


# --- libraries of older versions --------------------------------------------------------------------------------------

def test_marks_left_on_a_side_file_go_to_its_book_once(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf = _scan(db, lib, "Zm Old.epub", "Zm Old.pdf")
        two, side = _scan(db, lib, "Zm Older.epub", "Zm Older.pdf")
        user = _user(db)
        _mark(db, pdf)
        _mark(db, side)
        _mark(db, two)
        db.get(ReadingStatus, (user.id, two.id)).status = "abandoned"
        db.scalar(select(ShelfItem).where(ShelfItem.comic_id == two.id)).added_at = DAY + timedelta(days=3)
        db.add_all([ReadProgress(user_id=user.id, comic_id=pdf.id, page=2, completed=True, completed_at=DAY),
                    ReadProgress(user_id=user.id, comic_id=epub.id, page=1, completed=True,
                                 completed_at=DAY + timedelta(days=30)),
                    BookVersionChoice(user_id=user.id, book_id=pdf.id, family="pdf", comic_id=pdf.id)])
        db.flush()
        assert book_marks.gather(db) >= 2
        assert _marks(db, epub) == _marks(db, two) == ALL and not _marks(db, pdf) | _marks(db, side)
        assert db.get(ReadingStatus, (user.id, two.id)).status == "abandoned"
        assert db.scalar(select(ShelfItem).where(ShelfItem.comic_id == two.id)).added_at == DAY
        assert db.get(ReadProgress, (user.id, epub.id)).completed_at == DAY
        assert db.scalar(select(BookVersionChoice.book_id).where(BookVersionChoice.comic_id == pdf.id)) == epub.id
        assert book_marks.gather(db) == 0
