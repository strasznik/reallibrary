"""A book of a Books library <-> a video course on the same work or subject, the way audiobooks are
linked (services/audiobook_links.py, whose name keys, book index and candidate scoring this reuses):

* by name, computed when a page asks (never stored): the same title keys and author keys as audiobooks; a course's
  "author" is often the platform (Udemy, Pluralsight), so the same whole title with another author still makes a
  weak suggestion (0.5);
* by the AI on the user's click (job ``video_link_ai``): a suggestion only;
* by hand. Accept = ``VideoLink`` "linked", reject/unlink = "rejected" (never offered again).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_VIDEO, Comic, Library, VideoCourse, VideoLink, utcnow
from . import audiobook_links as al
from .dump_search import fold

JOB = "video_link_ai"
LINKED, SUGGESTED, REJECTED = al.LINKED, al.SUGGESTED, al.REJECTED
OTHER_AUTHOR = 0.5  # the same whole title, another author (a platform name): a weak suggestion

books_query = al.books_query
book_title = al.book_title
book_authors = al.book_authors


def visible_courses(db: Session, *, admin: bool):
    from sqlalchemy import or_

    q = (select(VideoCourse).join(Library, Library.id == VideoCourse.library_id)
         .where(VideoCourse.trashed.is_(False), VideoCourse.missing.is_(False), Library.enabled.is_(True)))
    if admin:
        return q.where(or_(Library.kind == KIND_VIDEO, Library.is_dump.is_(True)))
    return q.where(Library.kind == KIND_VIDEO, Library.is_dump.is_(False))


def name_matches(index: al.BookIndex, c: VideoCourse) -> list[tuple[int, float]]:
    found = dict(al.name_matches(index, c))
    if c.author:
        whole, _main = al.title_keys(c.title)
        for bid, _conf in al.name_matches(index, SimpleNamespace(title=c.title, author=None)):
            if bid not in found and whole and bid in index.by_title.get(whole, []):
                found[bid] = OTHER_AUTHOR
    return sorted(found.items(), key=lambda kv: (-kv[1], kv[0]))


def decided(db: Session, *, book_id: int | None = None, course_id: int | None = None) -> dict[tuple[int, int], VideoLink]:
    q = select(VideoLink)
    if book_id is not None:
        q = q.where(VideoLink.book_id == book_id)
    if course_id is not None:
        q = q.where(VideoLink.course_id == course_id)
    return {(r.book_id, r.course_id): r for r in db.scalars(q)}


def links_for_course(db: Session, c: VideoCourse, *, suggest: bool = True) -> dict:
    rows = decided(db, course_id=c.id)
    linked = [bid for (bid, _cid), r in rows.items() if r.status == LINKED]
    suggested = [{"book_id": r.book_id, "source": r.source, "confidence": r.confidence, "note": r.note}
                 for r in rows.values() if r.status == SUGGESTED] if suggest else []
    if suggest and not c.library.is_dump:
        seen = {bid for bid, _ in rows}
        for bid, conf in name_matches(al.book_index(db), c):
            if bid not in seen:
                suggested.append({"book_id": bid, "source": "name", "confidence": conf, "note": None})
    suggested.sort(key=lambda s: -(s["confidence"] or 0))
    return {"linked": linked, "suggested": suggested}


def links_for_book(db: Session, book: Comic, *, admin: bool) -> dict:
    rows = decided(db, book_id=book.id)
    allowed = {c.id: c for c in db.scalars(visible_courses(db, admin=admin).where(
        VideoCourse.library.has(Library.is_dump.is_(False))))}
    linked = [cid for (_bid, cid), r in rows.items() if r.status == LINKED and cid in allowed]
    suggested = [{"course_id": r.course_id, "source": r.source, "confidence": r.confidence, "note": r.note}
                 for r in rows.values() if r.status == SUGGESTED and r.course_id in allowed]
    if admin:
        whole, main = al.title_keys(book_title(book))
        names = al.author_keys(book_authors(db, [book]).get(book.id, []))
        index = al.BookIndex({book.id: book}, {book.id: names}, {whole: [book.id]} if whole else {},
                             {main: [book.id]} if main and len(main) >= 4 else {})
        seen = {cid for _bid, cid in rows}
        for cid, c in allowed.items():
            if cid in seen:
                continue
            for _bid, conf in name_matches(index, c):
                suggested.append({"course_id": cid, "source": "name", "confidence": conf, "note": None})
    suggested.sort(key=lambda s: -(s["confidence"] or 0))
    return {"linked": linked, "suggested": suggested}


def all_suggestions(db: Session) -> list[dict]:
    index = al.book_index(db)
    rows = decided(db)
    out = [{"book_id": r.book_id, "course_id": r.course_id, "source": r.source, "confidence": r.confidence,
            "note": r.note} for r in rows.values() if r.status == SUGGESTED]
    for c in db.scalars(visible_courses(db, admin=False)):
        for bid, conf in name_matches(index, c):
            if (bid, c.id) not in rows:
                out.append({"book_id": bid, "course_id": c.id, "source": "name", "confidence": conf, "note": None})
    return out


def set_status(db: Session, book_id: int, course_id: int, status: str, *, source: str = "owner") -> VideoLink:
    row = db.scalar(select(VideoLink).where(VideoLink.book_id == book_id, VideoLink.course_id == course_id))
    if row is None:
        row = VideoLink(book_id=book_id, course_id=course_id, source=source)
        db.add(row)
    elif status == LINKED and row.status == SUGGESTED:
        pass
    else:
        row.source = source if status != REJECTED else row.source or source
    row.status = status
    row.decided_at = utcnow()
    db.flush()
    return row


def suggest(db: Session, book_id: int, course_id: int, *, source: str, confidence: float | None,
            note: str | None) -> bool:
    row = db.scalar(select(VideoLink).where(VideoLink.book_id == book_id, VideoLink.course_id == course_id))
    if row is not None and row.status in (LINKED, REJECTED):
        return False
    if row is None:
        row = VideoLink(book_id=book_id, course_id=course_id)
        db.add(row)
    row.status, row.source, row.confidence, row.note = SUGGESTED, source, confidence, (note or "")[:500] or None
    db.flush()
    return True


def book_candidates(db: Session, c: VideoCourse, q: str | None = None, limit: int = 20) -> list[Comic]:
    return al.book_candidates(db, c, q, limit)  # duck typing: a course has a title and an author


def course_candidates(db: Session, book: Comic, q: str | None = None, limit: int = 20) -> list[VideoCourse]:
    words = set(fold(q).split()) if q else set(al.title_keys(book_title(book))[0].split())
    theirs = al.author_keys(book_authors(db, [book]).get(book.id, []))
    scored = []
    for c in db.scalars(visible_courses(db, admin=False)):
        cwords = set(al.title_keys(c.title)[0].split()) | (set(fold(c.author or "").split()) if q else set())
        same = bool(theirs & al.author_keys([c.author] if c.author else []))
        if q and not (words & cwords):
            continue
        s = al._score(words, cwords, same and not q)
        if s > 0:
            scored.append((s, c.id, c))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [c for _s, _i, c in scored[:limit]]


SYSTEM = (
    "You match the video courses of a private library with its e-books. Given one item and a list of candidates of "
    "the other kind, pick the candidate that covers the same work or the same specific subject (a course that "
    "accompanies the book, or teaches the same title by the same author), or null when none does. A general topic "
    "in common is not enough. Answer with JSON matching the schema."
)


def _course_facts(c: VideoCourse) -> dict:
    return {"title": c.title, "author_or_platform": c.author, "lessons": [x.title for x in c.lessons[:6]]}


def run_ai(db: Session, ctx, params: dict) -> str:
    from .. import settings_store
    from ..jobs import JobRefused
    from .ai import AIError, _ask, with_fallback

    provider = params.get("provider")
    try:
        chain = settings_store.provider_chain(db, provider)
    except Exception as exc:  # noqa: BLE001 - no provider configured
        return f"Not run: {exc}"
    if params.get("course_id"):
        c = db.get(VideoCourse, int(params["course_id"]))
        if c is None or c.trashed:
            return "The course is gone"
        cands = book_candidates(db, c, limit=25)
        item = {"video_course": _course_facts(c)}
        listed = [{"id": b.id, **al._book_facts(db, b)} for b in cands]
    else:
        b = db.get(Comic, int(params.get("book_id") or 0))
        if b is None or b.trashed:
            return "The book is gone"
        cands = course_candidates(db, b, limit=25)
        item = {"book": al._book_facts(db, b)}
        listed = [{"id": x.id, **_course_facts(x)} for x in cands]
    if not listed:
        return "No candidates to ask about"
    ctx.update(total=1, progress=0, message="Asking the AI")
    prompt = "Which candidate is the same work or subject?\n\n" + json.dumps({**item, "candidates": listed},
                                                                           ensure_ascii=False, indent=1)
    db.commit()
    try:
        answer, _settings = with_fallback(chain, lambda s: _ask(s, prompt, None, SYSTEM, al.SCHEMA), job=JOB)
    except AIError as exc:
        raise JobRefused(str(exc)) from None  # the task shows as failed, with the reason
    match = answer.get("match_id")
    try:
        conf = float(answer.get("confidence") or 0)
    except (TypeError, ValueError):
        conf = 0.0
    ids = {x["id"] for x in listed}
    ctx.update(progress=1)
    if match is None or match not in ids or conf < al.AI_MIN:
        return "The AI found no matching item"
    pair = (int(match), int(params["course_id"])) if params.get("course_id") else (int(params["book_id"]), int(match))
    stored = suggest(db, *pair, source="ai", confidence=round(conf, 2), note=str(answer.get("reason") or "")[:500])
    db.commit()
    return "Suggested a link" if stored else "The AI's pick was decided before"
