"""0.45: one "database is locked" while the watcher reads its settings ended the watcher thread for
good (the read was outside the loop's try)."""

import threading

from sqlalchemy.exc import OperationalError

from app import settings_store, watcher


def test_a_locked_database_reading_the_settings_does_not_end_the_watcher(monkeypatch):
    stop = threading.Event()
    calls = []
    real = settings_store.all_settings

    def all_settings(db):
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("SELECT", {}, Exception("database is locked"))
        stop.set()  # the second round: the watcher is still alive; end the test
        return real(db)

    monkeypatch.setattr(settings_store, "all_settings", all_settings)
    monkeypatch.setattr(watcher, "_wait", lambda stop_event, seconds: None)
    t = threading.Thread(target=watcher._loop, args=(stop,), daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive() and len(calls) == 2  # went round again after the error
    assert watcher._status["state"] == "stopped"
