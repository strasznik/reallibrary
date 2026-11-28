#!/usr/bin/env python3
"""Measures how the Dump copes with thousands of files that have no proposal yet: how long the Dump list
(``GET /api/dump?page=1&per_page=100``) takes, how long another writer waits for the database meanwhile, and how
many proposals per minute the ``dump_analyze`` job makes.

The scenario: many Dump files without a proposal (for example after a scan interrupted by a restart); proposing
them inline in one write transaction (every proposal reading every other one) would block every other writer with
"database is locked", so the list must stay fast and other writers must not wait long.

    backend/.venv/bin/python scripts/measure_dump_proposals.py                               # this checkout
    backend/.venv/bin/python scripts/measure_dump_proposals.py --backend /tmp/old/backend    # another version

Prints one JSON object. A step that does not finish within ``--max-seconds`` is reported with what it did by
then. Never touches a real library (everything lives in a new temporary folder, removed at the end).
"""

import argparse
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backend", default=str(Path(__file__).resolve().parents[1] / "backend"),
                        help="backend folder of the version to measure (default: this checkout)")
    parser.add_argument("--files", type=int, default=2000, help="Dump files without a proposal")
    parser.add_argument("--library", type=int, default=500, help="comics already in the Comics library")
    parser.add_argument("--skip-list", action="store_true", help="measure the dump_analyze job only")
    parser.add_argument("--max-seconds", type=float, default=120.0, help="time limit of each step")
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="rl-measure-dump-"))
    os.environ.update(RC_DATA_DIR=str(root / "data"), RC_LIBRARY_DIR=str(root / "library"),
                      RC_WATCH_ENABLED="false")
    sys.path.insert(0, args.backend)
    try:
        return _measure(args, root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _measure(args, root: Path) -> int:
    from app import jobs
    from app.api import manage
    from app.db import create_schema, get_engine, init_engine, session_scope
    from app.models import Comic, Library, OrganizeItem, Series
    from app.services import organizer
    from sqlalchemy import func, select, text

    jobs.enqueue = lambda *a, **kw: 0  # noqa: E731 - no workers here: queued jobs are not the measure
    init_engine()
    create_schema()
    lib_root = root / "library"
    with session_scope() as db:
        for name, kind, dump, order in (("Comics", "comic", False, 0), ("Manga", "manga", False, 1),
                                        ("Books", "book", False, 3), ("Dump", "comic", True, 99)):
            db.add(Library(name=name, path=str(lib_root / name), kind=kind, is_dump=dump, sort_order=order))
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as zf:
        zf.writestr("001.jpg", b"\xff\xd8" + b"0" * 64)
    with session_scope() as db:
        libs = {lib.name: lib for lib in db.scalars(select(Library))}
        comics_lib, dump = libs["Comics"], libs["Dump"]
        series = None
        for i in range(args.library):  # series half of the Dump files join (series_lead reads them)
            if i % 5 == 0:
                series = Series(library_id=comics_lib.id, name=f"Measure Series {i // 5}",
                                key=f"measure series {i // 5}")
                db.add(series)
                db.flush()
            db.add(Comic(path=f"{comics_lib.path}/Measure/{i:05}.cbz", library_id=comics_lib.id, series_id=series.id,
                         file_name=f"Measure Series {i // 5} {i:05}.cbz", file_ext=".cbz", file_size=100,
                         quick_hash=f"lib{i}", full_hash=f"libfull{i}", content_hash=f"libpages{i}",
                         series_name=f"Measure Series {i // 5}", number=str(i % 5 + 1), format="tpb",
                         page_count=150, language="en"))
        folder = Path(dump.path) / "Incoming"
        folder.mkdir(parents=True, exist_ok=True)
        for i in range(args.files):
            title = f"{'Measure' if (i // 5) % 2 else 'Dump'} Series {i // 5}"
            name = f"{title} v{i % 5 + 1:02} ({2000 + i % 20}).cbz"
            path = folder / name
            path.write_bytes(payload.getvalue() + i.to_bytes(4, "big"))
            db.add(Comic(path=str(path), library_id=dump.id, file_name=name, file_ext=".cbz",
                         file_size=path.stat().st_size, quick_hash=f"dump{i}", content_hash=f"dumppages{i}",
                         series_name=title, number=str(i % 5 + 1), year=2000 + i % 20,
                         format="tpb", page_count=150, language="en"))
    out: dict = {"backend": args.backend, "dump_files_without_proposal": args.files,
                 "library_comics": args.library}

    proposed = [0]
    real_propose = organizer.propose

    def counting(db, comic):
        proposed[0] += 1
        return real_propose(db, comic)

    organizer.propose = counting
    manage.propose = counting

    # another writer, every 0.2 s: how long it waits for the write lock while the list runs
    waits: list[float] = []
    stop = threading.Event()

    def writer():
        conn = get_engine().connect()
        while not stop.is_set():
            t0 = time.monotonic()
            try:
                conn.execute(text("INSERT OR REPLACE INTO settings (key, value) VALUES ('_measure', :v)"),
                             {"v": json.dumps(t0)})
                conn.commit()
                waits.append(time.monotonic() - t0)
            except Exception:  # noqa: BLE001 - "database is locked" after the busy timeout
                conn.rollback()
                waits.append(time.monotonic() - t0)
            time.sleep(0.2)
        conn.close()

    def timed(fn) -> dict:
        result: dict = {}

        def run():
            t0 = time.monotonic()
            try:
                fn()
                result["seconds"] = round(time.monotonic() - t0, 2)
            except Exception as exc:  # noqa: BLE001
                result["error"] = repr(exc)[:200]

        thread = threading.Thread(target=run, daemon=True)
        t0 = time.monotonic()
        thread.start()
        thread.join(args.max_seconds)
        if thread.is_alive():
            result["unfinished_after_seconds"] = round(time.monotonic() - t0, 1)
        return result

    def dump_list():
        with session_scope() as db:
            listed = manage.get_dump(page=1, per_page=100, db=db, user=None)
        out["list_items"] = len(listed["items"])

    waiter = threading.Thread(target=writer, daemon=True)
    waiter.start()
    step = timed(dump_list) if not args.skip_list else {"skipped": True}
    stop.set()
    waiter.join(5)
    step["proposals_made"] = proposed[0]
    step["other_writer_max_wait_s"] = round(max(waits), 2) if waits else None
    step["other_writer_writes"] = len(waits)
    out["dump_list"] = step
    if "unfinished_after_seconds" in step:
        print(json.dumps(out, indent=2))
        sys.stdout.flush()
        shutil.rmtree(root, ignore_errors=True)
        os._exit(0)  # the list still holds the database: nothing else can be measured

    with session_scope() as db:
        out["proposals_after_list"] = db.scalar(select(func.count(OrganizeItem.id)))
    proposed[0] = 0
    ctx = jobs.JobContext(0)

    def analyze():
        jobs.HANDLERS["dump_analyze"](ctx, {})

    step = timed(analyze)
    step["proposals_made"] = proposed[0]
    seconds = step.get("seconds") or step.get("unfinished_after_seconds")
    step["per_minute"] = round(proposed[0] / seconds * 60) if seconds else None
    out["dump_analyze"] = step
    if "unfinished_after_seconds" not in step:  # the steady state: every follow-up proposes the whole Dump again
        proposed[0] = 0
        step = timed(analyze)
        step["proposals_made"] = proposed[0]
        seconds = step.get("seconds") or step.get("unfinished_after_seconds")
        step["per_minute"] = round(proposed[0] / seconds * 60) if seconds else None
        out["dump_analyze_again"] = step
        if "unfinished_after_seconds" not in step:  # the page's poll once everything has its proposal
            out["dump_list_all_proposed"] = timed(dump_list)
    print(json.dumps(out, indent=2))
    sys.stdout.flush()
    if "unfinished_after_seconds" in step:
        shutil.rmtree(root, ignore_errors=True)
        os._exit(0)  # a step still runs in its thread
    return 0


if __name__ == "__main__":
    sys.exit(main())
