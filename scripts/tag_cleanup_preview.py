#!/usr/bin/env python3
"""Shows what "Tidy tags" (backend/app/services/universe_cleanup.py) would do to a library, without changing it: the
dry run of the tag cleanup on a COPY of a database, outside the app (no jobs, no scheduler, no network).

    cp -a /path/to/data/reallibrary.db /tmp/tidy/reallibrary.db     # a copy (use sqlite3 .backup on a live one)
    backend/.venv/bin/python scripts/tag_cleanup_preview.py /tmp/tidy --upgrade-copy
    backend/.venv/bin/python scripts/tag_cleanup_preview.py /tmp/tidy --top 50 --counts-only

The folder holds ``reallibrary.db``. ``--upgrade-copy`` first brings the copy's schema to this checkout (a database of
an older version lacks columns the plan reads): it writes to the copy, so never point it at a live database. Nothing
else is written: the session is rolled back. Prints one JSON object (``universe_cleanup.preview``) with the names of
the copy's tags in it: keep the output with the copy, not in a repository.
"""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("data_dir", help="folder with a copy of reallibrary.db")
    parser.add_argument("--backend", default=str(Path(__file__).resolve().parents[1] / "backend"),
                        help="backend folder of the version to ask (default: this checkout)")
    parser.add_argument("--upgrade-copy", action="store_true", help="bring the copy's schema up to date first")
    parser.add_argument("--keep-book-subjects", action="store_true", help="leave book subjects as tags (default: genres)")
    parser.add_argument("--keep-own-spellings", action="store_true",
                        help="leave the user's own spellings of a universe as they are (default: re-spelled)")
    parser.add_argument("--counts-only", action="store_true", help="numbers only, no tag names (safe to share)")
    parser.add_argument("--keep-suggestions", action="store_true", help="do not dismiss waiting suggestions")
    parser.add_argument("--top", type=int, default=30, help="rows of each list")
    args = parser.parse_args()

    data = Path(args.data_dir).resolve()
    if not (data / "reallibrary.db").is_file():
        parser.error(f"{data}/reallibrary.db not found")
    os.environ.update(RC_DATA_DIR=str(data), RC_LIBRARY_DIR=tempfile.mkdtemp(prefix="rl-tidy-preview-"),
                      RC_WATCH_ENABLED="false")
    sys.path.insert(0, args.backend)

    from app import install_language, settings_store
    from app.db import SessionLocal, create_schema, init_engine
    from app.services import data_lists, universe_cleanup

    data_lists.load_all()
    init_engine()
    if args.upgrade_copy:
        create_schema()
    db = SessionLocal()
    try:
        install_language.set_current(settings_store.get_setting(db, install_language.SETTING) or "en")
        options = universe_cleanup.Options(books_to_genre=not args.keep_book_subjects,
                                           owner_too=not args.keep_own_spellings,
                                           dismiss_suggestions=not args.keep_suggestions)
        out = universe_cleanup.preview(db, options, top=args.top)
        if args.counts_only:
            out = _counts(out)
    finally:
        db.rollback()
        db.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def _counts(value):
    """The preview without names: every "rows" list dropped, numbers kept."""
    if isinstance(value, dict):
        return {k: _counts(v) for k, v in value.items() if k not in ("rows", "options")}
    if isinstance(value, list):
        return len(value)
    return value


if __name__ == "__main__":
    sys.exit(main())
