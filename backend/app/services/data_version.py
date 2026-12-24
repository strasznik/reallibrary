"""1.7: a change counter for open pages: the library's data was changed by something other than this page.

An AI client's write tools (api/mcp.py) change items, tags, lists and reading state while the user may have the
same pages open; so does the corrections review (``corrections``). Every such write ``bump()``s the counter; every
``/api/`` answer carries it in the header ``X-Data-Version`` (main.csrf_guard), and the jobs dock polls
``/api/jobs/active`` every 15 s on every page, so an open tab sees a new value within seconds and refreshes the library,
list and Home queries (frontend api.ts and dataVersion.ts). The value is "<start>-<n>": a restart starts a new value, which costs one extra refresh.

Memory only (one process per data folder, ``single_instance``): no database write and no disk access.
"""

from __future__ import annotations

import itertools
import threading
import time

HEADER = "X-Data-Version"

_lock = threading.Lock()
_start = format(int(time.time()), "x")
_counter = itertools.count(1)
_value = f"{_start}-0"


def current() -> str:
    return _value


def bump() -> str:
    global _value
    with _lock:
        _value = f"{_start}-{next(_counter)}"
        return _value
