"""Comics without a proper description (Admin -> Updates -> "Comic descriptions").

Library comics only (the Dump holds proposals; they get a description when accepted), present on disk, not in
the trash, and never a description written by hand (summary locked). "Short" means fewer words than
`min_words` (default 7, about one line). Only the id / summary / lock / ComicVine issue columns are read.
"""

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Comic, Library
from . import proposals

DEFAULT_MIN_WORDS = 7


def _rows(db: Session):
    return db.execute(select(Comic.id, Comic.summary, Comic.locked_fields_json, Comic.cv_issue_id, Library.is_dump)
                      .join(Library, Library.id == Comic.library_id)
                      .where(Comic.missing.is_(False), Comic.trashed.is_(False)))


def _state(summary: str | None, min_words: int) -> str | None:
    words = len((summary or "").split())
    return "empty" if not words else "short" if words < min_words else None


def _locked(locked_json: str | None) -> bool:
    try:
        return "summary" in json.loads(locked_json or "[]")
    except ValueError:
        return False


def report(db: Session, min_words: int = DEFAULT_MIN_WORDS) -> dict:
    out = {"empty": 0, "short": 0, "locked": 0, "dump_skipped": 0, "comicvine_possible": 0, "total_candidates": 0,
           "comicvine_empty": 0, "comicvine_short": 0}
    waiting = proposals.pending_comic_ids(db, "description")
    for cid, summary, locked_json, cv_issue_id, is_dump in _rows(db):
        state = _state(summary, min_words)
        if is_dump:
            out["dump_skipped"] += bool(state)
        elif _locked(locked_json):
            out["locked"] += 1
        elif state and cid not in waiting:
            out[state] += 1
            out["total_candidates"] += 1
            out["comicvine_possible"] += bool(cv_issue_id)
            out[f"comicvine_{state}"] += bool(cv_issue_id)  # for the number in the confirmation
    out["min_words"] = min_words
    out["proposals"] = proposals.counts(db).get("description", 0)
    return out


def candidates(db: Session, min_words: int = DEFAULT_MIN_WORDS, include=("empty", "short"),
               comicvine_only: bool = False) -> list[int]:
    """Comic ids to look up, without those that already wait for review."""
    waiting = proposals.pending_comic_ids(db, "description")
    return [cid for cid, summary, locked_json, cv_issue_id, is_dump in _rows(db)
            if not is_dump and not _locked(locked_json) and _state(summary, min_words) in include
            and cid not in waiting and (cv_issue_id or not comicvine_only)]


def still_needed(comic: Comic, min_words: int, include) -> bool:
    """Re-checked right before the lookup: an edit made meanwhile wins."""
    return (not comic.missing and not comic.library.is_dump and "summary" not in json.loads(comic.locked_fields_json or "[]")
            and _state(comic.summary, min_words) in include)
