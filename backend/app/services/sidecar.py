"""``<comic file>.comicvine.json`` — metadata stored right next to every comic.

The database is the working copy; the sidecar makes the library
self-describing: after a database loss a rescan restores ComicVine links,
descriptions, tags, formats and manual corrections without any API calls.
Files are rewritten only when their content actually changes (NAS/HDD friendly).
"""

import json
import logging
import os
from pathlib import Path

from sqlalchemy.orm import object_session

from .. import iostats
from ..config import APP_NAME, APP_VERSION
from ..models import Comic, utcnow
from . import atomic
from .collected import AI_WEB

log = logging.getLogger(__name__)

SUFFIX = ".comicvine.json"
SCHEMA = 1


def sidecar_path(comic_path: str | Path) -> Path:
    p = Path(comic_path)
    return p.with_name(p.name + SUFFIX)


def is_sidecar(path: str | Path) -> bool:
    return str(path).endswith(SUFFIX)


def build(comic: Comic, library_kind: str) -> dict:
    tags: dict[str, list[str]] = {}
    for t in comic.tags:
        tags.setdefault(t.kind, []).append(t.name)
    data = {
        "schema": SCHEMA,
        "generator": f"{APP_NAME} {APP_VERSION}",
        "file": comic.file_name,
        "sha256": comic.full_hash,
        "comicvine": {
            "issue_id": comic.cv_issue_id,
            "volume_id": comic.cv_volume_id,
            "url": comic.cv_url,
        } if (comic.cv_issue_id or comic.cv_volume_id) else None,
        "match": comic.meta_status,
        "kind": library_kind,
        "series": comic.series.name if comic.series else comic.series_name,
        # the edition line of a comic filed in its run under the run's name (only then: other sidecars stay as
        # they were)
        **({"edition_line": comic.edition_line} if comic.edition_line else {}),
        "number": comic.number,
        # a file with a range of numbers (only then: other sidecars stay as they were)
        **({"number_last": comic.number_last} if comic.number_last else {}),
        "volume": comic.volume,
        "title": comic.title,
        "year": comic.year,
        "month": comic.month,
        "publisher": comic.publisher_name,
        "format": comic.format,
        "reading_direction": comic.reading_direction,
        "language": comic.language,
        "language_source": comic.language_source,
        "page_count": comic.page_count,
        "cover_page": comic.cover_page,
        "summary": comic.summary,
        "tags": {k: sorted(v) for k, v in sorted(tags.items())},
        "creators": json.loads(comic.creators_json or "{}"),
        "collected": {
            "status": comic.collected_status,
            "issues": json.loads(comic.collected_json or "[]"),
            "source": comic.collected_source,
            "text": comic.collected_raw,
            # 0.46: the pages an AI web search cited for the list (only then, so other sidecars stay as they were)
            **({"sources": json.loads(comic.collected_sources_json)}
               if comic.collected_sources_json and comic.collected_source == AI_WEB else {}),
        } if comic.collected_status != "na" else None,
        "locked_fields": json.loads(comic.locked_fields_json or "[]"),
        "original_mtime": comic.original_mtime,
    }
    if tags.get("tag"):
        # who added each tag (services/tag_links.py): the item's automatic tags, the others are the user's. Written
        # whenever the item has tags, also as an empty list: a sidecar without it is one of an older version
        session = object_session(comic)
        if session is not None and comic.id is not None:
            from .tag_links import SIDECAR_KEY, auto_names

            data[SIDECAR_KEY] = auto_names(session, comic)
    if comic.special:  # 0.29: a special of its series (only when set, so untouched sidecars are not rewritten)
        data["special"] = True
    if comic.isbn:  # 0.31: only when known, so sidecars of comics without one are not rewritten
        try:
            others = json.loads(comic.isbn_alternates or "[]")
        except ValueError:
            others = []
        data["isbn"] = {"value": comic.isbn, "source": comic.isbn_source, "alternates": others}
    if getattr(comic, "book_type", None):  # 0.53: a book's type (only when set, so other sidecars stay as they were)
        data["book_type"] = comic.book_type
    # 0.59: the user's quality label and default version (only when set: other sidecars stay as they were)
    if getattr(comic, "quality_owner", None) or getattr(comic, "version_default", False):
        data["quality"] = {"label": comic.quality_owner, "default": bool(comic.version_default)}
    if comic.unsure_fields_json:  # names only a guess gave (only then, so other sidecars stay as they were)
        data["unsure_fields"] = json.loads(comic.unsure_fields_json)
    if comic.original_name:  # only when the app renamed the file, so untouched sidecars are not rewritten
        data["original_name"] = comic.original_name
    session = object_session(comic)
    if session is not None and comic.id is not None:
        from .hashes import original_sha256

        original = original_sha256(session, comic)
        if original and original != comic.full_hash:  # only once the bytes changed: untouched sidecars stay
            data["original_sha256"] = original
    if comic.book_id:  # another format or an attachment of a book (book_files.py): the book's file name
        session = object_session(comic)
        book = session.get(Comic, comic.book_id) if session is not None else None
        if book is not None:
            data["book"] = {"of": book.file_name, "role": comic.file_role, "label": comic.attachment_label}
    return data


def write(comic: Comic, library_kind: str) -> bool:
    """Writes the sidecar if its content changed. Returns True when written. Never in an in-place library: there the
    database is the only store (its backups cover it) and nothing is added next to the user's files. 1.7: never
    inside ``db_only.scope()`` (an AI client's change: the database only)."""
    from . import db_only

    if db_only.active():
        return False
    path = sidecar_path(comic.path)
    from .write_guard import writes_allowed

    if not writes_allowed(path):
        return False
    payload = build(comic, library_kind)
    existing = read(path)
    if existing is not None:
        # "generator" carries the app version: a release must not rewrite every sidecar.
        volatile = ("updated_at", "generator")
        old = {k: v for k, v in existing.items() if k not in volatile}
        new = {k: v for k, v in json.loads(json.dumps(payload)).items() if k not in volatile}
        if old == new:
            return False
    payload["updated_at"] = utcnow().isoformat(timespec="seconds") + "Z"
    tmp = atomic.temp_name(path)
    try:
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        iostats.record("sidecar_write", written=len(data))
        return True
    except OSError as exc:
        log.warning("Cannot write sidecar %s: %s", path, exc)
        tmp.unlink(missing_ok=True)
        return False


def read(path: str | Path) -> dict | None:
    path = Path(path)
    if not is_sidecar(path):
        path = sidecar_path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("schema") == SCHEMA else None


def move_with(old_comic_path: str | Path, new_comic_path: str | Path) -> None:
    """The sidecar follows its comic, never over another file (best effort: services/safe_move.move_sidecar)."""
    from .safe_move import move_sidecar

    move_sidecar(old_comic_path, new_comic_path)
