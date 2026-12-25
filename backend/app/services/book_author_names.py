"""Author names are always read the same way, people separated by commas: the authors of books stored by older builds put in order once, with the one rule every reader uses now
(``book_authors.clean_names`` -> ``books.people``).

Older builds could store a "Family, Given" list split on its commas into separate people ("Kowalski", "Jan", "Nowak",
"Ewa"), life years as a person ("1929-2005"), "Family, Given" kept as written, several people in one string ("A; B",
"A, B and C"), a publisher in the list ("...; X Books") and a file name's "NOWAK JAN" next to "Jan
Nowak".

The pass (job ``book_authors_pass``, main lane, background tier, AUTO_RESUME; queued once after the update by
``main._book_authors_once`` and by the user's "Run again" in Admin -> Tools -> "Book authors"):
* every book row (libraries and Dump) whose authors read otherwise under the rule gets them rewritten in
  ``creators_json`` and linked again (``book_authors.link``), ``BATCH`` books per commit under
  ``locks.background_hold``, sidecars after the commit;
* creators the user locked are never changed: they are listed for review (``review``, one click "Apply" keeps the
  lock);
* author entities the change left without books: one whose every spelling now reads as one other author is merged
  into it (``book_authors.merge``: the user's Undo in the author page works); fragments nobody decided about
  ("Ewa", "1929-2005") go, an AI note on them too (``book_authors.prune`` keeps those);
* Dump proposals of changed files are proposed again (``jobs.queue_dump_refresh``); a proposal's typed Author field
  is written "A, B" (``book_authors.join_names``).
It replaces 0.79's start pass ``book_author_people`` (``book_authors.split_joined_authors``), which only split names
with ";"; both are idempotent, so a database that ran the old one is still tidied.
Database only (and sidecars)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import Author, AuthorAlias, AuthorMerge, BookAuthor, Comic, Job, Library, OrganizeItem
from . import book_authors
from .authors import author_key
from .library import locked_fields

log = logging.getLogger(__name__)

PASS_KEY = "book_authors_2026_11_17"
PASS_JOB = "book_authors_pass"
BATCH = 100
ROLES = book_authors.ROLES


def _hint(comic: Comic) -> str:
    """What confirms a pair of names: the file name, the name it came with, the title."""
    return " ".join(x for x in (comic.file_name, comic.original_name, comic.title) if x)


def _stored(comic: Comic) -> tuple[dict, str | None, list]:
    """(creators, the role holding the book's authors, its list as stored)."""
    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        return {}, None, []
    if not isinstance(creators, dict):
        return {}, None, []
    role = next((r for r in ROLES if creators.get(r)), None)
    names = creators.get(role) if role else []
    return creators, role, names if isinstance(names, list) else []


def target(db: Session, comic: Comic) -> list[str] | None:
    """The book's authors under the rule, or None when they read the same already (or there are none)."""
    _, role, names = _stored(comic)
    if not role:
        return None
    new = book_authors.clean_names(db, [n for n in names if isinstance(n, str)], publisher=comic.publisher_name,
                                   hint=_hint(comic))
    return new if new and new != names else None


def _write(db: Session, comic: Comic, names: list[str]) -> None:
    creators, role, _ = _stored(comic)
    creators[role or "author"] = names
    comic.creators_json = json.dumps(creators, ensure_ascii=False)
    book_authors.link(db, comic)


def _candidates(*columns):
    return select(*columns).where(
        Comic.format == "book", Comic.trashed.is_(False),
        Comic.creators_json.like('%"author"%') | Comic.creators_json.like('%"writer"%')).order_by(Comic.id)


def candidate_ids(db: Session) -> list[int]:
    return list(db.scalars(_candidates(Comic.id)))


def _dump_ids(db: Session) -> set[int]:
    return set(db.scalars(select(Library.id).where(Library.is_dump.is_(True))))


def review(db: Session) -> list[dict]:
    """Books whose creators the user locked and whose authors read otherwise under the rule."""
    out = []
    # rows with what the rule reads of a book; the lock is looked for in SQL first, few books have one
    for comic in db.execute(_candidates(
            Comic.id, Comic.title, Comic.file_name, Comic.original_name, Comic.publisher_name, Comic.creators_json,
            Comic.locked_fields_json).where(Comic.locked_fields_json.like('%"creators"%'))).all():
        if "creators" not in locked_fields(comic):
            continue
        new = target(db, comic)
        if new:
            out.append({"comic_id": comic.id, "title": comic.title or comic.file_name, "file_name": comic.file_name,
                        "names": _stored(comic)[2], "proposed": new})
    return out


def apply_locked(db: Session, comic_id: int) -> list[str]:
    """The user's "Apply" on a locked row: the proposed names written, the lock kept (it is the user's again)."""
    comic = db.get(Comic, comic_id)
    if comic is None:
        raise LookupError("Comic not found")
    new = target(db, comic)
    if not new:
        raise ValueError("Nothing to change")
    _write(db, comic, new)
    return new


def _decided(db: Session, author: Author) -> bool:
    """Something the user decided about this author (a name, a note, a merge, a spelling moved)."""
    if author.name_locked or (author.bio and author.bio_source == book_authors.OWNER):
        return True
    if db.scalar(select(AuthorAlias.author_id).where(AuthorAlias.author_id == author.id,
                                                     AuthorAlias.source != book_authors.AUTO).limit(1)) is not None:
        return True
    return db.scalar(select(AuthorMerge.id).where(AuthorMerge.target_id == author.id,
                                                  AuthorMerge.undone_at.is_(None)).limit(1)) is not None


def _one_other(db: Session, author: Author) -> Author | None:
    """The one other author every spelling of this author now reads as ("Nowak, Jan;" -> "Jan Nowak")."""
    targets = set()
    for spelling in db.scalars(select(AuthorAlias.spelling).where(AuthorAlias.author_id == author.id)):
        names = book_authors.clean_names(db, [spelling])
        if len(names) != 1:
            return None
        key = author_key(names[0])
        alias = db.scalar(select(AuthorAlias).where(AuthorAlias.key == key)) if key else None
        if alias is None or alias.author_id == author.id:
            return None
        targets.add(alias.author_id)
    return db.get(Author, targets.pop()) if len(targets) == 1 else None


def settle_authors(db: Session, author_ids: set[int], by: str) -> dict:
    """Authors that lost every book in the pass: merged into the one author they now read as (Undo in the author
    page), else gone when nobody decided about them (an AI note on a fragment goes with it)."""
    merged = dropped = 0
    for author_id in sorted(author_ids):
        author = db.get(Author, author_id)
        if author is None or db.scalar(select(func.count()).select_from(BookAuthor).where(
                BookAuthor.author_id == author_id)):
            continue
        other = _one_other(db, author)
        if other is not None:
            book_authors.merge(db, other, author, by=by)
            merged += 1
        elif not _decided(db, author):
            db.query(AuthorAlias).filter(AuthorAlias.author_id == author_id).delete()
            db.delete(author)
            dropped += 1
    db.flush()
    return {"merged": merged, "dropped": dropped}


def tidy_items(db: Session) -> int:
    """Typed Author fields of Dump proposals not accepted yet, written as the user reads them ("A, B")."""
    n = 0
    for item in db.scalars(select(OrganizeItem).where(OrganizeItem.author.is_not(None),
                                                      OrganizeItem.status != "applied")):
        value = book_authors.join_names(book_authors.split_names(item.author))[:512] or None
        if value != item.author:
            item.author = value
            n += 1
    return n


def write_sidecars(db: Session, comic_ids: list[int]) -> None:
    from .library import save_sidecar

    for comic in db.scalars(select(Comic).where(Comic.id.in_(comic_ids), Comic.missing.is_(False))
                            .execution_options(populate_existing=True)):
        try:
            if Path(comic.path).exists():
                save_sidecar(db, comic)
        except OSError as exc:  # the database holds it; the next write makes the sidecar
            log.warning("Book authors: sidecar of %s not written: %s", comic.path, exc)


def fix_all(db: Session, ctx=None, params: dict | None = None, before=None, by: str | None = None,
            out: dict | None = None) -> dict:
    """The pass's work (see the module): fills and returns ``out`` {"books", "dump" (ids), "locked", "merged",
    "dropped", "items"} (``before`` reads it when the job steps aside)."""
    from .. import jobs, locks

    params = params or {}
    out = out if out is not None else {}
    out.update({"books": [], "dump": [], "locked": 0})
    dump_libs = _dump_ids(db)
    touched: set[int] = set(params.get("touched") or [])
    write_later: list[int] = []
    ids = jobs.rest_only(params, candidate_ids(db))
    for at in range(0, len(ids), BATCH):
        # (a second sweep below: a name another book only now writes in order, "NOWAK JAN")
        try:
            jobs.yield_point(ctx, ids[at:], db, before=before,
                             done={"books": len(out["books"]), "dump": len(out["dump"]), "locked": out["locked"]})
        except jobs.JobYielded as exc:
            exc.params["touched"] = sorted(touched)
            raise
        changed: list[int] = []
        with locks.background_hold():
            for cid in ids[at:at + BATCH]:
                comic = db.get(Comic, cid)
                if comic is None:
                    continue
                new = target(db, comic)
                if not new:
                    continue
                if "creators" in locked_fields(comic):
                    out["locked"] += 1
                    continue
                touched |= set(db.scalars(select(BookAuthor.author_id).where(BookAuthor.comic_id == cid)))
                _write(db, comic, new)
                changed.append(cid)
                (out["dump"] if comic.library_id in dump_libs else out["books"]).append(cid)
            db.commit()
        if changed:
            write_sidecars(db, changed)
        if ctx is not None and hasattr(ctx, "update"):
            ctx.update(progress=min(at + BATCH, len(ids)), total=len(ids))
    # the second sweep: a book whose name follows another book's order fixed above ("Nowak Jan" of a file name
    # after "Nowak", "Jan", ... became "Jan Nowak"); nothing to do on a second run
    every = candidate_ids(db)
    for at in range(0, len(every), BATCH):
        with locks.background_hold():
            for cid in every[at:at + BATCH]:
                comic = db.get(Comic, cid)
                new = target(db, comic) if comic is not None and "creators" not in locked_fields(comic) else None
                if new:
                    touched |= set(db.scalars(select(BookAuthor.author_id).where(BookAuthor.comic_id == cid)))
                    _write(db, comic, new)
                    if cid not in out["books"] and cid not in out["dump"]:
                        (out["dump"] if comic.library_id in dump_libs else out["books"]).append(cid)
                    write_later.append(cid)
            db.commit()
    if write_later:
        write_sidecars(db, write_later)
    with locks.background_hold():
        out.update(settle_authors(db, touched, by or f"job {PASS_JOB}"))
        out["items"] = tidy_items(db)
        book_authors.prune(db)
        db.commit()
    return out


def pending(db: Session) -> bool:
    done = settings_store.get_setting(db, "_startup_passes_done") or []
    waiting = db.scalar(select(Job.id).where(Job.type == PASS_JOB, Job.status.in_(("queued", "running"))).limit(1))
    return PASS_KEY not in done or waiting is not None


def run_pass(db: Session, ctx, params: dict | None = None) -> str:
    """The job ``book_authors_pass``: ``fix_all``, the Dump files it changed proposed again, the pass marked done."""
    from .. import jobs

    params = params or {}
    reproposed: list[int] = []
    out: dict = {}

    def repropose() -> None:
        ids = [cid for cid in out.get("dump", []) if cid not in reproposed]
        if ids:
            reproposed.extend(ids)
            jobs.queue_dump_refresh(ids)

    db.commit()
    fix_all(db, ctx, params, before=repropose, out=out)
    repropose()
    done = settings_store.get_setting(db, "_startup_passes_done") or []
    if PASS_KEY not in done:
        settings_store.set_setting(db, "_startup_passes_done", done + [PASS_KEY])
    db.commit()
    n = jobs.tally(ctx, books=len(out["books"]), dump=len(out["dump"]), locked=out["locked"],
                   merged=out["merged"], dropped=out["dropped"])
    message = (f"Book authors: {n['books']} library books and {n['dump']} Dump books put in order, {n['merged']} "
               f"authors merged, {n['dropped']} stray names removed, {n['locked']} locked authors to review in "
               f"Admin -> Tools -> Book authors")
    log.info(message)
    return message
