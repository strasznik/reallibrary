"""0.34: the Dump grouping is kept between requests (services/dump_cache.py) and dropped on every change that can
move a file to another group or in/out of the list. The invariant every test checks: what the list gets from the
cache is exactly what grouping the Dump from scratch gives (``dump_cache.compute`` in a fresh session)."""

import sqlite3
import time
from contextlib import contextmanager

import pytest
from sqlalchemy import event, select, update

from app import jobs
from app.api import manage
from app.config import get_config
from app.db import get_engine, session_scope
from app.models import Comic, ComicHash, DumpAction, Library, OrganizeItem, Series
from app.services import dump_actions, dump_cache, organizer
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.query_threads import foreground



@pytest.fixture(autouse=True)
def _independent_of_the_machines_speed(monkeypatch):
    """These tests check that a cached list equals a fresh grouping, so nothing may depend on how fast the runner is:
    - a pass slower than ``QUICK`` (a busy CI runner over the shared test Dump) lets the list serve a stale snapshot
      by design (0.41, tested in test_v0_41_dump_regroup);
    - the list proposes Dump files without a proposal itself for at most ``INLINE_SECONDS``: on a slow runner the
      first list proposes only part of what earlier tests left, the second list the rest, and the two differ."""
    monkeypatch.setattr(dump_cache, "QUICK", float("inf"))
    monkeypatch.setattr(manage, "INLINE_SECONDS", float("inf"))

def _fresh() -> dump_cache.Snapshot:
    with session_scope() as db:
        return dump_cache.compute(db)


def _cached() -> dump_cache.Snapshot:
    with session_scope() as db:
        return dump_cache.snapshot(db)


def _same(a: dump_cache.Snapshot, b: dump_cache.Snapshot) -> bool:
    return a.ids == b.ids and a.groups == b.groups and a.unproposed == b.unproposed


def _assert_current() -> dump_cache.Snapshot:
    cached = _cached()
    assert _same(cached, _fresh())
    return cached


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
def _without_events():
    """The cache as if nothing told it about writes: only the fingerprint and the TTL are left."""
    hooks = [("before_flush", dump_cache._before_flush), ("do_orm_execute", dump_cache._on_execute),
             ("after_commit", dump_cache._settled), ("after_rollback", dump_cache._settled),
             ("after_soft_rollback", dump_cache._settled)]
    from sqlalchemy.orm import Session

    for name, fn in hooks:
        event.remove(Session, name, fn)
    try:
        yield
    finally:
        for name, fn in hooks:
            event.listen(Session, name, fn)


_n = [0]


@pytest.fixture
def dump(libs):  # noqa: F811
    """A library run "Cachetest<n>" (2001, #1 in Comics) and four Dump files: #2 (en) and #3 (pl) of that series,
    one of another series, one without a proposal."""
    _n[0] += 1
    name = f"Cachetest{_n[0]}"
    with session_scope() as db:
        comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
        dump_lib = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        series = Series(library_id=comics_lib.id, name=name, key=name.lower(), year=2001)
        db.add(series)
        db.flush()
        db.add(Comic(path=f"{comics_lib.path}/{name}/{name} 001.cbz", library_id=comics_lib.id, series_id=series.id,
                     file_name=f"{name} 001.cbz", file_ext=".cbz", series_name=name, number="1", number_value=1.0,
                     year=2001, format="issue", language="en"))

        def add(file_name, series_name, number, lang, proposal=True):
            c = Comic(path=f"{dump_lib.path}/{name}/{file_name}", library_id=dump_lib.id, file_name=file_name,
                      file_ext=".cbz", series_name=series_name, number=str(number), number_value=float(number),
                      year=2001, format="issue", language=lang)
            db.add(c)
            db.flush()
            if proposal:
                db.add(OrganizeItem(comic_id=c.id, library_id=comics_lib.id, series=series_name, number=str(number),
                                    year=2001, format="issue"))
            return c.id

        ids = {"en": add(f"{name} 002 (2001).cbz", name, 2, "en"),
               "pl": add(f"{name} 003 (2001).cbz", name, 3, "pl"),
               "other": add(f"Othertest{_n[0]} 001 (2001).cbz", f"Othertest{_n[0]}", 1, "en"),
               "new": add(f"{name} 004 (2001).cbz", name, 4, "en", proposal=False)}
        ids["series"] = series.id
        ids["library"] = comics_lib.id
    _assert_current()  # cached once, before the change the test makes
    return ids


def _item(db, comic_id) -> OrganizeItem:
    return db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic_id))


# --- hits ------------------------------------------------------------------------------------------------------

def test_second_list_uses_the_cache(dump):
    dump_cache.invalidate("test")
    hits = dump_cache.stats["hits"]
    with _counting() as first, session_scope() as db:
        one = manage.get_dump(page=1, per_page=100, db=db, user=None)
    with _counting() as second, session_scope() as db:
        two = manage.get_dump(page=1, per_page=100, db=db, user=None)
    assert dump_cache.stats["hits"] > hits
    assert one == two
    assert second[0] < first[0]
    with _counting() as count, session_scope() as db:
        assert manage.dump_count(db=db, user=type("U", (), {"is_admin": True})())["count"] == one["total"]
    assert count[0] <= 6  # the fingerprint only


def test_cached_list_equals_the_uncached_grouping(dump):
    """The list's groups are dump_group_keys over every listed file, as before 0.34."""
    with session_scope() as db:
        listed = manage.get_dump(db=db, user=None)["items"]
        comics = [c for c in organizer.pending_dump_comics(db)
                  if c.id not in manage._accepted_comic_ids(db)]
        items = {i.comic_id: i for i in db.scalars(select(OrganizeItem))}
        old = organizer.dump_group_keys(db, [(items.get(c.id), c) for c in comics])
    assert {i["comic"]["id"]: i["group"] for i in listed} == {c.id: old[c.id] for c in comics}
    assert [i["comic"]["id"] for i in listed] == [c.id for c in sorted(comics, key=lambda c: c.added_at, reverse=True)]


# --- every change drops it -------------------------------------------------------------------------------------

def _group(snap, comic_id):
    return snap.groups.get(comic_id)


def test_propose(dump):
    with session_scope() as db:
        organizer.propose(db, db.get(Comic, dump["new"]))
    assert dump["new"] not in _assert_current().unproposed


def test_dump_analyze_job(dump):
    jobs.HANDLERS["dump_analyze"](jobs.JobContext(0), {"comic_ids": [dump["new"]]})
    assert dump["new"] not in _assert_current().unproposed


def test_edit_series(dump):
    before = _group(_cached(), dump["other"])
    with session_scope() as db:
        organizer.update_item(db, _item(db, dump["other"]), {"series": f"Cachetest{_n[0]}"}, propagate=False)
    after = _assert_current()
    assert _group(after, dump["other"]) != before and _group(after, dump["other"]) == _group(after, dump["en"])


def test_frame_edit_library(dump):
    before = _group(_cached(), dump["en"])
    with session_scope() as db:
        organizer.update_item(db, _item(db, dump["en"]), {"library_id": None})
    assert _group(_assert_current(), dump["en"]) != before


def test_edit_format(dump):
    before = _group(_cached(), dump["en"])
    with session_scope() as db:
        organizer.update_item(db, _item(db, dump["en"]), {"format": "tpb"}, propagate=False)
    assert _group(_assert_current(), dump["en"]) != before  # a TPB has no run


def test_language_change(dump):
    before = _cached()
    assert _group(before, dump["pl"]) != _group(before, dump["en"])
    with session_scope() as db:
        db.get(Comic, dump["pl"]).language = "en"
    after = _assert_current()
    assert _group(after, dump["pl"]) == _group(after, dump["en"])


def test_accept_bulk_update(dump):
    """Accepting marks the proposal "queued" in one UPDATE that keeps updated_at (jobs._mark_queued): the
    fingerprint does not see it, the session event does."""
    with session_scope() as db:
        jobs._mark_queued(db, [_item(db, dump["en"]).id])
    assert dump["en"] not in _assert_current().ids
    jobs.release_items("test", [_cached_item_id(dump["en"])])  # a text UPDATE puts it back
    assert dump["en"] in _assert_current().ids


def _cached_item_id(comic_id):
    with session_scope() as db:
        return _item(db, comic_id).id


def test_accept_is_invisible_without_the_events(dump):
    """Fails before: without the session events the cache keeps listing the accepted file (until the TTL)."""
    with _without_events():
        with session_scope() as db:
            jobs._mark_queued(db, [_item(db, dump["en"]).id])
        assert dump["en"] in _cached().ids  # stale
        assert dump["en"] not in _fresh().ids
    dump_cache.invalidate("test")


def test_pending_trash_and_trash_restore(dump):
    with session_scope() as db:
        dump_actions.record(db, dump_actions.TRASH, dump["other"], _item(db, dump["other"]).id)
    assert dump["other"] not in _assert_current().ids
    with session_scope() as db:
        for action in db.scalars(select(DumpAction).where(DumpAction.comic_id == dump["other"])):
            db.delete(action)
    assert dump["other"] in _assert_current().ids
    with session_scope() as db:  # what move_to_trash does to the row (without a real file)
        db.execute(update(Comic).where(Comic.id == dump["other"]).values(trashed=True, missing=True))
    assert dump["other"] not in _assert_current().ids
    with session_scope() as db:  # restore_item
        comic = db.get(Comic, dump["other"])
        comic.trashed, comic.missing = False, False
    assert dump["other"] in _assert_current().ids


def test_scan_adds_and_removes_dump_files(dump):
    with session_scope() as db:
        dump_lib = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        c = Comic(path=f"{dump_lib.path}/scan-added-{_n[0]}.cbz", library_id=dump_lib.id,
                  file_name=f"scan-added-{_n[0]}.cbz", file_ext=".cbz")
        db.add(c)
        db.flush()
        added = c.id
    assert added in _assert_current().ids
    with session_scope() as db:
        db.get(Comic, added).missing = True
    assert added not in _assert_current().ids


def test_series_rename_changes_the_run(dump):
    """A library series renamed (another series key): the Dump file no longer joins that run. Neither the Dump
    rows nor any count changes, only the session event tells."""
    before = _group(_cached(), dump["en"])
    assert before.endswith(f"|run{dump['series']}")
    with session_scope() as db:
        series = db.get(Series, dump["series"])
        series.name, series.key = f"Renamed{_n[0]}", f"renamed{_n[0]}"
    assert _group(_assert_current(), dump["en"]) != before


def test_series_rename_is_invisible_without_the_events(dump):
    before = _group(_cached(), dump["en"])
    with _without_events():
        with session_scope() as db:
            series = db.get(Series, dump["series"])
            series.name, series.key = f"Renamed{_n[0]}", f"renamed{_n[0]}"
        assert _group(_cached(), dump["en"]) == before  # stale: the fingerprint cannot see it
    dump_cache.invalidate("test")
    assert _group(_assert_current(), dump["en"]) != before


def test_uncommitted_changes_group_in_their_own_session(dump):
    with session_scope() as db:
        _item(db, dump["other"]).series = f"Cachetest{_n[0]}"
        db.flush()
        mine = dump_cache.snapshot(db)
        assert mine.groups[dump["other"]] == mine.groups[dump["en"]]
        assert dump_cache._snapshot is not mine
        db.rollback()
    assert _group(_assert_current(), dump["other"]) != _group(_cached(), dump["en"])


def test_unrelated_comic_change_keeps_the_cache(dump):
    snap = _cached()
    with session_scope() as db:
        db.get(Comic, dump["en"]).preview_json = "[]"  # previews, covers, hashes: not what groups read
    assert _cached() is snap


# --- safety nets -----------------------------------------------------------------------------------------------

def _raw(sql: str, *args) -> None:
    conn = sqlite3.connect(get_config().db_path)
    try:
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def test_write_outside_the_orm_is_seen_by_the_fingerprint(dump):
    before = _group(_cached(), dump["other"])
    _raw("UPDATE organize_items SET series = ?, updated_at = ? WHERE comic_id = ?", f"Cachetest{_n[0]}",
         "2099-01-01 00:00:00.000000", dump["other"])
    assert _group(_assert_current(), dump["other"]) != before


def test_ttl_ends_a_snapshot_nothing_else_could_see(dump, monkeypatch):
    snap = _cached()
    _raw("UPDATE comics SET language = 'en' WHERE id = ?", dump["pl"])  # no updated_at, no event
    assert _cached() is snap  # stale within the TTL
    # 0.45: past the TTL, nothing the cache can see changed: renewed; the safety net (a full pass in a thread,
    # every SAFETY_NET seconds) then picks up the write nothing saw
    monkeypatch.setattr(dump_cache, "time", type("T", (), {"monotonic": staticmethod(
        lambda: time.monotonic() + dump_cache.TTL + dump_cache.SAFETY_NET + 1)}))
    assert _cached() is snap
    dump_cache.wait_idle()
    after = _assert_current()
    assert after.groups[dump["pl"]] == after.groups[dump["en"]]


# --- the queries -----------------------------------------------------------------------------------------------

def test_siblings_join_comics_once(dump):
    statements = []

    def keep(conn, cursor, statement, *a):
        if foreground():
            statements.append(statement)

    with session_scope() as db:
        comic = db.get(Comic, dump["en"])
        event.listen(get_engine(), "before_cursor_execute", keep)
        try:
            found = organizer._dump_siblings(db, comic, {f"cachetest{_n[0]}"})
        finally:
            event.remove(get_engine(), "before_cursor_execute", keep)
        assert {c.id for _, c in found} >= {dump["pl"]}
        assert all(it.__dict__.get("comic") is c for it, c in found)
    query = next(s for s in statements if "organize_items" in s and "JOIN" in s)
    assert query.count("comics.id") >= 1 and "comics_1" not in query


def test_library_matches_equal_one_by_one(libs):  # noqa: F811
    with session_scope() as db:
        comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
        dump_lib = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        n = _n[0] = _n[0] + 1
        lib = Comic(path=f"{comics_lib.path}/lm{n}.cbz", library_id=comics_lib.id, file_name=f"lm{n}.cbz",
                    file_ext=".cbz", quick_hash=f"lmq{n}", full_hash=f"lmfull{n}", content_hash=f"lmpages{n}")
        old = Comic(path=f"{comics_lib.path}/lmold{n}.cbz", library_id=comics_lib.id, file_name=f"lmold{n}.cbz",
                    file_ext=".cbz", quick_hash=f"lmoq{n}", full_hash=f"lmofull{n}", content_hash=f"lmopages{n}")
        db.add_all([lib, old])
        db.flush()
        db.add_all([ComicHash(comic_id=old.id, kind="sha256", hash=f"lmwas{n}", origin="import"),
                    ComicHash(comic_id=old.id, kind="pages", hash=f"lmpwas{n}", origin="before_write")])
        specs = [(f"lmq{n}", f"lmfull{n}", None),  # identical
                 ("x", f"lmwas{n}", None),  # original (sha256 history)
                 ("y", f"other{n}", f"lmpages{n}"),  # same pages now
                 ("z", f"other2{n}", f"lmpwas{n}"),  # same pages before
                 ("w", None, f"nothing{n}"), (None, f"lmwas{n}", None)]  # none; history without a quick hash
        dumped = []
        for i, (q, f, p) in enumerate(specs):
            c = Comic(path=f"{dump_lib.path}/lm{n}-{i}.cbz", library_id=dump_lib.id, file_name=f"lm{n}-{i}.cbz",
                      file_ext=".cbz", quick_hash=q, full_hash=f, content_hash=p)
            db.add(c)
            dumped.append(c)
        db.flush()

        def key(m):
            return (m.comic.id, m.kind, m.origin) if m else None

        batch = organizer.library_matches(db, dumped)
        one = {c.id: organizer.library_match(db, c, read=False) for c in dumped}
        assert {k: key(v) for k, v in batch.items()} == {k: key(v) for k, v in one.items()}
        assert [key(batch[c.id])[1] if batch[c.id] else None for c in dumped] == \
            ["identical", "original", "pages", "pages", None, "original"]
        db.rollback()
