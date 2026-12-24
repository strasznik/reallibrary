"""Query counting in tests: a test counts its own queries (and its test client's request threads), never those of
a background thread an earlier test or the app left running (a Dump regroup, the unreadable-file recorder, job
workers). On a busy CI runner such a thread queries the same engine while a test counts, and the count is off."""

import threading

BACKGROUND = ("dump-regroup", "unreadable-record", "watcher", "video-thumb-watch", "podcast-extract-watch",
              "search-index",
              "prepare-", "offline-", "whisper-request", "ollama-pull",
              "worker", "fast_worker", "ai_worker", "media_worker", "scheduler")  # jobs.start's threads


def foreground() -> bool:
    """True for a query the test itself (or its request) makes."""
    return not threading.current_thread().name.startswith(BACKGROUND)
