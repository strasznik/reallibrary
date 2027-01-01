"""A book in several files: Home and the book's page show the newest place made in any of them, once per book."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.api.comics import get_comic
from app.api.library import build_home
from app.db import session_scope
from app.models import BookVersionChoice, Comic, Library, ReadProgress, User, utcnow
from app.services import book_versions
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_36_speed import statements


def _book(db, lib: Library, name: str, *formats: str) -> list[Comic]:
    """The book's own EPUB and its other files."""
    files = []
    for n, ext in enumerate((".epub", *formats)):
        c = Comic(path=f"{lib.path}/{name}/{name} {n}{ext}", library_id=lib.id, file_name=f"{name} {n}{ext}", file_ext=ext,
                  series_name=name, title=name, format="book", page_count=10 if ext == ".epub" else 200,
                  file_role="format" if files else "", book_id=files[0].id if files else None)
        db.add(c)
        db.flush()
        files.append(c)
    return files


@pytest.fixture
def shelf(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book")) or Library(
            name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        user = User(username=f"places-{utcnow().timestamp()}", password_hash="x")
        db.add_all([lib, user])
        db.flush()
        yield db, lib, user


def _read(db, user: User, file: Comic, page: int, *, ago: int, completed: bool = False) -> None:
    when = utcnow() - timedelta(minutes=ago)
    db.add(ReadProgress(user_id=user.id, comic_id=file.id, page=page, completed=completed, updated_at=when,
                        completed_at=when if completed else None))
    db.flush()


def _shown(items: list[dict], book: Comic) -> list[dict]:
    return [i for i in items if i["title"] == book.title]


def test_home_shows_a_place_made_in_another_format(shelf):
    db, lib, user = shelf
    book, pdf = _book(db, lib, "Lantern Harbour", ".pdf")
    _read(db, user, pdf, 40, ago=5)
    item, = _shown(build_home(db, user)["continue"], book)
    assert item["id"] == book.id and item["progress"]["page"] == 40
    assert (item["page_count"], item["pages_kind"]) == (200, "pages")  # counted in the file that was read


def test_home_shows_a_book_once_at_its_newest_place(shelf):
    db, lib, user = shelf
    book, pdf, more = _book(db, lib, "Glass Orchard", ".pdf", ".epub")
    _read(db, user, book, 3, ago=60)
    _read(db, user, pdf, 70, ago=5)
    _read(db, user, more, 0, ago=1)  # opened and closed: no place
    item, = _shown(build_home(db, user)["continue"], book)
    assert item["progress"]["page"] == 70
    # read on in the book's own file since
    db.get(ReadProgress, (user.id, book.id)).updated_at = utcnow()
    db.flush()
    item, = _shown(build_home(db, user)["continue"], book)
    assert item["progress"]["page"] == 3 and item["pages_kind"] == "chapters"


def test_home_recently_read_takes_any_format_once(shelf):
    db, lib, user = shelf
    book, pdf = _book(db, lib, "Paper Tides", ".pdf")
    _read(db, user, pdf, 199, ago=5, completed=True)
    home = build_home(db, user)
    assert len(_shown(home["recently_read"], book)) == 1 and not _shown(home["continue"], book)
    _read(db, user, book, 2, ago=1)  # begun again in the other format
    home = build_home(db, user)
    assert len(_shown(home["continue"], book)) == 1 and not _shown(home["recently_read"], book)


def test_a_missing_file_or_an_attachment_holds_no_place(shelf):
    db, lib, user = shelf
    book, pdf, extra = _book(db, lib, "Silent Meridian", ".pdf", ".pdf")
    pdf.missing, extra.file_role = True, "attachment"
    _read(db, user, pdf, 40, ago=5)
    _read(db, user, extra, 7, ago=2)
    assert not _shown(build_home(db, user)["continue"], book)


def test_home_asks_no_query_per_book(shelf):
    db, lib, user = shelf
    # all there from the start: "Recently added" shows the same items both times, whatever earlier tests left
    lamps = [_book(db, lib, f"Many Lamps {n}", ".pdf")[1] for n in range(12)]
    for n in range(2):
        _read(db, user, lamps[n], 9, ago=n)
    build_home(db, user)
    with statements() as few:
        build_home(db, user)
    for n in range(2, 12):
        _read(db, user, lamps[n], 9, ago=n)
    with statements() as many:
        assert len([i for i in build_home(db, user)["continue"] if i["title"].startswith("Many Lamps")]) == 12
    assert len(many) == len(few)


def test_the_book_page_shows_it_and_opens_the_file_it_was_made_in(shelf):
    db, lib, user = shelf
    book, pdf = _book(db, lib, "Cedar Signal", ".pdf")
    assert get_comic(book.id, db, user)["book_files"]["place"] is None
    _read(db, user, pdf, 40, ago=5)
    detail = get_comic(book.id, db, user)
    place = detail["book_files"]["place"]
    assert (place["id"], place["progress"]["page"], place["page_count"], place["pages_kind"]) == (pdf.id, 40, 200, "pages")
    assert detail["book_files"]["read_id"] == pdf.id and detail["progress"] is None
    assert get_comic(pdf.id, db, user)["book_files"]["place"] is None  # its own page has its own progress
    _read(db, user, book, 2, ago=1)
    detail = get_comic(book.id, db, user)
    assert detail["book_files"]["place"] is None and detail["book_files"]["read_id"] == book.id


def test_a_place_in_a_file_the_browser_cannot_open_is_shown_only(shelf):
    db, lib, user = shelf
    book, mobi = _book(db, lib, "Velvet Compass", ".mobi")
    _read(db, user, mobi, 40, ago=5)
    files = get_comic(book.id, db, user)["book_files"]
    assert files["place"]["id"] == mobi.id and files["read_id"] == book.id


def test_a_version_picked_after_the_last_reading_opens(shelf):
    db, lib, user = shelf
    book, second, pdf = _book(db, lib, "Quiet Engines", ".epub", ".pdf")
    _read(db, user, pdf, 40, ago=5)
    book_versions.choose(db, user.id, second)
    assert get_comic(book.id, db, user)["book_files"]["read_id"] == second.id
    db.scalar(select(BookVersionChoice).where(BookVersionChoice.user_id == user.id)).updated_at = utcnow() - timedelta(days=1)
    db.flush()
    assert get_comic(book.id, db, user)["book_files"]["read_id"] == pdf.id
