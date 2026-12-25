"""A book of a Books library <-> an audiobook of the same work.

Three ways in, the user always decides:

* by name, computed when a page asks (never stored, never applied): the folded title (no "(audiobook)", "[MP3]",
  "czyta X", case, diacritics, punctuation, letters of a wrong code page) of both sides, and the author key
  (``authors.author_key``, the one the author pages and the book duplicates use) of the audiobook against every author
  spelling of the book. Same title + same author = 0.95; same main title (before ":" or " - ") + same author = 0.85;
  "Series 4: Title" and "Title" + same author = 0.8; same title and the audiobook names no author = 0.6. Two different
  authors never match;
* by the AI, on the user's click (job ``audiobook_link_ai``, AI lane, the user's tier): the closest candidates of
  the other side go to the provider chain, its pick (one of them, confidence >= ``AI_MIN``) is stored as a
  suggestion (``AudioLink`` status "suggested", source "ai");
* by hand: link / unlink on both pages.

Accepting makes an ``AudioLink`` "linked"; rejecting or unlinking stores "rejected", so a name match or the AI never
offers that pair again.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import KIND_AUDIOBOOK, KIND_BOOK, Audiobook, AudioLink, Comic, Library, utcnow
from . import code_pages
from .authors import author_key
from .dump_search import fold

log = logging.getLogger(__name__)

AI_MIN = 0.5
JOB = "audiobook_link_ai"
LINKED, SUGGESTED, REJECTED = "linked", "suggested", "rejected"
_VOLUME = re.compile(r"\b(?:tom|part|czesc|vol|volume|book|ksiega|tome|band)\s*(\d{1,3})\b")


def _with_volume(key) -> str:
    return f"{key.main} {key.volume}" if key.main and key.volume is not None else key.main


def title_keys(title: str | None) -> tuple[str, str]:
    """(whole title, main title before ":", " - ", "(", "?") folded: the key the cover search uses
    (``audiobook_covers.work_key``), so both find the same book. The volume is part of the main key ("Harbour Tales -
    Tom 1" is not "Harbour Tales - Tom 2"); a main title that is only a volume gives the title after it."""
    from .audiobook_covers import work_key
    from .audiobooks import clean_name

    key = work_key(title)
    whole = key.whole or fold(clean_name(title or ""))  # "Lektor" is a title, never empty
    if key.volume is None and (m := _VOLUME.search(whole[len(key.main):])):  # "Harbour Tales - Winter Ferry, tom 3"
        return whole, f"{key.main} {int(m.group(1))}" if key.main else ""
    return whole, _with_volume(key)


def short_key(title: str | None) -> str:
    """The key of "Title" when the title is "Series 4: Title" (``audiobook_covers.after_series``), else ""."""
    from .audiobook_covers import after_series

    key = after_series(title)
    return _with_volume(key) if key is not None else ""


def author_keys(names: list[str], known: dict[str, set[str]] | None = None) -> set[str]:
    """``known``: the keys of the names a pass over many books has met so far."""
    from .book_authors import split_names

    known = {} if known is None else known
    out: set[str] = set()
    for name in names:
        if name and name not in known:
            known[name] = {key for person in split_names(name) or [name] if (key := author_key(person))}
        out |= known[name] if name else set()
    return out


# --- books (Books libraries) ----------------------------------------------------------------------------------

def books_query():
    return (select(Comic).join(Library, Library.id == Comic.library_id)
            .where(Library.kind == KIND_BOOK, Library.is_dump.is_(False), Library.enabled.is_(True),
                   Comic.book_id.is_(None), Comic.missing.is_(False), Comic.trashed.is_(False),
                   Comic.format != "attachment"))


# what the titles and authors of all books are read from: rows, a whole book also brings its chapters and tags
_NAMED_BY = (Comic.id, Comic.title, Comic.series_name, Comic.file_name, Comic.creators_json)


def _names_of_all(db: Session) -> tuple[list, dict[int, list[str]]]:
    """(rows of ``_NAMED_BY`` of every book, ``book_authors`` of them)."""
    books = db.execute(books_query().with_only_columns(*_NAMED_BY)).all()
    return books, book_authors(db, books)


def book_title(c: Comic) -> str:
    from .books import file_stem

    return c.title or c.series_name or file_stem(c.file_name)


def book_authors(db: Session, books: list[Comic]) -> dict[int, list[str]]:
    from .book_authors import authors_of_books

    linked = authors_of_books(db, [b.id for b in books])
    out: dict[int, list[str]] = {}
    for b in books:
        names = [a["name"] for a in linked.get(b.id, [])] + [a["spelling"] for a in linked.get(b.id, []) if a["spelling"]]
        try:
            creators = json.loads(b.creators_json or "{}")
        except ValueError:
            creators = {}
        for role in ("author", "writer"):
            names += [n for n in (creators.get(role) or []) if isinstance(n, str)]
        out[b.id] = names
    return out


@dataclass
class BookIndex:
    books: dict[int, Comic]
    authors: dict[int, set[str]]
    by_title: dict[str, list[int]]
    by_main: dict[str, list[int]]
    by_short: dict[str, list[int]] = field(default_factory=dict)  # "Series 4: Title" under "title"


INDEX_TTL = 300.0  # seconds the name index of the Books libraries is reused while the books look the same
_index_cache: dict = {}


def forget_index() -> None:
    _index_cache.clear()


def _index_signature(db: Session) -> tuple:
    from sqlalchemy import func

    from ..models import BookAuthor

    books = books_query().subquery()
    row = db.execute(select(func.count(), func.max(books.c.id), func.max(books.c.updated_at))).one()
    authors = db.execute(select(func.count(), func.sum(BookAuthor.comic_id), func.sum(BookAuthor.author_id))).one()
    return tuple(row) + tuple(authors)


def book_index(db: Session) -> BookIndex:
    """The name index of every book (built once and reused while the Books libraries
    look the same, at most INDEX_TTL seconds; a page view no longer folds thousands of titles)."""
    import time

    sig = _index_signature(db)
    hit = _index_cache.get("index")
    if hit is not None and hit[0] == sig and time.monotonic() - hit[1] < INDEX_TTL:
        return hit[2]
    from dataclasses import replace

    index = replace(_build_index(db), books={})  # kept across requests: no rows of a closed session in it
    _index_cache["index"] = (sig, time.monotonic(), index)
    return index


def _build_index(db: Session) -> BookIndex:
    return _index_of(*_names_of_all(db))


def _index_of(books: list[Comic], names: dict[int, list[str]]) -> BookIndex:
    index = BookIndex({b.id: b for b in books}, {}, {}, {}, {})
    known: dict[str, set[str]] = {}
    for b in books:
        title = code_pages.repair([book_title(b)])[0]
        whole, main = title_keys(title)
        index.authors[b.id] = author_keys(names.get(b.id, []), known)
        if whole:
            index.by_title.setdefault(whole, []).append(b.id)
        if len(main) >= 4:
            index.by_main.setdefault(main, []).append(b.id)
        if short := short_key(title):
            index.by_short.setdefault(short, []).append(b.id)
    return index


def name_matches(index: BookIndex, a: Audiobook) -> list[tuple[int, float]]:
    """Books whose title (and author, when the audiobook names one) match the audiobook: [(book id, confidence)]."""
    title, author = code_pages.repair([a.title, a.author])
    whole, main = title_keys(title)
    if not whole:
        return []
    mine = author_keys([author] if author else [])
    out: dict[int, float] = {}

    def consider(bid: int, base: float) -> None:
        theirs = index.authors.get(bid, set())
        if mine:
            if not theirs or not (mine & theirs):
                return
            conf = base
        else:
            conf = 0.6
        out[bid] = max(out.get(bid, 0.0), conf)

    for bid in index.by_title.get(whole, []):
        consider(bid, 0.95)
    if len(main) >= 4:
        for bid in index.by_main.get(main, []) + index.by_title.get(main, []):
            consider(bid, 0.85)
    if mine:  # the shorter name of a series' book is only sure enough with its author
        for bid in index.by_main.get(short_key(title), []) + index.by_short.get(main, []):
            consider(bid, 0.8)
    return sorted(out.items(), key=lambda kv: (-kv[1], kv[0]))


def decided(db: Session, *, book_id: int | None = None, audiobook_id: int | None = None) -> dict[tuple[int, int], AudioLink]:
    q = select(AudioLink)
    if book_id is not None:
        q = q.where(AudioLink.book_id == book_id)
    if audiobook_id is not None:
        q = q.where(AudioLink.audiobook_id == audiobook_id)
    return {(r.book_id, r.audiobook_id): r for r in db.scalars(q)}


def visible_audiobooks(db: Session, *, admin: bool):
    """Audiobooks a user may open: an enabled audiobook library (admins: also the Dump), not missing or trashed."""
    from sqlalchemy import or_

    q = (select(Audiobook).join(Library, Library.id == Audiobook.library_id)
         .where(Audiobook.trashed.is_(False), Audiobook.missing.is_(False), Library.enabled.is_(True)))
    if admin:
        return q.where(or_(Library.kind == KIND_AUDIOBOOK, Library.is_dump.is_(True)))
    return q.where(Library.kind == KIND_AUDIOBOOK, Library.is_dump.is_(False))


def links_for_audiobook(db: Session, a: Audiobook, *, suggest: bool = True) -> dict:
    """{"linked": [book ids], "suggested": [{"book_id", "source", "confidence", "note"}]} for its page (``suggest``
    False: linked only, no name matching)."""
    rows = decided(db, audiobook_id=a.id)
    linked = [bid for (bid, _aid), r in rows.items() if r.status == LINKED]
    suggested = [{"book_id": r.book_id, "source": r.source, "confidence": r.confidence, "note": r.note}
                 for r in rows.values() if r.status == SUGGESTED] if suggest else []
    if suggest and not a.library.is_dump:
        seen = {bid for bid, _ in rows}
        for bid, conf in name_matches(book_index(db), a):
            if bid not in seen:
                suggested.append({"book_id": bid, "source": "name", "confidence": conf, "note": None})
    suggested.sort(key=lambda s: -(s["confidence"] or 0))
    return {"linked": linked, "suggested": suggested}


def links_for_book(db: Session, book: Comic, *, admin: bool) -> dict:
    rows = decided(db, book_id=book.id)
    allowed = {a.id: a for a in db.scalars(visible_audiobooks(db, admin=admin).where(Audiobook.library.has(Library.is_dump.is_(False))))}
    linked = [aid for (_bid, aid), r in rows.items() if r.status == LINKED and aid in allowed]
    suggested = [{"audiobook_id": r.audiobook_id, "source": r.source, "confidence": r.confidence, "note": r.note}
                 for r in rows.values() if r.status == SUGGESTED and r.audiobook_id in allowed]
    if admin:
        index = _index_of([book], book_authors(db, [book]))
        seen = {aid for _bid, aid in rows}
        for aid, a in allowed.items():
            if aid in seen:
                continue
            for _bid, conf in name_matches(index, a):
                suggested.append({"audiobook_id": aid, "source": "name", "confidence": conf, "note": None})
    suggested.sort(key=lambda s: -(s["confidence"] or 0))
    return {"linked": linked, "suggested": suggested}


def all_suggestions(db: Session) -> list[dict]:
    """Every pair waiting for the user (name matches + stored AI suggestions), for the audiobook library page."""
    index = book_index(db)
    rows = decided(db)
    out = [{"book_id": r.book_id, "audiobook_id": r.audiobook_id, "source": r.source, "confidence": r.confidence,
            "note": r.note} for r in rows.values() if r.status == SUGGESTED]
    for a in db.scalars(visible_audiobooks(db, admin=False)):
        for bid, conf in name_matches(index, a):
            if (bid, a.id) not in rows:
                out.append({"book_id": bid, "audiobook_id": a.id, "source": "name", "confidence": conf, "note": None})
    return out


def set_status(db: Session, book_id: int, audiobook_id: int, status: str, *, source: str = "owner") -> AudioLink:
    row = db.scalar(select(AudioLink).where(AudioLink.book_id == book_id, AudioLink.audiobook_id == audiobook_id))
    if row is None:
        row = AudioLink(book_id=book_id, audiobook_id=audiobook_id, source=source)
        db.add(row)
    elif status == LINKED and row.status == SUGGESTED:
        pass  # accepting keeps who suggested it (name / ai)
    else:
        row.source = source if status != REJECTED else row.source or source
    row.status = status
    row.decided_at = utcnow()
    db.flush()
    return row


def suggest(db: Session, book_id: int, audiobook_id: int, *, source: str, confidence: float | None,
            note: str | None) -> bool:
    """A suggestion from the AI: stored unless the user already decided this pair."""
    row = db.scalar(select(AudioLink).where(AudioLink.book_id == book_id, AudioLink.audiobook_id == audiobook_id))
    if row is not None and row.status in (LINKED, REJECTED):
        return False
    if row is None:
        row = AudioLink(book_id=book_id, audiobook_id=audiobook_id)
        db.add(row)
    row.status, row.source, row.confidence, row.note = SUGGESTED, source, confidence, (note or "")[:500] or None
    db.flush()
    return True


# --- candidates for the hand picker and the AI ------------------------------------------------------------------

# grammar words of titles (folded): two titles that share only these have nothing in common
_SMALL = frozenset("a an and as at by for from in of on or the to with your "
                   "i w z ze o u na do od po za nad pod dla przez przy bez nie sie jak czy oraz".split())


def _score(words_a: set[str], words_b: set[str], same_author: bool) -> float:
    words_a, words_b = words_a - _SMALL or words_a, words_b - _SMALL or words_b
    if not words_a or not words_b:
        return 0.5 if same_author else 0.0
    overlap = len(words_a & words_b) / len(words_a | words_b)
    return overlap + (0.5 if same_author else 0.0)


def book_candidates(db: Session, a: Audiobook, q: str | None = None, limit: int = 20) -> list[Comic]:
    words = set(fold(q).split()) if q else set(title_keys(a.title)[0].split())
    mine = author_keys([a.author] if a.author else [])
    books, names = _names_of_all(db)
    known: dict[str, set[str]] = {}
    scored = []
    for b in books:
        bwords = set(title_keys(book_title(b))[0].split()) | (set(fold(" ".join(names.get(b.id, []))).split()) if q else set())
        if q and not (words & bwords):
            continue
        same = not q and bool(mine) and bool(mine & author_keys(names.get(b.id, []), known))
        s = _score(words, bwords, same)
        if s > 0:
            scored.append((s, b.id))
    first = [i for _s, i in sorted(scored, key=lambda t: (-t[0], t[1]))[:limit]]
    found = {b.id: b for b in db.scalars(books_query().where(Comic.id.in_(first)))}
    return [found[i] for i in first if i in found]


def audiobook_candidates(db: Session, book: Comic, q: str | None = None, limit: int = 20) -> list[Audiobook]:
    words = set(fold(q).split()) if q else set(title_keys(book_title(book))[0].split())
    theirs = author_keys(book_authors(db, [book]).get(book.id, []))
    scored = []
    for a in db.scalars(visible_audiobooks(db, admin=False)):
        awords = set(title_keys(a.title)[0].split()) | (set(fold(a.author or "").split()) if q else set())
        same = bool(theirs & author_keys([a.author] if a.author else []))
        if q and not (words & awords):
            continue
        s = _score(words, awords, same and not q)
        if s > 0:
            scored.append((s, a.id, a))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [a for _s, _i, a in scored[:limit]]


# --- the AI's suggestion (job audiobook_link_ai) -------------------------------------------------------------

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["match_id", "confidence", "reason"],
    "properties": {
        "match_id": {"anyOf": [{"type": "integer"}, {"type": "null"}],
                     "description": "The id of the candidate that is the same work, or null when none is"},
        "confidence": {"type": "number", "description": "0..1"},
        "reason": {"type": "string", "description": "One short sentence"},
    },
}

SYSTEM = (
    "You match the audiobooks of a private library with its e-books. Given one item and a list of candidates of "
    "the other kind, pick the candidate that is the same work (same book: an audiobook reading of that text, any "
    "edition or translation title), or null when none is. Series volumes are different works. Translated titles "
    "of the same book match. Answer with JSON matching the schema."
)


def _audiobook_facts(a: Audiobook) -> dict:
    return {"title": a.title, "author": a.author, "narrator": a.narrator, "year": a.year,
            "tracks": [t.title for t in a.tracks[:5]]}


def _book_facts(db: Session, b: Comic) -> dict:
    return {"title": book_title(b), "authors": book_authors(db, [b]).get(b.id, [])[:4], "year": b.year,
            "series": b.series_name if b.series_name and b.series_name != b.title else None,
            "language": b.language}


def run_ai(db: Session, ctx, params: dict) -> str:
    from .. import settings_store
    from ..jobs import JobRefused
    from .ai import AIError, _ask, with_fallback

    provider = params.get("provider")
    try:
        chain = settings_store.provider_chain(db, provider)
    except Exception as exc:  # noqa: BLE001 - no provider configured
        return f"Not run: {exc}"
    if params.get("audiobook_id"):
        a = db.get(Audiobook, int(params["audiobook_id"]))
        if a is None or a.trashed:
            return "The audiobook is gone"
        cands = book_candidates(db, a, limit=25)
        item = {"audiobook": _audiobook_facts(a)}
        listed = [{"id": b.id, **_book_facts(db, b)} for b in cands]
    else:
        b = db.get(Comic, int(params.get("book_id") or 0))
        if b is None or b.trashed:
            return "The book is gone"
        cands = audiobook_candidates(db, b, limit=25)
        item = {"book": _book_facts(db, b)}
        listed = [{"id": x.id, **_audiobook_facts(x)} for x in cands]
    if not listed:
        return "No candidates to ask about"
    ctx.update(total=1, progress=0, message="Asking the AI")
    prompt = "Which candidate is the same work?\n\n" + json.dumps({**item, "candidates": listed}, ensure_ascii=False,
                                                                   indent=1)
    db.commit()
    try:
        answer, _settings = with_fallback(chain, lambda s: _ask(s, prompt, None, SYSTEM, SCHEMA), job=JOB)
    except AIError as exc:
        raise JobRefused(str(exc)) from None  # the task shows as failed, with the reason
    match = answer.get("match_id")
    try:
        conf = float(answer.get("confidence") or 0)
    except (TypeError, ValueError):
        conf = 0.0
    ids = {c["id"] for c in listed}
    ctx.update(progress=1)
    if match is None or match not in ids or conf < AI_MIN:
        return "The AI found no matching item"
    if params.get("audiobook_id"):
        pair = (int(match), int(params["audiobook_id"]))
    else:
        pair = (int(params["book_id"]), int(match))
    stored = suggest(db, *pair, source="ai", confidence=round(conf, 2), note=str(answer.get("reason") or "")[:500])
    db.commit()
    return "Suggested a link" if stored else "The AI's pick was decided before"
