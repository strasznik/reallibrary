"""0.73, opening a finished EPUB marked it unread (the reader's first save sent completed=false).
The reader now sends `completed` only at the end, and the server keeps the finished state of an e-book position
saved without it; reaching the last chapter alone does not finish a book. Comics keep the page rule. Made-up names."""

from app.api.comics import ProgressIn, save_progress
from app.db import session_scope
from app.models import ReadProgress
from tests.test_books import _books_library, _user, bookfiles
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_finished_ebook_stays_finished_when_opened_again(libs):  # noqa: F811
    path = bookfiles.make_epub(libs / "Books" / "Done" / "Finished Book.epub", "Finished Book", ["F. Author"], chapters=4)
    with session_scope() as db:
        _books_library(db, libs)
        c = import_file(db, path)
        user = _user(db)
        last = c.page_count - 1
        # the last chapter reached, not its end: not finished (the page rule of comics does not apply to e-books)
        out = save_progress(c.id, ProgressIn(page=last, location="epubcfi(/6/8!/4/2/1:0)"), db, user)
        assert out["completed"] is False
        # the end of the book: the reader says so
        out = save_progress(c.id, ProgressIn(page=last, location="epubcfi(/6/8!/4/20/1:0)", completed=True), db, user)
        assert out["completed"] is True
        # opened again: the first position comes without `completed` and the book stays finished
        out = save_progress(c.id, ProgressIn(page=0, location="epubcfi(/6/2!/4/2/1:0)", percentage=0.0), db, user)
        assert out["completed"] is True and out["page"] == 0
        assert db.get(ReadProgress, (user.id, c.id)).completed is True
        # an explicit false still clears it ("Mark as unread" and old clients)
        out = save_progress(c.id, ProgressIn(page=0, location="epubcfi(/6/2!/4/2/1:0)", completed=False), db, user)
        assert out["completed"] is False


def test_comic_page_rule_unchanged(libs):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Qprog" / "Qprog Tales 001.cbz"))
        user = _user(db)
        assert save_progress(c.id, ProgressIn(page=0), db, user)["completed"] is (c.page_count <= 1)
        assert save_progress(c.id, ProgressIn(page=c.page_count - 1), db, user)["completed"] is True
        assert save_progress(c.id, ProgressIn(page=0), db, user)["completed"] is True  # going back keeps it read
