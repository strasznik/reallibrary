"""1.7: work that may change the database only, never a file (the MCP write tools, api/mcp.py).

The write tools of an AI client go through the same services as the interface's editors, so every derived row
and cache is kept the way an edit by hand keeps it. Those services also write the app's own files after a change:
the sidecar next to the comic (``sidecar.write``), ComicInfo.xml inside the archive (``jobs.queue_comicinfo``: a
job that opens the file) and variant covers following their series folder (``variants.follow_all``). Inside
``scope()`` those three steps are skipped: the change stays in the database (the sidecar catches up at the item's
next sidecar write, an edit by hand or a scan of a changed file), no library disk wakes up and no job is queued.

Per thread, like ``audit.actor``: a request runs in one worker thread.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

_local = threading.local()


def active() -> bool:
    return bool(getattr(_local, "depth", 0))


@contextmanager
def scope() -> Iterator[None]:
    _local.depth = getattr(_local, "depth", 0) + 1
    try:
        yield
    finally:
        _local.depth -= 1
