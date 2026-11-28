"""0.36 (A8): near the end of a comic the reader asks the server to extract the next one ahead
(``GET /comics/{id}/prepare?preload=1``). One preload at a time, only when no other extraction runs, and it gives
the extraction gate up as soon as another one waits: the comic being read never waits behind the next one. A reader
that opens the preloaded comic takes the extraction over."""

import threading
import time

import pytest

from app.db import session_scope
from app.services import archive, pages
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _comic(db, libs, name: str, n: int = 6):  # noqa: F811
    c = import_file(db, make_cbz(libs / "Comics" / "Preload" / f"{name}.cbz", pages=n))
    db.commit()
    return c


def _wait(cond, timeout: float = 10) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


@pytest.fixture
def slow_pages(monkeypatch):
    """Every page read takes a while, so the tests can act while an extraction runs."""
    real = archive.ZipContainer.read
    started = threading.Event()

    def read(self, name):
        started.set()
        time.sleep(0.05)
        return real(self, name)

    monkeypatch.setattr(archive.ZipContainer, "read", read)
    return started


def _state(comic, **kw) -> str:
    return pages.prepare(comic, **kw)["state"]


def test_preload_extracts_when_the_gate_is_free(libs):  # noqa: F811
    with session_scope() as db:
        nxt = _comic(db, libs, "Preload free 01")
        assert _state(nxt, preload=True) in ("extracting", "ready")
        _wait(lambda: pages.is_cached(nxt))
        assert _state(nxt) == "ready"


def test_preload_waits_for_nobody_and_gives_way(libs, slow_pages):  # noqa: F811
    with session_scope() as db:
        current = _comic(db, libs, "Preload yield current", n=4)
        nxt = _comic(db, libs, "Preload yield next", n=40)
        other = _comic(db, libs, "Preload yield other", n=4)
        slow_pages.clear()  # the scan read covers
        assert _state(nxt, preload=True) == "extracting"
        slow_pages.wait(5)  # the preload holds the gate now
        # a second preload while one runs: not started
        assert _state(other, preload=True) == "skipped"
        # the comic being read is opened (or needs extracting): the preload gives the gate up at its next page
        t0 = time.monotonic()
        assert _state(current) == "extracting"
        _wait(lambda: pages.is_cached(current))
        assert time.monotonic() - t0 < 1.5  # 4 pages of 0.05 s plus one page of the preload, not 40 pages
        _wait(lambda: nxt.id not in pages._PREPARE)  # the preload was dropped, nothing marked complete
        assert not pages.is_cached(nxt)
        assert pages._preloading.acquire(blocking=False)  # and the preload slot is free again
        pages._preloading.release()
        # opened later: extracted from the start like any comic
        assert _state(nxt) == "extracting"
        _wait(lambda: pages.is_cached(nxt), timeout=20)


def test_preload_never_starts_behind_a_running_extraction(libs, slow_pages):  # noqa: F811
    with session_scope() as db:
        current = _comic(db, libs, "Preload busy current", n=20)
        nxt = _comic(db, libs, "Preload busy next", n=4)
        slow_pages.clear()
        assert _state(current) == "extracting"
        slow_pages.wait(5)
        assert _state(nxt, preload=True) == "extracting"  # asked: a thread that finds the gate busy
        _wait(lambda: nxt.id not in pages._PREPARE)  # and drops it at once instead of queueing
        assert not pages.is_cached(nxt)
        _wait(lambda: pages.is_cached(current), timeout=20)


def test_a_reader_takes_the_preload_over(libs, slow_pages):  # noqa: F811
    with session_scope() as db:
        nxt = _comic(db, libs, "Preload adopt next", n=20)
        other = _comic(db, libs, "Preload adopt other", n=2)
        slow_pages.clear()
        assert _state(nxt, preload=True) == "extracting"
        slow_pages.wait(5)
        assert _state(nxt) == "extracting"  # the user pressed "Next": same extraction, now theirs
        assert pages._PREPARE[nxt.id]["preload"] is False
        assert _state(other) == "extracting"  # another extraction waits for it now, it does not give way
        _wait(lambda: pages.is_cached(nxt), timeout=20)
        _wait(lambda: pages.is_cached(other), timeout=20)
        assert _state(nxt) == "ready"
