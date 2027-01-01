"""The place in a book kept as several files (other formats, quality versions; ``book_files.py``). Each file has its
own ``ReadProgress``: a position in one file means nothing in another. A list shows the book once, so "Continue
reading", "Recently read" and the book's page take the newest place made in any of its files, and the reader opens the
file it was made in. Database only, never a query per book."""

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from ..models import ROLE_ATTACHMENT, Comic, ReadProgress, list_load
from . import book_pages
from .books import DOWNLOAD_ONLY_EXTS

# a file opened and closed on its first page holds no place
COUNTS = or_(ReadProgress.completed.is_(True), ReadProgress.page > 0)


def newest_places(user_id: int):
    """A subquery (``book_id``, ``file_id``, ``newest`` = 1): the files of each book with a place of the user, the
    newest first; of two saved in one moment (``reading_log.finish_book``) the file that was read."""
    file = aliased(Comic)
    book = func.coalesce(file.book_id, file.id)
    order = (ReadProgress.updated_at.desc(), ReadProgress.page.desc(), file.id)
    return (select(book.label("book_id"), file.id.label("file_id"),
                   func.row_number().over(partition_by=book, order_by=order).label("newest"))
            .join(ReadProgress, and_(ReadProgress.comic_id == file.id, ReadProgress.user_id == user_id))
            .where(COUNTS, file.missing.is_(False), file.trashed.is_(False), file.file_role != ROLE_ATTACHMENT)
            .subquery())


def shelf(db: Session, books, user_id: int, *, completed: bool, limit: int) -> list[tuple[Comic, ReadProgress, Comic]]:
    """(book, its newest place, the file it was made in), the newest first. ``books``: a select of the listed rows."""
    places = newest_places(user_id)
    rows = db.execute(
        books.add_columns(ReadProgress)
        .join(places, and_(places.c.book_id == Comic.id, places.c.newest == 1))
        .join(ReadProgress, and_(ReadProgress.comic_id == places.c.file_id, ReadProgress.user_id == user_id))
        .where(ReadProgress.completed.is_(completed))
        .order_by(ReadProgress.updated_at.desc())
        .limit(limit)).all()
    others = [p.comic_id for book, p in rows if p.comic_id != book.id]
    files = {c.id: c for c in db.scalars(select(Comic).options(*list_load()).where(Comic.id.in_(others)))} if others else {}
    return [(book, p, files.get(p.comic_id, book)) for book, p in rows]


def counted_in(file: Comic) -> dict:
    """What the page of a place in ``file`` is counted in (an EPUB's chapters, a PDF's pages)."""
    return {"page_count": file.page_count, **book_pages.facts(file)}


def newest(db: Session, files: list[Comic], user_id: int | None) -> tuple[Comic, ReadProgress] | None:
    """The newest place in the files of one book (``book_versions.files_of``)."""
    if not user_id or not files:
        return None
    by_id = {c.id: c for c in files}
    p = db.scalar(select(ReadProgress).where(ReadProgress.user_id == user_id, ReadProgress.comic_id.in_(by_id), COUNTS)
                  .order_by(ReadProgress.updated_at.desc(), ReadProgress.page.desc(), ReadProgress.comic_id).limit(1))
    return (by_id[p.comic_id], p) if p is not None else None


def opens_here(file: Comic) -> bool:
    """The browser reads this file (a place a KOReader device made in a MOBI cannot be opened here)."""
    return file.file_ext not in DOWNLOAD_ONLY_EXTS
