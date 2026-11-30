#!/usr/bin/env python3
"""Shows what "Tidy tags" (backend/app/services/universe_cleanup.py) would do to a library, without changing it: the
dry run of the tag cleanup on a COPY of a database, outside the app (no jobs, no scheduler, no network).

    cp -a /path/to/data/reallibrary.db /tmp/tidy/reallibrary.db     # a copy (use sqlite3 .backup on a live one)
    backend/.venv/bin/python scripts/tag_cleanup_preview.py /tmp/tidy --upgrade-copy
    backend/.venv/bin/python scripts/tag_cleanup_preview.py /tmp/tidy --books-to-genre --top 50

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
    parser.add_argument("--books-to-genre", action="store_true", help="move book subjects to the genres")
    parser.add_argument("--owner-too", action="store_true", help="re-spell the user's own tags naming a universe")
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
        options = universe_cleanup.Options(books_to_genre=args.books_to_genre, owner_too=args.owner_too,
                                           dismiss_suggestions=not args.keep_suggestions)
        out = universe_cleanup.preview(db, options, top=args.top)
    finally:
        db.rollback()
        db.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
