"""Admin -> Updates and the admins' notices count over every comic: the numbers are kept while nothing was written, and a
change of anybody shows with the next question (services/unchanged.py)."""

import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, event, func, select, update

from app import settings_store
from app.db import get_engine, session_scope
from app.models import Comic, Library, Proposal, User
from app.security import hash_password
from app.services import proposals, unchanged, upgrades

H = {"X-Requested-With": "RealLibrary"}
LIBRARY = "Kept numbers"


@pytest.fixture
def ids():
    """Four comics of a library: matched to a series on ComicVine and without a writer, so the first task lists them."""
    with session_scope() as db:
        lib = Library(name=LIBRARY, path="/kept-numbers", kind="comics")
        db.add(lib)
        db.flush()
        rows = [Comic(library_id=lib.id, path=f"/kept-numbers/{n}.cbz", file_name=f"{n}.cbz", file_ext=".cbz",
                      format="issue", cv_volume_id=900 + n, summary="Two words") for n in range(4)]
        db.add_all(rows)
        db.flush()
        made = [c.id for c in rows]
        lib_id = lib.id
    unchanged.forget()
    yield made
    with session_scope() as db:
        db.execute(delete(Proposal).where(Proposal.comic_id.in_(made)))
        db.execute(delete(Comic).where(Comic.library_id == lib_id))
        db.execute(delete(Library).where(Library.id == lib_id))
        settings_store.set_setting(db, upgrades.DISMISSED, [])


@pytest.fixture
def client():
    from app.main import app

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "keptadmin")) is None:
            db.add(User(username="keptadmin", password_hash=hash_password("kept-pass-1"), is_admin=True))
    with TestClient(app) as c:
        c.headers.update(H)
        assert c.post("/api/auth/login", json={"username": "keptadmin", "password": "kept-pass-1"}).status_code == 200
        yield c


@pytest.fixture
def reads():
    """The statements that read comics, one after another."""
    seen: list[str] = []

    def note(conn, cursor, statement, *rest):
        if "FROM comics" in statement:
            seen.append(statement)

    event.listen(get_engine(), "before_cursor_execute", note)
    yield seen
    event.remove(get_engine(), "before_cursor_execute", note)


def _pages(c) -> dict:
    """What the three questions answer."""
    status = c.get("/api/auth/status").json()
    return {"tasks": {t["key"]: t for t in c.get("/api/admin/upgrades").json()},
            "descriptions": c.get("/api/admin/descriptions").json(),
            "notices": {k: status[k] for k in ("upgrades_pending", "proposals_pending", "corrections_pending")}}


def test_the_same_question_reads_no_comic_again(client, ids, reads):
    _pages(client)  # the very first question of an account notes the version it has seen: written after the count
    first = _pages(client)
    assert first["tasks"]["creators"]["count"] >= 4
    reads.clear()
    assert _pages(client) == first
    assert reads == []
    assert client.get("/api/admin/descriptions?min_words=2").json()["min_words"] == 2  # another question, not that answer
    assert reads


@pytest.mark.parametrize("write", ["orm", "sql", "field no shelf shows", "other program"])
def test_a_change_shows_with_the_next_question(client, ids, write):
    before = _pages(client)
    if write == "orm":
        with session_scope() as db:
            db.get(Comic, ids[0]).trashed = True
    elif write == "sql":
        with session_scope() as db:
            db.execute(update(Comic).where(Comic.id == ids[0]).values(trashed=True))
    elif write == "field no shelf shows":  # the Home page does not count these as a change
        with session_scope() as db:
            settings_store.set_setting(db, "_upgrade_checked_creators", [ids[0]])
    else:
        raw = sqlite3.connect(get_engine().url.database)
        raw.execute("UPDATE comics SET trashed = 1 WHERE id = ?", (ids[0],))
        raw.commit()
        raw.close()
    after = _pages(client)
    assert after["tasks"]["creators"]["count"] == before["tasks"]["creators"]["count"] - 1
    if write != "field no shelf shows":
        assert after["descriptions"]["short"] == before["descriptions"]["short"] - 1
    with session_scope() as db:
        settings_store.set_setting(db, "_upgrade_checked_creators", [])


def test_the_admins_own_click_shows_at_once(client, ids):
    with session_scope() as db:
        # values left waiting by other tests: a hidden task that has some is still announced
        db.execute(update(Proposal).where(Proposal.kind == "creators").values(status="rejected"))
        proposals.add(db, "description", ids[1], {"summary": "A longer description, found somewhere else."}, "ai")
        mine = db.scalar(select(func.max(Proposal.id)))
    before = _pages(client)
    assert before["notices"]["proposals_pending"] >= 1 and before["descriptions"]["proposals"] >= 1
    assert not before["tasks"]["creators"]["dismissed"]
    assert client.post("/api/admin/upgrades/creators/dismiss").status_code == 200
    hidden = _pages(client)
    assert hidden["tasks"]["creators"]["dismissed"]
    with session_scope() as db:
        assert hidden["notices"]["upgrades_pending"] == upgrades.pending(db)  # counted now
    assert hidden["notices"]["upgrades_pending"] == before["notices"]["upgrades_pending"] - 1
    with session_scope() as db:
        db.get(Proposal, mine).status = "rejected"
    after = _pages(client)
    assert after["notices"]["proposals_pending"] == before["notices"]["proposals_pending"] - 1
    assert after["descriptions"]["proposals"] == before["descriptions"]["proposals"] - 1


def test_a_session_with_writes_of_its_own_counts_for_itself(ids):
    def comics(db):
        return db.scalar(select(func.count(Comic.id)).where(Comic.id.in_(ids), Comic.trashed.is_(False)))

    with session_scope() as db:
        assert unchanged.answer(db, "test", comics) == 4
    with session_scope() as db:
        db.execute(update(Comic).where(Comic.id == ids[0]).values(trashed=True))
        assert unchanged.answer(db, "test", comics) == 3  # not committed: only this session sees it
        with session_scope() as other:
            assert unchanged.answer(other, "test", comics) == 4
        db.rollback()
        assert unchanged.answer(db, "test", comics) == 4


def test_a_write_while_the_answer_is_made_is_not_lost(ids):
    def slow(db):
        n = db.scalar(select(func.count(Comic.id)).where(Comic.id.in_(ids), Comic.trashed.is_(False)))
        with session_scope() as job:
            job.execute(update(Comic).where(Comic.id == ids[0]).values(trashed=True))
        return n

    def comics(db):
        return db.scalar(select(func.count(Comic.id)).where(Comic.id.in_(ids), Comic.trashed.is_(False)))

    with session_scope() as db:
        assert unchanged.answer(db, "test", slow) == 4
    with session_scope() as db:
        assert unchanged.answer(db, "test", comics) == 3


def test_kept_for_a_minute_and_only_a_few(ids, monkeypatch):
    made = []
    now = [1000.0]
    monkeypatch.setattr(unchanged.time, "monotonic", lambda: now[0])

    def ask(key="test"):
        with session_scope() as db:
            return unchanged.answer(db, key, lambda own: made.append(key) or len(made))

    assert (ask(), ask()) == (1, 1)
    now[0] += unchanged.TTL - 1
    assert ask() == 1
    now[0] += 1
    assert ask() == 2
    for n in range(100):
        ask(n)
    assert len(unchanged._kept) == unchanged.MAX


def test_a_restored_backup_drops_the_kept_numbers(client, ids, tmp_path):
    copy = tmp_path / "copy.db"
    engine = get_engine()
    with sqlite3.connect(copy) as dest, sqlite3.connect(engine.url.database) as src:
        src.backup(dest)
    with session_scope() as db:
        db.execute(update(Comic).where(Comic.id.in_(ids[:2])).values(trashed=True))
    before = _pages(client)["tasks"]["creators"]["count"]
    raw = engine.raw_connection()  # as services/backup.py puts a backup in place
    try:
        with sqlite3.connect(copy) as src:
            src.backup(raw.driver_connection)
    finally:
        raw.close()
    engine.dispose()
    assert _pages(client)["tasks"]["creators"]["count"] == before + 2
