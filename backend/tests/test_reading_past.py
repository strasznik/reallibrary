"""What was read stays in the user's year when its files go: the trash, "Delete forever", a missing file forgotten, a library
removed (services/reading_stats.keep). Made-up names only."""

import sys
from datetime import UTC, date, datetime
from itertools import count
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.comics import mark_read
from app.db import session_scope
from app.models import (
    Comic,
    Library,
    ReadingDay,
    ReadingPast,
    ReadProgress,
    TrashItem,
    User,
)
from app.services import book_files, maintenance, reading_stats, trash
from tests.test_book_marks import _restore, _scan, _trash
from tests.test_file_safety_0_26 import _books_lib
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

YEAR = 2025
TODAY = date(YEAR, 6, 30)
NUMBERS = count()


@pytest.fixture
def reader(libs):  # noqa: F811
    """A user of their own per test, with an empty history."""
    name = f"past-reader-{next(NUMBERS)}"
    yield _user(name, "past-pass-1")
    with session_scope() as db:
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Zm%"))):
            c.missing = True


def _read(db, uid: int, comic: Comic, day: int, *, pages=0, share=0.0, hours=0, done=False) -> None:
    db.add(ReadingDay(user_id=uid, day=f"{YEAR}-06-{day:02}", comic_id=comic.id, pages=pages, share=share, hours=hours))
    if done:
        at = datetime(YEAR, 6, day, 12, tzinfo=UTC).replace(tzinfo=None)
        db.add(ReadProgress(user_id=uid, comic_id=comic.id, page=0, completed=True, completed_at=at, updated_at=at))
    db.flush()


def _year(db, uid: int, kind: str = "book") -> dict:
    db.flush()
    out = reading_stats.summary(db, uid, YEAR, kind, today=TODAY)
    del out["finished_books"]
    return out


def _purge(db, comic: Comic) -> None:
    comic_id = comic.id
    trash.delete_item(db, db.scalar(select(TrashItem).where(TrashItem.comic_id == comic_id)))
    db.flush()
    db.expire_all()
    assert db.get(Comic, comic_id) is None


def _three(db, uid, libs):  # noqa: F811
    """A PDF, an e-book of a known length and one whose text could not be read, on three days in a row."""
    lib = _books_lib(db, libs)
    (pdf,), (epub,), (plain,) = _scan(db, lib, "Zm Pages.pdf"), _scan(db, lib, "Zm Share.epub"), _scan(db, lib, "Zm Plain.epub")
    epub.text_chars, plain.text_chars = 90_000, None
    _read(db, uid, pdf, 28, pages=120, hours=1 << 20, done=True)
    _read(db, uid, epub, 29, share=0.5, hours=1 << 20 | 1 << 21)
    _read(db, uid, plain, 29, share=0.25, hours=1 << 21)
    _read(db, uid, epub, 30, share=0.5, hours=1 << 7, done=True)
    return pdf, epub, plain


def test_the_year_is_the_same_in_the_trash_and_after_it(libs, reader):  # noqa: F811
    with session_scope() as db:
        books = _three(db, reader, libs)
        before = _year(db, reader)
        assert (before["finished"], before["pages"], before["estimated_pages"], before["ebook_share"]) == (2, 120, 50, 0.25)
        assert (before["days_read"], before["streak"], before["per_month"][5]) == (3, 3, 2)
        assert (before["hours"][20], before["hours"][21], before["hours"][7]) == (2, 1, 1)  # days, not books
        for book in books:
            _trash(db, book)
            assert _year(db, reader) == before
        for book in books:
            _purge(db, book)
            assert _year(db, reader) == before
        assert _year(db, reader, "comic")["finished"] == 0 and _year(db, reader, "all") == before | {"kind": "all"}


def test_nothing_says_which_book_it_was(libs, reader):  # noqa: F811
    with session_scope() as db:
        for book in _three(db, reader, libs):
            _trash(db, book)
            _purge(db, book)
        rows = db.scalars(select(ReadingPast).where(ReadingPast.user_id == reader).order_by(ReadingPast.day)).all()
        assert [(r.day[-2:], r.kind, r.finished, r.pages) for r in rows] == [
            ("28", "book", 1, 120), ("29", "book", 0, 0), ("30", "book", 1, 0)]
        assert {c.name for c in ReadingPast.__table__.columns} == {
            "user_id", "day", "kind", "finished", "pages", "estimated", "share", "hours"}


def test_a_book_that_lives_on_in_another_format_is_counted_once(libs, reader):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        epub, pdf = _scan(db, lib, "Zm Twice.epub", "Zm Twice.pdf")
        book_files.regroup(db, lib, Path(epub.path).parent)
        assert pdf.book_id == epub.id
        _read(db, reader, epub, 28, share=1.0, done=True)
        before = _year(db, reader)
        assert before["finished"] == 1
        _trash(db, epub)
        assert _year(db, reader) == before
        _purge(db, epub)
        assert pdf.book_id is None and _year(db, reader) == before
        _trash(db, pdf)
        _purge(db, pdf)
        assert _year(db, reader) == before


def test_a_restored_book_is_counted_once(libs, reader):  # noqa: F811
    with session_scope() as db:
        (book,) = _scan(db, _books_lib(db, libs), "Zm Back.epub")
        _read(db, reader, book, 28, share=1.0, done=True)
        before = _year(db, reader)
        _trash(db, book)
        _restore(db, book)
        assert _year(db, reader) == before
        assert db.scalar(select(ReadingPast).where(ReadingPast.user_id == reader)) is None


def test_marked_as_unread_is_not_finished_afterwards(libs, reader):  # noqa: F811
    with session_scope() as db:
        (book,) = _scan(db, _books_lib(db, libs), "Zm Unread.epub")
        _read(db, reader, book, 28, share=1.0, done=True)
        mark_read(db, db.get(User, reader), [book], False)
        _trash(db, book)
        _purge(db, book)
        after = _year(db, reader)
        assert after["finished"] == 0 and after["days_read"] == 1


def test_only_marked_as_read_is_no_day_of_reading(libs, reader):  # noqa: F811
    with session_scope() as db:
        (book,) = _scan(db, _books_lib(db, libs), "Zm Marked.epub")
        at = datetime(YEAR, 6, 29, 12)
        db.add(ReadProgress(user_id=reader, comic_id=book.id, page=0, completed=True, completed_at=at, updated_at=at))
        before = _year(db, reader)
        _trash(db, book)
        _purge(db, book)
        after = _year(db, reader)
        assert after == before and (after["finished"], after["days_read"], after["log_since"]) == (1, 0, None)


def test_forgotten_files_and_the_dump(libs, reader):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        (gone,), (dumped,) = _scan(db, lib, "Zm Gone.epub"), _scan(db, lib, "Zm Dumped.epub")
        gone.text_chars = 18_000
        dumped.library_id = db.scalar(select(Library.id).where(Library.is_dump.is_(True)))
        _read(db, reader, gone, 28, share=1.0, done=True)
        _read(db, reader, dumped, 29, share=1.0, done=True)
        before = _year(db, reader)
        assert (before["finished"], before["estimated_pages"], before["days_read"]) == (1, 10, 1)
        gone.missing = dumped.missing = True
        db.commit()
        assert maintenance.forget_missing(db, [gone.id, dumped.id]) == 2
        assert _year(db, reader) == before


def test_many_forgotten_files_go_in_portions(libs, reader, monkeypatch):  # noqa: F811
    """One portion, one commit: somebody else saves in between, and a run that fails has forgotten whole portions, each
    with what was read of it."""
    monkeypatch.setattr(maintenance, "FORGET_BATCH", 2)
    with session_scope() as db:
        lib = _books_lib(db, libs)
        books = [_scan(db, lib, f"Zm Many {n}.pdf", folder=f"Zm Many {n}")[0] for n in range(5)]
        here = _scan(db, lib, "Zm Here.pdf")[0].id
        for n, book in enumerate(books):
            _read(db, reader, book, 1 + n, pages=10 + n, done=True)
            book.missing = True
        ids, before = [b.id for b in books], _year(db, reader)

    def left() -> list[int]:
        with session_scope() as db:
            assert _year(db, reader) == before
            return list(db.scalars(select(Comic.id).where(Comic.id.in_(ids)).order_by(Comic.id)))

    pauses = []

    def somebody_saves(_seconds) -> None:
        pauses.append(left())
        with session_scope() as other:  # waits half a minute and fails while the run holds the database
            other.merge(ReadProgress(user_id=reader, comic_id=here, page=len(pauses)))
        if len(pauses) == 2:
            raise RuntimeError("the app stops")

    monkeypatch.setattr(maintenance.time, "sleep", somebody_saves)
    with pytest.raises(RuntimeError), session_scope() as db:
        maintenance.forget_missing(db, ids)
    assert pauses == [ids[2:], ids[4:]] and left() == ids[4:]
    with session_scope() as db:
        db.get(Comic, ids[4]).missing = False  # it came back meanwhile
    with session_scope() as db:
        assert maintenance.forget_missing(db, ids) == 0
        db.get(Comic, ids[4]).missing = True
    with session_scope() as db:
        assert maintenance.forget_missing(db, ids + [here]) == 1
    assert left() == []


@pytest.mark.parametrize("portion", [1, 2, 200])
def test_forgotten_files_of_one_book_count_once(libs, reader, monkeypatch, portion):  # noqa: F811
    monkeypatch.setattr(maintenance, "FORGET_BATCH", portion)
    with session_scope() as db:
        lib = _books_lib(db, libs)
        folder = f"Zm Forms {portion}"
        files = _scan(db, lib, f"{folder}.epub", f"{folder}.pdf", f"{folder}.mobi", folder=folder)
        (alone,) = _scan(db, lib, f"{folder} Alone.pdf", folder=f"{folder} Alone")
        book_files.regroup(db, lib, Path(files[0].path).parent)
        assert len({f.book_id or f.id for f in files}) == 1
        for n, file in enumerate(files):
            _read(db, reader, file, 20 + n, pages=5, done=True)
        _read(db, reader, alone, 25, pages=5, done=True)
        before = _year(db, reader)
        assert before["finished"] == 2
        ids = [f.id for f in (*files, alone)]
        for file in (*files, alone):
            file.missing = True
    with session_scope() as db:
        assert maintenance.forget_missing(db, ids) == 4
        assert not db.scalars(select(Comic.id).where(Comic.id.in_(ids))).all()
        assert _year(db, reader) == before


def test_a_library_removed_from_the_app(libs):  # noqa: F811
    from app.main import app

    uid = _user("past-library", "past-pass-2", admin=True)
    with session_scope() as db:
        lib = Library(name="Zm Removed", path=str(libs / "Zm Removed"), kind="book")
        db.add(lib)
        db.flush()
        epub, pdf = _scan(db, lib, "Zm Removed One.epub", "Zm Removed One.pdf")
        (other,) = _scan(db, lib, "Zm Removed Two.pdf", folder="Zm Other")
        book_files.regroup(db, lib, Path(epub.path).parent)
        assert pdf.book_id == epub.id
        _read(db, uid, epub, 28, share=1.0, done=True)
        _read(db, uid, pdf, 29, pages=10, done=True)
        _read(db, uid, other, 29, pages=5, done=True)
        before, lib_id = _year(db, uid), lib.id
        assert before["finished"] == 2 and before["pages"] == 15
    with TestClient(app) as client:
        _signed_in(client, "past-library", "past-pass-2")
        assert client.delete(f"/api/admin/libraries/{lib_id}", headers=H).status_code == 200
        stats = client.get(f"/api/reading/stats?year={YEAR}").json()
        assert stats["finished"] == 2 and stats["finished_books"] == []
    with session_scope() as db:
        assert db.scalar(select(Comic.id).where(Comic.library_id == lib_id)) is None
        assert _year(db, uid) == before


def test_the_history_goes_with_its_user(libs, reader):  # noqa: F811
    with session_scope() as db:
        (book,) = _scan(db, _books_lib(db, libs), "Zm Leaving.pdf")
        _read(db, reader, book, 28, pages=3)
        _trash(db, book)
        _purge(db, book)
        assert db.scalar(select(ReadingPast).where(ReadingPast.user_id == reader)) is not None
        db.delete(db.get(User, reader))
        db.flush()
        assert db.scalar(select(ReadingPast).where(ReadingPast.user_id == reader)) is None
