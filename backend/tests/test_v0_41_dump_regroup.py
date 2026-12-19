"""0.41: while background jobs write proposals, the Dump page's polls are not each made to regroup the whole Dump
(a pass of seconds per poll next to dump_analyze made pages wait for a minute). Background writes only make the
cached grouping stale for those polls: when the last pass was slow, the previous snapshot is served
("regrouping"), one pass at a time runs in a thread at most every REBUILD_EVERY seconds. A user's changes
(accept, trash, edits, restore, language) still show on the very next request."""

import threading
import time

import pytest
from sqlalchemy import select

from app.api import manage
from app.db import session_scope
from app.models import Comic, DumpAction
from app.services import dump_actions, dump_cache, organizer
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_34_dump_cache import _fresh, _item, _n, _same, dump  # noqa: F401 (fixture)

# pytest may load the 0.34 module a second time under another name: its fixture's names here start elsewhere
_n[0] = max(_n[0], 4100)

SLOW = 0.6  # seconds of the fake grouping pass (QUICK is set below it)


@pytest.fixture
def slow(monkeypatch):
    """compute takes SLOW seconds; records how many passes run at once and how many ran."""
    real = dump_cache.compute
    state = {"running": 0, "most": 0, "passes": 0, "gate": None}
    lock = threading.Lock()

    def compute(db):
        with lock:
            state["running"] += 1
            state["passes"] += 1
            state["most"] = max(state["most"], state["running"])
        try:
            if state["gate"] is not None:
                state["gate"].wait(10)
            time.sleep(SLOW)
            return real(db)
        finally:
            with lock:
                state["running"] -= 1

    monkeypatch.setattr(dump_cache, "compute", compute)
    monkeypatch.setattr(dump_cache, "QUICK", SLOW / 3)
    monkeypatch.setattr(dump_cache, "_last_seconds", 0.0)
    dump_cache.invalidate("test")
    with session_scope() as db:
        dump_cache.snapshot(db)  # one slow pass: the cache knows the Dump is slow to group
    return state


def _poll():
    started = time.monotonic()
    with session_scope() as db:
        snap, stale = dump_cache.snapshot_info(db, allow_stale=True)
    return snap, stale, time.monotonic() - started


def _background_proposal(comic_id):
    with dump_cache.background_writes(), session_scope() as db:
        organizer.propose(db, db.get(Comic, comic_id))


def test_background_proposals_do_not_make_polls_wait(dump, slow, monkeypatch):
    monkeypatch.setattr(dump_cache, "MAX_KEYS", 0)  # 0.42: the full passes (a patch would not reach compute)
    first, _stale, _t = _poll()
    _background_proposal(dump["new"])  # what dump_analyze writes
    snap, stale, took = _poll()
    assert stale and snap is first and took < SLOW / 2  # the previous grouping, no pass in the request
    assert dump["new"] in snap.unproposed
    # the list says so, and does not propose the file again (it has a proposal now)
    with session_scope() as db:
        out = manage.get_dump(page=1, frames=20, db=db, user=None)
        assert out["regrouping"] is True
        assert manage.dump_count(db=db, user=type("U", (), {"is_admin": True})())["count"] == len(first.ids)
    # after REBUILD_EVERY one poll starts a pass in a thread; the polls meanwhile do not wait for it
    monkeypatch.setattr(dump_cache, "REBUILD_EVERY", 0.0)
    gate = threading.Event()
    slow["gate"] = gate
    passes = slow["passes"]
    _snap, stale, took = _poll()
    assert stale and took < SLOW / 2
    for _ in range(3):
        _snap, stale, took = _poll()
        assert stale and took < SLOW / 2
    # the pass runs in a thread that may not have started yet on a busy machine: wait for it, then check it is one
    deadline = time.monotonic() + 5
    while slow["passes"] == passes and time.monotonic() < deadline:
        time.sleep(0.01)
    _poll()
    assert slow["passes"] == passes + 1  # one pass, however many polls
    gate.set()
    slow["gate"] = None
    assert dump_cache.wait_idle(10)
    snap, stale, _took = _poll()
    assert not stale and dump["new"] not in snap.unproposed
    assert _same(snap, _fresh())
    assert slow["most"] == 1


def _user_changes(dump):
    """(change, check) pairs: the user's actions and how the next list must show them."""
    def edit():
        with session_scope() as db:
            organizer.update_item(db, _item(db, dump["other"]), {"series": _item(db, dump["en"]).series},
                                  propagate=False)

    def trash():
        with session_scope() as db:
            dump_actions.record(db, dump_actions.TRASH, dump["pl"], _item(db, dump["pl"]).id)

    def restore():
        with session_scope() as db:
            for action in db.scalars(select(DumpAction).where(DumpAction.comic_id == dump["pl"])):
                db.delete(action)

    def accept():
        from app import jobs

        with session_scope() as db:
            jobs._mark_queued(db, [_item(db, dump["en"]).id])

    def language():
        with session_scope() as db:
            db.get(Comic, dump["new"]).language = "pl"

    return [
        (edit, lambda s: s.groups[dump["other"]] == s.groups[dump["en"]]),
        (trash, lambda s: dump["pl"] not in s.ids),
        (restore, lambda s: dump["pl"] in s.ids),
        (accept, lambda s: dump["en"] not in s.ids),
        (language, lambda s: True),
    ]


def test_user_changes_show_on_the_next_request(dump, slow, monkeypatch):
    for change, check in _user_changes(dump):
        _background_proposal(dump["new"])  # background writes pending: polls may be served stale...
        assert _poll()[1]
        change()  # ...but not after the user's change
        snap, stale, _took = _poll()
        assert not stale and check(snap) and _same(snap, _fresh()), change.__name__


def test_user_change_during_a_background_pass_waits_for_it_then_regroups(dump, slow, monkeypatch):
    monkeypatch.setattr(dump_cache, "MAX_KEYS", 0)  # 0.42: full passes (a patch is not held at the gate)
    monkeypatch.setattr(dump_cache, "REBUILD_EVERY", 0.0)
    _background_proposal(dump["new"])
    gate = threading.Event()
    slow["gate"] = gate
    assert _poll()[1]  # starts the background pass, held at the gate
    with session_scope() as db:
        organizer.update_item(db, _item(db, dump["other"]), {"series": _item(db, dump["en"]).series}, propagate=False)
    result = {}
    waiting = threading.Thread(target=lambda: result.update(zip(("snap", "stale", "took"), _poll())))
    waiting.start()
    time.sleep(0.2)
    assert waiting.is_alive()  # the user's next list waits for the pass running (never two at once)...
    slow["gate"] = None
    gate.set()
    waiting.join(10)
    assert not result["stale"] and _same(result["snap"], _fresh())  # ...and then shows the edit
    assert result["snap"].groups[dump["other"]] == result["snap"].groups[dump["en"]]
    assert slow["most"] == 1


def test_one_pass_at_a_time_under_concurrent_polls(dump, slow, monkeypatch):
    monkeypatch.setattr(dump_cache, "REBUILD_EVERY", 0.0)
    errors = []
    writing = threading.Lock()  # the writes one by one (one proposal per file); the polls all at once

    def poll_and_write(i):
        try:
            if i % 3 == 0:
                with writing, dump_cache.background_writes(), session_scope() as db:
                    _item(db, dump["other"]).title = f"Background {i}"
            if i % 5 == 0:
                dump_cache.invalidate("user")  # a user write: these polls must wait, never run beside a pass
            _poll()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=poll_and_write, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert dump_cache.wait_idle(10)
    assert not errors and slow["most"] == 1


def test_a_small_dump_still_groups_in_the_request(dump, monkeypatch):
    """A quick pass is made in the request as before 0.41: a proposal shows in its group at once."""
    # "quick" by definition here: the real pass over the shared test Dump may take over a second on a busy CI runner
    monkeypatch.setattr(dump_cache, "QUICK", float("inf"))
    dump_cache.invalidate("test")
    _poll()
    _background_proposal(dump["new"])
    snap, stale, _took = _poll()
    assert not stale and dump["new"] not in snap.unproposed and _same(snap, _fresh())


def test_strict_callers_never_get_a_stale_snapshot(dump, slow):
    _background_proposal(dump["new"])
    assert _poll()[1]
    with session_scope() as db:
        snap = dump_cache.snapshot(db)  # frame checks, AI frames: the grouping as it is now
    assert dump["new"] not in snap.unproposed and _same(snap, _fresh())
