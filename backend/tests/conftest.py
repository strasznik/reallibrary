import os
import shutil
import sys
import tempfile
from pathlib import Path

# Isolated data/library dirs for every test run — set before the app is imported.
_ROOT = Path(tempfile.mkdtemp(prefix="reallibrary-test-"))
os.environ["RC_DATA_DIR"] = str(_ROOT / "data")
os.environ["RC_LIBRARY_DIR"] = str(_ROOT / "library")
os.environ["RC_WATCH_ENABLED"] = "false"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema():
    """Every test file finds the tables, also when it is run on its own."""
    from app.db import create_schema, init_engine

    init_engine()
    create_schema()
    from app import settings_store
    from app.db import session_scope

    with session_scope() as db:  # the shared test database counts as set up (the wizard is tested apart)
        settings_store.set_setting(db, "_setup_done", True)
        # and as made with today's defaults (no old defaults stored by keep_old_defaults; tested apart)
        # and as a fresh install of today without a wizard answer: install language "en", nothing stored
        from app import install_language

        settings_store.set_setting(db, "_startup_passes_done",
                                   [settings_store.OLD_DEFAULTS_PASS, install_language.PASS])
    from app import jobs

    jobs.SETTLE_SECONDS, jobs.RETRY_DELAYS = 0, (0, 0)  # test files are written moments before the jobs read them
    from app.services import scanner

    scanner.COPY_QUIET_SECONDS = 0  # the same for scans: a file written by the test is complete (0 bytes still waits)
    jobs.LOCKED_RETRY_DELAYS = (0, 0)
    from app.services import item_search

    item_search.INLINE = 10 ** 9  # the search index is read at once whatever other tests left in the library


@pytest.fixture(autouse=True)
def _no_background_threads():
    """`with TestClient(app)` runs the real lifespan: without this, jobs.start would start the worker and the
    scheduler threads (running jobs other tests left queued, over the shared library, in the background) and
    jobs.stop would leave the module-level stop event set for the rest of the session.
    A MonkeyPatch of its own: a test's ``monkeypatch.undo()`` must not take this away (it did, and a test client
    started afterwards left real worker threads running for the rest of the session, taking other tests' jobs)."""
    from app import jobs, watcher

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(jobs, "start", lambda *a, **kw: None)
        mp.setattr(jobs, "stop", lambda *a, **kw: None)
        mp.setattr(watcher, "start", lambda *a, **kw: None)
        yield


@pytest.fixture(autouse=True)
def _fresh_login_throttle():
    """0.74: wrong sign-ins of one test never refuse another test's sign-in from the same test address."""
    from app.services import client_ip

    client_ip.login_throttle.clear()
    yield
    client_ip.login_throttle.clear()


@pytest.fixture(autouse=True)
def _comicvine_state():
    """0.45: the ComicVine pause, the ban count and a rejected key live in the module (and are stored in a setting):
    one test's ban never pauses another test's requests. The stored copy is read only by tests that ask for it."""
    from app.services import comicvine

    def reset():
        comicvine._paused_until, comicvine._pause_reason, comicvine._strikes = 0.0, "", 0
        comicvine._key_rejected, comicvine._pause_loaded = "", True
        comicvine._all.clear()  # the budget over all resources: one test's requests never count in another's

    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _ai_health(monkeypatch):
    """0.90: a provider's failure is remembered in the module (ai._down): one test's outage never skips another
    test's fallback. Retries of a passing fault and probes of a fallback are off unless a test turns them on."""
    from app.services import ai

    ai._down.clear()
    ai._probed_ok.clear()
    monkeypatch.setattr(ai, "TRANSIENT_DELAYS", ())
    monkeypatch.setattr(ai, "_probe", lambda settings: True)
    yield
    ai._down.clear()
    ai._probed_ok.clear()


@pytest.fixture(autouse=True)
def _fresh_dump_cache():
    """0.34: tests that narrow the Dump list (monkeypatch) leave no grouping behind for the next test."""
    from app.services import dump_cache, home_cache, unchanged

    dump_cache.invalidate("test start")
    home_cache.invalidate("test start")  # 0.36: nor a Home page
    unchanged.forget()
    yield
    dump_cache.wait_idle()  # 0.41: a grouping pass in its thread ends with the test
    dump_cache.invalidate("test end")
    home_cache.invalidate("test end")


@pytest.fixture(autouse=True)
def _plenty_of_disk(monkeypatch):
    """Uploads keep 10 GB free on the target disk (services/upload_guard.py); test folders live on whatever disk the
    machine has (a small /tmp), so tests see 1 TB free unless they set another value."""
    from app.services import upload_guard

    monkeypatch.setattr(upload_guard, "free_bytes", lambda folder: 1024 ** 4)


def pytest_sessionfinish(session, exitstatus):
    """The run's own temp root (data, library, trash) goes with the run: /tmp does not fill up with copies."""
    try:
        from app.db import get_engine

        get_engine().dispose()
    except Exception:  # noqa: BLE001 - cleanup only
        pass
    shutil.rmtree(_ROOT, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_background_pause():
    """0.51: "Pause background work" lives in the module (and a setting): each test starts without a pause and
    without held jobs; a test that pauses resumes in its own teardown."""
    import time

    from app import jobs
    from app.services import background_pause

    background_pause._until, background_pause._read_at = None, time.monotonic()
    jobs._held.clear()
    yield
    background_pause._until, background_pause._read_at = None, time.monotonic()
    jobs._held.clear()


@pytest.fixture(autouse=True)
def _no_service_alerts():
    """The external services' alerts live in the module (and a setting, saved by a timer thread): each test
    starts with none, no save of one test lands in another, and the stored copy is read only by tests that ask."""
    from app.services import service_alerts

    service_alerts.reset()
    yield
    service_alerts.reset()


@pytest.fixture
def polish_install():
    """The install language "pl" for one test (app/install_language.py): the Polish names on disk and Polish book
    tags. The shared test database is an English install (nothing stored): stored for the test (an app started by
    the test reads it at start) and taken away after it."""
    from app import install_language, settings_store
    from app.db import session_scope
    from app.models import Setting

    with session_scope() as db:
        settings_store.set_setting(db, install_language.SETTING, "pl")
    install_language.set_current("pl")
    yield
    with session_scope() as db:
        row = db.get(Setting, install_language.SETTING)
        if row is not None:
            db.delete(row)
    install_language.set_current(install_language.DEFAULT)
