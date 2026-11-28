#!/usr/bin/env python3
"""Measures the Dump page's poll on a large Dump with proposals: ``GET /api/dump?page=1&per_page=100`` and
``GET /api/dump/count`` (0.39: ``--frames 20``: ``?page=1&frames=20``), the first call (cold) and the next ones (warm), with the number of SQL statements each.

The scenario: a Dump of thousands of files polled by the page every few seconds; the costly part is the grouping
of every Dump file (``organizer.dump_group_keys``), which must not be done again on every request. 0.34 keeps that grouping between requests
(``services/dump_cache.py``).

    backend/.venv/bin/python scripts/measure_dump_list.py                               # this checkout
    backend/.venv/bin/python scripts/measure_dump_list.py --backend /tmp/old/backend    # another version

Prints one JSON object. Never touches a real library (a new temporary folder, removed at the end).
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backend", default=str(Path(__file__).resolve().parents[1] / "backend"),
                        help="backend folder of the version to measure (default: this checkout)")
    parser.add_argument("--files", type=int, default=5000, help="Dump files")
    parser.add_argument("--proposals", type=int, default=4800, help="of them with a proposal")
    parser.add_argument("--group", type=int, default=300, help="files per series")
    parser.add_argument("--library", type=int, default=600, help="comics already in the Comics library")
    parser.add_argument("--warm", type=int, default=3, help="warm calls of each endpoint")
    parser.add_argument("--frames", type=int, default=0,
                        help="0.39: page 1 as that many frames (GET /dump?frames=N) instead of per_page=100 files")
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="rl-measure-dumplist-"))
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
    from sqlalchemy import event, select

    jobs.enqueue = lambda *a, **kw: 0  # noqa: E731 - no workers here
    jobs.queue_dump_analysis = lambda *a, **kw: None  # the files left without a proposal stay "analysing"
    manage.INLINE_PROPOSALS = 0  # and the list proposes none itself: every call sees the same Dump
    init_engine()
    create_schema()
    lib_root = root / "library"
    with session_scope() as db:
        for name, kind, dump, order in (("Comics", "comic", False, 0), ("Manga", "manga", False, 1),
                                        ("Dump", "comic", True, 99)):
            db.add(Library(name=name, path=str(lib_root / name), kind=kind, is_dump=dump, sort_order=order))
    groups = max(1, args.files // args.group)
    with session_scope() as db:
        libs = {lib.name: lib for lib in db.scalars(select(Library))}
        comics_lib, manga_lib, dump = libs["Comics"], libs["Manga"], libs["Dump"]
        for i in range(args.library):  # runs of half of the Dump's series are in the library already
            g = i % groups
            if g % 2:
                continue
            year = 1990 + (i % 3) * 10
            key = f"measure series {g}" + ("" if i % 3 == 0 else f"@{year}")
            series = db.scalar(select(Series).where(Series.library_id == comics_lib.id, Series.key == key))
            if series is None:
                series = Series(library_id=comics_lib.id, name=f"Measure Series {g}", key=key, year=year)
                db.add(series)
                db.flush()
            db.add(Comic(path=f"{comics_lib.path}/Measure {g}/{i:05}.cbz", library_id=comics_lib.id,
                         series_id=series.id, file_name=f"Measure Series {g} {i:03}.cbz", file_ext=".cbz",
                         file_size=100, series_name=f"Measure Series {g}", number=str(i), number_value=float(i),
                         year=year + i % 5, format="issue", page_count=24, language="en"))
        for i in range(args.files):
            g = i % groups
            manga = g % 7 == 6
            title = f"Measure Series {g}"
            lang = ("en", "pl", "")[i % 3] if g % 4 == 1 else "en"
            year = 1990 + (i % 4) * 10
            fmt = "manga" if manga else ("tpb" if g % 5 == 4 else "issue")
            name = f"{title} {i:04} ({year}).cbz"
            comic = Comic(path=f"{dump.path}/Incoming {g}/{name}", library_id=dump.id, file_name=name,
                          file_ext=".cbz", file_size=1000 + i, quick_hash=f"q{i}", full_hash=f"f{i}",
                          content_hash=f"p{i}", series_name=title, number=str(i), number_value=float(i), year=year,
                          volume=year if i % 2 else None, format=fmt, page_count=24, language=lang or None,
                          added_at=datetime(2026, 11, 1) - timedelta(seconds=i))  # the proposed files newest
            db.add(comic)
            if i < args.proposals:
                db.flush()
                db.add(OrganizeItem(comic_id=comic.id, library_id=(manga_lib if manga else comics_lib).id,
                                    publisher="Measure", series=title, number=str(i), year=year, format=fmt,
                                    status="proposed"))
    statements = [0]
    event.listen(get_engine(), "before_cursor_execute", lambda *a, **kw: statements.__setitem__(0, statements[0] + 1))

    def call(fn) -> dict:
        statements[0] = 0
        t0 = time.perf_counter()
        with session_scope() as db:
            result = fn(db)
        return {"seconds": round(time.perf_counter() - t0, 3), "sql": statements[0], **result}

    def page(db):
        out = (manage.get_dump(page=1, frames=args.frames, db=db, user=None) if args.frames
               else manage.get_dump(page=1, per_page=100, db=db, user=None))
        return {"items": len(out["items"]), "total": out["total"], "pages": out["pages"]}

    def count(db):
        return {"count": manage.dump_count(db=db, user=type("U", (), {"is_admin": True})())["count"]}

    try:
        from app.services import dump_cache
    except ImportError:
        dump_cache = None
    out: dict = {"backend": args.backend, "frames": args.frames or None, "dump_files": args.files, "proposals": args.proposals,
                 "files_per_series": args.group, "library_comics": args.library,
                 "cache": dump_cache is not None}
    for name, fn in (("dump_page1", page), ("dump_count", count)):
        if dump_cache is not None:
            dump_cache.invalidate("measure")
        out[name] = {"cold": call(fn), "warm": [call(fn) for _ in range(args.warm)]}
    if dump_cache is not None:
        out["cache_stats"] = dict(dump_cache.stats)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
