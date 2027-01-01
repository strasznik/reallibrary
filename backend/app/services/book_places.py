"""The place in a book kept as several files (other formats, quality versions; ``book_files.py``). Each file has its
own ``ReadProgress``: a position in one file means nothing in another. A list shows the book once, so Home, the library
with its status filters, the series, the OPDS feed "Continue reading", the lists for AI clients and the book's page take
the newest place made in any of its files, and the reader opens the file it was made in. Database only, never a query
per book."""

from collections.abc import Collection, Iterable

from sqlalchemy import Select, and_, case, func, or_, select
from sqlalchemy.orm import Session, aliased

from ..models import ROLE_ATTACHMENT, Comic, ReadProgress, list_load
from . import book_pages
from .books import DOWNLOAD_ONLY_EXTS

# a file opened and closed on its first page holds no place
COUNTS = or_(ReadProgress.completed.is_(True), ReadProgress.page > 0)


def _places(file, *columns) -> Select:
    """What the user opened (``ReadProgress``) in the files of their books (``file``: an alias of ``Comic``)."""
    return (select(func.coalesce(file.book_id, file.id).label("book_id"), *columns)
            .join(ReadProgress, ReadProgress.comic_id == file.id)
            .where(file.missing.is_(False), file.trashed.is_(False), file.file_role != ROLE_ATTACHMENT))


def newest_places(user_id: int):
    """A subquery (``book_id``, ``file_id``, ``newest`` = 1): the files of each book the user opened, the newest place
    first; of two saved in one moment (``reading_log.finish_book``) the file that was read. A row without a place
    (``counts`` = 0) comes last and only for the item's own file."""
    file = aliased(Comic)
    order = (COUNTS.desc(), ReadProgress.updated_at.desc(), ReadProgress.page.desc(), file.id)
    newest = func.row_number().over(partition_by=func.coalesce(file.book_id, file.id), order_by=order)
    return (_places(file, file.id.label("file_id"), COUNTS.label("counts"), ReadProgress.completed,
                    ReadProgress.updated_at, newest.label("newest"))
            .where(ReadProgress.user_id == user_id, or_(COUNTS, file.book_id.is_(None))).subquery())


def books_read(user_id: int, *, completed: bool | None = None) -> Select:
    """The ids of the books with a place; ``completed``: only those whose newest place is, or is not, the end."""
    if completed is None:
        return _places(aliased(Comic)).where(ReadProgress.user_id == user_id, COUNTS)
    places = newest_places(user_id)
    return select(places.c.book_id).where(places.c.newest == 1, places.c.counts, places.c.completed.is_(completed))


def with_status(books: Select, user_id: int, status: str | None) -> Select:
    """The status filters of the lists: ``books`` (a select over ``Comic``) "unread", "reading" or "read"."""
    if status == "unread":
        return books.where(Comic.id.not_in(books_read(user_id)))
    if status in ("reading", "read"):
        return books.where(Comic.id.in_(books_read(user_id, completed=status == "read")))
    return books


def last_read(user_id: int):
    """When each listed ``Comic`` was read last, in any of its files, to sort the lists. The select joins the user's
    ``ReadProgress`` of the item's own file (outer). Each item looks up its files and each file its place, by index: a
    join would go over everything the user read for every item (and ``library_access`` has no rule for a joined second
    name of a table)."""
    file, place = aliased(Comic), aliased(ReadProgress)
    at = (select(place.updated_at)
          .where(place.user_id == user_id, place.comic_id == file.id, or_(place.completed.is_(True), place.page > 0))
          .correlate(file).scalar_subquery())
    other = (select(func.max(at))
             .where(file.book_id == Comic.id, file.missing.is_(False), file.trashed.is_(False),
                    file.file_role != ROLE_ATTACHMENT)
             .correlate(Comic).scalar_subquery())
    own = ReadProgress.updated_at
    return case((COUNTS, func.max(own, func.coalesce(other, own))), else_=func.coalesce(other, own))


def shelf(db: Session, books, user_id: int, *, completed: bool, limit: int, opened: bool = False,
          order: tuple = (ReadProgress.updated_at.desc(),)) -> list[tuple[Comic, ReadProgress, Comic]]:
    """(book, its newest place, the file it was made in), the newest first. ``books``: a select of the listed rows.
    ``opened``: also items opened and closed on their first page."""
    places = newest_places(user_id)
    rows = db.execute(
        books.add_columns(ReadProgress)
        .join(places, and_(places.c.book_id == Comic.id, places.c.newest == 1))
        .join(ReadProgress, and_(ReadProgress.comic_id == places.c.file_id, ReadProgress.user_id == user_id))
        .where(ReadProgress.completed.is_(completed), *(() if opened else (COUNTS,)))
        .order_by(*order)
        .limit(limit)).all()
    others = [p.comic_id for book, p in rows if p.comic_id != book.id]
    files = {c.id: c for c in db.scalars(select(Comic).options(*list_load()).where(Comic.id.in_(others)))} if others else {}
    return [(book, p, files.get(p.comic_id, book)) for book, p in rows]


def counted_in(file: Comic) -> dict:
    """What the page of a place in ``file`` is counted in (an EPUB's chapters, a PDF's pages)."""
    return {"page_count": file.page_count, **book_pages.facts(file)}


class Places(dict[int, ReadProgress]):
    """{book id: its newest place}; ``files``: the file of every place that is not in the book's own file."""

    def __init__(self, own: Iterable[tuple[int, ReadProgress]] = ()) -> None:
        super().__init__(own)
        self.files: dict[int, Comic] = {}

    @classmethod
    def of(cls, rows: list[tuple[Comic, ReadProgress, Comic]]) -> "Places":
        """From the rows of ``shelf``."""
        places = cls((book.id, p) for book, p, _file in rows)
        places.files = {book.id: file for book, _p, file in rows if file.id != book.id}
        return places

    def file(self, book: Comic) -> Comic:
        return self.files.get(book.id, book)

    def counted(self, book: Comic) -> dict:
        """What a card changes when its page is one of another file."""
        return counted_in(self.files[book.id]) if book.id in self.files else {}


def _key(p: ReadProgress) -> tuple:
    return bool(p.completed or p.page > 0), p.updated_at, p.page, -p.comic_id


def of_books(db: Session, user_id: int, ids: Collection[int]) -> Places:
    """The newest place of each listed item, for its card (one query more than ``progress_map``, however many)."""
    from ..api.common import progress_map

    places = Places(progress_map(db, user_id, list(ids)))
    if not ids:
        return places
    wanted = set(ids)
    others = (select(Comic, ReadProgress).options(*list_load())
              .join(ReadProgress, and_(ReadProgress.comic_id == Comic.id, ReadProgress.user_id == user_id))
              .where(COUNTS, Comic.book_id.is_not(None), Comic.missing.is_(False), Comic.trashed.is_(False),
                     Comic.file_role != ROLE_ATTACHMENT))
    if len(wanted) <= 900:  # else every place in another file of a book: they are few
        others = others.where(Comic.book_id.in_(wanted))
    for file, p in db.execute(others):
        if file.book_id in wanted and (file.book_id not in places or _key(p) > _key(places[file.book_id])):
            places[file.book_id], places.files[file.book_id] = p, file
    return places


def recent_series(db: Session, user_id: int, limit: int) -> list[int]:
    """The series read last, in any file of their items."""
    places = newest_places(user_id)
    return list(db.scalars(
        select(Comic.series_id).join(places, and_(places.c.book_id == Comic.id, places.c.newest == 1))
        .where(Comic.series_id.is_not(None), Comic.missing.is_(False))
        .group_by(Comic.series_id).order_by(func.max(places.c.updated_at).desc()).limit(limit)))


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
