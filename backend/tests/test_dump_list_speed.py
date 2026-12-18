"""The Dump list stays fast with hundreds of files still being copied (most
of them sharing the quick hash of an empty file, took many seconds per list; `identical_in_library` walked every such row
for every file). And the list comes in pages of about 100 files without cutting a group. Rows only, no files."""

from contextlib import contextmanager

from sqlalchemy import delete, event, select

from app.api import manage
from app.db import get_engine, session_scope
from app.models import Comic, Library, OrganizeItem
from app.services import dump_cache, organizer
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
