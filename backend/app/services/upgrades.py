"""Gaps left by updates: data a new version knows how to fill in, missing for comics imported earlier.

Each task says why the data is missing, counts the comics concerned and names the job that fills them in. The
admin panel lists them and admins get a notice; nothing runs until an admin presses "Fill in". A comic that
was tried once is not counted again (ComicVine may simply not know), so the notice does not come back forever.
A task with ``review`` has nothing to fill in: its list waits on that page of the admin panel.
"""

import json

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import Comic, Library

DISMISSED = "_upgrades_dismissed"


def _checked(db: Session, key: str) -> set[int]:
    return set(settings_store.get_setting(db, f"_upgrade_checked_{key}") or [])


def mark_checked(db: Session, key: str, ids: list[int]) -> None:
    settings_store.set_setting(db, f"_upgrade_checked_{key}", sorted(_checked(db, key) | set(ids)))


def _no_writer(creators_json: str | None) -> bool:
    try:
        creators = json.loads(creators_json or "{}")
    except ValueError:
        return True
    return not (creators.get("writer") or creators.get("author"))  # a manga's author is its writer


def creators_missing(db: Session) -> list[int]:
    """Comics linked to ComicVine without a writer: matched to a whole series only (ComicVine lists creators
    per issue), or matched before creators were stored."""
    done = _checked(db, "creators")
    # Asked on every /auth/status of an admin: let SQLite drop the comics that surely have a writer (creators are
    # stored by json.dumps, so a non-empty writer list reads '"writer": ["') and load only id + creators of the
    # rest; the exact check below still decides.
    rows = db.execute(select(Comic.id, Comic.creators_json).where(
        Comic.missing.is_(False), Comic.trashed.is_(False),
        or_(Comic.cv_volume_id.is_not(None), Comic.cv_issue_id.is_not(None)),
        or_(Comic.creators_json.is_(None), func.instr(Comic.creators_json, '"writer": ["') == 0),
        func.instr(func.coalesce(Comic.locked_fields_json, ""), '"creators"') == 0))  # edited by hand
    return [cid for cid, creators in rows if cid not in done and _no_writer(creators)]


def creators_missing_for_ai(db: Session) -> list[int]:
    """Library comics without a writer, also those ComicVine could not help with (the AI may know them).
    Names edited by hand and comics waiting for review are left out."""
    from . import proposals

    waiting = proposals.pending_comic_ids(db, "creators") | _checked(db, "creators_ai")  # tried once
    dump = select(Library.id).where(Library.is_dump.is_(True))
    rows = db.execute(select(Comic.id, Comic.creators_json).where(
        Comic.missing.is_(False), Comic.trashed.is_(False), Comic.library_id.not_in(dump),
        or_(Comic.creators_json.is_(None), func.instr(Comic.creators_json, '"writer": ["') == 0),
        func.instr(func.coalesce(Comic.locked_fields_json, ""), '"creators"') == 0))
    return [cid for cid, creators in rows if cid not in waiting and _no_writer(creators)]


def books_without_ai(db: Session) -> list[int]:
    """0.29: books (main files of a Books library) filed before "by name and AI", never asked: "skipped" ones."""
    from ..models import KIND_BOOK

    done = _checked(db, "books_ai")
    libs = select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False), Library.enabled.is_(True))
    rows = db.scalars(select(Comic.id).where(
        Comic.library_id.in_(libs), Comic.meta_status == "skipped", Comic.missing.is_(False),
        Comic.trashed.is_(False), Comic.book_id.is_(None), Comic.file_role != "attachment",
        Comic.format != "attachment"))
    return [cid for cid in rows if cid not in done]


def isbn_unread(db: Session) -> list[int]:
    """0.31: books (main files) and collected editions (TPB, omnibus, story arc) no reading has looked at for an ISBN
    yet, or to be read again by a better one (``migrations._isbn_again``); an ISBN a user edited (locked) is left alone.
    Files are marked as they are read, so the count only falls."""
    from ..models import COLLECTED_FORMATS

    off = select(Library.id).where(Library.enabled.is_(False))
    return list(db.scalars(select(Comic.id).where(
        Comic.isbn_checked.is_(False), Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None),
        Comic.error.is_(None), Comic.read_stamp.is_(None),  # 0.39: an unreadable file waits for its retry
        Comic.file_role != "attachment", Comic.format.in_(["book", *COLLECTED_FORMATS]),
        Comic.library_id.not_in(off),
        func.instr(func.coalesce(Comic.locked_fields_json, ""), '"isbn"') == 0).order_by(Comic.path)))


def contents_unread(db: Session) -> list[int]:
    from . import contents_text

    return contents_text.unread(db)


def corrections_waiting(db: Session) -> list[int]:
    """Corrections of stored values nobody decided yet (services/corrections.py): their ids, not comic ids."""
    from . import corrections

    return corrections.open_ids(db)


TASKS = [
    {
        "key": "creators",
        "title": "Writers and artists are missing",
        "why": "This version uses the writer to tell series of the same name apart and shows it on cards. Comics "
               "matched to a whole ComicVine series have no creators, because ComicVine lists them per issue. "
               "Filling in looks up the issue with the same number in that series and takes only its creators; "
               "you review what was found before anything is saved.",
        "count": creators_missing,
        "job": "fill_creators",
        "needs_comicvine": True,
        "ai_count": creators_missing_for_ai,  # "Fill in with AI": comics the AI may know
    },
    {
        "key": "books_ai",
        "title": "Books: fill in from the file name and the AI",
        "why": "Since 0.29 books are filled from their file name and then by the AI (title, author, series, year, "
               "publisher, language, description, tags; empty fields only, your edits stay). Books filed earlier "
               "were never asked. Filling in queues them for the AI.",
        "count": books_without_ai,
        "job": "books_ai",
        "needs_comicvine": False,
    },
    {
        "key": "isbn",
        "title": "ISBN: read from files",
        "why": "The ISBN of a book or a collected edition is read from the file itself: its metadata, its copyright "
               "page, ComicInfo.xml and the page texts the collected-issues detection kept (no OCR, nothing asked "
               "online, no file is changed). This version finds the copyright page in more EPUB and PDF files and in "
               "MOBI files, and leaves out the ISBNs of advertised books. Listed are items never read for it, and books "
               "without an ISBN or with one the online catalogues do not know. The one you typed stays.",
        "count": isbn_unread,
        "job": "isbn_read",
        "needs_comicvine": False,
    },
    {
        "key": "contents",
        "title": "Collected issues: read again",
        "why": "This version finds the list of collected issues in many more books and reads damaged lists correctly. "
               "The list decides which run a collected edition belongs to. Filling in goes over the lists found earlier "
               "and over the books without one. Most lists are corrected without opening a file; a book without a list "
               "is read once, about a minute each, when nothing else waits. Lists you typed or corrected stay.",
        "count": contents_unread,
        "job": "contents_reread",
        "needs_comicvine": False,
        "background": True,  # hours in a large library: everything else goes first
    },
    {
        "key": "corrections",
        "title": "Corrections of stored values",
        "why": "This version reads some values better than the one that stored them. The list shows each old and new "
               "value; nothing changes until you apply it, and every correction can be undone.",
        "count": corrections_waiting,
        "job": "corrections_scan",
        "needs_comicvine": False,
        "review": "/admin/tools#corrections",  # nothing to fill in: the list is on another page
    },
]


def report(db: Session, counts: dict[str, int] | None = None, *, with_ai: bool = False) -> list[dict]:
    """``counts``: ``proposals.counts(db)`` when the caller already has it (/auth/status asks once)."""
    from . import proposals

    dismissed = set(settings_store.get_setting(db, DISMISSED) or [])
    from .comicvine import AUTO_OFF_MESSAGE, automatic_allowed

    has_cv = bool(settings_store.get_setting(db, "comicvine_api_key"))
    cv_auto = automatic_allowed(db)  # 0.46: a ComicVine batch is automatic work ("Fill in with AI" stays)
    waiting = proposals.counts(db) if counts is None else counts
    out = []
    for task in TASKS:
        ids = task["count"](db)
        out.append({
            "key": task["key"], "title": task["title"], "why": task["why"], "count": len(ids),
            "newest": max(ids, default=0),  # the highest comic id: tells new work from the same work (notices.py)
            # values the job found, waiting for review (services/proposals.py)
            "proposals": waiting.get(task["key"], 0),
            "job": task["job"], "dismissed": task["key"] in dismissed, "review": task.get("review"),
            "blocked": ("Add a ComicVine API key first" if not has_cv else None if cv_auto else AUTO_OFF_MESSAGE)
            if task["needs_comicvine"] else None,
        })
        if with_ai and task.get("ai_count"):
            out[-1]["ai_count"] = len(task["ai_count"](db))  # the admin page only, not /auth/status
    return out


def pending(db: Session, counts: dict[str, int] | None = None, tasks: list[dict] | None = None) -> int:
    """How many tasks still have work and were not dismissed, plus each kind of proposals waiting for review
    (for the admin notice). ``counts`` as in ``report``; ``tasks``: its answer when the caller already has it."""
    from . import proposals

    waiting = proposals.counts(db) if counts is None else counts
    tasks = report(db, waiting) if tasks is None else tasks
    keys = {t["key"] for t in tasks}
    return (sum(1 for t in tasks if (t["count"] and not t["dismissed"]) or t["proposals"])
            + sum(1 for kind, n in waiting.items() if n and kind not in keys))


def dismiss(db: Session, key: str) -> None:
    settings_store.set_setting(db, DISMISSED, sorted(set(settings_store.get_setting(db, DISMISSED) or []) | {key}))


def announce_again(db: Session, key: str) -> None:
    """A task hidden before has something new."""
    settings_store.set_setting(db, DISMISSED, sorted(set(settings_store.get_setting(db, DISMISSED) or []) - {key}))
