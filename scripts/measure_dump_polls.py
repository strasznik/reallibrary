#!/usr/bin/env python3
"""Times the Dump page's polls while ``dump_analyze`` writes proposals (0.41).

The scenario: a Dump of thousands of files in thousands of frames while ``dump_analyze`` runs; each proposal makes
the cached grouping stale, so the polls of ``GET /api/dump?page=1&frames=20`` and ``/api/dump/count`` must not group
the whole Dump again next to the CPU-bound job.

This builds a temporary Dump of ``--files`` files without proposals (frames of ``--per-frame`` volumes), starts
the ``dump_analyze`` job in a thread as the job runner of the measured version would run it, and polls the two
endpoints like the page does (both every ``--interval`` seconds) for ``--seconds`` seconds. Prints one JSON
object: per endpoint the number of polls, median and max seconds, and how many answers said ``regrouping``.

    backend/.venv/bin/python scripts/measure_dump_polls.py                               # this checkout
    backend/.venv/bin/python scripts/measure_dump_polls.py --backend /tmp/old/backend    # another version

Never touches a real library (everything lives in a new temporary folder, removed at the end).
"""

import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from contextlib import nullcontext
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backend", default=str(Path(__file__).resolve().parents[1] / "backend"),
                        help="backend folder of the version to measure (default: this checkout)")
    parser.add_argument("--files", type=int, default=9000, help="Dump files without a proposal")
    parser.add_argument("--per-frame", type=int, default=3, help="volumes of one series in the Dump (one frame)")
    parser.add_argument("--seconds", type=float, default=90.0, help="how long to poll while the job runs")
    parser.add_argument("--interval", type=float, default=2.0, help="seconds between two polls of the page")
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="rl-measure-polls-"))
    os.environ.update(RC_DATA_DIR=str(root / "data"), RC_LIBRARY_DIR=str(root / "library"),
                      RC_WATCH_ENABLED="false")
    sys.path.insert(0, args.backend)
    try:
        out = _measure(args, root)
        print(json.dumps(out, indent=2))
        sys.stdout.flush()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    os._exit(0)  # the job may still run in its thread


def _measure(args, root: Path) -> dict:
    from sqlalchemy import func, select

    from app import jobs
    from app.api import manage
    from app.db import create_schema, init_engine, session_scope
    from app.models import Comic, Library, OrganizeItem
    from app.services import dump_cache

    jobs.enqueue = lambda *a, **kw: 0  # noqa: E731 - no workers here: queued follow-ups are not the measure
    init_engine()
    create_schema()
    lib_root = root / "library"
    with session_scope() as db:
        for name, kind, dump, order in (("Comics", "comic", False, 0), ("Manga", "manga", False, 1),
                                        ("Books", "book", False, 3), ("Dump", "comic", True, 99)):
            db.add(Library(name=name, path=str(lib_root / name), kind=kind, is_dump=dump, sort_order=order))
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        folder = Path(dump.path) / "Incoming"
        folder.mkdir(parents=True, exist_ok=True)
        for i in range(args.files):  # rows only: the list and the job read the database, not the files
            title = f"Poll Series {i // args.per_frame}"
            name = f"{title} v{i % args.per_frame + 1:02} ({2000 + i % 20}).cbz"
            db.add(Comic(path=str(folder / name), library_id=dump.id, file_name=name, file_ext=".cbz", file_size=100,
                         quick_hash=f"dump{i}", content_hash=f"dumppages{i}", series_name=title,
                         number=str(i % args.per_frame + 1), year=2000 + i % 20, format="tpb", page_count=150,
                         language="en"))
    out: dict = {"backend": args.backend, "dump_files": args.files, "per_frame": args.per_frame,
                 "seconds": args.seconds}
    # the Dump list proposes the newest few itself on its first read; then a grouping pass on its own
    with session_scope() as db:
        t0 = time.monotonic()
        manage.get_dump(page=1, frames=20, db=db, user=None)
        out["first_list_s"] = round(time.monotonic() - t0, 2)
    with session_scope() as db:
        t0 = time.monotonic()
        dump_cache.compute(db)
        out["one_grouping_pass_s"] = round(time.monotonic() - t0, 2)

    background = getattr(dump_cache, "background_writes", None)  # 0.41: how the job runner runs this job
    done = threading.Event()

    def analyze():
        with background() if background else nullcontext():
            jobs.HANDLERS["dump_analyze"](jobs.JobContext(0), {})
        done.set()

    threading.Thread(target=analyze, daemon=True).start()
    timings: dict[str, list[float]] = {"dump": [], "count": []}
    regrouping = [0]
    user = type("U", (), {"is_admin": True})()

    def poll(kind: str):
        t0 = time.monotonic()
        with session_scope() as db:
            if kind == "dump":
                regrouping[0] += bool(manage.get_dump(page=1, frames=20, db=db, user=None).get("regrouping"))
            else:
                manage.dump_count(db=db, user=user)
        timings[kind].append(time.monotonic() - t0)

    started = time.monotonic()
    pending: list[threading.Thread] = []
    while time.monotonic() - started < args.seconds:
        for kind in ("dump", "count"):  # the page asks both at once
            t = threading.Thread(target=poll, args=(kind,), daemon=True)
            t.start()
            pending.append(t)
        time.sleep(args.interval)
    for t in pending:
        t.join(max(1.0, args.seconds))
    with session_scope() as db:
        out["proposals_made"] = db.scalar(select(func.count(OrganizeItem.id)))
    out["job_finished"] = done.is_set()
    for kind, values in timings.items():
        out[kind] = {"polls": len(values), "median_s": round(statistics.median(values), 2) if values else None,
                     "max_s": round(max(values), 2) if values else None}
    out["dump"]["regrouping_answers"] = regrouping[0]
    return out


if __name__ == "__main__":
    main()
