#!/usr/bin/env python3
"""Measures the list endpoints on a synthetic library: ``GET /api/home`` (and its slowest shelf, ``finish_shelf``),
``GET /api/series``, ``GET /api/comics`` and ``GET /api/series/{id}``; the first call (cold) and the next ones
(warm), with the number of SQL statements each.

The scenario: a library of thousands of comics; loading every comic as a full ORM row (page lists, summaries, OCR
text, tags) for "Series to finish" is the costly part. 0.36 loads only the
columns the lists show (``models.SUMMARY_COLS``) and keeps the Home shelves between requests
(``services/home_cache.py``).

    backend/.venv/bin/python scripts/measure_home.py                               # this checkout
    backend/.venv/bin/python scripts/measure_home.py --backend /tmp/old/backend    # another version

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
    parser.add_argument("--series", type=int, default=400, help="series in the Comics library")
    parser.add_argument("--per-series", type=int, default=15, help="comics per series (minus a gap here and there)")
    parser.add_argument("--warm", type=int, default=3, help="warm calls of each endpoint")
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="rl-measure-home-"))
    os.environ.update(RC_DATA_DIR=str(root / "data"), RC_LIBRARY_DIR=str(root / "library"),
                      RC_WATCH_ENABLED="false")
    sys.path.insert(0, args.backend)
    try:
        return _measure(args, root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _populate(args, root: Path) -> int:
    from app.db import session_scope
    from app.models import Comic, Library, ReadProgress, Series, Tag, User
    from sqlalchemy import select

    lib_root = root / "library"
    with session_scope() as db:
        db.add(User(username="measure", password_hash="x", is_admin=True))
        for name, kind, dump, order in (("Comics", "comic", False, 0), ("Manga", "manga", False, 1),
                                        ("Dump", "comic", True, 99)):
            db.add(Library(name=name, path=str(lib_root / name), kind=kind, is_dump=dump, sort_order=order))
    with session_scope() as db:
        user = db.scalar(select(User))
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        tags = [Tag(kind=("character", "team", "arc", "concept")[i % 4], name=f"Tag {i}") for i in range(200)]
        db.add_all(tags)
        db.flush()
        pages = json.dumps([f"page_{p:03}.jpg" for p in range(1, 41)])  # the per-file page list, as scans store it
        summary = "A long ComicVine description of the issue. " * 20
        raw = "OCR text of the indicia page, kept for re-parsing. " * 30
        n = 0
        now = datetime(2026, 11, 1)
        for s in range(args.series):
            series = Series(library_id=lib.id, name=f"Measure Series {s}", key=f"measure series {s}", year=1990 + s % 30,
                            cv_issue_count=args.per_series if s % 3 == 0 else None)
            db.add(series)
            db.flush()
            for i in range(1, args.per_series + 1):
                if s % 4 == 1 and i == 5:
                    continue  # one gap: "Series to finish" -> one_gap
                tpb = i == args.per_series and s % 5 == 0
                c = Comic(path=f"{lib.path}/Measure {s}/{i:03}.cbz", library_id=lib.id, series_id=series.id,
                          file_name=f"Measure Series {s} {i:03}.cbz", file_ext=".cbz", file_size=30_000_000,
                          file_mtime=1_700_000_000 + n, series_name=series.name, number=str(i),
                          number_value=float(i), year=1990 + s % 30, month=1 + i % 12,
                          format="tpb" if tpb else "issue", page_count=40, pages_json=pages, summary=summary,
                          collected_raw=raw if tpb else None, language="en",
                          collected_json=json.dumps([{"label": "#1-6", "start": 1, "end": 6,
                                                      "title": series.name}]) if tpb else "[]",
                          creators_json=json.dumps({"writer": [f"Writer {s % 50}"], "artist": [f"Artist {s % 70}"]}),
                          meta_status="matched", added_at=now - timedelta(minutes=n))
                c.tags = [tags[(s + k) % len(tags)] for k in range(4)]
                db.add(c)
                n += 1
            db.flush()
        # the user reads: some series finished, some half way, one comic open
        rows = db.execute(select(Comic.id, Comic.series_id, Comic.number_value).order_by(Comic.id)).all()
        for k, (cid, sid, num) in enumerate(rows):
            if sid % 3 == 0 or (sid % 3 == 1 and num <= 6):
                db.add(ReadProgress(user_id=user.id, comic_id=cid, page=39, completed=True,
                                    updated_at=now - timedelta(seconds=k), completed_at=now - timedelta(seconds=k)))
            elif sid % 7 == 2 and num == 1:
                db.add(ReadProgress(user_id=user.id, comic_id=cid, page=12, completed=False,
                                    updated_at=now - timedelta(seconds=k)))
    return n


def _measure(args, root: Path) -> int:
    from app.api import library as api
    from app.db import create_schema, get_engine, init_engine, session_scope
    from app.models import Series, User
    from sqlalchemy import event, select

    init_engine()
    create_schema()
    total = _populate(args, root)
    statements = [0]
    event.listen(get_engine(), "before_cursor_execute", lambda *a, **kw: statements.__setitem__(0, statements[0] + 1))
    try:
        from app.services import home_cache
    except ImportError:
        home_cache = None
    with session_scope() as db:
        user_id = db.scalar(select(User.id))
        series_id = db.scalar(select(Series.id).order_by(Series.id))

    def call(fn) -> dict:
        statements[0] = 0
        t0 = time.perf_counter()
        with session_scope() as db:
            user = db.get(User, user_id)
            result = fn(db, user)
        return {"seconds": round(time.perf_counter() - t0, 3), "sql": statements[0], **result}

    def home(db, user):
        out = api.home(db=db, user=user)
        return {"shelves": {k: len(v) if isinstance(v, list) else len(v.get("items", [])) for k, v in out.items()}}

    def finish(db, user):
        return {"items": len(api.finish_shelf(db, user))}

    def series(db, user):
        return {"items": len(api.list_series(db=db, user=user))}

    def comics(db, user):
        return {"items": len(api.list_comics(limit=60, db=db, user=user)["items"])}

    def one_series(db, user):
        return {"comics": len(api.get_series(series_id, db=db, user=user)["comics"])}

    out: dict = {"backend": args.backend, "total_comics": total, "total_series": args.series, "home_cache": home_cache is not None}
    for name, fn in (("home", home), ("finish_shelf", finish), ("series", series), ("comics", comics),
                     ("series_detail", one_series)):
        if home_cache is not None:
            home_cache.invalidate("measure")
        out[name] = {"cold": call(fn), "warm": [call(fn) for _ in range(args.warm)]}
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
