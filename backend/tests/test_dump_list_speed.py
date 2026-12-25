"""The Dump list stays fast with hundreds of files still being copied (most
of them sharing the quick hash of an empty file, took many seconds per list; `identical_in_library` walked every such row
for every file). And the list comes in pages of about 100 files without cutting a group. Rows only, no files."""

from contextlib import contextmanager

from sqlalchemy import delete, event, select

from app.api import manage
from app.db import get_engine, session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import dump_cache, organizer
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.query_threads import foreground

N = 300


@contextmanager
def _counting():
    count = [0]

    def bump(*a, **kw):
        count[0] += foreground()

    event.listen(get_engine(), "before_cursor_execute", bump)
    try:
        yield count
    finally:
        event.remove(get_engine(), "before_cursor_execute", bump)


@contextmanager
def _rows(libs, prefix: str):  # noqa: F811
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        comics = []
        for i in range(N):
            empty = i % 10 != 0
            series = f"{prefix} Series {i % 25}"
            comics.append(Comic(
                path=f"{dump.path}/{prefix}/{series} {i:03}.cbz", library_id=dump.id, file_name=f"{series} {i:03}.cbz",
                file_ext=".cbz", file_size=0 if empty else 5000 + i, quick_hash=f"{prefix}-EMPTY" if empty else f"{prefix}{i}",
                full_hash=None if empty else f"{prefix}-full-{i}", series_name=series, number=str(i),
                number_value=float(i), format="issue", page_count=0 if empty else 20))
        db.add_all(comics)
        db.commit()
        ids = [c.id for c in comics]
    try:
        yield ids
    finally:
        with session_scope() as db:
            db.execute(delete(OrganizeItem).where(OrganizeItem.comic_id.in_(ids)))
            db.execute(delete(Comic).where(Comic.id.in_(ids)))


def _only(ids, monkeypatch):
    pending = organizer.pending_dump_comics
    monkeypatch.setattr(organizer, "pending_dump_comics", lambda db: [c for c in pending(db) if c.id in set(ids)])
    dump_cache.invalidate("test: only this test's files")


def _propose_all(ids):
    """0.32: the list proposes only the newest few itself; the dump_analyze job does the rest."""
    from app import jobs

    jobs.HANDLERS["dump_analyze"](jobs.JobContext(0), {"comic_ids": ids})


def test_identical_lookup_is_one_query_whatever_shares_the_quick_hash(libs, monkeypatch):  # noqa: F811
    with _rows(libs, "Speedq") as ids, session_scope() as db:
        comic = db.get(Comic, ids[1])  # one of 270 rows with the same (empty-file) quick hash, all in the Dump
        loaded = []
        on_load = lambda target, context: loaded.append(target.id)  # noqa: E731
        event.listen(Comic, "load", on_load)
        db.expire_all()
        comic = db.get(Comic, ids[1])
        try:
            with _counting() as count:
                assert organizer.identical_in_library(db, comic, read=False) is None
        finally:
            event.remove(Comic, "load", on_load)
        assert count[0] <= 1 and loaded == []  # none of the other 269 empty files is loaded
        with _counting() as count:
            assert organizer.library_match(db, comic, read=False) is None
        assert count[0] <= 3


def test_dump_list_queries_grow_linearly(libs, monkeypatch):  # noqa: F811
    with _rows(libs, "Speedl") as ids:
        _only(ids, monkeypatch)
        _propose_all(ids)
        with session_scope() as db, _counting() as count:
            out = manage.get_dump(db=db, user=None)
        assert len(out["items"]) == N
        # about 1-3 queries per file (existing series, cover sizes); 270 rows sharing a hash made it N x N before
        assert count[0] < 4 * N, count[0]


def test_pages_keep_groups_whole(libs, monkeypatch):  # noqa: F811
    with _rows(libs, "Speedp") as ids:
        _only(ids, monkeypatch)
        _propose_all(ids)
        with session_scope() as db:
            whole = manage.get_dump(db=db, user=None)
        assert whole["total"] == N and whole["pages"] == 1 and len(whole["items"]) == N
        seen: list[int] = []
        group_page: dict[str, int] = {}
        with session_scope() as db:
            first = manage.get_dump(page=1, per_page=100, db=db, user=None)
        pages = first["pages"]
        assert first["total"] == N and 2 <= pages <= 3
        for p in range(1, pages + 1):
            with session_scope() as db:
                out = manage.get_dump(page=p, per_page=100, db=db, user=None)
            assert out["page"] == p
            for item in out["items"]:
                assert group_page.setdefault(item["group"], p) == p  # a group never spans two pages
                seen.append(item["comic"]["id"])
            if p < pages:
                assert len(out["items"]) >= 100
        assert sorted(seen) == sorted(ids)  # every file on exactly one page
        with session_scope() as db:  # past the end: the last page
            assert manage.get_dump(page=99, per_page=100, db=db, user=None)["page"] == pages


@contextmanager
def _statements():
    seen: list[tuple[str, object]] = []

    def record(_conn, _cursor, statement, params, *_a):
        if foreground():
            seen.append((statement, params))

    event.listen(get_engine(), "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(get_engine(), "before_cursor_execute", record)


def test_the_list_asks_once_whether_the_books_changed_and_sees_a_change_the_next_time(libs, monkeypatch):  # noqa: F811
    """The entries only read, so one look at the library of books serves the whole answer; the next request looks
    again."""
    with session_scope() as db:
        shelf = organizer.books_library(db) or _books_lib(db, libs)
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        shelf_id = shelf.id
        book = Comic(library_id=shelf.id, path=f"{shelf.path}/Zyspeed/One.epub", file_name="Zyspeed Harbour 1.epub",
                     file_ext=".epub", file_size=9000, title="Zyspeed Harbour 1", series_name="Zyspeed Harbour",
                     format="book", language="en", creators_json='{"writer": ["Zyspeed Writer"]}')
        db.add(book)
        files = [Comic(library_id=dump.id, path=f"{dump.path}/Zyspeed/{n}.pdf", file_name=f"Zyspeed Harbour {n}.pdf",
                       file_ext=".pdf", file_size=5000 + n, title=f"Zyspeed Harbour {n}", series_name="Zyspeed Harbour",
                       format="book", language="en", creators_json='{"writer": ["Zyspeed Writer"]}', page_count=20)
                 for n in range(1, 9)]
        db.add_all(files)
        db.flush()
        book_id, ids = book.id, [c.id for c in files]
    try:
        _only(ids, monkeypatch)
        _propose_all(ids)

        def listed():
            with session_scope() as db, _statements() as seen:
                out = manage.get_dump(db=db, user=None)
            assert len(out["items"]) == len(ids)
            looks = [params for text, params in seen
                     if "count(comics.id)" in text and "max(comics.updated_at)" in text and shelf_id in params]
            entries = seen[next(n for n, (_t, p) in enumerate(seen) if (_t, p) == next(
                (t, p) for t, p in seen if "max(comics.updated_at)" in t and shelf_id in p)):]
            written = [t for t, _p in entries if not t.lstrip().upper().startswith("SELECT")]
            return {i["comic"]["id"]: (i["library_book"] or {}).get("book_id") for i in out["items"]}, len(looks), written

        found, looks, written = listed()
        assert found[ids[0]] == book_id and looks == 1 and written == []
        with session_scope() as db:  # another book: the file is no longer its other format
            book = db.get(Comic, book_id)
            book.title, book.series_name, book.file_name = "Zylantern Bell", "Zylantern", "Zylantern Bell.epub"
        dump_cache.invalidate("test: a book changed")
        found, looks, _written = listed()
        assert found[ids[0]] != book_id and looks == 1
    finally:
        with session_scope() as db:
            db.execute(delete(OrganizeItem).where(OrganizeItem.comic_id.in_(ids)))
            db.execute(delete(Comic).where(Comic.id.in_([*ids, book_id])))


def test_the_runs_of_a_name_are_found_by_the_index_and_are_the_same_ones(libs):  # noqa: F811
    names = ["zyrun", "zyrun@2016", "zyrun@2016-2", "zyrun@", "zyrunner", "zyrunner@2016", "zyruA", "zyrun2", "zyrun-x",
             "zy%n", "zy%n@1999", "zy_un", "zy_un@2001", "zyrun@ż", "zy", "zy@2020"]
    with session_scope() as db:
        library = db.scalar(select(Library).where(Library.is_dump.is_(False)).order_by(Library.id))
        db.add_all(Series(library_id=library.id, name=key, key=key) for key in names)
        db.flush()
        try:
            for asked in ("zyrun", "zyrunner", "zy%n", "zy_un", "zy", "zyru", "zyrun@2016"):
                want = [k for k in names if k == asked or k.startswith(asked + "@")]
                with _statements() as seen:
                    assert [s.key for s in organizer._library_runs(db, library.id, asked)] == want, asked
                text, params = seen[0]
                plan = " ".join(r[3] for r in db.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + text, params))
                assert "SCAN series" not in plan and "key" in plan, plan
                with organizer.grouping_pass(db):  # and the pass over the whole Dump gives the same ones
                    assert [s.key for s in organizer._library_runs(db, library.id, asked)] == want, asked
        finally:
            db.rollback()


def test_the_file_name_of_a_library_book_is_read_only_for_a_file_of_its_series(libs, monkeypatch):  # noqa: F811
    from app.services import formats, replace

    with session_scope() as db:
        library = db.scalar(select(Library).where(Library.is_dump.is_(False), Library.kind == "comic"))
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))

        def item(lib, series, name, n):
            return Comic(library_id=lib.id, path=f"{lib.path}/zytwin/{name}", file_name=name, file_ext=".cbz", number="1",
                         file_size=n, number_value=1.0, series_name=series, format="tpb", language="en", page_count=400)

        shelf = [item(library, f"Zytwin {n}", f"Zytwin {n} v01.cbz", n) for n in range(12)]
        shelf.append(item(library, "Zytwin 3", "Zytwin 3 Omnibus v01.cbz", 99))
        plain, thick = item(dump, "Zytwin 3", "Zytwin 3 v01 (new).cbz", 500), item(dump, "Zytwin 3", "Zytwin 3 Omnibus.cbz", 600)
        db.add_all([*shelf, plain, thick])
        db.flush()
        read = []
        monkeypatch.setattr(formats, "name_format", lambda name, real=formats.name_format: read.append(name) or real(name))
        index = replace.replacement_index(db)
        assert read == []
        for file, twin in ((plain, shelf[3]), (thick, shelf[-1])):  # an omnibus is never a better TPB, nor the reverse
            read.clear()
            assert replace.replacement_check(db, file, index) == (twin, [])
            assert set(read) <= {file.file_name, shelf[3].file_name, shelf[-1].file_name}
            assert replace.replacement_check(db, file) == (twin, [])  # the same without the kept index
        db.rollback()
