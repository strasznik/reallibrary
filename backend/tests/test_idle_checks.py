"""What the scheduler looks for again and again costs next to nothing when there is nothing to do: the marked rows have
an index of their own, and the files of all books are looked at with a few statements however many books there are."""

import pytest
from sqlalchemy import event, select, text

from app.db import get_engine, session_scope
from app.models import FMT_ATTACHMENT, FMT_BOOK, ROLE_ATTACHMENT, ROLE_FORMAT, Comic, Library
from app.services import book_versions, cv_pending, isbn_lookup


def _plan(query) -> str:
    sql = str(query.compile(get_engine(), compile_kwargs={"literal_binds": True}))
    with get_engine().connect() as conn:
        return "\n".join(row[3] for row in conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql))


def _asked(query) -> str:
    return _plan(query.where(Comic.isbn_lookup.is_(None)).with_only_columns(Comic.id, Comic.isbn, Comic.isbn_meta_json)
                 .order_by(Comic.id))


def test_marked_rows_are_found_by_their_own_index():
    marked = select(Comic.id).where(Comic.authors_dirty.is_(True)).order_by(Comic.id).limit(200)
    assert "ix_comics_authors_dirty" in _plan(marked)
    assert "ix_comics_cv_pending" in _plan(cv_pending.waiting_query())
    assert "ix_comics_isbn_waiting" in _asked(isbn_lookup.books_query())
    assert "ix_comics_isbn_waiting" in _asked(isbn_lookup.comics_query())


def test_books_to_link_are_found_by_the_index_after_statistics_of_a_busy_moment(tmp_path):
    """Statistics made while every book was marked (the first scan) must not lead back to the whole table."""
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{tmp_path}/s.db")
    Comic.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(Library.__table__.insert(), {"id": 1, "name": "Zz", "path": "/zz", "kind": "book"})
        conn.execute(Comic.__table__.insert(), [
            {"path": f"/zz/{n}", "library_id": 1, "file_name": str(n), "file_ext": ".epub", "authors_dirty": True}
            for n in range(500)])
        conn.execute(text("ANALYZE"))
        conn.execute(text("UPDATE comics SET authors_dirty = 0"))
    query = select(Comic.id).where(Comic.authors_dirty.is_(True)).order_by(Comic.id).limit(200)
    with engine.connect() as conn:
        plan = " ".join(row[3] for row in conn.exec_driver_sql(
            "EXPLAIN QUERY PLAN " + str(query.compile(engine, compile_kwargs={"literal_binds": True}))))
        assert "ix_comics_authors_dirty" in plan, plan
        assert conn.execute(query).all() == []
    engine.dispose()


# --- the files of books whose quality was not measured ----------------------------------------------------------------

@pytest.fixture
def books():
    """``add(name, ext, book, **columns)`` -> the row's id; the rows go with the test."""
    made: list[int] = []
    with session_scope() as db:
        lib = Library(name="Zz idle books", path="/zz-idle-books", kind="book")
        db.add(lib)
        db.flush()

        def add(name: str, ext: str, book: int | None = None, **columns) -> int:
            values = {"format": FMT_BOOK, "file_role": ROLE_FORMAT if book else "", "file_size": 100, "file_mtime": 7.5}
            row = Comic(path=f"/zz-idle-books/{name}{ext}", library_id=lib.id, file_name=name + ext, file_ext=ext,
                        book_id=book, **values | columns)
            db.add(row)
            db.flush()
            made.append(row.id)
            return row.id

        yield db, add, made
        for row in db.scalars(select(Comic).where(Comic.id.in_(made))).all():
            db.delete(row)
        db.flush()
        db.delete(lib)


MEASURED = {"quality_stamp": "100:7"}  # file_size:file_mtime of the rows above
# the other files of a book whose own file is an EPUB: (type, columns) each; the places whose label is to be measured
# (0 = the book's own file)
CASES = {
    "one format": ([(".pdf", {})], []),
    "two versions": ([(".epub", {})], [0, 1]),
    "two versions, one of them measured": ([(".epub", MEASURED)], [0]),
    "measured before the file changed": ([(".epub", {"quality_stamp": "99:7"})], [0, 1]),
    "measured, then touched": ([(".epub", MEASURED | {"file_mtime": 8.0})], [0, 1]),
    "a KEPUB is a version of an EPUB": ([(".kepub", {}), (".pdf", {})], [0, 1]),
    "two families of two": ([(".epub", {}), (".pdf", {}), (".pdf", {})], [0, 1, 2, 3]),
    "only the other format has versions": ([(".pdf", {}), (".pdf", MEASURED)], [1]),
    "a missing version": ([(".epub", {"missing": True})], []),
    "a version in the trash": ([(".epub", {"trashed": True, "missing": True})], []),
    "one version left of three": ([(".epub", {"missing": True}), (".epub", {"trashed": True}), (".pdf", {})], []),
    "an attachment of the same type": ([(".epub", {"file_role": ROLE_ATTACHMENT})], []),
    "an attachment by its format": ([(".epub", {"format": FMT_ATTACHMENT})], []),
}


def test_files_to_measure(books):
    db, add, made = books
    want = set()
    for n, (name, (files, places)) in enumerate(CASES.items()):
        own = add(f"{n:02} own", ".epub")
        ids = [own, *(add(f"{n:02} {i}", ext, own, **columns) for i, (ext, columns) in enumerate(files))]
        want |= {ids[p] for p in places}
    # the book itself is away: its files wait with it
    for columns in ({"missing": True}, {"trashed": True}):
        own = add(f"away {columns}", ".epub", **columns)
        add(f"away {columns} 1", ".epub", own)
        add(f"away {columns} 2", ".epub", own)
    # a loose attachment that files point at counts for nothing itself, its files still for each other
    own = add("loose", ".epub", file_role=ROLE_ATTACHMENT)
    want |= {add("loose 1", ".epub", own), add("loose 2", ".epub", own)}
    # a file whose book is gone
    add("orphan 1", ".epub", 10 ** 9)
    add("orphan 2", ".epub", 10 ** 9)

    found = book_versions.pending_ids(db)
    assert found == sorted(found)
    names = {c.id: c.file_name for c in db.scalars(select(Comic).where(Comic.id.in_(made)))}
    assert {names[i] for i in found if i in names} == {names[i] for i in want}
    # the same files as the book's own page groups
    for own in {c.id for c in db.scalars(select(Comic).where(Comic.id.in_(made), Comic.book_id.is_(None),
                                                             Comic.missing.is_(False), Comic.trashed.is_(False)))}:
        files = book_versions.files_of(db, db.get(Comic, own))
        slow = {c.id for v in book_versions.by_family(files).values() if len(v) > 1 for c in v
                if book_versions.needs_measure(c)}
        assert slow == {i for i in found if i in {c.id for c in files}}


def test_looking_for_files_to_measure_asks_no_question_per_book(books):
    db, add, _made = books

    def statements() -> int:
        seen = []
        listener = lambda *a: seen.append(a[2])  # noqa: E731
        event.listen(get_engine(), "before_cursor_execute", listener)
        try:
            book_versions.pending_ids(db)
        finally:
            event.remove(get_engine(), "before_cursor_execute", listener)
        return len(seen)

    counts = []
    for turn in range(2):
        for n in range(20):
            add(f"{turn} {n} b", ".epub", add(f"{turn} {n} a", ".epub"))
        counts.append(statements())
    assert counts[0] == counts[1] == 2
