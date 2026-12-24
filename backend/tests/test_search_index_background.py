"""The search index of a large library is read in the background (services/item_search.py): a search never waits for it
with a database connection in its hands, gets its answer from the rows until the index is there and from the index as it
is while the rows are compared. A database and a connection pool of its own. Made-up names."""

import threading
import time
from contextlib import contextmanager

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, insert, select, update
from sqlalchemy.orm import Session, sessionmaker

from app import db as app_db
from app.models import Base, Comic, Library, Series
from app.services import item_search

NAMES = ["Zzquill Harbour", "The Zzember Road", "Zzspider-Moth", "Żzółta Łąka"]


@pytest.fixture
def big(tmp_path, monkeypatch):
    """600 items of four series, more than a search reads itself; ``open`` gives sessions, ``hold`` stops the thread
    that reads the rows."""
    engine = create_engine(f"sqlite:///{tmp_path / 'big.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    event.listen(engine, "connect", app_db._set_sqlite_pragmas)
    Base.metadata.create_all(engine)
    with engine.begin() as con:
        con.execute(insert(Library.__table__), [{"id": 1, "name": "Zzcomics", "path": "/zz", "kind": "comic"}])
        con.execute(insert(Series.__table__), [
            {"id": i, "library_id": 1, "name": name, "key": f"zz{i}", "year": 1990 + i} for i, name in enumerate(NAMES, 1)])
        con.execute(insert(Comic.__table__), [
            {"id": n + 1, "library_id": 1, "path": f"/zz/{n}.cbz", "file_name": f"{NAMES[n % 4]} {n // 4 + 1:03d}.cbz",
             "file_ext": "cbz", "series_id": n % 4 + 1, "series_name": NAMES[n % 4], "number": str(n // 4 + 1),
             "number_value": float(n // 4 + 1), "creators_json": '{"writer": ["Ida Zzbrandt"]}'} for n in range(600)])
    monkeypatch.setattr(item_search, "INLINE", 100)
    monkeypatch.setattr(item_search, "_kept", item_search._Kept())

    class Big:
        go = threading.Event()  # set: the thread may read
        sessions = sessionmaker(bind=engine, expire_on_commit=False)

        @contextmanager
        def open(self):
            with self.sessions() as db:
                yield db
                db.commit()

        def find(self, text, **kw):
            with self.open() as db:
                assert db.scalar(select(func.count(Library.id))) == 1  # a request holds its connection by now
                return item_search.find(db, text, **kw)

        def settled(self):
            """The thread is done."""
            for _ in range(1000):
                if item_search._kept.ready and not item_search._kept.comparing.locked():
                    return True
                time.sleep(0.01)

    rows = item_search._rows

    def held(db, *args):
        if threading.current_thread().name == "search-index":
            assert big.go.wait(20)
        return rows(db, *args)

    big = Big()
    big.engine = engine
    monkeypatch.setattr(item_search, "_rows", held)
    big.go.set()
    yield big
    big.go.set()
    if item_search._kept.comparing.acquire(timeout=20):
        item_search._kept.comparing.release()
    engine.dispose()


def test_until_the_index_is_there_the_rows_answer(big):
    big.go.clear()
    early = {q: big.find(q) for q in ("zzquill harbour", "harbour zzquill 7", "ZZSPIDERMOTH 12", "zzolta laka",
                                      "zzbrandt ember", "zzember", "writer", "zznothing", "2", "%", "")}
    assert not item_search._kept.ready
    assert early["harbour zzquill 7"].items == (25,) and early["zzquill harbour"].series == (1,)
    assert early["zzolta laka"].items[:2] == (4, 8)  # letters of any alphabet
    assert early["writer"].items == early["zznothing"].items == ()  # the name of a role is no word of an item
    assert early["%"].items == ()  # no word at all
    assert not big.find("zzquell harbour", similar=True).items  # nothing similar yet
    big.go.set()
    assert big.settled()
    assert {q: big.find(q) for q in early} == early
    assert big.find("zzquell harbour", similar=True).similar


def test_a_common_word_is_answered_whole(big, monkeypatch):
    monkeypatch.setattr(item_search, "ORDERED", 20)
    big.go.clear()
    found = big.find("zz")
    assert len(found.items) == len(set(found.items)) == 600 and set(found.series) == {1, 2, 3, 4}
    assert big.find("zzquill").items[:20] == tuple(range(1, 81, 4))


def test_more_searches_than_connections(big):
    """The pool has fifteen connections. Of twenty-six searches at once none keeps one while it waits: all are answered,
    and so is everybody else."""
    big.go.clear()
    slow, plain = threading.Event(), item_search._plain
    answers, free = [], []

    def one(n):
        answers.append((n, big.find(f"zzquill {n}").items))

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(item_search, "_plain", lambda *args: (slow.wait(20), plain(*args))[1])
        threads = [threading.Thread(target=one, args=(n,)) for n in range(1, 27)]
        for t in threads:
            t.start()
        for _ in range(500):
            if len(item_search._kept.waiting) == 25:
                break
            time.sleep(0.01)
        assert len(item_search._kept.waiting) == 25 and not answers
        for _ in range(15 - big.engine.pool.checkedout()):  # the one that is answered now, and the thread that reads
            free.append(big.engine.connect())
        assert len(free) >= 13
        for con in free:
            con.close()
        slow.set()
        for t in threads:
            t.join(30)
    assert sorted(answers) == [(n, (4 * n - 3,)) for n in range(1, 27)]


def test_the_last_search_goes_first_and_too_many_are_sent_away(big, monkeypatch):
    big.go.clear()
    monkeypatch.setattr(item_search, "WAITING", 3)
    slow, order, away = threading.Event(), [], []
    plain = item_search._plain

    def answer(db, text, libraries):
        slow.wait(20)
        order.append(text)
        return plain(db, text, libraries)

    monkeypatch.setattr(item_search, "_plain", answer)

    def one(text):
        try:
            big.find(text)
        except HTTPException as exc:
            away.append((text, exc.status_code))

    threads = []
    for n, text in enumerate(("zza", "zzab", "zzabc", "zzabcd", "zzabcde")):
        threads.append(threading.Thread(target=one, args=(text,)))
        threads[-1].start()
        for _ in range(500):  # the first one is being answered, the others wait
            if item_search._kept.busy and len(item_search._kept.waiting) == min(n, 3):
                break
            time.sleep(0.01)
    time.sleep(0.05)
    slow.set()
    for t in threads:
        t.join(20)
    assert away == [("zzab", 503)] and order == ["zza", "zzabcde", "zzabcd", "zzabc"]


def test_a_comparison_blocks_no_search_and_no_commit(big):
    assert big.find("zzember").items and big.settled()
    big.go.clear()
    with big.engine.begin() as con:  # another program wrote: no event tells
        con.execute(update(Comic.__table__).where(Comic.__table__.c.id == 1).values(title="Zzbehind"))
        con.execute(update(Comic.__table__).where(Comic.__table__.c.id == 5).values(title="Zzbehind Two"))
    item_search._kept.read_at -= item_search.TTL + 1
    began = time.monotonic()
    assert big.find("zzbehind").items == () and item_search._kept.comparing.locked()
    with big.open() as db:
        db.get(Comic, 2).title = "Zznewest"
    assert big.find("zznewest").items == (2,)  # what a commit changes is found at once
    assert time.monotonic() - began < 5
    big.go.set()
    assert big.settled()
    assert big.find("zzbehind").items == (1, 5) and big.find("zznewest").items == (2,)


def test_an_older_row_of_the_comparison_never_wins(big, monkeypatch):
    big.find("zzember")
    assert big.settled()
    read, go = threading.Event(), threading.Event()
    rows = item_search._rows

    def late(db, *args):
        out = rows(db, *args)
        if threading.current_thread().name == "search-index" and not read.is_set():
            read.set()  # it has the rows as they were; now a request changes and removes some of them
            assert go.wait(20)
        return out

    monkeypatch.setattr(item_search, "_rows", late)
    with big.open() as db:
        db.get(Comic, 3).title = "Zzfirst"
    big.find("zzfirst")
    item_search.forget()
    item_search._kept.ready = True  # the index stays in use
    big.find("zzember")
    assert read.wait(20)
    with big.open() as db:
        db.get(Comic, 3).title = "Zzsecond"
        db.get(Comic, 7).missing = True
    assert big.find("zzsecond").items == (3,) and 7 not in big.find("zzspidermoth").items
    go.set()
    assert big.settled()
    assert big.find("zzsecond").items == (3,) and big.find("zzfirst").items == ()
    assert 7 not in big.find("zzspidermoth").items


def test_a_replaced_database_is_not_answered_from_the_old_index(big):
    big.find("zzember")
    assert big.settled()
    big.go.clear()
    with big.engine.begin() as con:
        con.execute(update(Comic.__table__).where(Comic.__table__.c.id == 1).values(title="Zzrestored"))
    item_search.forget()
    assert big.find("zzrestored").items == (1,) and not item_search._kept.ready
    item_search.forget()  # once more, while the rows are compared: that comparison does not count
    big.go.set()
    with item_search._kept.comparing:
        assert not item_search._kept.ready
    assert big.find("zzrestored").items == (1,) and big.settled()


def test_a_statement_that_sets_no_searched_column_asks_for_no_comparison(big):
    big.find("zzember")
    assert big.settled()
    with big.open() as db:
        db.execute(update(Comic).where(Comic.id < 9).values(trashed=True))
    assert not item_search._kept.stale()
    with big.open() as db:
        db.execute(update(Comic).where(Comic.id < 9).values(title="Zzmany"))
    assert item_search._kept.stale()
    big.find("zzmany")
    assert big.settled() and len(big.find("zzmany").items) == 8


def test_many_changes_are_left_to_the_thread(big):
    big.find("zzember")
    assert big.settled()
    big.go.clear()
    with big.open() as db:
        for comic in db.scalars(select(Comic).where(Comic.id <= 150)):
            comic.title = "Zzcrowd"
    assert big.find("zzcrowd").items == ()  # more than a search reads itself
    big.go.set()
    assert big.settled() and len(big.find("zzcrowd").items) == 150


def test_a_session_that_wrote_keeps_its_transaction(big):
    big.find("zzember")
    assert big.settled()
    with big.open() as db:
        db.get(Comic, 1).title = "Zzunsure"
        db.flush()
        item_search.find(db, "zzember")
        db.rollback()
        assert db.get(Comic, 1).title is None


def test_a_failed_reading_is_tried_again(big, monkeypatch, caplog):
    def broken(*_args):
        raise OSError("disk")

    with monkeypatch.context() as mp:
        mp.setattr(item_search, "_rows", broken)
        assert big.find("zzquill 1").items == (1,)  # from the rows
        with item_search._kept.comparing:
            pass
        assert not item_search._kept.ready and "search index failed" in caplog.text
    big.find("zzquill 1")
    assert big.settled() and big.find("zzquill 1").items == (1,)


def test_only_a_large_library_is_read_after_the_start(big, monkeypatch):
    monkeypatch.setattr(app_db, "session_scope", big.open)
    monkeypatch.setattr(item_search, "INLINE", 1000)
    item_search.warm()
    assert not item_search._kept.ready and not item_search._kept.comparing.locked()
    monkeypatch.setattr(item_search, "INLINE", 100)
    item_search.warm()
    assert big.settled() and len(item_search._kept.index) == 600


def test_the_sessions_of_the_app_still_hold_their_objects(big):
    """Giving the connection back expires nothing the request has loaded."""
    with big.sessions() as db:
        comic = db.get(Comic, 1)
        item_search.find(db, "zzember")
        assert not Session.object_session(comic).in_transaction() and "title" in comic.__dict__
