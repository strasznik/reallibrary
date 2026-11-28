#!/usr/bin/env python3
"""Measures how long accepted Dump files take to leave the Dump list and to be moved into the library while a
long job keeps the main worker busy, and which jobs the accepts start.

The scenario: an accept with "Write metadata into the file" ticked queues a ComicInfo.xml rewrite of a large
CBZ, which is slow on a hard drive; the next accepts (little real work each) must not wait behind it or stay in the
Dump list meanwhile, and must not start the follow-up chain (dump_analyze, duplicates, tag_suggestions, ...) once
per accept. Here the rewrite is a stand-in that sleeps ``--busy``
seconds the first time (later writes return at once); the accepts go through the real API functions
(``POST /dump/apply``, ``GET /dump``) and the real job workers, on a temporary library and database.

    backend/.venv/bin/python scripts/measure_accept.py                               # this checkout
    backend/.venv/bin/python scripts/measure_accept.py --backend /tmp/main/backend   # another version

Prints one JSON object: per accept, seconds from the click until the item is gone from the list and until the
file is in its library folder; then the jobs created, by type, once everything is idle. Never touches a real
library (everything lives in a new temporary folder).
"""

import argparse
import io
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backend", default=str(Path(__file__).resolve().parents[1] / "backend"),
                        help="backend folder of the version to measure (default: this checkout)")
    parser.add_argument("--busy", type=float, default=20.0, help="seconds the long main-worker job runs")
    parser.add_argument("--accepts", type=int, default=4, help="files accepted one by one (the first starts "
                        "the long job)")
    parser.add_argument("--gap", type=float, default=2.0, help="seconds between two accepts")
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="rl-measure-"))
    os.environ.update(RC_DATA_DIR=str(root / "data"), RC_LIBRARY_DIR=str(root / "library"),
                      RC_WATCH_ENABLED="false")
    sys.path.insert(0, args.backend)
    from app import jobs
    from app.api.manage import ApplyIn, apply_items, get_dump
    from app.db import create_schema, init_engine, session_scope
    from app.models import Comic, Job, Library, OrganizeItem, User
    from app.services import organizer, scanner
    from PIL import Image
    from sqlalchemy import select

    init_engine()
    create_schema()
    lib_root = root / "library"
    with session_scope() as db:
        db.add_all([Library(name="Comics", path=str(lib_root / "Comics"), kind="comic"),
                    Library(name="Dump", path=str(lib_root / "Dump"), kind="comic", is_dump=True)])
        db.add(User(username="measure", password_hash="x", is_admin=True))

    sources: dict[int, Path] = {}
    with session_scope() as db:
        libraries = list(db.scalars(select(Library)))
        for n in range(args.accepts):
            path = lib_root / "Dump" / f"Measure {n + 1:03d}.cbz"
            path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(path, "w") as zf:
                for page in range(3):
                    buf = io.BytesIO()
                    Image.new("RGB", (60, 90), (n * 30, page * 40, 20)).save(buf, "JPEG")
                    zf.writestr(f"{page:03d}.jpg", buf.getvalue())
            comic = scanner.process_file(db, scanner.library_for_path(libraries, path), path, path.stat())
            organizer.ensure_full_hash(comic)
            item = organizer.propose(db, comic)
            organizer.update_item(db, item, {"publisher": "Measure", "series": "Measure"})
            db.flush()
            sources[item.id] = path

    calls = []

    def long_job(ctx, params):
        calls.append(params)
        if len(calls) == 1:
            jobs._stop.wait(args.busy)
        return "stand-in for a ComicInfo.xml rewrite"

    jobs.HANDLERS["write_comicinfo"] = long_job
    jobs.start(initial_scan=False)

    def user(db):
        return db.scalar(select(User))

    def accept(item_id: int) -> None:
        with session_scope() as db:  # "Write metadata into the file" ticked, as in the scenario
            apply_items(ApplyIn(item_ids=[item_id], write_comicinfo_items=[item_id]), db, user(db))
        clicked[item_id] = time.monotonic()

    clicked: dict[int, float] = {}
    hidden: dict[int, float] = {}
    moved: dict[int, float] = {}
    pending = list(sources)
    start = time.monotonic()
    accept(pending.pop(0))
    busy_started = None
    deadline = start + args.busy + args.gap * args.accepts + 60
    while (len(hidden) < len(sources) or len(moved) < len(sources)) and time.monotonic() < deadline:
        with session_scope() as db:
            if busy_started is None and db.scalar(select(Job.id).where(Job.type == "write_comicinfo",
                                                                       Job.status == "running")):
                busy_started = time.monotonic()
        if pending and busy_started is not None and time.monotonic() >= busy_started + 1.0 + args.gap * (
                len(clicked) - 1):
            accept(pending.pop(0))
        with session_scope() as db:
            listed = {i["id"] for i in get_dump(db=db, user=user(db))["items"]}
            for item_id, at in clicked.items():
                if item_id not in hidden and item_id not in listed:
                    hidden[item_id] = time.monotonic() - at
                if item_id not in moved:
                    comic = db.get(Comic, db.get(OrganizeItem, item_id).comic_id)
                    if not sources[item_id].exists() and Path(comic.path).exists() and not comic.library.is_dump:
                        moved[item_id] = time.monotonic() - at
        time.sleep(0.05)

    # every job the accepts started, once the workers are idle (and the follow-up's quiet period, where there is
    # one, is over)
    idle_deadline = time.monotonic() + args.busy + 90
    while time.monotonic() < idle_deadline:
        with session_scope() as db:
            busy = db.scalar(select(Job.id).where(Job.status.in_(["queued", "running"])).limit(1))
        if busy is None and getattr(jobs, "_follow_up_due", None) is None:
            break
        time.sleep(0.2)
    with session_scope() as db:
        created: dict[str, int] = {}
        for job in db.scalars(select(Job).order_by(Job.id)):
            created[job.type] = created.get(job.type, 0) + 1
        sequence = [f"{job.type}({job.status})" for job in db.scalars(select(Job).order_by(Job.id))]
    jobs.stop()

    rows = [{"item": item_id, "accepted_at_s": round(clicked[item_id] - start, 2),
             "gone_from_list_after_s": round(hidden[item_id], 2) if item_id in hidden else None,
             "moved_on_disk_after_s": round(moved[item_id], 2) if item_id in moved else None}
            for item_id in clicked]
    def worst(key: str) -> float | None:  # None: some accept never got there before the deadline
        values = [r[key] for r in rows]
        return None if None in values else max(values)

    print(json.dumps({"backend": args.backend, "busy_s": args.busy, "accepts": rows,
                      "max_gone_s": worst("gone_from_list_after_s"), "max_moved_s": worst("moved_on_disk_after_s"),
                      "jobs_created": created, "comicinfo_writes": [c.get("comic_ids") for c in calls],
                      "job_sequence": sequence}, indent=2))
    shutil.rmtree(root, ignore_errors=True)
    return 0 if len(hidden) == len(moved) == len(sources) else 1


if __name__ == "__main__":
    sys.exit(main())
